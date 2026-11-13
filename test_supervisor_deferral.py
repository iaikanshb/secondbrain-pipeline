"""Task cooldown recovery with fake usage/clock/transport; no provider calls."""
import datetime
import json
import os
import time
import unittest

import dev_supervisor as ds
import test_dev_supervisor as fixtures
import test_supervisor_integration as integration


class TaskDeferralTests(unittest.TestCase):
    def setUp(self):
        self.state, self.usage, self.tmp = fixtures.make_env()
        self.transport = ds.FakeTransport()
        self.sup = fixtures.make_sup(self.state, self.usage, self.transport)
        fixtures.init_op(self.sup)
        self.fresh(fixtures.NOW)
        self.sup.tick(fixtures.NOW)
        os.makedirs(os.path.join(self.state, "receipts"), exist_ok=True)
        self.evidence = os.path.join(self.tmp, "evidence.txt")
        with open(self.evidence, "w") as f:
            f.write("verified all-key rate-limit fixture")

    def fresh(self, now):
        for provider, source in (("codex", fixtures.CODEX_FIXTURE),
                                 ("zai", fixtures.ZAI_FIXTURE)):
            record = fixtures.fresh(source)
            record["updatedAt"] = ds.iso(now)
            fixtures.write_usage(self.usage, provider, record)

    def receipt(self, deadline):
        op = self.sup.load()["operation"]
        return {"op_id": op["id"], "attempt": op["attempt"],
                "session": op["session"], "outcome": "accepted",
                "defer_until": deadline,
                "evidence": {"file_hashes": {self.evidence: ds.sha256_file(self.evidence)},
                             "checks": ["all keys limited; exact retry deadline persisted"]}}

    def defer(self):
        deadline = fixtures.NOW.timestamp() + 600
        self.sup.cmd_enqueue("retry notes", "isolated research", "b1", "bf03d83",
                             "retry unchanged request after quota wait", "/p/PROMPT.md")
        op = self.sup.load()["operation"]
        with open(op["receipt_path"], "w") as f:
            json.dump(self.receipt(deadline), f)
        accepted = self.sup.tick(fixtures.NOW)
        self.assertEqual(accepted["operation"]["not_before"], deadline)
        self.transport.sent.clear()
        return deadline

    def test_restart_waits_full_600_seconds_then_dispatches_once_without_llm_wakeup(self):
        self.defer()
        restarted = fixtures.make_sup(self.state, self.usage, self.transport)
        before = fixtures.NOW + datetime.timedelta(seconds=599)
        self.fresh(before)
        self.assertEqual(restarted.tick(before)["state"], "WAITING_FOR_TASK_RETRY")
        self.assertEqual(self.transport.sent, [])
        due = before + datetime.timedelta(seconds=1)
        self.fresh(due)
        result = restarted.tick(due)
        self.assertEqual(result["operation"]["status"], "dispatched")
        self.assertEqual(len(self.transport.sent), 1)
        self.transport.validate_result.update(ok=False, reason="agent working")
        restarted.tick(due)
        self.assertEqual(len(self.transport.sent), 1)

    def test_deadline_does_not_bypass_stale_usage(self):
        self.defer()
        due = fixtures.NOW + datetime.timedelta(seconds=600)
        self.assertEqual(self.sup.tick(due)["state"], "WAITING_FOR_BOTH")
        self.assertEqual(self.transport.sent, [])
        self.fresh(due)
        self.sup.tick(due)
        self.assertEqual(len(self.transport.sent), 1)

    def test_manual_pause_survives_deadline(self):
        self.defer()
        ds.atomic_flag(self.sup.pause_flag)
        due = fixtures.NOW + datetime.timedelta(seconds=600)
        self.fresh(due)
        self.assertEqual(self.sup.tick(due)["state"], "PAUSED")
        self.assertEqual(self.transport.sent, [])
        os.unlink(self.sup.pause_flag)
        self.sup.tick(due)
        self.assertEqual(len(self.transport.sent), 1)

    def test_malformed_deadline_fails_closed(self):
        self.defer()
        st = self.sup.load()
        st["operation"]["not_before"] = "tomorrow"
        self.sup.save(st)
        self.assertEqual(self.sup.tick(fixtures.NOW)["state"], "FAILED_REQUIRES_INTERVENTION")
        self.assertEqual(self.transport.sent, [])

    def test_receipt_rejects_invalid_or_blocked_deferral(self):
        op = self.sup.load()["operation"]
        for value in (True, float("nan"), float("inf"), 1e300, -1, "later"):
            with open(op["receipt_path"], "w") as f:
                json.dump(self.receipt(value), f)
            self.assertIsNone(self.sup._validate_receipt(op["receipt_path"], op)[0])
        receipt = self.receipt(fixtures.NOW.timestamp() + 600)
        receipt["outcome"] = "blocked"
        with open(op["receipt_path"], "w") as f:
            json.dump(receipt, f)
        self.assertIsNone(self.sup._validate_receipt(op["receipt_path"], op)[0])

    def test_real_daemon_restart_keeps_deadline_then_wakes_without_inference(self):
        fix = integration.IntegrationSmoke("test_full_smoke")
        fix.setUp()
        try:
            fix.write_usage("codex", integration.CODEX, short=.1, weekly=.1)
            fix.write_usage("zai", integration.ZAI, short=.1, weekly=.1)
            first = fix.init_op()
            daemon = fix.start_run()
            integration.poll(lambda: fix.status()["op"]["status"] == "dispatched")
            result = fix.cli("enqueue", "--goal", "retry", "--scope", "offline",
                             "--branch", integration.BRANCH, "--base", fix.base_sha,
                             "--milestone", "notes retry", "--prompt-path", fix.prompt2)
            self.assertEqual(result.returncode, 0, result.stderr)
            # Actual HERDR transport has a 30s post-completion settling period.
            deadline = time.time() + 32
            result = fix.checkpoint(first, fix.prompt1,
                                    extra=("--defer-until", str(deadline)))
            self.assertEqual(result.returncode, 0, result.stderr)
            integration.poll(lambda: fix.status()["state"] == "WAITING_FOR_TASK_RETRY")
            fix.write_usage("codex", integration.CODEX, short=.1, weekly=.1)
            fix.write_usage("zai", integration.ZAI, short=.1, weekly=.1)
            daemon.kill()
            daemon.wait(timeout=5)
            fix.start_run()
            integration.poll(lambda: fix.status()["state"] == "WAITING_FOR_TASK_RETRY")
            self.assertEqual(len(fix.prompts()), 1)
            self.assertGreater(fix.status()["op"]["not_before"], time.time())
            integration.poll(lambda: len(fix.prompts()) == 2, timeout=40)
            self.assertGreaterEqual(time.time(), deadline)
            self.assertEqual(fix.status()["op"]["attempt"], 1)
        finally:
            fix.tearDown()


if __name__ == "__main__":
    unittest.main()
