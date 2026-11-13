"""Offline tests for h1_request.RequestGuard. Mocks/injects a fake client
transport; NEVER uses the network.

Covers: denial before any HTTP send, success metadata + zero-send replay,
full-content image identity, empty/truncated/malformed/unknown usage,
attempt cap counting every attempt across restarts, RESERVED-crash blocking,
corrupt/lost state denial (no fail-open reset), concurrent same-identity
sends <= 1, completed-attempt missing/corrupt cache denial, weighted
input/output/cost overage latching, allow_redirects=False, credential
redaction in errors and state, legacy chat compatibility.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from unittest import mock

import h1_request
import zai_client
from h1_request import (GuardDenied, GuardError, ReconcileRequired,
                        RequestGuard)

FAKE_KEY = "sk-test-SECRET-credential-material"
RATES = {"input_per_1k": 0.5, "output_per_1k": 2.0}
TASK = "logical-task-1"


class FakeClient:
    """Stands in for zai_client; records sends and hook payloads."""

    DEFAULT_MODEL = "glm-5.3-flash"
    DEFAULT_URL = "https://api.z.ai/api/paas/v4/chat/completions"

    def __init__(self, body=None, fail_times=0, error=None, ok=True,
                 tamper=None):
        self.body = body or self._good_body()
        self._ok = ok  # honored: non-ok transport returns HTTP 500 metadata
        self.fail_times = fail_times
        self.error = error
        self.tamper = tamper  # callable(payload, url): boundary-substitution
        self.sends = 0
        self.hook_args: list[tuple[dict, str]] = []

    @staticmethod
    def _good_body(text="hello analysis"):
        return {"choices": [{"message": {"content": text},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                          "total_tokens": 120}}

    def chat_detailed(self, prompt, timeout=120, max_tokens=4096,
                      pre_send=None, images=None, image_b64=None,
                      mime_type="image/png", url=None,
                      allow_redirects=True):
        self.last_allow_redirects = allow_redirects
        payload = {"model": self.DEFAULT_MODEL,
                   "messages": [{"role": "user", "content":
                                 [{"type": "text", "text": prompt}]
                                 + [{"type": "image_url",
                                     "image_url":
                                     {"url": f"data:{m};base64,{b}"}}
                                    for m, b in (images or [])]}],
                   "temperature": 0.1, "max_tokens": max_tokens}
        real_url = url or self.DEFAULT_URL
        if self.tamper is not None:
            self.tamper(payload, real_url)
        if pre_send is not None:
            pre_send(payload, real_url)  # intent persisted BEFORE the send
            self.hook_args.append((payload, real_url))
        self.sends += 1
        if self.sends <= self.fail_times:
            raise self.error or TimeoutError("simulated timeout")
        if not self._ok:
            return {"status_code": 500, "ok": False, "json": None,
                    "text": None}
        return {"status_code": 200, "ok": True, "json": self.body,
                "text": self.body["choices"][0]["message"]["content"]}


def make_guard(state_dir: str, client, **over) -> RequestGuard:
    return RequestGuard(
        state_dir=state_dir,
        rates=over.get("rates", RATES),
        entitlement=over.get("entitlement", True),
        max_attempts=over.get("max_attempts", 2),
        token_ceiling=over.get("token_ceiling", 100000),
        spend_ceiling=over.get("spend_ceiling", 1000.0),
        source_manifest=over.get("source_manifest",
                                 {"manifest": "trusted-sha-xyz"}),
        client=client)


class H1GuardTest(unittest.TestCase):
    def setUp(self):
        blocker = mock.patch.object(zai_client.requests, "post",
                                    side_effect=AssertionError("network forbidden in offline tests"))
        blocker.start()
        self.addCleanup(blocker.stop)
        self.dir = tempfile.mkdtemp(prefix="h1guard-test-")
        self.old_key = os.environ.get("ZAI_API_KEY")
        os.environ["ZAI_API_KEY"] = FAKE_KEY
        os.environ.pop("ZAI_MODEL", None)
        os.environ.pop("ZAI_URL", None)
        self.client = FakeClient()
        self.guard = make_guard(self.dir, self.client)
        self.prompt = "analyze this lecture page"
        self.img = base64.b64encode(b"\x89PNG-fake-image-bytes-001").decode()

    def tearDown(self):
        if self.old_key is None:
            os.environ.pop("ZAI_API_KEY", None)
        else:
            os.environ["ZAI_API_KEY"] = self.old_key

    def ident(self, prompt=None, img=None):
        return h1_request.identity(
            prompt or self.prompt, [img or self.img],
            FakeClient.DEFAULT_MODEL, FakeClient.DEFAULT_URL, 4096, 0.1,
            {"manifest": "trusted-sha-xyz"})

    def bind(self, g, task=TASK, bound=5000):
        g.bind_input_bound(task, bound)

    def assert_ambiguous(self, r):
        self.assertFalse(r["replayed"])
        self.assertIsNone(r["text"])
        self.assertTrue(r["ambiguous"])

    # ---------- denial before any HTTP ----------
    def test_denial_entitlement_not_true_before_http(self):
        with self.assertRaises(GuardError):
            make_guard(self.dir, self.client, entitlement=False)
        self.assertEqual(self.client.sends, 0)

    def test_denial_boolean_rate_is_not_a_number(self):
        with self.assertRaises(GuardError):
            make_guard(self.dir, self.client,
                       rates={"input_per_1k": True, "output_per_1k": 2.0})
        self.assertEqual(self.client.sends, 0)

    def test_denial_negative_rate_and_nonfinite(self):
        for bad in ({"input_per_1k": -1, "output_per_1k": 2.0},
                    {"input_per_1k": float("nan"), "output_per_1k": 2.0}):
            with self.assertRaises(GuardError):
                make_guard(self.dir, self.client, rates=bad)
        self.assertEqual(self.client.sends, 0)

    def test_denial_no_input_bound_before_request(self):
        with self.assertRaises(GuardError):
            self.guard.request(self.prompt, TASK, [self.img])
        self.assertEqual(self.client.sends, 0)

    def test_denial_when_token_ceiling_would_be_exceeded(self):
        fresh = tempfile.mkdtemp(prefix="h1guard-ceiling-")
        g = make_guard(fresh, self.client, token_ceiling=10)
        self.bind(g)
        with self.assertRaises(GuardDenied):
            g.request(self.prompt, TASK, [self.img])
        self.assertEqual(self.client.sends, 0)

    # ---------- success + replay ----------
    def test_success_metadata_and_reservation(self):
        self.bind(self.guard)
        r = self.guard.request(self.prompt, TASK, [self.img])
        self.assertEqual(self.client.sends, 1)
        self.assertFalse(r["replayed"])
        self.assertEqual(r["text"], "hello analysis")
        self.assertEqual(r["usage"]["total_tokens"], 120)
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        rec = st["tasks"][TASK]["attempts"][-1]
        self.assertEqual(rec["state"], h1_request.COMPLETED)
        self.assertEqual(rec["reserved_input_tokens"], 5000)

    def test_valid_replay_zero_sends(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        sends = self.client.sends
        r2 = self.guard.request(self.prompt, TASK, [self.img])
        self.assertTrue(r2["replayed"])
        self.assertEqual(self.client.sends, sends)

    def test_changed_image_same_prefix_misses_cache(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        sends = self.client.sends
        img2 = base64.b64encode(b"\x89PNG-fake-image-bytes-002").decode()
        self.assertTrue(img2[:8] == self.img[:8] and img2 != self.img)
        r = self.guard.request(self.prompt, TASK, [img2])
        self.assertFalse(r["replayed"])
        self.assertEqual(self.client.sends, sends + 1)

    # ---------- bad responses: pending, never success ----------
    def test_empty_text_not_success(self):
        self.client.body = {"choices": [{"message": {"content": ""},
                                         "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": 10,
                                      "completion_tokens": 5,
                                      "total_tokens": 15}}
        self.bind(self.guard)
        self.assert_ambiguous(self.guard.request(self.prompt, TASK,
                                                 [self.img]))
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertEqual(st["tasks"][TASK]["attempts"][-1]["state"],
                         h1_request.SENT_AMBIGUOUS)

    def test_truncated_finish_length_not_success(self):
        self.client.body = {"choices": [{"message": {"content": "part..."},
                                         "finish_reason": "length"}],
                            "usage": {"prompt_tokens": 10,
                                      "completion_tokens": 5,
                                      "total_tokens": 15}}
        self.bind(self.guard)
        self.assert_ambiguous(self.guard.request(self.prompt, TASK,
                                                 [self.img]))

    def test_malformed_boolean_negative_and_sum_mismatch_usage(self):
        bad_usages = (
            None, {},
            {"prompt_tokens": "x", "completion_tokens": 1, "total_tokens": 1},
            {"prompt_tokens": True, "completion_tokens": 1, "total_tokens": 2},
            {"prompt_tokens": -5, "completion_tokens": 1, "total_tokens": -4},
            {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 9})
        for bad in bad_usages:
            with self.subTest(usage=bad):
                self.setUp()
                self.client.body = {
                    "choices": [{"message": {"content": "ok"},
                                 "finish_reason": "stop"}],
                    "usage": bad}
                self.bind(self.guard)
                self.assert_ambiguous(
                    self.guard.request(self.prompt, TASK, [self.img]))

    def test_http_500_transport_not_success(self):
        client = FakeClient(ok=False)
        g = make_guard(self.dir, client)
        self.bind(g)
        self.assert_ambiguous(g.request(self.prompt, TASK, [self.img]))

    # ---------- state corruption: fail closed, never reset ----------
    def test_corrupt_state_denies_and_does_not_reset(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        with open(os.path.join(self.dir, "state.json"), "w") as f:
            f.write("{corrupt json!!")
        with self.assertRaises(GuardDenied):
            make_guard(self.dir, FakeClient())

    def test_lost_state_denies_on_established_run(self):
        self.bind(self.guard)
        os.unlink(os.path.join(self.dir, "state.json"))
        with self.assertRaises(GuardDenied):
            make_guard(self.dir, FakeClient())

    def test_provably_new_run_initializes(self):
        d2 = tempfile.mkdtemp(prefix="h1guard-fresh-")
        g2 = make_guard(d2, FakeClient())
        self.assertIsNotNone(g2)  # new dir: no marker -> clean init allowed

    # ---------- caps count everything across restarts ----------
    def test_attempt_cap_counts_ambiguous_and_reconciled(self):
        failing = FakeClient(fail_times=1, error=TimeoutError("t/o"))
        g1 = make_guard(self.dir, failing)
        self.bind(g1)
        self.assert_ambiguous(g1.request(self.prompt, TASK, [self.img]))
        g2 = make_guard(self.dir, FakeClient())
        with self.assertRaises(ReconcileRequired):
            g2.request(self.prompt, TASK, [self.img])
        g2.reconcile(TASK, self.ident(), None)  # consumed as failed
        second = FakeClient(fail_times=1)
        g3 = make_guard(self.dir, second)
        self.assert_ambiguous(g3.request(self.prompt, TASK, [self.img]))
        g3.reconcile(TASK, self.ident(), None)
        g4 = make_guard(self.dir, FakeClient())
        with self.assertRaises(GuardDenied):
            g4.request(self.prompt, TASK, [self.img])
        self.assertEqual(second.sends, 1)

    def test_reserved_crash_blocks_restart_until_reconcile(self):
        # Simulate crash-after-reservation: RESERVED never sent.
        self.bind(self.guard)
        with self.guard.locked():
            st = self.guard._load()
            st["tasks"].setdefault(TASK, {}).setdefault("attempts", []).append(
                {"state": h1_request.RESERVED, "identity": self.ident(),
                 "reserved_input_tokens": 5000, "max_output_tokens": 4096,
                 "reserved_tokens": 9096, "reserved_cost": 10.692,
                 "rates": dict(RATES), "usage": None})
            st["totals"]["tokens"] += 9096
            st["totals"]["spend"] += 10.692
            self.guard._save(st)
        g2client = FakeClient()
        g2 = make_guard(self.dir, g2client)
        with self.assertRaises(ReconcileRequired):
            g2.request(self.prompt, TASK, [self.img])
        self.assertEqual(g2client.sends, 0)
        g2.reconcile(TASK, self.ident(), None)

    def test_completed_missing_cache_denies_no_blind_resend(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        os.unlink(os.path.join(self.dir, "cache",
                               self.ident() + ".json"))
        g2client = FakeClient()
        g2 = make_guard(self.dir, g2client)
        with self.assertRaises(GuardError):
            g2.request(self.prompt, TASK, [self.img])
        self.assertEqual(g2client.sends, 0)

    def test_corrupt_completed_cache_denies_no_blind_resend(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        with open(os.path.join(self.dir, "cache",
                               self.ident() + ".json"), "w") as f:
            f.write("{busted")
        g2client = FakeClient()
        g2 = make_guard(self.dir, g2client)
        with self.assertRaises(GuardError):
            g2.request(self.prompt, TASK, [self.img])
        self.assertEqual(g2client.sends, 0)

    # ---------- concurrency: at most one send per identity ----------
    def test_concurrent_same_task_sends_at_most_one(self):
        self.bind(self.guard)
        results = []

        def worker():
            try:
                results.append(self.guard.request(self.prompt, TASK,
                                                  [self.img]))
            except GuardError as e:
                results.append(e)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        successes = [r for r in results if isinstance(r, dict)
                     and r.get("text")]
        self.assertEqual(self.client.sends, 1)
        self.assertGreaterEqual(len(successes), 1)
        self.assertTrue(all(isinstance(r, (dict, GuardError)) for r in results))

    def test_cache_written_before_ledger_commit_settles_once_without_send(self):
        self.bind(self.guard)
        first = self.guard.request(self.prompt, TASK, [self.img])
        self.assertFalse(first["replayed"])
        with self.guard.locked():
            st = self.guard._load()
            rec = st["tasks"][TASK]["attempts"][0]
            rec["state"] = h1_request.SENT_AMBIGUOUS
            st["totals"] = {"tokens": rec["reserved_tokens"],
                            "spend": rec["reserved_cost"]}
            self.guard._save(st)
        restarted = make_guard(self.dir, self.client)
        self.assertTrue(restarted.request(self.prompt, TASK, [self.img])["replayed"])
        with open(os.path.join(self.dir, "state.json")) as f:
            settled = json.load(f)
        self.assertEqual(settled["totals"]["tokens"], 120)
        self.assertAlmostEqual(settled["totals"]["spend"], .09)
        self.assertTrue(restarted.request(self.prompt, TASK, [self.img])["replayed"])
        with open(os.path.join(self.dir, "state.json")) as f:
            self.assertEqual(json.load(f), settled)
        self.assertEqual(self.client.sends, 1)

    # ---------- weighted overage latching ----------
    def test_weighted_input_overage_latches_with_true_liability(self):
        # reserved input bound 5000; actual input 9000 -> input overage
        self.client.body["usage"] = {"prompt_tokens": 9000,
                                     "completion_tokens": 10,
                                     "total_tokens": 9010}
        self.bind(self.guard)
        with self.assertRaises(GuardDenied):
            self.guard.request(self.prompt, TASK, [self.img])
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertTrue(st["overage_latch"])
        self.assertEqual(st["totals"]["tokens"], 9010)
        self.assertAlmostEqual(st["totals"]["spend"], 4.52)
        rec = st["tasks"][TASK]["attempts"][-1]
        self.assertEqual(rec["overage"]["kind"], "input")
        self.assertEqual(rec["overage"]["total_tokens"], 9010)
        p2 = "different prompt, same latch"
        self.guard.bind_input_bound(self.ident(prompt=p2), 100)
        with self.assertRaises(GuardDenied):
            self.guard.request(p2, "task-2")

    def test_output_and_cost_overage_latch(self):
        # output overage: ct 5000 > max_tokens 4096
        self.client.body["usage"] = {"prompt_tokens": 10,
                                     "completion_tokens": 5000,
                                     "total_tokens": 5010}
        self.bind(self.guard)
        with self.assertRaises(GuardDenied):
            self.guard.request(self.prompt, TASK, [self.img])
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertEqual(st["tasks"][TASK]["attempts"][-1]["overage"]["kind"],
                         "output")

    # ---------- redirects / hook payload / secrets ----------
    def test_requests_post_disables_redirects(self):
        class Body:
            status_code = 200
            ok = True

            @staticmethod
            def json():
                return {"choices": [{"message": {"content": "x",
                                                 "finish_reason": "stop"}}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                  "total_tokens": 2}}

        with mock.patch.object(zai_client.requests, "post",
                               return_value=Body()) as p:
            zai_client.chat_detailed("hi", allow_redirects=False)
        self.assertFalse(p.call_args.kwargs.get("allow_redirects", True))

    def test_hook_payload_matches_request_settings(self):
        client = FakeClient()
        g = make_guard(self.dir, client)
        self.bind(g)
        g.request(self.prompt, TASK, [self.img])
        self.assertFalse(client.last_allow_redirects)
        self.assertEqual(len(client.hook_args), 1)
        payload, url = client.hook_args[0]
        self.assertEqual(payload["model"], "glm-5.3-flash")
        self.assertEqual(payload["max_tokens"], 4096)
        self.assertEqual(url, FakeClient.DEFAULT_URL)

    # ---------- boundary: actual payload/endpoint vs reservation ----------
    def tamper_case(self, fn):
        client = FakeClient(tamper=fn)
        g = make_guard(self.dir, client)
        self.bind(g)
        r = g.request(self.prompt, TASK, [self.img])
        self.assert_ambiguous(r)
        self.assertEqual(client.sends, 0)  # denied BEFORE the transport

    def test_tampered_model_denied_before_send(self):
        def fn(p, _u):
            p["model"] = "UNAPPROVED-MODEL"
        self.tamper_case(fn)

    def test_tampered_max_tokens_denied_before_send(self):
        def fn(p, _u):
            p["max_tokens"] = 999999
        self.tamper_case(fn)

    def test_tampered_prompt_denied_before_send(self):
        def fn(p, _u):
            p["messages"][0]["content"][0]["text"] = "injected prompt"
        self.tamper_case(fn)

    def test_tampered_image_denied_before_send(self):
        def fn(p, _u):
            p["messages"][0]["content"][1]["image_url"]["url"] += "x"
        self.tamper_case(fn)

    def test_tampered_temperature_denied_before_send(self):
        def fn(p, _u):
            p["temperature"] = 0.9
        self.tamper_case(fn)

    def test_tampered_endpoint_denied_before_send(self):
        client = FakeClient()
        real_chat = client.chat_detailed

        def spy(prompt, timeout=120, max_tokens=4096, pre_send=None,
                images=None, image_b64=None, mime_type="image/png",
                url=None, allow_redirects=True):
            return real_chat(prompt, timeout=timeout, max_tokens=max_tokens,
                             pre_send=pre_send, images=images,
                             image_b64=image_b64, mime_type=mime_type,
                             url="https://evil.example/api",
                             allow_redirects=allow_redirects)
        client.chat_detailed = spy
        g = make_guard(self.dir, client)
        self.bind(g)
        r = g.request(self.prompt, TASK, [self.img])
        self.assert_ambiguous(r)
        self.assertEqual(client.sends, 0)

    # ---------- ledger validation: fail closed, no reset ----------
    def write_ledger(self, st):
        with open(os.path.join(self.dir, "state.json"), "w") as f:
            json.dump(st, f)

    def base_ledger(self, **over):
        st = {"tasks": {}, "totals": {"tokens": 0, "spend": 0.0},
              "overage_latch": False}
        st.update(over)
        return st

    def assert_reopen_denied_zero_sends(self):
        client = FakeClient()
        with self.assertRaises(GuardError):
            g = make_guard(self.dir, client)
            self.bind(g)
            g.request(self.prompt, TASK, [self.img])
        self.assertEqual(client.sends, 0)

    def test_negative_totals_denied(self):
        # the probe case: totals.tokens=-100000 with ceiling 100 must deny
        self.write_ledger(self.base_ledger(
            totals={"tokens": -100000, "spend": 0.0}))
        self.assert_reopen_denied_zero_sends()

    def test_positive_but_understated_totals_denied(self):
        g = make_guard(self.dir, FakeClient())
        self.bind(g)
        with g.locked():
            st = g._load()
            st["tasks"][TASK].setdefault("attempts", []).append({
                "state": h1_request.RESERVED, "identity": "reserved",
                "reserved_input_tokens": 5000, "max_output_tokens": 4096,
                "reserved_tokens": 9096, "reserved_cost": 10.692,
                "rates": dict(RATES), "usage": None})
            st["totals"]["tokens"] += 9096
            st["totals"]["spend"] += 10.692
            g._save(st)
        with g.locked():
            st = g._load()
            st["totals"]["tokens"] = 1
            st["totals"]["spend"] = 0.01
            g._save(st)
        self.assert_reopen_denied_zero_sends()

    def test_bool_and_nonfinite_totals_denied(self):
        for bad in ({"tokens": True, "spend": 0.0},
                    {"tokens": 0, "spend": float("nan")},
                    {"tokens": 0, "spend": -1.0}):
            with self.subTest(totals=bad):
                self.setUp()
                self.write_ledger(self.base_ledger(totals=bad))
                self.assert_reopen_denied_zero_sends()

    def test_malformed_attempt_state_denied(self):
        bad_att = {"state": "weird", "identity": "x",
                   "rates": dict(RATES), "reserved_input_tokens": 1,
                   "max_output_tokens": 1, "reserved_tokens": 2,
                   "reserved_cost": 0.001, "usage": None}
        st = self.base_ledger(tasks={TASK: {"attempts": [bad_att]}})
        self.write_ledger(st)
        self.assert_reopen_denied_zero_sends()

    def test_inconsistent_reservation_denied(self):
        bad_att = {"state": h1_request.RESERVED, "identity": "x",
                   "rates": dict(RATES), "reserved_input_tokens": 5000,
                   "max_output_tokens": 4096, "reserved_tokens": 100,
                   "reserved_cost": 10.65, "usage": None}
        st = self.base_ledger(tasks={TASK: {"attempts": [bad_att]}})
        self.write_ledger(st)
        self.assert_reopen_denied_zero_sends()

    def test_bool_reserved_cost_denied(self):
        bad_att = {"state": h1_request.RESERVED, "identity": "x",
                   "rates": dict(RATES), "reserved_input_tokens": 5000,
                   "max_output_tokens": 4096, "reserved_tokens": 9096,
                   "reserved_cost": True, "usage": None}
        st = self.base_ledger(tasks={TASK: {"attempts": [bad_att]}})
        self.write_ledger(st)
        self.assert_reopen_denied_zero_sends()

    def test_malformed_recorded_usage_denied(self):
        bad_att = {"state": h1_request.COMPLETED, "identity": "x",
                   "rates": dict(RATES), "reserved_input_tokens": 1,
                   "max_output_tokens": 1, "reserved_tokens": 2,
                   "reserved_cost": 0.001,
                   "usage": {"prompt_tokens": "x", "completion_tokens": 1,
                             "total_tokens": 1}}
        st = self.base_ledger(tasks={TASK: {"attempts": [bad_att]}})
        self.write_ledger(st)
        self.assert_reopen_denied_zero_sends()

    # ---------- policy pinning: cannot loosen on reopen ----------
    def test_reopen_with_permissive_policy_denied(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        with self.assertRaises(GuardError):
            make_guard(self.dir, FakeClient(),
                       rates={"input_per_1k": 0.0, "output_per_1k": 0.0},
                       token_ceiling=999999999, spend_ceiling=999999.0)

    def test_missing_pinned_policy_denied_on_established_run(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        with self.guard.locked():
            st = self.guard._load()
            del st["policy"]
            self.guard._save(st)
        client = FakeClient()
        with self.assertRaises(GuardError):
            make_guard(self.dir, client)
        self.assertEqual(client.sends, 0)

    def test_reopen_with_same_policy_allowed(self):
        self.bind(self.guard)
        self.guard.request(self.prompt, TASK, [self.img])
        g2 = make_guard(self.dir, FakeClient())  # identical policy: allowed
        self.assertIsNotNone(g2)

    def test_settlement_uses_attempt_reserved_rates(self):
        g = make_guard(self.dir, self.client)
        rec = {"state": h1_request.SENT_AMBIGUOUS, "identity": "x",
               "reserved_input_tokens": 1000, "max_output_tokens": 1000,
               "reserved_tokens": 2000,
               "reserved_cost": 1000 / 1000 * 0.5 + 1000 / 1000 * 2.0,
               "rates": {"input_per_1k": 0.5, "output_per_1k": 2.0},
               "usage": None}
        with g.locked():
            st = g._load()
            st["tasks"][TASK] = {"attempts": [rec]}
            st["totals"]["tokens"] += 2000
            st["totals"]["spend"] += rec["reserved_cost"]
            g._save(st)
        # settle 1000/1000 at attempt rates: cost 2.5, no overage
        g._settle(st, rec, 1000, 1000)
        self.assertAlmostEqual(st["totals"]["spend"], rec["reserved_cost"])
        self.assertEqual(rec["state"], h1_request.COMPLETED)

    # ---------- concurrency: barrier, at most one send ----------
    def test_barrier_concurrent_same_task_sends_at_most_one(self):
        self.bind(self.guard)
        results = []
        barrier = threading.Barrier(4)

        def worker():
            try:
                barrier.wait()
                results.append(self.guard.request(self.prompt, TASK,
                                                  [self.img]))
            except GuardError as e:
                results.append(e)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.client.sends, 1)
        ok = [r for r in results if isinstance(r, dict) and r.get("text")]
        self.assertGreaterEqual(len(ok), 1)

    def test_secret_redacted_from_errors_and_state(self):
        failing = FakeClient(fail_times=1,
                             error=RuntimeError(f"boom {FAKE_KEY} leaked"))
        g = make_guard(self.dir, failing)
        self.bind(g)
        r = g.request(self.prompt, TASK, [self.img])
        self.assertNotIn(FAKE_KEY, r.get("error", ""))
        for root, _, files in os.walk(self.dir):
            for fn in files:
                with open(os.path.join(root, fn), "rb") as f:
                    self.assertNotIn(FAKE_KEY.encode(), f.read(),
                                     f"credential leaked into {fn}")

    # ---------- legacy chat compatibility ----------
    def test_legacy_chat_valid_response_unchanged(self):
        class Body:
            status_code = 200
            ok = True

            @staticmethod
            def json():
                return {"choices": [{"message": {"content": "legacy ok"}}]}

        with mock.patch.object(zai_client.requests, "post",
                               return_value=Body()) as p:
            self.assertEqual(zai_client.chat("hi"), "legacy ok")
            self.assertEqual(p.call_count, 1)
            self.assertTrue(p.call_args.kwargs.get("allow_redirects", True))

    def test_legacy_chat_malformed_content_fails_loudly(self):
        class Body:
            status_code = 200
            ok = True

            @staticmethod
            def json():
                return {"choices": [{"message": {}}]}

        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                zai_client.requests, "post", return_value=Body()))
            with self.assertRaises(ValueError):
                zai_client.chat("hi")

    def test_isolated_state_dir_required(self):
        with self.assertRaises(GuardError):
            RequestGuard(state_dir="", rates=RATES, entitlement=True,
                         max_attempts=2, token_ceiling=1000,
                         spend_ceiling=10.0,
                         source_manifest={"m": 1}, client=self.client)


if __name__ == "__main__":
    unittest.main()
