"""Offline tests: the explicit opt-in guarded author request.

real prepare_author_request -> real RequestGuard (transport="native") ->
real gemini_client.native_chat_detailed with ONLY requests.post mocked.
Fresh temporary area/guard-state fixtures; fake key; no network, no
credentials, no live/frozen/course access.  The unguarded legacy _call is
asserted to NEVER run on this path.
"""
import base64
import hashlib
import json
import os
import tempfile
import unittest
from typing import Any
from unittest import mock

import author_prose_notes
import h1_request

KEY_A = "SENTINEL-KEY-A"
LONG_TEXT = ("## Unit note\n" + "The page develops the unit concept with "
             "definitions, a worked example and a check. ") * 3


def _load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _stop_body(text: str = LONG_TEXT, pt: int = 50, cand: int = 30,
               thoughts: int = 10) -> dict:
    usage = {"promptTokenCount": pt, "candidatesTokenCount": cand,
             "thoughtsTokenCount": thoughts,
             "totalTokenCount": pt + cand + thoughts}
    return {"candidates": [{"finishReason": "STOP",
                            "content": {"parts": [
                                {"text": text},
                                {"text": "t", "thought": True}]}}],
            "usageMetadata": usage}


def _resp(status: int = 200, body: dict | None = None,
          headers: dict | None = None) -> mock.Mock:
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


class GuardedAuthorRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.area = os.path.join(tmp.name, "area")
        src = os.path.join(self.area, "src")
        stage = os.path.join(self.area, "stage", "proposals", "unit-1")
        os.makedirs(src)
        os.makedirs(stage)
        import pymupdf
        pdf = os.path.join(src, "unit.pdf")
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "CMM unit page 1: definitions.")
        page = doc.new_page()
        page.insert_text((72, 72), "CMM unit page 2: worked example.")
        doc.save(pdf)
        doc.close()
        with open(pdf, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        with open(os.path.join(self.area, "course-manifest.json"), "w") as fh:
            json.dump({"schema": "secondbrain-whole-course/1", "sources": [
                {"document_sha256": digest, "file": pdf, "pages": [1, 2],
                 "page_count": 2}]}, fh)
        proposal = {"page_ids": [f"sha256:{digest}:p000001",
                                 f"sha256:{digest}:p000002"],
                    "title": "Unit 1", "source_name": "unit.pdf"}
        self.proposal_payload = proposal
        self.proposal_path = os.path.join(stage, "proposal.md")
        with open(self.proposal_path, "w") as fh:
            fh.write("---\ncourse: CMM\n---\n" + json.dumps(proposal))
        self.spec: dict[str, Any] = {"document_sha256": digest, "file": pdf,
                                     "pages": [1, 2], "page_count": 2}
        self.prepared = author_prose_notes.prepare_author_request(
            self.area, "unit-1")
        self.images = self.prepared["images"]
        self.state = os.path.join(tmp.name, "guard-state")

    def _guard(self, spend_ceiling: float = 100.0,
               token_ceiling: int = 100000,
               manifest: dict | None = None) -> h1_request.RequestGuard:
        return h1_request.RequestGuard(
            state_dir=self.state,
            rates={"input_per_1k": 0.5, "output_per_1k": 1.5},
            entitlement=True, max_attempts=2, token_ceiling=token_ceiling,
            spend_ceiling=spend_ceiling,
            source_manifest=manifest if manifest is not None else {
                "proposal_id": "unit-1",
                "page_ids": self.prepared["page_ids"],
                "source_pages": self.prepared["source_pages"]})

    def _guarded(self, guard: h1_request.RequestGuard | None = None,
                 input_bound: int = 400, output_cap: int = 512,
                 **kw: Any) -> dict:
        if guard is None:
            guard = self._guard()
        return author_prose_notes.guarded_author_request(
            self.area, "unit-1", guard, [KEY_A], "gemini-flash-latest",
            input_bound, output_cap, **kw)

    def test_exact_native_payload_settlement_and_no_legacy_call(
            self) -> None:
        prepared = self.prepared
        with mock.patch.object(author_prose_notes, "_call") as legacy, \
                mock.patch("gemini_client.requests.post",
                           return_value=_resp(body=_stop_body())) as post:
            observed: dict[str, Any] = {}

            def probe(endpoint: str, **kw: Any) -> mock.Mock:
                ledger = _load_json(os.path.join(self.state, "state.json"))
                attempt = next(iter(
                    ledger["tasks"].values()))["attempts"][0]
                observed.update(endpoint=endpoint, payload=kw.get("json"),
                                headers=kw.get("headers"),
                                state=attempt["state"])
                return _resp(body=_stop_body())

            post.side_effect = probe
            result = self._guarded()
        self.assertTrue(result["ok"])
        self.assertEqual(observed["state"], h1_request.SENT_AMBIGUOUS)
        self.assertIn(":generateContent", observed["endpoint"])
        self.assertNotIn(KEY_A, observed["endpoint"])  # header auth, no key URL
        self.assertEqual(observed["headers"].get("x-goog-api-key"), KEY_A)
        self.assertNotIn(KEY_A, json.dumps(observed["payload"]))
        self.assertEqual(observed["payload"]["generationConfig"],
                         {"temperature": 0.1, "maxOutputTokens": 512,
                          "candidateCount": 1})
        parts = observed["payload"]["contents"][0]["parts"]
        self.assertEqual(parts[0]["text"], prepared["prompt"])
        inline = [p["inline_data"] for p in parts if "inline_data" in p]
        self.assertEqual(inline, [
            {"mime_type": "image/png",
             "data": base64.b64encode(image).decode()}
            for image in self.images])
        self.assertEqual(result["usage"]["total_tokens"], 90)
        self.assertEqual(result["usage"]["completion_tokens"], 40)
        legacy.assert_not_called()  # guarded path never uses legacy _call

    def test_identical_cache_replay_zero_second_http(self) -> None:
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())) as post:
            first = self._guarded()
            second = self._guarded()
        self.assertTrue(first["ok"] and second["ok"])
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["identity"], second["identity"])
        self.assertEqual(first["text"], second["text"])
        post.assert_called_once()

    def test_spend_cap_denial_zero_http(self) -> None:
        with mock.patch.object(author_prose_notes, "_call") as legacy, \
                mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(h1_request.GuardDenied):
            self._guarded(self._guard(spend_ceiling=0.0001))
        post.assert_not_called()
        legacy.assert_not_called()

    def test_token_cap_denial_zero_http(self) -> None:
        with mock.patch.object(author_prose_notes, "_call") as legacy, \
                mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(h1_request.GuardDenied):
            self._guarded(self._guard(token_ceiling=500))
        post.assert_not_called()
        legacy.assert_not_called()

    def test_ambiguous_prior_attempt_zero_http(self) -> None:
        first: dict[str, Any] = {}
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=503)) as post, \
                self.assertRaises(h1_request.ReconcileRequired):
            first = self._guarded()
            self._guarded()  # unresolved prior attempt blocks the retry
        self.assertFalse(first["ok"])
        self.assertEqual(first["status"], "ambiguous")
        self.assertEqual(post.call_count, 1)  # unknown stops new sends
        ledger = _load_json(os.path.join(self.state, "state.json"))
        self.assertGreater(ledger["totals"]["tokens"], 0)  # liability held

    def test_changed_prompt_cannot_bypass_ambiguous_proposal(self) -> None:
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=503)) as post:
            first = self._guarded()
            self.assertFalse(first["ok"])
            payload = dict(self.proposal_payload)
            payload["title"] = "Unit 1 revised prompt"
            self.proposal_payload = payload
            with open(self.proposal_path, "w", encoding="utf-8") as fh:
                fh.write("---\ncourse: CMM\n---\n"
                         + json.dumps(payload))
            with self.assertRaises(h1_request.ReconcileRequired):
                self._guarded()
        post.assert_called_once()
        ledger = _load_json(os.path.join(self.state, "state.json"))
        attempts = next(iter(ledger["tasks"].values()))["attempts"]
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["state"], h1_request.SENT_AMBIGUOUS)

    def test_too_short_verified_result_is_not_ok_and_not_legacy(
            self) -> None:
        with mock.patch.object(author_prose_notes, "_call") as legacy, \
                mock.patch("gemini_client.requests.post",
                           return_value=_resp(
                               body=_stop_body(text="too short"))):
            result = self._guarded()
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "too_short")
        legacy.assert_not_called()

    def test_manifest_mismatch_fails_closed_before_transport(self) -> None:
        wrong_manifest = {
            "proposal_id": "unit-1",
            "page_ids": self.prepared["page_ids"],
            "source_pages": list(reversed(self.prepared["source_pages"])),
        }
        wrong = self._guard(manifest=wrong_manifest)
        with mock.patch.object(author_prose_notes, "_call") as legacy, \
                mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(ValueError):
            self._guarded(wrong)
        post.assert_not_called()
        legacy.assert_not_called()

    def test_durable_different_input_bound_refuses(self) -> None:
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())):
            self._guarded(input_bound=400)
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(ValueError):
            self._guarded(input_bound=500)
        post.assert_not_called()

    def test_parameter_validation_fails_closed(self) -> None:
        guard = self._guard()
        for kwargs in ({"input_bound": 0}, {"input_bound": -5},
                       {"output_cap": 0}, {"input_bound": True}):
            with mock.patch("gemini_client.requests.post") as post, \
                    self.assertRaises(ValueError):
                self._guarded(guard, **kwargs)
            post.assert_not_called()
        not_a_guard: Any = object()  # intentionally the wrong type
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(ValueError):
            author_prose_notes.guarded_author_request(
                self.area, "unit-1", not_a_guard, [KEY_A], "m", 400, 512)
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(ValueError):
            author_prose_notes.guarded_author_request(
                self.area, "unit-1", guard, [], "m", 400, 512)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
