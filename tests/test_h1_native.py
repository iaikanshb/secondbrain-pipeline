"""The native guarded transport inside RequestGuard: wiring + HTTP contract."""

import json

import os

import tempfile

import unittest

from pathlib import Path

from unittest import mock

import gemini_client

import h1_request as hr

import tempfile

import unittest

from unittest.mock import patch

import config

import gemini_client as gc

import h1_request as hr

from test_h1_native_guard import _resp, _stop_body, _usage


# ---- merged from test_h1_native_guard.py ----
KEY_A = "SENTINEL-KEY-A"


KEY_B = "SENTINEL-KEY-B"


MODEL = "gemini-flash-latest"


def _usage(pt=10, cand=6, thoughts=2, tool=0):
    usage = {"promptTokenCount": pt, "candidatesTokenCount": cand,
             "thoughtsTokenCount": thoughts,
             "totalTokenCount": pt + cand + thoughts + tool}
    if tool:
        usage["toolUsePromptTokenCount"] = tool
    return usage


def _stop_body(text="hello", usage=None):
    return {"candidates": [{"finishReason": "STOP",
                            "content": {"parts": [
                                {"text": text},
                                {"text": "thinking", "thought": True}]}}],
            "usageMetadata": usage if usage is not None else _usage()}


def _resp(status=200, body=None, headers=None, text=None):
    resp = mock.Mock()
    resp.status_code = status
    resp.ok = status == 200
    resp.headers = headers or {}
    if text is None:
        text = json.dumps(body) if body is not None else "<html>down</html>"
    resp.text = text
    if body is not None:
        resp.json.return_value = body
    else:
        resp.json.side_effect = ValueError("no json")
    return resp


def _429_body():
    return {"error": {"status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.RetryInfo",
         "retryDelay": "700.5s"}]}}


class NativeGuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, "state")
        self.clock = {"now": 1000.0}
        self.guard = self._guard()
        self.guard.bind_input_bound("t1", 100)

    def _guard(self):
        return hr.RequestGuard(
            self.state, rates={"input_per_1k": 0.5, "output_per_1k": 1.5},
            entitlement=True, max_attempts=2, token_ceiling=100000,
            spend_ceiling=100.0, source_manifest={"course": "cmm"},
            clock=lambda: self.clock["now"])

    def _native(self, keys=(KEY_A,), task="t1", **kw):
        return self.guard.gemini_request(
            "prompt text", task, list(keys), MODEL,
            images_b64=kw.pop("images", ["QUJD"]),
            max_tokens=kw.pop("max_tokens", 50),
            transport="native", **kw)

    def _ledger(self):
        with open(os.path.join(self.state, "state.json")) as fh:
            return json.load(fh)

    def _assert_no_keys(self):
        for path in Path(self.state).rglob("*"):
            if path.is_file():
                blob = path.read_text(errors="replace")
                self.assertNotIn(KEY_A, blob, path)
                self.assertNotIn(KEY_B, blob, path)

    def test_exact_native_payload_with_durable_reservation_at_http(self):
        observed = {}

        def post(endpoint, json=None, **kw):
            ledger = self._ledger()
            attempt = ledger["tasks"]["t1"]["attempts"][0]
            observed.update(state=attempt["state"],
                            reserved=attempt["reserved_tokens"],
                            endpoint=endpoint, payload=json, kw=kw)
            return _resp(body=_stop_body())

        with mock.patch("gemini_client.requests.post", side_effect=post):
            result = self._native()
        self.assertEqual(observed["state"], hr.SENT_AMBIGUOUS)
        self.assertGreater(observed["reserved"], 0)
        self.assertIn(":generateContent", observed["endpoint"])
        self.assertIn(KEY_A, observed["endpoint"])  # private actual URL
        self.assertNotIn(KEY_A, json.dumps(observed["payload"]))
        self.assertIs(observed["kw"]["allow_redirects"], False)
        self.assertEqual(observed["payload"], {
            "contents": [{"role": "user", "parts": [
                {"text": "prompt text"},
                {"inline_data": {"mime_type": "image/png",
                                 "data": "QUJD"}}]}],
            "generationConfig": {"temperature": 0.1,
                                 "maxOutputTokens": 50,
                                 "candidateCount": 1}})
        self.assertFalse(result["replayed"])
        self.assertEqual(result["text"], "hello")
        self.assertEqual(result["usage"]["prompt_tokens"], 10)
        self.assertEqual(result["usage"]["completion_tokens"], 8)  # +thoughts
        self.assertEqual(result["usage"]["total_tokens"], 18)
        self._assert_no_keys()

    def test_completed_cache_replay_is_zero_http(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())) as post:
            first = self._native()
            second = self._native()
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        post.assert_called_once()
        self.assertEqual(first["identity"], second["identity"])

    def test_native_identity_is_distinct_from_openai(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())):
            native = self._native()
        with mock.patch("zai_client.requests.post",
                        return_value=_resp(body={"choices": [
                            {"finish_reason": "stop",
                             "message": {"content": "hello"}}],
                            "usage": {"prompt_tokens": 10,
                                      "completion_tokens": 8,
                                      "total_tokens": 18}})):
            openai = self.guard.gemini_request(
                "prompt text", "t1", [KEY_A], MODEL,
                images_b64=["QUJD"], max_tokens=50)
        self.assertNotEqual(native["identity"], openai["identity"])

    def test_tampered_endpoint_denied_before_any_http(self):
        import types
        fake = types.SimpleNamespace(
            GEMINI_URL="https://evil.example/v1beta/models/"
                       "{model}:generateContent?key={key}")
        with mock.patch.object(gemini_client, "config", fake), \
                mock.patch("gemini_client.requests.post") as post:
            result = self._native()
        post.assert_not_called()
        self.assertTrue(result["ambiguous"])
        self.assertNotIn(KEY_A, result.get("error", ""))

    def test_unknown_503_held_and_restart_blocks_blind_resend(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=503)):
            result = self._native()
        self.assertTrue(result["ambiguous"])
        ledger = self._ledger()
        attempt = ledger["tasks"]["t1"]["attempts"][0]
        self.assertEqual(attempt["state"], hr.SENT_AMBIGUOUS)
        self.assertGreater(ledger["totals"]["tokens"], 0)  # liability kept
        restarted = self._guard()
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(hr.ReconcileRequired):
            restarted.gemini_request(
                "prompt text", "t1", [KEY_A], MODEL,
                images_b64=["QUJD"], max_tokens=50, transport="native")
        post.assert_not_called()
        restarted.reconcile("t1", result["identity"], None)
        self._assert_no_keys()

    def test_missing_usage_200_is_held_not_success(self):
        body = {"candidates": [{"finishReason": "STOP",
                                "content": {"parts": [{"text": "x"}]}}]}
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=body)):
            result = self._native()
        self.assertTrue(result["ambiguous"])
        self.assertIsNone(result["usage"])

    def test_all_keys_verified_429_defers_then_allows_fresh_cycle(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=429, body=_429_body(),
                                           headers={"Retry-After": "700"})) \
                as post:
            result = self._native(keys=[KEY_A, KEY_B])
        self.assertEqual(post.call_count, 2)
        self.assertTrue(result["deferred"])
        self.assertGreaterEqual(result["retry_at"],
                                self.clock["now"] + 700 - 1)
        # restart before the deadline: deferred, zero HTTP
        before = self._guard()
        with mock.patch("gemini_client.requests.post") as post:
            again = before.gemini_request(
                "prompt text", "t1", [KEY_A, KEY_B], MODEL,
                images_b64=["QUJD"], max_tokens=50, transport="native")
        post.assert_not_called()
        self.assertTrue(again["deferred"])
        # restart after the deadline: a fresh cycle may send
        self.clock["now"] = result["retry_at"] + 1
        after = self._guard()
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=_stop_body())) as post:
            done = after.gemini_request(
                "prompt text", "t1", [KEY_A, KEY_B], MODEL,
                images_b64=["QUJD"], max_tokens=50, transport="native")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(done["text"], "hello")
        ledger = self._ledger()
        quota = [a for a in ledger["tasks"]["t1"]["attempts"]
                 if a.get("kind") == "quota"]
        self.assertEqual(len(quota), 2)
        self.assertTrue(all(a["reserved_tokens"] == 0 and a["usage"] is None
                            for a in quota))
        self._assert_no_keys()

    def test_auth_invalid_key_rotates_and_zeroes_liability(self):
        responses = [_resp(status=401, body={"error": {
            "status": "PERMISSION_DENIED"}}),
            _resp(body=_stop_body())]
        with mock.patch("gemini_client.requests.post",
                        side_effect=responses) as post:
            result = self._native(keys=[KEY_A, KEY_B])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(result["text"], "hello")
        ledger = self._ledger()
        invalid = [a for a in ledger["tasks"]["t1"]["attempts"]
                   if a.get("kind") == "auth"]
        self.assertEqual(len(invalid), 1)
        self.assertEqual(invalid[0]["reserved_cost"], 0)

    def test_error_with_charged_candidates_is_not_free(self):
        # 429 WITH candidates/usage is an UNVERIFIED quota outcome: never
        # zeroed (that requires no_generation_verified), liability kept.
        body: dict = _429_body()
        body["candidates"] = [{"finishReason": "STOP",
                               "content": {"parts": [{"text": "x"}]}}]
        body["usageMetadata"] = _usage()
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=429, body=body)):
            result = self._native(keys=[KEY_A])
        self.assertFalse(result["ambiguous"])
        self.assertEqual(result["usage"]["total_tokens"], 18)
        ledger = self._ledger()
        self.assertGreater(ledger["totals"]["spend"], 0)  # NOT free

    def test_known_usage_overage_latches_even_on_truncated(self):
        body = {"candidates": [{"finishReason": "MAX_TOKENS",
                                "content": {"parts": [{"text": "half"}]}}],
                "usageMetadata": _usage(pt=5000, cand=50, thoughts=0)}
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(body=body)), \
                self.assertRaises(hr.GuardDenied):
            self._native()
        self.assertTrue(self._ledger()["overage_latch"])
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(hr.GuardDenied):
            self._native()
        post.assert_not_called()

    def test_attempt_cap_and_in_flight_concurrency(self):
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=503)), \
                self.assertRaises(hr.ReconcileRequired):
            self._native()
            self._native()  # in-flight ambiguous blocks concurrency
        ident = next(a["identity"] for a in
                     self._ledger()["tasks"]["t1"]["attempts"]
                     if a["state"] in hr.AMBIGUOUS_STATES)
        self.guard.reconcile("t1", ident, None)  # attempt 1 -> failed_unknown
        with mock.patch("gemini_client.requests.post",
                        return_value=_resp(status=503)):
            self._native()  # attempt 2 starts fresh, fails ambiguous
        ident = next(a["identity"] for a in
                     self._ledger()["tasks"]["t1"]["attempts"]
                     if a["state"] in hr.AMBIGUOUS_STATES)
        self.guard.reconcile("t1", ident, None)  # attempt 2 -> failed_unknown
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(hr.GuardDenied):
            self._native()  # attempt cap (2 counted) reached
        post.assert_not_called()

    def test_native_rejects_reasoning_effort_before_http(self):
        with mock.patch("gemini_client.requests.post") as post, \
                self.assertRaises(hr.GuardError):
            self.guard.gemini_request(
                "prompt text", "t1", [KEY_A], MODEL,
                images_b64=["QUJD"], max_tokens=50,
                reasoning_effort="low", transport="native")
        post.assert_not_called()

    def test_default_openai_transport_unchanged(self):
        with mock.patch("zai_client.requests.post",
                        return_value=_resp(body={"choices": [
                            {"finish_reason": "stop",
                             "message": {"content": "hello"}}],
                            "usage": {"prompt_tokens": 10,
                                      "completion_tokens": 8,
                                      "total_tokens": 18}})):
            result = self.guard.gemini_request(
                "prompt text", "t1", [KEY_A], MODEL,
                images_b64=["QUJD"], max_tokens=50)
        self.assertEqual(result["text"], "hello")
        self.assertFalse(result["replayed"])
        self._assert_no_keys()



# ---- merged from test_h1_native_contract.py ----
class NativeGuardBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.guard=hr.RequestGuard(self.tmp.name,rates={'input_per_1k':0.5,'output_per_1k':1.5},entitlement=True,max_attempts=2,token_ceiling=10000,spend_ceiling=100,source_manifest={'source':'fixture'})
        self.guard.bind_input_bound('task',100)
    def call(self):
        return self.guard.gemini_request('prompt','task',['SENTINEL'], 'gemini-flash-latest',max_tokens=20,images_b64=['QUJD'],transport='native')
    def test_shared_endpoint_change_after_reservation_is_denied(self):
        original_save=self.guard._save;changed=False
        def save(state):
            nonlocal changed
            original_save(state)
            if not changed and any(t.get('attempts') for t in state['tasks'].values()):
                config.GEMINI_URL='https://wrong.invalid/{model}:generateContent?key={key}';changed=True
        with patch.object(config,'GEMINI_URL',config.GEMINI_URL), patch.object(self.guard,'_save',side_effect=save), patch.object(gc.requests,'post',return_value=_resp(body=_stop_body())) as post:
            self.call()
        post.assert_not_called()
    def test_known_truncation_is_charged_failed_and_allows_bounded_next_attempt(self):
        truncated=_stop_body();truncated['candidates'][0]['finishReason']='MAX_TOKENS'
        with patch.object(gc.requests,'post',side_effect=[_resp(body=truncated),_resp(body=_stop_body())]) as post:
            first=self.call();self.assertFalse(first.get('ambiguous',False))
            second=self.call();self.assertEqual(second['text'],'hello')
        self.assertEqual(post.call_count,2)
    def test_charged_quota_overage_closes_guard(self):
        charged=_stop_body(usage=_usage(cand=30));charged['error']={'status':'RESOURCE_EXHAUSTED'}
        with patch.object(gc.requests,'post',return_value=_resp(status=429,body=charged)):
            with self.assertRaises(hr.GuardDenied):self.call()
        self.assertTrue(self.guard._load()['overage_latch'])

    def test_inconsistent_usage_cannot_hide_known_input_overage(self):
        partial = _stop_body(usage={'promptTokenCount': 120,
                                    'candidatesTokenCount': 1,
                                    'totalTokenCount': 1})
        with patch.object(gc.requests, 'post', return_value=_resp(body=partial)):
            with self.assertRaises(hr.GuardDenied):
                self.call()
        self.assertTrue(self.guard._load()['overage_latch'])
