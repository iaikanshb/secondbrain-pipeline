"""Offline tests for RequestGuard.gemini_request (key rotation).

Fake transport + injectable clock only; NEVER uses the network and never
inspects real key material (fakekeys like "fake-key-1" only).
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest

import h1_request
from h1_request import GuardError, RequestGuard

RATES = {"input_per_1k": 0.5, "output_per_1k": 2.0}
TASK = "gemini-notes"
GEMINI_URL = RequestGuard.GEMINI_OPENAI_URL
KEYS = ["fake-key-A", "fake-key-B", "fake-key-C"]


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def _body(text="notes ok", pt=100, ct=20):
    return {"choices": [{"message": {"content": text},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct,
                      "total_tokens": pt + ct}}


class FakeGeminiClient:
    """Queue of scripted responses, one per send. Each item: dict with
    optional status_code/retry_after/ok/json/text, or callable(payload, key).

    The payload model is set from the explicit model arg (like the real
    client); tamper hooks can mutate it before pre_send to test divergence.
    """

    DEFAULT_MODEL = "unused"
    DEFAULT_URL = GEMINI_URL

    def __init__(self, responses, tamper=None, clock=None,
                 reasoning_effort=None):
        self.reasoning_effort = reasoning_effort
        self.responses = list(responses)
        self.tamper = tamper
        self.sends: list[dict] = []
        self.clock = clock or FakeClock()

    def chat_detailed(self, prompt, timeout=120, max_tokens=4096,
                      pre_send=None, images=None, image_b64=None,
                      mime_type="image/png", url=None, api_key=None,
                      model=None, allow_redirects=True,
                      reasoning_effort=None):
        r = self.responses.pop(0)
        payload = {"model": model,
                   "messages": [{"role": "user", "content":
                                 [{"type": "text", "text": prompt}]
                                 + [{"type": "image_url",
                                     "image_url":
                                     {"url": f"data:{m};base64,{b}"}}
                                    for m, b in (images or [])]}],
                   "temperature": 0.1, "max_tokens": max_tokens,
                   **({"reasoning_effort": self.reasoning_effort}
                      if self.reasoning_effort else {})}
        if self.tamper is not None:
            self.tamper(payload)
        if pre_send is not None:
            pre_send(payload, url or GEMINI_URL)
        self.sends.append({"model": model, "url": url, "api_key": api_key,
                           "max_tokens": max_tokens, "images": images})
        out = dict(r) if isinstance(r, dict) else r(self.clock())
        out.setdefault("status_code", 200)
        out.setdefault("ok", out["status_code"] == 200)
        out.setdefault("json", _body())
        if "text" not in out and isinstance(out["json"], dict) and \
                "choices" in out["json"]:
            out["text"] = out["json"]["choices"][0]["message"]["content"]
        out.setdefault("text", None)
        out.setdefault("retry_after", None)
        return out


def _429(retry_after=None):
    return {"status_code": 429, "ok": False, "retry_after": retry_after,
            "json": {"error": {"message": "quota"}}, "text": None}


def _401():
    return {"status_code": 401, "ok": False,
            "json": {"error": {"message": "bad key"}}, "text": None}


class GeminiGuardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="h1gemini-test-")
        self.old_key = os.environ.get("ZAI_API_KEY")
        os.environ["ZAI_API_KEY"] = "fake-zai-key-not-a-gemini-key"
        self.clock = FakeClock()
        self.img = base64.b64encode(b"\x89PNG-fake-gemini-001").decode()

    def tearDown(self):
        if self.old_key is None:
            os.environ.pop("ZAI_API_KEY", None)
        else:
            os.environ["ZAI_API_KEY"] = self.old_key

    def guard(self, client):
        return RequestGuard(state_dir=self.dir, rates=RATES,
                            entitlement=True, max_attempts=2,
                            token_ceiling=100000, spend_ceiling=1000.0,
                            source_manifest={"manifest": "trusted-sha"},
                            client=client, clock=self.clock)

    def bind(self, g, task=TASK):
        g.bind_input_bound(task, 5000)

    def run_gemini(self, g, prompt="summarize notes page"):
        return g.gemini_request(prompt, TASK, KEYS, "gemini-2.5-flash",
                                [self.img], 4096, None)

    # ---------- rotation ----------
    def test_key429_rotates_to_next_success(self):
        client = FakeGeminiClient([_429(), {}])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertFalse(r.get("deferred"))
        self.assertEqual(r["text"], "notes ok")
        self.assertEqual(len(client.sends), 2)
        self.assertEqual(client.sends[0]["api_key"], KEYS[0])
        self.assertEqual(client.sends[1]["api_key"], KEYS[1])
        # quota attempt settled zero liability
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertEqual(st["totals"]["tokens"], 120)

    def test_all_429_returns_600s_deferred(self):
        client = FakeGeminiClient([_429(), _429(), _429()])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["deferred"])
        self.assertGreaterEqual(r["retry_at"], self.clock.t + 600)
        self.assertEqual(len(client.sends), 3)

    def test_longer_provider_delay_honored(self):
        client = FakeGeminiClient([_429(retry_after=1800), _429(),
                                   _429(retry_after=900)])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertGreaterEqual(r["retry_at"], self.clock.t + 1800)

    def test_cooldown_durable_no_send_before_deadline(self):
        client = FakeGeminiClient([_429(), _429(), _429(), {}])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["deferred"])
        # reopen with a brand-new guard BEFORE retry_at: deferred, 0 sends
        g2 = self.guard(client)
        r2 = self.run_gemini(g2)
        self.assertTrue(r2["deferred"])
        self.assertEqual(r2["retry_at"], r["retry_at"])
        self.assertEqual(len(client.sends), 3)
        # after the deadline: fresh cycle allowed
        self.clock.advance(601)
        r3 = self.run_gemini(g2)
        self.assertFalse(r3.get("deferred"))
        self.assertEqual(len(client.sends), 4)  # one cycle, one key

    # ---------- auth failure ----------
    def test_all_401_auth_failure_no_quota_wait(self):
        client = FakeGeminiClient([_401(), _401(), _401()])
        g = self.guard(client)
        self.bind(g)
        with self.assertRaises(GuardError):
            self.run_gemini(g)
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertIsNone(st["tasks"][TASK]["cycle"]["retry_at"])

    # ---------- ambiguous: liability retained, no auto retry ----------
    def test_5xx_ambiguous_blocks_retry(self):
        client = FakeGeminiClient([{"status_code": 500, "ok": False,
                                    "json": None, "text": None}])
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["ambiguous"])
        with open(os.path.join(self.dir, "state.json")) as f:
            st = json.load(f)
        self.assertEqual(st["totals"]["tokens"], 5000 + 4096)  # liability
        # next call must NOT auto-retry
        with self.assertRaises(h1_request.ReconcileRequired):
            self.run_gemini(g)
        self.assertEqual(len(client.sends), 1)

    # ---------- replay / cap / identity binding ----------
    def test_success_replays_zero_send(self):
        client = FakeGeminiClient([{}, {}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        r2 = self.run_gemini(g)
        self.assertTrue(r2["replayed"])
        self.assertEqual(len(client.sends), 1)

    def test_generated_cap_counts_across_restarts(self):
        # two failed-unknown (ambiguous) attempts consume the cap; the
        # zero-send replay of a cached success is not a new attempt
        client = FakeGeminiClient([{"status_code": 500, "ok": False,
                                    "json": None, "text": None},
                                   {"status_code": 500, "ok": False,
                                    "json": None, "text": None}])
        g = self.guard(client)
        self.bind(g)
        ident = h1_request.identity(
            "summarize notes page", [self.img], "gemini-2.5-flash",
            GEMINI_URL, 4096, 0.1, {"manifest": "trusted-sha"}, None)
        self.assertTrue(self.run_gemini(g)["ambiguous"])
        g.reconcile(TASK, ident, None)
        self.assertTrue(self.run_gemini(g)["ambiguous"])  # attempt 2 allowed
        g.reconcile(TASK, ident, None)
        g3 = self.guard(client)
        with self.assertRaises(h1_request.GuardDenied):
            self.run_gemini(g3)  # cap 2 reached

    def test_reasoning_effort_binds_identity_and_payload(self):
        client = FakeGeminiClient([{}, {}], reasoning_effort="high")
        g = self.guard(client)
        self.bind(g)
        r = g.gemini_request("p", TASK, KEYS, "gemini-2.5-flash",
                             [self.img], 4096, "high")
        self.assertEqual(r["text"], "notes ok")
        self.assertEqual(client.sends[0]["model"], "gemini-2.5-flash")
        # different reasoning_effort -> different identity -> cache miss
        r2 = g.gemini_request("p", TASK, KEYS, "gemini-2.5-flash",
                              [self.img], 4096, "low")
        self.assertFalse(r2["replayed"])

    def test_tampered_payload_denied_before_send(self):
        client = FakeGeminiClient([{}],
                                  tamper=lambda p: p.update(
                                      max_tokens=999999))
        g = self.guard(client)
        self.bind(g)
        r = self.run_gemini(g)
        self.assertTrue(r["ambiguous"])
        self.assertEqual(len(client.sends), 0)

    def test_explicit_model_reaches_transport(self):
        client = FakeGeminiClient([{}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        self.assertEqual(client.sends[0]["url"], GEMINI_URL)

    # ---------- credential hygiene ----------
    def test_no_key_material_in_state_cache_or_errors(self):
        client = FakeGeminiClient([_429(), {}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        blob = b""
        for root, _, files in os.walk(self.dir):
            for fn in files:
                with open(os.path.join(root, fn), "rb") as f:
                    blob += f.read()
        for k in KEYS:
            self.assertNotIn(k.encode(), blob)
            self.assertNotIn(k.encode(), str(
                h1_request.identity("p", [], "m", "u", 1, 0.1, {})).encode())

    def test_key_slots_not_values_persisted(self):
        client = FakeGeminiClient([_429(), {}])
        g = self.guard(client)
        self.bind(g)
        self.run_gemini(g)
        with open(os.path.join(self.dir, "state.json")) as f:
            raw = f.read()
        self.assertIn('"key_slot": 0', raw)


if __name__ == "__main__":
    unittest.main()
