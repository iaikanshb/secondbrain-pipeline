"""Offline integration tests: the slice's native assessment wired through
the accepted RequestGuard (slice run -> _native_request -> real
RequestGuard -> real gemini_client.native_chat_detailed, with mocked
count + HTTP post only).  Fresh temp fixtures; fake keys; no network.
"""
import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

import h1_request
import slice_assess

KEY_A = "SENTINEL-KEY-A"

POLICY = {
    "run_dir": "assessment-001",
    "rates_shadow": {"input_per_1k": 0.5, "output_per_1k": 1.5},
    "caps": {
        "max_cost_bearing_attempts": 2,
        "total_tokens": 100000,
        "spend_cap": 100.0,
        "max_input_tokens": 5000,
        "max_output_tokens": 64,
        "count_margin": {"absolute": 20, "fraction": 0.1},
    },
}


def _stop_body(text='{"verdicts": []}', pt=10, cand=6, thoughts=2):
    usage = {"promptTokenCount": pt, "candidatesTokenCount": cand,
             "thoughtsTokenCount": thoughts,
             "totalTokenCount": pt + cand + thoughts}
    return {"candidates": [{"finishReason": "STOP",
                            "content": {"parts": [
                                {"text": text},
                                {"text": "t", "thought": True}]}}],
            "usageMetadata": usage}


def _resp(status=200, body=None, headers=None):
    resp = mock.Mock()
    resp.status_code = status
    resp.ok = status == 200
    resp.headers = headers or {}
    resp.text = json.dumps(body) if body is not None else "<html>down</html>"
    if body is not None:
        resp.json.return_value = body
    else:
        resp.json.side_effect = ValueError("no json")
    return resp


def _429_body():
    return {"error": {"status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.RetryInfo",
         "retryDelay": "700.5s"}]}}


class SliceNativeWiringTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "slice")
        src = os.path.join(self.root, "src")
        os.makedirs(src)
        import pymupdf
        pdf_path = os.path.join(src, "small.pdf")
        doc = pymupdf.open()
        doc.new_page()
        doc.save(pdf_path)
        doc.close()
        with open(pdf_path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        with open(os.path.join(self.root, "slice-manifest.json"), "w") as fh:
            json.dump({"name": "t", "sources": [
                {"file": pdf_path, "document_sha256": digest,
                 "pages": [1]}]}, fh)
        self.research = os.path.join(tmp.name, "research")
        os.makedirs(self.research)
        with open(os.path.join(
                self.research, "phase1-slice-ledger-policy-v3.json"),
                "w") as fh:
            json.dump(POLICY, fh)
        for target, value in (("RESEARCH_ROOT", self.research),):
            patch = mock.patch.object(slice_assess, target, value)
            patch.start()
            self.addCleanup(patch.stop)
        keys_patch = mock.patch.object(slice_assess, "load_keys",
                                       return_value=[KEY_A])
        keys_patch.start()
        self.addCleanup(keys_patch.stop)
        self.count = mock.Mock(return_value={"total_tokens": 10})
        count_patch = mock.patch("gemini_client.count_gemini_tokens",
                                 self.count)
        count_patch.start()
        self.addCleanup(count_patch.stop)
        self.state_dir = os.path.join(self.root, "runs", "assessment-001")

    def _run(self, **kw):
        return slice_assess.run(self.root, dispatch=True,
                                transport="native", **kw)

    def _ledger(self):
        path = os.path.join(self.state_dir, "state.json")
        with open(path) as fh:
            return json.load(fh)

    def _assert_no_keys(self):
        for base in (os.path.join(self.root, "results"),
                     os.path.join(self.root, "runs")):
            for dirpath, _dirs, files in os.walk(base):
                for name in files:
                    with open(os.path.join(dirpath, name),
                              errors="replace") as fh:
                        blob = fh.read()
                    self.assertNotIn(KEY_A, blob, name)

    def test_reservation_exists_at_http_and_assessed(self):
        observed = {}

        def post(endpoint, json=None, **kw):
            ledger = self._ledger()
            task = next(iter(ledger["tasks"]))
            observed["state"] = ledger["tasks"][task]["attempts"][0]["state"]
            observed["endpoint"] = endpoint
            observed["payload"] = json
            return _resp(body=_stop_body())

        with mock.patch("gemini_client.requests.post", side_effect=post):
            out = self._run()
        record = out["pages"][0]
        self.assertEqual(record["status"], "assessed")
        self.assertEqual(observed["state"],
                         h1_request.SENT_AMBIGUOUS)
        self.assertIn(":generateContent", observed["endpoint"])
        self.assertNotIn(KEY_A, json.dumps(observed["payload"]))
        self.assertEqual(observed["payload"]["generationConfig"],
                         {"temperature": 0.1, "maxOutputTokens": 64,
                          "candidateCount": 1})
        self.assertEqual(record["usage"]["completion_tokens"], 8)
        self.count.assert_called_once()  # first version: exactly one count
        self._assert_no_keys()

    def test_source_mismatch_fails_closed_zero_api(self):
        manifest_path = os.path.join(self.root, "slice-manifest.json")
        with open(manifest_path) as fh:
            pdf = json.load(fh)["sources"][0]["file"]
        with open(pdf, "ab") as fh:
            fh.write(b"tampered")
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(ValueError):
            self._run()
        post.assert_not_called()
        self.count.assert_not_called()  # zero count, zero generation

    def test_exact_version_replay_is_zero_count_zero_generation(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())) as post:
            first = self._run()
            results = os.path.join(self.root, "results")
            live = os.path.join(results, first["pages"][0]["page_id"]
                                + ".json")
            with open(live) as fh:
                before = fh.read()
            second = self._run()
        self.assertEqual(first["pages"][0]["status"], "assessed")
        self.assertTrue(second["pages"][0]["replayed"])
        self.assertEqual(second["pages"][0]["status"], "assessed")
        self.assertEqual(post.call_count, 1)  # zero new generation
        self.count.assert_called_once()       # zero new count
        with open(live) as fh:
            self.assertEqual(before, fh.read())  # unchanged replay: no rewrite
        self._assert_no_keys()

    def test_changed_inputs_require_fresh_count(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())):
            self._run(model="gemini-flash-latest")
            self._run(model="gemini-flash-exp-other")
        self.assertEqual(self.count.call_count, 2)  # new version -> new count

    def test_pending_unknown_stops_resend_across_restart(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=503)):
            first = self._run()
        self.assertEqual(first["pages"][0]["status"], "blocked_unknown")
        with mock.patch("gemini_client.requests.post") as post:
            second = self._run()
        post.assert_not_called()  # unknown stops new send
        self.count.assert_called_once()  # durable bound reused: no recount
        self.assertEqual(second["pages"][0]["status"], "needs_reconcile")

    def test_deferred_is_not_assessed(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=429, body=_429_body(),
                                           headers={"Retry-After": "700"})):
            out = self._run()
        record = out["pages"][0]
        self.assertEqual(record["status"], "deferred")
        self.assertIsNone(record["text"])
        self.assertGreater(record["retry_at"], 0)
        self._assert_no_keys()

    def test_known_failed_is_not_cached(self):
        body = {"candidates": [{"finishReason": "MAX_TOKENS",
                                "content": {"parts": [{"text": "half"}]}}],
                "usageMetadata": {"promptTokenCount": 10,
                                  "candidatesTokenCount": 6,
                                  "thoughtsTokenCount": 0,
                                  "totalTokenCount": 16}}
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=body)) as post:
            first = self._run()
            second = self._run()
        self.assertEqual(first["pages"][0]["status"], "failed_known")
        # known failure is NEVER cached: the rerun is a fresh, honestly
        # reserved attempt (cap-bounded), not a replay, and never free
        self.assertEqual(post.call_count, 2)
        self.assertEqual(second["pages"][0]["status"], "failed_known")
        self.count.assert_called_once()  # durable bound reused: no recount
        cache_dir = os.path.join(self.state_dir, "cache")
        self.assertFalse(os.path.exists(cache_dir)
                         and os.listdir(cache_dir))

    def test_older_archive_evidence_is_preserved(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())):
            self._run()
        results = os.path.join(self.root, "results")
        page_id = next(n[:-len(".r0.json")] for n in sorted(os.listdir(results))
                       if n.endswith(".r0.json"))
        r0_path = os.path.join(results, page_id + ".r0.json")
        with open(r0_path) as fh:
            r0_before = json.load(fh)
        # a live pointer whose identity has NO guard proof is by definition
        # legacy: zero count/HTTP, bytes preserved, r0 archive untouched,
        # and reconciliation is demanded instead of any resend/overwrite
        tampered = dict(r0_before, status="blocked_unknown",
                        result_identity="different-identity")
        with open(os.path.join(results, page_id + ".json"), "w") as fh:
            json.dump(tampered, fh)
        self.count.reset_mock()  # only run 2's behaviour is under test
        with mock.patch("gemini_client.requests.post") as post:
            out = self._run()
        post.assert_not_called()
        self.count.assert_not_called()
        self.assertEqual(out["pages"][0]["status"],
                         "legacy_reconciliation_required")
        with open(os.path.join(results, page_id + ".json")) as fh:
            self.assertEqual(json.load(fh), tampered)  # raw preserved
        with open(r0_path) as fh:
            self.assertEqual(json.load(fh), r0_before)  # r0 never touched

    def test_latest_consumer_selects_newest_failure_across_rounds(self):
        from assess_prose_notes import _newest_result
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())):
            first = self._run()
        body = {"candidates": [{"finishReason": "MAX_TOKENS",
                                "content": {"parts": [{"text": "half"}]}}],
                "usageMetadata": {"promptTokenCount": 10,
                                  "candidatesTokenCount": 6,
                                  "thoughtsTokenCount": 0,
                                  "totalTokenCount": 16}}
        # a NEW exact version (round number alone can never force resend)
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=body)):
            second = self._run(model="gemini-flash-exp-other",
                               recovery_round=1)
        self.assertEqual(first["pages"][0]["status"], "assessed")
        self.assertEqual(second["pages"][0]["status"], "failed_known")
        newest = _newest_result(self.root, first["pages"][0]["page_id"])
        self.assertIsNotNone(newest)
        assert newest is not None  # narrowed for the open() below
        with open(newest) as fh:
            self.assertEqual(json.load(fh)["status"], "failed_known")

    def test_tampered_text_same_metadata_detected_and_preserved(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())):
            out = self._run()
        results = os.path.join(self.root, "results")
        page_id = out["pages"][0]["page_id"]
        live = os.path.join(results, page_id + ".json")
        with open(live) as fh:
            clean = json.load(fh)
        tampered = dict(clean, text='{"verdicts": []}TAMPERED')
        with open(live, "w") as fh:
            json.dump(tampered, fh)
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())):
            self._run()  # replay of the verified result
        with open(live) as fh:
            loaded = json.load(fh)
        loaded.pop("replayed", None)  # only the volatile flag may differ
        clean.pop("replayed", None)
        self.assertEqual(loaded, clean)  # pointer restored
        siblings = [n for n in os.listdir(results)
                    if n.startswith(page_id + ".r")]
        preserved = False
        for name in siblings:
            with open(os.path.join(results, name)) as fh:
                if json.load(fh) == tampered:
                    preserved = True
        self.assertTrue(preserved)  # tampered raw was never destroyed

    def test_concurrent_archive_append_never_overwrites(self):
        import threading
        results = os.path.join(self.root, "results")
        os.makedirs(results, exist_ok=True)
        errors = []

        def worker(i):
            try:
                slice_assess._persist_receipt(
                    results, "page-x",
                    {"page_id": "page-x", "attempt": i,
                     "status": "assessed", "text": f"attempt-{i}"})
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        archives = sorted(n for n in os.listdir(results)
                          if n.startswith("page-x.r"))
        self.assertEqual(len(archives), 8)  # every attempt preserved
        payloads = set()
        for name in archives:
            with open(os.path.join(results, name)) as fh:
                payloads.add(json.load(fh)["attempt"])
        self.assertEqual(len(payloads), 8)  # no overwrite, unique ordinals

    def test_legacy_receipt_without_guard_proof_zero_http(self):
        with open(os.path.join(self.root,
                               "slice-manifest.json")) as fh:
            digest = json.load(fh)["sources"][0]["document_sha256"]
        page_id = digest[:12] + "-p0001"
        results = os.path.join(self.root, "results")
        os.makedirs(results, exist_ok=True)
        legacy = os.path.join(results, page_id + ".json")
        with open(legacy, "w") as fh:
            json.dump({"page_id": page_id,
                       "result_identity": "not-in-any-ledger",
                       "text": "old raw"}, fh)
        with mock.patch("gemini_client.requests.post") as post:
            out = self._run()
        post.assert_not_called()
        self.count.assert_not_called()  # legacy: zero count, zero generation
        self.assertEqual(out["pages"][0]["status"],
                         "legacy_reconciliation_required")
        with open(legacy) as fh:
            self.assertEqual(json.load(fh)["text"], "old raw")  # preserved

    def test_thought_usage_settled_within_caps(self):
        self.count.return_value = {"total_tokens": 4003}  # fresh count+margin
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body(pt=4000))):
            out = self._run()
        record = out["pages"][0]
        self.assertEqual(record["status"], "assessed")
        self.assertEqual(record["usage"]["completion_tokens"], 8)
        self.assertGreater(self._ledger()["totals"]["tokens"], 0)
        self._assert_no_keys()


if __name__ == "__main__":
    unittest.main()
