#!/usr/bin/env python3
"""native_text_call must survive the output-ceiling stop that killed the
first CMM/BDA spine calls (HTTP 200, finishReason MAX_TOKENS, empty text).

A truncated 200 is retried once with double the budget, capped at 65536.
The free key rotation is the only lane, so a 429/503/401 cools that
(key, model) pair and the next key gets the call; every other failure
raises immediately.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import gemini_client  # noqa: E402


def _response(status: str, text: str = "", status_code: int = 200) -> dict:
    return {"status_code": status_code, "status": status, "text": text,
            "usage": {}, "retry_after": None}


class NativeTextCall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cooldowns = os.path.join(self.tmp.name, "key_cooldowns.json")
        gemini_client._LAST_KEY_USE.clear()
        gemini_client._KEY_USE_COUNT.clear()
        gemini_client._KEY_429_STREAK.clear()
        for patcher in (
            mock.patch.object(gemini_client, "COOLDOWN_FILE", cooldowns),
            mock.patch.object(gemini_client, "_get_keys",
                              lambda: list(self.keys)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.keys = ["free-key-1"]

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

        with (mock.patch.object(gemini_client, "native_chat_detailed", fake),
              self.assertRaises(RuntimeError)):
            gemini_client.native_text_call("prompt", max_tokens=40000)
        self.assertEqual(budgets, [40000, 65536])

    def test_other_failures_do_not_retry(self):
        calls = []

        def fake(**kwargs):
            calls.append(kwargs["max_tokens"])
            return _response("error", status_code=500)

        with (mock.patch.object(gemini_client, "native_chat_detailed", fake),
              self.assertRaises(RuntimeError)):
            gemini_client.native_text_call("prompt", max_tokens=1000)
        self.assertEqual(calls, [1000])

    def test_rate_limited_key_rotates_to_the_next_free_key(self):
        self.keys = ["free-key-1", "free-key-2"]
        seen = []

        def fake(**kwargs):
            seen.append(kwargs["api_key"])
            if kwargs["api_key"] == "free-key-1":
                return _response("rate_limited", status_code=429)
            return _response("stop", "second key answered")

        model = "gemini-4-hydrogen"
        with mock.patch.object(gemini_client, "native_chat_detailed", fake):
            text = gemini_client.native_text_call("prompt", model=model)
        self.assertEqual(text, "second key answered")
        self.assertEqual(seen, ["free-key-1", "free-key-2"])
        # the dry bucket is remembered so the next call skips it
        self.assertTrue(gemini_client._is_cooling_down("free-key-1", model))

    def test_explicit_key_never_rotates(self):
        seen = []

        def fake(**kwargs):
            seen.append(kwargs["api_key"])
            return _response("rate_limited", status_code=429)

        with (mock.patch.object(gemini_client, "native_chat_detailed", fake),
              self.assertRaises(RuntimeError)):
            gemini_client.native_text_call("prompt", api_key="pinned-key")
        self.assertEqual(seen, ["pinned-key"])


if __name__ == "__main__":
    unittest.main()
