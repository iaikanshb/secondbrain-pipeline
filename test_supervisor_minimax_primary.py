#!/usr/bin/env python3
"""Free MiniMax primary lane: absolute five hour wait, one bounded
saved-session continuation, crash/replay/one-owner/manual/approval gates.

Every transport, native observation and provider record is faked.  No model
request, no provider quota and no network call happens in this suite.

Run: /usr/bin/python test_supervisor_minimax_primary.py
"""
import datetime
import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import dev_supervisor as ds
import opencode_worker as oc

NOW = datetime.datetime(2026, 10, 21, 12, 0, 0, tzinfo=datetime.timezone.utc)
SESSION = "ses_ea1b32f09ffekEYL0AbeDCzO77"
PANE = "w6:pC"
CWD = "/work/secondbrain"


def iso(dt):
    return dt.isoformat()


class PrimaryTransport(ds.FakeTransport):
    """Records the primary continuation without any provider contact."""

    def __init__(self, ok=True, reason="idle"):
        super().__init__()
        self.ok = ok
        self.reason = reason
        self.validate_result = {
            "ok": ok, "session": "default", "pane": PANE,
            "agent_status": reason if ok else "working",
            "state_change_seq": 7, "agent_session": SESSION,
        }

    def validate_target(self, session=None, pane=None, cwd=None):
        self.calls.append(("validate", session, pane, cwd))
        return dict(self.validate_result)


class WorkerTransport(ds.HerdrTransport):
    """Minimal HERDR-shaped fake for the optional coding worker lane."""

    def __init__(self, config):
        super().__init__(config)
        self.calls = []
        self.present = True

    def worker_session(self, worker):
        return ({"pane_id": "w1:p2", "agent_status": "idle",
                 "cwd": self.config["expected_cwd"]} if self.present else None)

    def interrupt_worker(self, worker):
        self.calls.append("interrupt")
        return True

    def restore_worker(self, worker):
        self.calls.append("restore")
        return True

    def _herdr(self, *args, **kwargs):
        self.calls.append(args)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")


class MiniMaxPrimaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="minimax-primary-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        self.usage = os.path.join(self.tmp, "usage")
        os.makedirs(self.state)
        os.makedirs(self.usage)
        self.prompt = os.path.join(self.tmp, "TASK.md")
        with open(self.prompt, "w") as handle:
            handle.write("bounded primary milestone\n")
        self.config = {
            "session": "default", "pane": PANE,
            "primary_backend": "opencode",
            "primary_session": SESSION,
            "primary_model": "opencode/minimax-m3.1-flash-free#high",
            "primary_agent": "sb-orchestrator",
            "expected_cwd": CWD,
        }
        self.transport = PrimaryTransport()
        self.view = {"state": "idle", "cursor": 0, "retry_at": None,
                     "error": None, "metadata": {}}
        self.sup = self.make_sup()

    def make_sup(self, transport=None):
        return ds.Supervisor(self.state, self.usage, self.config,
                             transport=transport or self.transport,
                             primary_view=lambda: dict(self.view))

    def load_state(self, sup=None):
        state = (sup or self.sup).load()
        assert state is not None
        return state

    def init_op(self, sup=None, approval_gate=False):
        sup = sup or self.sup
        return sup.cmd_init(goal="continue the canonical upgrade",
                            scope="SecondBrainPipelineV2 v2",
                            branch="v2", base_commit="1bcf66c",
                            milestone="primary continuation",
                            prompt_path=self.prompt, provider="opencode",
                            approval_gate=approval_gate)

    def limited(self, retry_at=None, error="provider status 429"):
        self.view = {"state": "retry", "cursor": 0,
                     "retry_at": retry_at, "error": error, "metadata": {}}

    # -- the five hour absolute deadline -------------------------------

    def test_just_before_the_deadline_nothing_is_sent(self):
        self.init_op()
        self.limited()
        result = self.sup.tick(NOW)
        self.assertEqual(result["state"], "WAITING_FOR_TASK_RETRY")
        self.assertEqual(self.transport.sent, [])
        result = self.sup.tick(NOW + datetime.timedelta(seconds=17999))
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(result["primary_limit"]["retry_at"],
                         NOW.timestamp() + 18000)

    def test_at_the_deadline_exactly_one_continuation_is_sent(self):
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        result = self.sup.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(len(self.transport.sent), 1)
        self.assertIn("FREE-ALLOWANCE CONTINUATION", self.transport.sent[0])
        self.assertEqual(result["operation"]["status"], "dispatched")
        self.assertEqual(result["operation"]["attempt"], 1)
        # the very next tick must not send a second continuation
        self.sup.tick(NOW + datetime.timedelta(seconds=18001))
        self.assertEqual(len(self.transport.sent), 1)

    def test_later_native_retry_deadline_is_honored(self):
        self.init_op()
        later = NOW.timestamp() + 20000
        self.limited(retry_at=later)
        result = self.sup.tick(NOW)
        self.assertEqual(result["primary_limit"]["retry_at"], later)
        self.sup.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(self.transport.sent, [])
        self.sup.tick(NOW + datetime.timedelta(seconds=20000))
        self.assertEqual(len(self.transport.sent), 1)

    def test_repeated_refusal_rearms_the_five_hour_window(self):
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        self.sup.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(len(self.transport.sent), 1)
        # the lane is still limited: another absolute five hour window
        result = self.sup.tick(NOW + datetime.timedelta(seconds=18001))
        self.assertEqual(len(self.transport.sent), 1)
        self.assertEqual(result["primary_limit"]["retry_at"],
                         NOW.timestamp() + 18000 + 18001)
        self.assertEqual(result["primary_limit"]["waits"], 2)
        self.sup.tick(NOW + datetime.timedelta(seconds=18000 + 18001))
        self.assertEqual(len(self.transport.sent), 2)
        # never a permanent shutdown for quota exhaustion
        self.assertNotEqual(result["state"], "FAILED_REQUIRES_INTERVENTION")

    # -- durability ---------------------------------------------------

    def test_an_armed_deadline_survives_a_failed_turn(self):
        # A verified refusal that ENDED the turn keeps the absolute window:
        # the idle session's outcome is 'failed', so the lane has not
        # recovered and nothing may be dispatched before the deadline.
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        self.view = {"state": "idle", "cursor": 0, "retry_at": None,
                     "error": None, "metadata": {"outcome": "failed"}}
        result = self.sup.tick(NOW + datetime.timedelta(seconds=60))
        self.assertTrue(result["primary_limit"]["armed"])
        self.assertEqual(result["primary_limit"]["kind"], "free_allowance")
        self.assertEqual(self.transport.sent, [])
        result = self.sup.tick(NOW + datetime.timedelta(seconds=17999))
        self.assertEqual(self.transport.sent, [])

    def test_a_recovered_lane_closes_the_window(self):
        # The native client can absorb a refusal INSIDE a turn and keep
        # serving.  A running turn (or an idle session whose last turn
        # succeeded) proves the lane works again, so the wait is over --
        # the refusal evidence stays in the log and the state.
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        self.view = {"state": "working", "cursor": 0, "retry_at": None,
                     "error": None, "metadata": {}}
        result = self.sup.tick(NOW + datetime.timedelta(seconds=60))
        self.assertFalse(result["primary_limit"]["armed"])
        self.assertEqual(result["primary_limit"]["reason"],
                         "lane recovered after the refusal")

    def test_a_recovered_lane_resumes_the_ordinary_dispatch_path(self):
        # After the window closes, the stale deadline must not keep the
        # operation waiting: the normal dispatch path resumes.
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        self.assertEqual(self.load_state()["operation"]["status"],
                         "free_limit_wait")
        self.view = {"state": "working", "cursor": 0, "retry_at": None,
                     "error": None, "metadata": {}}
        self.sup.tick(NOW + datetime.timedelta(seconds=60))
        state = self.load_state()
        # the stale deadline is gone and the operation is no longer waiting
        self.assertNotEqual(state["operation"]["status"], "free_limit_wait")
        self.assertIsNone(state["operation"]["not_before"])
        # and the ordinary dispatch path resumed (the fake target is idle)
        self.assertEqual(state["operation"]["status"], "dispatched")
        self.assertEqual(len(self.transport.sent), 1)

    def test_a_receipt_of_a_waited_operation_is_still_accepted(self):
        # A dispatch that was interrupted by a free-lane wait keeps its
        # checkpoint receipt: the receipt is picked up when the lane
        # recovers instead of being dispatched a second time.
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        self.assertEqual(self.load_state()["operation"]["status"],
                         "free_limit_wait")
        # the operation had already been dispatched before the wait
        state = self.load_state()
        state["operation"]["status"] = "free_limit_wait"
        state["operation"]["free_limit_previous_status"] = "dispatched"
        state["operation"]["attempt"] = 1
        state["operation"]["session"] = "s-test"
        os.makedirs(os.path.join(self.state, "receipts"), exist_ok=True)
        path = os.path.join(self.state, "receipts",
                            f"{state['operation']['id']}-a1.json")
        state["operation"]["receipt_path"] = path
        self.sup.save(state)
        evidence_file = os.path.join(self.state, "evidence.md")
        with open(evidence_file, "w", encoding="utf-8") as handle:
            handle.write("evidence\n")
        receipt = {
            "op_id": state["operation"]["id"], "attempt": 1,
            "session": "s-test",
            "evidence": {"file_hashes": {evidence_file: ds.sha256_file(evidence_file)},
                         "commit": None,
                         "checks": ["actual verification"]},
        }
        os.makedirs(os.path.join(self.state, "receipts"), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle)
        self.view = {"state": "working", "cursor": 0, "retry_at": None,
                     "error": None, "metadata": {}}
        result = self.sup.tick(NOW + datetime.timedelta(seconds=60))
        self.assertEqual(result["operation"]["status"], "completed")
        self.assertEqual(len(self.transport.sent), 0,
                         "a finished operation must not be dispatched again")

    def test_restart_preserves_the_absolute_deadline_and_the_task(self):
        self.init_op()
        op_id = self.load_state()["operation"]["id"]
        self.limited()
        self.sup.tick(NOW)
        # monitor crash + restart
        restarted = self.make_sup()
        state = self.load_state(restarted)
        self.assertEqual(state["primary_limit"]["retry_at"],
                         NOW.timestamp() + 18000)
        self.assertEqual(state["operation"]["id"], op_id)
        self.assertEqual(state["operation"]["prompt_path"], self.prompt)
        restarted.tick(NOW + datetime.timedelta(seconds=17999))
        self.assertEqual(self.transport.sent, [])
        restarted.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(len(self.transport.sent), 1)

    def test_crash_between_intent_and_receipt_never_resends(self):
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        self.sup.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(len(self.transport.sent), 1)
        # a crash right after the send: the state says dispatched
        crashed = self.make_sup()
        crashed.tick(NOW + datetime.timedelta(seconds=18060))
        self.assertEqual(len(self.transport.sent), 1)

    # -- manual and approval gates ------------------------------------

    def test_manual_stop_prevents_the_expiry_dispatch(self):
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        ds.atomic_flag(self.sup.stop_flag)
        result = self.sup.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(result["state"], "STOPPED")
        self.assertEqual(self.transport.sent, [])

    def test_manual_pause_prevents_the_expiry_dispatch(self):
        self.init_op()
        self.limited()
        self.sup.tick(NOW)
        ds.atomic_flag(self.sup.pause_flag)
        result = self.sup.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(result["state"], "PAUSED")
        self.assertEqual(self.transport.sent, [])

    def test_approval_gate_prevents_the_expiry_dispatch(self):
        self.init_op(approval_gate=True)
        self.limited()
        result = self.sup.tick(NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(result["state"], "BLOCKED_ON_APPROVAL")
        self.assertEqual(self.transport.sent, [])

    # -- identity -----------------------------------------------------

    def test_native_identity_failure_fails_closed(self):
        cfg = dict(self.config)
        transport = ds.HerdrTransport(cfg)
        with patch.object(transport, "list_agents", return_value=[
                {"agent": "opencode", "pane_id": PANE, "agent_status": "idle",
                 "cwd": CWD}]), \
             patch.object(transport, "_herdr", return_value=SimpleNamespace(
                 returncode=0, stdout=json.dumps({"result": {"process_info": {
                     "foreground_processes": [{"argv": ["opencode", "mini",
                                                       "--session", SESSION,
                                                       "--model",
                                                       "opencode/minimax-m3.1-flash-free#high",
                                                       "--agent", "sb-orchestrator"],
                                              "cwd": CWD}]}}}), stderr="")), \
             patch("opencode_worker.validate", side_effect=oc.ValidationError(
                 "target model price changed")):
            result = transport.validate_target(cwd=CWD)
        self.assertFalse(result["ok"])
        self.assertIn("native identity check failed", result["reason"])

    def test_paid_or_wrong_variant_session_is_refused(self):
        cfg = dict(self.config)
        transport = ds.HerdrTransport(cfg)
        with patch.object(transport, "list_agents", return_value=[
                {"agent": "opencode", "pane_id": PANE, "agent_status": "idle",
                 "cwd": CWD}]), \
             patch.object(transport, "_herdr", return_value=SimpleNamespace(
                 returncode=0, stdout=json.dumps({"result": {"process_info": {
                     "foreground_processes": [{"argv": ["opencode", "mini",
                                                       "--session", SESSION,
                                                       "--model",
                                                       "opencode/minimax-m3.1-flash-free#high",
                                                       "--agent", "sb-orchestrator"],
                                              "cwd": CWD}]}}}), stderr="")), \
             patch("opencode_worker.validate",
                   side_effect=oc.ValidationError("unexpected session model variant")):
            result = transport.validate_target(cwd=CWD)
        self.assertFalse(result["ok"])
        self.assertIn("native identity check failed", result["reason"])

    def test_a_running_native_session_is_never_dispatched_into(self):
        # The pane reports a stale idle flag; the native service is the
        # authority, so a running turn blocks the dispatch.
        cfg = dict(self.config)
        transport = ds.HerdrTransport(cfg)
        with patch.object(transport, "list_agents", return_value=[
                {"agent": "opencode", "pane_id": PANE, "agent_status": "idle",
                 "cwd": CWD}]), \
             patch.object(transport, "_herdr", return_value=SimpleNamespace(
                 returncode=0, stdout=json.dumps({"result": {"process_info": {
                     "foreground_processes": [{"argv": ["opencode", "mini",
                                                       "--session", SESSION,
                                                       "--model",
                                                       "opencode/minimax-m3.1-flash-free#high",
                                                       "--agent", "sb-orchestrator"],
                                              "cwd": CWD}]}}}), stderr="")), \
             patch("opencode_worker.validate", return_value={
                 "id": SESSION, "model": {"id": "minimax-m3.1-flash-free",
                                         "providerID": "opencode"},
                 "agent": "sb-orchestrator"}), \
             patch("opencode_worker.session_is_active", return_value=True):
            result = transport.validate_target(cwd=CWD)
        self.assertFalse(result["ok"])
        self.assertIn("working", result["reason"])

    def test_a_different_pane_occupant_is_refused(self):
        cfg = dict(self.config)
        transport = ds.HerdrTransport(cfg)
        with patch.object(transport, "list_agents", return_value=[
                {"agent": "opencode", "pane_id": PANE, "agent_status": "idle",
                 "cwd": CWD}]), \
             patch.object(transport, "_herdr", return_value=SimpleNamespace(
                 returncode=0, stdout=json.dumps({"result": {"process_info": {
                     "foreground_processes": [{"argv": ["opencode", "mini",
                                                       "--session", "ses_other",
                                                       "--model",
                                                       "opencode/minimax-m3.1-flash-free#high",
                                                       "--agent", "sb-orchestrator"],
                                              "cwd": CWD}]}}}), stderr="")), \
             patch("opencode_worker.validate", return_value={"id": SESSION}):
            result = transport.validate_target(cwd=CWD)
        self.assertFalse(result["ok"])
        self.assertIn("occupant differs", result["reason"])

    # -- one owner / no Codex gate ------------------------------------

    def test_codex_account_windows_never_gate_the_free_lane(self):
        self.init_op()
        with open(os.path.join(self.usage, "codex.json"), "w") as handle:
            json.dump({"schemaVersion": 1, "id": "codex", "ready": True,
                       "updatedAt": iso(NOW),
                       "limits": [{"label": "5h window", "percent": 0.99,
                                   "resetsAt": iso(NOW + datetime.timedelta(hours=1))},
                                  {"label": "Weekly (7-day)", "percent": 0.99,
                                   "resetsAt": iso(NOW + datetime.timedelta(days=3))}]},
                      handle)
        self.assertEqual(ds.scheduling_providers(self.config), ())
        result = self.sup.tick(NOW)
        self.assertEqual(result["operation"]["status"], "dispatched")
        self.assertEqual(len(self.transport.sent), 1)

    def test_only_the_configured_saved_session_is_targeted(self):
        self.init_op()
        self.sup.tick(NOW)
        sends = [c for c in self.transport.calls if c[0] == "send"]
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][1], "default")
        self.assertEqual(sends[0][2], PANE)
        self.assertEqual(self.config["primary_session"], SESSION)


class WorkerLaneTests(unittest.TestCase):
    """The optional coding worker handles its own free allowance too."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="minimax-worker-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state")
        self.usage = os.path.join(self.tmp, "usage")
        os.makedirs(self.state)
        os.makedirs(self.usage)
        self.task = os.path.join(self.tmp, "task.md")
        with open(self.task, "w") as handle:
            handle.write("bounded worker task\n")
        self.config = {"worker_backend": "opencode", "expected_cwd": self.tmp,
                       "session": "default", "pane": "w1:p2"}
        self.transport = WorkerTransport(self.config)
        self.sup = ds.Supervisor(self.state, self.usage, self.config, self.transport)
        self.sup.cmd_init(goal="g", scope="s", branch="v2",
                          base_commit="1bcf66c", milestone="m",
                          prompt_path=self.task)
        state = self.sup.load()
        assert state is not None
        state["operation"]["status"] = "dispatched"
        state["operation"]["workers"] = [{
            "id": "oc1", "backend": "opencode", "session_path": "ses_worker",
            "pane": "w1:p2", "status": "active", "prompt_path": self.task,
            "prompt_sha256": ds.sha256_file(self.task)}]
        self.sup.save(state)
        self.view = {"state": "retry", "cursor": 0,
                     "retry_at": NOW.timestamp() + 600,
                     "error": "provider status 429", "metadata": {}}
        self.patch = patch("opencode_worker.inspect",
                           side_effect=lambda *args, **kwargs: dict(self.view))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def watch(self, now=NOW):
        state = self.sup.load()
        assert state is not None
        self.sup._watch_workers(state, {}, now)
        result = self.sup.load()
        assert result is not None
        return result

    def test_worker_refusal_waits_five_hours_then_resumes_once(self):
        state = self.watch()
        self.assertEqual(state["opencode_circuit"]["retry_at"],
                         NOW.timestamp() + 18000)
        self.assertEqual(state["opencode_circuit"]["kind"], "free_allowance")
        self.view["state"] = "idle"
        self.watch(NOW + datetime.timedelta(seconds=17999))
        self.assertNotIn(("agent", "prompt"), self.transport.calls)
        self.watch(NOW + datetime.timedelta(seconds=18000))
        prompts = [c for c in self.transport.calls
                   if c and c[0:2] == ("agent", "prompt")]
        self.assertEqual(len(prompts), 1)
        self.watch(NOW + datetime.timedelta(seconds=18001))
        prompts = [c for c in self.transport.calls
                   if c and c[0:2] == ("agent", "prompt")]
        self.assertEqual(len(prompts), 1)

    def test_worker_quota_refusals_never_end_the_lane(self):
        state = self.sup.load()
        assert state is not None
        for n in range(4):
            state["operation"]["workers"][0]["status"] = "active"
            self.sup.save(state)
            state = self.watch(NOW + datetime.timedelta(hours=5 * n))
            self.assertNotEqual(state["operation"]["workers"][0]["status"],
                                "needs_review")
        self.assertEqual(state["opencode_circuit"]["kind"], "free_allowance")


if __name__ == "__main__":
    unittest.main()
