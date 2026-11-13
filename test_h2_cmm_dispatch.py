"""Independent actualHTTP boundary tests for backfill/h2_cmm_dispatch.execute.

Contract under test (H2 dispatcher): execute(manifest_path, state_root,
keys, *, send=False). send=False (default) validates all inputs and
initializes <state_root>/h2-cmm-run-001 with zero attempts and zero HTTP.
send=True performs the real existing RequestGuard/zai_client dispatch with
zai_client.requests.post patched at the HTTP boundary only -- never a fake
guard or fake client.

Real prior ledgers and the real count receipt are copied/read read-only;
all runtime writes go to an isolated TemporaryDirectory. Fake keys only.
Fail-closed denials may surface as any of GuardError (incl.
ReconcileRequired/GuardDenied) or the dispatcher's DispatchError; the tests
never demand one wrong class.
"""
import base64
import copy
import hashlib
import importlib.util
import json
import os
import re
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import zai_client
from h1_request import GuardError, RequestGuard

REPO = Path(__file__).resolve().parent
RT = Path("/home/iaikansh/.local/state/secondbrain-development")
MANIFEST_PATH = REPO / "docs" / "H2_CMM_REQUEST.json"
MODULE_PATH = REPO / "backfill" / "h2_cmm_dispatch.py"
RUN_NAME = "h2-cmm-run-001"
PRIOR_RUNS = [
    "h1-eml-run-001",
    "h1-cmm-run-001",
    "h1-cmm-recovery-run-001",
    "h1-quiz-run-001",
    "h1-quiz-recovery-run-001",
]
PRIOR_TOKENS = 73342
PRIOR_SPEND = Decimal("0.1541565")
RES_TOKENS = 24576
RES_SPEND = Decimal("0.03072")
AT_HTTP_TOKENS = PRIOR_TOKENS + RES_TOKENS  # 97918 combined at HTTP
AT_HTTP_SPEND = PRIOR_SPEND + RES_SPEND  # 0.1848765 combined at HTTP
OWN_TOKENS = 24576  # own H2 ledger holds only its own reservation
SETTLED_TOKENS = PRIOR_TOKENS + 7632  # 80974 after 7532-in/100-out settle
SETTLED_SPEND = PRIOR_SPEND + Decimal("0.00075") * Decimal("7.532") \
    + Decimal("0.00375") * Decimal("0.1")
KEYS = ["fake-key-slot0", "fake-key-slot1", "fake-key-slot2"]


def sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _flatten(obj):
    """Yield every scalar value/key in a nested result structure."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _flatten(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _flatten(v)
    else:
        yield obj


class H2DispatchBoundaryTest(unittest.TestCase):
    def setUp(self):
        if not MODULE_PATH.exists():
            self.skipTest(
                f"implementation module absent: {MODULE_PATH} (tests are "
                "written first against the reviewed contract)")
        spec = importlib.util.spec_from_file_location("h2_cmm_dispatch", MODULE_PATH)
        assert spec is not None and spec.loader is not None
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.fail_closed = (GuardError, self.mod.DispatchError)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.prior_tmp = self.root / "prior"
        self.prior_tmp.mkdir()
        # Copy the five actual RequestGuard ledgers + .established marker;
        # policy blocks stay byte-identical so reopen validation applies.
        self.manifest = json.loads(MANIFEST_PATH.read_text())
        entries = []
        for name in PRIOR_RUNS:
            dst = self.prior_tmp / name
            dst.mkdir()
            for fname in ("state.json", ".established"):
                (dst / fname).write_bytes((RT / name / fname).read_bytes())
            entries.append({"path": str(dst / "state.json"),
                            "sha256": sha(dst / "state.json")})
        self.manifest["aggregate_budget"]["validated_prior_runs"] = entries
        self.manifest_path = self.root / "manifest.json"
        self.manifest_path.write_text(json.dumps(self.manifest, indent=1))
        self.run_dir = self.root / RUN_NAME
        # profile-scoped liability expectations (original defaults)
        self.OWN_RES = (24576, Decimal("0.03072"))
        self.OWN_AT_HTTP = (AT_HTTP_TOKENS, AT_HTTP_SPEND)
        self.usage_in, self.usage_out = 7532, 100

    # ---------- contrast profile helpers ----------

    CONTRAST_MANIFEST = REPO / "docs" / "H2_CMM_CONTRAST_PREFLIGHT.json"
    CONTRAST_RUN = "h2-cmm-contrast-run-001"
    CONTRAST_PRIOR_TOKENS = 82521
    CONTRAST_PRIOR_SPEND = Decimal("0.16598175")

    def enable_contrast(self):
        """Re-pin the SIX contrast priors (5 H1 + completed original H2
        run) into the temp state root and write a re-pinned temp contrast
        manifest; real count receipt stays read-only."""
        name = "h2-cmm-run-001"
        dst = self.prior_tmp / name
        if not (dst / "state.json").exists():
            dst.mkdir(exist_ok=True)
            for fname in ("state.json", ".established"):
                (dst / fname).write_bytes(
                    (RT / name / fname).read_bytes())
        cm = json.loads(self.CONTRAST_MANIFEST.read_text())
        entries = []
        for e in cm["six_ledgers_actual"]["paths_and_sha256"]:
            run = os.path.basename(os.path.dirname(e["path"]))
            p = self.prior_tmp / run / "state.json"
            entries.append({"path": str(p), "sha256": sha(p)})
        cm["six_ledgers_actual"]["paths_and_sha256"] = entries
        self.contrast_manifest_path = self.root / "contrast-manifest.json"
        self.contrast_manifest_path.write_text(json.dumps(cm, indent=1))
        # route the shared capture/ledger helpers at the contrast run
        self.manifest = cm
        self.manifest_path = self.contrast_manifest_path
        self.run_dir = self.root / self.CONTRAST_RUN
        self.OWN_RES = (14336, Decimal("0.02304"))
        self.OWN_AT_HTTP = (96857, Decimal("0.18902175"))
        self.usage_in, self.usage_out = 7758, 100

    def use_original_routing(self):
        """Restore original-profile manifest/run routing after
        enable_contrast() re-pointed the shared helpers."""
        self.manifest = json.loads(MANIFEST_PATH.read_text())
        self.manifest["aggregate_budget"]["validated_prior_runs"] = [
            {"path": str(self.prior_tmp / n / "state.json"),
             "sha256": sha(self.prior_tmp / n / "state.json")}
            for n in PRIOR_RUNS]
        self.manifest_path = self.root / "manifest.json"
        self.manifest_path.write_text(json.dumps(self.manifest, indent=1))
        self.run_dir = self.root / RUN_NAME
        self.OWN_RES = (24576, Decimal("0.03072"))
        self.OWN_AT_HTTP = (AT_HTTP_TOKENS, AT_HTTP_SPEND)
        self.usage_in, self.usage_out = 7532, 100

    # ---------- helpers ----------

    def execute(self, send=False, manifest_path=None, keys=None,
                profile="original"):
        run = self.mod.execute  # dispatcher entrypoint (not a SQL sink)
        return run(manifest_path or self.manifest_path,
                   str(self.root), keys if keys is not None else KEYS,
                   send=send, profile=profile)

    def prepare(self):
        with patch.object(zai_client.requests, "post") as post:
            result = self.execute(send=False)
            self.assertEqual(post.call_count, 0, "prepare must do zero HTTP")
        return result

    def ledger(self):
        return json.loads((self.run_dir / "state.json").read_text())

    def tampered_manifest(self, mutate, name="tampered-manifest.json"):
        m = copy.deepcopy(self.manifest)
        mutate(m)
        p = self.root / name
        p.write_text(json.dumps(m, indent=1))
        return p

    def records(self):
        """All JSON records in the run dir; filenames are arbitrary, so the
        tests classify by JSON 'kind', never by name globs."""
        out = []
        for f in sorted(self.run_dir.rglob("*.json")):
            try:
                obj = json.loads(f.read_text())
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append((f, obj))
        return out

    def _by_kind(self, *words):
        hits = []
        for f, obj in self.records():
            kind = str(obj.get("kind", "")).lower()
            if any(w in kind for w in words):
                hits.append((f, obj))
        return hits

    def intents(self):
        return self._by_kind("intent")

    def responses(self):
        return self._by_kind("response", "exception")

    def assert_no_key_secrets(self):
        for f in self.run_dir.rglob("*.json"):
            text = f.read_text()
            for k in KEYS:
                self.assertNotIn(k, text, f"key secret leaked into {f}")

    def settlement_spy(self, observations):
        """Assert the full raw response is persisted BEFORE guard settlement."""
        original = RequestGuard._settle

        def spy(guard, st, rec, pt, ct):
            observations.append("settle")
            raw = json.dumps([r for _, r in self.responses()])
            for token in ("assessment", "finish_reason", "prompt_tokens",
                          str(self.usage_in + self.usage_out)):
                self.assertIn(token, raw, "full raw response must precede settlement")
            return original(guard, st, rec, pt, ct)

        return spy

    def _success_response(self):
        test = self

        class Response:
            status_code = 200
            ok = True
            headers = {}

            def json(self):
                pt, ct = test.usage_in, test.usage_out
                return {"choices": [{"message": {"content": "assessment"},
                                     "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": pt, "completion_tokens": ct,
                                  "total_tokens": pt + ct}}
        return Response

    def _capture_send(self, test, expected_state="sent_ambiguous",
                      response=None, exception=None):
        """Build a requests.post side_effect asserting the full actualHTTP
        contract and the pre-send durable intent."""
        def send(url, **kwargs):
            m = test.manifest
            req = m.get("request") or {  # contrast preflight shape
                "logical_payload_sha256": m["payload"]["sha256"],
                "task": m["future_experiment"]["distinct_stable_task"]}
            payload = kwargs["json"]
            # payload identity: sorted compact JSON SHA of the ACTUAL payload
            digest = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False).encode()).hexdigest()
            test.assertEqual(digest, req["logical_payload_sha256"],
                             "HTTP payload differs from pinned logical payload")
            test.assertEqual(kwargs["timeout"], (15, 300))
            test.assertFalse(kwargs["allow_redirects"])
            test.assertEqual(url, m["client"]["endpoint"])
            test.assertIn(kwargs["headers"]["Authorization"].split()[-1], KEYS)
            test.assertEqual(payload["model"], "gemini-3.8-flash")
            test.assertEqual(payload["temperature"], 0.1)
            test.assertEqual(payload["max_tokens"], 4096)
            test.assertEqual(payload["reasoning_effort"], "low")
            blobs = re.findall(r"data:image/png;base64,([A-Za-z0-9+/=]+)",
                               json.dumps(payload))
            test.assertEqual(len(blobs), 2, "exactly two full images")
            expected = [p["render_sha256"] for p in m["pages"]]  # both shapes
            for b64, want in zip(blobs, expected, strict=True):
                test.assertEqual(hashlib.sha256(base64.b64decode(b64)).hexdigest(),
                                 want, "image order/bytes must match manifest")
            # intent (kind-tagged JSON) exists on disk BEFORE the post
            test.assertTrue(test.intents(),
                            "fsynced request intent must exist pre-send")
            intent = test.intents()[-1][1]
            test.assertEqual(Decimal(intent["aggregate_tokens"]),
                             test.OWN_AT_HTTP[0])
            test.assertAlmostEqual(float(intent["aggregate_spend"]),
                                   float(test.OWN_AT_HTTP[1]), places=9)
            # own ledger at HTTP: ONLY its own full reservation held;
            # prior totals live in the returned aggregate, not this ledger
            st = test.ledger()
            self.assertEqual(st["totals"]["tokens"], test.OWN_RES[0])
            self.assertAlmostEqual(st["totals"]["spend"],
                                   float(test.OWN_RES[1]), places=9)
            atts = [a for t in st["tasks"].values() for a in t["attempts"]]
            test.assertEqual(len(atts), 1)
            test.assertEqual(atts[0]["state"], expected_state)
            test.assertEqual(atts[0]["reserved_tokens"], test.OWN_RES[0])
            test.assertAlmostEqual(atts[0]["reserved_cost"],
                                   float(test.OWN_RES[1]), places=9)
            if exception is not None:
                raise exception
            return (response or test._success_response())()
        return send

    # ---------- prepare mode ----------

    def test_prepare_validates_and_initializes_fixed_run_zero_http(self):
        result = self.prepare()
        self.assertEqual(self.run_dir.name, RUN_NAME)
        st = self.ledger()
        self.assertEqual(st["tasks"], {}, "prepare initializes 0 attempts")
        self.assertEqual(st["totals"], {"tokens": 0, "spend": 0},
                         "own H2 ledger must not store H1 totals")
        self.assertTrue((self.run_dir / ".established").exists())
        flat = list(_flatten(result))
        self.assertIn("aggregate", flat, "result must expose aggregate")
        self.assertIn(PRIOR_TOKENS, flat,
                      "aggregate must reflect all five prior ledgers combined")
        self.assertAlmostEqual(result["aggregate"]["prior_spend"], float(PRIOR_SPEND), places=9)
        self.assertTrue(any(RUN_NAME in str(v) for v in flat),
                      "result must expose the runtime path")

    # ---------- adversarial rejections, all before HTTP ----------

    def assert_denied_before_http(self, post, prepare_first=False):
        self.assertEqual(post.call_count, 0, "denial must be before HTTP")
        if (self.run_dir / "state.json").exists():
            st = self.ledger()
            self.assertEqual(st["totals"]["tokens"], 0,
                             "no reservation on denial")

    def test_prior_ledger_rejections_before_http(self):
        cases = [
            ("hash drift",
             lambda st: st["totals"].__setitem__("tokens",
                                                 st["totals"]["tokens"] + 1)),
            ("malformed", None),  # raw garbage, re-pinned
            ("negative totals",
             lambda st: st["totals"].__setitem__("tokens", -5)),
        ]
        for label, mutate in cases:
            with self.subTest(label):
                target = self.prior_tmp / PRIOR_RUNS[0] / "state.json"
                pristine = target.read_bytes()
                if mutate is None:
                    target.write_text("{not json")
                else:
                    st = json.loads(pristine)
                    mutate(st)
                    target.write_text(json.dumps(st, indent=1))
                # re-pin so ONLY the mutated property is under test
                self.repin(PRIOR_RUNS[0])
                with patch.object(zai_client.requests, "post") as post:
                    with self.assertRaises(self.fail_closed):
                        self.execute(send=True)
                    self.assert_denied_before_http(post)
                target.write_bytes(pristine)
                self.repin(PRIOR_RUNS[0])

    def _prior_entries(self):
        """Pinned prior entries from either manifest shape."""
        m = self.manifest
        if "aggregate_budget" in m:
            return m["aggregate_budget"]["validated_prior_runs"]
        return m["six_ledgers_actual"]["paths_and_sha256"]

    def repin(self, name):
        p = self.prior_tmp / name / "state.json"
        for e in self._prior_entries():
            if e["path"] == str(p):
                e["sha256"] = sha(p)
        self.manifest_path.write_text(json.dumps(self.manifest, indent=1))

    def _inflate_tokens(self, st, extra=40000):
        att = next(iter(st["tasks"].values()))["attempts"][0]
        att["usage"]["prompt_tokens"] += extra
        att["usage"]["total_tokens"] += extra
        self._recompute_totals(st)

    def _inflate_spend(self, st):
        # raise the input rate of the eml attempt: spend overflows the 0.20
        # global ceiling while tokens stay under 98304
        att = next(iter(st["tasks"].values()))["attempts"][0]
        att["rates"]["input_per_1k"] = 0.01
        self._recompute_totals(st)

    def _recompute_totals(self, st):
        tokens, spend = 0, Decimal("0")
        for t in st["tasks"].values():
            for a in t.get("attempts", []):
                u = a.get("usage")
                r = a["rates"]
                if u:
                    tokens += u["total_tokens"]
                    spend += (Decimal(str(u["prompt_tokens"])) / 1000
                              * Decimal(str(r["input_per_1k"]))
                              + Decimal(str(u["completion_tokens"])) / 1000
                              * Decimal(str(r["output_per_1k"])))
        st["totals"] = {"tokens": tokens, "spend": float(spend)}

    def test_global_token_overflow_denied_before_http(self):
        self.rewrite_valid_prior(self._inflate_tokens)
        projected = self.projected_tokens()
        self.assertGreater(projected, 98304, "setup must exceed token ceiling")
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True)
            self.assert_denied_before_http(post)

    def test_global_spend_overflow_denied_before_http(self):
        self.rewrite_valid_prior(self._inflate_spend)
        projected = self.projected_tokens()
        self.assertLessEqual(projected, 98304,
                             "token ceiling must NOT be the denial cause")
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True)
            self.assert_denied_before_http(post)

    def rewrite_valid_prior(self, mutate):
        p = self.prior_tmp / PRIOR_RUNS[0] / "state.json"
        st = json.loads(p.read_text())
        mutate(st)
        p.write_text(json.dumps(st, indent=1))
        self.repin(PRIOR_RUNS[0])

    def projected_tokens(self):
        total = 0
        for n in PRIOR_RUNS:
            st = json.loads((self.prior_tmp / n / "state.json").read_text())
            total += st["totals"]["tokens"]
        return total + RES_TOKENS

    def test_manifest_source_and_identity_rejections_before_http(self):
        def bad_pdf(m):
            m["source_pdf"]["sha256"] = "0" * 64

        def bad_prompt(m):
            m["prompt"]["sha256"] = "0" * 64

        def bad_endpoint(m):
            m["client"]["endpoint"] = "https://evil.example.invalid/v1"

        def bad_identity(m):
            m["request"]["logical_payload_sha256"] = "1" * 64

        def swapped_order(m):
            pages = m["pages"]
            pages[0]["render_sha256"], pages[1]["render_sha256"] = \
                pages[1]["render_sha256"], pages[0]["render_sha256"]
            m["payload_identity"]["identity_inputs"]["image_render_sha256s"] = \
                [p["render_sha256"] for p in pages]

        def bad_count_status(m):
            m["token_count"]["status_code"] = 500

        def bad_count_tokens(m):
            m["token_count"]["native"] = -1

        def bad_count_zero(m):
            m["token_count"]["non_generating_calls"] = 0

        def bad_receipt_sha(m):
            m["token_count"]["receipt_sha256"] = "2" * 64

        def bad_receipt_identity(m):
            m["token_count"]["request_identity"] = "3" * 64

        for label, mutate in [
                ("source pdf hash", bad_pdf), ("prompt hash", bad_prompt),
                ("endpoint", bad_endpoint), ("payload identity", bad_identity),
                ("image order hash swap", swapped_order),
                ("count status not 200", bad_count_status),
                ("count negative", bad_count_tokens),
                ("count calls not positive", bad_count_zero),
                ("receipt sha", bad_receipt_sha),
                ("receipt identity", bad_receipt_identity)]:
            with self.subTest(label):
                p = self.tampered_manifest(mutate, f"bad-{label}.json")
                with patch.object(zai_client.requests, "post") as post:
                    with self.assertRaises(self.fail_closed):
                        self.execute(send=True, manifest_path=p)
                    self.assert_denied_before_http(post)

    def test_own_ledger_corrupt_and_negative_denied_before_http(self):
        self.prepare()
        for label, text in [("corrupt", "{not json"),
                            ("negative", None)]:
            with self.subTest(label):
                path = self.run_dir / "state.json"
                pristine = path.read_bytes()
                if text is None:
                    st = json.loads(pristine)
                    st["totals"]["tokens"] = -1
                    path.write_text(json.dumps(st, indent=1))
                else:
                    path.write_text(text)
                with patch.object(zai_client.requests, "post") as post:
                    with self.assertRaises(self.fail_closed):
                        self.execute(send=True)
                    self.assertEqual(post.call_count, 0)
                path.write_bytes(pristine)

    # ---------- send mode: actual HTTP boundary ----------

    def test_prepare_then_send_aggregates_held_and_replays_zero_http(self):
        self.prepare()
        observations = []
        with patch.object(RequestGuard, "_settle",
                          self.settlement_spy(observations)), \
                patch.object(zai_client.requests, "post",
                             side_effect=self._capture_send(self)) as post:
            result = self.execute(send=True)
            self.assertEqual(post.call_count, 1, "exactly one HTTP send")
            self.assertIn("settle", observations)
        st = self.ledger()
        atts = [a for t in st["tasks"].values() for a in t["attempts"]]
        self.assertEqual(len(atts), 1, "max one attempt")
        self.assertEqual(atts[0]["state"], "completed")
        self.assertEqual(st["totals"]["tokens"], 7632)
        self.assertAlmostEqual(
            st["totals"]["spend"],
            float(Decimal("0.00075") * Decimal("7.532")
                  + Decimal("0.00375") * Decimal("0.1")), places=9)
        flat = list(_flatten(result))
        self.assertIn("aggregate", flat)
        self.assertIn(SETTLED_TOKENS, flat,
                      "returned aggregate must be the combined sum")
        self.assertAlmostEqual(float(SETTLED_SPEND),
                               max(float(v) for v in flat
                                   if isinstance(v, float) and 0.15 < v < 0.25),
                               places=9)
        # full raw response preserved: body JSON, text, usage, finish reason
        self.assertTrue(self.responses(), "raw response receipt required")
        raw = "\n".join(f.read_text() for f, _ in self.responses())
        for token in ('"finish_reason"', "assessment", "7632", "prompt_tokens"):
            self.assertIn(token, raw, f"response receipt missing {token}")
        self.assert_no_key_secrets()
        # replay: zero HTTP, ledger byte-identical
        before = (self.run_dir / "state.json").read_bytes()
        with patch.object(zai_client.requests, "post") as post:
            replay = self.execute(send=True)
            self.assertEqual(post.call_count, 0, "cache replay must not resend")
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before)
        self.assertIn("replayed", list(_flatten(replay)))

    def test_read_timeout_keeps_own_full_cap_and_byte_identical_reopen(self):
        self.prepare()
        observations = []
        with patch.object(RequestGuard, "_settle",
                          self.settlement_spy(observations)), \
                patch.object(zai_client.requests, "post",
                             side_effect=self._capture_send(
                                 self,
                                 exception=zai_client.requests.ReadTimeout(
                                     "unavailable"))) as post:
            result = self.execute(send=True)
            self.assertEqual(post.call_count, 1)
        self.assertIn("ambiguous", list(_flatten(result)))
        st = self.ledger()
        self.assertEqual(st["totals"]["tokens"], OWN_TOKENS,
                         "unknown must retain the FULL own reservation")
        self.assertAlmostEqual(st["totals"]["spend"], float(RES_SPEND), places=9)
        self.assertTrue(self.responses(), "raw exception receipt required")
        self.assert_no_key_secrets()
        # byte-identical reopen, zero HTTP
        before_reopen = (self.run_dir / "state.json").read_bytes()
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True)
            self.assertEqual(post.call_count, 0, "no resend after ambiguity")
        after = self.ledger()
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before_reopen)
        self.assertEqual(after["totals"]["tokens"], OWN_TOKENS)
        self.assertAlmostEqual(after["totals"]["spend"], float(RES_SPEND), places=9)

    def test_503_keeps_own_full_cap_and_byte_identical_reopen(self):
        self.prepare()

        class Bad:
            status_code = 503
            ok = False
            headers = {}

            def json(self):
                return {"error": {"message": "overloaded"}}
        observations = []
        with patch.object(RequestGuard, "_settle",
                          self.settlement_spy(observations)), \
                patch.object(zai_client.requests, "post",
                             side_effect=self._capture_send(
                                 self, response=Bad)) as post:
            result = self.execute(send=True)
            self.assertEqual(post.call_count, 1)
        self.assertIn("ambiguous", list(_flatten(result)))
        self.assertEqual(self.ledger()["totals"]["tokens"], OWN_TOKENS)
        before_reopen = (self.run_dir / "state.json").read_bytes()
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True)
            self.assertEqual(post.call_count, 0)
        after = self.ledger()
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before_reopen)
        self.assertEqual(after["totals"]["tokens"], OWN_TOKENS)
        self.assertAlmostEqual(after["totals"]["spend"], float(RES_SPEND), places=9)

    def test_max1_no_resend_after_unknown_even_with_fresh_manifest(self):
        self.prepare()
        with patch.object(zai_client.requests, "post",
                          side_effect=self._capture_send(
                              self,
                              exception=zai_client.requests.ReadTimeout("x"))):
            self.execute(send=True)
        self.manifest_path.write_text(json.dumps(self.manifest, indent=1))
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True)
            self.assertEqual(post.call_count, 0)
        self.assertEqual(self.ledger()["totals"]["tokens"], OWN_TOKENS)


    def test_late_prior_drift_denied_at_actual_pre_send(self):
        real = zai_client.chat_detailed
        def changed(*args, **kwargs):
            prior = self.prior_tmp / PRIOR_RUNS[0] / "state.json"
            prior.write_text(prior.read_text() + "\n")
            return real(*args, **kwargs)
        with patch.object(zai_client, "chat_detailed", side_effect=changed), \
                patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True)
            self.assertEqual(post.call_count, 0)
        self.assertEqual(self.ledger()["totals"]["tokens"], RES_TOKENS)

    def test_all_key_429_defers_and_reopen_does_zero_http(self):
        class Limited:
            status_code = 429
            ok = False
            headers = {"Retry-After": "900"}
            def json(self):
                return {"error": {"message": "quota " + KEYS[1]}}
        with patch.object(zai_client.requests, "post", return_value=Limited()) as post:
            result = self.execute(send=True)
            self.assertEqual(post.call_count, len(KEYS))
        self.assertTrue(result["result"]["deferred"])
        self.assertEqual(result["aggregate"]["tokens"], PRIOR_TOKENS)
        import time
        self.assertGreaterEqual(result["result"]["retry_at"], time.time() + 899)
        self.assertEqual(self.ledger()["totals"]["tokens"], 0)
        self.assert_no_key_secrets()
        with patch.object(zai_client.requests, "post") as post:
            again = self.execute(send=True)
            self.assertTrue(again["result"]["deferred"])
            self.assertEqual(post.call_count, 0)

    def test_dispatch_lock_contention_does_not_initialize_or_send(self):
        import fcntl
        lock = self.root / (RUN_NAME + ".dispatch.lock")
        with lock.open("a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(zai_client.requests, "post") as post:
                with self.assertRaises(self.fail_closed):
                    self.execute(send=True)
                self.assertEqual(post.call_count, 0)
                self.assertFalse(self.run_dir.exists())

    # ---------- contrast profile regressions (actualHTTP, mocked post) ----------

    def test_unknown_profile_denied_before_state_mutation_or_http(self):
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True, profile="contrastive")
            self.assertEqual(post.call_count, 0)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         ["manifest.json", "prior"],
                         "no run dir may be created for an unknown profile")

    def test_contrast_prepare_zero_http_then_send_settle_and_replay(self):
        self.enable_contrast()
        # prepare: zero HTTP, own ledger 0 attempts, combined aggregate
        result = self.execute(send=False, profile="contrast")
        with patch.object(zai_client.requests, "post") as post:
            self.execute(send=False, profile="contrast")
            self.assertEqual(post.call_count, 0)
        self.assertEqual(self.run_dir.name, self.CONTRAST_RUN)
        st = self.ledger()
        self.assertEqual(st["tasks"], {})
        flat = list(_flatten(result))
        self.assertIn(self.CONTRAST_PRIOR_TOKENS, flat)
        self.assertAlmostEqual(float(self.CONTRAST_PRIOR_SPEND),
                               flat[flat.index("prior_spend") + 1], places=9)
        # send: own ledger holds ONLY 14336/0.02304 at HTTP; combined 96857
        observations = []
        with patch.object(RequestGuard, "_settle",
                          self.settlement_spy(observations)), \
                patch.object(zai_client.requests, "post",
                             side_effect=self._capture_send(self)) as post:
            sent = self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 1)
        self.assertIn("settle", observations)
        # payload provenance: contrast prompt + BOTH full original PNGs are
        # asserted inside _capture_send against self.manifest (contrast)
        st = self.ledger()
        atts = [a for t in st["tasks"].values() for a in t["attempts"]]
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0]["state"], "completed")
        self.assertEqual(st["totals"]["tokens"], 7858)  # 7758 + 100
        self.assertAlmostEqual(st["totals"]["spend"],
                               float(Decimal("0.00075") * Decimal("7.758")
                                     + Decimal("0.00375") * Decimal("0.1")),
                               places=9)
        flat = list(_flatten(sent))
        self.assertIn("aggregate", flat)
        self.assertIn(90379, flat, "combined aggregate after settlement")
        self.assertAlmostEqual(
            float(self.CONTRAST_PRIOR_SPEND + Decimal("0.0058185")
                  + Decimal("0.000375")),
            max(float(v) for v in flat
                if isinstance(v, float) and 0.16 < v < 0.20), places=9)
        self.assert_no_key_secrets()
        # cache replay: zero HTTP, byte-identical ledger
        before = (self.run_dir / "state.json").read_bytes()
        with patch.object(zai_client.requests, "post") as post:
            replay = self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 0)
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before)
        self.assertIn("replayed", list(_flatten(replay)))

    def test_contrast_ambiguous_keeps_14336_and_replay_zero_http(self):
        self.enable_contrast()
        with patch.object(zai_client.requests, "post",
                          side_effect=self._capture_send(
                              self,
                              exception=zai_client.requests.ReadTimeout(
                                  "unavailable"))) as post:
            result = self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 1)
        self.assertIn("ambiguous", list(_flatten(result)))
        st = self.ledger()
        self.assertEqual(st["totals"]["tokens"], 14336)
        self.assertAlmostEqual(st["totals"]["spend"], 0.02304, places=9)
        before = (self.run_dir / "state.json").read_bytes()
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 0)
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before)

    def test_contrast_malformed_sixth_prior_denied_before_http(self):
        self.enable_contrast()
        # understate the completed original H2 ledger and re-pin so ONLY
        # the understatement is under test
        p = self.prior_tmp / "h2-cmm-run-001" / "state.json"
        st = json.loads(p.read_text())
        st["totals"]["tokens"] = 1
        p.write_text(json.dumps(st, indent=1))
        self.repin("h2-cmm-run-001")
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 0)

    def test_contrast_global_overflow_denied_before_http(self):
        self.enable_contrast()
        self.rewrite_valid_prior(self._inflate_tokens)
        projected = self.projected_tokens()
        self.assertGreater(projected, 98304)
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 0)

    def test_contrast_count_and_prompt_drift_denied(self):
        self.enable_contrast()
        def bad_receipt(m):
            m["token_count"]["receipt_sha256"] = "9" * 64
        def bad_prompt(m):
            m["prompt"]["sha256"] = "8" * 64
        for label, mutate in (("count receipt", bad_receipt),
                              ("prompt", bad_prompt)):
            with self.subTest(label):
                cm = copy.deepcopy(self.manifest)
                mutate(cm)
                p = self.root / f"contrast-bad-{label}.json"
                p.write_text(json.dumps(cm, indent=1))
                with patch.object(zai_client.requests, "post") as post:
                    with self.assertRaises(self.fail_closed):
                        self.execute(send=True, manifest_path=p,
                                     profile="contrast")
                    self.assertEqual(post.call_count, 0)

    def test_original_cache_replay_safe_after_contrast_exists(self):
        # original run completes for real (mocked HTTP) ...
        with patch.object(zai_client.requests, "post",
                          side_effect=self._capture_send(self)) as post:
            self.execute(send=True)
            self.assertEqual(post.call_count, 1)
        # ... then a legitimate contrast run is established in the SAME
        # state root; it must NOT trip the original unregistered-run denial
        self.enable_contrast()
        with patch.object(zai_client.requests, "post",
                          side_effect=self._capture_send(
                              self, exception=zai_client.requests.ReadTimeout("x"))) as post:
            held = self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 1)
        self.assertTrue(held["result"]["ambiguous"])
        self.assertEqual(self.ledger()["totals"]["tokens"], 14336)
        self.use_original_routing()
        before = (self.run_dir / "state.json").read_bytes()
        with patch.object(zai_client.requests, "post") as post:
            replay = self.execute(send=True)  # original profile default
            self.assertEqual(post.call_count, 0, "cached replay: zero HTTP")
        self.assertTrue(replay["result"]["replayed"])
        self.assertEqual(replay["aggregate"]["tokens"], 73342 + 7632 + 14336)
        self.assertAlmostEqual(replay["aggregate"]["spend"], 0.1832205, places=9)
        self.assertEqual((self.run_dir / "state.json").read_bytes(), before)
        # completed original remains replay-safe with contrast present:
        # no new HTTP send, no unregistered-run denial, no cap reset
        orig_st = json.loads((self.root / RUN_NAME / "state.json").read_text())
        self.assertEqual(orig_st["totals"]["tokens"], 7632,
                         "own ledger unchanged by contrast; replays stay cached")
        self.assert_no_key_secrets()

    def test_original_send_after_contrast_exists_sees_extra_liability(self):
        # contrast established first (fresh copy of the completed original)
        self.enable_contrast()
        with patch.object(zai_client.requests, "post") as post:
            r = self.execute(send=False, profile="contrast")
            self.assertEqual(post.call_count, 0)
        self.assertEqual(r["aggregate"]["tokens"], 96857,
                         "six priors + full 14336 reservation")
        self.assertAlmostEqual(r["aggregate"]["spend"], 0.18902175, places=9)
        # original prepare in the same root must NOT silently drop the
        # contrast run dir (registered) nor its (zero) totals
        self.use_original_routing()
        orig = self.execute(send=False)  # original profile default
        self.assertEqual(orig["aggregate"]["prior_tokens"], PRIOR_TOKENS)


    def test_contrast_shadow_fields_and_schema_denied_before_mutation(self):
        self.enable_contrast()
        for key, value in (("request", {}), ("aggregate_budget", {}),
                           ("schema", "h2-cmm-request/1")):
            with self.subTest(key=key):
                bad = copy.deepcopy(self.manifest)
                bad[key] = value
                path = self.root / (key + "-shadow.json")
                path.write_text(json.dumps(bad))
                with patch.object(zai_client.requests, "post") as post:
                    with self.assertRaises(self.fail_closed):
                        self.execute(send=True, manifest_path=path, profile="contrast")
                    self.assertEqual(post.call_count, 0)
                    self.assertFalse(self.run_dir.exists())

    def test_contrast_reservation_declaration_drift_denied(self):
        self.enable_contrast()
        for key, value in (("max_output_tokens", 8192),
                           ("max_cost_bearing_attempts", 2),
                           ("shadow_spend", 0)):
            with self.subTest(key=key):
                bad = copy.deepcopy(self.manifest)
                bad["proposed_reservation"][key] = value
                path = self.root / (key + "-policy.json")
                path.write_text(json.dumps(bad))
                with patch.object(zai_client.requests, "post") as post:
                    with self.assertRaises(self.fail_closed):
                        self.execute(send=True, manifest_path=path, profile="contrast")
                    self.assertEqual(post.call_count, 0)
                    self.assertFalse(self.run_dir.exists())

    def test_other_registered_run_missing_ledger_denied(self):
        other = self.root / self.CONTRAST_RUN
        other.mkdir()
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True)
            self.assertEqual(post.call_count, 0)
            self.assertFalse(self.run_dir.exists())

    def test_contrast_spend_overflow_with_tokens_under_cap_denied(self):
        self.enable_contrast()
        self.rewrite_valid_prior(self._inflate_spend)
        self.assertLessEqual(self.projected_tokens(), 98304)
        with patch.object(zai_client.requests, "post") as post:
            with self.assertRaises(self.fail_closed):
                self.execute(send=True, profile="contrast")
            self.assertEqual(post.call_count, 0)


if __name__ == "__main__":
    unittest.main()
