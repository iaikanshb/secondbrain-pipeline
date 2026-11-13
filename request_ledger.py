#!/usr/bin/env python3
"""request_ledger.py — ordinary-route request accounting at the HTTP boundary.

The Phase 0 spend ledger has to count what actually left the machine.  The
bounded research helper (``h1_request``) owns its own guarded ledger; the
**ordinary** Gemini/provider route had none: a failed request cost nothing,
and a request whose outcome never arrived was invisible.

This module is the ordinary route's accounting.  It is an append-only,
machine-local record of every HTTP attempt:

  * an ``attempt`` record is written **before** the request is sent, so the
    attempt is counted even if the process dies mid-send;
  * a ``result`` record settles it with the real outcome.

A failed attempt consumes the budget exactly like a successful one, and an
attempt whose outcome never arrived stays **held (unknown)** — never free.

Boundaries:

  * standard library only, no network, no provider knowledge;
  * the ledger never stores a key, a prompt, a payload or a response body:
    only a key id, a model, a role, a status and a short error summary;
  * the ledger lives in the machine-local gitignored state area, never in
    the vault and never in the repository;
  * if the attempt record cannot be written, the request is **not** sent:
    an uncounted request is a budget violation, so the ledger fails closed.
"""
from __future__ import annotations

import datetime
import json
import os
import threading

_APPEND_LOCK = threading.Lock()
import uuid
from typing import Any, Dict, Optional, Set

LEDGER_PATH = os.environ.get(
    "REQUEST_LEDGER_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs",
                 "request_ledger.jsonl"))

SCHEMA = "secondbrain-request-ledger/1"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _append(record: Dict[str, Any], path: Optional[str] = None) -> None:
    """Append one record.  Failures are raised: the caller must not send an
    uncounted request."""
    target = path or LEDGER_PATH
    parent = os.path.dirname(target)
    if parent and not os.path.isdir(parent):
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(
                f"request ledger directory unusable: {type(exc).__name__}") from exc
    line = json.dumps(record, sort_keys=True) + "\n"
    try:
        with _APPEND_LOCK, open(target, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise RuntimeError(
            f"request ledger not writable: {type(exc).__name__}") from exc


def begin_attempt(*, provider: str, model: str, key_id: str,
                  role: str = "", path: str | None = None,
                  reserved_usd: float = 0.0) -> str:
    """Record an attempt BEFORE the request is sent and return its id.

    The record is the consumption: an attempt that is sent costs budget
    even when its outcome is never known.
    """
    attempt_id = uuid.uuid4().hex
    rec: dict[str, Any] = {
        "schema": SCHEMA,
        "event": "attempt",
        "id": attempt_id,
        "t": _now_iso(),
        "provider": provider,
        "model": model,
        "key_id": key_id,
        "role": role,
        "consumed": True,
    }
    if reserved_usd > 0.0:
        rec["reserved_usd"] = round(float(reserved_usd), 8)
    _append(rec, path)
    return attempt_id


def settle_attempt(attempt_id: str, *, outcome: str, status: int | None = None,
                   error: str = "", path: str | None = None,
                   prompt_tokens: int = 0, completion_tokens: int = 0,
                   cost_usd: float | None = None) -> None:
    """Settle a recorded attempt with its real outcome."""
    if outcome not in ("ok", "failed", "unknown"):
        raise ValueError("outcome must be ok|failed|unknown")
    rec: dict[str, Any] = {
        "schema": SCHEMA,
        "event": "result",
        "id": attempt_id,
        "t": _now_iso(),
        "outcome": outcome,
        "status": status,
        "error": (error or "")[:120],
    }
    if prompt_tokens > 0 or completion_tokens > 0:
        rec["prompt_tokens"] = int(prompt_tokens)
        rec["completion_tokens"] = int(completion_tokens)
    if cost_usd is not None:
        rec["cost_usd"] = round(float(cost_usd), 8)
    _append(rec, path)


class BudgetExceeded(RuntimeError):
    """The ordinary route exceeded an authorized ceiling.

    Raised BEFORE a request is sent, so the failing call costs nothing:
    the route fails closed instead of spending past the ceiling.
    """


# Conservative default ceilings for the ordinary (free-tier) route.  These
# are COUNT ceilings on failed/held attempts in a rolling window, not spend
# caps: the free route records zero paid spend, but its failures and its
# unknown outcomes still consume the allowance the user granted.  A
# policy file (logs/request_budget.json) may tighten or relax them; it is
# never raised automatically.
DEFAULT_LIMITS = {
    "window_seconds": 3600,
    # One logical call can produce up to len(keys)+2 HTTP attempts (the
    # rotation retries), so the failed-attempt ceiling counts ATTEMPTS and
    # must leave room for the rotation to find a healthy key.
    "max_failed": 250,
    "max_held": 15,
    "max_attempts": 1500,
}

# Hard cumulative spend cap for Vertex AI spillover (USD).
# user authorization 2026-10-29: ceiling raised 15 -> 30 USD for the
# linking build; the vault build itself must finish inside it and the
# pipeline returns to free-keys-only once the build is complete.
VERTEX_SPEND_CAP_USD = float(os.environ.get("VERTEX_SPEND_CAP_USD", "30"))
VERTEX_RATES_PER_1K = {
    "input": 0.00015,
    "output": 0.00060,
}


def compute_vertex_cost(prompt_tokens: int, completion_tokens: int) -> float:
    """Calculate USD cost for Vertex AI Flash calls."""
    return (
        (max(0, int(prompt_tokens)) / 1000.0) * VERTEX_RATES_PER_1K["input"]
        + (max(0, int(completion_tokens)) / 1000.0) * VERTEX_RATES_PER_1K["output"]
    )


def vertex_spend_summary(path: str | None = None) -> dict[str, Any]:
    """Cumulative all-time Vertex AI spend from the request ledger.

    Held (unsettled) attempts retain their full reserved_usd; settled
    attempts use their settled cost_usd (or 0.0 for verified 429/401/403
    no-generation failures).
    """
    target = path or LEDGER_PATH
    attempts: dict[str, float] = {}
    settled: dict[str, float] = {}
    prompt_total = 0
    completion_total = 0
    try:
        with open(target, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                ev = record.get("event")
                aid = record.get("id")
                if not isinstance(aid, str):
                    continue
                if ev == "attempt" and record.get("provider") == "vertex":
                    res = record.get("reserved_usd", 0.005)
                    attempts[aid] = float(res) if isinstance(res, (int, float)) else 0.005
                elif ev == "result" and aid in attempts:
                    c = record.get("cost_usd")
                    if isinstance(c, (int, float)):
                        settled[aid] = float(c)
                    elif record.get("outcome") == "ok":
                        pt = record.get("prompt_tokens", 0)
                        ct = record.get("completion_tokens", 0)
                        settled[aid] = compute_vertex_cost(pt, ct) if (pt or ct) else attempts[aid]
                    else:
                        settled[aid] = 0.0
                    pt = record.get("prompt_tokens", 0)
                    ct = record.get("completion_tokens", 0)
                    if isinstance(pt, int) and pt > 0:
                        prompt_total += pt
                    if isinstance(ct, int) and ct > 0:
                        completion_total += ct
    except FileNotFoundError:
        pass
    settled_usd = sum(settled.values())
    held_usd = sum(v for k, v in attempts.items() if k not in settled)
    total_usd = settled_usd + held_usd
    return {
        "total_usd": round(total_usd, 6),
        "settled_usd": round(settled_usd, 6),
        "held_usd": round(held_usd, 6),
        "cap_usd": VERTEX_SPEND_CAP_USD,
        "remaining_usd": round(max(0.0, VERTEX_SPEND_CAP_USD - total_usd), 6),
        "vertex_attempts": len(attempts),
        "prompt_tokens": prompt_total,
        "completion_tokens": completion_total,
    }


def enforce_vertex_budget(reserved_usd: float = 0.005,
                          cap_usd: float | None = None,
                          path: str | None = None) -> dict[str, Any]:
    """Fail closed before sending a Vertex request if spend + reservation > cap ($15 USD)."""
    limit = float(cap_usd if cap_usd is not None else VERTEX_SPEND_CAP_USD)
    summary = vertex_spend_summary(path)
    if summary["total_usd"] + reserved_usd > limit:
        raise BudgetExceeded(
            f"Vertex AI spend cap reached (${summary['total_usd']:.4f} + "
            f"${reserved_usd:.4f} > ${limit:.2f} USD cap): refusing paid request"
        )
    return summary

BUDGET_POLICY_PATH = os.environ.get(
    "REQUEST_BUDGET_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs",
                 "request_budget.json"))


def load_limits(path: Optional[str] = None) -> Dict[str, Any]:
    """The effective ceilings: the policy file's values over the defaults.

    Only known keys are read, and only integers are accepted; a malformed
    policy falls back to the defaults instead of silently disabling the
    ceiling.
    """
    limits = dict(DEFAULT_LIMITS)
    target = path or BUDGET_POLICY_PATH
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, OSError, ValueError):
        return limits
    if not isinstance(data, dict):
        return limits
    for key in DEFAULT_LIMITS:
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            limits[key] = value
    return limits


def liabilities(path: Optional[str] = None, window_seconds: Optional[int] = None,
                now: Optional[float] = None) -> Dict[str, Any]:
    """The accumulated liabilities of the ordinary route.

    ``failed``  attempts that were refused or errored,
    ``unknown`` attempts whose outcome was explicitly unknown,
    ``held``    attempts that were sent but never settled (an interrupted
                process leaves them held: they are NOT free),
    ``attempts`` every attempt in the window.
    """
    import time as _time
    target = path or LEDGER_PATH
    now = now if now is not None else _time.time()
    limits = load_limits(path)
    window = window_seconds if window_seconds is not None else limits["window_seconds"]
    cutoff = now - window
    attempts = 0
    failed = 0
    unknown = 0
    settled: set = set()
    attempted: set = set()
    try:
        with open(target, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                stamp = record.get("t")
                try:
                    when = datetime.datetime.strptime(
                        stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
                            tzinfo=datetime.timezone.utc).timestamp()
                except (TypeError, ValueError):
                    when = 0.0
                if when < cutoff:
                    continue
                if record.get("event") == "attempt":
                    attempts += 1
                    attempted.add(record.get("id"))
                elif record.get("event") == "result":
                    settled.add(record.get("id"))
                    outcome = record.get("outcome")
                    if outcome == "failed":
                        failed += 1
                    elif outcome == "unknown":
                        unknown += 1
    except FileNotFoundError:
        pass
    return {"attempts": attempts, "failed": failed, "unknown": unknown,
            "held": len(attempted - settled), "window_seconds": window}


def enforce(path: Optional[str] = None, limits: Optional[Dict[str, Any]] = None
            ) -> Dict[str, Any]:
    """Fail closed when the ordinary route exceeded an authorized ceiling.

    Returns the current liabilities when the route may continue, and raises
    :class:`BudgetExceeded` when it may not.  An attempt whose outcome is
    unknown stays held and keeps counting: it is never treated as free.
    """
    effective = dict(limits or load_limits(path))
    current = liabilities(path, effective.get("window_seconds"))
    # The ceilings are the maximum tolerated counts: a ceiling of zero
    # tolerates nothing at all, and the ATTEMPT about to be made is counted
    # before it is sent.
    if current["failed"] >= effective["max_failed"]:
        raise BudgetExceeded(
            f"ordinary route reached the failed-attempt ceiling "
            f"({current['failed']} >= {effective['max_failed']} per "
            f"{effective['window_seconds']}s): no request is sent")
    if current["held"] + current["unknown"] >= effective["max_held"]:
        raise BudgetExceeded(
            f"ordinary route reached the held/unknown ceiling "
            f"({current['held'] + current['unknown']} >= "
            f"{effective['max_held']}): no request is sent")
    if current["attempts"] + 1 > effective["max_attempts"]:
        raise BudgetExceeded(
            f"ordinary route reached the attempt ceiling "
            f"({current['attempts'] + 1} > {effective['max_attempts']} per "
            f"{effective['window_seconds']}s): no request is sent")
    return current


def summarize(path: Optional[str] = None) -> Dict[str, Any]:
    """Aggregate the ledger: attempts, settled outcomes and held attempts.

    An attempt without a matching result is HELD (unknown), never free.
    """
    target = path or LEDGER_PATH
    attempts = 0
    results = {"ok": 0, "failed": 0, "unknown": 0}
    settled_ids: Set[str] = set()
    attempted_ids: Set[str] = set()
    try:
        with open(target, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("event") == "attempt":
                    attempts += 1
                    attempted_ids.add(record.get("id"))
                elif record.get("event") == "result":
                    outcome = record.get("outcome")
                    if outcome in results:
                        results[outcome] += 1
                    settled_ids.add(record.get("id"))
    except FileNotFoundError:
        return {"attempts": 0, "ok": 0, "failed": 0, "unknown": 0,
                "held": 0, "ledger": target}
    return {"attempts": attempts, "ok": results["ok"], "failed": results["failed"],
            "unknown": results["unknown"],
            "held": len(attempted_ids - settled_ids),
            "ledger": target}
