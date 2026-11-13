#!/usr/bin/env python3
"""native_text_call must survive the output-ceiling stop that killed the
first CMM/BDA spine calls (HTTP 200, finishReason MAX_TOKENS, empty text).

A truncated 200 is retried once with double the budget, capped at 65536;
every other failure still raises immediately (no retry ladder).
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gemini_client  # noqa: E402


def _response(status: str, text: str = "") -> dict:
    return {"status_code": 200, "status": status, "text": text, "usage": {}}


class NativeTextCall(unittest.TestCase):
    def test_truncated_retries_once_with_double_budget(self):
        budgets, replies = [], [
            _response("truncated"), _response("stop", '{"ok": true}')]

        def fake(**kwargs):
            budgets.append(kwargs["max_tokens"])
            return replies.pop(0)

        with mock.patch.object(gemini_client, "native_chat_detailed", fake):
            text = gemini_client.native_text_call("prompt", max_tokens=1000)
        self.assertEqual(budgets, [1000, 2000])
        self.assertIn("ok", text)

    def test_truncation_retry_is_capped_at_65536(self):
        budgets, replies = [], [_response("truncated"), _response("truncated")]

        def fake(**kwargs):
            budgets.append(kwargs["max_tokens"])
            return replies.pop(0)

        with mock.patch.object(gemini_client, "native_chat_detailed", fake):
            with self.assertRaises(RuntimeError):
                gemini_client.native_text_call("prompt", max_tokens=40000)
        self.assertEqual(budgets, [40000, 65536])

    def test_other_failures_do_not_retry(self):
        calls = []

        def fake(**kwargs):
            calls.append(kwargs["max_tokens"])
            return {"status_code": 503, "status": "error", "text": None,
                    "usage": {}}

        with mock.patch.object(gemini_client, "native_chat_detailed", fake):
            with self.assertRaises(RuntimeError):
                gemini_client.native_text_call("prompt", max_tokens=1000)
        self.assertEqual(calls, [1000])


if __name__ == "__main__":
    unittest.main()
