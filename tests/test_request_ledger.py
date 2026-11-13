"""Offline tests: ordinary-route request accounting at the HTTP boundary.

Faked HTTP only: no provider call, no endpoint, no network, no live-vault
or frozen-checkout access, no install.  The ledger is written to a
temporary file, never to the repository or the vault.

A failed request must consume the budget exactly like a successful one,
and an attempt whose outcome never arrived must stay HELD (unknown),
never free.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gemini_client
import request_ledger
import zai_client


class FakeResponse:
    def __init__(self, status_code=200, body=None, text="body"):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._body = body if body is not None else {"candidates": [{
            "content": {"parts": [{"text": "ok"}]}}]}
        self.text = text

    def json(self):
        return self._body


class RequestLedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = str(Path(tmp.name) / "request_ledger.jsonl")
        patcher = patch.object(request_ledger, "LEDGER_PATH", self.ledger)
        patcher.start()
        self.addCleanup(patcher.stop)
        cycle = patch.object(gemini_client, "_key_cycle",
                             __import__("itertools").cycle(range(2)))
        cycle.start()
        self.addCleanup(cycle.stop)
        # these tests exercise the LEDGER, not lane selection: a sibling
        # test's consecutive 503s legitimately open the model circuit
        # breaker (process-global by design) and would fail-fast these
        # sends before any HTTP -- reset the lane state per test
        gemini_client._model_breaker_state.clear()
        gemini_client._sticky_key_idx = 0
        self.tmp = tmp

    def _records(self):
        with open(self.ledger, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def _keys(self, count=2):
        return ["key-" + str(i) for i in range(count)]

    # -- the ledger itself ---------------------------------------------

    def test_an_attempt_is_recorded_before_the_request_and_settled_after(self):
        with patch.object(gemini_client.requests, "post",
                          return_value=FakeResponse()) as post:
            body = gemini_client._try_model(
                "gemini-3.7-flash", self._keys(), {"contents": []}, 5,
                role="text")
        self.assertIsNotNone(body[0])
        records = self._records()
        self.assertEqual([r["event"] for r in records], ["attempt", "result"])
        self.assertEqual(records[1]["outcome"], "ok")
        self.assertEqual(records[0]["consumed"], True)
        self.assertEqual(records[0]["role"], "text")
        self.assertTrue(post.called)

    def test_a_failed_request_consumes_the_budget(self):
        with patch.object(gemini_client.requests, "post",
                          return_value=FakeResponse(status_code=503, text="busy")):
            with patch.object(gemini_client.time, "sleep"):
                result, error = gemini_client._try_model(
                    "gemini-3.7-flash", self._keys(), {"contents": []}, 5,
                    role="text")
        self.assertIsNone(result)
        self.assertIsNotNone(error)
        records = self._records()
        attempts = [r for r in records if r["event"] == "attempt"]
        results = [r for r in records if r["event"] == "result"]
        self.assertEqual(len(attempts), len(results))
        self.assertTrue(all(r["consumed"] for r in attempts))
        self.assertTrue(all(r["outcome"] == "failed" for r in results))
        summary = request_ledger.summarize()
        self.assertEqual(summary["attempts"], len(attempts))
        self.assertEqual(summary["failed"], len(results))
        self.assertEqual(summary["held"], 0)

    def test_a_connection_failure_is_recorded_as_failed(self):
        with patch.object(gemini_client.requests, "post",
                          side_effect=gemini_client.requests.exceptions.
                          RequestException("boom")):
            with patch.object(gemini_client.time, "sleep"):
                result, error = gemini_client._try_model(
                    "gemini-3.7-flash", self._keys(), {"contents": []}, 5,
                    role="text")
        self.assertIsNone(result)
        results = [r for r in self._records() if r["event"] == "result"]
        self.assertTrue(results)
        self.assertTrue(all(r["outcome"] == "failed" for r in results))

    def test_a_200_with_unusable_content_is_a_failed_attempt(self):
        body = {"candidates": []}
        with patch.object(gemini_client.requests, "post",
                          return_value=FakeResponse(body=body)):
            with patch.object(gemini_client.time, "sleep"):
                result, error = gemini_client._try_model(
                    "gemini-3.7-flash", self._keys(), {"contents": []}, 5,
                    role="text", validate=gemini_client._require_text)
        self.assertIsNone(result)
        results = [r for r in self._records() if r["event"] == "result"]
        self.assertTrue(all(r["outcome"] == "failed" for r in results))

    def test_an_attempt_without_a_result_stays_held(self):
        request_ledger.begin_attempt(provider="gemini", model="m",
                                     key_id="kid", role="text")
        summary = request_ledger.summarize()
        self.assertEqual(summary["attempts"], 1)
        self.assertEqual(summary["held"], 1)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(summary["unknown"], 0)

    def test_the_ledger_never_stores_the_key_or_the_prompt(self):
        secret_key = "SUPER-SECRET-KEY-VALUE"
        with patch.object(gemini_client, "_get_keys",
                          return_value=[secret_key, "other-key"]):
            with patch.object(gemini_client, "_key_cycle",
                              __import__("itertools").cycle(range(2))):
                with patch.object(gemini_client.requests, "post",
                                  return_value=FakeResponse()):
                    gemini_client._try_model(
                        "gemini-3.7-flash", [secret_key, "other-key"],
                        {"contents": [{"text": "PROMPT TEXT"}]}, 5, role="text")
        raw = Path(self.ledger).read_text(encoding="utf-8")
        self.assertNotIn(secret_key, raw)
        self.assertNotIn("other-key", raw)
        self.assertNotIn("PROMPT TEXT", raw)

    def test_the_fallback_route_is_counted_too(self):
        with patch.object(zai_client.requests, "post",
                          return_value=FakeResponse(body={"choices": []})):
            with patch.dict(os.environ, {"ZAI_API_KEY": "k"}):
                zai_client.chat_detailed("PROMPT", url="http://example.invalid")
        records = self._records()
        self.assertEqual([r["event"] for r in records], ["attempt", "result"])
        self.assertEqual(records[0]["provider"], "zai")

    def test_the_guarded_research_path_is_not_counted_twice(self):
        # the guard owns its own reservation ledger (a pre_send hook marks it)
        with patch.object(zai_client.requests, "post",
                          return_value=FakeResponse(body={"choices": []})):
            with patch.dict(os.environ, {"ZAI_API_KEY": "k"}):
                zai_client.chat_detailed("PROMPT", url="http://example.invalid",
                                         pre_send=lambda payload, url: None)
        self.assertFalse(os.path.exists(self.ledger))

    def test_an_unwritable_ledger_fails_closed(self):
        broken = str(Path(self.tmp.name) / "missing-dir" / "x" / "ledger.jsonl")
        with patch.object(request_ledger, "LEDGER_PATH",
                          "/proc/definitely-not-writable/ledger.jsonl"):
            with patch.object(gemini_client.requests, "post",
                              return_value=FakeResponse()) as post:
                with self.assertRaises(RuntimeError):
                    gemini_client._try_model("gemini-3.7-flash", self._keys(),
                                             {"contents": []}, 5, role="text")
            self.assertFalse(post.called, "an uncounted request must not be sent")


if __name__ == "__main__":
    unittest.main()
