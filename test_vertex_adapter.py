#!/usr/bin/env python3
"""test_vertex_adapter.py — regression tests for the Vertex AI ADC spillover,
sticky free-first key selection, thinkingBudget=0 token savings, and $15.00
hard spend cap.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import config
import gemini_client as gc
import request_ledger as rl
import zai_client


def _mock_resp(status: int = 200, body: dict | None = None) -> mock.Mock:
    resp = mock.Mock()
    resp.status_code = status
    resp.ok = status == 200
    resp.headers = {}
    if body is None and status == 200:
        body = {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": "Valid teaching note output." * 10}]},
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 1000,
                "candidatesTokenCount": 500,
                "thoughtsTokenCount": 0,
                "totalTokenCount": 1500,
            },
        }
    elif body is None:
        body = {"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota exceeded"}}
    resp.text = json.dumps(body)
    resp.json.return_value = body
    return resp


class VertexAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger_path = os.path.join(self.tmp.name, "ledger.jsonl")
        self.cooldown_path = os.path.join(self.tmp.name, "cooldowns.json")
        self.adc_path = os.path.join(self.tmp.name, "adc.json")
        with open(self.adc_path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "client_id": "cid",
                    "client_secret": "csec",
                    "refresh_token": "rtok",
                    "quota_project_id": "proj-123",
                },
                fh,
            )
        p1 = mock.patch.object(rl, "LEDGER_PATH", self.ledger_path)
        p2 = mock.patch.object(gc, "COOLDOWN_FILE", self.cooldown_path)
        p3 = mock.patch.object(config, "VERTEX_ADC_PATH", self.adc_path)
        p4 = mock.patch.object(
            gc, "_vertex_token_cache", {"token": "fake-oauth-tok", "expires_at": 9e12}
        )
        for p in (p1, p2, p3, p4):
            p.start()
            self.addCleanup(p.stop)
        gc._keys = None
        gc._sticky_key_idx = 0

    def test_sticky_free_key_prevents_cache_thrashing(self) -> None:
        """Consecutive 200 OK calls stay on the same free key instead of
        round-robin cycling across keys."""
        keys = ["free-key-111111", "free-key-222222", "vertex:adc"]
        urls_called: list[str] = []

        def fake_post(url: str, **kwargs):
            urls_called.append(url)
            return _mock_resp(200)

        with mock.patch.object(gc.requests, "post", side_effect=fake_post):
            for _ in range(3):
                res, err = gc._try_model("gemini-flash-latest", keys, {"contents": []}, 30)
                self.assertIsNotNone(res)
                self.assertIsNone(err)

        self.assertEqual(len(urls_called), 3)
        self.assertTrue(all("key=free-key-111111" in u for u in urls_called))

    def test_spillover_to_vertex_when_free_keys_429(self) -> None:
        """When all free keys return 429, the request spills over to Vertex ADC
        with thinkingBudget=0 and records exact USD spend."""
        keys = ["free-key-111111", "free-key-222222", "vertex:adc"]
        calls: list[tuple[str, dict]] = []

        def fake_post(url: str, json=None, headers=None, **kwargs):
            calls.append((url, json or {}))
            if "generativelanguage.googleapis.com" in url:
                return _mock_resp(429)
            return _mock_resp(200)

        with mock.patch.object(gc.requests, "post", side_effect=fake_post):
            res, err = gc._try_model(
                "gemini-flash-latest",
                keys,
                {"contents": [{"parts": [{"text": "hello"}]}]},
                30,
            )
            self.assertIsNotNone(res)
            self.assertIsNone(err)

        self.assertEqual(len(calls), 3)
        vertex_url, vertex_payload = calls[2]
        self.assertIn("aiplatform.googleapis.com", vertex_url)
        self.assertIn("gemini-3.8-flash:generateContent", vertex_url)
        self.assertEqual(
            vertex_payload["generationConfig"]["thinkingConfig"]["thinkingBudget"], 0
        )
        self.assertEqual(vertex_payload["contents"][0]["role"], "user")

        summary = rl.vertex_spend_summary(self.ledger_path)
        self.assertEqual(summary["vertex_attempts"], 1)
        self.assertGreater(summary["total_usd"], 0.0)
        self.assertLess(summary["total_usd"], 0.001)

    def test_hard_15_usd_spend_cap_fails_closed(self) -> None:
        """Once cumulative Vertex spend reaches the $15.00 cap, further Vertex
        calls raise BudgetExceeded BEFORE any HTTP request is sent."""
        aid = rl.begin_attempt(
            provider="vertex",
            model="gemini-3.5-flash",
            key_id="vertex:adc:gemini-3.5-flash",
            path=self.ledger_path,
            reserved_usd=15.0,
        )
        rl.settle_attempt(
            aid,
            outcome="ok",
            status=200,
            path=self.ledger_path,
            prompt_tokens=50_000_000,
            completion_tokens=15_000_000,
            cost_usd=15.00,
        )

        with mock.patch.object(gc.requests, "post") as post_mock:
            with self.assertRaises(rl.BudgetExceeded):
                gc._try_model(
                    "gemini-flash-latest",
                    ["vertex:adc"],
                    {"contents": [{"parts": [{"text": "blocked"}]}]},
                    30,
                )
            post_mock.assert_not_called()

    def test_vertex_count_tokens_route(self) -> None:
        """count_gemini_tokens routes vertex:adc through the Vertex countTokens endpoint."""
        resp = _mock_resp(200, {"totalTokens": 42})
        with mock.patch.object(zai_client.requests, "post", return_value=resp) as post_mock:
            out = zai_client.count_gemini_tokens(
                "hello", [], "vertex:adc", "gemini-flash-latest"
            )
            self.assertEqual(out, {"status_code": 200, "total_tokens": 42})
            called_url = post_mock.call_args[0][0]
            self.assertIn("aiplatform.googleapis.com", called_url)
            self.assertIn("gemini-3.8-flash:countTokens", called_url)


if __name__ == "__main__":
    unittest.main()
