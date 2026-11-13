"""Offline tests for the opt-in single-HTTP native detailed transport.

Mocked HTTP only (gemini_client.requests.post); fresh fixtures only; no
network, no real keys, no provider/live/frozen effects, no wiring.
"""
import json
import unittest
from datetime import datetime, timedelta, timezone
UTC = timezone.utc
from email.utils import format_datetime
from unittest import mock

import requests

import config
import gemini_client as gc

KEY = "SENTINEL-KEY-123"
MODEL = "gemini-flash-latest"
ENDPOINT = config.GEMINI_URL.format(model=MODEL, key=KEY)

USAGE = {"promptTokenCount": 10, "candidatesTokenCount": 5,
         "thoughtsTokenCount": 3, "totalTokenCount": 18}


def _resp(status=200, body=None, headers=None, text=None):
    resp = mock.Mock()
    resp.status_code = status
    resp.headers = headers or {}
    if text is None:
        text = json.dumps(body) if body is not None else "<html>oops</html>"
    resp.text = text
    if body is not None:
        resp.json.return_value = body
    else:
        resp.json.side_effect = ValueError("no json")
    return resp


def _stop_body(usage=None, parts=None, extra=None):
    body = {"candidates": [{"finishReason": "STOP", "content": {"role": "model",
                           "parts": parts or [{"text": "a"},
                               {"text": "b", "thought": True}, {"text": "c"}]}}],
            "usageMetadata": usage if usage is not None else dict(USAGE)}
    if extra:
        body.update(extra)
    return body


def _run(body=None, status=200, headers=None, text=None, pre_send=None):
    seen = {}

    def hook(payload, endpoint):
        seen["payload"] = payload
        seen["endpoint"] = endpoint

    resp = _resp(status=status, body=body, headers=headers, text=text)
    with mock.patch("gemini_client.requests.post", return_value=resp) as post:
        result = gc.native_chat_detailed(
            model=MODEL, api_key=KEY, prompt="p", max_tokens=64,
            images=[("image/png", "QUJD")],
            pre_send=pre_send or hook)
    return result, post, seen


class NativeChatDetailedTests(unittest.TestCase):
    def test_exact_native_body_endpoint_and_no_redirects(self):
        result, post, seen = _run(body=_stop_body())
        endpoint = post.call_args.args[0]
        self.assertEqual(endpoint, ENDPOINT)
        self.assertEqual(seen["endpoint"], endpoint)
        self.assertEqual(seen["payload"], post.call_args.kwargs["json"])
        self.assertIs(post.call_args.kwargs["allow_redirects"], False)
        post.assert_called_once()
        self.assertEqual(seen["payload"], {
            "contents": [{"role": "user", "parts": [
                {"text": "p"},
                {"inline_data": {"mime_type": "image/png", "data": "QUJD"}}]}],
            "generationConfig": {"temperature": 0.1,
                                 "maxOutputTokens": 64,
                                 "candidateCount": 1}})
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "stop")
        self.assertEqual(result["text"], "ac")  # thought part filtered
        self.assertEqual(result["usage"], {
            "prompt_tokens": 10, "thoughts_tokens": 3,
            "candidates_tokens": 5, "tool_use_tokens": 0,
            "total_tokens": 18, "completion_tokens": 8})
        self.assertEqual(result["usage_status"], "ok")
        self.assertNotIn(KEY, json.dumps(result, default=str))

    def test_pre_send_rejection_means_zero_http(self):
        post = mock.patch("gemini_client.requests.post")
        with post as p, self.assertRaises(RuntimeError):
            gc.native_chat_detailed(
                model=MODEL, api_key=KEY, prompt="p", max_tokens=64,
                images=[], pre_send=lambda payload, endpoint:
                    (_ for _ in ()).throw(RuntimeError("guard said no")))
        p.assert_not_called()

    def test_one_http_on_503_with_sanitized_diagnostics(self):
        result, post, _ = _run(status=503, text="<html>Service Unavailable</html>",
                               headers={"Retry-After": "5"})
        post.assert_called_once()  # one attempt, no fallbacks/retries
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["retry_after"], 5.0)
        self.assertIn("service unavailable",
                      result["diagnostics"]["body_preview"])
        self.assertNotIn(KEY, json.dumps(result, default=str))

    def test_network_failure_is_sanitized_and_single(self):
        leaky = requests.ConnectionError(f"boom {ENDPOINT}")
        with mock.patch("gemini_client.requests.post",
                        side_effect=leaky) as p, \
                self.assertRaises(requests.RequestException) as caught:
            gc.native_chat_detailed(
                model=MODEL, api_key=KEY, prompt="p", max_tokens=64,
                images=[], pre_send=lambda payload, endpoint: None)
        p.assert_called_once()
        self.assertNotIn(KEY, str(caught.exception))
        self.assertNotIn(":generateContent", str(caught.exception))

    def test_usage_failures_never_settle_as_success(self):
        bad_bodies = [
            _stop_body(usage={k: v for k, v in USAGE.items()
                              if k != "totalTokenCount"}),
            _stop_body(usage={**USAGE, "totalTokenCount": 19}),
            _stop_body(usage={**USAGE, "promptTokenCount": -1}),
            _stop_body(usage={**USAGE, "thoughtsTokenCount": True}),
            {"candidates": [{"finishReason": "STOP",
                             "parts": [{"text": "a"}]}]},
        ]
        for body in bad_bodies:
            result, _, _ = _run(body=body)
            self.assertFalse(result["ok"], body)
            self.assertIn(result["usage_status"], ("invalid", "missing"))
        kept = _run(body=_stop_body(
            usage={**USAGE, "totalTokenCount": 19}))[0]
        self.assertEqual(kept["usage_reported"]["totalTokenCount"], 19)

    def test_tool_use_tokens_stay_ambiguous(self):
        usage = {**USAGE, "toolUsePromptTokenCount": 7, "totalTokenCount": 25}
        result, _, _ = _run(body=_stop_body(usage=usage))
        self.assertEqual(result["usage_status"], "ambiguous")
        self.assertEqual(result["usage"]["tool_use_tokens"], 7)

    def test_truncated_refused_and_malformed_200_are_not_valid(self):
        truncated, _, _ = _run(body={"candidates": [
            {"finishReason": "MAX_TOKENS", "parts": [{"text": "half"}]}],
            "usageMetadata": dict(USAGE)})
        self.assertEqual(truncated["status"], "truncated")
        self.assertFalse(truncated["ok"])
        refused, _, _ = _run(body={"candidates": [], "promptFeedback":
                                   {"blockReason": "SAFETY"},
                                   "usageMetadata": dict(USAGE)})
        self.assertEqual(refused["status"], "refused")
        malformed, _, _ = _run(body={"nope": 1})
        self.assertEqual(malformed["status"], "malformed")
        self.assertFalse(malformed["ok"])
        nonjson, _, _ = _run(status=200, text="{truncated")
        self.assertEqual(nonjson["status"], "malformed")
        self.assertFalse(nonjson["ok"])
        self.assertIn("diagnostics", nonjson)

    def test_429_and_auth_normalize_without_dropping_generation(self):
        rate_limited, _, _ = _run(
            status=429,
            body={"error": {"status": "RESOURCE_EXHAUSTED", "details": [
                {"@type": "type.googleapis.com/google.rpc.RetryInfo",
                 "retryDelay": "2.83s"}]},
                  "candidates": [{"finishReason": "STOP",
                                  "parts": [{"text": "x"}]}],
                  "usageMetadata": dict(USAGE)})
        self.assertEqual(rate_limited["status"], "rate_limited")
        self.assertEqual(rate_limited["retry_after"], 2.83)
        self.assertFalse(rate_limited["ok"])
        self.assertEqual(rate_limited["usage_reported"]["candidatesTokenCount"], 5)
        self.assertEqual(rate_limited["usage"]["candidates_tokens"], 5)
        auth, _, _ = _run(status=403, body={"error": {
            "status": "PERMISSION_DENIED"}})
        self.assertEqual(auth["status"], "auth_error")
        self.assertFalse(auth["ok"])

    def test_http_date_retry_after_is_honored(self):
        future = format_datetime(datetime.now(UTC)
                                 + timedelta(minutes=2))
        result, _, _ = _run(status=429, body={"error": {"status": "X"}},
                            headers={"Retry-After": future})
        self.assertIsNotNone(result["retry_after"])
        self.assertGreater(result["retry_after"], 0)

    def test_explicit_argument_validation(self):
        for kwargs in ({"max_tokens": 0}, {"max_tokens": -5},
                       {"max_tokens": True}, {"model": "gpt-4"},
                       {"api_key": ""}, {"prompt": ""}):
            base = {"model": MODEL, "api_key": KEY, "prompt": "p",
                    "max_tokens": 64, "images": [],
                    "pre_send": lambda payload, endpoint: None}
            base.update(kwargs)
            with self.assertRaises(ValueError):
                gc.native_chat_detailed(**base)
        with self.assertRaises(ValueError):
            gc.native_chat_detailed(model=MODEL, api_key=KEY, prompt="p",
                                    max_tokens=64, images=[],
                                    pre_send=None)


if __name__ == "__main__":
    unittest.main()
