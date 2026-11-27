"""Offline tests: budget enforcement on the ordinary route fails closed.

Faked HTTP and a temporary ledger only: no provider call, no endpoint, no
network, no live-vault or frozen-checkout access, no install.

The ordinary route must stop BEFORE it sends when the accumulated failed
or held (unknown) attempts exceed the authorized ceiling, and an attempt
whose outcome never arrived must keep counting instead of being treated
as free.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import gemini_client
import opencode_client
import request_ledger


class FakeResponse:
    def __init__(self, status_code=200, body=None, text="body"):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._body = body if body is not None else {"candidates": [{
            "content": {"parts": [{"text": "ok"}]}}]}
        self.text = text

    def json(self):
        return self._body


class BudgetEnforcementTests(unittest.TestCase):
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
        self.tmp = tmp
        self.keys = ["key-0", "key-1"]

    def _call(self):
        with patch.object(gemini_client.requests, "post",
                          return_value=FakeResponse()) as post:
            gemini_client._try_model("gemini-3.7-flash", self.keys,
                                     {"contents": []}, 5, role="text")
        return post

    def _fail_attempts(self, count):
        for _ in range(count):
            attempt_id = request_ledger.begin_attempt(
                provider="gemini", model="m", key_id="kid", role="text")
            request_ledger.settle_attempt(attempt_id, outcome="failed",
                                          status=503)

    # -- the ceiling ---------------------------------------------------

    def test_the_route_fails_closed_before_sending(self):
        with patch.object(request_ledger, "load_limits",
                          return_value={"window_seconds": 3600,
                                        "max_failed": 1, "max_held": 10,
                                        "max_attempts": 100}):
            self._fail_attempts(2)
            with self.assertRaises(request_ledger.BudgetExceeded):
                self._call()

    def test_a_failed_ceiling_costs_no_request(self):
        with patch.object(request_ledger, "load_limits",
                          return_value={"window_seconds": 3600,
                                        "max_failed": 0, "max_held": 10,
                                        "max_attempts": 100}):
            self._fail_attempts(1)
            with patch.object(gemini_client.requests, "post",
                              return_value=FakeResponse()) as post:
                with self.assertRaises(request_ledger.BudgetExceeded):
                    self._call()
                self.assertFalse(post.called)

    def test_held_unknown_attempts_keep_counting(self):
        # an attempt that was sent but never settled stays held and is
        # never treated as free
        request_ledger.begin_attempt(provider="gemini", model="m",
                                     key_id="kid", role="text")
        current = request_ledger.liabilities()
        self.assertEqual(current["held"], 1)
        with patch.object(request_ledger, "load_limits",
                          return_value={"window_seconds": 3600,
                                        "max_failed": 10, "max_held": 0,
                                        "max_attempts": 100}):
            with self.assertRaises(request_ledger.BudgetExceeded):
                self._call()

    def test_the_ceiling_is_a_rolling_window(self):
        self._fail_attempts(3)
        self.assertEqual(request_ledger.liabilities(window_seconds=3600)["failed"], 3)
        # outside the window the old failures do not count any more
        self.assertEqual(request_ledger.liabilities(window_seconds=0)["failed"], 0)

    def test_the_policy_file_tightens_the_ceiling(self):
        policy = Path(self.tmp.name) / "request_budget.json"
        policy.write_text(json.dumps({"max_failed": 1, "max_held": 1,
                                       "max_attempts": 5, "window_seconds": 60}),
                          encoding="utf-8")
        with patch.object(request_ledger, "BUDGET_POLICY_PATH", str(policy)):
            limits = request_ledger.load_limits()
            self.assertEqual(limits["max_failed"], 1)
            self.assertEqual(limits["window_seconds"], 60)
            self.assertEqual(limits["max_attempts"], 5)

    def test_a_malformed_policy_falls_back_to_the_defaults(self):
        policy = Path(self.tmp.name) / "broken.json"
        policy.write_text("{not json", encoding="utf-8")
        with patch.object(request_ledger, "BUDGET_POLICY_PATH", str(policy)):
            limits = request_ledger.load_limits()
        self.assertEqual(limits["max_failed"],
                         request_ledger.DEFAULT_LIMITS["max_failed"])

    def test_the_fallback_route_is_gated_too(self):
        with patch.object(request_ledger, "load_limits",
                          return_value={"window_seconds": 3600,
                                        "max_failed": 0, "max_held": 0,
                                        "max_attempts": 100}):
            with patch.object(opencode_client.requests, "post") as post:
                with self.assertRaises(request_ledger.BudgetExceeded):
                    opencode_client.chat_detailed("PROMPT", thinking="low",
                                                  api_key="test-key")
                self.assertFalse(post.called)

    def test_paid_route_blocked_when_disabled(self):
        with patch.object(request_ledger, "load_limits",
                          return_value={"window_seconds": 3600,
                                        "max_failed": 250, "max_held": 15,
                                        "max_attempts": 1500,
                                        "paid_enabled": False,
                                        "paid_not_before": "2026-12-01",
                                        "max_paid_usd_day": 1.0,
                                        "max_paid_usd_month": 8.5}):
            with self.assertRaises(request_ledger.BudgetExceeded):
                request_ledger.enforce_paid_budget(estimated_usd=0.01)

    def test_paid_route_enforces_daily_and_monthly_caps(self):
        aid = request_ledger.begin_attempt(
            provider="gemini_paid", model="gemini-4-hydrogen",
            key_id="paid:abc", role="test")
        request_ledger.settle_attempt(
            aid, outcome="ok", status=200, prompt_tokens=1000,
            completion_tokens=1000, cost_usd=0.95)
        with patch.object(request_ledger, "load_limits",
                          return_value={"window_seconds": 3600,
                                        "max_failed": 250, "max_held": 15,
                                        "max_attempts": 1500,
                                        "paid_enabled": True,
                                        "paid_not_before": "",
                                        "max_paid_usd_day": 1.0,
                                        "max_paid_usd_month": 8.5}):
            # 0.95 + 0.10 > 1.00 daily ceiling -> fail closed!
            with self.assertRaises(request_ledger.BudgetExceeded):
                request_ledger.enforce_paid_budget(estimated_usd=0.10)
            # 0.95 + 0.02 <= 1.00 -> allowed!
            spent = request_ledger.enforce_paid_budget(estimated_usd=0.02)
            self.assertAlmostEqual(spent["day_usd"], 0.95, places=4)

    # -- the INR ceiling is a real ceiling -----------------------------

    def _limits(self, **overrides):
        limits = {"window_seconds": 3600, "max_failed": 250,
                  "max_held": 15, "max_attempts": 1500,
                  "paid_enabled": True, "paid_not_before": "",
                  "max_paid_usd_day": 1.0, "max_paid_usd_month": 8.5}
        limits.update(overrides)
        return limits

    def test_paid_route_blocks_when_inr_ceiling_is_zero(self):
        with patch.object(request_ledger, "load_limits",
                          return_value=self._limits(max_paid_inr_month=0.0)):
            with self.assertRaises(request_ledger.BudgetExceeded):
                request_ledger.enforce_paid_budget(estimated_usd=0.01)

    def test_paid_route_enforces_inr_ceiling_below_the_usd_cap(self):
        aid = request_ledger.begin_attempt(
            provider="gemini_paid", model="gemini-4-hydrogen",
            key_id="paid:abc", role="test")
        request_ledger.settle_attempt(
            aid, outcome="ok", status=200, prompt_tokens=1000,
            completion_tokens=1000, cost_usd=1.00)
        # 1.00 USD spent, day cap raised so only the month ceiling can bite;
        # Rs 2.5 * AI_INR_PER_USD = 2.50 USD month cap -> allowed
        inr_ok = 2.5 * config.AI_INR_PER_USD
        with patch.object(request_ledger, "load_limits",
                          return_value=self._limits(max_paid_usd_day=10.0,
                                                    max_paid_inr_month=inr_ok)):
            spent = request_ledger.enforce_paid_budget(estimated_usd=0.50)
            self.assertAlmostEqual(spent["month_usd"], 1.00, places=4)
        # Rs 1.0 * AI_INR_PER_USD = 1.00 USD month cap -> 1.00 + 0.01 exceeds
        # it, even though the USD cap of 8.50 still has plenty of room
        with patch.object(request_ledger, "load_limits",
                          return_value=self._limits(
                              max_paid_usd_day=10.0,
                              max_paid_inr_month=1.0 * config.AI_INR_PER_USD)):
            with self.assertRaises(request_ledger.BudgetExceeded):
                request_ledger.enforce_paid_budget(estimated_usd=0.01)

    def test_mark_paid_exhausted_uses_a_unique_temp_file_and_reports_status(self):
        policy = Path(self.tmp.name) / "request_budget.json"
        policy.write_text(json.dumps({"paid_enabled": True}), encoding="utf-8")
        self.assertTrue(request_ledger.mark_paid_exhausted("HTTP 402", str(policy)))
        self.assertFalse(json.loads(policy.read_text())["paid_enabled"])
        self.assertEqual([p.name for p in Path(self.tmp.name).iterdir()
                          if ".tmp." in p.name], [])
        self.assertFalse(request_ledger.mark_paid_exhausted(
            "HTTP 402", str(Path(self.tmp.name) / "missing.json")))


if __name__ == "__main__":
    unittest.main()
