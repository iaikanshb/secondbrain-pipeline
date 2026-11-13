#!/usr/bin/env python3
"""Network-free tests for dev_supervisor.py. All transport and usage records
are faked; fixture records are copied REAL collector format (schemaVersion 1,
id, updatedAt ISO+00:00 fractional, limits with label/percent/resetsAt).
Run: /usr/bin/python test_dev_supervisor.py
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

import dev_supervisor as ds

# Real-format fixture templates (copied from the actual collector output,
# values parameterized per test).
CODEX_FIXTURE = {
    "schemaVersion": 1, "id": "codex", "name": "Codex",
    "updatedAt": "2026-10-19T22:11:37.551524+00:00", "ready": True,
    "limits": [
        {"label": "5h window", "percent": 0.36,
         "resetsAt": "2026-10-19T22:49:53+00:00"},
        {"label": "Weekly (7-day)", "percent": 0.52,
         "resetsAt": "2026-10-25T15:09:12+00:00"},
    ],
    "tierLabel": "plus",
}
ZAI_FIXTURE = {
    "schemaVersion": 1, "id": "zai", "name": "Z.ai",
    "updatedAt": "2026-10-19T22:11:37.620921+00:00", "ready": True,
    "scope": "account", "tierLabel": "Lite",
    "limits": [
        {"label": "Session (5h)", "percent": 0.7,
         "resetsAt": "2026-10-19T22:45:28.594000+00:00", "title": "Session"},
        {"label": "Weekly", "percent": 0.48,
         "resetsAt": "2026-10-22T03:18:32.959000+00:00", "title": "Weekly"},
    ],
}
NOW = datetime.datetime(2026, 10, 19, 22, 12, 0,
                        tzinfo=datetime.timezone.utc)


def iso_t(dt):
    return dt.isoformat()


def write_usage(usage_dir, provider, record):
    os.makedirs(usage_dir, exist_ok=True)
    with open(os.path.join(usage_dir, f"{provider}.json"), "w") as f:
        json.dump(record, f)


def fresh(record, minutes_before_now=1):
    r = json.loads(json.dumps(record))
    r["updatedAt"] = iso_t(NOW - datetime.timedelta(minutes=minutes_before_now))
    return r


def make_env():
    tmp = tempfile.mkdtemp(prefix="devsup-test-")
    state_dir = os.path.join(tmp, "state")
    usage_dir = os.path.join(tmp, "usage")
    os.makedirs(state_dir)
    os.makedirs(usage_dir)
    return state_dir, usage_dir, tmp


def make_sup(state_dir, usage_dir, transport):
    assert isinstance(transport, ds.FakeTransport)
    cfg = {"session": "s-test", "pane": "p-test",
           "codex_uuid": "uuid-ok", "expected_cwd": "/work/x"}
    return ds.Supervisor(state_dir, usage_dir, cfg, transport=transport)


def init_op(sup, approval_gate=False):
    return sup.cmd_init(
        goal="fix bug X", scope="dev_supervisor.py", branch="b1",
        base_commit="bf03d83", milestone="m1", prompt_path="/p/PROMPT.md",
        provider="codex", approval_gate=approval_gate)["operation"]


class QuotaTests(unittest.TestCase):
    def test_zai_verified_inactive_window_has_no_reset_timestamp(self):
        _, usage_dir, _ = make_env()
        record = fresh(ZAI_FIXTURE)
        record["limits"][0].update(percent=0, resetsAt="")
        write_usage(usage_dir, "zai", record)
        observed, error = ds.load_usage_record(usage_dir, "zai", now=NOW)
        self.assertIsNone(error)
        assert observed is not None
        self.assertEqual(observed["windows"][0]["reset_state"], "inactive_zero_use")
        record["limits"][0]["percent"] = .01
        write_usage(usage_dir, "zai", record)
        self.assertIsNone(ds.load_usage_record(usage_dir, "zai", now=NOW)[0])
        record["limits"][0]["percent"] = 0
        del record["limits"][0]["resetsAt"]
        write_usage(usage_dir, "zai", record)
        self.assertIsNone(ds.load_usage_record(usage_dir, "zai", now=NOW)[0])


class CodexGoMonthlyTests(unittest.TestCase):
    def setUp(self):
        self.state_dir, self.usage_dir, self.tmp = make_env()

    def codex_go(self, used=.03):
        record = fresh(CODEX_FIXTURE)
        record["tierLabel"] = "free"  # actual collector's plan label is inconsistent
        record["limits"] = [{"label": "720h window", "percent": used,
                             "resetsAt": iso_t(NOW + datetime.timedelta(days=29))}]
        write_usage(self.usage_dir, "codex", record)

    def test_explicit_go_profile_accepts_exact_monthly_window(self):
        self.codex_go(.03)
        rec, error = ds.load_usage_record(
            self.usage_dir, "codex", now=NOW, codex_profile="go_monthly")
        self.assertIsNone(error)
        assert rec is not None
        self.assertEqual(rec["windows"][0]["class"], "monthly")
        self.assertEqual(rec["tierLabel"], "free")

    def test_go_profile_requires_the_exact_monthly_meter(self):
        write_usage(self.usage_dir, "codex", fresh(CODEX_FIXTURE))
        _, error = ds.load_usage_record(
            self.usage_dir, "codex", now=NOW, codex_profile="go_monthly")
        self.assertEqual(error, "Codex Go monthly profile requires exactly one 720h window")
        self.codex_go()
        with open(os.path.join(self.usage_dir, "codex.json")) as handle:
            data = json.load(handle)
        data["limits"].append({"label": "Other cap", "percent": .01,
                               "resetsAt": iso_t(NOW + datetime.timedelta(days=2))})
        write_usage(self.usage_dir, "codex", data)
        _, error = ds.load_usage_record(
            self.usage_dir, "codex", now=NOW, codex_profile="go_monthly")
        self.assertEqual(error, "Codex Go monthly profile requires exactly one 720h window")

    def test_monthly_meter_does_not_open_codex_without_explicit_profile(self):
        self.codex_go()
        _, error = ds.load_usage_record(self.usage_dir, "codex", now=NOW)
        self.assertEqual(error, "required short window missing (disappeared?)")

    def test_monthly_cutoff_and_reserve_are_applied(self):
        self.codex_go(.03)
        write_usage(self.usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(self.usage_dir, now=NOW,
                           codex_profile="go_monthly")
        self.assertTrue(q["ok"])
        self.assertAlmostEqual(q["providers"]["codex"]["headroom_to_cutoff"], .89)
        self.codex_go(.86)
        q = ds.quota_state(self.usage_dir, now=NOW,
                           codex_profile="go_monthly")
        self.assertFalse(q["can_start_new"])
        self.assertFalse(q["can_resume"])
        self.codex_go(.92)
        q = ds.quota_state(self.usage_dir, now=NOW,
                           codex_profile="go_monthly")
        self.assertIn("codex", q["cutoff"])

    def test_previous_short_window_migrates_only_to_valid_go_monthly(self):
        self.codex_go(.03)
        write_usage(self.usage_dir, "zai", fresh(ZAI_FIXTURE))
        transport = ds.FakeTransport()
        sup = ds.Supervisor(self.state_dir, self.usage_dir,
                            config={"session": "s-test", "pane": "p-test",
                                    "codex_uuid": "uuid-ok",
                                    "expected_cwd": "/work/x",
                                    "codex_usage_profile": "go_monthly"},
                            transport=transport)
        init_op(sup)
        st = sup.load()
        st["known_window_labels"] = {
            "codex": ["5h window"], "zai": ["Session (5h)"]}
        sup.save(st)
        result = sup.tick(now=NOW)
        self.assertEqual(result["state"], "CHECKPOINTING")
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(result["known_window_labels"]["codex"], ["720h window"])


class PrimaryHandoffTests(unittest.TestCase):
    def setUp(self):
        self.state_dir, self.usage_dir, self.tmp = make_env()
        cfg = {"session": "s-test", "pane": "p-test",
               "codex_uuid": "uuid-ok", "expected_cwd": "/work/x",
               "state_dir": self.state_dir, "primary_backend": "codex",
               "codex_usage_profile": "go_monthly",
               "pi_primary_handoff": True}
        self.transport = ds.FakeTransport()
        self.sup = ds.Supervisor(self.state_dir, self.usage_dir, cfg,
                                 transport=self.transport)
        init_op(self.sup)

    def set_usage(self, codex_used, zai_used=.01, now=NOW):
        codex = fresh(CODEX_FIXTURE)
        codex["tierLabel"] = "free"  # collector label conflicts with user-confirmed Go tier
        codex["limits"] = [{"label": "720h window", "percent": codex_used,
                            "resetsAt": iso_t(now + datetime.timedelta(days=29))}]
        codex["updatedAt"] = iso_t(now - datetime.timedelta(seconds=30))
        write_usage(self.usage_dir, "codex", codex)
        zai = fresh(ZAI_FIXTURE)
        zai["limits"][0]["percent"] = zai_used
        zai["limits"][0]["resetsAt"] = iso_t(now + datetime.timedelta(hours=4))
        zai["updatedAt"] = iso_t(now - datetime.timedelta(seconds=30))
        write_usage(self.usage_dir, "zai", zai)

    def test_handoff_occurs_at_safe_ceiling_then_only_zai_gates_primary(self):
        self.set_usage(.85)
        first = self.sup.tick(now=NOW)
        self.assertEqual(self.sup.config["primary_backend"], "pi")
        self.assertEqual(self.sup.config["primary_model"], "glm-5.3")
        self.assertEqual(first["primary_handoff"]["status"], "active")
        self.assertEqual(first["operation"]["status"], "pending")
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(ds.scheduling_providers(self.sup.config), ("zai",))

        second = self.sup.tick(now=NOW + datetime.timedelta(seconds=1))
        self.assertEqual(second["operation"]["status"], "dispatched")
        self.assertEqual(second["operation"]["reservation"], {"zai": ds.RESERVATION})
        self.assertEqual(len(self.transport.sent), 1)

    def test_codex_below_safe_ceiling_remains_primary(self):
        self.set_usage(.849)
        result = self.sup.tick(now=NOW)
        self.assertEqual(self.sup.config["primary_backend"], "codex")
        self.assertEqual(result["operation"]["status"], "dispatched")

    def test_handoff_waits_for_running_codex_and_ten_minute_lease(self):
        state = self.sup.load()
        op = state["operation"]
        op.update({"status": "dispatched", "attempt": 1,
                   "active_prompt_id": "prompt-1",
                   "dispatched_at": iso_t(NOW - datetime.timedelta(minutes=1))})
        self.sup.save(state)
        self.set_usage(.86)
        pending = self.sup.tick(now=NOW)
        self.assertEqual(self.sup.config["primary_backend"], "codex")
        self.assertEqual(pending["primary_handoff"]["status"], "pending")

        later = NOW + datetime.timedelta(minutes=11)
        self.set_usage(.91, now=later)
        completed_boundary = self.sup.tick(now=later)
        self.assertEqual(self.sup.config["primary_backend"], "pi")
        self.assertEqual(completed_boundary["operation"]["status"], "receipt_pending")
        self.assertEqual(completed_boundary["primary_handoff"]["codex_percent"], .91)
        self.assertTrue(completed_boundary["operation"]["recovery_after_primary_handoff"])
        self.assertEqual(self.transport.sent, [])

    def test_handoff_does_not_switch_while_codex_is_working(self):
        state = self.sup.load()
        op = state["operation"]
        op.update({"status": "dispatched", "attempt": 1,
                   "active_prompt_id": "prompt-1",
                   "dispatched_at": iso_t(NOW - datetime.timedelta(minutes=1))})
        self.sup.save(state)
        self.transport.validate_result = {
            "ok": False, "reason": "agent_status 'working' not dispatchable",
            "agent_status": "working"}
        self.set_usage(.86)
        self.sup.tick(now=NOW)
        self.assertEqual(self.sup.config["primary_backend"], "codex")
        self.assertEqual(self.sup.load()["primary_handoff"]["status"], "pending")
        self.assertEqual(self.transport.sent, [])

    def test_primary_and_active_worker_reservations_are_aggregated(self):
        self.sup.config["primary_backend"] = "pi"
        st = self.sup.load()
        st["operation"]["workers"] = [{"id": "w1", "backend": "pi",
                                         "status": "active"}]
        self.sup.save(st)
        self.set_usage(.01, zai_used=.84)
        result = self.sup.tick(now=NOW)
        self.assertEqual(result["state"], "WAITING_FOR_ZAI")
        self.assertEqual(self.transport.sent, [])

    def test_reservation_math_includes_each_concurrent_operation(self):
        self.assertTrue(ds.reservations_fit("zai", .85, 1))
        self.assertTrue(ds.reservations_fit("zai", .78, 3))
        self.assertFalse(ds.reservations_fit("zai", .84, 2))

    def test_both_ready(self):
        _, usage_dir, _ = make_env()
        write_usage(usage_dir, "codex", fresh(CODEX_FIXTURE))
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertTrue(q["ok"])
        self.assertFalse(q["wait_for"])
        self.assertTrue(q["can_start_new"])
        # Headroom ignores the informational weekly window.
        self.assertAlmostEqual(q["providers"]["codex"]["headroom_to_cutoff"],
                               0.92 - 0.36)
        self.assertAlmostEqual(q["providers"]["zai"]["headroom_to_cutoff"],
                               0.95 - 0.70)

    def test_codex_cutoff(self):
        _, usage_dir, _ = make_env()
        c = fresh(CODEX_FIXTURE)
        c["limits"][0]["percent"] = 0.92  # hard cutoff, short window
        write_usage(usage_dir, "codex", c)
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertIn("codex", q["cutoff"])
        self.assertEqual(q["wait_for"], {"codex"})

    def test_zai_cutoff(self):
        _, usage_dir, _ = make_env()
        z = fresh(ZAI_FIXTURE)
        z["limits"][0]["percent"] = 0.95
        write_usage(usage_dir, "codex", fresh(CODEX_FIXTURE))
        write_usage(usage_dir, "zai", z)
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertEqual(q["wait_for"], {"zai"})

    def test_both_cutoff(self):
        _, usage_dir, _ = make_env()
        c = fresh(CODEX_FIXTURE); c["limits"][0]["percent"] = 0.99
        z = fresh(ZAI_FIXTURE); z["limits"][0]["percent"] = 0.98
        write_usage(usage_dir, "codex", c)
        write_usage(usage_dir, "zai", z)
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertEqual(q["wait_for"], {"codex", "zai"})

    def test_start_ceiling_respected(self):
        """codex 0.86: below .92 cutoff but above .85 start ceiling."""
        _, usage_dir, _ = make_env()
        c = fresh(CODEX_FIXTURE)
        c["limits"][0]["percent"] = 0.86
        write_usage(usage_dir, "codex", c)
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertTrue(q["ok"])            # no cutoff
        self.assertFalse(q["can_start_new"])  # but no new reservation

    def test_staggered_resets_then_recovery(self):
        """Staggered resets: codex short window rolls over with fresh low
        percent -> wait set shrinks without any LLM wake logic."""
        _, usage_dir, _ = make_env()
        c = fresh(CODEX_FIXTURE); c["limits"][0]["percent"] = 0.95
        write_usage(usage_dir, "codex", c)
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertEqual(q["wait_for"], {"codex"})
        # post-rollover collector refresh (real format, fresh low measurement)
        c2 = fresh(CODEX_FIXTURE)
        c2["limits"][0]["percent"] = 0.05
        c2["limits"][0]["resetsAt"] = iso_t(
            NOW + datetime.timedelta(hours=5))
        write_usage(usage_dir, "codex", c2)
        q2 = ds.quota_state(usage_dir, now=NOW)
        self.assertTrue(q2["ok"])
        self.assertTrue(q2["can_resume"])

    def test_weekly_is_informational_after_short_reset(self):
        _, usage_dir, _ = make_env()
        for weekly in (1.0, float("nan"), None):
            with self.subTest(weekly=weekly):
                c = fresh(CODEX_FIXTURE)
                c["limits"][0]["percent"] = .02
                c["limits"][1].update(percent=weekly, resetsAt="old or missing")
                write_usage(usage_dir, "codex", c)
                write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
                q = ds.quota_state(usage_dir, now=NOW)
                self.assertFalse(q["wait_for"])
                self.assertTrue(q["can_start_new"])
                self.assertTrue(q["can_resume"])
                self.assertEqual(q["providers"]["codex"]["worst_consumed"], .02)
                self.assertTrue(q["providers"]["codex"]["windows"][1]["informational_only"])

    def test_extra_window_still_constrains(self):
        """Unknown-label extra windows constrain but never reject."""
        _, usage_dir, _ = make_env()
        z = fresh(ZAI_FIXTURE)
        z["limits"].append({"label": "Account bonus", "percent": 0.97,
                            "resetsAt": iso_t(
                                NOW + datetime.timedelta(days=3))})
        write_usage(usage_dir, "codex", fresh(CODEX_FIXTURE))
        write_usage(usage_dir, "zai", z)
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertEqual(q["wait_for"], {"zai"})  # extra .97 window cut it off

    def _bad_and_expect(self, codex_record, why_fragment):
        _, usage_dir, _ = make_env()
        write_usage(usage_dir, "codex", codex_record)
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertIn("codex", q["wait_for"], why_fragment)
        self.assertFalse(q["ok"])
        self.assertFalse(q["can_start_new"])  # fail closed
        return q

    def test_stale_record(self):
        self._bad_and_expect(fresh(CODEX_FIXTURE, minutes_before_now=4),
                             "4min-old updatedAt rejected")

    def test_missing_record(self):
        _, usage_dir, _ = make_env()
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertIn("codex", q["wait_for"])

    def test_malformed_record(self):
        _, usage_dir, _ = make_env()
        os.makedirs(usage_dir, exist_ok=True)
        with open(os.path.join(usage_dir, "codex.json"), "w") as f:
            f.write("{not json")
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        q = ds.quota_state(usage_dir, now=NOW)
        self.assertIn("codex", q["wait_for"])

    def test_nonfinite_percent(self):
        c = fresh(CODEX_FIXTURE)
        c["limits"][0]["percent"] = float("nan")
        self._bad_and_expect(c, "NaN percent rejected")

    def test_percent_out_of_range(self):
        c = fresh(CODEX_FIXTURE)
        c["limits"][0]["percent"] = 1.5
        self._bad_and_expect(c, "percent >1 rejected")

    def test_ready_false(self):
        c = fresh(CODEX_FIXTURE)
        c["ready"] = False
        self._bad_and_expect(c, "ready=false rejected")

    def test_id_mismatch(self):
        c = fresh(CODEX_FIXTURE)
        c["id"] = "zai"
        self._bad_and_expect(c, "identity mismatch rejected")

    def test_wrong_schema_version(self):
        c = fresh(CODEX_FIXTURE)
        c["schemaVersion"] = 2
        self._bad_and_expect(c, "schemaVersion != 1 rejected")

    def test_optional_weekly_and_required_short_window(self):
        _, usage_dir, _ = make_env()
        c = fresh(CODEX_FIXTURE)
        c["limits"] = c["limits"][:1]
        write_usage(usage_dir, "codex", c)
        write_usage(usage_dir, "zai", fresh(ZAI_FIXTURE))
        self.assertTrue(ds.quota_state(usage_dir, now=NOW)["can_start_new"])
        c["limits"] = fresh(CODEX_FIXTURE)["limits"][1:]
        self._bad_and_expect(c, "short window missing")

    def test_stale_reset_not_recovery(self):
        """Past resetsAt with still-low percent: NOT accepted as recovery."""
        c = fresh(CODEX_FIXTURE)
        c["limits"][0]["percent"] = 0.02
        c["limits"][0]["resetsAt"] = iso_t(
            NOW - datetime.timedelta(minutes=10))  # rolled over, no fresh data
        self._bad_and_expect(c, "stale reset fails closed")

    def test_future_record(self):
        c = fresh(CODEX_FIXTURE)
        c["updatedAt"] = iso_t(NOW + datetime.timedelta(minutes=5))
        self._bad_and_expect(c, "future record rejected")


class FreshPiTests(unittest.TestCase):
    def test_fresh_pi_uses_actual_native_provider_model_and_cwd(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            argv = ["pi", "--provider", "zai", "--model", "glm-5.3-flash"]
            proc = {"name":"pi", "cwd":td, "argv":argv}
            class Native:
                def _herdr(self, *args):
                    assert args == ("pane", "process-info", "--pane", "w1:p2")
                    return SimpleNamespace(returncode=0, stdout=json.dumps({"result":
                        {"process_info":{"foreground_processes":[proc]}}}))
            path = os.path.join(td, "not-yet-created.jsonl")
            ds.validate_pi_model(path, "w1:p2", td, Native())
            self.assertFalse(os.path.exists(path))
            argv[-1] = "another-model"
            with self.assertRaises(RuntimeError): ds.validate_pi_model(path, "w1:p2", td, Native())
            argv[-1] = "glm-5.3-flash"; proc["cwd"] = "/wrong"
            with self.assertRaises(RuntimeError): ds.validate_pi_model(path, "w1:p2", td, Native())
            proc["cwd"] = td; argv += ["--provider", "other"]
            with self.assertRaises(RuntimeError): ds.validate_pi_model(path, "w1:p2", td, Native())


class AdapterArgvTests(unittest.TestCase):
    """Real HerdrTransport driven by faked subprocess argv (no HERDR)."""

    def make_transport(self, agents, fail_list=False):
        calls = []

        def fake_run(argv, timeout=None, capture_output=None, text=None,
                     **kw):
            calls.append(argv)
            class R:
                returncode = 1 if fail_list else 0
                stdout = "" if fail_list else json.dumps(
                    {"result": {"agents": agents}})
                stderr = "boom" if fail_list else ""
            return R()

        cfg = {"session": "default", "pane": "w9:p3",
               "codex_uuid": "01a15627-5077-76e3-9c53-311e2dc27374", "expected_cwd": "/work/x"}
        t = ds.HerdrTransport(cfg, run_subprocess=fake_run)
        return t, calls

    AGENTS = [
        {"pane_id": "w6:p9", "agent": "pi", "agent_status": "working",
         "cwd": "/work", "state_change_seq": 44,
         "agent_session": {"agent":"codex", "kind":"id", "source":"herdr:codex",
                           "value":"01a15627-5077-76e3-9c53-311e2dc27374"}},
        {"pane_id": "w9:p3", "agent": "codex", "agent_status": "idle",
         "cwd": "/work/x", "state_change_seq": 7,
         "agent_session": {"agent":"codex", "kind":"id", "source":"herdr:codex",
                           "value":"01a15627-5077-76e3-9c53-311e2dc27374"}},
    ]

    def test_validate_ok_uses_agent_list(self):
        t, calls = self.make_transport(self.AGENTS)
        r = t.validate_target(cwd="/work/x")
        self.assertTrue(r["ok"], r)
        self.assertEqual(calls[0], ["herdr", "--session", "default",
                                    "agent", "list"])
        self.assertEqual(r["state_change_seq"], 7)

    def test_validate_rejects_working(self):
        agents = [dict(self.AGENTS[1], agent_status="working")]
        t, _ = self.make_transport(agents)
        self.assertFalse(t.validate_target(cwd="/work/x")["ok"])

    def test_validate_rejects_unknown_and_blocked(self):
        for status in ("unknown", "blocked"):
            agents = [dict(self.AGENTS[1], agent_status=status)]
            t, _ = self.make_transport(agents)
            r = t.validate_target(cwd="/work/x")
            self.assertFalse(r["ok"], status)

    def test_validate_rejects_wrong_uuid(self):
        agents = [dict(self.AGENTS[1],
                       agent_session="deadbeef-0000-0000-0000-000000000000")]
        t, _ = self.make_transport(agents)
        r = t.validate_target(cwd="/work/x")
        self.assertFalse(r["ok"])
        self.assertIn("agent_session", r["reason"])

    def test_validate_rejects_missing_pane(self):
        t, _ = self.make_transport([self.AGENTS[0]])
        self.assertFalse(t.validate_target()["ok"])

    def test_prompt_argv(self):
        t, calls = self.make_transport(self.AGENTS)
        sent = t.send_prompt(text="hello worker")
        self.assertEqual(calls[-1], ["herdr", "--session", "default",
                                     "agent", "prompt", "w9:p3",
                                     "hello worker"])
        self.assertTrue(sent["prompt_id"])

    def test_interrupt_argv_owned_pane(self):
        t, calls = self.make_transport([dict(self.AGENTS[1], agent_status="working")])
        t.interrupt(pane="w9:p3")
        self.assertEqual(calls[-1], ["herdr", "--session", "default",
                                     "agent", "send-keys", "w9:p3", "esc"])

    def test_resume_disabled_fails_closed(self):
        t, calls = self.make_transport(self.AGENTS)
        r = t.resume_session("01a15627-5077-76e3-9c53-311e2dc27374",
                             "w9:p9-shell")
        self.assertFalse(r["ok"])
        self.assertNotIn("resume", [c[2:4] for c in calls])


class PiPrimaryAdapterTests(unittest.TestCase):
    def make_transport(self, td, model="glm-5.3"):
        sid = os.path.join(td, "pi-primary", "orchestrator.jsonl")
        os.makedirs(os.path.dirname(sid))
        with open(sid, "w") as handle:
            handle.write(json.dumps({"type": "model_change", "provider": "zai",
                                     "modelId": model}) + "\n")
        entry = {"pane_id": "w1:p2", "agent": "pi", "agent_status": "idle",
                 "cwd": td, "state_change_seq": 9,
                 "agent_session": {"kind": "path", "source": "herdr:pi",
                                   "value": sid}}
        proc = {"name": "pi", "cwd": td,
                "argv": ["pi", "--session", sid, "--provider", "zai",
                         "--model", "glm-5.3", "--thinking", "high"]}

        def fake_run(argv, **kwargs):
            if argv[-2:] == ["agent", "list"]:
                result = {"agents": [entry]}
            elif argv[-2:] == ["process-info", "--pane"]:
                result = {}
            elif len(argv) >= 3 and argv[-3] == "process-info":
                result = {"process_info": {"foreground_processes": [proc]}}
            else:
                result = {"process_info": {"foreground_processes": [proc]}}
            return type("R", (), {"returncode": 0, "stdout": json.dumps(
                {"result": result}), "stderr": ""})()

        config = {"session": "default", "pane": "w1:p2", "expected_cwd": td,
                  "state_dir": td, "primary_backend": "pi",
                  "primary_session_path": sid, "primary_model": "glm-5.3"}
        return ds.HerdrTransport(config, run_subprocess=fake_run), config, sid, proc

    def test_saved_nonflash_pi_primary_identity_is_verified(self):
        with tempfile.TemporaryDirectory() as td:
            transport, config, sid, _ = self.make_transport(td)
            result = transport.validate_target(cwd=td)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["agent_session"], sid)
            self.assertEqual(result["pane"], "w1:p2")

    def test_wrong_foreground_model_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            transport, _, _, proc = self.make_transport(td)
            proc["argv"][proc["argv"].index("--model") + 1] = "glm-5.3-flash"
            result = transport.validate_target(cwd=td)
            self.assertFalse(result["ok"])
            self.assertIn("differs", result["reason"])

    def test_wrong_saved_session_model_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            transport, _, sid, _ = self.make_transport(td, model="glm-5.3-flash")
            result = transport.validate_target(cwd=td)
            self.assertFalse(result["ok"])
            self.assertIn("glm-5.3", result["reason"])

    def test_restore_uses_named_no_focus_workspace_and_nonflash_args(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            calls = []
            config = {"session": "default", "expected_cwd": td,
                      "state_dir": td, "restore_enabled": True,
                      "primary_backend": "pi",
                      "primary_session_path": os.path.join(
                          td, "pi-primary", "orchestrator.jsonl")}

            def fake_run(argv, **kwargs):
                calls.append(argv)
                if argv[-2:] == ["workspace", "list"]:
                    payload = {"workspaces": []}
                elif "workspace" in argv and "create" in argv:
                    payload = {"root_pane": {"pane_id": "w2:p1",
                                             "workspace_id": "w2"}}
                elif "process-info" in argv:
                    payload = {"process_info": {
                        "shell_pid": 321,
                        "foreground_process_group_id": 321,
                        "foreground_processes": [{"pid": 321, "name": "bash"}]}}
                else:
                    payload = {}
                return SimpleNamespace(returncode=0,
                    stdout=json.dumps({"result": payload}), stderr="")

            transport = ds.HerdrTransport(config, run_subprocess=fake_run)
            result = transport.restore_primary_pi()
            self.assertTrue(result["ok"], result)
            start = next(call for call in calls if call[3:5] == ["agent", "start"])
            self.assertEqual(start[3:], [
                "agent", "start", ds.PI_PRIMARY_AGENT_ID, "--kind", "pi",
                "--pane", "w2:p1", "--", "--session",
                config["primary_session_path"], "--provider", "zai",
                "--model", "glm-5.3", "--thinking", "high"])
            create = next(call for call in calls if "workspace" in call and "create" in call)
            self.assertEqual(create[-1], "--no-focus")
            with open(os.path.join(td, "config.json")) as handle:
                persisted = json.load(handle)
            self.assertEqual(persisted["primary_pane"], "w2:p1")

    def test_restore_refuses_occupied_primary_workspace(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            config = {"session": "default", "expected_cwd": td,
                      "state_dir": td, "restore_enabled": True,
                      "primary_backend": "pi",
                      "primary_session_path": os.path.join(
                          td, "pi-primary", "orchestrator.jsonl")}

            def fake_run(argv, **kwargs):
                if argv[-2:] == ["workspace", "list"]:
                    payload = {"workspaces": [{"label": "sb-secondbrain-pi-primary",
                                                "workspace_id": "w2"}]}
                elif argv[-2:] == ["pane", "list"]:
                    payload = {"panes": [{"workspace_id": "w2", "agent": "pi",
                                          "cwd": td, "pane_id": "w2:p1"}]}
                else:
                    payload = {}
                return SimpleNamespace(returncode=0,
                    stdout=json.dumps({"result": payload}), stderr="")

            transport = ds.HerdrTransport(config, run_subprocess=fake_run)
            result = transport.restore_primary_pi()
            self.assertFalse(result["ok"])
            self.assertIn("occupied or ambiguous", result["reason"])


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.state_dir, self.usage_dir, self.tmp = make_env()
        write_usage(self.usage_dir, "codex", fresh(CODEX_FIXTURE))
        write_usage(self.usage_dir, "zai", fresh(ZAI_FIXTURE))

    def sup(self, **tkw):
        """Returns (supervisor, fake_transport) with the transport held
        explicitly so test assertions type-check. tick() is pinned to the
        fixture clock NOW so usage fixtures stay fresh."""
        tr = ds.FakeTransport(**tkw)
        s = make_sup(self.state_dir, self.usage_dir, tr)
        s_tick = s.tick

        def tick(now=NOW):
            return s_tick(now=now)
        s.tick = tick  # type: ignore[method-assign]
        return s, tr

    def checkpoint(self, sup, op_id, evidence_file, checks=None):
        with open(evidence_file, "w") as f:
            f.write("evidence content")
        rc = ds.main(["--state-dir", self.state_dir,
                      "--usage-dir", self.usage_dir,
                      "checkpoint", "--op-id", op_id,
                      "--session", "s-test",
                      "--file", evidence_file,
                      "--check", "pyright clean"] +
                     (["--check", checks] if checks else []))
        return rc

    def test_dispatch_when_ready(self):
        sup, tr = self.sup()
        op = init_op(sup)
        st = sup.tick()
        self.assertEqual(st["state"], "CHECKPOINTING")
        self.assertEqual(st["operation"]["status"], "dispatched")
        self.assertEqual(st["operation"]["attempt"], 1)
        # dispatch intent was durable BEFORE submission (order check)
        self.assertIsNotNone(st["operation"]["dispatch_intent_at"])

    def test_codex_cutoff_waits(self):
        c = fresh(CODEX_FIXTURE); c["limits"][0]["percent"] = 0.93
        write_usage(self.usage_dir, "codex", c)
        sup, tr = self.sup()
        init_op(sup)
        st = sup.tick()
        self.assertEqual(st["state"], "WAITING_FOR_CODEX")
        self.assertTrue(st["quota_wait"])
        self.assertEqual(tr.sent, [])  # nothing dispatched

    def test_zai_cutoff_waits_then_staggered_reset_dispatches(self):
        z = fresh(ZAI_FIXTURE); z["limits"][0]["percent"] = 0.96
        write_usage(self.usage_dir, "zai", z)
        sup, tr = self.sup()
        init_op(sup)
        self.assertEqual(sup.tick()["state"], "WAITING_FOR_ZAI")
        # zai short window rolls over with fresh low percent
        z2 = fresh(ZAI_FIXTURE); z2["limits"][0]["percent"] = 0.10
        z2["limits"][0]["resetsAt"] = iso_t(NOW + datetime.timedelta(hours=5))
        write_usage(self.usage_dir, "zai", z2)
        st = sup.tick()
        self.assertEqual(st["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 1)  # zero LLM wake logic

    def test_both_cutoff_waits_for_both(self):
        c = fresh(CODEX_FIXTURE); c["limits"][0]["percent"] = 0.93
        z = fresh(ZAI_FIXTURE); z["limits"][0]["percent"] = 0.96
        write_usage(self.usage_dir, "codex", c)
        write_usage(self.usage_dir, "zai", z)
        sup, tr = self.sup()
        init_op(sup)
        self.assertEqual(sup.tick()["state"], "WAITING_FOR_BOTH")

    def test_receipt_completes(self):
        sup, tr = self.sup()
        op = init_op(sup)
        sup.tick()
        ev = os.path.join(self.tmp, "ev.txt")
        self.assertEqual(self.checkpoint(sup, op["id"], ev), 0)
        st = sup.tick()
        self.assertEqual(st["state"], "COMPLETE")
        self.assertTrue(st["operation"]["accepted_evidence"]["file_hashes"])
        self.assertEqual(len(tr.sent), 1)

    def test_completed_replay_no_duplicate(self):
        sup, tr = self.sup()
        op = init_op(sup)
        sup.tick()
        ev = os.path.join(self.tmp, "ev.txt")
        self.checkpoint(sup, op["id"], ev)
        sup.tick()
        n = len(tr.sent)
        st = sup.tick()
        for _ in range(2):
            st = sup.tick()  # sticky terminal
        self.assertEqual(len(tr.sent), n)
        self.assertEqual(st["state"], "COMPLETE")

    def test_receipt_requires_real_evidence(self):
        sup, tr = self.sup()
        op = init_op(sup)
        sup.tick()
        # no --file/--commit -> rejected
        rc = ds.main(["--state-dir", self.state_dir,
                      "--usage-dir", self.usage_dir,
                      "checkpoint", "--op-id", op["id"],
                      "--session", "uuid-ok",
                      "--check", "trust me"])
        self.assertEqual(rc, 1)
        st = sup.tick()  # still CHECKPOINTING, nothing accepted
        self.assertEqual(st["state"], "CHECKPOINTING")

    def test_malformed_receipt_recovers_not_repeats(self):
        sup, tr = self.sup()
        op = init_op(sup)
        sup.tick()
        rp = st_rpath = os.path.join(self.state_dir, "receipts",
                                     f"{op['id']}-a1.json")
        os.makedirs(os.path.dirname(rp), exist_ok=True)
        with open(rp, "w") as f:
            json.dump({"op_id": op["id"], "attempt": 1, "evidence": {}}, f)
        st = sup.tick()
        self.assertEqual(st["state"], "RECOVERING")
        self.assertEqual(len(tr.sent), 1)  # no blind resubmit

    def test_worker_crash_detected_by_tick(self):
        sup, tr = self.sup()
        init_op(sup)
        sup.tick()
        tr.validate_result = {
            "ok": False, "reason": "pane p-test missing"}
        st = sup.tick()
        self.assertEqual(st["state"], "RECOVERING")
        self.assertEqual(st["operation"]["status"], "receipt_pending")
        self.assertIn("never blind resubmit",
                      st["operation"]["next_safe_action"])
        self.assertEqual(len(tr.sent), 1)

    def test_approval_gate_blocks_then_releases(self):
        sup, tr = self.sup()
        init_op(sup, approval_gate=True)
        st = sup.tick()
        self.assertEqual(st["state"], "BLOCKED_ON_APPROVAL")
        self.assertEqual(tr.sent, [])  # never dispatched pre-gate
        open(os.path.join(self.state_dir, "approve.flag"), "w").close()
        st = sup.tick()
        self.assertEqual(st["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 1)

    def test_manual_pause_and_stop(self):
        sup, tr = self.sup()
        init_op(sup)
        sup.tick()
        open(os.path.join(self.state_dir, "pause.flag"), "w").close()
        st = sup.tick()
        self.assertEqual(st["state"], "PAUSED")
        self.assertTrue(st["operation"].get("interrupted_for"))
        # pause release resumes
        os.unlink(os.path.join(self.state_dir, "pause.flag"))
        st = sup.tick()
        # release returns to RUNNING (op still dispatched, receipt pending)
        self.assertIn(st["state"], ("CHECKPOINTING", "RECOVERING", "RUNNING"))
        # stop is sticky
        open(os.path.join(self.state_dir, "stop.flag"), "w").close()
        st = sup.tick()
        self.assertEqual(st["state"], "STOPPED")
        self.assertEqual(sup.tick()["state"], "STOPPED")

    def test_paused_restart_survives_and_resumes(self):
        sup, tr = self.sup()
        init_op(sup)
        st = sup.tick()  # dispatched
        open(os.path.join(self.state_dir, "pause.flag"), "w").close()
        sup.tick()
        # "restart": brand-new Supervisor instance reads persisted state
        tr2 = ds.FakeTransport()
        sup2 = make_sup(self.state_dir, self.usage_dir, tr2)
        st = sup2.tick(now=NOW)
        self.assertEqual(st["state"], "PAUSED")
        self.assertEqual(len(tr2.sent), 0)  # no duplicate dispatch
        os.unlink(os.path.join(self.state_dir, "pause.flag"))
        st = sup2.tick(now=NOW)
        self.assertEqual(st["operation"]["attempt"], 1)  # same attempt kept

    def test_ambiguous_dispatch_failure_no_resubmit(self):
        """Dispatch raises after durable intent -> crash-safe, no resubmit."""
        sup, tr = self.sup(fail_dispatch=True)
        init_op(sup)
        self.assertEqual(sup.tick()["state"], "RECOVERING")
        # restart: intent was durable; a new instance sees dispatched intent
        tr2 = ds.FakeTransport()
        sup2 = make_sup(self.state_dir, self.usage_dir, tr2)
        st = sup2.tick(now=NOW)
        # the previously failed submit did not record a prompt id; recovery
        # must not blindly resubmit (stays in RECOVERING for the parent)
        self.assertEqual(len(tr2.sent), 0)

    def test_queue_continuity_no_complete_between_ops(self):
        sup, tr = self.sup()
        op = init_op(sup)
        sup.cmd_enqueue(goal="op2", scope="s2", branch="b2",
                        base_commit="bf03d83", milestone="m2",
                        prompt_path="/p/P2.md", depends_on=[op["id"]])
        sup.tick()
        ev = os.path.join(self.tmp, "ev.txt")
        self.checkpoint(sup, op["id"], ev)
        st = sup.tick()   # completes op1, advances queue -> RUNNING
        self.assertEqual(st["state"], "RUNNING")
        self.assertEqual(st["operation"]["goal"], "op2")
        st = sup.tick()   # dispatches op2
        self.assertEqual(st["state"], "CHECKPOINTING")
        self.assertEqual(len(st["completed_operations"]), 1)
        self.assertEqual(len(tr.sent), 2)
        op2 = st["operation"]
        ev2 = os.path.join(self.tmp, "ev2.txt")
        self.checkpoint(sup, op2["id"], ev2)
        st = sup.tick()
        self.assertEqual(st["state"], "COMPLETE")  # only now, queue empty

    def test_changed_evidence_is_rejected(self):
        sup, tr = self.sup()
        op = init_op(sup); sup.tick()
        ev = os.path.join(self.tmp, "proof")
        self.checkpoint(sup, op["id"], ev)
        with open(ev, "w") as handle:
            handle.write("edited after checkpoint")
        state = sup.tick()
        self.assertEqual(state["state"], "RECOVERING")
        self.assertIn("changed", state["operation"]["rejected_evidence"])
        self.assertEqual(len(tr.sent), 1)

    def test_late_success_precedes_deadline(self):
        sup, tr = self.sup()
        op = init_op(sup); sup.tick()
        self.checkpoint(sup, op["id"], os.path.join(self.tmp, "proof"))
        st = sup.load()
        assert st is not None
        st["operation"]["dispatched_at"] = iso_t(NOW - datetime.timedelta(hours=1))
        sup.save(st)
        self.assertEqual(sup.tick()["state"], "COMPLETE")
        self.assertEqual(len(tr.sent), 1)

    def test_stale_usage_interrupts_owned_operation_once(self):
        sup, tr = self.sup(); init_op(sup); sup.tick()
        write_usage(self.usage_dir, "codex", fresh(CODEX_FIXTURE, 5))
        self.assertEqual(sup.tick()["state"], "WAITING_FOR_CODEX")
        sup.tick()
        self.assertEqual(len(tr.interrupts), 1)

    def test_staggered_resets_in_state_machine(self):
        sup, tr = self.sup(); init_op(sup)
        c = fresh(CODEX_FIXTURE); c["limits"][0]["percent"] = .94
        z = fresh(ZAI_FIXTURE); z["limits"][0]["percent"] = .97
        write_usage(self.usage_dir, "codex", c)
        write_usage(self.usage_dir, "zai", z)
        self.assertEqual(sup.tick()["state"], "WAITING_FOR_BOTH")
        c["limits"][0]["percent"] = .01
        write_usage(self.usage_dir, "codex", c)
        self.assertEqual(sup.tick()["state"], "WAITING_FOR_ZAI")
        self.assertEqual(tr.sent, [])
        z["limits"][0]["percent"] = .01
        write_usage(self.usage_dir, "zai", z)
        self.assertEqual(sup.tick()["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 1)

    def test_weekly_does_not_block_dispatch_after_short_reset(self):
        sup, tr = self.sup(); init_op(sup)
        st = sup.load()
        st["known_window_labels"] = {"codex": ["5h window", "Weekly (7-day)"]}
        sup.save(st)
        c = fresh(CODEX_FIXTURE)
        c["limits"][0]["percent"] = .01
        c["limits"][1]["percent"] = 1.0
        write_usage(self.usage_dir, "codex", c)
        self.assertEqual(sup.tick()["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 1)

    def test_disappearing_weekly_does_not_trip_saved_window_guard(self):
        sup, tr = self.sup(); init_op(sup)
        st = sup.load()
        st["known_window_labels"] = {"codex": ["5h window", "Weekly (7-day)"]}
        sup.save(st)
        c = fresh(CODEX_FIXTURE); c["limits"] = c["limits"][:1]
        write_usage(self.usage_dir, "codex", c)
        self.assertEqual(sup.tick()["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 1)

    def test_window_rename_does_not_trip_disappeared_guard(self):
        """The widget renamed "Session (5h)" to "Session (5-hour)" on
        25 Oct 2026; a rename of the SAME window must not read as a
        disappeared window (which wait-forever'd the live daemon)."""
        sup, tr = self.sup()
        init_op(sup)
        st = sup.load()
        assert st is not None
        st["known_window_labels"] = {"zai": ["Session (5h)"],
                                     "codex": ["5h window"]}
        sup.save(st)
        z = fresh(ZAI_FIXTURE)
        z["limits"][0]["label"] = "Session (5-hour)"
        z["limits"][0]["percent"] = .01
        write_usage(self.usage_dir, "zai", z)
        write_usage(self.usage_dir, "codex", fresh(CODEX_FIXTURE))
        self.assertEqual(sup.tick()["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 1)

    def test_inactive_zero_session_survives_rename(self):
        """The zai inactive-session special case (0%, empty reset) must
        still be recognized under the renamed label."""
        sup, tr = self.sup()
        init_op(sup)
        z = fresh(ZAI_FIXTURE)
        z["limits"][0]["label"] = "Session (5-hour)"
        z["limits"][0]["percent"] = 0
        z["limits"][0]["resetsAt"] = ""
        write_usage(self.usage_dir, "zai", z)
        write_usage(self.usage_dir, "codex", fresh(CODEX_FIXTURE))
        self.assertEqual(sup.tick()["state"], "CHECKPOINTING")

    def test_healthy_provider_does_not_need_reset(self):
        sup, tr = self.sup(); init_op(sup)
        c = fresh(CODEX_FIXTURE); c["limits"][0]["percent"] = .94
        z = fresh(ZAI_FIXTURE); z["limits"][0]["percent"] = .87
        write_usage(self.usage_dir, "codex", c)
        write_usage(self.usage_dir, "zai", z)
        self.assertEqual(sup.tick()["state"], "WAITING_FOR_CODEX")
        c["limits"][0]["percent"] = .01
        write_usage(self.usage_dir, "codex", c)
        self.assertEqual(sup.tick()["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 1)

    def test_quota_recovered_while_frontend_busy_clears_wait_state(self):
        sup, transport = self.sup()
        init_op(sup)
        codex = fresh(CODEX_FIXTURE)
        codex["limits"][0]["percent"] = .93
        write_usage(self.usage_dir, "codex", codex)
        self.assertEqual(sup.tick()["state"], "WAITING_FOR_CODEX")
        write_usage(self.usage_dir, "codex", fresh(CODEX_FIXTURE))
        transport.validate_result = {"ok":False, "reason":"agent_status 'working' not dispatchable"}
        state = sup.tick()
        self.assertEqual(state["state"], "RUNNING")
        self.assertFalse(state["quota_wait"])
        self.assertEqual(transport.sent, [])

    def test_repeated_checkpoint_is_idempotent(self):
        sup, tr = self.sup(); op = init_op(sup); sup.tick()
        ev = os.path.join(self.tmp, "proof")
        self.assertEqual(self.checkpoint(sup, op["id"], ev), 0)
        self.assertEqual(self.checkpoint(sup, op["id"], ev), 0)
        self.assertEqual(sup.tick()["state"], "COMPLETE")

    def test_blocked_checkpoint_is_sticky(self):
        sup, tr = self.sup(); op = init_op(sup); sup.tick()
        ev = os.path.join(self.tmp, "proof")
        self.checkpoint(sup, op["id"], ev)
        st = sup.load(); assert st is not None
        path = st["operation"]["receipt_path"]
        with open(path) as handle: rec = json.load(handle)
        rec["outcome"] = "blocked"; rec["note"] = "manual promotion required"
        with open(path, "w") as handle: json.dump(rec, handle)
        self.assertEqual(sup.tick()["state"], "BLOCKED_ON_APPROVAL")
        self.assertEqual(sup.tick()["state"], "BLOCKED_ON_APPROVAL")
        self.assertEqual(len(tr.sent), 1)

        ds.atomic_flag(sup.approve_flag)
        resumed = sup.tick()
        self.assertEqual(resumed["state"], "CHECKPOINTING")
        self.assertNotEqual(resumed["operation"]["id"], op["id"])
        self.assertEqual(len(tr.sent), 2)
        self.assertEqual(sup.tick()["state"], "CHECKPOINTING")
        self.assertEqual(len(tr.sent), 2)

    def test_one_instance_lock(self):
        import dev_supervisor as m
        init_op(self.sup()[0])  # state must exist for status
        with m.RunOwnerLock(self.state_dir):
            with self.assertRaises(RuntimeError):
                with m.RunOwnerLock(self.state_dir):
                    pass
        # control commands do NOT need the run-owner lock while held
        with m.RunOwnerLock(self.state_dir):
            st = ds.main(["--state-dir", self.state_dir,
                          "--usage-dir", self.usage_dir, "status"])
        self.assertEqual(st, 0)


class NativeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.state, self.usage, self.tmp = make_env()
        self.now = ds.utcnow()
        self.uuid = "11111111-1111-4111-8111-111111111111"
        self.cwd = os.getcwd()
        self.config = {"session":"unit-test", "pane":"w9:p3", "codex_uuid":self.uuid,
                       "expected_cwd":self.cwd, "restore_enabled":True, "state_dir":self.state}
        self.entry = {"agent":"codex", "pane_id":"w9:p3", "cwd":self.cwd,
                      "agent_status":"idle", "state_change_seq":1,
                      "agent_session":{"agent":"codex", "source":"herdr:codex",
                                       "kind":"id", "value":self.uuid}}
        self.agents = [self.entry]
        self.calls = []
        self.messages = []
        def run(argv, **kwargs):
            from types import SimpleNamespace
            self.calls.append(argv)
            cmd = argv[3:]
            payload = {}
            if cmd[:2] == ["agent","list"]:
                payload = {"agents":self.agents}
            elif cmd[:2] == ["agent","prompt"]:
                self.messages.append(cmd[3])
                target = next(a for a in self.agents if a["pane_id"] == cmd[2])
                target["agent_status"] = "working"
            elif cmd[:2] == ["agent","send-keys"]:
                next(a for a in self.agents if a["pane_id"] == cmd[2])["agent_status"] = "idle"
            elif cmd[:2] == ["pane","process-info"]:
                payload = {"process_info":{"shell_pid":400, "foreground_process_group_id":400,
                           "foreground_processes":[{"pid":400,"name":"bash"}]}}
            elif cmd[:2] == ["pane","list"]:
                payload = {"panes":[{"pane_id":"w9:p3","cwd":self.cwd}]}
            elif cmd[:2] == ["agent","start"]:
                kind = cmd[cmd.index("--kind")+1]
                if kind == "codex":
                    self.entry["agent_status"] = "idle"
                    self.agents.append(self.entry)
                else:
                    path = cmd[cmd.index("--session")+1]
                    self.agents.append({"agent":"pi","pane_id":"w9:p2","cwd":self.cwd,
                        "agent_status":"idle","agent_session":{"kind":"path","value":path}})
            return SimpleNamespace(returncode=0, stdout=json.dumps({"result":payload}), stderr="")
        self.transport = ds.HerdrTransport(self.config, run_subprocess=run)
        self.sup = ds.Supervisor(self.state,self.usage,self.config,self.transport)
        head = subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
        branch = subprocess.check_output(["git","branch","--show-current"],text=True).strip()
        prompt = os.path.join(self.tmp,"prompt.md")
        with open(prompt,"w") as handle: handle.write("offline test only")
        self.sup.cmd_init("test recovery","offline only",branch,head,"m",prompt)
        self.write_quota(self.now)

    def write_quota(self, now, codex=.2, zai=.2):
        for name, template, used in [("codex",CODEX_FIXTURE,codex),("zai",ZAI_FIXTURE,zai)]:
            rec = json.loads(json.dumps(template)); rec["updatedAt"] = iso_t(now)
            for window in rec["limits"]:
                window["percent"] = used
                window["resetsAt"] = iso_t(now+datetime.timedelta(days=7))
            write_usage(self.usage,name,rec)

    def test_active_cutoff_resumes_with_recovery_not_original_prompt(self):
        self.sup.tick(now=self.now)
        later = self.now+datetime.timedelta(seconds=60)
        self.write_quota(later,codex=.93)
        self.assertEqual(self.sup.tick(now=later)["state"],"WAITING_FOR_CODEX")
        self.assertEqual(self.entry["agent_status"],"idle")
        recovered = later+datetime.timedelta(seconds=60)
        self.write_quota(recovered)
        self.sup.tick(now=recovered)
        observed = recovered+datetime.timedelta(seconds=31)
        self.write_quota(observed)
        self.sup.tick(now=observed)
        self.assertEqual(len(self.messages),2)
        self.assertNotEqual(self.messages[0],self.messages[1])
        self.assertIn("RECOVERY REVIEW",self.messages[1])
        self.assertIn("Never repeat",self.messages[1])

    def test_codex_process_crash_restores_exact_saved_uuid(self):
        self.sup.tick(now=self.now)
        self.agents.clear()
        later = self.now+datetime.timedelta(seconds=60)
        self.write_quota(later)
        self.assertEqual(self.sup.tick(now=later)["state"],"RECOVERING")
        starts = [a for a in self.calls if a[3:5] == ["agent","start"]]
        self.assertEqual(len(starts),1)
        self.assertIn(self.uuid,starts[0])
        self.assertNotIn("--last",starts[0])
        self.assertEqual(len(self.messages),1)
        self.assertEqual(self.entry["agent_status"],"idle")

    def test_worker_crash_restores_session_then_continues_missing_work(self):
        self.sup.tick(now=self.now)
        path = os.path.join(self.tmp,"worker.jsonl")
        with open(path,"w") as handle: handle.write("{}\n")
        prompt = os.path.join(self.tmp, "worker-task.md")
        with open(prompt, "w") as handle: handle.write("unfinished offline work")
        st=self.sup.load(); assert st is not None
        st["operation"]["workers"]=[{"id":"job-123","pane":"w9:p2","session_path":path,
            "status":"active","prompt_path":prompt,"prompt_sha256":ds.sha256_file(prompt)}]
        self.sup.save(st)
        later=self.now+datetime.timedelta(seconds=60)
        self.write_quota(later); self.sup.tick(now=later)
        starts=[a for a in self.calls if a[3:5]==["agent","start"]]
        self.assertEqual(len(starts),1); self.assertIn(path,starts[0])
        self.sup.tick(now=later)
        self.assertIn("Continue ONLY unfinished work",self.messages[-1])
        self.sup.tick(now=later)
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages),1)

    def test_two_paused_workers_each_reserve_headroom(self):
        self.sup.tick(now=self.now)
        st = self.sup.load(); assert st is not None
        workers = []
        for n in (1, 2):
            prompt = os.path.join(self.tmp, f"worker-{n}.md")
            with open(prompt, "w") as handle: handle.write(f"independent task {n}")
            path = os.path.join(self.tmp, f"worker-{n}.jsonl")
            workers.append({"id":f"job-{n}", "pane":f"w9:p{n}", "session_path":path,
                "status":"paused", "prompt_path":prompt, "prompt_sha256":ds.sha256_file(prompt)})
            self.agents.append({"agent":"pi", "pane_id":f"w9:p{n}", "cwd":self.cwd,
                "agent_status":"idle", "agent_session":{"kind":"path", "value":path}})
        st["operation"]["workers"] = workers
        self.sup.save(st)
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, zai=.87)
        self.sup.tick(now=later)
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 1)
        self.sup.tick(now=later)
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 1)
        saved = self.sup.load(); assert saved is not None
        self.assertEqual([w["status"] for w in saved["operation"]["workers"]],
                         ["active", "paused"])

    def test_codex_wait_keeps_reserved_zai_worker_running_then_manual_pause_stops_it(self):
        self.sup.tick(now=self.now)
        path = os.path.join(self.tmp, "worker-running.jsonl")
        job = {"id":"running", "pane":"w9:p2", "session_path":path, "status":"active"}
        pi = {"agent":"pi", "pane_id":"w9:p2", "cwd":self.cwd,
              "agent_status":"working", "agent_session":{"kind":"path", "value":path}}
        self.agents.append(pi)
        st = self.sup.load(); st["operation"]["workers"] = [job]; self.sup.save(st)
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, codex=.93, zai=.2)
        saved = self.sup.tick(now=later)
        self.assertEqual(saved["state"], "WAITING_FOR_CODEX")
        self.assertEqual(pi["agent_status"], "working")
        self.assertEqual(saved["operation"]["workers"][0]["status"], "active")
        ds.atomic_flag(self.sup.pause_flag)
        self.sup.tick(now=later)
        self.assertEqual(pi["agent_status"], "idle")

    def test_active_orchestrator_can_delegate_when_codex_start_ceiling_is_reached(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        self.sup.tick(now=self.now)
        self.write_quota(self.now, codex=.9, zai=.2)
        path = os.path.join(self.tmp, "offload.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"type":"model_change", "provider":"zai", "modelId":"glm-5.3-flash"}) + "\n")
        prompt = os.path.join(self.tmp, "offload.md")
        with open(prompt, "w") as f: f.write("bounded offline task")
        self.agents.append({"agent":"pi", "pane_id":"w9:p2", "cwd":self.cwd,
            "agent_status":"idle", "agent_session":{"kind":"path", "value":path}})
        op = self.sup.load()["operation"]
        args = SimpleNamespace(cmd="delegate", op_id=op["id"], session_path=path,
                               prompt_path=prompt, pane="w9:p2", goal="offload")
        before = len(self.messages)
        with patch.object(ds, "HerdrTransport", return_value=self.transport):
            self.assertEqual(ds.worker_command(args, self.state, self.usage, self.config), 0)
        self.assertEqual(len(self.messages), before + 1)
        self.assertEqual(self.agents[-1]["agent_status"], "working")
        self.assertEqual(self.sup.load()["operation"]["workers"][0]["reserved"], .05)

    def test_zai_cutoff_stops_reserved_worker(self):
        self.sup.tick(now=self.now)
        path = os.path.join(self.tmp, "worker-running.jsonl")
        pi = {"agent":"pi", "pane_id":"w9:p2", "cwd":self.cwd,
              "agent_status":"working", "agent_session":{"kind":"path", "value":path}}
        self.agents.append(pi)
        st = self.sup.load()
        st["operation"]["workers"] = [{"id":"running", "pane":"w9:p2", "session_path":path, "status":"active"}]
        self.sup.save(st)
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, zai=.96)
        self.assertEqual(self.sup.tick(now=later)["state"], "WAITING_FOR_ZAI")
        self.assertEqual(pi["agent_status"], "idle")

    def test_manual_pause_stops_worker_inherited_by_pending_operation(self):
        st = self.sup.load(); assert st is not None
        path = os.path.join(self.tmp, "inherited.jsonl")
        st["operation"]["workers"] = [{"id":"inherited", "pane":"w9:p2",
            "session_path":path, "status":"active"}]
        self.agents.append({"agent":"pi", "pane_id":"w9:p2", "cwd":self.cwd,
            "agent_status":"working", "agent_session":{"kind":"path", "value":path}})
        self.sup.save(st)
        ds.atomic_flag(self.sup.pause_flag)
        paused = self.sup.tick(now=self.now)
        self.assertEqual(paused["state"], "PAUSED")
        self.assertEqual(paused["operation"]["workers"][0]["status"], "paused")
        interrupts = [a for a in self.calls if a[3:5] == ["agent", "send-keys"]]
        self.assertEqual([a[5] for a in interrupts], ["w9:p2"])



    def _paused_worker(self, name="w1"):
        path = os.path.join(self.tmp, f"{name}.jsonl")
        with open(path, "w") as h:
            h.write("{}\n")
        prompt = os.path.join(self.tmp, f"{name}.md")
        with open(prompt, "w") as h:
            h.write("unfinished offline work")
        job: dict = {"id": f"job-{name}", "pane": "w9:p2", "session_path": path,
               "status": "paused", "prompt_path": prompt,
               "prompt_sha256": ds.sha256_file(prompt)}
        self.agents.append({"agent": "pi", "pane_id": "w9:p2", "cwd": self.cwd,
                            "agent_status": "idle",
                            "agent_session": {"kind": "path", "value": path}})
        st = self.sup.load(); assert st is not None
        st["operation"]["workers"] = [job]
        self.sup.save(st)
        return job

    def test_paused_zai_worker_resumes_once_while_codex_limited(self):
        self.sup.tick(now=self.now)
        self._paused_worker()
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, codex=.93, zai=.2)
        st = self.sup.tick(now=later)
        self.assertEqual(st["state"], "WAITING_FOR_CODEX")
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 1)
        self.assertEqual([a for a in self.calls if a[3:5] == ["agent", "start"]], [])
        self.sup.tick(now=later)  # repeat: no duplicate recovery prompt
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 1)
        saved = self.sup.load(); assert saved is not None
        self.assertEqual(saved["operation"]["workers"][0]["status"], "active")

    def test_missing_zai_worker_restored_while_codex_limited(self):
        self.sup.tick(now=self.now)
        path = os.path.join(self.tmp, "lost.jsonl")
        with open(path, "w") as h:
            h.write("{}\n")
        prompt = os.path.join(self.tmp, "lost.md")
        with open(prompt, "w") as h:
            h.write("unfinished offline work")
        st = self.sup.load(); assert st is not None
        st["operation"]["workers"] = [{"id": "job-lost", "pane": "w9:p9",
            "session_path": path, "status": "paused",
            "prompt_path": prompt, "prompt_sha256": ds.sha256_file(prompt)}]
        self.sup.save(st)
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, codex=.93, zai=.2)
        st = self.sup.tick(now=later)
        self.assertEqual(st["state"], "WAITING_FOR_CODEX")
        starts = [a for a in self.calls if a[3:5] == ["agent", "start"]]
        self.assertEqual(len(starts), 1)
        self.assertIn("--kind", starts[0]); self.assertIn("pi", starts[0])
        self.sup.tick(now=later)
        self.assertEqual(len([a for a in self.calls if a[3:5] == ["agent", "start"]]), 1)

    def test_zai_stale_keeps_paused_worker_closed(self):
        self.sup.tick(now=self.now)
        self._paused_worker()
        later = self.now + datetime.timedelta(seconds=3600)  # usage now stale
        st = self.sup.tick(now=later)
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 0)
        saved = self.sup.load(); assert saved is not None
        self.assertEqual(saved["operation"]["workers"][0]["status"], "paused")

    def test_zai_cutoff_interrupts_and_blocks_resume(self):
        self.sup.tick(now=self.now)
        job = self._paused_worker()
        job["pane"] = "w9:p2"
        working = {"agent": "pi", "pane_id": "w9:p2", "cwd": self.cwd,
                   "agent_status": "working",
                   "agent_session": {"kind": "path", "value": job["session_path"]}}
        self.agents = [self.entry, working]
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, codex=.93, zai=.96)
        self.sup.tick(now=later)
        self.assertEqual(working["agent_status"], "idle")  # interrupted
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 0)
        saved = self.sup.load(); assert saved is not None
        self.assertEqual(saved["operation"]["workers"][0]["status"], "paused")

    def test_zai_hysteresis_holds_resume_but_keeps_registration(self):
        self.sup.tick(now=self.now)
        job = self._paused_worker()
        # fixture models a worker actually paused BY Zai limiting earlier
        job["zai_resume_gate"] = True
        st = self.sup.load(); assert st is not None
        st["operation"]["workers"] = [job]
        self.sup.save(st)
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, codex=.93, zai=.87)  # fresh, above resume_max .85
        self.sup.tick(now=later)
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 0)
        saved = self.sup.load(); assert saved is not None
        self.assertEqual(saved["operation"]["workers"][0]["status"], "paused")
        self.assertEqual(saved["operation"]["workers"][0].get("next_safe_action"),
                         "await Zai resume hysteresis")

    def test_manual_pause_stops_paused_worker_no_recovery(self):
        self.sup.tick(now=self.now)
        job = self._paused_worker()
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, codex=.93, zai=.2)
        ds.atomic_flag(self.sup.pause_flag)
        self.sup.tick(now=later)
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 0)



    def test_codex_reservation_ceiling_does_not_starve_zai_recovery(self):
        self.sup.tick(now=self.now)
        self._paused_worker()
        later = self.now + datetime.timedelta(seconds=60)
        self.write_quota(later, codex=.90, zai=.2)
        st = self.sup.tick(now=later)
        self.assertEqual(st["state"], "CHECKPOINTING")  # current reserved root may finish
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 1)

    def test_actual_stale_tick_then_fresh_zai_resumes_once_during_codex_wait(self):
        self.sup.tick(now=self.now)
        self._paused_worker()
        st = self.sup.load()
        assert st is not None
        st["operation"]["workers"][0]["status"] = "active"
        self.sup.save(st)
        self.agents[-1]["agent_status"] = "working"
        stale = self.now + datetime.timedelta(seconds=3600)
        st = self.sup.tick(now=stale)
        self.assertEqual(st["state"], "WAITING_FOR_BOTH")
        fresh = stale + datetime.timedelta(seconds=60)
        self.write_quota(fresh, codex=.93, zai=.2)
        for _ in range(2):
            st = self.sup.tick(now=fresh)
            self.assertEqual(st["state"], "WAITING_FOR_CODEX")
        self.assertEqual(sum("Recovery for saved task" in t for t in self.messages), 1)
        root_prompts = [a for a in self.calls if a[3:6] == ["agent", "prompt", "w9:p3"]]
        self.assertEqual(len(root_prompts), 1)  # initial operation only


class CollectorCadenceTests(unittest.TestCase):
    def simulate(self, workers=True, state="WAITING_FOR_CODEX", success=True):
        from unittest.mock import patch
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            usage = os.path.join(tmp, "usage")
            os.mkdir(usage)
            sup = make_sup(tmp, usage, ds.FakeTransport())
            init_op(sup)
            st = sup.load()
            assert st is not None
            st["state"] = state
            st["operation"]["workers"] = ([{"status": "active"}] if workers else [])
            sup.save(st)
            clock = [0.0]
            collected, ages = [], []
            last_update = [0.0]
            def refresh(config):
                collected.append(clock[0])
                clock[0] += 45  # real collector's maximum duration
                if success:
                    last_update[0] = clock[0]
                return success
            def tick(*args):
                ages.append(clock[0] - last_update[0])
            def sleep(seconds):
                clock[0] += seconds
                if clock[0] >= 1900:
                    Path(tmp, "stop.flag").touch()
            with patch.object(ds.time, "monotonic", lambda: clock[0]), \
                 patch.object(ds.time, "time", lambda: 1000000 + clock[0]), \
                 patch.object(ds, "refresh_collector", refresh), \
                 patch.object(ds, "do_tick", tick):
                ds.run_loop(tmp, usage, {}, interval=30, sleep_fn=sleep)
            return collected, ages

    def test_unfinished_workers_keep_successful_usage_fresh_during_codex_wait(self):
        calls, ages = self.simulate()
        self.assertGreater(len(calls), 8)
        self.assertLess(max(ages), ds.MAX_RECORD_AGE_S)

    def test_no_workers_use_long_wait_cadence(self):
        calls, _ = self.simulate(workers=False)
        self.assertGreaterEqual(min(b-a for a,b in zip(calls,calls[1:])), 900)

    def test_manual_pause_uses_long_cadence_even_with_registered_workers(self):
        calls, _ = self.simulate(state="PAUSED")
        self.assertGreaterEqual(min(b-a for a,b in zip(calls,calls[1:])), 900)

    def test_collector_failures_back_off_with_bound(self):
        calls, _ = self.simulate(success=False)
        gaps = [b-a for a,b in zip(calls,calls[1:])]
        self.assertGreater(gaps[-1], gaps[0])
        self.assertLessEqual(max(gaps), 975)


if __name__ == "__main__":
    unittest.main(verbosity=2)
