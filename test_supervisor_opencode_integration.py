"""Alternate worker lane recovery, entirely mocked: no model requests."""
import datetime
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import dev_supervisor as ds
import test_dev_supervisor as f


class Native(ds.HerdrTransport):
    def __init__(self, config):
        super().__init__(config)
        self.calls = []
        self.present = True
    def worker_session(self, worker):
        return {"pane_id": "w1:p2", "agent_status": "idle", "cwd": self.config["expected_cwd"]} if self.present else None
    def interrupt_worker(self, worker):
        self.calls.append("interrupt")
        return True
    def restore_worker(self, worker):
        self.calls.append("restore")
        return True
    def _herdr(self, *args, **kwargs):
        self.calls.append(args)
        return SimpleNamespace(returncode=0)


class TestSupervisor(ds.Supervisor):
    def load(self):
        result = super().load()
        assert result is not None
        return result


class AlternateWorkerTests(unittest.TestCase):
    def setUp(self):
        self.state, self.usage, self.tmp = f.make_env()
        self.addCleanup(__import__('shutil').rmtree, self.tmp)
        self.config = {"worker_backend": "opencode", "expected_cwd": self.tmp}
        self.native = Native(self.config)
        self.sup = TestSupervisor(self.state, self.usage, self.config, self.native)
        f.init_op(ds.Supervisor(self.state, self.usage, self.config, self.native))
        task = os.path.join(self.tmp, "task.txt")
        with open(task, "w") as out:
            out.write("bounded task")
        self.job = {"id": "oc1", "backend": "opencode", "session_path": "ses_owned", "pane": "w1:p2",
                    "status": "active", "prompt_path": task, "prompt_sha256": ds.sha256_file(task)}
        st = self.sup.load()
        st["operation"]["workers"] = [self.job]
        self.sup.save(st)
        self.view = {"cursor": 0, "state": "retry", "retry_at": f.NOW.timestamp() + 1200,
                     "error": "provider status 429", "metadata": {}}
        self.mock = patch("opencode_worker.inspect", side_effect=lambda *args: dict(self.view))
        self.mock.start()
        self.addCleanup(self.mock.stop)
    def watch(self, now=f.NOW):
        st = self.sup.load()
        self.sup._watch_workers(st, {}, now)
        return self.sup.load()
    def test_native_retry_is_durable_and_no_early_resume_after_crash(self):
        # User policy (free-limit-policy.json): a verified free-allowance
        # refusal waits an ABSOLUTE five hours, not the old 600/1200/2400
        # ladder.  The deadline is durable across a crash and never resumes
        # early.
        st = self.watch()
        self.assertEqual(st["opencode_circuit"]["retry_at"], f.NOW.timestamp()+18000)
        self.assertEqual(st["opencode_circuit"]["kind"], "free_allowance")
        self.assertEqual(self.native.calls, ["interrupt"])
        self.view["state"] = "idle"
        self.sup = TestSupervisor(self.state, self.usage, self.config, self.native)
        self.watch(f.NOW + datetime.timedelta(seconds=17999))
        self.assertEqual(self.native.calls, ["interrupt"])
        self.watch(f.NOW + datetime.timedelta(seconds=18000))
        self.assertEqual(len(self.native.calls), 2)
        self.watch(f.NOW + datetime.timedelta(seconds=18001))
        self.assertEqual(len(self.native.calls), 2)  # no duplicate inference

    def test_repeated_quota_refusals_never_shut_the_lane_down(self):
        # Quota exhaustion is not a failed attempt: the lane keeps waiting and
        # re-arms the absolute five hour deadline.  No paid fallback, no
        # permanent needs_review.
        result = self.sup.load()
        for n in range(4):
            st=self.sup.load(); st["operation"]["workers"][0]["status"]="active"; self.sup.save(st)
            result=self.watch(f.NOW+datetime.timedelta(hours=5*n))
            self.assertNotEqual(result["operation"]["workers"][0]["status"], "needs_review")
            self.assertEqual(result["opencode_circuit"]["kind"], "free_allowance")
            self.assertGreaterEqual(result["opencode_circuit"]["retry_at"],
                                    (f.NOW+datetime.timedelta(hours=5*n)).timestamp())
        self.assertEqual(result["operation"]["workers"][0]["status"], "paused")

    def test_non_quota_failures_still_stop_after_three_bounded_attempts(self):
        self.view["error"] = "provider status 500"
        self.view["retry_at"] = f.NOW.timestamp() + 600
        result = self.sup.load()
        for n in range(3):
            st=self.sup.load(); st["operation"]["workers"][0]["status"]="active"; self.sup.save(st)
            result=self.watch(f.NOW+datetime.timedelta(hours=n))
        self.assertEqual(result["operation"]["workers"][0]["status"], "needs_review")
        self.assertEqual(len(self.native.calls), 3)
    def test_real_tick_waits_for_native_deadline_then_resumes_without_codex_call(self):
        f.write_usage(self.usage,"codex",f.fresh(f.CODEX_FIXTURE))
        with patch.object(self.native,"validate_target",return_value={"ok":False,"reason":"agent working"}):
            self.assertEqual(self.sup.tick(f.NOW)["state"],"WAITING_FOR_WORKER")
            self.sup=TestSupervisor(self.state,self.usage,self.config,self.native)
            self.view["state"]="idle"
            due=f.NOW+datetime.timedelta(seconds=18000)
            fresh=f.fresh(f.CODEX_FIXTURE); fresh["updatedAt"]=ds.iso(due)
            for window in fresh["limits"]:
                if "5h" in window["label"]:
                    window["resetsAt"] = ds.iso(due + datetime.timedelta(hours=1))
            f.write_usage(self.usage,"codex",fresh)
            result=self.sup.tick(due)
        self.assertEqual(result["state"],"RUNNING")
        self.assertEqual(self.native.calls[0],"interrupt")
        self.assertEqual(len(self.native.calls),2)
        self.assertEqual(self.native.calls[1][0:2],("agent","prompt"))
        self.assertEqual(result["operation"]["attempt"],0)  # no Codex wake-up inference
    def test_native_unknown_does_not_restore_or_send(self):
        with patch("opencode_worker.inspect", side_effect=RuntimeError("unavailable")):
            st = self.watch()
        self.assertEqual(self.native.calls, ["interrupt"])
        self.assertIn("unavailable", st["operation"]["workers"][0]["last_error"])
        self.assertEqual(st["opencode_circuit"]["retry_at"], f.NOW.timestamp()+600)
    def test_old_zai_worker_never_restored_on_alternate_backend(self):
        st = self.sup.load()
        st["operation"]["workers"][0].pop("backend")
        st["operation"]["workers"][0]["status"] = "paused"
        self.sup.save(st)
        st = self.watch()
        self.assertEqual(self.native.calls, [])
        self.assertIn("weekly exhaustion", st["operation"]["workers"][0]["next_safe_action"])
    def test_success_not_resubmitted(self):
        self.view.update(state="idle", metadata={"outcome": "succeeded"})
        self.watch(); self.watch()
        self.assertEqual(self.native.calls, [])
    def test_success_racing_pause_is_reviewed_without_new_inference(self):
        st=self.sup.load(); st["operation"]["workers"][0]["status"]="paused"; self.sup.save(st)
        self.view.update(state="idle", metadata={"outcome":"succeeded"})
        self.watch()
        self.assertEqual(self.native.calls,[])
        self.assertEqual(self.sup.load()["operation"]["workers"][0]["status"],"active")
    def test_ambiguous_resume_intent_not_repeated(self):
        st=self.sup.load(); st["operation"]["workers"][0]["status"]="resume_intent"; self.sup.save(st)
        self.view["state"]="idle"
        self.watch()
        self.assertEqual(self.native.calls, [])
    def test_restore_bound_and_backoff(self):
        self.native.present = False
        st=self.sup.load(); st["operation"]["workers"][0]["status"]="paused"; self.sup.save(st)
        self.view["state"]="idle"
        self.watch(); self.watch()
        self.assertEqual(self.native.calls, ["restore"])
        for seconds in (60, 240, 780):
            self.watch(f.NOW + datetime.timedelta(seconds=seconds))
        self.assertEqual(self.native.calls, ["restore"]*3)
    def test_free_worker_independent_of_missing_zai_widget(self):
        transport = ds.FakeTransport()
        sup = TestSupervisor(self.state, self.usage, self.config, transport)
        st=sup.load(); st["operation"]["workers"]=[]; st["quota_hysteresis"]=["zai"]; sup.save(st)
        f.write_usage(self.usage, "codex", f.fresh(f.CODEX_FIXTURE))
        if os.path.exists(os.path.join(self.usage,"zai.json")):
            os.unlink(os.path.join(self.usage,"zai.json"))
        result=sup.tick(f.NOW)
        self.assertEqual(result["operation"]["status"], "dispatched")
        self.assertEqual(result["operation"]["reservation"], {"codex":.05})
    def test_manual_pause_does_not_resume_worker(self):
        ds.atomic_flag(self.sup.pause_flag)
        result=self.sup.tick(f.NOW)
        self.assertEqual(result["state"], "PAUSED")
        self.assertEqual(self.native.calls,["interrupt"])
    def test_delegate_native_identity_is_durable_and_idempotent(self):
        st = self.sup.load()
        st["operation"]["status"] = "dispatched"
        st["operation"]["workers"] = []
        self.sup.save(st)
        self.view["state"] = "idle"
        args = SimpleNamespace(cmd="delegate", op_id=st["operation"]["id"],
            session_path="ses_owned", pane="w1:p2", prompt_path=self.job["prompt_path"], goal="bounded")
        with patch.object(ds, "HerdrTransport", return_value=self.native), patch("builtins.print"):
            self.assertEqual(ds.worker_command(args, self.state, self.usage, self.config), 0)
            self.assertEqual(ds.worker_command(args, self.state, self.usage, self.config), 0)
        saved = self.sup.load()["operation"]["workers"]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["session_path"], "ses_owned")
        self.assertEqual(saved[0]["backend"], "opencode")
        self.assertIsNone(saved[0]["reserved"])
        self.assertEqual(len(self.native.calls), 1)
    def test_paid_or_mismatched_model_validation_failure_is_closed(self):
        with patch("opencode_worker.inspect", side_effect=RuntimeError("model/price changed")):
            result=self.watch()
        self.assertEqual(self.native.calls, ["interrupt"])
        self.assertEqual(result["operation"]["workers"][0]["status"],"paused")
        self.assertGreater(result["opencode_circuit"]["retry_at"],f.NOW.timestamp())
    def test_deadline_and_retry_ceiling(self):
        self.view["state"]="working"
        st=self.sup.load(); st["operation"]["workers"][0]["dispatched_at"]=ds.iso(f.NOW-datetime.timedelta(seconds=481)); self.sup.save(st)
        self.watch()
        self.assertEqual(self.native.calls,["interrupt"])
        self.view["state"]="idle"
        self.watch(f.NOW+datetime.timedelta(hours=2))
        self.assertEqual(self.native.calls,["interrupt"])

if __name__ == '__main__':
    unittest.main()
