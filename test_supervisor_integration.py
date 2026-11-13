#!/usr/bin/env python3
"""Process-level integration smoke for dev_supervisor.py.

Everything is faked locally: Omarchy usage JSON files are written into a temp
dir; a fake `herdr` executable is prepended to PATH. The real
dev_supervisor.py `run` daemon is launched as a subprocess. No real HERDR,
no model calls, zero quota consumption.

Fake herdr contract exercised (matches the real adapter):
  herdr --session S agent list -> JSON result.agents[] with pane_id,
      agent:"codex", agent_status, state_change_seq, cwd, and
      agent_session:{agent:"codex",kind:"id",source:"herdr:codex",value:UUID}
      (object identity form, NOT a string).
  herdr --session S agent prompt PANE TEXT -> exit 0, prompt_id printed,
      flips agent_status to working, logs the prompt.
  herdr --session S agent send-keys PANE esc -> logs "send-keys PANE esc".

Git guard: the temp repo gets a real commit on the op branch; the commit sha
is used as --base so the ancestor check passes.

Run: /usr/bin/python test_supervisor_integration.py
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.abspath(__file__))
SUPERVISOR = os.path.join(REPO, "dev_supervisor.py")
UUID = "01a15627-5077-76e3-9c53-311e2dc27374"
PANE = "w9:p3"
POLL_S = 10.0

FAKE_HERDR = r'''#!/usr/bin/env python3
import json, os, sys, time
d = os.environ["HFIX_DIR"]
args = sys.argv[1:]
if args[:1] == ["--session"]:
    args = args[2:]
if args[:2] == ["agent", "list"]:
    # a dispatched turn flips to working, then settles back to idle after
    # HFIX_TURN_S seconds (simulating the worker reaching its boundary)
    status = "idle"
    try:
        with open(os.path.join(d, "agent_status")) as f:
            status = f.read().strip() or "idle"
    except OSError:
        pass
    if status == "working":
        try:
            age = time.time() - os.path.getmtime(os.path.join(d, "prompts.log"))
            if age > float(os.environ.get("HFIX_TURN_S", "5")):
                status = "idle"
                with open(os.path.join(d, "agent_status"), "w") as f:
                    f.write("idle")
        except OSError:
            pass
    seq = 1
    try:
        with open(os.path.join(d, "seq")) as f:
            seq = int(f.read().strip()) + 1
    except OSError:
        pass
    with open(os.path.join(d, "seq"), "w") as f:
        f.write(str(seq))
    agents = [{
        "pane_id": os.environ.get("HFIX_PANE", "w9:p3"),
        "agent": "codex", "kind": "id", "agent_status": status,
        "state_change_seq": seq,
        "cwd": os.environ["HFIX_CWD"],
        "agent_session": {"agent": "codex", "kind": "id",
                          "source": "herdr:codex",
                          "value": os.environ["HFIX_UUID"]},
    }]
    print(json.dumps({"result": {"agents": agents}}))
elif args[:2] == ["agent", "prompt"]:
    pane, text = args[2], args[3] if len(args) > 3 else ""
    with open(os.path.join(d, "prompts.log"), "a") as f:
        f.write(pane + "\t" + text.replace("\n", " ") + "\n")
    with open(os.path.join(d, "agent_status"), "w") as f:
        f.write("working")
    print(json.dumps({"prompt_id": "fake-%d" % (time.time_ns() % 100000)}))
elif args[:3] == ["agent", "send-keys", os.environ.get("HFIX_PANE", "w9:p3")] \
        and args[3:4] == ["esc"]:
    with open(os.path.join(d, "interrupts.log"), "a") as f:
        f.write("send-keys %s esc\n" % args[2])
    print("ok")
else:
    print("unsupported: %r" % (args,), file=sys.stderr)
    sys.exit(1)
'''

CODEX = {"schemaVersion": 1, "id": "codex", "name": "Codex",
         "ready": True, "tierLabel": "plus", "limits": [
             {"label": "5h window", "percent": 0.93,
              "resetsAt": "2027-01-01T00:00:00+00:00"},
             {"label": "Weekly (7-day)", "percent": 0.52,
              "resetsAt": "2027-01-01T00:00:00+00:00"}]}
ZAI = {"schemaVersion": 1, "id": "zai", "name": "Z.ai", "ready": True,
       "tierLabel": "Lite", "limits": [
           {"label": "Session (5h)", "percent": 0.96,
            "resetsAt": "2027-01-01T00:00:00+00:00"},
           {"label": "Weekly", "percent": 0.48,
            "resetsAt": "2027-01-01T00:00:00+00:00"}]}
BRANCH = "smoke-1"


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def poll(fn, timeout=POLL_S, msg=""):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = fn()
            if last:
                return last
        except Exception as e:  # poll must survive transient CLI failures
            last = e
        time.sleep(0.15)
    raise AssertionError(
        f"poll timed out after {timeout}s: {msg} (last={last!r})")


class IntegrationSmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="supint-")
        self.state_dir = os.path.join(self.tmp, "state")
        self.usage_dir = os.path.join(self.tmp, "usage")
        self.fix_dir = os.path.join(self.tmp, "herdr-fix")
        self.git_repo = os.path.join(self.tmp, "repo")
        self.bin_dir = os.path.join(self.tmp, "bin")
        for d in (self.state_dir, self.usage_dir, self.fix_dir, self.git_repo,
                  self.bin_dir):
            os.makedirs(d)
        # real git repo: branch + commit so the supervisor git guard passes
        def git(*args):
            r = subprocess.run(["git", "-C", self.git_repo, *args],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()
        git("init", "-b", BRANCH, ".")
        git("config", "user.email", "smoke@test")
        git("config", "user.name", "smoke")
        with open(os.path.join(self.git_repo, "seed.txt"), "w") as f:
            f.write("seed\n")
        git("add", "seed.txt")
        git("commit", "-m", "seed", "--no-verify", "-q")
        self.base_sha = git("rev-parse", "HEAD")
        # fake herdr on PATH
        self.herdr_path = os.path.join(self.bin_dir, "herdr")
        with open(self.herdr_path, "w") as f:
            f.write(FAKE_HERDR)
        os.chmod(self.herdr_path, 0o700)
        # supervisor config via --config (CLI-preserved path)
        self.cfg_path = os.path.join(self.tmp, "supervisor-config.json")
        with open(self.cfg_path, "w") as f:
            json.dump({"session": "default", "pane": PANE,
                       "codex_uuid": UUID, "expected_cwd": self.git_repo,
                       "expected_branch": BRANCH}, f)
        # prompt files must exist: dispatch hashes them as evidence
        self.prompt1 = os.path.join(self.tmp, "PROMPT.md")
        self.prompt2 = os.path.join(self.tmp, "P2.md")
        for path, text in ((self.prompt1, "op one instructions\n"),
                           (self.prompt2, "op two instructions\n")):
            with open(path, "w") as f:
                f.write(text)
        self.write_usage("codex", CODEX)   # both at hard cutoff initially
        self.write_usage("zai", ZAI)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            try:
                p.kill()
                p.wait(timeout=5)
            except Exception as e:  # best-effort cleanup, logged
                print(f"cleanup: kill {p.pid} failed: {e}", file=sys.stderr)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers ---------------------------------------------------
    def env(self):
        e = dict(os.environ)
        e["PATH"] = self.bin_dir + os.pathsep + e["PATH"]
        e["HFIX_DIR"] = self.fix_dir
        e["HFIX_CWD"] = self.git_repo
        e["HFIX_UUID"] = UUID
        e["HFIX_PANE"] = PANE
        return e

    def write_usage(self, provider, record, short=None, weekly=None):
        r = json.loads(json.dumps(record))
        r["updatedAt"] = now_iso()
        if short is not None:
            r["limits"][0]["percent"] = short
        if weekly is not None:
            r["limits"][1]["percent"] = weekly
        with open(os.path.join(self.usage_dir, f"{provider}.json"), "w") as f:
            json.dump(r, f)

    def cli(self, *args, timeout=20):
        return subprocess.run(
            [sys.executable, SUPERVISOR, "--state-dir", self.state_dir,
             "--usage-dir", self.usage_dir, "--config", self.cfg_path,
             *args],
            capture_output=True, text=True, timeout=timeout, env=self.env())

    def start_run(self):
        n = len(self.procs)
        with open(os.path.join(self.tmp, f"run{n}.log"), "w") as out:
            p = subprocess.Popen(
                [sys.executable, SUPERVISOR, "--state-dir", self.state_dir,
                 "--usage-dir", self.usage_dir, "--config", self.cfg_path,
                 "run", "--interval", "0.1", "--no-collector"],
                stdout=out, stderr=subprocess.STDOUT, env=self.env())
        self.procs.append(p)
        return p

    def status(self):
        r = self.cli("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def prompts(self):
        try:
            with open(os.path.join(self.fix_dir, "prompts.log")) as f:
                return [line for line in f.read().splitlines() if line.strip()]
        except FileNotFoundError:
            return []

    def init_op(self):
        r = self.cli("init", "--goal", "integration smoke op",
                     "--scope", "dev_supervisor.py", "--branch", BRANCH,
                     "--base", self.base_sha, "--milestone", "m1",
                     "--prompt-path", self.prompt1,
                     "--provider", "codex")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["op"]

    def checkpoint(self, op_id, evidence, extra=()):
        return self.cli("checkpoint", "--op-id", op_id, "--session",
                        "default", "--file", evidence, "--commit",
                        self.base_sha, "--check",
                        "integration smoke evidence recorded", *extra)

    def run_log(self, idx):
        path = os.path.join(self.tmp, f"run{idx}.log")
        try:
            with open(path) as f:
                return f.read()
        except OSError:
            return ""

    # -- the smoke ---------------------------------------------------
    def test_full_smoke(self):
        op_id = self.init_op()

        # 1) both at cutoff: daemon runs, waits, never prompts
        p1 = self.start_run()
        poll(lambda: self.status()["state"] in
             ("WAITING_FOR_BOTH", "WAITING_FOR_CODEX", "WAITING_FOR_ZAI"),
             msg="expected quota wait state")
        poll(lambda: self.status()["quota_wait"] is True,
             msg="expected quota_wait=true")
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.status()["state"], "WAITING_FOR_BOTH")

        # 2) recover Codex only -> still no prompt
        self.write_usage("codex", CODEX, short=0.30)
        poll(lambda: self.status()["state"] == "WAITING_FOR_ZAI",
             msg="expected WAITING_FOR_ZAI after codex recovery")
        self.assertEqual(self.prompts(), [])

        # 3) recover Zai -> exactly one prompt dispatched
        self.write_usage("zai", ZAI, short=0.40)
        poll(lambda: len(self.prompts()) == 1,
             msg="expected exactly one dispatched prompt")
        poll(lambda: self.status()["state"] == "CHECKPOINTING",
             msg="expected CHECKPOINTING after dispatch; log: " +
                self.run_log(0)[-400:])
        self.assertEqual(len(self.prompts()), 1)
        self.assertTrue(self.prompts()[0].startswith(PANE + "\t"))
        self.assertEqual(self.status()["op"]["attempt"], 1)

        # 4) daemon lock denies a second run instance
        r = subprocess.run(
            [sys.executable, SUPERVISOR, "--state-dir", self.state_dir,
             "--usage-dir", self.usage_dir, "--config", self.cfg_path,
             "run", "--interval", "0.1", "--no-collector"],
            capture_output=True, text=True, timeout=20, env=self.env())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("run instance", r.stdout + r.stderr)

        # 5) status works while the daemon holds run.lock
        st = self.status()
        self.assertTrue(st["ok"])
        self.assertEqual(st["manual"], {"paused": False, "stopped": False})

        # 6) enqueue op2 BEFORE acceptance (COMPLETE is sticky: a later
        # enqueue would never dispatch). Then checkpoint op1 with real
        # evidence -> accepted -> queue advances to op2.
        r = self.cli("enqueue", "--goal", "smoke op two", "--scope", "s2",
                     "--branch", BRANCH, "--base", self.base_sha,
                     "--milestone", "m2",
                     "--prompt-path", self.prompt2)
        self.assertEqual(r.returncode, 0, r.stderr)
        evidence = os.path.join(self.tmp, "evidence.txt")
        with open(evidence, "w") as f:
            f.write("verified integration evidence\n")
        r = self.checkpoint(op_id, evidence)
        self.assertEqual(r.returncode, 0, r.stderr)
        poll(lambda: self.status()["state"] == "RUNNING"
             and self.status()["op"]["goal"] == "smoke op two",
             msg="expected queue advance to op2 after acceptance")
        self.assertEqual(len(self.prompts()), 1)

        # 7) (moved: immutability is asserted on op2 after completion,
        # because acceptance advances the current op and an op1 replay
        # would be rejected as op_id mismatch before the immutability check)

        # 8) op2 dispatch: reservation is retained until settle_until (30s)
        # AND a fresh post-completion usage observation
        time.sleep(31)
        self.write_usage("codex", CODEX, short=0.30)
        self.write_usage("zai", ZAI, short=0.40)
        poll(lambda: len(self.prompts()) == 2, timeout=25,
             msg="expected second op dispatch from queue")

        # 9) SIGKILL + restart -> no duplicate dispatch (intent durable)
        p1.kill()
        p1.wait(timeout=5)
        self.start_run()
        time.sleep(1.5)
        self.assertEqual(len(self.prompts()), 2)

        # 10) manual pause interrupts only the owned op; resume is bounded
        r = self.cli("pause")
        self.assertEqual(r.returncode, 0, r.stderr)
        poll(lambda: self.status()["state"] == "PAUSED",
             msg="expected PAUSED after manual pause")
        iv = os.path.join(self.fix_dir, "interrupts.log")
        self.assertTrue(os.path.exists(iv), "owned op interrupt expected")
        r = self.cli("resume")
        self.assertEqual(r.returncode, 0, r.stderr)
        poll(lambda: self.status()["state"] in
             ("RECOVERING", "CHECKPOINTING", "RUNNING"),
             msg="expected active state after resume")
        # the dispatched op2 prompt appears exactly once: resume enters a
        # bounded recovery review (retry_after 60s), never a blind repeat
        op2_lines = [p for p in self.prompts()
                     if f"attempt 1]" in p and "op two" in p.lower()]
        self.assertLessEqual(len(op2_lines), 1)
        self.assertEqual(len(self.prompts()), 2)

        # 11) receipt for op2 -> COMPLETE; stop control ends the daemon
        ev2 = os.path.join(self.tmp, "evidence2.txt")
        with open(ev2, "w") as f:
            f.write("op2 evidence\n")
        op2_id = self.status()["op"]["id"]
        r = self.checkpoint(op2_id, ev2)
        self.assertEqual(r.returncode, 0, r.stderr)
        poll(lambda: self.status()["state"] == "COMPLETE",
             msg="expected COMPLETE after op2 receipt")
        # changed evidence on the completed op2 receipt -> immutable, rejected
        with open(ev2, "a") as f:
            f.write("tampered\n")
        r = self.checkpoint(op2_id, ev2)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("immutable", r.stdout)
        r = self.cli("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        poll(lambda: self.status()["state"] == "STOPPED",
             msg="expected STOPPED")
        poll(lambda: self.procs[-1].poll() is not None, timeout=10,
             msg="daemon must exit on stop flag")

    def test_malformed_receipt_rejected(self):
        op_id = self.init_op()
        self.write_usage("codex", CODEX, short=0.30)
        self.write_usage("zai", ZAI, short=0.40)
        self.start_run()
        poll(lambda: len(self.prompts()) == 1, msg="expected dispatch")
        rp = os.path.join(self.state_dir, "receipts", f"{op_id}-a1.json")
        os.makedirs(os.path.dirname(rp), exist_ok=True)
        with open(rp, "w") as f:
            json.dump({"op_id": op_id, "attempt": 1,
                       "evidence": {"note": "trust me, no hashes"}}, f)
        poll(lambda: self.status()["state"] == "RECOVERING",
             msg="malformed receipt must drive bounded RECOVERING, not accept")
        self.assertEqual(len(self.prompts()), 1)  # never blindly resubmitted


if __name__ == "__main__":
    unittest.main(verbosity=2)
