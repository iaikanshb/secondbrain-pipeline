#!/usr/bin/env python3
"""dev_supervisor.py — deterministic quota supervisor for HERDR+Codex dev loops.

Stdlib only, Python 3.10+. Two-lock design:
  run.lock   — held only by the `run` daemon (Restart=on-failure service)
  state.lock — brief lock around each state mutation (tick/checkpoint)
status/pause/resume/stop stay callable while the daemon holds run.lock:
status reads the atomic state.json; controls write flag files atomically.

Quota data comes only from Omarchy collector records (~/.local/state/
omarchy/agents/usage/{codex,zai}.json, refreshed by the collector command);
no provider API calls, no UI scraping.

Real record schema (enforced, never normalized/invented):
  {schemaVersion:1, id:"codex"|"zai", ready:true,
   updatedAt:"2026-10-19T22:11:37.551524+00:00",
   limits:[{label:"5h window"|"Session (5h)"|"Weekly (7-day)"|"Weekly",
            percent:<fraction 0..1>, resetsAt:"...+00:00"}]}
Label classes: *week* -> weekly; *5h*/*session* -> short; any other label is
an extra window that still constrains. The user-confirmed Codex Go profile
accepts exactly the collector's `720h window` as its monthly allowance.
Weekly windows are informational only, per the user's latest policy.
Headroom is measured against the provider hard cutoff, not 1.0.
A scheduling window reset in the past fails closed even if updatedAt is fresh
(a rolled-over window without fresh low measurement is not recovery).
Z.ai's fresh zero-use Session (5h) window has an empty reset until activated;
this exact observed provider state is recognized without inventing a date.

Per-provider policy (user policy update; supersedes any universal cutoff):
  codex: hard cutoff 0.92, start ceiling 0.85, resume hysteresis 0.82
  zai:   hard cutoff 0.95, start ceiling 0.88, resume hysteresis 0.85
  reservation 0.05 + lag margin 0.02 (start ceiling = cutoff - 0.07)

CLI: init / status / pause / resume / stop / tick / run / quota /
     checkpoint / codex-uuid
"""
import argparse
import contextlib
import datetime
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import cast

DEFAULT_STATE_DIR = os.path.expanduser("~/.local/state/secondbrain-development")
DEFAULT_USAGE_DIR = os.path.expanduser("~/.local/state/omarchy/agents/usage")
PROVIDERS = ("codex", "zai")
MAX_RECORD_AGE_S = 180.0
RESET_PAST_GRACE_S = 0.0
# Keep each orchestration turn bounded to ten minutes. Longer worker jobs
# persist their identity and continue across explicit review checkpoints.
CHECKPOINT_DEADLINE_S = 600
DEFAULT_TICK_INTERVAL_S = 30.0

PROVIDER_POLICY = {
    "codex": {"hard_cutoff": 0.92, "start_ceiling": 0.85, "resume_max": 0.82},
    "zai": {"hard_cutoff": 0.95, "start_ceiling": 0.88, "resume_max": 0.85},
}
RESERVATION = 0.05
LAG_MARGIN = 0.02
for _p, _pol in PROVIDER_POLICY.items():
    assert abs(_pol["start_ceiling"] -
               (_pol["hard_cutoff"] - RESERVATION - LAG_MARGIN)) < 1e-9
    assert abs(_pol["resume_max"] - (_pol["hard_cutoff"] - 0.10)) < 1e-9

VALID_STATES = {
    "INITIALIZING", "RUNNING", "CHECKPOINTING", "WAITING_FOR_CODEX",
    "WAITING_FOR_ZAI", "WAITING_FOR_BOTH", "BLOCKED_ON_APPROVAL",
    "RECOVERING", "COMPLETE", "FAILED_REQUIRES_INTERVENTION",
    "PAUSED", "STOPPED", "WAITING_FOR_TASK_RETRY", "WAITING_FOR_WORKER",
}
_OK_AGENT_STATUS = {"idle", "done"}

# Free MiniMax lane (primary and the one optional coding worker).
# A verified free-allowance refusal waits an absolute five hours before ONE
# bounded saved-session continuation; a still-limited lane waits another
# five hours.  There is no permanent shutdown for quota exhaustion and no
# paid fallback.
FREE_LIMIT_MIN_DELAY_S = 18000
FREE_LIMIT_STATUS = 429
NON_QUOTA_BACKOFF_S = (600, 1200, 2400)

# Operation states whose checkpoint receipt must still be inspected.  The
# free-lane wait states are included: a checkpoint written before the
# allowance refusal must never be ignored (that would repeat finished work).
RECEIPT_ACTIVE_STATUSES = ("dispatched", "dispatch_intent", "receipt_pending",
                           "free_limit_wait", "continuation_pending", "pending")

# The optional free MiniMax primary remains supported for explicitly
# configured installations.
PRIMARY_AGENT_ID = "sb-orchestrator"
PRIMARY_MODEL_REF = "opencode/minimax-m3.1-flash-free#high"
PRIMARY_MAX_STEPS = 128
PI_PRIMARY_AGENT_ID = "sb-orchestrator-pi"
PI_PRIMARY_MODEL_ID = "glm-5.3"
PI_PRIMARY_THINKING = "high"
CODEX_HANDOFF_PROFILE = "go_monthly"


def scheduling_providers(config):
    """Providers whose *account* windows still gate this lane.

    The free MiniMax primary owns no metered account window: Codex dispatch
    is durably stopped and Z.ai is exhausted, so neither window may gate the
    new primary.  The free allowance is handled natively (absolute deadline).
    """
    if config.get("primary_backend") == "opencode":
        return ()
    if config.get("primary_backend") == "pi":
        return ("zai",)
    return ("codex",) if config.get("worker_backend") == "opencode" else PROVIDERS


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(dt):
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s):
    """Accepts '...Z' and '...+00:00[.frac]' ISO timestamps."""
    t = s.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(t)
    if dt.tzinfo is None:
        raise ValueError("timestamp without timezone")
    return dt.astimezone(datetime.timezone.utc)


def atomic_write_json(path, obj):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-supervisor-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def append_log(state_dir, event):
    line = json.dumps({"t": iso(utcnow()), **event}, sort_keys=True)
    try:
        with open(os.path.join(state_dir, "log.jsonl"), "a") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        print(f"dev_supervisor: log append failed: {e}", file=sys.stderr)


def ensure_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"cannot create {path}: {e}") from e


def atomic_flag(path):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    os.fsync(fd)
    os.close(fd)
    os.replace(tmp, path)
    parent = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


# ---------------------------------------------------------------- quota

def load_usage_record(usage_dir, provider, now=None, codex_profile=None):
    """Validated usage record from the REAL collector schema, or (None, why).

    Fails closed on: schemaVersion != 1, id/provider mismatch, missing or
    non-ready flag, stale or future updatedAt, missing limits, missing
    resetsAt, resetsAt in the past (stale window without fresh rollover),
    nonfinite/out-of-range percent, missing required window classes.
    Weekly entries are optional and informational; only scheduling windows
    require valid utilization/reset fields. Unknown extra windows constrain.
    """
    now = now or utcnow()
    path = os.path.join(usage_dir, f"{provider}.json")
    try:
        with open(path) as f:
            raw = json.load(f)
    except FileNotFoundError:
        return None, "missing record"
    except (OSError, ValueError) as e:
        return None, f"malformed record: {e}"
    if not isinstance(raw, dict):
        return None, "malformed record: not an object"
    if raw.get("schemaVersion") != 1:
        return None, f"unsupported schemaVersion {raw.get('schemaVersion')!r}"
    if raw.get("id") != provider:
        return None, f"id/provider mismatch: {raw.get('id')!r} != {provider!r}"
    if raw.get("ready") is not True:
        return None, "ready is not true"
    updated = raw.get("updatedAt")
    if not isinstance(updated, str):
        return None, "missing updatedAt"
    try:
        ts = parse_ts(updated)
    except (ValueError, TypeError):
        return None, "malformed updatedAt"
    age = (now - ts).total_seconds()
    if age < -5:
        return None, "record from the future"
    if age > MAX_RECORD_AGE_S:
        return None, f"stale record (age {int(age)}s)"
    limits = raw.get("limits")
    if not isinstance(limits, list) or not limits:
        return None, "missing limits"
    windows = []
    labels = set()
    for lim in limits:
        if not isinstance(lim, dict):
            return None, "malformed limit entry"
        label = lim.get("label")
        if not isinstance(label, str) or not label:
            return None, "limit entry without label"
        if "week" in label.lower():
            pct = lim.get("percent")
            percent: float | None = None
            if (isinstance(pct, (int, float)) and not isinstance(pct, bool)
                    and math.isfinite(pct) and 0 <= pct <= 1):
                percent = float(pct)
            windows.append({"label": label, "class": "weekly",
                            "percent": percent,
                            "resetsAt": lim.get("resetsAt"),
                            "informational_only": True})
            continue
        if label in labels:
            return None, "duplicate limit label"
        labels.add(label)
        pct = lim.get("percent")
        if (isinstance(pct, bool) or not isinstance(pct, (int, float))
                or not math.isfinite(pct) or not 0.0 <= pct <= 1.0):
            return None, f"nonfinite/out-of-range percent for {label!r}"
        resets = lim.get("resetsAt")
        if not isinstance(resets, str):
            return None, f"missing resetsAt for {label!r} (fail closed)"
        inactive = (provider == "zai" and pct == 0 and resets == ""
                    and _window_label_key(label) == _window_label_key("Session (5h)"))
        if not inactive:
            try:
                rts = parse_ts(resets)
            except (ValueError, TypeError):
                return None, f"malformed resetsAt for {label!r}"
            if (now - rts).total_seconds() > RESET_PAST_GRACE_S:
                return None, (f"stale reset for {label!r}: window rolled over "
                              f"without fresh measurement")
        low = label.lower()
        if "week" in low:
            wclass = "weekly"
        elif "5h" in low or "session" in low:
            wclass = "short"
        else:
            wclass = "extra"
        window = {"label": label, "class": wclass,
                  "percent": float(pct), "resetsAt": resets}
        if inactive:
            window["reset_state"] = "inactive_zero_use"
        windows.append(window)
    have = {w["class"] for w in windows}
    if provider == "codex" and codex_profile == "go_monthly":
        scheduling = [w for w in windows if w["class"] != "weekly"]
        if (len(scheduling) != 1 or
                scheduling[0]["label"] != "720h window"):
            return None, ("Codex Go monthly profile requires exactly one "
                          "720h window")
        scheduling[0]["class"] = "monthly"
    elif "short" not in have:
        return None, "required short window missing (disappeared?)"
    return {"provider": provider, "windows": windows,
            "updatedAt": updated, "age_s": round(age, 1),
            "tierLabel": raw.get("tierLabel")}, None


def scheduling_windows(windows):
    return [w for w in windows if w["class"] != "weekly"]


def _window_label_key(label):
    """Canonical identity for the window-disappeared check.

    The Z.ai widget has renamed the same window between "Session (5h)"
    and "Session (5-hour)"; a rename must not read as a disappeared
    window (permanent fail-closed).  Hour synonyms collapse to "h".
    """
    key = str(label).strip().lower()
    key = re.sub(r"\s*hours?\b|\s*hrs?\b", "h", key)
    return re.sub(r"[^a-z0-9]", "", key)


def reservations_fit(provider, used, count):
    """Whether an observed fraction covers N operations plus reporting lag."""
    if (provider not in PROVIDER_POLICY or isinstance(used, bool) or
            not isinstance(used, (int, float)) or not math.isfinite(used) or
            isinstance(count, bool) or not isinstance(count, int) or count < 1):
        return False
    return (used + RESERVATION * count + LAG_MARGIN <=
            PROVIDER_POLICY[provider]["hard_cutoff"] + 1e-12)


def quota_state(usage_dir, providers=PROVIDERS, now=None,
                codex_profile=None):
    """Per-provider policy evaluation. Headroom = hard_cutoff - worst window
    (weekly windows informational only). Unknown scheduling data fails closed."""
    now = now or utcnow()
    out = {"ok": True, "wait_for": set(), "cutoff": set(), "providers": {},
           "can_start_new": True, "can_resume": True, "reasons": []}
    for p in providers:
        pol = PROVIDER_POLICY[p]
        rec, err = load_usage_record(usage_dir, p, now=now,
                                     codex_profile=codex_profile)
        if rec is None:
            out["ok"] = False
            out["wait_for"].add(p)
            out["reasons"].append(f"{p}: {err}")
            out["providers"][p] = {"error": err}
            out["can_start_new"] = False
            out["can_resume"] = False
            continue
        scheduling = scheduling_windows(rec["windows"])
        worst = max(w["percent"] for w in scheduling)
        headroom = pol["hard_cutoff"] - worst
        detail = {"worst_consumed": worst,
                  "headroom_to_cutoff": round(headroom, 4),
                  "updatedAt": rec["updatedAt"],
                  "weekly_policy": "informational_only",
                  "windows": rec["windows"]}
        if worst >= pol["hard_cutoff"]:
            out["cutoff"].add(p)
            out["wait_for"].add(p)
            detail["cutoff"] = True
        if any(w["percent"] > pol["start_ceiling"] for w in scheduling):
            out["can_start_new"] = False
        if any(w["percent"] > pol["resume_max"] for w in scheduling):
            out["can_resume"] = False
        out["providers"][p] = detail
    out["ok"] = not out["wait_for"]
    return out


# ---------------------------------------------------------------- locks

class RunOwnerLock:
    """Held exclusively by the `run` daemon."""

    def __init__(self, state_dir):
        self.path = os.path.join(state_dir, "run.lock")
        self.fd = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(self.fd)
            self.fd = None
            if e.errno in (errno.EACCES, errno.EAGAIN):
                raise RuntimeError(
                    "another dev_supervisor run instance owns this state") from e
            raise
        return self

    def __exit__(self, exc_type=None, exc_val=None, exc_tb=None):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None
        return False


class StateLock:
    """Brief lock serializing state mutations (tick/checkpoint)."""

    def __init__(self, state_dir):
        self.path = os.path.join(state_dir, "state.lock")
        self.fd = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type=None, exc_val=None, exc_tb=None):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None
        return False


# ---------------------------------------------------------------- transport

class HerdrTransport:
    """Real HERDR adapter (faked in tests via subprocess argv injection).

    HERDR status is plaintext; identity comes from
    `herdr --session S agent list` whose JSON result.agents[] entries carry
    pane_id, agent, agent_status, cwd, state_change_seq, agent_session.
    """

    def __init__(self, config=None, run_subprocess=None):
        self.config = config or {}
        self._run = run_subprocess or subprocess.run

    def _herdr(self, *args, timeout=20):
        argv = ["herdr", "--session", self.config["session"], *args]
        return self._run(argv, capture_output=True, text=True, timeout=timeout)

    def list_agents(self):
        r = self._herdr("agent", "list")
        if r.returncode != 0:
            raise RuntimeError(f"herdr agent list rc={r.returncode}: "
                               f"{r.stderr.strip()[:200]}")
        try:
            payload = json.loads(r.stdout)
        except ValueError as e:
            raise RuntimeError(f"herdr agent list not JSON: {e}") from e
        agents = payload.get("result", payload).get("agents", [])
        if not isinstance(agents, list):
            raise RuntimeError("herdr agent list: result.agents not a list")
        return agents

    def _opencode_primary_entry(self):
        """Locate the owned free-MiniMax primary pane by exact native argv.

        The installed Mini UI does not report reliable session hooks, so the
        foreground process itself is the identity: exact saved session id,
        exact free model route with the ``high`` variant, exact agent and the
        expected working directory.  A different occupant is a hard failure.
        """
        cfg = self.config
        sid = cfg.get("primary_session")
        if not sid:
            return None
        entries = [a for a in self.list_agents() if a.get("agent") == "opencode"
                   and a.get("pane_id") == cfg.get("pane")]
        if len(entries) != 1:
            return None
        r = self._herdr("pane", "process-info", "--pane", cfg["pane"])
        if r.returncode:
            raise RuntimeError("cannot verify owned OpenCode process")
        processes = json.loads(r.stdout)["result"]["process_info"]["foreground_processes"]
        wanted = (("--session", sid),
                  ("--model", cfg.get("primary_model", PRIMARY_MODEL_REF)),
                  ("--agent", cfg.get("primary_agent", PRIMARY_AGENT_ID)))
        matches = []
        for proc in processes:
            argv = proc.get("argv") or []
            if not argv or "opencode" not in os.path.basename(argv[0]):
                continue
            if proc.get("cwd") != cfg.get("expected_cwd"):
                continue
            if all(argv.count(flag) == 1 and
                   argv[argv.index(flag) + 1:][:1] == [value]
                   for flag, value in wanted):
                matches.append(proc)
        if len(matches) != 1:
            raise RuntimeError("OpenCode primary pane occupant differs from the saved session")
        return entries[0]

    def _pi_primary_entry(self):
        """Find the exact saved non-Flash Pi primary and verify its argv."""
        cfg = self.config
        sid = cfg.get("primary_session_path")
        if not isinstance(sid, str) or not os.path.isabs(sid):
            return None
        entries = [a for a in self.list_agents()
                   if a.get("agent") == "pi"
                   and isinstance(a.get("agent_session"), dict)
                   and a["agent_session"].get("kind") == "path"
                   and a["agent_session"].get("source") == "herdr:pi"
                   and a["agent_session"].get("value") == sid]
        if len(entries) > 1:
            raise RuntimeError("duplicate Pi primary session identity")
        if not entries:
            return None
        entry = entries[0]
        pane = entry.get("pane_id")
        if entry.get("cwd") != cfg.get("expected_cwd") or not isinstance(pane, str):
            raise RuntimeError("Pi primary cwd or pane identity changed")
        r = self._herdr("pane", "process-info", "--pane", pane)
        if r.returncode:
            raise RuntimeError("cannot verify Pi primary process")
        processes = json.loads(r.stdout)["result"]["process_info"]["foreground_processes"]
        pi_processes = [p for p in processes if p.get("name") == "pi"]
        matches = []
        for proc in pi_processes:
            argv = proc.get("argv") or []
            if not isinstance(argv, list) or proc.get("cwd") != cfg.get("expected_cwd"):
                continue
            expected = (("--session", sid), ("--provider", "zai"),
                        ("--model", cfg.get("primary_model", PI_PRIMARY_MODEL_ID)),
                        ("--thinking", cfg.get("primary_thinking", PI_PRIMARY_THINKING)))
            if all(argv.count(flag) == 1 and
                   argv[argv.index(flag) + 1:][:1] == [value]
                   for flag, value in expected):
                matches.append(proc)
        if len(pi_processes) != 1 or len(matches) != 1:
            raise RuntimeError("Pi primary pane occupant differs from saved non-Flash session")
        validate_pi_model(sid, pane, cfg["expected_cwd"], self,
                          model_id=cfg.get("primary_model", PI_PRIMARY_MODEL_ID))
        return entry

    def _validate_opencode_primary(self, session=None, pane=None, cwd=None):
        cfg = self.config
        sid = cfg.get("primary_session")
        if not sid or not cfg.get("pane"):
            return {"ok": False, "reason": "primary session/pane not configured"}
        if not re.fullmatch(r"ses_[A-Za-z0-9]+", str(sid)):
            return {"ok": False, "reason": "primary session id malformed"}
        try:
            entry = self._opencode_primary_entry()
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "reason": f"agent list failed: {e}"}
        if entry is None:
            return {"ok": False, "reason": "saved primary agent_session missing"}
        status = str(entry.get("agent_status", "unknown")).lower()
        if status not in _OK_AGENT_STATUS:
            return {"ok": False,
                    "reason": f"agent_status {status!r} not dispatchable"}
        if entry.get("cwd") != cfg.get("expected_cwd"):
            return {"ok": False, "reason": "controlled thread cwd changed"}
        if session is not None and session != cfg.get("session"):
            return {"ok": False, "reason": "session identity mismatch"}
        try:
            import opencode_worker as oc
            meta = oc.validate(sid, cfg["expected_cwd"],
                                agent_id=cfg.get("primary_agent", PRIMARY_AGENT_ID),
                                max_steps=cfg.get("primary_max_steps", PRIMARY_MAX_STEPS),
                                variant="high")
        except Exception as e:  # oc.WorkerError, OSError, ValueError
            return {"ok": False, "reason": f"native identity check failed: {e}"}
        if meta.get("id") != sid:
            return {"ok": False, "reason": "native session identity mismatch"}
        native_model = meta.get("model") or {}
        if native_model.get("id") != "minimax-m3.1-flash-free" or \
                native_model.get("providerID") != "opencode":
            return {"ok": False, "reason": "native session model mismatch"}
        if meta.get("agent") != cfg.get("primary_agent", PRIMARY_AGENT_ID):
            return {"ok": False, "reason": "native session agent mismatch"}
        try:
            import opencode_worker as oc
            if oc.session_is_active(sid, cfg["expected_cwd"]):
                # The pane reports a stale idle flag; the native service is
                # the authority.  Never dispatch into a running turn.
                return {"ok": False,
                        "reason": "agent_status 'working' not dispatchable "
                                  "(native session is running)"}
        except Exception as e:  # oc.WorkerError, OSError, ValueError
            return {"ok": False, "reason": f"native state unknown: {e}"}
        return {"ok": True, "session": cfg.get("session"), "pane": cfg["pane"],
                "agent_status": status,
                "state_change_seq": entry.get("state_change_seq", 0),
                "agent_session": sid, "native": meta}

    def _validate_pi_primary(self, session=None, pane=None, cwd=None):
        cfg = self.config
        sid = cfg.get("primary_session_path")
        expected_path = os.path.join(cfg.get("state_dir", DEFAULT_STATE_DIR),
                                     "pi-primary", "orchestrator.jsonl")
        if not isinstance(sid, str) or os.path.realpath(sid) != os.path.realpath(expected_path):
            return {"ok": False, "reason": "Pi primary session path is not the pinned state path"}
        try:
            entry = self._pi_primary_entry()
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "reason": f"Pi primary identity failed: {e}"}
        if entry is None:
            return {"ok": False, "reason": "saved Pi primary agent_session missing"}
        status = str(entry.get("agent_status", "unknown")).lower()
        if status not in _OK_AGENT_STATUS:
            return {"ok": False,
                    "reason": f"agent_status {status!r} not dispatchable"}
        if cwd and entry.get("cwd") != cwd:
            return {"ok": False, "reason": "Pi primary cwd mismatch"}
        if session is not None and session != cfg.get("session"):
            return {"ok": False, "reason": "HERDR session identity mismatch"}
        return {"ok": True, "session": cfg.get("session"),
                "pane": entry["pane_id"], "agent_status": status,
                "state_change_seq": entry.get("state_change_seq", 0),
                "agent_session": sid}

    def observe(self):
        """Find the saved thread, even when HERDR changed its pane ID."""
        if self.config.get("primary_backend") == "opencode":
            return self._opencode_primary_entry()
        if self.config.get("primary_backend") == "pi":
            return self._pi_primary_entry()
        agents = self.list_agents()
        matches = [a for a in agents if a.get("agent") == "codex" and
                   isinstance(a.get("agent_session"), dict) and
                   a["agent_session"].get("kind") == "id" and
                   a["agent_session"].get("source") == "herdr:codex" and
                   a["agent_session"].get("value") == self.config.get("codex_uuid")]
        if len(matches) > 1:
            raise RuntimeError("competing frontends for the controlled Codex thread")
        if not matches:
            return None
        entry = matches[0]
        if entry.get("cwd") != self.config.get("expected_cwd"):
            raise RuntimeError("controlled thread cwd changed")
        self.config["pane"] = entry["pane_id"]
        return entry

    def validate_target(self, session=None, pane=None, cwd=None):
        cfg = self.config
        if cfg.get("primary_backend") == "opencode":
            return self._validate_opencode_primary(session=session, pane=pane, cwd=cwd)
        if cfg.get("primary_backend") == "pi":
            return self._validate_pi_primary(session=session, pane=pane, cwd=cwd)
        if not cfg.get("session") or not cfg.get("pane"):
            return {"ok": False, "reason": "session/pane not configured"}
        expected_uuid = cfg.get("codex_uuid")
        if not expected_uuid:
            return {"ok": False, "reason": "codex_uuid not configured"}
        try:
            entry = self.observe()
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "reason": f"agent list failed: {e}"}
        if entry is None:
            return {"ok": False, "reason": "saved agent_session missing"}
        status = str(entry.get("agent_status", "unknown")).lower()
        if status not in _OK_AGENT_STATUS:
            return {"ok": False,
                    "reason": f"agent_status {status!r} not dispatchable"}
        got_uuid = entry.get("agent_session", {}).get("value")
        if got_uuid != expected_uuid:
            return {"ok": False,
                    "reason": f"agent_session {got_uuid!r} != expected "
                              f"{expected_uuid!r}"}
        if cwd and entry.get("cwd") != cwd:
            return {"ok": False, "reason": f"cwd mismatch: {entry['cwd']}"}
        if session is not None and session != cfg["session"]:
            return {"ok": False, "reason": "session identity mismatch"}
        return {"ok": True, "session": cfg["session"], "pane": cfg["pane"],
                "agent_status": status,
                "state_change_seq": entry.get("state_change_seq", 0),
                "agent_session": got_uuid}

    def send_prompt(self, session=None, pane=None, text=""):
        cfg = self.config
        identity = self.validate_target(session=session, cwd=cfg.get("expected_cwd"))
        if not identity["ok"]:
            raise RuntimeError(identity["reason"])
        r = self._herdr("agent", "prompt", identity["pane"], text, timeout=30)
        if r.returncode != 0:
            raise RuntimeError(f"herdr prompt failed rc={r.returncode}: "
                               f"{r.stderr.strip()[:200]}")
        m = re.search(r'"prompt_id"\s*:\s*"([^"]+)"', r.stdout) or \
            re.search(r"prompt[_ ]id[:\s]+(\S+)", r.stdout)
        return {"prompt_id": m.group(1) if m else
                f"unreported-{int(time.time_ns())}"}

    def interrupt(self, pane=None):
        """Bounded steering interrupt of an OWNED pane only (Esc preferred
        over text steering). Never called for unmanaged sessions."""
        if self.config.get("primary_backend") == "opencode":
            try:
                import opencode_worker as oc
                oc.api("session.interrupt", params={
                    "sessionID": self.config["primary_session"], "resume": "false"})
                return {"ok": True}
            except Exception as e:  # oc.WorkerError, OSError, ValueError
                return {"ok": False, "stderr": str(e)[:200]}
        entry = self.observe()
        if not entry or entry["pane_id"] != pane:
            return {"ok": False, "stderr": "owned thread/pane not found"}
        if entry["agent_status"] != "working":
            return {"ok": True, "skipped": entry["agent_status"]}
        r = self._herdr("agent", "send-keys", pane, "esc", timeout=15)
        return {"ok": r.returncode == 0,
                "stderr": r.stderr.strip()[:200]}

    def interrupt_worker(self, worker):
        if worker.get("backend") == "opencode":
            import opencode_worker as oc
            info = oc.api("session.get", params={"sessionID": worker["session_path"]})["data"]
            if info.get("id") != worker["session_path"] or info.get("location", {}).get("directory") != self.config["expected_cwd"]:
                raise RuntimeError("worker native identity changed")
            oc.api("session.interrupt", params={"sessionID": worker["session_path"], "resume": "false"})
            return True
        matches = [a for a in self.list_agents() if a.get("agent") == worker.get("backend", "pi") and
                   isinstance(a.get("agent_session"), dict) and
                   a["agent_session"].get("value") == worker["session_path"]]
        if len(matches) != 1:
            return
        entry = matches[0]
        if entry.get("cwd") != self.config["expected_cwd"]:
            raise RuntimeError("registered worker cwd changed")
        worker["pane"] = entry["pane_id"]
        if entry.get("agent_status") == "working":
            r = self._herdr("agent", "send-keys", entry["pane_id"], "esc")
            return r.returncode == 0
        return False

    def worker_session(self, worker):
        if worker.get("backend") == "opencode":
            # Installed Mini does not emit HERDR's older plugin session hooks.
            # Verify exact foreground argv and native session, never trust pane name alone.
            entries = [a for a in self.list_agents() if a.get("agent") == "opencode"
                       and a.get("pane_id") == worker["pane"]]
            if len(entries) != 1:
                return None
            r = self._herdr("pane", "process-info", "--pane", worker["pane"])
            if r.returncode:
                raise RuntimeError("cannot verify owned OpenCode process")
            processes = json.loads(r.stdout)["result"]["process_info"]["foreground_processes"]
            sid = worker["session_path"]
            matches = [p for p in processes if "opencode" in os.path.basename((p.get("argv") or [""])[0])
                       and (p.get("argv") or []).count("--session") == 1
                       and p["argv"][p["argv"].index("--session") + 1:] [:1] == [sid]
                       and p.get("cwd") == self.config["expected_cwd"]]
            if len(matches) != 1:
                raise RuntimeError("OpenCode pane occupant differs from saved session")
            return entries[0]
        matches = [a for a in self.list_agents() if a.get("agent") == worker.get("backend", "pi") and
                   isinstance(a.get("agent_session"), dict) and
                   a["agent_session"].get("value") == worker["session_path"]]
        if len(matches) > 1:
            raise RuntimeError("duplicate live worker session")
        return matches[0] if matches else None

    def restore_worker(self, worker):
        """Restore only a saved Pi conversation; no task prompt is replayed here."""
        if self.worker_session(worker):
            return True
        pane = worker["pane"]
        r = self._herdr("pane", "process-info", "--pane", pane)
        if r.returncode:
            return False
        info = json.loads(r.stdout)["result"]["process_info"]
        if not info.get("shell_pid") or info.get("foreground_process_group_id") != info["shell_pid"]:
            return False
        if not any(p.get("pid") == info["shell_pid"] and p.get("name") in
                   ("bash", "zsh", "fish", "sh") for p in info.get("foreground_processes", [])):
            return False
        if worker.get("backend") == "opencode":
            import opencode_worker as oc
            oc.validate(worker["session_path"], self.config["expected_cwd"])
            r = self._herdr("agent", "start", "sb-" + worker["id"][:10], "--kind", "opencode",
                "--pane", pane, "--", "mini", "--session", worker["session_path"],
                "--model", "opencode/minimax-m3.1-flash-free", "--agent", "sb-worker", timeout=40)
            if not r.returncode:
                self._herdr("pane", "report-agent-session", pane, "--source", "herdr:opencode",
                    "--agent", "opencode", "--agent-session-id", worker["session_path"],
                    "--session-start-source", "resume")
            return r.returncode == 0
        if not os.path.isfile(worker["session_path"]):
            return False
        r = self._herdr("agent", "start", "sb-" + worker["id"][:10], "--kind", "pi",
                        "--pane", pane, "--", "--session", worker["session_path"],
                        "--provider", "zai", "--model", "glm-5.3-flash", timeout=40)
        return r.returncode == 0

    def resume_session(self, uuid, shell_pane):
        """Native resume in an explicitly verified shell; never run a TUI in pipes."""
        if not self.config.get("restore_enabled"):
            return {"ok": False, "reason": "restore disabled (fail closed)"}
        if not re.fullmatch(r"[0-9a-f-]{16,}", str(uuid)):
            return {"ok": False, "reason": "invalid codex uuid"}
        r = self._herdr("pane", "process-info", "--pane", shell_pane)
        if r.returncode:
            return {"ok": False, "reason": "cannot inspect recovery shell"}
        info = json.loads(r.stdout)["result"]["process_info"]
        shell = info.get("shell_pid")
        if not shell or info.get("foreground_process_group_id") != shell:
            return {"ok": False, "reason": "recovery pane is not at its shell prompt"}
        procs = info.get("foreground_processes", [])
        if not any(p.get("pid") == shell and p.get("name") in
                   ("bash", "zsh", "fish", "sh") for p in procs):
            return {"ok": False, "reason": "unrecognized recovery shell"}
        r = self._herdr("agent", "start", "sb-orchestrator", "--kind", "codex",
                        "--pane", shell_pane, "--", "resume", str(uuid),
                        "-a", "never", "-s", "workspace-write", "--add-dir",
                        self.config.get("state_dir", DEFAULT_STATE_DIR), "-c",
                        "sandbox_workspace_write.network_access=true", timeout=40)
        if r.returncode == 0:
            # This install's frontend sometimes omits SessionStart metadata.
            self._herdr("pane", "report-agent-session", shell_pane, "--source",
                        "herdr:codex", "--agent", "codex", "--agent-session-id", uuid,
                        "--session-start-source", "resume")
        return {"ok": r.returncode == 0, "rc": r.returncode,
                "stderr": r.stderr.strip()[:200]}

    def restore_primary_opencode(self):
        """Restart the free-MiniMax primary in its own verified pane.

        The saved session id, the exact free model route and the exact agent
        are reused; no new session and no other occupant is ever targeted.
        """
        cfg = self.config
        sid = cfg.get("primary_session")
        pane = cfg.get("pane")
        if not sid or not pane:
            return {"ok": False, "reason": "primary identity not configured"}
        if not cfg.get("restore_enabled"):
            return {"ok": False, "reason": "restore disabled (fail closed)"}
        r = self._herdr("pane", "process-info", "--pane", pane)
        if r.returncode:
            return {"ok": False, "reason": "cannot inspect recovery pane"}
        info = json.loads(r.stdout)["result"]["process_info"]
        shell = info.get("shell_pid")
        if not shell or info.get("foreground_process_group_id") != shell:
            return {"ok": False, "reason": "recovery pane is not at its shell prompt"}
        procs = info.get("foreground_processes", [])
        if not any(p.get("pid") == shell and p.get("name") in
                   ("bash", "zsh", "fish", "sh") for p in procs):
            return {"ok": False, "reason": "unrecognized recovery shell"}
        r = self._herdr("agent", "start", "sb-primary", "--kind", "opencode",
                        "--pane", pane, "--", "mini", "--session", sid,
                        "--model", cfg.get("primary_model", PRIMARY_MODEL_REF),
                        "--agent", cfg.get("primary_agent", PRIMARY_AGENT_ID), timeout=40)
        if r.returncode == 0:
            self._herdr("pane", "report-agent-session", pane, "--source",
                        "herdr:opencode", "--agent", "opencode",
                        "--agent-session-id", sid, "--session-start-source", "resume")
        return {"ok": r.returncode == 0, "rc": r.returncode,
                "stderr": r.stderr.strip()[:200]}

    def restore_primary_pi(self):
        """Start or resume only the pinned Z.ai GLM-5.3 non-Flash session."""
        cfg = self.config
        sid = cfg.get("primary_session_path")
        expected = os.path.join(cfg.get("state_dir", DEFAULT_STATE_DIR),
                                "pi-primary", "orchestrator.jsonl")
        if not isinstance(sid, str) or os.path.realpath(sid) != os.path.realpath(expected):
            return {"ok": False, "reason": "Pi primary session path is not pinned"}
        if not cfg.get("restore_enabled"):
            return {"ok": False, "reason": "restore disabled"}
        try:
            if self._pi_primary_entry():
                return {"ok": True}
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "reason": f"Pi primary identity unavailable: {e}"}

        pane = cfg.get("primary_pane")
        if not pane:
            label = "sb-secondbrain-pi-primary"
            r = self._herdr("workspace", "list")
            if r.returncode:
                return {"ok": False, "reason": "cannot inspect Pi primary workspaces"}
            workspaces = json.loads(r.stdout)["result"]["workspaces"]
            matches = [w for w in workspaces if w.get("label") == label]
            if len(matches) > 1:
                return {"ok": False, "reason": "duplicate Pi primary workspace label"}
            if matches:
                wsid = matches[0].get("workspace_id")
                r = self._herdr("pane", "list")
                if r.returncode:
                    return {"ok": False, "reason": "cannot inspect Pi primary panes"}
                panes = json.loads(r.stdout)["result"]["panes"]
                candidates = [p for p in panes if p.get("workspace_id") == wsid
                              and not p.get("agent")
                              and p.get("cwd") == cfg.get("expected_cwd")]
                if len(candidates) != 1:
                    return {"ok": False, "reason": "Pi primary workspace is occupied or ambiguous"}
                pane = candidates[0].get("pane_id")
            else:
                r = self._herdr("workspace", "create", "--cwd",
                                cfg["expected_cwd"], "--label", label,
                                "--no-focus")
                if r.returncode:
                    return {"ok": False, "reason": "Pi primary workspace creation uncertain"}
                root = json.loads(r.stdout)["result"].get("root_pane") or {}
                pane = root.get("pane_id")
                wsid = root.get("workspace_id")
            if not pane:
                return {"ok": False, "reason": "Pi primary pane identity missing"}
            cfg["primary_pane"] = pane
            if wsid:
                cfg["primary_workspace_id"] = wsid
            self.config = cfg
            atomic_write_json(os.path.join(cfg.get("state_dir", DEFAULT_STATE_DIR),
                                           "config.json"), cfg)

        r = self._herdr("pane", "process-info", "--pane", pane)
        if r.returncode:
            return {"ok": False, "reason": "cannot inspect Pi primary recovery pane"}
        info = json.loads(r.stdout)["result"]["process_info"]
        shell = info.get("shell_pid")
        if (not shell or info.get("foreground_process_group_id") != shell
                or not any(p.get("pid") == shell and p.get("name") in
                           ("bash", "zsh", "fish", "sh")
                           for p in info.get("foreground_processes", []))):
            return {"ok": False, "reason": "Pi primary pane is not at its shell prompt"}
        if os.path.exists(sid) and not os.path.isfile(sid):
            return {"ok": False, "reason": "Pi primary saved session path is not a file"}
        os.makedirs(os.path.dirname(sid), exist_ok=True)
        r = self._herdr("agent", "start", PI_PRIMARY_AGENT_ID, "--kind", "pi",
                        "--pane", pane, "--", "--session", sid,
                        "--provider", "zai", "--model",
                        cfg.get("primary_model", PI_PRIMARY_MODEL_ID),
                        "--thinking", cfg.get("primary_thinking", PI_PRIMARY_THINKING),
                        timeout=40)
        if not r.returncode:
            self._herdr("pane", "report-agent-session", pane, "--source",
                        "herdr:pi", "--agent", "pi", "--agent-session-id", sid,
                        "--session-start-source", "resume")
        return {"ok": r.returncode == 0, "rc": r.returncode,
                "stderr": r.stderr.strip()[:200]}

    def restore(self):
        """One bounded recovery attempt. Called only with verified quota headroom."""
        if not self.config.get("restore_enabled"):
            return {"ok": False, "reason": "restore disabled"}
        if self.config.get("primary_backend") == "opencode":
            try:
                if self._opencode_primary_entry():
                    return {"ok": True}
            except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
                pass
            return self.restore_primary_opencode()
        if self.config.get("primary_backend") == "pi":
            return self.restore_primary_pi()
        try:
            agents = self.list_agents()
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            # Own a separate systemd cgroup, so stopping the monitor cannot kill HERDR.
            unit = "secondbrain-herdr-" + self.config["session"]
            r = self._run(["systemd-run", "--user", "--unit=" + unit,
                           "--property=Restart=on-failure", "--property=RestartSec=30",
                           "--property=StartLimitBurst=3", "--",
                           shutil.which("herdr") or "herdr", "--session",
                           self.config["session"], "server"],
                          capture_output=True, text=True, timeout=20)
            return {"ok": False, "pending": True,
                    "reason": "HERDR restore requested" if not r.returncode else
                    "HERDR unavailable; inspect its bounded systemd unit"}
        if self.observe():
            return {"ok": True}
        if any(a.get("agent") == "codex" and a.get("cwd") ==
               self.config["expected_cwd"] for a in agents):
            return {"ok": False, "reason": "another Codex thread controls this checkout"}
        r = self._herdr("pane", "list")
        panes = json.loads(r.stdout)["result"]["panes"] if not r.returncode else []
        pane = next((p for p in panes if p.get("pane_id") == self.config.get("pane")
                     and not p.get("agent") and p.get("cwd") ==
                     self.config["expected_cwd"]), None)
        if pane is None:
            label = "sb-recover-" + self.config["codex_uuid"][:8]
            r = self._herdr("workspace", "list")
            workspaces = json.loads(r.stdout)["result"]["workspaces"]
            matching = [w for w in workspaces if w.get("label") == label]
            if matching:
                ws = matching[0].get("workspace_id")
                candidates = [p for p in panes if p.get("workspace_id") == ws
                              and not p.get("agent")]
                if len(candidates) != 1:
                    return {"ok": False, "reason": "recovery workspace is occupied"}
                pane = candidates[0]
            else:
                r = self._herdr("workspace", "create", "--cwd",
                                self.config["expected_cwd"], "--label", label,
                                "--no-focus")
                if r.returncode:
                    return {"ok": False, "reason": "recovery workspace creation uncertain"}
                pane = json.loads(r.stdout)["result"]["root_pane"]
        self.config["pane"] = pane["pane_id"]
        return self.resume_session(self.config["codex_uuid"], pane["pane_id"])


class FakeTransport:
    """Test transport: records calls, no network/HERDR."""

    def __init__(self, validate=None, fail_dispatch=False):
        self.calls = []
        self.sent = []
        self.interrupts = []
        self.validate_result = dict(validate or {
            "ok": True, "session": "s-test", "pane": "p-test",
            "agent_status": "idle", "state_change_seq": 1,
            "agent_session": "uuid-ok"})
        self.fail_dispatch = fail_dispatch

    def validate_target(self, session=None, pane=None, cwd=None):
        self.calls.append(("validate", session, pane, cwd))
        r = dict(self.validate_result)
        r.setdefault("ok", True)
        r.setdefault("session", "s-test")
        r.setdefault("pane", "p-test")
        return r

    def send_prompt(self, session=None, pane=None, text=""):
        self.calls.append(("send", session, pane, text))
        if self.fail_dispatch:
            raise RuntimeError("injected dispatch failure")
        self.sent.append(text)
        return {"prompt_id": f"fake-{len(self.sent)}"}

    def interrupt(self, pane=None):
        self.calls.append(("interrupt", pane))
        self.interrupts.append(pane)
        return {"ok": True}

    def resume_session(self, uuid, shell_pane):
        self.calls.append(("resume", uuid, shell_pane))
        return {"ok": False, "reason": "restore disabled (fake)"}


# ---------------------------------------------------------------- supervisor

class Supervisor:
    def __init__(self, state_dir=DEFAULT_STATE_DIR, usage_dir=DEFAULT_USAGE_DIR,
                 config=None, transport=None, primary_view=None):
        self.state_dir = state_dir
        self.usage_dir = usage_dir
        self.config = config or {}
        self.transport = transport or HerdrTransport(self.config)
        # Optional read-only override for the native primary observation.
        # Tests inject a deterministic fake; production uses the native CLI.
        self.primary_view = primary_view
        ensure_dir(state_dir)
        self.state_path = os.path.join(state_dir, "state.json")
        self.config_path = os.path.join(state_dir, "config.json")
        self.pause_flag = os.path.join(state_dir, "pause.flag")
        self.stop_flag = os.path.join(state_dir, "stop.flag")
        self.approve_flag = os.path.join(state_dir, "approve.flag")

    def save_config(self, config):
        atomic_write_json(self.config_path, config)

    def load_config(self):
        try:
            with open(self.config_path) as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):
            return {}

    def load(self):
        try:
            with open(self.state_path) as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def save(self, st):
        atomic_write_json(self.state_path, st)
        return st

    def manual_flags(self):
        return {"paused": os.path.exists(self.pause_flag),
                "stopped": os.path.exists(self.stop_flag)}

    def _transition(self, st, new_state, why):
        assert new_state in VALID_STATES
        if st["state"] != new_state:
            st["state"] = new_state
            st["state_change_seq"] = st.get("state_change_seq", 0) + 1
            st.setdefault("history", []).append(
                {"t": iso(utcnow()), "state": new_state, "why": why})
            st["history"] = st["history"][-200:]
            append_log(self.state_dir, {"event": "state", "state": new_state,
                                        "reason": why})
        st["updated_at"] = iso(utcnow())

    def _dispatch_intent(self, st):
        op = st["operation"]
        if isinstance(self.transport, HerdrTransport):
            current_hash = sha256_file(op["prompt_path"])
            if op.get("prompt_sha256") and current_hash != op["prompt_sha256"]:
                raise RuntimeError("authorized task prompt changed during an operation")
            op["prompt_sha256"] = current_hash
        op["attempt"] += 1
        op["status"] = "dispatch_intent"
        op["dispatch_intent_at"] = iso(utcnow())
        op["receipt_path"] = os.path.join(
            self.state_dir, "receipts", f"{op['id']}-a{op['attempt']}.json")
        op["reservation"] = {p: RESERVATION for p in scheduling_providers(self.config)}
        op["next_safe_action"] = \
            f"submit prompt for attempt {op['attempt']}"
        self.save(st)
        append_log(self.state_dir, {"event": "dispatch_intent",
                                    "op": op["id"], "attempt": op["attempt"]})

    def _build_prompt(self, st):
        op = st["operation"]
        cmd = shlex.join([sys.executable, os.path.abspath(__file__),
                          "--state-dir", self.state_dir, "checkpoint", "--op-id",
                          op["id"], "--session", op["session"] or self.config["session"],
                          "--attempt", str(op["attempt"])])
        recovery = ("RECOVERY REVIEW: the prior turn may have executed successfully. "
                    "Inspect Git, cached results, receipts and worker sessions FIRST. "
                    "Never repeat a successful commit, inference or delivered worker prompt. "
                    if op.get("recovery_count") else "")
        continuation = ""
        if op.get("continuation") == "free_limit":
            continuation = ("FREE-ALLOWANCE CONTINUATION: this session stopped at a verified "
                            "free MiniMax allowance refusal. Continue ONLY the unfinished work "
                            "of THIS saved session. Inspect the existing files, receipts, Git and "
                            "worker evidence first; never repeat a successful or ambiguous action. "
                            "If everything is already done, write the checkpoint receipt and stop. "
                            "Do not start a second orchestrator.\n")
        return (f"[dev-supervisor {op['id']} attempt {op['attempt']}]\n{recovery}{continuation}"
                f"Goal: {op['goal']}\nAuthorization: {op['scope']}\n"
                f"Branch/base: {op['branch']} / {op['base_commit']}\n"
                f"Milestone: {op['milestone']}\nRead task instructions at {op['prompt_path']}.\n"
                "Complete ONE bounded milestone, review actual results and return idle within "
                "10 minutes. Persist all active worker identities and exact pending actions in "
                f"a handoff file. Do not start a second orchestrator. Worker backend: {self.config.get('worker_backend', 'pi')}. Default to one worker; "
                "up to two are authorized for independent files when reservations fit. "
                "Check only final worker output unless liveness/quota/failure requires otherwise. "
                "Assign it with this supervisor's delegate CLI (see --help), which checkpoints identity, "
                "scope, prompt hash and reservation before HERDR submission. Inspect worker results and "
                "record worker-review accepted/rejected with a real evidence file before checkpointing.\n"
                f"Checkpoint command: {cmd} --file ABSOLUTE_EVIDENCE_FILE --check 'actual verification'. "
                "Use --outcome blocked --note 'exact approval needed' for a binding gate; "
                "use --outcome complete ONLY when the whole authorized goal is achieved. "
                "Otherwise accepted automatically schedules the next bounded review. "
                "No live-vault writes, frozen-checkout changes, pushes, legacy backfill or installs.")

    def _dispatch(self, st):
        op = st["operation"]
        ident = st.get("identity") or {}
        text = self._build_prompt(st)
        op.pop("continuation", None)
        sent = self.transport.send_prompt(
            session=ident.get("session"), pane=ident.get("pane"),
            text=text)
        op["status"] = "dispatched"
        op["active_prompt_id"] = sent["prompt_id"]
        op["receipt_path"] = os.path.join(
            self.state_dir, "receipts", f"{op['id']}-a{op['attempt']}.json")
        op["dispatched_at"] = iso(utcnow())
        op["next_safe_action"] = "await checkpoint receipt (max 10 min)"
        self._transition(st, "CHECKPOINTING", "prompt submitted")
        self.save(st)
        append_log(self.state_dir, {"event": "dispatched", "op": op["id"],
                                    "attempt": op["attempt"],
                                    "prompt_id": sent["prompt_id"]})

    def _validate_receipt(self, path, op):
        try:
            with open(path) as f:
                rec = json.load(f)
        except (OSError, ValueError) as e:
            return None, f"malformed receipt: {e}"
        if not isinstance(rec, dict):
            return None, "malformed receipt: not object"
        if rec.get("op_id") != op["id"]:
            return None, "receipt op_id mismatch"
        try:
            rec_attempt = int(rec.get("attempt", -1))
        except (TypeError, ValueError):
            return None, "receipt attempt malformed"
        if rec_attempt != int(op["attempt"]):
            return None, "receipt attempt mismatch"
        ev = rec.get("evidence")
        if not isinstance(ev, dict):
            return None, "receipt evidence missing/malformed"
        hashes = ev.get("file_hashes")
        commit = ev.get("commit")
        has_real_hash = isinstance(hashes, dict) and bool(hashes) and \
            all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)
                for v in hashes.values())
        has_commit = isinstance(commit, str) and \
            re.fullmatch(r"[0-9a-f]{7,40}", commit)
        if not (has_real_hash or has_commit):
            return None, "receipt lacks real file hashes or commit"
        try:
            for name, expected in (hashes or {}).items():
                if not os.path.isabs(name) or sha256_file(name) != expected:
                    return None, f"receipt evidence changed or relative: {name}"
            if commit:
                repo = self.config.get("expected_cwd")
                if not repo:
                    return None, "cannot verify commit without repository"
                result = subprocess.run(["git", "-C", repo, "cat-file", "-t", commit],
                                        capture_output=True, text=True, timeout=10)
                if result.returncode or result.stdout.strip() != "commit":
                    return None, "receipt commit does not exist"
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, f"cannot verify receipt evidence: {e}"
        checks = ev.get("checks")
        if not isinstance(checks, list) or not checks or \
                not all(isinstance(c, str) and c.strip() for c in checks):
            return None, "receipt checks empty or malformed"
        if rec.get("session") != op.get("session"):
            # An operation that was never dispatched has no session to bind
            # to; its receipt is still bound by the op id, the attempt and
            # the real evidence it carries.
            if not (op.get("session") is None
                    and rec.get("session") in (None, "")):
                return None, "receipt from unknown session"
        if rec.get("outcome", "accepted") not in ("accepted", "blocked", "complete"):
            return None, "unknown checkpoint outcome"
        deadline = rec.get("defer_until")
        if deadline is not None and (
                isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                or not math.isfinite(deadline) or not 0 < deadline < 253402300799
                or rec.get("outcome", "accepted") != "accepted"):
            return None, "invalid task deferral"
        return rec, None

    def _check_receipt(self, st):
        """(status, detail): complete (receipt dict) | none | malformed (str)."""
        op = st["operation"]
        rp = op.get("receipt_path")
        if not rp:
            # A receipt may exist for the current attempt even when the
            # operation was never dispatched (it waited out a free-lane
            # limit): its path is derived from the operation id and attempt.
            rp = os.path.join(self.state_dir, "receipts",
                               f"{op['id']}-a{op['attempt']}.json")
        if not os.path.exists(rp):
            return "none", "no receipt yet"
        rec, err = self._validate_receipt(rp, op)
        if rec is None:
            return "malformed", err
        return "complete", rec

    def _interrupt_owned(self, st, why, interrupt_workers=True):
        """Steer/interrupt our own active op at most once per dispatch."""
        op = st["operation"]
        already_interrupted = bool(op.get("interrupted_for"))
        ident = st.get("identity") or {}
        if not already_interrupted and ident.get("pane") and op["status"] in ("dispatched", "dispatch_intent", "receipt_pending"):
            try:
                result = self.transport.interrupt(pane=ident["pane"])
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
                result = {"ok": False, "stderr": str(error)}
            if not result.get("ok"):
                op["interrupt_error"] = result.get("stderr", "interrupt failed")
        if interrupt_workers and isinstance(self.transport, HerdrTransport):
            for worker in op.get("workers", []):
                if worker["status"] in ("intent", "active"):
                    try:
                        if self.transport.interrupt_worker(worker):
                            worker["status"] = "paused"
                    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
                        worker["last_error"] = str(error)
        if already_interrupted:
            self.save(st)
            return
        op["interrupted_for"] = why
        op["next_safe_action"] = (f"interrupted for {why}; await checkpoint "
                                  "or recovery")
        self.save(st)
        append_log(self.state_dir, {"event": "interrupt_owned",
                                    "op": op["id"], "why": why})

    def _wait(self, st, limiting, reason):
        target = ("WAITING_FOR_BOTH" if len(limiting) == 2 else
                  "WAITING_FOR_CODEX" if "codex" in limiting else "WAITING_FOR_ZAI")
        st["limiting_providers"] = sorted(limiting)
        st["quota_wait"] = True
        self._transition(st, target, reason)
        st["operation"]["next_safe_action"] = "await fresh usable allowance: " + reason
        return self.save(st)

    def _maybe_handoff_to_pi(self, st, q, now):
        """Switch the primary only at a verified safe boundary and Go ceiling."""
        if (self.config.get("primary_backend") != "codex" or
                not self.config.get("pi_primary_handoff") or
                self.config.get("codex_usage_profile") != CODEX_HANDOFF_PROFILE):
            return False
        detail = q.get("providers", {}).get("codex", {})
        used = detail.get("worst_consumed")
        threshold = PROVIDER_POLICY["codex"]["start_ceiling"]
        if (isinstance(used, bool) or not isinstance(used, (int, float)) or
                not math.isfinite(used)):
            return False

        handoff = st.setdefault("primary_handoff", {})
        if used < threshold:
            if handoff.get("status") == "pending":
                handoff.update({"status": "cancelled", "cancelled_at": iso(now),
                                "wait_reason": "fresh monthly usage fell below the handoff ceiling"})
            return False
        handoff.setdefault("requested_at", iso(now))
        handoff["codex_percent"] = used
        handoff["threshold"] = threshold
        handoff["codex_window"] = next(
            (w.get("label") for w in detail.get("windows", [])
             if w.get("class") == "monthly"), "720h window")
        handoff["target"] = {"provider": "zai", "model": PI_PRIMARY_MODEL_ID}
        handoff["status"] = "pending"

        op = st["operation"]
        active = op["status"] in ("dispatched", "dispatch_intent", "receipt_pending")
        ident = self.transport.validate_target(cwd=self.config.get("expected_cwd"))
        if not ident.get("ok"):
            handoff["wait_reason"] = ident.get("reason", "Codex identity is not idle")
            op["next_safe_action"] = (
                "Codex handoff pending; wait for the owned turn to reach an idle checkpoint")
            self.save(st)
            return False
        if active:
            since = op.get("dispatched_at") or op.get("dispatch_intent_at")
            if not since or (now - parse_ts(since)).total_seconds() < CHECKPOINT_DEADLINE_S:
                handoff["wait_reason"] = "waiting for the bounded Codex operation lease"
                self.save(st)
                return False
            # The old turn is verified idle and its bounded lease expired. Keep
            # its receipt path for inspection; the new primary will issue only
            # a distinct recovery review if no receipt exists.
            op["status"] = "receipt_pending"
            op["recovery_after_primary_handoff"] = True
            op["next_safe_action"] = (
                "Pi primary reviews the prior Codex attempt and receipt before any recovery")

        handoff.update({
            "activated_at": iso(now),
            "from": {"provider": "codex", "session": ident.get("session"),
                     "pane": ident.get("pane")},
            "to": {"provider": "zai", "model": PI_PRIMARY_MODEL_ID},
            "status": "active",
        })
        self.config.update({
            "primary_backend": "pi",
            "primary_session_path": os.path.join(
                self.state_dir, "pi-primary", "orchestrator.jsonl"),
            "primary_agent": PI_PRIMARY_AGENT_ID,
            "primary_model": PI_PRIMARY_MODEL_ID,
            "primary_thinking": PI_PRIMARY_THINKING,
            "primary_handoff_threshold": PROVIDER_POLICY["codex"]["start_ceiling"],
        })
        if op.get("provider") != "zai":
            op.setdefault("provider_before_handoff", op.get("provider", "codex"))
        op["provider"] = "zai"
        st["identity"] = {}
        st["quota_hysteresis"] = [
            p for p in st.get("quota_hysteresis", []) if p != "codex"]
        st["limiting_providers"] = []
        st["quota_wait"] = False
        self.save_config(self.config)
        self._transition(st, "RECOVERING",
                         "Codex Go monthly safe ceiling reached; primary handed to Z.ai GLM-5.3")
        op["next_safe_action"] = (
            "restore and validate the saved Pi GLM-5.3 primary; preserve and inspect any prior receipt")
        self.save(st)
        append_log(self.state_dir, {
            "event": "primary_handoff", "from": "codex",
            "to": "pi", "model": PI_PRIMARY_MODEL_ID,
            "codex_percent": used,
        })
        return True

    def _git_guard(self, op):
        if not isinstance(self.transport, HerdrTransport):
            return None
        repo = self.config.get("expected_cwd")
        if not repo:
            return "repository identity missing"
        def git(*args):
            return subprocess.run(["git", "-C", repo, *args], capture_output=True,
                                  text=True, timeout=10)
        branch = git("branch", "--show-current")
        if branch.returncode or branch.stdout.strip() != op["branch"]:
            return "repository branch changed"
        base = git("merge-base", "--is-ancestor", op["base_commit"], "HEAD")
        if base.returncode:
            return "expected base is not an ancestor of HEAD"
        for name in ("index.lock", "MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD"):
            location = git("rev-parse", "--git-path", name).stdout.strip()
            if location and os.path.exists(os.path.join(repo, location)):
                return "interrupted/concurrent Git operation: " + name
        return None

    def _accept(self, st, receipt, now):
        op = st["operation"]
        receipt_path = op.get("receipt_path") or os.path.join(
            self.state_dir, "receipts", f"{op['id']}-a{op['attempt']}.json")
        op["receipt_path"] = receipt_path
        op["status"] = "completed"
        op["accepted_evidence"] = receipt["evidence"]
        op["receipt_hash"] = sha256_file(receipt_path)
        op["completed_at"] = iso(now)
        st["last_accepted_milestone"] = op["milestone"]
        if receipt.get("note"):
            st["last_accepted_milestone"] = receipt["note"]
        st["next_safe_operation"] = receipt.get("next_safe") or "select next authorized step from canonical plan"
        outcome = receipt.get("outcome", "accepted")
        if outcome == "blocked":
            op["status"] = "blocked"
            op["next_safe_action"] = receipt.get("note") or "await explicit approval"
            self._transition(st, "BLOCKED_ON_APPROVAL", op["next_safe_action"])
        else:
            advanced = self._advance_queue(st, terminal=outcome == "complete")
            if advanced and receipt.get("defer_until") is not None:
                st["operation"]["not_before"] = receipt["defer_until"]
            target_state = "RUNNING" if advanced else "COMPLETE"
            if st.get("no_progress_count", 0) >= 3:
                target_state = "FAILED_REQUIRES_INTERVENTION"
            self._transition(st, target_state, "verified checkpoint accepted")
            if isinstance(self.transport, HerdrTransport):
                st["settle_until"] = iso(now + datetime.timedelta(seconds=30))
                st["completion_observation_after"] = iso(now)
            if advanced and receipt.get("next_safe"):
                st["operation"]["milestone"] = receipt["next_safe"]
                st["operation"]["next_safe_action"] = receipt["next_safe"]
        st["quota_wait"] = False
        self.save(st)
        append_log(self.state_dir, {"event": "accepted", "op": op["id"], "outcome": outcome})
        return st

    def _watch_workers(self, st, q, now):
        if not isinstance(self.transport, HerdrTransport):
            return
        if self.config.get("worker_backend") == "opencode":
            self._watch_opencode_workers(st, now)
            return
        resumed = 0
        observations = {}
        for job in st["operation"].get("workers", []):
            if job["status"] in ("accepted", "rejected"):
                continue
            try:
                observations[job["id"]] = self.transport.worker_session(job)
            except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
                job["last_error"] = str(error)
                # Unknown in-flight work retains its reservation.
                observations[job["id"]] = {"agent_status": "unknown"}
        working = sum(
            (observations[job["id"]] is None and job.get("status") in
             ("intent", "active", "resume_intent")) or
            (observations[job["id"]] is not None and
             observations[job["id"]].get("agent_status") not in _OK_AGENT_STATUS)
            for job in st["operation"].get("workers", [])
            if job["id"] in observations)
        primary_slots = int(
            self.config.get("primary_backend") == "pi" and
            st["operation"].get("status") in
            ("dispatch_intent", "dispatched", "receipt_pending"))
        for job in st["operation"].get("workers", []):
            if job["status"] in ("accepted", "rejected"):
                continue
            entry = observations[job["id"]]
            if entry and entry.get("agent_status") == "unknown":
                continue
            if entry:
                job["pane"] = entry["pane_id"]
                job["last_state"] = entry.get("agent_status")
            if "zai" in q["cutoff"] or "zai" in q["wait_for"]:
                if entry and entry.get("agent_status") == "working":
                    self.transport.interrupt_worker(job)
                    job["status"] = "paused"
                # Hysteresis marker: this worker was paused BY Zai limiting;
                # restore/resume must wait for Zai resume_max, not just the
                # aggregate reservation check.
                job["zai_resume_gate"] = True
                continue
            # Existing Zai tasks recover on their own provider's headroom,
            # including when Codex lacks its next-operation reservation.
            zai_worst = q["providers"]["zai"].get("worst_consumed")
            if zai_worst is None or zai_worst > PROVIDER_POLICY["zai"]["start_ceiling"]:
                continue
            if not entry:
                tries = job.get("restore_attempts", 0)
                after = job.get("restore_after")
                if tries < 3 and (not after or now >= parse_ts(after)):
                    job["restore_attempts"] = tries + 1
                    job["restore_after"] = iso(now + datetime.timedelta(seconds=60 * 3 ** tries))
                    self.save(st)
                    if self.transport.restore_worker(job):
                        job["status"] = "paused"
                    else:
                        job["last_error"] = "worker restoration failed; reviewer must inspect saved session"
                continue
            if job["status"] == "paused" and entry.get("agent_status") in _OK_AGENT_STATUS:
                used = q["providers"]["zai"]["worst_consumed"]
                if job.get("zai_resume_gate") and used > PROVIDER_POLICY["zai"]["resume_max"]:
                    job["next_safe_action"] = "await Zai resume hysteresis"
                    continue
                if not reservations_fit("zai", used,
                                        working + resumed + primary_slots + 1):
                    job["next_safe_action"] = "await headroom for this worker's own reservation"
                    continue
                if sha256_file(job["prompt_path"]) != job.get("prompt_sha256"):
                    job["last_error"] = "worker instructions changed; reviewer must authorize a new task"
                    continue
                if job.get("resume_count", 0) >= 3:
                    job["last_error"] = "worker resume ceiling reached; inspect before further inference"
                    continue
                job["status"] = "resume_intent"
                job["resume_count"] = job.get("resume_count", 0) + 1
                self.save(st)  # Do not repeat ambiguous resumes after a monitor crash.
                r = self.transport._herdr("agent", "prompt", entry["pane_id"],
                    f"Recovery for saved task {job['id']}: inspect your session, filesystem and "
                    f"cached results first. Instructions: {job['prompt_path']}. "
                    "Continue ONLY unfinished work; do not repeat successful model calls or commits. "
                    "If already complete, report final evidence and return idle. No extra agents.")
                if r.returncode == 0:
                    job["status"] = "active"
                    resumed += 1
        self.save(st)

    def _watch_opencode_workers(self, st, now):
        import opencode_worker as oc
        for job in st["operation"].get("workers", []):
            if job["status"] in ("accepted", "rejected", "needs_review"):
                continue
            if job.get("backend", "pi") != "opencode":
                job["next_safe_action"] = "Zai disabled by user-reported weekly exhaustion; review saved final output only"
                continue
            try:
                view = oc.inspect(job["session_path"], self.config["expected_cwd"], job.get("cursor", 0))
                job["cursor"] = view["cursor"]
                job["last_state"] = view["state"]
                if str(job.get("last_error") or "").startswith("OpenCode observation unavailable:"):
                    job.pop("last_error", None)
                circuit = st.setdefault("opencode_circuit", {})
                if view["state"] in ("retry", "error") and not (job["status"] == "paused" and view["state"] == "error"):
                    free_limit = oc.is_free_allowance_limit(view.get("error"))
                    # Persist BEFORE interrupt; a crash cannot repeat the attempt.
                    if job["status"] not in ("paused", "resume_intent"):
                        if free_limit:
                            # Verified free-allowance refusal: absolute five
                            # hour wait, no paid fallback and NO permanent
                            # shutdown for repeated quota exhaustion.
                            circuit["retry_at"] = max(
                                view.get("retry_at") or 0,
                                now.timestamp() + FREE_LIMIT_MIN_DELAY_S)
                            circuit["kind"] = "free_allowance"
                            circuit["quota_failures"] = circuit.get("quota_failures", 0) + 1
                        else:
                            circuit["failures"] = circuit.get("failures", 0) + 1
                            circuit["retry_at"] = max(
                                view.get("retry_at") or 0,
                                now.timestamp() + min(3600, 600 * 2 ** min(circuit["failures"] - 1, 3)))
                            circuit["kind"] = "native_error"
                        circuit["reason"] = view.get("error") or view["state"]
                        job["status"] = "paused"
                        if free_limit:
                            job["last_error"] = None
                            job["next_safe_action"] = (
                                "await the absolute free-lane deadline; one bounded "
                                "saved-session continuation afterwards")
                        self.save(st)
                        self.transport.interrupt_worker(job)
                    if not free_limit and circuit.get("failures", 0) >= 3:
                        job["last_error"] = "three failed free-provider attempts; retained for review"
                        job["status"] = "needs_review"
                        job["next_safe_action"] = "primary reviews final/partial evidence before any further assignment"
                    continue
                if view["state"] == "working":
                    started = job.get("dispatched_at")
                    if started and (now - parse_ts(started)).total_seconds() > 480:
                        job["status"] = "paused"
                        job["last_error"] = "bounded worker deadline; inspect partial results before a new task"
                        self.save(st)
                        self.transport.interrupt_worker(job)
                    continue
                if view["state"] != "idle" and not (job["status"] == "paused" and view["state"] == "error"):
                    continue
                if (view.get("metadata") or {}).get("outcome") == "succeeded" and job["status"] == "paused":
                    job["status"] = "active"  # completed during the interrupt boundary; review, never replay
                if job["status"] == "active":
                    # Successful completion clears the consecutive-failure circuit.
                    if (view.get("metadata") or {}).get("outcome") == "succeeded":
                        st["opencode_circuit"] = {}
                    job["next_safe_action"] = "review final output and actual files; no automatic replay"
                    continue
                if job["status"] != "paused" or job.get("last_error") or now.timestamp() < circuit.get("retry_at", 0):
                    continue
                quota_mode = circuit.get("kind") == "free_allowance"
                if not quota_mode and job.get("resume_count", 0) >= 3:
                    job["last_error"] = "worker resume ceiling reached"
                    continue
                if sha256_file(job["prompt_path"]) != job["prompt_sha256"]:
                    raise RuntimeError("worker instructions changed")
                entry = self.transport.worker_session(job)
                if entry is None:
                    tries = job.get("restore_attempts", 0)
                    if job.get("restore_after", 0) > now.timestamp():
                        continue
                    if tries >= 3:
                        job["last_error"] = "worker restore ceiling reached"
                        continue
                    job["restore_attempts"] = tries + 1
                    job["restore_after"] = now.timestamp() + 60 * 3 ** tries
                    self.save(st)
                    self.transport.restore_worker(job)
                    continue
                if entry.get("agent_status") not in _OK_AGENT_STATUS:
                    continue
                job["status"] = "resume_intent"
                if quota_mode:
                    # A quota-driven continuation is not a failed attempt: it
                    # must never exhaust the worker's bounded retry ceiling.
                    job["quota_resume_count"] = job.get("quota_resume_count", 0) + 1
                else:
                    job["resume_count"] = job.get("resume_count", 0) + 1
                job["dispatched_at"] = iso(now)
                self.save(st)
                r = self.transport._herdr("agent", "prompt", entry["pane_id"],
                    f"Recovery for {job['id']}. Inspect existing files/final evidence first. "
                    f"Continue only unfinished work in {job['prompt_path']}; never repeat successful "
                    "operations or start other agents. If complete, report final evidence and stop.")
                if not r.returncode:
                    job["status"] = "active"
            except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
                job["last_error"] = "OpenCode observation unavailable: " + str(error)[:250]
                if job["status"] == "active":
                    try:
                        if self.transport.interrupt_worker(job):
                            job["status"] = "paused"
                    except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired):
                        pass
                st.setdefault("opencode_circuit", {})["retry_at"] = now.timestamp() + 600
                st["opencode_circuit"]["reason"] = "native observation unavailable; fail closed"
                # Unknown delivery/native state is NEVER resubmitted.
        self.save(st)

    def tick(self, now=None):
        now = now or utcnow()
        st = self.load()
        if st is None:
            raise RuntimeError("not initialized")
        op = st["operation"]
        active = op["status"] in ("dispatched", "dispatch_intent", "receipt_pending")
        flags = self.manual_flags()
        if flags["stopped"] or flags["paused"]:
            if active or any(job["status"] not in ("accepted", "rejected") for job in op.get("workers", [])):
                self._interrupt_owned(st, "manual stop" if flags["stopped"] else "manual pause")
            if active:
                op["status"] = "receipt_pending"
            self._transition(st, "STOPPED" if flags["stopped"] else "PAUSED", "durable manual control")
            return self.save(st)
        if st["state"] in ("COMPLETE", "FAILED_REQUIRES_INTERVENTION"):
            return st
        if st["state"] in ("PAUSED", "STOPPED"):
            self._transition(st, "RECOVERING" if active else "RUNNING", "manual resume")

        # Receipts take priority over a timeout, stale quota or a dead frontend.
        # Already successful work must not be repeated after a reboot.
        if op["status"] in RECEIPT_ACTIVE_STATUSES:
            receipt_status, detail = self._check_receipt(st)
            if receipt_status == "complete":
                return self._accept(st, cast(dict, detail), now)
            if receipt_status == "malformed":
                op["rejected_evidence"] = str(detail)
                op["status"] = "receipt_pending"
                self._transition(st, "RECOVERING", "rejected receipt: " + str(detail))

        if op.get("approval_gate") or op["status"] == "blocked":
            self._transition(st, "BLOCKED_ON_APPROVAL", op["next_safe_action"])
            # Approval must be an explicit user action, not an automatic resume.
            if not os.path.exists(self.approve_flag):
                return self.save(st)
            os.unlink(self.approve_flag)
            op["approval_gate"] = False
            if op["status"] == "blocked":
                # Keep the blocked receipt immutable. A new operation reviews
                # the authorized continuation rather than accepting it again.
                op["approved_at"] = iso(now)
                st.setdefault("completed_operations", []).append(op)
                nxt = self.new_operation(op["goal"], op["scope"], op["branch"],
                    (op.get("accepted_evidence") or {}).get("commit") or op["base_commit"],
                    "Resume after approved gate: " + op["next_safe_action"], op["prompt_path"])
                nxt["workers"] = [dict(job) for job in op.get("workers", [])
                                  if job["status"] not in ("accepted", "rejected")]
                st["operation"] = op = nxt
                active = False
            self._transition(st, "RECOVERING" if active else "RUNNING", "explicit gate approval")

        # Free MiniMax primary lane: the native session owns the allowance
        # decision.  A verified refusal becomes an ABSOLUTE persisted deadline
        # (five hours, or a later native retry deadline).  Nothing is sent
        # before that deadline; at expiry exactly one bounded continuation of
        # the SAME saved session is sent.  Quota exhaustion never shuts the
        # lane down permanently and never has a paid fallback.
        if self.config.get("primary_backend") == "opencode":
            lane = self._primary_limit_state(st, now)
            st["primary_limit"] = lane
            if lane.get("observed"):
                append_log(self.state_dir, {
                    "event": "primary_limit_observed",
                    "kind": lane.get("kind"), "retry_at": lane.get("retry_at"),
                    "waits": lane.get("waits")})
            if lane.get("armed") and lane.get("kind"):
                if now.timestamp() < lane["retry_at"]:
                    op["status"] = "free_limit_wait"
                    op.setdefault("free_limit_previous_status",
                                  op.get("free_limit_previous_status", "pending"))
                    op["not_before"] = lane["retry_at"]
                    op["next_safe_action"] = (
                        "verified free-lane limit (" + str(lane.get("kind")) +
                        "): absolute deadline " + iso(datetime.datetime.fromtimestamp(
                            lane["retry_at"], datetime.timezone.utc)) +
                        "; no request before it")
                    self._transition(st, "WAITING_FOR_TASK_RETRY",
                                     "verified free-lane limit; absolute deadline")
                    self.save(st)
                    return self.save(st)
                if lane.get("dispatched_for_arm"):
                    op["status"] = "free_limit_wait"
                    op["next_safe_action"] = ("bounded continuation already sent for this "
                                               "window; await a fresh native observation")
                    self._transition(st, "WAITING_FOR_TASK_RETRY",
                                     "free-lane continuation already sent")
                    self.save(st)
                    return self.save(st)
                return self._dispatch_primary_continuation(st, lane, now)
            if op["status"] == "free_limit_wait":
                # the armed window closed (the lane recovered): drop the
                # stale deadline and restore the state the operation had
                # before the wait -- a dispatched operation stays dispatched
                # so that its checkpoint receipt is still accepted.
                op["status"] = op.pop("free_limit_previous_status", "pending")
                op["not_before"] = None
                op["next_safe_action"] = "resume the authorized milestone"
                self._transition(st, "RUNNING", "free-lane wait ended; lane recovered")
                self.save(st)
                active = op["status"] in ("dispatched", "dispatch_intent",
                                          "receipt_pending")

        providers = scheduling_providers(self.config)
        codex_profile = self.config.get("codex_usage_profile")
        q = quota_state(self.usage_dir, providers=providers, now=now,
                        codex_profile=codex_profile)
        previous_labels = st.setdefault("known_window_labels", {})
        for provider in providers:
            detail = q["providers"][provider]
            labels = {w["label"] for w in scheduling_windows(detail.get("windows", []))}
            label_keys = {_window_label_key(w) for w in labels}
            previous = {label for label in previous_labels.get(provider, [])
                        if "week" not in label.lower()}
            previous_keys = {_window_label_key(label) for label in previous}
            go_monthly_transition = (
                provider == "codex" and codex_profile == "go_monthly" and
                labels == {"720h window"} and
                detail.get("windows") and any(
                    w.get("label") == "720h window" and
                    w.get("class") == "monthly"
                    for w in detail["windows"]))
            if (previous and not previous_keys <= label_keys
                    and not go_monthly_transition):
                q["wait_for"].add(provider)
                q["reasons"].append(provider + ": previously reported window disappeared")
            elif labels:
                previous_labels[provider] = sorted(labels)
        st["quota_snapshot"] = q["providers"]
        st["quota_observed_at"] = iso(now)
        if self.config.get("collector_block"):
            q["wait_for"].update(providers)
            q["reasons"].append(self.config["collector_block"])
        self._watch_workers(st, q, now)
        if st["state"] == "FAILED_REQUIRES_INTERVENTION":
            return self.save(st)
        if self._maybe_handoff_to_pi(st, q, now):
            return st
        limiting = set(q["wait_for"])
        if (not active and self.config.get("primary_backend") == "pi" and
                "zai" in q["providers"] and
                "worst_consumed" in q["providers"]["zai"]):
            reserved_workers = sum(
                job.get("backend", "pi") == "pi" and
                job.get("status") not in ("accepted", "rejected")
                for job in op.get("workers", []))
            if not reservations_fit(
                    "zai", q["providers"]["zai"]["worst_consumed"],
                    reserved_workers + 1):
                limiting.add("zai")
                q["reasons"].append(
                    "zai: aggregate primary/worker reservation exceeds safe headroom")
        for provider in providers:
            detail = q["providers"][provider]
            if detail.get("worst_consumed", 1) > PROVIDER_POLICY[provider]["start_ceiling"]:
                limiting.add(provider)
                if "worst_consumed" in detail:
                    st["quota_hysteresis"] = sorted(set(st.get("quota_hysteresis", [])) | {provider})
        # Apply recovery hysteresis only to previously limiting providers.
        # Healthy providers do not need to wait for their own reset.
        for provider in set(st.get("quota_hysteresis", [])) & set(providers):
            if q["providers"][provider].get("worst_consumed", 1) > PROVIDER_POLICY[provider]["resume_max"]:
                limiting.add(provider)
        st["quota_wait"] = bool(limiting)
        if active and (q["cutoff"] or q["wait_for"]):
            self._interrupt_owned(st, "quota cutoff/unavailable: " + ",".join(sorted(limiting)),
                                  interrupt_workers="zai" in limiting)
            op["status"] = "receipt_pending"
            return self._wait(st, limiting, "; ".join(q["reasons"]) or "cutoff")
        if not active and limiting:
            return self._wait(st, limiting, "; ".join(q["reasons"]) or "reservation/hysteresis")
        if not limiting and st["state"] in ("WAITING_FOR_CODEX", "WAITING_FOR_ZAI", "WAITING_FOR_BOTH"):
            st["limiting_providers"] = []
            self._transition(st, "RECOVERING" if active else "RUNNING", "fresh usable quota recovered")
        circuit = st.get("opencode_circuit", {})
        if not active and circuit.get("retry_at", 0) > now.timestamp():
            op["next_safe_action"] = "await OpenCode cooldown; no allowance/reset percentage is published"
            self._transition(st, "WAITING_FOR_WORKER", op["next_safe_action"])
            return self.save(st)
        if not active and st["state"] == "WAITING_FOR_WORKER":
            self._transition(st, "RUNNING", "native worker cooldown elapsed; bounded recovery/review permitted")
        deadline = op.get("not_before")
        if not active and deadline is not None:
            if (isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                    or not math.isfinite(deadline) or not 0 < deadline < 253402300799):
                self._transition(st, "FAILED_REQUIRES_INTERVENTION", "invalid task retry deadline")
                return self.save(st)
            if now.timestamp() < deadline:
                op["next_safe_action"] = "await persisted task retry deadline: " + iso(
                    datetime.datetime.fromtimestamp(deadline, datetime.timezone.utc))
                self._transition(st, "WAITING_FOR_TASK_RETRY", "provider requested task cooldown")
                return self.save(st)
            if st["state"] == "WAITING_FOR_TASK_RETRY":
                self._transition(st, "RUNNING", "persisted task retry deadline reached")
        if st.get("settle_until") and now < parse_ts(st["settle_until"]):
            op["next_safe_action"] = "retain reservation until post-completion observation settles"
            return self.save(st)
        after = st.get("completion_observation_after")
        if after and any(parse_ts(q["providers"][p]["updatedAt"]) <= parse_ts(after)
                         for p in providers):
            op["next_safe_action"] = "await a fresh post-completion usage observation"
            return self.save(st)

        completed_ids = {x["id"] for x in st.get("completed_operations", [])}
        if not set(op.get("dependencies", [])) <= completed_ids:
            self._transition(st, "RECOVERING", "operation dependencies not accepted")
            return self.save(st)

        ident = self.transport.validate_target(cwd=self.config.get("expected_cwd"))
        if not ident.get("ok"):
            reason = ident.get("reason", "unknown target state")
            if "blocked" in reason:
                self._transition(st, "BLOCKED_ON_APPROVAL", "HERDR approval/question UI; inspect without answering")
                return self.save(st)
            if "working" in reason:
                # Existing work is allowed to reach its safe boundary. Never
                # interrupt a turn that this supervisor did not dispatch.
                if active:
                    since = op.get("dispatched_at") or op.get("dispatch_intent_at")
                    if since and (now - parse_ts(since)).total_seconds() > CHECKPOINT_DEADLINE_S:
                        self._interrupt_owned(st, "bounded operation deadline")
                        op["status"] = "receipt_pending"
                        op["retry_after"] = iso(now + datetime.timedelta(seconds=30))
                op["next_safe_action"] = "await controlled thread's idle boundary and checkpoint"
                return self.save(st)
            self._transition(st, "RECOVERING", reason)
            if active:
                op["status"] = "receipt_pending"
                op["next_safe_action"] = "worker crashed: restore saved identity; never blind resubmit"
            if limiting:
                return self._wait(st, limiting, "recovery waits for quota")
            if isinstance(self.transport, HerdrTransport) and (
                    "missing" in reason or "agent list failed" in reason):
                retry_at = op.get("restore_after")
                if not retry_at or now >= parse_ts(retry_at):
                    count = op.get("restore_attempts", 0)
                    if count >= 3:
                        self._transition(st, "FAILED_REQUIRES_INTERVENTION", "three bounded restoration attempts failed")
                    else:
                        op["restore_attempts"] = count + 1
                        op["restore_after"] = iso(now + datetime.timedelta(seconds=60 * 3 ** count))
                        self.save(st)  # intent BEFORE any process start
                        result = self.transport.restore()
                        op["restore_result"] = result
                        self.save_config(self.config)
            return self.save(st)

        reason = self._git_guard(op)
        if reason:
            op["git_failures"] = op.get("git_failures", 0) + 1
            target = "RECOVERING" if "Git operation" in reason and op["git_failures"] < 3 else "FAILED_REQUIRES_INTERVENTION"
            self._transition(st, target, reason)
            op["next_safe_action"] = reason
            return self.save(st)
        op["git_failures"] = 0
        st["identity"] = ident
        self.save_config(self.config)
        op["session"] = ident.get("session")
        op["pane"] = ident.get("pane")
        if active:
            # Ambiguous delivery / a completed turn without a receipt gets a
            # DIFFERENT, bounded recovery review. Never repeat the original prompt.
            since = op.get("dispatched_at") or op.get("dispatch_intent_at")
            # A synthetic prompt ID means HERDR did not acknowledge lifecycle
            # tracking. Its idle flag can remain stale during a live review;
            # retain the bounded lease instead of sending another review early.
            idle_grace = (CHECKPOINT_DEADLINE_S
                          if (str(op.get("active_prompt_id", "")).startswith("unreported-")
                              or self.config.get("pi_primary_handoff")) else 30)
            if op["status"] == "dispatched" and since and (now - parse_ts(since)).total_seconds() < idle_grace:
                return self.save(st)
            op["status"] = "receipt_pending"
            self._transition(st, "RECOVERING", "idle without verified checkpoint")
            if limiting:
                return self._wait(st, limiting, "recovery waits for quota")
            retry_at = op.get("retry_after")
            if retry_at and now < parse_ts(retry_at):
                return self.save(st)
            if op.get("recovery_count", 0) >= 3:
                self._transition(st, "FAILED_REQUIRES_INTERVENTION", "three recovery reviews produced no accepted checkpoint")
                return self.save(st)
            # Fake transport tests inspect the recovery state without inference.
            if not isinstance(self.transport, HerdrTransport):
                return self.save(st)
            idle_at = op.setdefault("recovery_idle_at", iso(now))
            ready_after = parse_ts(idle_at) + datetime.timedelta(seconds=30)
            if now < ready_after or any(parse_ts(q["providers"][p]["updatedAt"]) < ready_after
                                        for p in providers):
                op["next_safe_action"] = "hold reservation until fresh usage after the idle recovery boundary"
                return self.save(st)
            op["recovery_count"] = op.get("recovery_count", 0) + 1
            op["prior_attempts"] = op.get("prior_attempts", []) + [{
                "attempt": op["attempt"], "receipt_path": op.get("receipt_path"),
                "rejection": op.get("rejected_evidence"), "next": op["next_safe_action"]}]
            op["retry_after"] = iso(now + datetime.timedelta(seconds=60))
            op["interrupted_for"] = None
            op.pop("recovery_idle_at", None)
        st["limiting_providers"] = []
        st["quota_hysteresis"] = []
        self._dispatch_intent(st)
        try:
            self._dispatch(st)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            # Submission might have reached HERDR. Preserve intent and inspect
            # actual session/evidence before scheduling a recovery review.
            op["status"] = "receipt_pending"
            op["dispatch_error"] = str(error)
            self._transition(st, "RECOVERING", "ambiguous dispatch; never resubmit blindly")
            self.save(st)
        return st

    # -- free MiniMax lane: native allowance handling -------------------

    def _primary_native_view(self):
        """Read-only native view of the saved free-MiniMax primary session."""
        cfg = self.config
        if cfg.get("primary_backend") != "opencode":
            return None
        if self.primary_view is not None:
            return self.primary_view()
        sid = cfg.get("primary_session")
        if not sid:
            return None
        import opencode_worker as oc
        return oc.inspect(sid, cfg["expected_cwd"], 0,
                          agent_id=cfg.get("primary_agent", PRIMARY_AGENT_ID),
                          max_steps=cfg.get("primary_max_steps", PRIMARY_MAX_STEPS),
                          variant="high")

    @staticmethod
    def _free_limit_lane(previous, kind, native_retry_at, now):
        """Fold a native refusal into an absolute persisted deadline.

        A verified free-allowance refusal waits ``FREE_LIMIT_MIN_DELAY_S``
        (five hours, absolute, never moved while waiting) or a later native
        retry deadline, whichever is later.  Any other native failure keeps
        the bounded non-quota ladder.  The deadline is only re-armed after a
        bounded continuation was actually sent, so repeated refusals wait
        another five hours instead of looping.
        """
        lane = dict(previous or {})
        lane.setdefault("kind", None)
        lane.setdefault("armed", False)
        lane.setdefault("retry_at", 0.0)
        lane.setdefault("native_retry_at", 0.0)
        lane.setdefault("dispatched_for_arm", False)
        lane.setdefault("waits", 0)
        lane.setdefault("failures", 0)
        lane.setdefault("reason", "")
        same = (lane["armed"] and lane["kind"] == kind and
                lane["native_retry_at"] == native_retry_at)
        if same and not lane["dispatched_for_arm"]:
            # Still waiting out the armed deadline: never extend it.
            return lane
        delay = (FREE_LIMIT_MIN_DELAY_S if kind == "free_allowance"
                 else NON_QUOTA_BACKOFF_S[min(lane["failures"],
                                              len(NON_QUOTA_BACKOFF_S) - 1)])
        lane.update({"kind": kind, "armed": True,
                     "retry_at": max(now.timestamp() + delay, native_retry_at),
                     "native_retry_at": native_retry_at,
                     "dispatched_for_arm": False,
                     "waits": lane["waits"] + 1})
        if kind != "free_allowance":
            lane["failures"] = lane["failures"] + 1
        return lane

    @staticmethod
    def _lane_recovered(view) -> bool:
        """True when the lane demonstrably served a request after a refusal.

        ``working`` means a turn is progressing, i.e. the native client
        absorbed the refusal inside the turn and inference succeeds again.
        An idle session whose last turn SUCCEEDED proves the same.  An idle
        session whose turn FAILED is the refusal itself: the armed window
        must stay, because the turn really did end on the refusal.
        """
        state = view.get("state")
        if state == "working":
            return True
        if state == "idle":
            outcome = (view.get("metadata") or {}).get("outcome")
            return outcome in ("succeeded", "interrupted")
        return False

    def _primary_limit_state(self, st, now):
        """Observe the native primary session and persist the lane state."""
        lane = dict(st.get("primary_limit") or {})
        try:
            view = self._primary_native_view()
        except Exception as e:  # native observation unavailable: fail closed
            lane["state"] = "unknown"
            lane["reason"] = "native observation unavailable"
            lane["observed"] = False
            lane["error"] = str(e)[:200]
            return lane
        if view is None:
            lane["state"] = "unknown"
            lane["observed"] = False
            return lane
        lane["state"] = view.get("state")
        lane["observed"] = False
        lane["error"] = view.get("error")
        if view.get("state") not in ("retry", "error"):
            if lane.get("armed"):
                if self._lane_recovered(view):
                    # the refusal was absorbed: the lane serves requests
                    # again, so the wait is over (the evidence is kept).
                    lane["armed"] = False
                    lane["kind"] = None
                    lane["retry_at"] = 0.0
                    lane["dispatched_for_arm"] = False
                    lane["reason"] = "lane recovered after the refusal"
                # otherwise the refusal ended the turn: keep the window
            return lane
        import opencode_worker as oc
        error = view.get("error")
        kind = ("free_allowance" if oc.is_free_allowance_limit(error)
                else "native_error")
        native_retry_at = float(view.get("retry_at") or 0.0)
        updated = self._free_limit_lane(lane, kind, native_retry_at, now)
        updated["observed"] = (updated.get("retry_at") != lane.get("retry_at")
                               or updated.get("kind") != lane.get("kind"))
        updated["reason"] = error or kind
        return updated

    def _dispatch_primary_continuation(self, st, lane, now):
        """Send exactly ONE bounded continuation of the same saved session."""
        op = st["operation"]
        ident = self.transport.validate_target(cwd=self.config.get("expected_cwd"))
        if not ident.get("ok"):
            op["status"] = "free_limit_wait"
            op["next_safe_action"] = ("await the primary's idle boundary before the "
                                       "bounded continuation: " +
                                       str(ident.get("reason", "unknown")))
            self._transition(st, "WAITING_FOR_TASK_RETRY", "primary not dispatchable yet")
            self.save(st)
            return self.save(st)
        reason = self._git_guard(op)
        if reason:
            op["status"] = "free_limit_wait"
            op["next_safe_action"] = reason
            self._transition(st, "RECOVERING", reason)
            self.save(st)
            return self.save(st)
        lane["dispatched_for_arm"] = True
        lane["dispatched_at"] = iso(now)
        st["primary_limit"] = lane
        op["status"] = "continuation_pending"
        op["continuation"] = "free_limit"
        st["identity"] = ident
        op["session"] = ident.get("session")
        op["pane"] = ident.get("pane")
        self._dispatch_intent(st)
        try:
            self._dispatch(st)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            # Intent was persisted before the send: never resubmit blindly.
            op["status"] = "receipt_pending"
            op["dispatch_error"] = str(error)
            self._transition(st, "RECOVERING",
                             "ambiguous continuation dispatch; never resubmit blindly")
            self.save(st)
        return st

    # -- commands -------------------------------------------------
    def cmd_init(self, goal, scope, branch, base_commit, milestone,
                 prompt_path, provider="codex", approval_gate=False,
                 config=None):
        if self.load() is not None:
            raise RuntimeError("already initialized (state.json exists)")
        if config:
            self.save_config(config)
        st = {
            "version": 1, "state": "INITIALIZING", "quota_wait": False,
            "goal": goal, "authorization_scope": scope,
            "updated_at": iso(utcnow()),
            "operation": self.new_operation(
                goal, scope, branch, base_commit, milestone, prompt_path,
                provider, approval_gate),
            "identity": {}, "state_change_seq": 0, "history": [],
            "queue": [], "completed_operations": [],
        }
        self.save(st)
        append_log(self.state_dir, {"event": "init",
                                    "op": st["operation"]["id"]})
        return st

    @staticmethod
    def new_operation(goal, scope, branch, base_commit, milestone,
                      prompt_path, provider="codex", approval_gate=False,
                      depends_on=None):
        return {
            "id": "op-" + hashlib.sha256(
                f"{goal}{scope}{branch}{time.time_ns()}".encode()
            ).hexdigest()[:12],
            "goal": goal, "scope": scope, "branch": branch,
            "base_commit": base_commit, "milestone": milestone,
            "prompt_path": prompt_path, "provider": provider,
            "status": "pending", "attempt": 0,
            "session": None, "pane": None,
            "dispatch_intent_at": None, "dispatched_at": None,
            "active_prompt_id": None, "receipt_path": None,
            "receipt_hash": None, "accepted_evidence": None,
            "rejected_evidence": None, "dependencies": depends_on or [],
            "interrupted_for": None,
            "next_safe_action": "validate targets then dispatch",
            "approval_gate": bool(approval_gate),
        }

    def cmd_enqueue(self, goal, scope, branch, base_commit, milestone,
                    prompt_path, provider="codex", approval_gate=False,
                    depends_on=None):
        """Reviewer persists the exact next authorized operation BEFORE the
        current one ends; the dispatcher runs only this queued step. State
        is never reinitialized to advance."""
        st = self.load()
        if st is None:
            raise RuntimeError("not initialized")
        op = self.new_operation(goal, scope, branch, base_commit, milestone,
                                prompt_path, provider, approval_gate,
                                depends_on)
        if any(q["id"] == op["id"] for q in st.get("queue", [])):
            raise RuntimeError("duplicate queue id")
        if op["id"] == st["operation"]["id"] or any(
                q["id"] == op["id"] for q in st.get("completed_operations", [])):
            raise RuntimeError("op id collision with current/completed op")
        st.setdefault("queue", []).append(op)
        self.save(st)
        append_log(self.state_dir, {"event": "enqueued", "op": op["id"],
                                    "depends_on": op["dependencies"]})
        return op

    def _advance_queue(self, st, terminal=False):
        """After completion: archive the finished op immutably and start the
        next queued step, or reach COMPLETE only when nothing remains."""
        op = st["operation"]
        st.setdefault("completed_operations", []).append(op)
        queue = st.get("queue", [])
        if not queue and not terminal and self.config.get("continuation_prompt"):
            evidence = op.get("accepted_evidence", {})
            fingerprint = hashlib.sha256(json.dumps(evidence.get("file_hashes", {}),
                                                    sort_keys=True).encode()).hexdigest()
            repeats = st.get("no_progress_count", 0) + 1 if st.get("last_fingerprint") == fingerprint else 0
            st["no_progress_count"] = repeats
            st["last_fingerprint"] = fingerprint
            if repeats >= 3:
                op["next_safe_action"] = "three checkpoints without changed evidence; inspect workstream"
                return False
            queue.append(self.new_operation(
                op["goal"], op["scope"], op["branch"],
                evidence.get("commit") or op["base_commit"],
                "next authorized bounded milestone in UPGRADE_PLAN.md",
                self.config["continuation_prompt"]))
        if not queue:
            return False
        nxt = queue.pop(0)
        nxt["attempt"] = 0
        nxt["status"] = "pending"
        nxt["workers"] = [dict(job) for job in op.get("workers", [])
                          if job["status"] not in ("accepted", "rejected")]
        st["queue"] = queue
        st["operation"] = nxt
        self._transition(st, "RUNNING",
                         f"advancing to queued op {nxt['id']} "
                         f"(prior {op['id']} completed)")
        return True

    def report_worker_crash(self, detail="worker session died"):
        st = self.load()
        if st is None:
            raise RuntimeError("not initialized")
        op = st["operation"]
        if op["status"] == "completed":
            return st
        op["status"] = "receipt_pending"
        op["next_safe_action"] = ("worker crashed: discover saved codex "
                                  "uuid; bounded native resume in verified "
                                  "shell; wake reviewer only if quotas allow")
        self._transition(st, "RECOVERING", detail)
        self.save(st)
        append_log(self.state_dir, {"event": "worker_crash", "op": op["id"]})
        return st


def validate_pi_model(path, pane, cwd, transport,
                     model_id="glm-5.3-flash"):
    """Pi persists a new session only after its first prompt. Validate that
    fresh harness from HERDR's actual foreground argv instead of inventing
    a session file; existing sessions still require their saved model."""
    if os.path.exists(path):
        with open(path) as handle:
            models = [event for line in handle if line.strip()
                      if (event := json.loads(line)).get("type") == "model_change"]
        ready = bool(models and models[-1].get("provider") == "zai"
                     and models[-1].get("modelId") == model_id)
    else:
        result = transport._herdr("pane", "process-info", "--pane", pane)
        processes = (json.loads(result.stdout).get("result", {}).get("process_info", {})
                     .get("foreground_processes", [])) if not result.returncode else []
        ready = len(processes) == 1
        if ready:
            proc = processes[0]
            argv = proc.get("argv", [])
            ready = proc.get("name") == "pi" and proc.get("cwd") == cwd
            for flag, value in (("--provider", "zai"), ("--model", model_id)):
                ready = ready and argv.count(flag) == 1 and argv[argv.index(flag)+1:][:1] == [value]
    if not ready:
        raise RuntimeError(f"Pi session is not configured for Z.ai {model_id}")


def worker_command(args, state_dir, usage_dir, config):
    """One durable Pi assignment; ambiguous delivery is never resubmitted."""
    with StateLock(state_dir):
        sup = Supervisor(state_dir, usage_dir, config)
        st = sup.load()
        if not st or st["operation"]["id"] != args.op_id:
            raise RuntimeError("worker assignment must name the current operation")
        op = st["operation"]
        workers = op.setdefault("workers", [])
        if args.cmd == "worker-review":
            if not args.check.strip():
                raise RuntimeError("worker review requires actual verification evidence")
            job = next(w for w in workers if w["id"] == args.task_id)
            if job["status"] in ("accepted", "rejected"):
                print(json.dumps(job)); return 0
            job["status"] = args.result
            job["evidence"] = {"file": os.path.abspath(args.file),
                               "sha256": sha256_file(args.file), "check": args.check}
            sup.save(st)
            print(json.dumps(job)); return 0
        path = args.session_path if config.get("worker_backend") == "opencode" else os.path.realpath(args.session_path)
        task_path = os.path.abspath(args.prompt_path)
        task_hash = sha256_file(task_path)
        ident = hashlib.sha256((op["id"] + path + task_hash).encode()).hexdigest()[:16]
        prior = next((w for w in workers if w["id"] == ident), None)
        if prior:
            print(json.dumps(prior)); return 0
        if any(w["session_path"] == path and w["status"] not in ("accepted", "rejected")
               for w in workers):
            raise RuntimeError("worker already owns an unreviewed task; inspect its final result first")
        backend = config.get("worker_backend", "pi")
        if backend not in ("pi", "opencode"):
            raise RuntimeError("unsupported worker backend")
        if sup.manual_flags() != {"paused": False, "stopped": False}:
            raise RuntimeError("worker manual gate is closed")
        if op["status"] != "dispatched":
            raise RuntimeError("no active orchestrator operation to own worker")
        active_jobs = [w for w in workers if w["status"] not in ("accepted", "rejected")]
        if len(active_jobs) >= min(2, config.get("max_workers", 1)):
            raise RuntimeError("active worker ceiling reached; reattach/review existing work")
        if backend == "opencode":
            import opencode_worker as oc
            path = args.session_path
            if not re.fullmatch(r"ses_[A-Za-z0-9]+", path):
                raise RuntimeError("OpenCode requires an exact saved session ID")
            if (st.get("opencode_circuit") or {}).get("retry_at", 0) > time.time():
                raise RuntimeError("OpenCode worker cooldown is active")
            if any(w.get("backend") == "opencode" for w in active_jobs):
                raise RuntimeError("free-tier allowance unknown: one OpenCode worker at a time")
            view = oc.inspect(path, config["expected_cwd"])
            if view["state"] != "idle":
                raise RuntimeError("OpenCode worker is active or state is unavailable")
        else:
            q = quota_state(usage_dir, providers=("zai",))
            if q["wait_for"] or not q["can_start_new"]:
                raise RuntimeError("worker quota gate is closed")
            used = q["providers"]["zai"]["worst_consumed"]
            primary_slots = int(
                config.get("primary_backend") == "pi" and
                op["status"] in ("dispatch_intent", "dispatched", "receipt_pending"))
            if not reservations_fit("zai", used,
                                    len(active_jobs) + primary_slots + 1):
                raise RuntimeError("additional worker reservation does not fit Zai headroom")
        transport = HerdrTransport(config)
        job = {"id": ident, "session_path": path, "pane": args.pane,
               "goal": args.goal, "scope": op["scope"], "base_commit": op["base_commit"],
               "branch": op["branch"], "prompt_path": task_path, "backend": backend,
               "prompt_sha256": task_hash, "status": "intent", "reserved": RESERVATION if backend == "pi" else None,
               "dispatched_at": iso(utcnow()),
               "next_safe_action": "observe actual worker session; never blind resubmit"}
        entry = transport.worker_session(job)
        if not entry or entry["pane_id"] != args.pane or entry.get("cwd") != config["expected_cwd"] or entry.get("agent_status") not in _OK_AGENT_STATUS:
            raise RuntimeError("worker target is missing, busy or has a different identity")
        if backend == "pi":
            validate_pi_model(path, args.pane, config["expected_cwd"], transport)
        workers.append(job)
        sup.save(st)  # durable ownership/intent BEFORE submission
        text = (f"[secondbrain-worker {ident}] Read {task_path} and complete this bounded task: {args.goal}. "
                "No other agents, no live-vault/frozen-checkout writes, no push, no new ingestion or installs "
                "unless this exact task explicitly authorizes it. Preserve cached evidence; do not repeat "
                "successful operations. Leave final output/evidence on disk and return idle.")
        r = transport._herdr("agent", "prompt", args.pane, text)
        job["status"] = "active" if not r.returncode else "intent"
        job["dispatch_rc"] = r.returncode
        sup.save(st)
        print(json.dumps(job)); return r.returncode


# ---------------------------------------------------------------- run loop

def run_loop(state_dir, usage_dir, config, interval=DEFAULT_TICK_INTERVAL_S,
             collector=True, tick_fn=None, sleep_fn=time.sleep):
    """No inference here. A crash/reboot retains the existing operation intent."""
    import threading
    wake = threading.Event()
    def on_signal(signum, frame):
        wake.set()
    old_term = signal.signal(signal.SIGTERM, on_signal)
    old_int = signal.signal(signal.SIGINT, on_signal)
    refresh_after = 0.0
    failures = 0
    last_wall = time.time()
    # The free MiniMax lane has no metered account window; the collector is
    # only needed for providers whose windows still gate allocation.
    collector = collector and bool(scheduling_providers(config))
    try:
        with RunOwnerLock(state_dir):
            append_log(state_dir, {"event": "run_started"})
            while not wake.is_set():
                refreshed = False
                wall = time.time()
                if wall - last_wall > MAX_RECORD_AGE_S:
                    refresh_after = 0
                    append_log(state_dir, {"event": "execution_gap", "seconds": round(wall-last_wall),
                                            "action": "require fresh quotas before continuation"})
                last_wall = wall
                refresh_flag = os.path.join(state_dir, "refresh.flag")
                if os.path.exists(refresh_flag):
                    os.unlink(refresh_flag)
                    refresh_after = 0
                if collector and time.monotonic() >= refresh_after:
                    refreshed = True
                    okay = refresh_collector(config)
                    failures = 0 if okay else min(failures + 1, 4)
                    refresh_after = time.monotonic() + min(900, 120 * 2 ** failures)
                try:
                    do_tick(state_dir, usage_dir, config, tick_fn)
                except Exception as error:
                    # Monitoring remains alive when a malformed local response
                    # needs intervention. No inference is allocated on this path.
                    append_log(state_dir, {"event": "tick_error", "error": str(error)[:500]})
                    with StateLock(state_dir):
                        sup = Supervisor(state_dir, usage_dir, config)
                        try:
                            st = sup.load()
                        except (ValueError, OSError):
                            st = None
                        if st:
                            sup._transition(st, "FAILED_REQUIRES_INTERVENTION", str(error)[:500])
                            st["operation"]["next_safe_action"] = "inspect error; accepted evidence retained"
                            sup.save(st)
                if collector and refreshed and not failures:
                    latest = Supervisor(state_dir, usage_dir, config).load()
                    if latest and latest["state"] in ("WAITING_FOR_CODEX", "WAITING_FOR_ZAI",
                            "WAITING_FOR_BOTH", "WAITING_FOR_TASK_RETRY", "WAITING_FOR_WORKER", "PAUSED", "BLOCKED_ON_APPROVAL", "COMPLETE"):
                        # No reason to probe a long wait every two minutes --
                        # UNLESS registered unfinished workers still need
                        # supervision/recovery (op-32c7): stale provider data
                        # during a Codex wait must not interrupt them. A fresh
                        # read is still mandatory before any resumed work.
                        _unfinished = [w for w in (latest.get("operation") or {}).get("workers", [])
                                       if w.get("status") not in ("accepted", "rejected")]
                        if not _unfinished or latest["state"] in ("PAUSED", "BLOCKED_ON_APPROVAL", "COMPLETE"):
                            refresh_after = max(refresh_after, time.monotonic() + 900)
                        deadline = latest["operation"].get("not_before")
                        worker_deadline = (latest.get("opencode_circuit") or {}).get("retry_at")
                        if worker_deadline:
                            deadline = min(deadline, worker_deadline) if deadline else worker_deadline
                        primary_deadline = (latest.get("primary_limit") or {}).get("retry_at")
                        if primary_deadline:
                            deadline = (min(deadline, primary_deadline) if deadline
                                        else primary_deadline)
                        if isinstance(deadline, (int, float)) and not isinstance(deadline, bool) \
                                and math.isfinite(deadline):
                            refresh_after = min(refresh_after, time.monotonic() + max(
                                30, deadline - time.time()))
                        for provider, detail in (latest.get("quota_snapshot") or {}).items():
                            for window in scheduling_windows(detail.get("windows", [])):
                                if window["percent"] > PROVIDER_POLICY[provider]["start_ceiling"]:
                                    until = (parse_ts(window["resetsAt"]) - utcnow()).total_seconds()
                                    if until > 0:
                                        refresh_after = min(refresh_after, time.monotonic() + max(30, until + 5))
                if os.path.exists(os.path.join(state_dir, "stop.flag")):
                    break
                wait = max(0.1, interval)
                # A long absolute wait (five hour free-lane deadline, manual
                # pause) must not be polled every few seconds.
                try:
                    with open(os.path.join(state_dir, "state.json")) as handle:
                        latest = json.load(handle)
                except (OSError, ValueError):
                    latest = None
                if latest and latest.get("state") in ("WAITING_FOR_TASK_RETRY",
                                                      "WAITING_FOR_WORKER", "PAUSED"):
                    dl = (latest.get("primary_limit") or {}).get("retry_at")
                    if not dl:
                        dl = (latest.get("operation") or {}).get("not_before")
                    if not dl:
                        dl = (latest.get("opencode_circuit") or {}).get("retry_at")
                    if isinstance(dl, (int, float)) and not isinstance(dl, bool) \
                            and math.isfinite(dl):
                        long_wait = max(0.0, min(900, dl - time.time()))
                        # An unfinished operation can produce its checkpoint
                        # receipt at any moment, so the poll cadence must stay
                        # short enough to accept it; only a fully idle lane
                        # waits the full bounded interval.
                        operation = latest.get("operation") or {}
                        pending = operation.get("status") not in ("completed", "blocked")
                        wait = max(wait, min(120 if pending else 900, long_wait))
                if sleep_fn is time.sleep:
                    wake.wait(wait)
                else:
                    sleep_fn(interval)
            with StateLock(state_dir):
                sup = Supervisor(state_dir, usage_dir, config, transport=tick_fn)
                st = sup.load()
                if st and st["operation"]["status"] in ("dispatched", "dispatch_intent"):
                    sup._interrupt_owned(st, "monitor shutdown")
                    st["operation"]["status"] = "receipt_pending"
                    sup._transition(st, "RECOVERING", "monitor shutdown; resume saved evidence")
                    sup.save(st)
            append_log(state_dir, {"event": "run_stopped"})
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)


def refresh_collector(config):
    registry = os.path.expanduser("~/.local/state/omarchy/agents/accounts/codex.json")
    if os.path.exists(registry):
        config["collector_block"] = "Codex account registry appeared; verify account identity before autoswitch"
        return False
    cmd = config.get("collector_cmd") or [
        "omarchy-agent-usage-update", "--limits-only", "codex", "zai"]
    try:
        result = subprocess.run(cmd, timeout=45, capture_output=True, text=True)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def do_tick(state_dir, usage_dir, config, tick_fn=None):
    with StateLock(state_dir):
        return Supervisor(state_dir, usage_dir, config, transport=tick_fn).tick()


# ---------------------------------------------------------------- CLI

def _apply_common(a):
    state_dir = a.state_dir or os.environ.get(
        "DEV_SUPERVISOR_STATE_DIR", DEFAULT_STATE_DIR)
    usage_dir = a.usage_dir or os.environ.get(
        "DEV_SUPERVISOR_USAGE_DIR", DEFAULT_USAGE_DIR)
    config = {}
    cfg_path = getattr(a, "config", None)
    if cfg_path:
        try:
            with open(cfg_path) as f:
                config = json.load(f)
        except (OSError, ValueError) as e:
            raise RuntimeError(f"cannot read config {cfg_path}: {e}") from e
    ensure_dir(state_dir)
    persisted_path = os.path.join(state_dir, "config.json")
    if os.path.exists(persisted_path):
        with open(persisted_path) as handle:
            config = {**json.load(handle), **config}
    return state_dir, usage_dir, config


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dev_supervisor")
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--usage-dir", default=None)
    ap.add_argument("--config", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("--goal", required=True)
    p.add_argument("--scope", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--base", dest="base_commit", required=True)
    p.add_argument("--milestone", required=True)
    p.add_argument("--prompt-path", required=True)
    p.add_argument("--provider", default="codex",
                   choices=tuple(PROVIDERS) + ("opencode",))
    p.add_argument("--approval-gate", action="store_true")

    sub.add_parser("status")
    sub.add_parser("pause")
    sub.add_parser("resume")
    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("tick")

    p = sub.add_parser("run")
    p.add_argument("--interval", type=float, default=DEFAULT_TICK_INTERVAL_S)
    p.add_argument("--no-collector", action="store_true")

    p = sub.add_parser("quota")
    p.add_argument("--now", default=None)

    p = sub.add_parser("checkpoint")
    p.add_argument("--op-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--file", dest="files", action="append", default=[],
                   help="changed file to hash as evidence (repeatable)")
    p.add_argument("--commit", default=None)
    p.add_argument("--check", dest="checks", action="append", default=[],
                   help="verification check performed (required, repeatable)")
    p.add_argument("--note", default=None)
    p.add_argument("--attempt", type=int)
    p.add_argument("--outcome", choices=("accepted", "blocked", "complete"), default="accepted")
    p.add_argument("--next-safe", default=None)
    p.add_argument("--defer-until", type=float, default=None,
                   help="absolute Unix seconds; next accepted operation waits until this time")

    p = sub.add_parser("enqueue")
    p.add_argument("--goal", required=True)
    p.add_argument("--scope", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--base", dest="base_commit", required=True)
    p.add_argument("--milestone", required=True)
    p.add_argument("--prompt-path", required=True)
    p.add_argument("--provider", default="codex",
                   choices=tuple(PROVIDERS) + ("opencode",))
    p.add_argument("--approval-gate", action="store_true")
    p.add_argument("--depends-on", nargs="*", default=[])

    p = sub.add_parser("codex-uuid")
    p.add_argument("--uuid", required=True)
    p.add_argument("--pane", default=None)

    p = sub.add_parser("free-limit-resume")
    p.add_argument("--reason", required=True,
                   help="why the armed free-lane deadline is suspended (recorded in the log)")
    p.add_argument("--state-dir", dest="ignored_state_dir", default=None,
                   help=argparse.SUPPRESS)

    p = sub.add_parser("primary-session")
    p.add_argument("--session", required=True,
                   help="exact saved OpenCode session id of the free MiniMax primary")
    p.add_argument("--pane", required=True)
    p.add_argument("--model", default=PRIMARY_MODEL_REF)
    p.add_argument("--agent", default=PRIMARY_AGENT_ID)
    p.add_argument("--backend", default="opencode", choices=("opencode",))
    p.add_argument("--max-steps", type=int, default=PRIMARY_MAX_STEPS)
    p.add_argument("--enable-restore", action="store_true")

    p = sub.add_parser("delegate")
    p.add_argument("--op-id", required=True)
    p.add_argument("--pane", required=True)
    p.add_argument("--session-path", "--session-id", dest="session_path", required=True,
                   help="saved Pi path or exact OpenCode session ID for the configured backend")
    p.add_argument("--prompt-path", required=True)
    p.add_argument("--goal", required=True)
    p = sub.add_parser("worker-review")
    p.add_argument("--op-id", required=True)
    p.add_argument("--task-id", required=True)
    p.add_argument("--result", required=True, choices=("accepted", "rejected"))
    p.add_argument("--file", required=True)
    p.add_argument("--check", required=True)

    a = ap.parse_args(argv)
    state_dir, usage_dir, cli_config = _apply_common(a)

    if a.cmd in ("delegate", "worker-review"):
        return worker_command(a, state_dir, usage_dir, cli_config)

    if a.cmd == "enqueue":
        with StateLock(state_dir):
            sup = Supervisor(state_dir, usage_dir, cli_config)
            op = sup.cmd_enqueue(a.goal, a.scope, a.branch, a.base_commit,
                                 a.milestone, a.prompt_path, a.provider,
                                 a.approval_gate, a.depends_on)
            loaded = sup.load() or {}
            print(json.dumps({"ok": True, "op": op["id"],
                              "queue_len": len(loaded.get("queue", []))}))
        return 0

    if a.cmd == "codex-uuid":
        # persist expected reviewer identity for validate_target
        cfg = {}
        cfg_path = os.path.join(state_dir, "config.json")
        try:
            with open(cfg_path) as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            cfg = {}
        cfg["codex_uuid"] = a.uuid
        if a.pane:
            cfg["pane"] = a.pane
        ensure_dir(state_dir)
        atomic_write_json(cfg_path, cfg)
        print(json.dumps({"ok": True, "codex_uuid": a.uuid}))
        return 0

    if a.cmd == "free-limit-resume":
        # Explicit, audited manual override of an ARMED free-lane deadline.
        # It never invents a quota reset and never erases the evidence: the
        # reason and the previous deadline are kept in the log and in the
        # state, and the next real refusal re-arms the policy normally.
        with StateLock(state_dir):
            sup = Supervisor(state_dir, usage_dir, cli_config)
            st = sup.load()
            if st is None:
                print(json.dumps({"ok": False, "error": "not initialized"}))
                return 1
            lane = st.get("primary_limit") or {}
            if not lane.get("armed"):
                print(json.dumps({"ok": True, "note": "no armed free-lane deadline"}))
                return 0
            previous = lane.get("retry_at")
            lane["armed"] = False
            lane["kind"] = None
            lane["retry_at"] = 0.0
            lane["dispatched_for_arm"] = False
            lane["resumed_by"] = {
                "reason": a.reason,
                "previous_deadline": previous,
                "at": iso(utcnow()),
            }
            st["primary_limit"] = lane
            op = st["operation"]
            op["status"] = "pending" if op.get("status") == "free_limit_wait" else op["status"]
            op["not_before"] = None
            op["next_safe_action"] = "continue the authorized milestone (free-lane wait suspended by an explicit instruction)"
            sup.save(st)
            append_log(state_dir, {"event": "free_limit_resumed",
                                   "reason": a.reason,
                                   "previous_deadline": previous})
            print(json.dumps({"ok": True, "previous_deadline": previous,
                              "reason": a.reason}))
            return 0

    if a.cmd == "primary-session":
        # Persist the exact free-MiniMax primary identity used by
        # validate_target / restore.  No inference and no provider call.
        cfg = {}
        cfg_path = os.path.join(state_dir, "config.json")
        try:
            with open(cfg_path) as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            cfg = {}
        cfg["primary_backend"] = a.backend
        cfg["primary_session"] = a.session
        cfg["pane"] = a.pane
        cfg["primary_model"] = a.model
        cfg["primary_agent"] = a.agent
        cfg["primary_max_steps"] = a.max_steps
        if a.enable_restore:
            cfg["restore_enabled"] = True
        ensure_dir(state_dir)
        atomic_write_json(cfg_path, cfg)
        print(json.dumps({"ok": True, "primary_backend": a.backend,
                          "primary_session": a.session, "pane": a.pane,
                          "model": a.model, "agent": a.agent}))
        return 0

    if a.cmd == "init":
        with StateLock(state_dir):
            sup = Supervisor(state_dir, usage_dir, cli_config)
            st = sup.cmd_init(a.goal, a.scope, a.branch, a.base_commit,
                              a.milestone, a.prompt_path, a.provider,
                              a.approval_gate, config=cli_config or None)
            print(json.dumps({"ok": True, "op": st["operation"]["id"],
                              "state": st["state"]}))
        return 0

    if a.cmd == "quota":
        now = parse_ts(a.now) if a.now else None
        print(json.dumps(quota_state(
            usage_dir, providers=scheduling_providers(cli_config), now=now,
            codex_profile=cli_config.get("codex_usage_profile")), indent=1,
                         default=lambda value: sorted(value) if isinstance(value, set) else str(value)))
        return 0

    if a.cmd == "run":
        # merge persisted config with CLI overrides
        sup0 = Supervisor(state_dir, usage_dir)
        persisted = sup0.load_config()
        merged = {**persisted, **cli_config}
        run_loop(state_dir, usage_dir, merged, interval=a.interval,
                 collector=not a.no_collector)
        return 0

    if a.cmd == "checkpoint":
        # no run-owner lock: must work while the daemon runs
        with StateLock(state_dir):
            state_path = os.path.join(state_dir, "state.json")
            try:
                with open(state_path) as f:
                    st = json.load(f)
            except FileNotFoundError:
                print(json.dumps({"ok": False, "error": "not initialized"}))
                return 1
            op = st["operation"]
            if op["id"] != a.op_id:
                print(json.dumps({"ok": False, "error": "op_id mismatch"}))
                return 1
            if a.attempt is not None and a.attempt != op["attempt"]:
                print(json.dumps({"ok": False, "error": "stale checkpoint attempt"}))
                return 1
            if a.defer_until is not None and (
                    not math.isfinite(a.defer_until) or not 0 < a.defer_until < 253402300799
                    or a.outcome != "accepted"):
                print(json.dumps({"ok": False, "error": "invalid task deferral"}))
                return 1
            file_hashes = {}
            for fp in a.files:
                try:
                    file_hashes[os.path.abspath(fp)] = sha256_file(fp)
                except OSError as e:
                    print(json.dumps(
                        {"ok": False, "error": f"cannot hash {fp}: {e}"}))
                    return 1
            if not file_hashes and not (a.commit and
                                        re.fullmatch(r"[0-9a-f]{7,40}",
                                                     a.commit)):
                print(json.dumps({
                    "ok": False,
                    "error": "real evidence required: --file (hashed) "
                             "and/or --commit; no default digest accepted"}))
                return 1
            if not a.checks or not all(c.strip() for c in a.checks):
                print(json.dumps({
                    "ok": False,
                    "error": "at least one --check required (no defaults)"}))
                return 1
            ensure_dir(os.path.join(state_dir, "receipts"))
            rp = os.path.join(state_dir, "receipts",
                              f"{op['id']}-a{op['attempt']}.json")
            receipt = {
                "op_id": a.op_id, "attempt": op["attempt"],
                "session": a.session,
                "evidence": {"file_hashes": file_hashes, "commit": a.commit,
                             "checks": a.checks},
                "note": a.note, "written_at": iso(utcnow()), "outcome": a.outcome,
                "next_safe": a.next_safe,
            }
            if a.defer_until is not None:
                receipt["defer_until"] = a.defer_until
            if os.path.exists(rp):
                try:
                    with open(rp) as f:
                        old = f.read()
                except OSError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"cannot read receipt: {e}"}))
                    return 1
                prior = json.loads(old)
                receipt["written_at"] = prior.get("written_at")
                if prior != receipt:
                    print(json.dumps({"ok": False,
                                      "error": "receipt immutable; differs"}))
                    return 1
                print(json.dumps({"ok": True, "receipt": rp, "dedup": True}))
                return 0
            atomic_write_json(rp, receipt)
            append_log(state_dir, {"event": "receipt_written", "op": a.op_id})
            print(json.dumps({"ok": True, "receipt": rp}))
            return 0

    # control/read commands: never take run-owner lock
    def _with_state_lock(fn_ctrl):
        with StateLock(state_dir):
            sup = Supervisor(state_dir, usage_dir, cli_config)
            return fn_ctrl(sup)

    if a.cmd == "status":
        st = Supervisor(state_dir, usage_dir).load()
        if st is None:
            print(json.dumps({"ok": False, "error": "not initialized"}))
            return 1
        print(json.dumps({
            "ok": True, "state": st["state"],
            "quota_wait": st.get("quota_wait", False),
            "op": {k: st["operation"].get(k) for k in
                   ("id", "status", "attempt", "goal", "branch",
                    "next_safe_action", "session", "pane",
                    "active_prompt_id", "receipt_path", "not_before")},
            "manual": Supervisor(state_dir, usage_dir).manual_flags(),
            "identity": st.get("identity"),
            "state_change_seq": st.get("state_change_seq", 0),
            "updated_at": st.get("updated_at"),
            "quota": st.get("quota_snapshot"),
            "quota_observed_at": st.get("quota_observed_at"),
            "worker_backend": cli_config.get("worker_backend", "pi"),
            "worker_cooldown": st.get("opencode_circuit", {}),
            "primary_backend": cli_config.get("primary_backend", "codex"),
            "primary_model": cli_config.get("primary_model", "codex"),
            "primary_thinking": cli_config.get("primary_thinking"),
            "primary_session": (cli_config.get("primary_session_path") or
                                cli_config.get("primary_session")),
            "codex_usage_profile": cli_config.get("codex_usage_profile"),
            "codex_handoff_threshold": PROVIDER_POLICY["codex"]["start_ceiling"],
            "primary_handoff": st.get("primary_handoff", {}),
            "primary_limit": st.get("primary_limit", {}),
            "disabled_worker_providers": cli_config.get("disabled_worker_providers", {}),
            "last_accepted_milestone": st.get("last_accepted_milestone"),
            "next_safe_operation": st.get("next_safe_operation"),
            "workers": st["operation"].get("workers", []),
            "last_transition": st.get("history", [])[-1:]}, indent=1))
        return 0

    if a.cmd == "pause":
        st = _with_state_lock(lambda sup: (
            atomic_flag(sup.pause_flag), sup.tick())[1])
        print(json.dumps({"ok": True, "state": st["state"]}))
        return 0

    if a.cmd in ("resume", "start"):
        def _resume(sup):
            with contextlib.suppress(OSError):
                os.unlink(sup.pause_flag)
            with contextlib.suppress(OSError):
                os.unlink(sup.stop_flag)
            atomic_flag(os.path.join(state_dir, "refresh.flag"))
            unit = os.path.expanduser("~/.config/systemd/user/secondbrain-development.service")
            if os.path.realpath(state_dir) == os.path.realpath(DEFAULT_STATE_DIR) and os.path.exists(unit):
                subprocess.run(["systemctl", "--user", "start", "secondbrain-development.service"],
                               timeout=15, check=True)
            return sup.tick()
        st = _with_state_lock(_resume)
        print(json.dumps({"ok": True, "state": st["state"]}))
        return 0

    if a.cmd == "stop":
        st = _with_state_lock(lambda sup: (
            atomic_flag(sup.stop_flag), sup.tick())[1])
        print(json.dumps({"ok": True, "state": st["state"]}))
        return 0

    if a.cmd == "tick":
        st = _with_state_lock(lambda sup: sup.tick())
        print(json.dumps({"ok": True, "state": st["state"],
                          "op_status": st["operation"]["status"],
                          "quota_wait": st.get("quota_wait", False)}))
        return 0

    ap.error("unknown command")


def sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except OSError as e:
        raise OSError(f"cannot hash {path}: {e}") from e
    return h.hexdigest()


if __name__ == "__main__":
    sys.exit(main())
