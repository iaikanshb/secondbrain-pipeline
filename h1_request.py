"""Opt-in H1 research request guard (offline-safe, stdlib only).

Bounded repair of the rejected prototype. Semantics:

- Identity binds exact prompt + FULL image-content hashes + model + endpoint
  + output settings + trusted source manifest. Auth material never enters
  identity, logs, cache or errors (best-effort redaction on exceptions).
- Cache replay of a validated success makes ZERO sends and no reservation.
  Cache identity covers full image content: same PNG prefix with changed
  bytes must miss.
- Durable reservation BEFORE each send; an ambiguous in-flight attempt
  blocks another request for the same logical task, and
  the pre-send hook mutates its own attempt id (compare-and-set).
- Attempt caps count EVERY reserved/sent/completed/reconciled attempt,
  across restarts, independent of reconciliation. Attempts are grouped by
  caller-supplied stable logical task key (payload changes do not reset).
- Crash-safe: RESERVED and SENT_AMBIGUOUS are both ambiguous; the task is
  blocked until explicit reconcile(). A cached validated success found for
  an ambiguous attempt settles the budget once with zero sends. A COMPLETED
  attempt whose cache is missing/corrupt denies instead of resending.
- Fail closed: unknown/malformed/nonfinite/negative rates, entitlement,
  caps, usage (ints not bools; prompt+completion must equal total), corrupt
  or lost state of an established run. Overage of reserved input OR output
  OR cost records true liabilities and latches all future calls.
- No CLI, no framework, no provider fallback. Research helper only -- no
  production/Phase-0/H1-ingestion-readiness claim.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import os
import tempfile
import time
from typing import NoReturn, TypeGuard

import config
import gemini_client
import opencode_client

RESERVED = "reserved"            # durably reserved, pre-send not yet fired
SENT_AMBIGUOUS = "sent_ambiguous"  # intent persisted, outcome unknown/failed
COMPLETED = "completed"
FAILED = "failed"
AMBIGUOUS_STATES = (RESERVED, SENT_AMBIGUOUS)


def _is_number(x) -> TypeGuard[float]:
    """True only for real finite int/float; bool is NOT a number here."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    return math.isfinite(x)


def _fail(reason: str) -> NoReturn:
    raise GuardError(reason)


class GuardError(RuntimeError):
    """Any fail-closed denial. Always raised BEFORE the HTTP send."""


class ReconcileRequired(GuardError):
    """An in-flight/ambiguous attempt exists; explicit reconcile() required."""


class GuardDenied(GuardError):
    """Attempt/token/spend ceiling or overage latch exhausted."""


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def identity(prompt: str, images_b64: list[str], model: str, endpoint: str,
             max_tokens: int, temperature: float,
             source_manifest: dict,
             reasoning_effort: str | None = None) -> str:
    """Bind exact payload semantics to a hash. Full image-content hashes
    (sha256 of the complete base64 string), never auth material."""
    body = {
        "prompt": prompt,
        "image_hashes": [hashlib.sha256(b.encode()).hexdigest()
                         for b in images_b64],
        "model": model,
        "endpoint": endpoint,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "source_manifest": source_manifest,
        "identity_version": 2,
    }
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort
    return hashlib.sha256(_canonical(body).encode()).hexdigest()


def _parse_usage(u) -> tuple[float, float] | None:
    """(prompt, completion) as integers >= 0 with pt+ct == total, else None.
    Booleans are not numbers; nonfinite/malformed -> None (fail closed)."""
    if not isinstance(u, dict):
        return None
    pt = u.get("prompt_tokens")
    ct = u.get("completion_tokens")
    tt = u.get("total_tokens")
    if not isinstance(pt, int) or isinstance(pt, bool):
        return None
    if not isinstance(ct, int) or isinstance(ct, bool):
        return None
    if not isinstance(tt, int) or isinstance(tt, bool):
        return None
    if pt < 0 or ct < 0 or tt < 0:
        return None
    if pt + ct != tt:
        return None
    return (pt, ct)


def _sanitize(msg: str) -> str:
    """Best-effort removal of credential material from error strings."""
    for env_name, val in os.environ.items():
        if env_name.endswith("_API_KEY") or env_name in ("GEMINI_API_KEY", "GEMINI_PAID_API_KEY", "OPENCODE_GO_API_KEY"):
            key = val.strip()
            if key and len(key) >= 8 and key in msg:
                msg = msg.replace(key, "[redacted]")
    return msg


class RequestGuard:
    """Opt-in guard. state_dir is REQUIRED and must be isolated (no
    default); task keys group attempts stably across payload changes."""

    def __init__(self, state_dir: str, rates: dict, entitlement: bool,
                 max_attempts: int, token_ceiling, spend_ceiling,
                 source_manifest: dict, client=None, clock=None):
        if not state_dir or not isinstance(state_dir, str):
            _fail("isolated state_dir required (no default)")
        for k in ("input_per_1k", "output_per_1k"):
            v = rates.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) \
                    or not math.isfinite(v):
                _fail(f"rate {k} must be a finite number (booleans are not "
                      f"numbers); got {v!r}")
            if v < 0:
                _fail(f"rate {k} must be nonnegative; got {v!r}")
        if entitlement is not True:
            _fail("entitlement must be explicitly True to allow sends")
        if not (_is_number(max_attempts) and isinstance(max_attempts, int)
                and 1 <= max_attempts <= 2):
            _fail("max_attempts must be 1 or 2")
        if not _is_number(token_ceiling) or token_ceiling <= 0:
            _fail("token_ceiling must be a positive finite number")
        if not _is_number(spend_ceiling) or spend_ceiling < 0:
            _fail("spend_ceiling must be a finite nonnegative number")
        if not isinstance(source_manifest, dict) or not source_manifest:
            _fail("trusted source_manifest (nonempty dict) required")
        try:
            os.makedirs(os.path.join(state_dir, "cache"), exist_ok=True)
        except OSError as e:
            raise GuardError(f"cannot create isolated state dir: {e}") from e
        self.dir = state_dir
        self.state_path = os.path.join(self.dir, "state.json")
        self.lock_path = os.path.join(self.dir, "guard.lock")
        self.run_path = os.path.join(self.dir, ".established")
        self.rates = rates
        self.max_attempts = max_attempts
        self.token_ceiling = token_ceiling
        self.spend_ceiling = spend_ceiling
        self.source_manifest = source_manifest
        self.client = client or opencode_client
        self._now = clock or time.time
        with self.locked():
            self._mark_established()
        self._pin_policy()

    def _pin_policy(self) -> None:
        """Bind rates/caps/manifest to the durable run. On reopen, ANY
        difference (e.g. more permissive rates or raised caps) denies, so
        policy cannot loosen across guard instances."""
        policy = {"rates": dict(self.rates),
                  "max_attempts": self.max_attempts,
                  "token_ceiling": self.token_ceiling,
                  "spend_ceiling": self.spend_ceiling,
                  "source_manifest": self.source_manifest}
        with self.locked():
            st = self._load()
            stored = st.get("policy")
            if stored is None:
                _fail("guard policy missing from established ledger; "
                      "refusing to initialize or loosen policy")
            if stored != policy:
                _fail("guard policy changed since run establishment; "
                      "refusing reopen (policy cannot loosen)")

    def _mark_established(self) -> None:
        """Only a provably NEW run may initialize empty state. If the run
        marker exists, the existing state must load or the guard denies."""
        try:
            fd = os.open(self.run_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, b"1")
            os.fsync(fd)
            os.close(fd)
            if not os.path.exists(self.state_path):
                self._save({"tasks": {}, "totals": {"tokens": 0, "spend": 0.0},
                            "policy": {"rates": dict(self.rates),
                                       "max_attempts": self.max_attempts,
                                       "token_ceiling": self.token_ceiling,
                                       "spend_ceiling": self.spend_ceiling,
                                       "source_manifest": self.source_manifest}})
            return  # fresh marker; existing ledger is never overwritten
        except FileExistsError:
            pass
        except OSError as e:
            raise GuardError(f"cannot mark run: {e}") from e
        if not os.path.exists(self.state_path):
            raise GuardDenied(
                "established run state.json is LOST; refusing to reset caps")
        try:
            with open(self.state_path) as f:
                json.load(f)
        except (OSError, ValueError) as e:
            raise GuardDenied(
                f"established run state.json is corrupt ({type(e).__name__});"
                " refusing to reset caps") from e

    # ---------- durable state ----------
    @contextlib.contextmanager
    def locked(self):
        """Serialize ledger transitions; network runs outside this lock."""
        try:
            with open(self.lock_path, "a+") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                yield
                fcntl.flock(fh, fcntl.LOCK_UN)
        except OSError as e:
            raise GuardError(f"state lock failed: {e}") from e

    def _validate_state(self, st: dict) -> None:
        """Fail closed on ANY schema/type/consistency violation of the
        ledger. Liabilities are never reconstructed or refunded here."""
        if not isinstance(st, dict) or not isinstance(st.get("tasks"), dict):
            _fail("ledger: tasks table missing or malformed")
        totals = st.get("totals")
        if not isinstance(totals, dict):
            _fail("ledger: totals missing or malformed")
        for k in ("tokens", "spend"):
            v = totals.get(k)
            if not _is_number(v) or v < 0:
                _fail(f"ledger: totals.{k} must be finite nonnegative; "
                      f"got {v!r} (booleans are not numbers)")
        if st.get("overage_latch") not in (None, False, True):
            _fail("ledger: overage_latch must be boolean")
        expected_tokens = 0.0
        expected_spend = 0.0
        for task, ts in st["tasks"].items():
            if not isinstance(task, str) or not task \
                    or not isinstance(ts, dict):
                _fail(f"ledger: task entry malformed for {task!r}")
            bound = ts.get("input_token_bound")
            if bound is not None and (not _is_number(bound) or bound <= 0):
                _fail(f"ledger: input_token_bound invalid for {task!r}")
            cycle = ts.get("cycle")
            if cycle is not None:
                if not isinstance(cycle, dict):
                    _fail("ledger: malformed Gemini cycle")
                for field in ("tried", "invalid"):
                    slots = cycle.get(field)
                    if not isinstance(slots, list) or any(
                            type(i) is not int or i < 0 for i in slots) or len(set(slots)) != len(slots):
                        _fail("ledger: malformed Gemini key slots")
                for field in ("retry_at", "provider_retry_at"):
                    deadline = cycle.get(field)
                    if deadline is not None and (not _is_number(deadline) or not 0 < deadline < 253402300799):
                        _fail("ledger: malformed Gemini deadline")
            atts = ts.get("attempts", [])
            if not isinstance(atts, list):
                _fail(f"ledger: attempts must be a list for {task!r}")
            for a in atts:
                if not isinstance(a, dict):
                    _fail(f"ledger: attempt malformed for {task!r}")
                if a.get("state") not in (RESERVED, SENT_AMBIGUOUS,
                                          COMPLETED, FAILED):
                    _fail(f"ledger: unknown attempt state {a.get('state')!r}")
                if not isinstance(a.get("identity"), str):
                    _fail("ledger: attempt identity missing")
                kind = a.get("kind")
                if kind not in (None, "generated", "ambiguous", "quota", "auth"):
                    _fail("ledger: unknown attempt kind")
                if kind in ("quota", "auth"):
                    expected_status = (429,) if kind == "quota" else (401, 403)
                    if a.get("state") != FAILED or a.get("verified_status") not in expected_status or a.get("usage") is not None or any(a.get(k) != 0 for k in ("reserved_input_tokens", "max_output_tokens", "reserved_tokens", "reserved_cost")):
                        _fail("ledger: invalid no-generation record")
                rates = a.get("rates")
                if not isinstance(rates, dict):
                    _fail("ledger: attempt rates missing")
                for rk in ("input_per_1k", "output_per_1k"):
                    rv = rates.get(rk)
                    if not _is_number(rv) or rv < 0:
                        _fail(f"ledger: attempt rate {rk} invalid")
                res_in = a.get("reserved_input_tokens")
                res_out = a.get("max_output_tokens")
                res_tok = a.get("reserved_tokens")
                res_cost = a.get("reserved_cost")
                for name, v in (("reserved_input_tokens", res_in),
                                ("max_output_tokens", res_out),
                                ("reserved_tokens", res_tok),
                                ("reserved_cost", res_cost)):
                    if not _is_number(v) or v < 0:
                        _fail(f"ledger: {name} must be finite nonnegative; "
                              f"got {v!r}")
                assert isinstance(res_in, (int, float)) \
                    and isinstance(res_out, (int, float)) \
                    and isinstance(res_tok, (int, float)) \
                    and isinstance(res_cost, (int, float))  # narrowed above
                if res_tok != res_in + res_out:
                    _fail("ledger: reserved_tokens inconsistent with "
                          "input+output reservation")
                exp_cost = (res_in / 1000 * rates["input_per_1k"]
                            + res_out / 1000 * rates["output_per_1k"])
                if abs(res_cost - exp_cost) > 1e-6 * max(1.0, abs(exp_cost)):
                    _fail("ledger: reserved_cost inconsistent with attempt "
                          "rates")
                usage = a.get("usage")
                if usage is not None and _parse_usage(usage) is None:
                    _fail("ledger: recorded usage malformed")
                if a["state"] == COMPLETED or (
                        a["state"] == FAILED and kind == "generated"
                        and usage is not None):
                    parsed = _parse_usage(usage)
                    if parsed is None:
                        _fail("ledger: completed attempt lacks valid usage")
                    assert parsed is not None
                    pt, ct = parsed
                    expected_tokens += pt + ct
                    expected_spend += self._cost(rates, pt, ct)
                elif a["state"] == FAILED and usage is not None:
                    _fail("ledger: failed-unknown attempt cannot record usage")
                else:
                    # Unresolved and failed-unknown attempts retain their
                    # full reservation as liability; never refund it here.
                    expected_tokens += res_tok
                    expected_spend += res_cost
        for name, actual, expected in (("tokens", totals["tokens"], expected_tokens),
                                       ("spend", totals["spend"], expected_spend)):
            if abs(actual - expected) > 1e-6 * max(1.0, abs(expected)):
                _fail(f"ledger: totals.{name} inconsistent with attempt liabilities")

    def _load(self) -> dict:
        try:
            with open(self.state_path) as f:
                st = json.load(f)
        except (OSError, ValueError) as e:
            # Established run (marker exists) with unreadable state: deny.
            raise GuardDenied("state unreadable for established run") from e
        self._validate_state(st)
        return st

    def _save(self, st: dict) -> None:
        d = os.path.dirname(self.state_path)
        fd, tmp = tempfile.mkstemp(dir=d)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(st, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_path)
            dfd = os.open(d, os.O_DIRECTORY)
            os.fsync(dfd)
            os.close(dfd)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    # ---------- cache ----------
    def _cache_path(self, ident: str) -> str:
        return os.path.join(self.dir, "cache", ident + ".json")

    def _valid_cache(self, ident: str):
        try:
            with open(self._cache_path(ident)) as f:
                c = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(c, dict):
            return None
        if (c.get("identity") != ident
                or not isinstance(c.get("text"), str)
                or not c["text"].strip()
                or c.get("finish") != "stop"
                or _parse_usage(c.get("usage")) is None):
            return None
        return c

    # ---------- helpers ----------
    def _cost(self, rates: dict, pt: float, ct: float) -> float:
        return (pt / 1000 * rates["input_per_1k"]
                + ct / 1000 * rates["output_per_1k"])

    def _settle(self, st: dict, rec: dict, pt: float, ct: float) -> None:
        """Settle actual input+output tokens and weighted spend exactly once
        against the reservation; latch on ANY overage (input/output/cost)."""
        total = pt + ct
        rec["usage"] = {"prompt_tokens": pt, "completion_tokens": ct,
                        "total_tokens": total}
        # Settlement uses the attempt's OWN reserved rates, not current
        # policy: a reopened guard can never re-price past liabilities.
        actual_cost = self._cost(rec["rates"], pt, ct)
        over = None
        if pt > rec["reserved_input_tokens"]:
            over = {"kind": "input", "actual": pt,
                    "reserved": rec["reserved_input_tokens"]}
        elif ct > rec["max_output_tokens"]:
            over = {"kind": "output", "actual": ct,
                    "reserved": rec["max_output_tokens"]}
        elif actual_cost > rec["reserved_cost"]:
            over = {"kind": "cost", "actual": actual_cost,
                    "reserved": rec["reserved_cost"]}
        st["totals"]["tokens"] += total - rec["reserved_tokens"]
        st["totals"]["spend"] += actual_cost - rec["reserved_cost"]
        if over is not None:
            over["total_tokens"] = total
            over["actual_cost"] = actual_cost
            rec["overage"] = over
            st["overage_latch"] = True
            rec["state"] = COMPLETED
            self._save(st)
            raise GuardDenied(
                f"actual {over['kind']} usage exceeded reservation; overage "
                f"recorded ({over}), guard closed")
        rec["state"] = COMPLETED

    def _native_charged_failure(self, st: dict, rec: dict, detail: dict,
                                ident: str) -> dict:
        """A failed result with verified usage is spent, not a cached success."""
        parsed = _parse_usage(detail.get("usage"))
        if parsed is None:
            _fail("native charged failure lacks verified usage")
        self._settle(st, rec, *parsed)  # known overage latches before returning
        rec["state"] = FAILED
        rec["kind"] = "generated"
        rec["error"] = {"status": detail.get("status_code"),
                        "reason": "charged result did not complete"}
        self._save(st)
        return {"replayed": False, "text": None, "usage": rec["usage"],
                "identity": ident, "outcome": detail.get("status"),
                "ambiguous": False}

    def _write_cache(self, ident: str, text: str, finish: str,
                     usage: dict) -> None:
        """Persist only a validated success, bound to identity. Secret-free
        (no keys, no raw server bodies); atomic replace."""
        ctmp = self._cache_path(ident) + ".tmp"
        try:
            with open(ctmp, "w") as f:
                json.dump({"identity": ident, "text": text,
                           "finish": finish, "usage": usage}, f)
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            raise GuardError(f"cannot persist cache entry: {e}") from e
        os.replace(ctmp, self._cache_path(ident))

    # ---------- public API ----------
    def request(self, prompt: str, task: str,
                images_b64: list[str] | None = None,
                max_tokens: int = 4096, timeout: int = 120) -> dict:
        """Guarded request. task is the stable logical-task key; identical
        payloads under the same task share the cache via identity."""
        if not task or not isinstance(task, str):
            _fail("stable logical task key required")
        images_b64 = images_b64 or []
        model = getattr(self.client, "DEFAULT_MODEL", config.OPENCODE_GO_MODEL)
        endpoint = getattr(self.client, "DEFAULT_URL", config.OPENCODE_GO_ENDPOINT)
        ident = identity(prompt, images_b64, model, endpoint, max_tokens,
                         0.1, self.source_manifest)

        # Pending attempts block another send for this logical task.
        with self.locked():
            st = self._load()
            if st.get("overage_latch"):
                raise GuardDenied("overage latched: prior usage exceeded its "
                                  "reservation bound; guard closed")
            hit = self._valid_cache(ident)
            task_st = st["tasks"].setdefault(task, {"attempts": []})
            atts = task_st.setdefault("attempts", [])

            # Recovery: an ambiguous attempt whose validated cache exists
            # settles exactly once, with zero sends.
            for rec in atts:
                if rec["state"] in AMBIGUOUS_STATES and rec.get(
                        "identity") == ident:
                    cached = self._valid_cache(ident)
                    if cached is not None:
                        u = _parse_usage(cached["usage"])
                        assert u is not None  # _valid_cache guarantees
                        self._settle(st, rec, u[0], u[1])
                        self._save(st)
                        return {"replayed": True, "text": cached["text"],
                                "usage": rec["usage"], "identity": ident}

            # Plain replay of a completed success.
            if hit is not None:
                done = [a for a in atts if a["identity"] == ident
                        and a["state"] == COMPLETED]
                if done:
                    return {"replayed": True, "text": hit["text"],
                            "usage": hit["usage"], "identity": ident}

            # Ambiguity / cap accounting counts EVERY attempt.
            if any(a["state"] in AMBIGUOUS_STATES for a in atts):
                raise ReconcileRequired(
                    f"task '{task}' has an ambiguous in-flight attempt; "
                    "call reconcile() explicitly — blind retry forbidden")
            if len(atts) >= self.max_attempts:
                raise GuardDenied(
                    f"attempt cap {self.max_attempts} reached for task "
                    f"'{task}' ({len(atts)} attempts counted)")
            # A completed attempt without a usable cache must NOT resend.
            for a in atts:
                if a["state"] == COMPLETED and a.get("identity") == ident \
                        and hit is None:
                    _fail("completed attempt's cache is missing/corrupt;"
                          " refusing blind resend")

            res_input = task_st.get("input_token_bound")
            if not _is_number(res_input) or res_input <= 0:
                _fail("caller must set a positive input_token_bound via "
                      "bind_input_bound() before requesting")
            res_tokens = res_input + max_tokens
            cost = self._cost(self.rates, res_input, float(max_tokens))
            if st["totals"]["tokens"] + res_tokens > self.token_ceiling:
                raise GuardDenied("token ceiling would be exceeded")
            if st["totals"]["spend"] + cost > self.spend_ceiling:
                raise GuardDenied("spend ceiling would be exceeded")
            rec = {"state": RESERVED, "identity": ident,
                   "reserved_input_tokens": res_input,
                   "max_output_tokens": max_tokens,
                   "reserved_tokens": res_tokens, "reserved_cost": cost,
                   "rates": dict(self.rates), "usage": None,
                   "ts": time.time()}
            atts.append(rec)
            st["totals"]["tokens"] += res_tokens
            st["totals"]["spend"] += cost
            self._save(st)  # durable reservation BEFORE the send
            my_id = len(atts)  # compare-and-set target for the hook

        # The hook mutates only its exact reserved attempt under the lock,
        # and verifies the transport's ACTUAL payload and endpoint against
        # the reserved identity: any divergence denies BEFORE the send.
        expected_images = [("image/png", b) for b in images_b64]

        def _hook(payload: dict, url: str) -> None:
            if not isinstance(payload, dict):
                _fail("transport produced a non-object payload")
            expected_content: list = [{"type": "text", "text": prompt}]
            for m, b in expected_images:
                expected_content.append(
                    {"type": "image_url",
                     "image_url": {"url": f"data:{m};base64,{b}"}})
            expected_payload = {
                "model": model,
                "messages": [{"role": "user", "content": expected_content}],
                "temperature": 0.1,
                "max_tokens": max_tokens,
            }
            if payload.get("model") != model:
                _fail("payload model diverges from reserved identity")
            if payload.get("max_tokens") != max_tokens:
                _fail("payload max_tokens diverges from reservation")
            if payload.get("temperature") != 0.1:
                _fail("payload temperature diverges from reserved identity")
            if payload.get("messages") != expected_payload["messages"]:
                _fail("payload messages/prompt/images diverge from reserved "
                      "identity")
            if payload != expected_payload:
                _fail("outgoing payload contains unreserved settings")
            if url != endpoint:
                _fail("outgoing endpoint diverges from reserved identity")
            with self.locked():
                s = self._load()
                target = s["tasks"][task]["attempts"][my_id - 1]
                if target.get("identity") != ident \
                        or target["state"] != RESERVED:
                    _fail("attempt slot changed under guard; aborting send")
                target["state"] = SENT_AMBIGUOUS
                target["sent_ts"] = time.time()
                self._save(s)

        try:
            d = self.client.chat_detailed(
                prompt, timeout=timeout, max_tokens=max_tokens,
                pre_send=_hook, url=endpoint, allow_redirects=False,
                images=expected_images)
        except Exception as e:
            # Outcome unknown: the attempt stays SENT_AMBIGUOUS (or RESERVED
            # if the hook itself failed) -> explicit reconcile required.
            return {"replayed": False, "text": None, "usage": None,
                    "identity": ident, "ambiguous": True,
                    "error": _sanitize(str(e))[:300]}

        with self.locked():
            st = self._load()
            rec = st["tasks"][task]["attempts"][my_id - 1]
            body = d.get("json")
            if not isinstance(body, dict):
                body = {}
            text = d.get("text")
            choices = body.get("choices")
            finish = None
            if isinstance(choices, list) and choices:
                finish = (choices[0] or {}).get("finish_reason")
            content_ok = (d.get("ok") is True
                          and isinstance(text, str) and text.strip())
            parsed = _parse_usage(body.get("usage"))
            if not (content_ok and finish == "stop" and parsed is not None):
                # Unknown/failed outcome: keep pending. Evidence kept,
                # sanitized. Cost liability retained until reconcile.
                rec["error"] = {"status": d.get("status_code"),
                                "finish": finish,
                                "reason": "empty/malformed/unknown usage"}
                self._save(st)
                return {"replayed": False, "text": None, "usage": None,
                        "identity": ident, "ambiguous": True}
            pt, ct = parsed
            try:
                self._settle(st, rec, pt, ct)
            except GuardDenied:
                raise  # overage: already recorded + latched
            # Cache only validated success, bound to identity. No keys inside.
            ctmp = self._cache_path(ident) + ".tmp"
            try:
                with open(ctmp, "w") as f:
                    json.dump({"identity": ident, "text": text,
                               "finish": finish, "usage": rec["usage"]}, f)
                    f.flush()
                    os.fsync(f.fileno())
            except OSError as e:
                raise GuardError(f"cannot persist cache entry: {e}") from e
            os.replace(ctmp, self._cache_path(ident))
            self._save(st)
            return {"replayed": False, "text": text, "usage": rec["usage"],
                    "identity": ident}

    def bind_input_bound(self, task: str, input_token_bound) -> None:
        """Caller supplies the conservative INPUT reservation bound for the
        logical task. Never auto-derived from estimates."""
        if not task or not isinstance(task, str):
            _fail("stable logical task key required")
        if not _is_number(input_token_bound) or input_token_bound <= 0:
            _fail("input_token_bound must be a positive finite number")
        with self.locked():
            st = self._load()
            t = st["tasks"].setdefault(task, {})
            t["input_token_bound"] = input_token_bound
            self._save(st)

    def has_recorded_identity(self, ident: object) -> bool:
        """Accounting proof requires a record in this validated run, not a file."""
        if not isinstance(ident, str) or len(ident) != 64 or any(
                c not in "0123456789abcdef" for c in ident):
            return False
        with self.locked():
            state = self._load()
            return any(rec.get("identity") == ident
                       for task in state["tasks"].values()
                       for rec in task.get("attempts", []))

    def known_input_bound(self, task: str) -> int | float | None:
        """The validated durable input bound of this EXACT task (the task
        key pins the payload version), or None.  A caller may skip a fresh
        provider count when the same version already carries a bound; the
        guard still owns cache/unknown/caps before any send."""
        if not task or not isinstance(task, str):
            _fail("stable logical task key required")
        with self.locked():
            st = self._load()
        bound = (st["tasks"].get(task) or {}).get("input_token_bound")
        if isinstance(bound, bool) or not isinstance(bound, (int, float)) \
                or not math.isfinite(bound) or bound <= 0:
            return None
        return bound

    def reconcile(self, task: str, ident: str, usage) -> str:
        """Explicitly resolve the ambiguous attempt of a logical task.
        usage=None accepts failed-unknown (reserved cost liability retained;
        nothing refunded or forgotten). Verified usage settles actual
        charges safely (with overage latching)."""
        usage_ok = usage is None or (
            isinstance(usage, dict) and "total_tokens" in usage
            and _parse_usage(usage) is not None)
        if not usage_ok:
            _fail("reconcile usage must be None or carry numeric "
                  "nonnegative token fields summing to total")
        with self.locked():
            st = self._load()
            atts = st["tasks"].get(task, {}).get("attempts", [])
            target = None
            for a in atts:
                if a["state"] in AMBIGUOUS_STATES and (
                        ident is None or a.get("identity") == ident):
                    target = a
                    break
            if target is None:
                _fail("no ambiguous attempt to reconcile")
            assert target is not None  # narrowed above
            if usage is None:
                target["state"] = FAILED
                target["reconciled"] = "failed_unknown"
                self._save(st)
                return "reconciled_failed"
            u = _parse_usage(usage)
            if u is None:
                _fail("reconcile usage failed validation")
            self._settle(st, target, u[0], u[1])
            self._save(st)
            return "reconciled"

    # ---------- opt-in Gemini notes path (key rotation) ----------
    GEMINI_OPENAI_URL = ("https://generativelanguage.googleapis.com"
                         "/v1beta/openai/chat/completions")
    QUOTA_COOLDOWN_S = 600.0

    def gemini_request(self, prompt: str, task: str, api_keys: list[str],
                       model: str, images_b64: list[str] | None = None,
                       max_tokens: int = 4096,
                       reasoning_effort: str | None = None,
                       timeout: int | tuple[int, int] = 120,
                       transport: str = "openai") -> dict:
        """Opt-in guarded Gemini request with key rotation.

        transport="openai" (default) is the historical OpenAI-compatible
        path.  transport="native" sends ONE native generateContent attempt
        per key via gemini_client.native_chat_detailed: same ledger,
        policy pin, reservations, rotation, cooldown, cache and settlement
        logic; distinct secret-free identity (the native URL TEMPLATE is
        the identity endpoint -- it contains a {key} placeholder, never a
        real key; the hook privately verifies the actual URL against the
        slot's key).  Unsupported options (reasoning_effort) are rejected
        before any HTTP.  Native successes require STOP + nonempty visible
        text + usage_status "ok"; known charged usage on an invalid
        outcome settles the real counts (overage latches) and is never
        cached or free; unverified quota/auth outcomes keep their
        liability.  Key values never appear in state/errors/cache.
        """
        if not task or not isinstance(task, str):
            _fail("stable logical task key required")
        if not isinstance(api_keys, list) or not api_keys or \
                any(not isinstance(k, str) or not k.strip() for k in api_keys):
            _fail("api_keys must be a nonempty list of nonempty strings")
        if not model or not isinstance(model, str):
            _fail("explicit model required for the Gemini path")
        api_keys = list(dict.fromkeys(k.strip() for k in api_keys))
        if type(max_tokens) is not int or max_tokens <= 0:
            _fail("max_tokens must be a positive integer")
        if reasoning_effort not in (None, "none", "minimal", "low", "medium", "high"):
            _fail("invalid reasoning_effort")
        if transport not in ("openai", "native"):
            _fail("transport must be 'openai' or 'native'")
        if transport == "native" and reasoning_effort is not None:
            _fail("native transport does not support reasoning_effort")
        images_b64 = images_b64 or []
        endpoint = self.GEMINI_OPENAI_URL if transport == "openai" \
            else config.GEMINI_URL
        ident = identity(prompt, images_b64, model, endpoint, max_tokens,
                         0.1, self.source_manifest, reasoning_effort)

        def _clean(msg: str) -> str:
            for k in api_keys:
                if k in msg:
                    msg = msg.replace(k, "[redacted]")
            return _sanitize(msg)

        with self.locked():
            st = self._load()
            if st.get("overage_latch"):
                raise GuardDenied("overage latched; guard closed")
            hit = self._valid_cache(ident)
            task_st = st["tasks"].setdefault(task, {})
            atts = task_st.setdefault("attempts", [])
            cycle = task_st.setdefault("cycle", {"tried": [], "invalid": [],
                                                 "retry_at": None})
            count = cycle.setdefault("key_count", len(api_keys))
            if type(count) is not int or count != len(api_keys) or any(
                    i >= count for i in cycle["tried"] + cycle["invalid"]):
                _fail("Gemini key slots/count changed or invalid")
            # Persist before releasing this lock: later reservation loads a
            # fresh ledger, and must not lose the stable slot cardinality.
            self._save(st)
            for rec in atts:
                if rec["identity"] == ident and rec["state"] in AMBIGUOUS_STATES and hit is not None:
                    u = _parse_usage(hit["usage"])
                    if u is None:
                        _fail("cached usage failed validation; refusing "
                              "settlement")
                    self._settle(st, rec, *u)
                    self._save(st)
                    return {"replayed": True, "text": hit["text"], "usage": hit["usage"], "identity": ident}
                if rec["identity"] == ident and rec["state"] == COMPLETED and hit is None:
                    _fail("completed cache missing/corrupt; refusing resend")
            # Durable cooldown: before retry_at -> deferred, zero sends.
            retry_at = cycle.get("retry_at")
            if retry_at is not None:
                if self._now() < retry_at:
                    return {"deferred": True, "retry_at": retry_at,
                            "identity": ident, "replayed": False}
                cycle["retry_at"] = None  # fresh cycle after the deadline
                cycle["tried"] = []
                cycle["provider_retry_at"] = None
                self._save(st)
            # Replayed completed success: zero sends, no reservation.
            if hit is not None and any(
                    a["identity"] == ident and a["state"] == COMPLETED
                    for a in atts):
                return {"replayed": True, "text": hit["text"],
                        "usage": hit["usage"], "identity": ident}
            if any(a["state"] in AMBIGUOUS_STATES for a in atts):
                raise ReconcileRequired(
                    f"task '{task}' has an ambiguous attempt; reconcile "
                    "explicitly -- blind retry forbidden")
            if len([a for a in atts
                    if a.get("kind") not in ("quota", "auth")]) \
                    >= self.max_attempts:
                raise GuardDenied(
                    f"attempt cap {self.max_attempts} reached for task "
                    f"'{task}' (generated/unknown attempts counted)")
            res_input = task_st.get("input_token_bound")
            if not _is_number(res_input) or res_input <= 0:
                _fail("caller must set a positive input_token_bound via "
                      "bind_input_bound() before requesting")
            res_tokens = res_input + max_tokens
            cost = self._cost(self.rates, res_input, float(max_tokens))
            if st["totals"]["tokens"] + res_tokens > self.token_ceiling:
                raise GuardDenied("token ceiling would be exceeded")
            if st["totals"]["spend"] + cost > self.spend_ceiling:
                raise GuardDenied("spend ceiling would be exceeded")

        expected_images = [("image/png", b) for b in images_b64]
        expected_content: list = [{"type": "text", "text": prompt}]
        for m, b in expected_images:
            expected_content.append(
                {"type": "image_url",
                 "image_url": {"url": f"data:{m};base64,{b}"}})
        expected_messages = [{"role": "user", "content": expected_content}]
        expected_native_parts: list = [{"text": prompt}]
        for m, b in expected_images:
            expected_native_parts.append(
                {"inline_data": {"mime_type": m, "data": b}})
        expected_native_payload = {
            "contents": [{"role": "user",
                          "parts": expected_native_parts}],
            "generationConfig": {"temperature": 0.1,
                                 "maxOutputTokens": max_tokens,
                                 "candidateCount": 1},
        }

        def _verify_native(payload: dict, url: str,
                           slot_key: str) -> None:
            """The EXACT native body and the slot's private endpoint must
            match the reservation before the attempt is marked SENT."""
            if not isinstance(payload, dict):
                _fail("transport produced a non-object payload")
            if payload != expected_native_payload:
                _fail("outgoing native payload diverges from reserved "
                      "identity")
            if url != endpoint.format(model=model, key=slot_key):
                _fail("outgoing native endpoint diverges from slot "
                      "identity")

        def _verify(payload: dict, url: str, slot_model: str) -> None:
            if not isinstance(payload, dict):
                _fail("transport produced a non-object payload")
            if payload.get("model") != slot_model:
                _fail("payload model diverges from reserved identity")
            if payload.get("max_tokens") != max_tokens:
                _fail("payload max_tokens diverges from reservation")
            if payload.get("temperature") != 0.1:
                _fail("payload temperature diverges from reserved identity")
            if reasoning_effort is not None and \
                    payload.get("reasoning_effort") != reasoning_effort:
                _fail("payload reasoning_effort diverges from identity")
            if payload.get("messages") != expected_messages:
                _fail("payload messages/prompt/images diverge from identity")
            expected = {"model": slot_model, "messages": expected_messages,
                        "temperature": 0.1, "max_tokens": max_tokens}
            if reasoning_effort is not None:
                expected["reasoning_effort"] = reasoning_effort
            if payload != expected:
                _fail("outgoing payload contains unreserved settings")
            if url != endpoint:
                _fail("outgoing endpoint diverges from reserved identity")

        quota_hints: list[float] = []
        for slot, key in enumerate(api_keys):
            with self.locked():
                st = self._load()
                task_st = st["tasks"].setdefault(task, {})
                atts = task_st.setdefault("attempts", [])
                cycle = task_st.setdefault(
                    "cycle", {"tried": [], "invalid": [], "retry_at": None})
                if slot in cycle["tried"] or slot in cycle["invalid"]:
                    continue
                if st.get("overage_latch") or sum(a.get("kind") not in ("quota", "auth") for a in atts) >= self.max_attempts:
                    raise GuardDenied("attempt/overage cap reached")
                if any(a["state"] in AMBIGUOUS_STATES for a in atts):
                    raise ReconcileRequired("concurrent unresolved attempt")
                if any(a["state"] == COMPLETED and a["identity"] == ident for a in atts):
                    raise GuardDenied("concurrent completed operation; replay on next review")
                if st["totals"]["tokens"] + res_tokens > self.token_ceiling or st["totals"]["spend"] + cost > self.spend_ceiling:
                    raise GuardDenied("concurrent reservation exceeds budget")
                rec = {"state": RESERVED, "identity": ident,
                       "key_slot": slot, "kind": "generated",
                       "reserved_input_tokens": res_input,
                       "max_output_tokens": max_tokens,
                       "reserved_tokens": res_tokens,
                       "reserved_cost": cost,
                       "rates": dict(self.rates), "usage": None,
                       "ts": self._now()}
                atts.append(rec)
                st["totals"]["tokens"] += res_tokens
                st["totals"]["spend"] += cost
                self._save(st)  # durable reservation BEFORE the send
                my_id = len(atts)

            def _hook(payload: dict, url: str, _slot: int = slot,
                      _my_id: int = my_id, _key: str = key) -> None:
                if transport == "native":
                    _verify_native(payload, url, _key)
                else:
                    _verify(payload, url, model)
                with self.locked():
                    s = self._load()
                    target = s["tasks"][task]["attempts"][_my_id - 1]
                    if target.get("identity") != ident \
                            or target["state"] != RESERVED:
                        _fail("attempt slot changed under guard")
                    target["state"] = SENT_AMBIGUOUS
                    target["sent_ts"] = self._now()
                    self._save(s)

            try:
                if transport == "native":
                    d = gemini_client.native_chat_detailed(
                        model=model, api_key=key, prompt=prompt,
                        max_tokens=max_tokens, images=expected_images,
                        pre_send=_hook, timeout=timeout)
                else:
                    d = self.client.chat_detailed(
                        prompt, timeout=timeout, max_tokens=max_tokens,
                        pre_send=_hook, url=endpoint, api_key=key, model=model,
                        allow_redirects=False, images=expected_images,
                        reasoning_effort=reasoning_effort)
            except Exception as e:
                return {"replayed": False, "text": None, "usage": None,
                        "identity": ident, "ambiguous": True,
                        "error": _clean(str(e))[:300]}

            with self.locked():
                st = self._load()
                rec = st["tasks"][task]["attempts"][my_id - 1]
                status = d.get("status_code")
                if transport == "native":
                    # The primitive reports a VERIFIED no-generation outcome
                    # only for 401/403/429 with an error body, no candidates
                    # and zero/absent usage.
                    reported = d.get("usage_reported")
                    if isinstance(reported, dict) and _parse_usage(d.get("usage")) is None:
                        numeric = {k: v for k, v in reported.items()
                                   if type(v) is int and v >= 0}
                        if (numeric.get("promptTokenCount", 0) > rec["reserved_input_tokens"]
                                or numeric.get("candidatesTokenCount", 0)
                                + numeric.get("thoughtsTokenCount", 0) > rec["max_output_tokens"]
                                or numeric.get("toolUsePromptTokenCount", 0) > 0):
                            st["overage_latch"] = True
                            rec["overage"] = {"kind": "native_reported",
                                              "usage_unverified": True,
                                              "reported": numeric}
                            self._save(st)
                            raise GuardDenied("native reported usage exceeds reserved contract; guard closed")
                    no_generation = d.get("no_generation_verified") is True
                    native_flag = ("rate_limited" if status == 429 else
                                   "auth_error" if status in (401, 403)
                                   else None)
                    if status in (429, 401, 403) and (
                            not no_generation
                            or d.get("status") != native_flag):
                        if _parse_usage(d.get("usage")) is not None:
                            return self._native_charged_failure(st, rec, d, ident)
                        # Unverified or inconsistent quota/auth outcome:
                        # liability retained, no blind retry.
                        rec["error"] = {"status": status,
                                        "reason": "unverified quota/auth "
                                                  "outcome"}
                        self._save(st)
                        return {"replayed": False, "text": None,
                                "usage": None, "identity": ident,
                                "ambiguous": True}
                else:
                    body = d.get("json")
                    no_generation = (d.get("ok") is False and isinstance(body, dict)
                        and isinstance(body.get("error"), dict) and bool(body["error"])
                        and not body.get("choices") and not d.get("text")
                        and ("usage" not in body or _parse_usage(body["usage"]) == (0, 0)))
                    if status in (429, 401, 403) and not no_generation:
                        self._save(st)
                        return {"ambiguous": True, "text": None, "identity": ident, "replayed": False}
                if status in (429, 401, 403):
                    rec["verified_status"] = status
                    rec["no_generation_reservation"] = {k: rec[k] for k in ("reserved_input_tokens", "max_output_tokens", "reserved_tokens", "reserved_cost")}
                if status == 429:
                    # Verified quota: settle ZERO liability, rotate.
                    st["totals"]["tokens"] -= rec["reserved_tokens"]
                    st["totals"]["spend"] -= rec["reserved_cost"]
                    rec["state"] = FAILED
                    rec["kind"] = "quota"
                    rec["usage"] = None
                    # Verified 429/401-403: settle ZERO liability by
                    # zeroing this attempt's reservation (history
                    # and kind preserved for the cycle).
                    rec["reserved_input_tokens"] = 0
                    rec["max_output_tokens"] = 0
                    rec["reserved_tokens"] = 0
                    rec["reserved_cost"] = 0
                    hint = d.get("retry_after")
                    if _is_number(hint) and hint > 0:
                        quota_hints.append(float(hint))
                    cycle = st["tasks"][task].setdefault(
                        "cycle", {"tried": [], "invalid": [],
                                  "retry_at": None})
                    if _is_number(hint) and hint > 0:
                        cycle["provider_retry_at"] = max(cycle.get("provider_retry_at") or 0, self._now() + hint)
                    cycle["tried"].append(slot)
                    self._save(st)
                    continue
                if status in (401, 403):
                    st["totals"]["tokens"] -= rec["reserved_tokens"]
                    st["totals"]["spend"] -= rec["reserved_cost"]
                    rec["state"] = FAILED
                    rec["kind"] = "auth"
                    rec["usage"] = None
                    # Verified 429/401-403: settle ZERO liability by
                    # zeroing this attempt's reservation (history
                    # and kind preserved for the cycle).
                    rec["reserved_input_tokens"] = 0
                    rec["max_output_tokens"] = 0
                    rec["reserved_tokens"] = 0
                    rec["reserved_cost"] = 0
                    cycle = st["tasks"][task].setdefault(
                        "cycle", {"tried": [], "invalid": [],
                                  "retry_at": None})
                    cycle["invalid"].append(slot)
                    self._save(st)
                    continue
                if transport == "native":
                    text = d.get("text")
                    parsed = _parse_usage(d.get("usage"))
                    if parsed is not None and (
                            d.get("ok") is True
                            and d.get("status") == "stop"
                            and d.get("usage_status") == "ok"
                            and isinstance(text, str) and text.strip()):
                        pt, ct = parsed
                        self._settle(st, rec, pt, ct)
                        rec["kind"] = "generated"
                        self._write_cache(ident, text, "stop", rec["usage"])
                        self._save(st)
                        return {"replayed": False, "text": text,
                                "usage": rec["usage"], "identity": ident}
                    if parsed is not None:
                        return self._native_charged_failure(st, rec, d, ident)
                    # Unknown/malformed outcome or usage: liability
                    # retained, NO automatic retry.
                    rec["error"] = {"status": status,
                                    "finish": d.get("finish_reason"),
                                    "reason": "unknown/malformed outcome "
                                              "or usage"}
                    self._save(st)
                    return {"replayed": False, "text": None,
                            "usage": None, "identity": ident,
                            "ambiguous": True}
                body = d.get("json") if isinstance(d.get("json"), dict) \
                    else {}
                assert isinstance(body, dict)  # narrowed above
                text = d.get("text")
                choices = body.get("choices")
                finish = None
                if isinstance(choices, list) and choices:
                    finish = (choices[0] or {}).get("finish_reason")
                parsed = _parse_usage(body.get("usage"))
                if not (d.get("ok") is True and isinstance(text, str)
                        and text.strip() and finish == "stop"
                        and parsed is not None):
                    # Ambiguous: retain liability, NO automatic retry.
                    rec["error"] = {"status": status, "finish": finish,
                                    "reason": "ambiguous outcome"}
                    self._save(st)
                    return {"replayed": False, "text": None, "usage": None,
                            "identity": ident, "ambiguous": True}
                pt, ct = parsed
                self._settle(st, rec, pt, ct)
                rec["kind"] = "generated"
                self._write_cache(ident, text, finish, rec["usage"])
                self._save(st)
                return {"replayed": False, "text": text,
                        "usage": rec["usage"], "identity": ident}

        # Loop ended: evaluate cycle outcome.
        with self.locked():
            st = self._load()
            cycle = st["tasks"][task].get(
                "cycle", {"tried": [], "invalid": [], "retry_at": None})
            n_keys = len(api_keys)
            if len(cycle["invalid"]) >= n_keys:
                _fail("all Gemini keys invalid (401/403); auth failure -- "
                      "no quota wait loop")
            if cycle["tried"]:
                # All eligible keys returned verified 429: durable cooldown.
                retry_at = self._now() + max(self.QUOTA_COOLDOWN_S,
                                             max(quota_hints)
                                             if quota_hints else 0.0)
                retry_at = max(retry_at, cycle.get("provider_retry_at") or 0)
                cycle["retry_at"] = retry_at
                self._save(st)
                return {"deferred": True, "retry_at": retry_at,
                        "identity": ident, "replayed": False}
            _fail("no eligible Gemini keys left in this cycle")
