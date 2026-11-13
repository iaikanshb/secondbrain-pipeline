"""Offline tests for zai_client.chat_detailed error diagnostics.

Mocks zai_client.requests.post only; NEVER uses the network. Verifies:
non-JSON 503 capture, body bound + truncation indicator, secret/URL
redaction, malformed/missing headers, unchanged JSON success shape,
unchanged legacy chat default payload/pre_send semantics, one send.
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

import zai_client


class FakeResp:
    def __init__(self, status_code=200, ok=True, body=None, text=None,
                 headers=None, json_raises=False):
        self.status_code = status_code
        self.ok = ok
        self._body = body
        self.text = text
        self.headers = headers or {}
        self._json_raises = json_raises

    def json(self):
        if self._json_raises:
            raise ValueError("not json")
        return self._body


def good_body(text="ok answer"):
    return {"choices": [{"message": {"content": text},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                      "total_tokens": 2}}


class ZaiDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"ZAI_API_KEY": "sk-diag-SECRET-KEY"})
        self.env.start()
        os.environ.pop("ZAI_URL", None)
        os.environ.pop("ZAI_MODEL", None)

    def tearDown(self):
        self.env.stop()

    # ---- non-JSON 503 diagnostics ----
    def test_nonjson_503_captured_with_redaction_and_bound(self):
        html = ("<html>503 Service Unavailable at https://api.z.ai/secret/path "
                "Bearer sk-diag-SECRET-KEY leaked</html>")
        resp = FakeResp(503, ok=False, text=html, json_raises=True,
                        headers={"Content-Type": "text/html",
                                 "X-Request-Id": "req-123"})
        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp) as p:
            d = zai_client.chat_detailed("hi")
        self.assertEqual(p.call_count, 1)  # one send, no retries
        self.assertFalse(d["ok"])
        self.assertIsNone(d["json"])
        self.assertIsNone(d["text"])
        diag = d["diagnostics"]
        self.assertEqual(diag["content_type"], "text/html")
        self.assertIsNone(diag["request_id"])
        self.assertTrue(diag["request_id_present"])
        self.assertNotIn("https://", diag["body_preview"])
        self.assertNotIn("sk-diag-SECRET-KEY", diag["body_preview"])
        self.assertIn("service unavailable", diag["body_preview"])
        self.assertNotIn("Bearer", diag["body_preview"])
        self.assertTrue(diag["body_omitted"])
        self.assertEqual(diag["body_bytes_total"], len(html))

    def test_body_preview_bounded_with_truncation_indicator(self):
        big = "x" * 5000 + "sk-diag-SECRET-KEY tail-leak"
        resp = FakeResp(503, ok=False, text=big, json_raises=True)
        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp):
            d = zai_client.chat_detailed("hi")
        diag = d["diagnostics"]
        self.assertLessEqual(len(diag["body_preview"]),
                             zai_client._DIAG_PREVIEW_LIMIT)
        self.assertTrue(diag["body_truncated"])
        self.assertNotIn("sk-diag-SECRET-KEY", diag["body_preview"])
        self.assertEqual(diag["body_bytes_total"], len(big))

    def test_malformed_and_missing_headers(self):
        resp = FakeResp(503, ok=False, text="oops", json_raises=True,
                        headers={"Content-Type": 123,  # non-string value
                                 "Retry-After": "soon"})  # malformed
        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp):
            d = zai_client.chat_detailed("hi")
        diag = d["diagnostics"]
        self.assertIsNone(diag["content_type"])
        self.assertIsNone(diag["request_id"])
        self.assertIsNone(d["retry_after"])  # malformed delay not guessed

    def test_no_headers_attribute_at_all(self):
        class Bare:
            status_code = 503
            ok = False
            text = "down"

            def json(self):
                raise ValueError("not json")
        resp = Bare()
        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp):
            d = zai_client.chat_detailed("hi")
        diag = d["diagnostics"]
        self.assertIsNone(diag["content_type"])
        self.assertNotIn("down", diag["body_preview"])

    def test_unknown_secrets_and_malformed_headers_are_not_echoed(self):
        for headers in (["unexpected"], {42: "secret", "X-Request-Id": "unknown-secret", "Server": "private"}):
            raw = "service unavailable password=novel-secret 不可用"
            resp = FakeResp(503, ok=False, text=raw, json_raises=True, headers=headers)
            with mock.patch.object(zai_client.requests, "post", return_value=resp):
                d = zai_client.chat_detailed("hi")
            self.assertNotIn("novel-secret", str(d["diagnostics"]))
            self.assertNotIn("unknown-secret", str(d["diagnostics"]))
            self.assertNotIn("private", str(d["diagnostics"]))
            self.assertEqual(d["diagnostics"]["body_bytes_total"], len(raw.encode()))

    # ---- JSON success shape unchanged ----
    def test_json_success_has_no_diagnostics_key_and_shape_stable(self):
        resp = FakeResp(200, ok=True, body=good_body(),
                        headers={"Content-Type": "application/json"})
        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp):
            d = zai_client.chat_detailed("hi")
        self.assertNotIn("diagnostics", d)
        self.assertEqual(set(d.keys()),
                         {"status_code", "ok", "json", "text",
                          "retry_after"})
        self.assertEqual(d["text"], "ok answer")

    # ---- legacy chat unchanged, default payload/pre_send, one send ----
    def test_legacy_chat_unchanged_and_default_payload(self):
        resp = FakeResp(200, ok=True, body=good_body("legacy ok"))
        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp) as p:
            self.assertEqual(zai_client.chat("hello"), "legacy ok")
        self.assertEqual(p.call_count, 1)
        self.assertEqual(p.call_args.args[0], zai_client.DEFAULT_URL)
        kwargs = p.call_args.kwargs
        # legacy chat keeps its redirect default; the guarded path passes
        # allow_redirects=False explicitly (verified in test_h1_request)
        self.assertIsInstance(kwargs["allow_redirects"], bool)
        self.assertEqual(kwargs["json"]["temperature"], 0.1)
        self.assertEqual(kwargs["json"]["max_tokens"], 4096)
        self.assertEqual(kwargs["json"]["model"], "glm-5.3-flash")

    def test_pre_send_payload_unchanged_and_called_once_before_send(self):
        seen = []
        resp = FakeResp(200, ok=True, body=good_body())

        def hook(payload, url):
            seen.append(dict(payload))

        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp):
            out = zai_client.chat_detailed("analyze", pre_send=hook)
        self.assertEqual(out["text"], "ok answer")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["messages"][0]["content"][0]["text"],
                         "analyze")

    def test_pre_send_raise_sends_nothing(self):
        resp = FakeResp(200, ok=True, body=good_body())

        def deny(payload, url):
            raise RuntimeError("deny")

        with mock.patch.object(zai_client.requests, "post",
                               return_value=resp) as p, \
                self.assertRaises(RuntimeError):
            zai_client.chat_detailed("hi", pre_send=deny)
        self.assertEqual(p.call_count, 0)


if __name__ == "__main__":
    unittest.main()
