"""Read-only adapter for the native OpenCode v2.1.1 service.

The adapter talks to the *already running* shared OpenCode service through the
documented ``opencode api`` CLI.  It never creates a session, never sends an
inference request, never starts a private server and never reads auth or
configuration files.

Only three public helpers are provided:

``api(op, params=None, data=None, cwd=None)``
    Bounded ``opencode api`` invocation with JSON parsing.  Fails closed on a
    non-zero exit code, a timeout or malformed JSON.  Raw stdout/stderr is
    never copied into an error message (it may carry secrets).

``validate(sessionID, cwd)``
    Verifies that the native session really is the bounded worker session:
    exact id, exact free model (``minimax-m3.1-flash-free`` / ``opencode``),
    exact agent (``sb-worker``), exact working directory, a bounded step
    budget and a free (all-zero) price for the target model.  Returns the
    selected session metadata only.

``inspect(sessionID, cwd, after=0)``
    Returns the bounded worker state (``idle`` / ``working`` / ``retry`` /
    ``error``) together with the durable cursor, the retry deadline and a
    safe error summary.  Only *metadata* is projected: assistant text,
    reasoning and tool output are never returned.

The ``retry`` state is a back-off signal derived from the native retry
record.  It is **not** a known provider quota and no quota percentage or
reset time is ever invented.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from typing import Any, Dict, List, Mapping, Optional, TypeGuard

API_TIMEOUT_SECONDS = 20

TARGET_MODEL_ID = "minimax-m3.1-flash-free"
TARGET_PROVIDER_ID = "opencode"
AGENT_ID = "sb-worker"
MAX_AGENT_STEPS = 12

# The free MiniMax *primary* role (the saved-session orchestrator that
# replaced Codex).  Same free route, same zero prices, larger bounded step
# budget and the exact ``high`` variant.
PRIMARY_AGENT_ID = "sb-orchestrator"
PRIMARY_MAX_AGENT_STEPS = 128
PRIMARY_VARIANT = "high"

STATE_IDLE = "idle"
STATE_WORKING = "working"
STATE_RETRY = "retry"
STATE_ERROR = "error"

SAFE_NATIVE_FAILURE = "native failure"
IDLE_OUTCOMES = ("succeeded", "failed", "interrupted")

# Provider status that proves a refused request (rate/allowance).  The free
# lane's own policy turns this into an absolute five hour wait.
FREE_LIMIT_STATUS = 429


class WorkerError(RuntimeError):
    """Base class for adapter failures."""


class ApiError(WorkerError):
    """The native CLI call failed, timed out or returned malformed JSON."""


class ValidationError(WorkerError):
    """The native payload did not match the pinned contract (fail closed)."""


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _is_number(value: Any) -> TypeGuard[float | int]:
    """True for a finite int/float; ``bool`` is explicitly not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _is_int(value: Any) -> TypeGuard[int]:
    """True for a plain integer (``bool`` is not an integer here)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _mapping(value: Any) -> Optional[Dict[str, Any]]:
    return value if isinstance(value, dict) else None


# --------------------------------------------------------------------------
# api
# --------------------------------------------------------------------------


def api(
    op: str,
    params: Optional[Mapping[str, Any]] = None,
    data: Optional[Any] = None,
    cwd: Optional[str] = None,
) -> Any:
    """Run ``opencode api <op>`` and return the decoded JSON payload.

    Fails closed with :class:`ApiError` on a non-zero exit code, a timeout or
    malformed JSON.  The raw stdout/stderr content is never included in the
    error message.
    """
    if not isinstance(op, str) or not op:
        raise ApiError("opencode api requires a non-empty operation")
    command = ["opencode", "api", op]
    for key, value in (params or {}).items():
        command += ["--param", "{0}={1}".format(key, value)]
    if data is not None:
        command += ["--data", json.dumps(data)]
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            timeout=API_TIMEOUT_SECONDS,
            capture_output=True,
            text=True,
        )
    except subprocess.TimeoutExpired:
        raise ApiError("opencode api {0} timed out".format(op))
    except OSError:
        raise ApiError("opencode api {0} could not be executed".format(op))
    if completed.returncode != 0:
        raise ApiError(
            "opencode api {0} failed with exit code {1}".format(op, completed.returncode)
        )
    try:
        return json.loads(completed.stdout)
    except (ValueError, TypeError):
        raise ApiError("opencode api {0} returned malformed JSON".format(op))


# --------------------------------------------------------------------------
# validate
# --------------------------------------------------------------------------


def _session_data(sessionID: str, cwd: Optional[str]) -> Dict[str, Any]:
    payload = api("session.get", {"sessionID": sessionID}, cwd=cwd)
    document = _mapping(payload)
    data = _mapping(document.get("data")) if document is not None else None
    if data is None:
        raise ValidationError("session.get returned no session data")
    return data


def _validate_agent(
    cwd: Optional[str],
    agent_id: str = AGENT_ID,
    max_steps: int = MAX_AGENT_STEPS,
    variant: Optional[str] = None,
) -> None:
    payload = api(
        "agent.get",
        {"agentID": agent_id, "location[directory]": cwd},
        cwd=cwd,
    )
    document = _mapping(payload)
    if document is None:
        raise ValidationError("agent.get returned an invalid payload")
    data = _mapping(document.get("data"))
    if data is None:
        raise ValidationError("agent.get returned no agent data")
    if data.get("id") != agent_id:
        raise ValidationError("agent id mismatch")
    model = _mapping(data.get("model"))
    if model is None:
        raise ValidationError("agent model missing")
    if model.get("id") != TARGET_MODEL_ID or model.get("providerID") != TARGET_PROVIDER_ID:
        raise ValidationError("agent model mismatch")
    if variant is not None and model.get("variant") != variant:
        raise ValidationError("agent model variant mismatch")
    steps = data.get("steps")
    if not _is_int(steps) or steps <= 0 or steps > max_steps:
        raise ValidationError("agent steps out of range")
    for location in (document.get("location"), data.get("location")):
        echoed = _mapping(location)
        if echoed is not None and echoed.get("directory") not in (None, cwd):
            raise ValidationError("agent directory mismatch")


def _validate_target_model(cwd: Optional[str]) -> None:
    payload = api("model.list", {"location[directory]": cwd}, cwd=cwd)
    document = _mapping(payload)
    if document is None:
        raise ValidationError("model.list returned an invalid payload")
    models = document.get("data")
    if not isinstance(models, list):
        raise ValidationError("model.list returned no model list")
    target: Optional[Dict[str, Any]] = None
    for entry in models:
        candidate = _mapping(entry)
        if candidate is not None and candidate.get("id") == TARGET_MODEL_ID:
            target = candidate
            break
    if target is None:
        raise ValidationError("target model missing from model list")
    if target.get("modelID") != TARGET_MODEL_ID:
        raise ValidationError("target model route mismatch")
    if target.get("providerID") != TARGET_PROVIDER_ID:
        raise ValidationError("target model provider mismatch")
    if target.get("enabled") is not True:
        raise ValidationError("target model is not enabled")
    if target.get("status") != "active":
        raise ValidationError("target model is not active")
    costs = target.get("cost")
    if not isinstance(costs, list) or not costs:
        raise ValidationError("target model pricing missing")
    for entry in costs:
        price = _mapping(entry)
        if price is None:
            raise ValidationError("target model pricing invalid")
        for field in ("input", "output"):
            value = price.get(field)
            if not _is_number(value) or value != 0:
                raise ValidationError("target model price changed")
        cache = _mapping(price.get("cache"))
        if cache is None:
            raise ValidationError("target model cache pricing missing")
        for field in ("read", "write"):
            value = cache.get(field)
            if not _is_number(value) or value != 0:
                raise ValidationError("target model price changed")


def _validated_metadata(
    sessionID: str,
    cwd: Optional[str],
    session_data: Mapping[str, Any],
    agent_id: str = AGENT_ID,
    max_steps: int = MAX_AGENT_STEPS,
    variant: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate one session payload and project the selected metadata."""
    if not isinstance(sessionID, str) or not sessionID:
        raise ValidationError("session id must be a non-empty string")
    if not isinstance(cwd, str) or not cwd:
        raise ValidationError("working directory must be a non-empty string")
    if session_data.get("id") != sessionID:
        raise ValidationError("session id mismatch")
    model = _mapping(session_data.get("model"))
    if model is None:
        raise ValidationError("session model missing")
    if model.get("id") != TARGET_MODEL_ID or model.get("providerID") != TARGET_PROVIDER_ID:
        raise ValidationError("unexpected session model")
    if variant is not None and model.get("variant") != variant:
        raise ValidationError("unexpected session model variant")
    if session_data.get("agent") != agent_id:
        raise ValidationError("unexpected session agent")
    location = _mapping(session_data.get("location"))
    if location is None or location.get("directory") != cwd:
        raise ValidationError("session directory mismatch")
    timing = _mapping(session_data.get("time"))
    if timing is None:
        raise ValidationError("session time missing")
    created = timing.get("created")
    updated = timing.get("updated")
    if not _is_int(created) or created <= 0 or not _is_int(updated) or updated < created:
        raise ValidationError("session timestamps invalid")
    cost = session_data.get("cost")
    if not _is_number(cost) or cost != 0:
        raise ValidationError("session cost invalid")
    outcome = session_data.get("outcome")
    if outcome is not None and outcome not in IDLE_OUTCOMES:
        raise ValidationError("unknown session outcome")

    _validate_agent(cwd, agent_id, max_steps, variant)
    _validate_target_model(cwd)

    return {
        "id": sessionID,
        "model": {"id": model["id"], "providerID": model["providerID"]},
        "agent": agent_id,
        "location": {"directory": cwd},
        "cost": cost,
        "outcome": outcome,
        "time": {"created": created, "updated": updated},
    }


def validate(
    sessionID: str,
    cwd: str,
    agent_id: str = AGENT_ID,
    max_steps: int = MAX_AGENT_STEPS,
    variant: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate the bounded native session and return the selected metadata.

    The returned mapping has exactly the keys ``id``, ``model``, ``agent``,
    ``location``, ``cost``, ``outcome`` and ``time``.
    """
    session_data = _session_data(sessionID, cwd)
    return _validated_metadata(sessionID, cwd, session_data, agent_id, max_steps, variant)


# --------------------------------------------------------------------------
# inspect
# --------------------------------------------------------------------------


def _cursor_value(after: Any) -> Any:
    """Validate the caller owned durable cursor and echo it back."""
    if _is_int(after):
        if after < 0:
            raise ValidationError("cursor invalid")
        return after
    if isinstance(after, str) and after:
        return after
    raise ValidationError("cursor invalid")


def _session_is_active(sessionID: str, cwd: Optional[str]) -> bool:
    payload = api("session.active", {}, cwd=cwd)
    document = _mapping(payload)
    if document is None:
        raise ValidationError("session.active returned an invalid payload")
    data = _mapping(document.get("data"))
    if data is None:
        raise ValidationError("session.active returned no active map")
    entry = data.get(sessionID)
    if entry is None:
        return False
    record = _mapping(entry)
    if record is None:
        raise ValidationError("session.active entry invalid")
    kind = record.get("type")
    if not isinstance(kind, str) or not kind:
        raise ValidationError("session.active type missing")
    if kind != "running":
        raise ValidationError("unknown active state")
    return True


def _message_list(sessionID: str, cwd: Optional[str]) -> List[Any]:
    payload = api(
        "session.message.list",
        {"sessionID": sessionID, "limit": 4, "order": "desc"},
        cwd=cwd,
    )
    document = _mapping(payload)
    if document is None:
        raise ValidationError("session.message.list returned an invalid payload")
    messages = document.get("data")
    if not isinstance(messages, list):
        raise ValidationError("session.message.list returned no messages")
    for message in messages:
        record = _mapping(message)
        if record is None:
            raise ValidationError("native message is not an object")
        if not isinstance(record.get("type"), str) or not record.get("type"):
            raise ValidationError("native message type missing")
    return messages


def _first_message(messages: List[Any], kind: str) -> Optional[Dict[str, Any]]:
    """Return the newest message of the given kind (messages are newest first)."""
    for message in messages:
        record = _mapping(message)
        if record is not None and record.get("type") == kind:
            return record
    return None


def _message_created(message: Mapping[str, Any]) -> int:
    timing = _mapping(message.get("time"))
    if timing is None:
        raise ValidationError("native message time missing")
    created = timing.get("created")
    if not _is_int(created) or created <= 0:
        raise ValidationError("native message timestamp invalid")
    return created


def _idle_outcome(message: Mapping[str, Any]) -> Optional[str]:
    outcome = message.get("outcome")
    if outcome is None:
        return None
    if outcome not in IDLE_OUTCOMES:
        raise ValidationError("unknown idle outcome")
    return outcome


def _assistant_model_ok(message: Mapping[str, Any], variant: Optional[str] = None) -> None:
    model = _mapping(message.get("model"))
    if model is None:
        raise ValidationError("native assistant model missing")
    if model.get("id") != TARGET_MODEL_ID or model.get("providerID") != TARGET_PROVIDER_ID:
        raise ValidationError("native assistant model mismatch")
    if variant is not None and model.get("variant") != variant:
        raise ValidationError("native assistant model variant mismatch")


def _retry_record(message: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    retry = message.get("retry")
    if retry is None:
        return None
    record = _mapping(retry)
    if record is None:
        raise ValidationError("native retry payload invalid")
    attempt = record.get("attempt")
    if not _is_int(attempt) or attempt <= 0:
        raise ValidationError("native retry attempt invalid")
    at = record.get("at")
    if not _is_int(at) or at <= 0:
        raise ValidationError("native retry timestamp invalid")
    return {"attempt": attempt, "at": at, "error": record.get("error")}


def _safe_error(error: Any) -> str:
    """Summarise a native structured error without leaking message or body."""
    record = _mapping(error)
    if record is None:
        return SAFE_NATIVE_FAILURE
    status = record.get("status")
    if _is_int(status) and 100 <= status <= 599:
        return "provider status {0}".format(status)
    return SAFE_NATIVE_FAILURE


def _tokens_are_zero(tokens: Any) -> bool:
    record = _mapping(tokens)
    if record is None:
        return False
    values: List[float] = []
    for field in ("input", "output", "reasoning"):
        value = record.get(field)
        if not _is_number(value):
            return False
        values.append(value)
    cache = _mapping(record.get("cache"))
    if cache is None:
        return False
    for field in ("read", "write"):
        value = cache.get(field)
        if not _is_number(value):
            return False
        values.append(value)
    return all(value == 0 for value in values)


def session_is_active(sessionID: str, cwd: Optional[str] = None) -> bool:
    """True when the native session currently runs a turn.

    The installed Mini UI does not report reliable lifecycle hooks to the
    pane, so the native service is the authority.  Unknown native state
    raises instead of guessing.
    """
    return _session_is_active(sessionID, cwd)


def provider_status(error: Any) -> Optional[int]:
    """Numeric provider status from a safe error summary, or ``None``.

    Only the projected ``provider status N`` summary is parsed; native text,
    reasoning, tool output and provider bodies are never exposed.
    """
    if not isinstance(error, str):
        return None
    match = re.fullmatch(r"provider status (\d{3})", error.strip())
    return int(match.group(1)) if match else None


def is_free_allowance_limit(error: Any) -> bool:
    """True when the safe summary proves a provider rate/allowance refusal."""
    return provider_status(error) == FREE_LIMIT_STATUS


def inspect(
    sessionID: str,
    cwd: str,
    after: Any = 0,
    agent_id: str = AGENT_ID,
    max_steps: int = MAX_AGENT_STEPS,
    variant: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the bounded native state for one session.

    The result has exactly the keys ``state``, ``cursor``, ``retry_at``,
    ``error`` and ``metadata``:

    * ``state`` is ``idle``, ``working``, ``retry`` or ``error``;
    * ``cursor`` echoes the caller owned durable cursor (``after``) so the
      supervisor can persist it and resume from it;
    * ``retry_at`` is the native retry deadline in epoch seconds, or ``None``;
    * ``error`` is a safe summary (``provider status N`` / ``native failure``)
      and never contains native text, reasoning or a provider body;
    * ``metadata`` is exactly what :func:`validate` returns.

    ``retry_at`` is a back-off signal taken from the native retry record.  It
    is not a known provider quota and no quota percentage or reset time is
    invented.
    """
    cursor = _cursor_value(after)
    session_data = _session_data(sessionID, cwd)
    metadata = _validated_metadata(sessionID, cwd, session_data, agent_id, max_steps, variant)

    active = _session_is_active(sessionID, cwd)
    messages = _message_list(sessionID, cwd)

    idle_message = _first_message(messages, "idle")
    assistant_message = _first_message(messages, "assistant")

    idle_created = _message_created(idle_message) if idle_message is not None else None
    assistant_created = (
        _message_created(assistant_message) if assistant_message is not None else None
    )
    idle_outcome = _idle_outcome(idle_message) if idle_message is not None else None
    idle_error = idle_message.get("error") if idle_message is not None else None
    assistant_error = assistant_message.get("error") if assistant_message is not None else None

    if assistant_message is not None:
        _assistant_model_ok(assistant_message, variant)

    # A retry only counts when the newest assistant message belongs to the
    # current turn: a newer completed idle message closes that turn.
    assistant_is_current = assistant_message is not None and (
        idle_created is None or (assistant_created or 0) >= idle_created
    )
    idle_is_terminal = idle_message is not None and (
        assistant_created is None or (idle_created or 0) >= assistant_created
    )

    retry = _retry_record(assistant_message) if assistant_is_current and assistant_message is not None else None
    session_outcome = metadata.get("outcome")
    session_failed = session_outcome == "failed"
    idle_failed = idle_outcome == "failed" and idle_is_terminal

    state = STATE_IDLE
    retry_at: Optional[float] = None
    error: Optional[str] = None

    if active:
        if retry is not None:
            state = STATE_RETRY
            retry_at = retry["at"] / 1000
            error = _safe_error(retry.get("error"))
        elif assistant_is_current and assistant_error is not None:
            state = STATE_ERROR
            error = _safe_error(assistant_error)
        else:
            state = STATE_WORKING
    else:
        if assistant_is_current and not idle_is_terminal:
            state = STATE_ERROR
            error = SAFE_NATIVE_FAILURE
        elif session_outcome is None:
            if agent_id == AGENT_ID and _tokens_are_zero(session_data.get("tokens")):
                state = STATE_IDLE
            elif idle_outcome in ("succeeded", "interrupted"):
                state = STATE_IDLE
            elif idle_outcome == "failed":
                state = STATE_ERROR
                error = _safe_error(idle_error)
            elif agent_id != AGENT_ID:
                # A long-lived primary session has no completed turn yet and
                # legitimately carries token usage; it is idle, not failed.
                state = STATE_IDLE
            else:
                raise ValidationError("inconsistent session outcome")
        elif session_failed:
            state = STATE_ERROR
            error = _safe_error(idle_error if idle_error is not None else assistant_error)
        else:
            state = STATE_IDLE

    return {
        "state": state,
        "cursor": cursor,
        "retry_at": retry_at,
        "error": error,
        "metadata": metadata,
    }
