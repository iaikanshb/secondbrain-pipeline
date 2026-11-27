#!/usr/bin/env python3
"""request_ledger.py — HTTP-boundary request accounting & fail-closed budgets.

Every outbound AI request writes an append-only ``attempt`` record BEFORE send
and settles it with a ``result`` record AFTER response.

Upgrades:
  * In-memory rolling-window index keyed by (path, size, mtime_ns) so
    enforce() runs in O(1) instead of rescanning 67K+ lines (~0.53s/call).
  * Optional metadata fields: course, stage, cached_tokens, thoughts_tokens,
    is_batch, allowance_usd.
  * Paid-key hard gate: enforces paid_enabled, paid_not_before,
    max_paid_usd_day ($1.00 default), and max_paid_usd_month ($8.50 default)
    fail-closed BEFORE any paid Gemini HTTP call or Batch submission.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
import time as _time
import uuid
from typing import Any

import config

_APPEND_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()

LEDGER_PATH = config.AI_LEDGER_FILE
SCHEMA = "secondbrain-request-ledger/1"

# Verified standard pricing (USD per 1M tokens); Batch API is 50% off.
MODEL_RATES_PER_1M: dict[str, dict[str, float]] = {
    "gemini-4-hydrogen": {"input": 1.50, "output": 7.50, "cached": 0.075},
    "deepseek-v4.1-flash": {"input": 0.15, "output": 0.60, "cached": 0.003},
}


def estimate_gemini_cost(model: str, prompt_tokens: int,
                         completion_tokens: int,
                         cached_tokens: int = 0,
                         is_batch: bool = False) -> float:
    """Compute exact USD cost for a Gemini call (cached input discounted,
    Batch API 50% off both input and output)."""
    rates = MODEL_RATES_PER_1M.get(model, MODEL_RATES_PER_1M["gemini-4-hydrogen"])
    cached = max(0, min(int(cached_tokens or 0), int(prompt_tokens or 0)))
    fresh_in = max(0, int(prompt_tokens or 0) - cached)
    out_tok = max(0, int(completion_tokens or 0))
    cost = (
        (fresh_in * rates["input"]
         + cached * rates["cached"]
         + out_tok * rates["output"]) / 1_000_000.0
    )
    if is_batch:
        cost *= 0.5
    return round(cost, 8)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(stamp: Any) -> float:
    try:
        return datetime.datetime.strptime(
            str(stamp), "%Y-%m-%dT%H:%M:%SZ"
        ).replace(tzinfo=datetime.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return 0.0


# In-memory index per ledger path: avoids rescanning 67K+ historical lines on
# every enforce() call while remaining exact across external writes or tmp paths.
# Stores recent (last 24h) events for rolling-window checks + current UTC month
# paid spend totals.
_INDEX: dict[str, dict[str, Any]] = {}


def _index_file_sig(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _build_index(target: str) -> dict[str, Any]:
    now = _time.time()
    today_str = datetime.datetime.fromtimestamp(now, datetime.UTC).strftime("%Y-%m-%d")
    month_str = today_str[:7]
    # Keep last 48h of attempt/result timestamps so any window_seconds up to 24h+ is exact.
    keep_since = now - 172800.0
    events: list[tuple[float, str, str, str]] = []  # (ts, event, id, outcome)
    paid_month_usd = 0.0
    paid_day_usd = 0.0
    attempt_provider: dict[str, str] = {}
    try:
        with open(target, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                ev = rec.get("event")
                rid = str(rec.get("id") or "")
                stamp = str(rec.get("t") or "")
                ts = _parse_iso(stamp)
                if ev == "attempt":
                    prov = str(rec.get("provider") or "")
                    if prov == "gemini_paid":
                        attempt_provider[rid] = prov
                    if ts >= keep_since:
                        events.append((ts, "attempt", rid, ""))
                elif ev == "result":
                    outcome = str(rec.get("outcome") or "")
                    if ts >= keep_since:
                        events.append((ts, "result", rid, outcome))
                    cost = rec.get("cost_usd")
                    if cost and attempt_provider.get(rid) == "gemini_paid":
                        if stamp.startswith(month_str):
                            paid_month_usd += float(cost)
                        if stamp.startswith(today_str):
                            paid_day_usd += float(cost)
    except FileNotFoundError:
        pass
    return {
        "sig": _index_file_sig(target),
        "events": events,
        "attempt_provider": attempt_provider,
        "paid_month_usd": paid_month_usd,
        "paid_day_usd": paid_day_usd,
        "today_str": today_str,
        "month_str": month_str,
    }


def _get_index(target: str) -> dict[str, Any]:
    sig = _index_file_sig(target)
    today_str = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")
    with _CACHE_LOCK:
        entry = _INDEX.get(target)
        if entry is not None and entry["sig"] == sig and entry["today_str"] == today_str:
            return entry
    fresh = _build_index(target)
    with _CACHE_LOCK:
        _INDEX[target] = fresh
    return fresh


def _update_index_after_append(target: str, rec: dict[str, Any]) -> None:
    sig = _index_file_sig(target)
    with _CACHE_LOCK:
        entry = _INDEX.get(target)
        if entry is None:
            return
        stamp = str(rec.get("t") or "")
        ts = _parse_iso(stamp)
        ev = rec.get("event")
        rid = str(rec.get("id") or "")
        if ev == "attempt":
            if rec.get("provider") == "gemini_paid":
                entry["attempt_provider"][rid] = "gemini_paid"
            entry["events"].append((ts, "attempt", rid, ""))
        elif ev == "result":
            entry["events"].append((ts, "result", rid, str(rec.get("outcome") or "")))
            cost = rec.get("cost_usd")
            if cost and entry["attempt_provider"].get(rid) == "gemini_paid":
                if stamp.startswith(entry["month_str"]):
                    entry["paid_month_usd"] += float(cost)
                if stamp.startswith(entry["today_str"]):
                    entry["paid_day_usd"] += float(cost)
        entry["sig"] = sig


def _append(record: dict[str, Any], path: str | None = None) -> None:
    """Append one record. Failures are raised: never send an uncounted request."""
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
    _update_index_after_append(target, record)


def begin_attempt(*, provider: str, model: str, key_id: str,
                  role: str = "", path: str | None = None,
                  reserved_usd: float = 0.0,
                  course: str = "", stage: str = "",
                  is_batch: bool = False) -> str:
    """Record an attempt BEFORE the request is sent and return its id."""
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
    if course:
        rec["course"] = course
    if stage:
        rec["stage"] = stage
    if is_batch:
        rec["is_batch"] = True
    _append(rec, path)
    return attempt_id


def settle_attempt(attempt_id: str, *, outcome: str, status: int | None = None,
                   error: str = "", path: str | None = None,
                   prompt_tokens: int = 0, completion_tokens: int = 0,
                   cached_tokens: int = 0, thoughts_tokens: int = 0,
                   cost_usd: float | None = None,
                   allowance_usd: float | None = None) -> None:
    """Settle a recorded attempt with its real outcome and full token telemetry."""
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
    if cached_tokens > 0:
        rec["cached_tokens"] = int(cached_tokens)
    if thoughts_tokens > 0:
        rec["thoughts_tokens"] = int(thoughts_tokens)
    if cost_usd is not None:
        rec["cost_usd"] = round(float(cost_usd), 8)
    if allowance_usd is not None:
        rec["allowance_usd"] = round(float(allowance_usd), 8)
    _append(rec, path)


class BudgetExceeded(RuntimeError):
    """Raised BEFORE sending when any rolling-attempt or paid-spend ceiling is hit."""


DEFAULT_LIMITS: dict[str, Any] = {
    "window_seconds": 3600,
    "max_failed": 250,
    "max_held": 15,
    "max_attempts": 1500,
    "paid_enabled": config.AI_PAID_DEFAULT_ENABLED,
    "paid_not_before": "",
    "max_paid_usd_day": config.AI_PAID_DAILY_BUDGET_USD,
    "max_paid_usd_month": config.AI_PAID_MONTHLY_BUDGET_USD,
    "max_paid_inr_month": config.AI_PAID_MONTHLY_BUDGET_INR,
    "paid_key_sha256": "",
    "paid_key_label": "",
    "paid_status_note": "",
}

BUDGET_POLICY_PATH = os.environ.get(
    "REQUEST_BUDGET_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs",
                 "request_budget.json"),
)


def load_limits(path: str | None = None) -> dict[str, Any]:
    """Effective ceilings: policy file values over safe defaults."""
    limits = dict(DEFAULT_LIMITS)
    target = path or BUDGET_POLICY_PATH
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, OSError, ValueError):
        return limits
    if not isinstance(data, dict):
        return limits
    for key in ("window_seconds", "max_failed", "max_held", "max_attempts"):
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            limits[key] = value
    if isinstance(data.get("paid_enabled"), bool):
        limits["paid_enabled"] = data["paid_enabled"]
    if isinstance(data.get("paid_not_before"), str):
        limits["paid_not_before"] = data["paid_not_before"].strip()
    for key in ("max_paid_usd_day", "max_paid_usd_month", "max_paid_inr_month"):
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            limits[key] = float(value)
    for key in ("paid_key_sha256", "paid_key_label", "paid_status_note"):
        value = data.get(key)
        if isinstance(value, str):
            limits[key] = value.strip()
    return limits


def mark_paid_exhausted(reason: str = "HTTP 402 prepayment depleted",
                        path: str | None = None) -> bool:
    """Persistently disable paid spillover when Google reports 0 credit left.

    The temp file is unique per writer so concurrent workers never collide;
    returns True only when the policy file was actually rewritten.
    """
    target = path or BUDGET_POLICY_PATH
    if not os.path.exists(target):
        return False
    tmp = f"{target}.tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}"
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return False
        data["paid_enabled"] = False
        data["paid_status_note"] = str(reason or "0 credit left")[:200]
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, target)
    except (OSError, ValueError):
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    return True


def liabilities(path: str | None = None, window_seconds: int | None = None,
                now: float | None = None) -> dict[str, Any]:
    """Rolling-window liabilities using the O(1) cached ledger index."""
    target = path or LEDGER_PATH
    now = now if now is not None else _time.time()
    limits = load_limits()
    window = window_seconds if window_seconds is not None else limits["window_seconds"]
    cutoff = now - window
    attempts = 0
    failed = 0
    unknown = 0
    settled: set[str] = set()
    attempted: set[str] = set()

    # Fast path for windows <= 48h; full scan fallback for huge custom windows.
    if window <= 172800:
        idx = _get_index(target)
        for ts, ev, rid, outcome in idx["events"]:
            if ts < cutoff:
                continue
            if ev == "attempt":
                attempts += 1
                attempted.add(rid)
            elif ev == "result":
                settled.add(rid)
                if outcome == "failed":
                    failed += 1
                elif outcome == "unknown":
                    unknown += 1
    else:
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
                    when = _parse_iso(record.get("t"))
                    if when < cutoff:
                        continue
                    if record.get("event") == "attempt":
                        attempts += 1
                        attempted.add(str(record.get("id") or ""))
                    elif record.get("event") == "result":
                        settled.add(str(record.get("id") or ""))
                        outcome = record.get("outcome")
                        if outcome == "failed":
                            failed += 1
                        elif outcome == "unknown":
                            unknown += 1
        except FileNotFoundError:
            pass

    return {
        "attempts": attempts,
        "failed": failed,
        "unknown": unknown,
        "held": len(attempted - settled),
        "window_seconds": window,
    }


def paid_spend(path: str | None = None) -> dict[str, float]:
    """Return current UTC day and month paid USD spend on provider='gemini_paid'."""
    target = path or LEDGER_PATH
    idx = _get_index(target)
    return {
        "day_usd": round(float(idx["paid_day_usd"]), 6),
        "month_usd": round(float(idx["paid_month_usd"]), 6),
    }


def paid_allowed(path: str | None = None,
                 limits: dict[str, Any] | None = None,
                 today_iso: str | None = None) -> tuple[bool, str]:
    """Check whether the paid Gemini credit key may be used right now."""
    eff = dict(limits or load_limits())
    if not eff.get("paid_enabled", False):
        return False, "paid key disabled by budget policy (paid_enabled=false)"
    not_before = str(eff.get("paid_not_before") or "").strip()
    today = today_iso or datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")
    if not_before and today < not_before:
        return False, f"paid key locked until {not_before} (today is {today})"
    return True, "ok"


def enforce_paid_budget(estimated_usd: float = 0.0,
                        path: str | None = None,
                        limits: dict[str, Any] | None = None,
                        today_iso: str | None = None) -> dict[str, float]:
    """Fail closed BEFORE any paid credit key call or Batch submission."""
    eff = dict(limits or load_limits())
    ok, reason = paid_allowed(path=path, limits=eff, today_iso=today_iso)
    if not ok:
        raise BudgetExceeded(f"paid route blocked: {reason}")
    spent = paid_spend(path)
    day_cap = float(eff.get("max_paid_usd_day", config.AI_PAID_DAILY_BUDGET_USD))
    month_cap = float(eff.get("max_paid_usd_month", config.AI_PAID_MONTHLY_BUDGET_USD))
    inr_cap = eff.get("max_paid_inr_month")
    if inr_cap is not None:
        inr_usd_cap = float(inr_cap) / float(config.AI_INR_PER_USD)
        month_cap = min(month_cap, inr_usd_cap)
    est = max(0.0, float(estimated_usd or 0.0))
    if spent["day_usd"] + est > day_cap:
        raise BudgetExceeded(
            f"paid route reached daily ceiling (${spent['day_usd']:.4f} + "
            f"${est:.4f} > ${day_cap:.2f}/day): no paid request is sent"
        )
    if spent["month_usd"] + est > month_cap:
        raise BudgetExceeded(
            f"paid route reached monthly ceiling (${spent['month_usd']:.4f} + "
            f"${est:.4f} > ${month_cap:.2f}/month): no paid request is sent"
        )
    return spent


def guard_key_tier(api_key: str, *, tier: str,
                   estimated_usd: float = 0.0,
                   path: str | None = None,
                   limits: dict[str, Any] | None = None,
                   today_iso: str | None = None) -> str:
    """HTTP-boundary key-tier gate: paid credentials never ride the free lane.

    Raises BudgetExceeded BEFORE send when a free-lane key hashes to a known
    paid key, or when a paid-lane call violates the fail-closed paid policy.
    """
    if tier not in ("free", "paid"):
        raise ValueError("tier must be 'free' or 'paid'")
    eff = dict(limits) if limits is not None else load_limits()
    fingerprint = config.key_fingerprint(api_key or "")
    pinned = str(eff.get("paid_key_sha256") or "").strip().lower()
    is_paid = (config.is_paid_key(api_key)
               or (bool(pinned) and fingerprint == pinned))
    if tier == "free":
        if is_paid:
            raise BudgetExceeded(
                "paid key blocked on free lane (SHA-256 fingerprint match)")
        return "gemini"
    enforce_paid_budget(estimated_usd=estimated_usd, path=path, limits=eff,
                        today_iso=today_iso)
    return "gemini_paid"


def enforce(path: str | None = None,
            limits: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fail closed when the rolling-window attempt/failure ceiling is exceeded."""
    effective = dict(limits or load_limits())
    current = liabilities(path, effective.get("window_seconds"))
    if current["failed"] >= effective["max_failed"]:
        raise BudgetExceeded(
            f"ordinary route reached the failed-attempt ceiling "
            f"({current['failed']} >= {effective['max_failed']} per "
            f"{effective['window_seconds']}s): no request is sent"
        )
    if current["held"] + current["unknown"] >= effective["max_held"]:
        raise BudgetExceeded(
            f"ordinary route reached the held/unknown ceiling "
            f"({current['held'] + current['unknown']} >= "
            f"{effective['max_held']}): no request is sent"
        )
    if current["attempts"] + 1 > effective["max_attempts"]:
        raise BudgetExceeded(
            f"ordinary route reached the attempt ceiling "
            f"({current['attempts'] + 1} > {effective['max_attempts']} per "
            f"{effective['window_seconds']}s): no request is sent"
        )
    return current


def summarize(path: str | None = None) -> dict[str, Any]:
    """Aggregate the full ledger: attempts, outcomes, held, and paid spend."""
    target = path or LEDGER_PATH
    attempts = 0
    results = {"ok": 0, "failed": 0, "unknown": 0}
    settled_ids: set[str] = set()
    attempted_ids: set[str] = set()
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
                    attempted_ids.add(str(record.get("id") or ""))
                elif record.get("event") == "result":
                    outcome = record.get("outcome")
                    if outcome in results:
                        results[outcome] += 1
                    settled_ids.add(str(record.get("id") or ""))
    except FileNotFoundError:
        return {"attempts": 0, "ok": 0, "failed": 0, "unknown": 0,
                "held": 0, "ledger": target}
    return {
        "attempts": attempts,
        "ok": results["ok"],
        "failed": results["failed"],
        "unknown": results["unknown"],
        "held": len(attempted_ids - settled_ids),
        "ledger": target,
    }
