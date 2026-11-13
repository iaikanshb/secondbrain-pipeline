import base64
import itertools
import json
import os
import re
import time
from typing import Any

import json_repair
import requests

import config
import request_ledger

_KEY_RE = re.compile(r"key=[^&\s\"']+")


_keys = None
_key_cycle = itertools.count()  # placeholder shape; replaced lazily in _get_keys
_sticky_key_idx = 0
_vertex_token_cache: dict[str, Any] = {"token": None, "expires_at": 0.0}

COOLDOWN_FILE = os.path.join(os.path.dirname(__file__), "key_cooldowns.json")


def _is_vertex_key(key: str) -> bool:
    return key == getattr(config, "VERTEX_SENTINEL", "vertex:adc")


def _vertex_model_name(model: str) -> str:
    mapping = getattr(config, "VERTEX_MODEL_MAP", {})
    return mapping.get(model, model)


def _vertex_endpoint(model: str, action: str = "generateContent") -> str:
    project = getattr(config, "VERTEX_PROJECT", "project-5eec3106-c490-4fa0-98f")
    location = getattr(config, "VERTEX_LOCATION", "global")
    vmodel = _vertex_model_name(model)
    host = (
        "aiplatform.googleapis.com"
        if location == "global"
        else f"{location}-aiplatform.googleapis.com"
    )
    return (
        f"https://{host}/v1/projects/{project}/locations/{location}"
        f"/publishers/google/models/{vmodel}:{action}"
    )


def get_vertex_access_token(timeout: int = 15) -> str:
    """Return a cached or freshly refreshed Google OAuth2 access token from ADC."""
    now = time.time()
    cached = _vertex_token_cache.get("token")
    if isinstance(cached, str) and cached and now < _vertex_token_cache.get("expires_at", 0.0):
        return cached
    adc_path = getattr(
        config,
        "VERTEX_ADC_PATH",
        os.path.expanduser("~/.config/gcloud/application_default_credentials.json"),
    )
    try:
        with open(adc_path, encoding="utf-8") as fh:
            cred = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot read Vertex ADC file: {type(exc).__name__}") from exc
    try:
        resp = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": cred["client_id"],
                "client_secret": cred["client_secret"],
                "refresh_token": cred["refresh_token"],
                "grant_type": "refresh_token",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Vertex OAuth token network error: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise RuntimeError(f"Vertex OAuth token refresh failed: HTTP {resp.status_code}")
    data = resp.json()
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("Vertex OAuth token refresh returned no access_token")
    expires_in = float(data.get("expires_in", 3600))
    _vertex_token_cache["token"] = token
    _vertex_token_cache["expires_at"] = now + max(60.0, expires_in - 120.0)
    return token


def _vertex_payload(payload: dict) -> dict:
    """Adapt a standard Gemini payload for Vertex AI:
    - Ensure role='user' on contents entries (Vertex requires explicit role)
    - Set thinkingBudget=0 inside generationConfig to prevent 10x hidden
      thinking-token charges on Flash 3.x models while preserving output quality.
    """
    import copy
    out = copy.deepcopy(payload)
    for item in out.get("contents") or []:
        if isinstance(item, dict) and "role" not in item:
            item["role"] = "user"
    gen = out.setdefault("generationConfig", {})
    if isinstance(gen, dict) and "thinkingConfig" not in gen:
        gen["thinkingConfig"] = {"thinkingBudget": 0}
    return out


def _get_keys() -> list[str]:
    global _keys, _key_cycle, _sticky_key_idx
    if _keys is None:
        _keys = config.load_gemini_keys(include_vertex=True)
        _key_cycle = itertools.cycle(range(len(_keys)))
        _sticky_key_idx = 0
    return _keys


def _models() -> list[str]:
    # Confirmed live: free-tier quota is tracked per (key, model), not just
    # per key -- a key fully exhausted on one model tag returned 200
    # immediately on another. Trying the fallbacks before giving up uses
    # the whole key x model quota matrix instead of stalling the moment
    # the primary model's bucket empties, which happened live within the
    # same session the primary model was first switched to.
    return [config.GEMINI_MODEL] + list(getattr(config, "GEMINI_MODEL_FALLBACKS", []))


def _load_cooldowns() -> dict:
    # Each systemd timer tick is a fresh process -- without this, rotation
    # state (and knowledge of which keys are already exhausted) resets every
    # 2 minutes, so a run can waste its first request on a key another run
    # just found dead seconds ago. Keyed by key prefix, not the full key,
    # so this file never holds a complete credential.
    if not os.path.exists(COOLDOWN_FILE):
        return {}
    try:
        with open(COOLDOWN_FILE) as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_cooldowns(cooldowns: dict) -> None:
    try:
        with open(COOLDOWN_FILE, "w") as f:
            json.dump(cooldowns, f)
    except OSError:
        pass


def _key_id(key: str, model: str) -> str:
    return f"{key[:12]}:{model}"


def _mark_cooldown(key: str, model: str, seconds: float) -> None:
    cooldowns = _load_cooldowns()
    cooldowns[_key_id(key, model)] = time.time() + seconds
    _save_cooldowns(cooldowns)


def _is_cooling_down(key: str, model: str) -> bool:
    cooldowns = _load_cooldowns()
    until = cooldowns.get(_key_id(key, model))
    return until is not None and time.time() < until


# The model-level 503 circuit breaker.  503 is CAPACITY, not quota: every
# key hits the same overloaded model, so per-key cooldowns and rotation are
# structurally blind to it (confirmed live 2026-11-03: 45 consecutive 503s
# across all six keys over 14 minutes while Vertex sat healthy and unused
# behind free-first selection).  After _BREAKER_THRESHOLD consecutive
# free-lane 503s for one model tag, the breaker opens for this process:
# selection jumps straight to Vertex, an in-flight call stops retrying the
# dead lane, and with no Vertex configured the call fails fast instead of
# grinding its attempt budget.  Expiry is the half-open probe -- the next
# real call tests the lane, and a re-open doubles the window up to the
# cap.  Any free-lane 200 resets the streak.  Deliberately IN-MEMORY: a
# shared-file breaker would let a test run or one-off script write global
# "lane down" state that silently reroutes every future process (the
# __model__ pollution incident of 2026-11-03).
_BREAKER_THRESHOLD = 4
_BREAKER_BASE_S = 120.0
_BREAKER_CAP_S = 900.0
_model_breaker_state: dict[str, dict] = {}


def _model_breaker_open(model: str) -> bool:
    state = _model_breaker_state.get(model)
    return bool(state and time.time() < state.get("open_until", 0.0))


def _note_free_503(model: str) -> None:
    state = _model_breaker_state.setdefault(
        model, {"streak": 0, "last_delay": 0.0})
    state["streak"] += 1
    if state["streak"] < _BREAKER_THRESHOLD:
        return
    delay = min(_BREAKER_CAP_S,
                max(_BREAKER_BASE_S, state["last_delay"] * 2))
    _model_breaker_state[model] = {"streak": 0, "last_delay": delay,
                                   "open_until": time.time() + delay}


def _clear_free_503(model: str) -> None:
    _model_breaker_state.pop(model, None)


def _retry_delay(resp: requests.Response, attempt: int) -> float:
    # 429 responses carry a structured RetryInfo with the actual quota-reset
    # delay -- honor it instead of guessing. Seen live: free-tier flash
    # models are capped at 20 req within a window that ran well past 60s
    # under real usage -- a burst of filing calls (split, then one
    # expansion call per terse note) hits this in real usage, not just
    # hypothetically.
    try:
        for detail in resp.json()["error"].get("details", []):
            if detail.get("@type", "").endswith("RetryInfo"):
                delay_str = detail["retryDelay"]  # e.g. "2.83s"
                return float(delay_str.rstrip("s")) + 1
    except (ValueError, KeyError, TypeError):
        pass
    return 5 * (attempt + 1)


def _try_model(model: str, keys: list[str], payload: dict, timeout: int,
                url_template: str = config.GEMINI_URL,
                validate=None, role: str = "") -> tuple[dict | None, str | None]:
    """Returns (response_json, None) on success, (None, last_error) if every
    key is exhausted/failing for this model -- caller moves on to the next
    model rather than sleep-retrying a model already confirmed dead.

    url_template lets a caller point this same rotation/retry machinery
    (cooldowns, 429/401/403/503 handling) at a different Gemini API
    surface -- e.g. embedContent instead of generateContent -- without
    duplicating any of the failure-handling logic below, which exists
    entirely because of bugs confirmed live on the generateContent path
    and would be exactly as likely to recur on any other endpoint.

    validate: optional callable checked against every 200 body -- returns
    None when the body is actually usable, or a short reason string when
    it isn't. Gemini can return HTTP 200 with NO usable content
    (prompt blocked, SAFETY/RECITATION truncation, or a bare
    finishReason=STOP with zero parts -- all confirmed live). Those are
    model behavior, not key failures, so they retry within the model with
    the same bounded backoff as a 503 and then fall through to the next
    fallback model; before validate existed they raised straight out of
    text_call(), never trying another key or model, and a file that
    reliably triggered them retried forever on the old ingest timer."""
    global _sticky_key_idx
    # +1 over the old budget: the 503 breaker may jump this same call to
    # Vertex after the free-lane attempts, and that attempt needs a slot
    max_attempts = len(keys) + 3
    last_err = None
    keys_tried = 0

    # Sticky free-first selection: prefer the first non-cooling free key
    # (or stay on the sticky index if it is a healthy free key) so prompt
    # prefix caches are preserved instead of thrashing across keys on every
    # request. Vertex ADC (at the end of `keys`) is selected when all free
    # keys are cooling down for this model OR the model breaker is open
    # (repeated 503s: the whole free lane for this tag is down).
    breaker_open = _model_breaker_open(model)
    key_idx = _sticky_key_idx if 0 <= _sticky_key_idx < len(keys) else 0
    if breaker_open or _is_cooling_down(keys[key_idx], model) or _is_vertex_key(keys[key_idx]):
        vertex_idx = next((i for i, k in enumerate(keys)
                           if _is_vertex_key(k)), None)
        if breaker_open:
            if vertex_idx is None:
                # fail fast instead of grinding retries into a lane that
                # just proved itself down with no fallback available
                return None, (f"{model}: circuit breaker open "
                              "(repeated 503s) and no Vertex fallback "
                              "configured")
            key_idx = vertex_idx
        else:
            for idx, candidate_key in enumerate(keys):
                if not _is_cooling_down(candidate_key, model):
                    key_idx = idx
                    break
    _sticky_key_idx = key_idx

    for attempt in range(max_attempts):
        current_key = keys[key_idx]
        is_vertex = _is_vertex_key(current_key)
        # Budget gate BEFORE the request: the ordinary route fails closed
        # when the accumulated failed/held attempts exceed the authorized
        # ceiling.  An attempt whose outcome is unknown stays held and
        # keeps counting -- it is never treated as free.
        request_ledger.enforce()
        if is_vertex:
            request_ledger.enforce_vertex_budget(
                reserved_usd=0.005,
                cap_usd=getattr(config, "VERTEX_SPEND_CAP_USD", 15.0),
            )
            url = _vertex_endpoint(model, "generateContent")
            req_payload = _vertex_payload(payload)
            effective_model = _vertex_model_name(model)
            provider_name = "vertex"
        else:
            url = url_template.format(model=model, key=current_key)
            req_payload = payload
            effective_model = model
            provider_name = "gemini"

        # Accounting happens AT the HTTP boundary: the attempt is recorded
        # before the request leaves, so a failed (or lost) request still
        # consumes the budget.  The ledger never sees the key or the
        # payload -- only a key id, the model, the role and the status.
        attempt_id = request_ledger.begin_attempt(
            provider=provider_name, model=effective_model,
            key_id=_key_id(current_key, model), role=role,
            reserved_usd=0.005 if is_vertex else 0.0)
        try:
            if is_vertex:
                token = get_vertex_access_token()
                resp = requests.post(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json=req_payload,
                    timeout=timeout,
                )
            else:
                resp = requests.post(url, json=req_payload, timeout=timeout)
        except Exception as e:
            # Connection-level failure (DNS blip, read timeout) -- no HTTP
            # response exists to inspect, unlike 429/503 below, but both
            # of these have been hit live in the same session, not
            # hypothetically. Same bounded backoff as the 503 path.
            last_err = str(e)
            request_ledger.settle_attempt(attempt_id, outcome="failed",
                                          error=last_err)
            if attempt < max_attempts - 1:
                time.sleep(5 * (attempt + 1))
                continue
            return None, last_err

        if resp.status_code == 200:
            body = resp.json()
            problem = validate(body) if validate else None
            usage_meta = body.get("usageMetadata") if isinstance(body, dict) else {}
            if not isinstance(usage_meta, dict):
                usage_meta = {}
            pt = int(usage_meta.get("promptTokenCount") or 0)
            ct = int(usage_meta.get("candidatesTokenCount") or 0) + int(
                usage_meta.get("thoughtsTokenCount") or 0
            )
            cost_val = (
                request_ledger.compute_vertex_cost(pt, ct) if is_vertex else None
            )
            if problem is None:
                _sticky_key_idx = key_idx
                if not is_vertex:
                    _clear_free_503(model)
                request_ledger.settle_attempt(
                    attempt_id, outcome="ok", status=resp.status_code,
                    prompt_tokens=pt, completion_tokens=ct, cost_usd=cost_val)
                return body, None
            # A 200 with unusable content is model behavior (recitation/
            # safety truncation, a blocked or empty generation), not a key
            # failure -- same treatment as a 503: bounded retry within this
            # model, then fall through so the caller can try a different
            # model. No cooldown: the key did exactly what it was asked.
            last_err = f"{model}: 200 with unusable content ({problem})"
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=resp.status_code,
                error=last_err, prompt_tokens=pt, completion_tokens=ct,
                cost_usd=cost_val)
            if attempt < max_attempts - 1:
                time.sleep(_retry_delay(resp, attempt))
                continue
            return None, last_err

        if resp.status_code in (429, 401, 403):
            # 401/403 means this key is invalid/revoked (for this model or
            # entirely) -- not a transient quota issue, so there's no
            # RetryInfo to honor, but the fix is the same as 429: it's a
            # per-key problem, not a per-call one, so rotate to the next
            # key instead of hard-failing the whole request on one dead
            # key. Confirmed live: 32 straight 401s in one session that
            # should have rotated past a bad key and didn't.
            if is_vertex and resp.status_code == 401:
                _vertex_token_cache["token"] = None
                _vertex_token_cache["expires_at"] = 0.0
            _mark_cooldown(
                current_key, model,
                _retry_delay(resp, attempt) if resp.status_code == 429 else 300,
            )
            last_err = resp.text
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=resp.status_code,
                error=last_err, cost_usd=0.0 if is_vertex else None)
            if keys_tried < len(keys) - 1:
                key_idx = (key_idx + 1) % len(keys)
                _sticky_key_idx = key_idx
                keys_tried += 1
                continue
            # every key exhausted/invalid for this model -- stop burning
            # attempts on it and let the caller try the next model.
            return None, last_err

        if resp.status_code == 503:
            last_err = resp.text
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=resp.status_code,
                error=last_err, cost_usd=0.0 if is_vertex else None)
            if not is_vertex:
                _note_free_503(model)
                if _model_breaker_open(model):
                    vertex_idx = next((i for i, k in enumerate(keys)
                                       if _is_vertex_key(k)), None)
                    if vertex_idx is None:
                        # the lane just proved itself down; this call's
                        # remaining free-key attempts would all 503 too
                        return None, (f"{model}: circuit breaker open "
                                      "(repeated 503s) and no Vertex "
                                      "fallback configured")
                    key_idx = vertex_idx
                    _sticky_key_idx = key_idx
                    continue  # the same call finishes on Vertex
            if attempt < max_attempts - 1:
                time.sleep(_retry_delay(resp, attempt))
                continue
            # Retries within this model exhausted -- a different model may
            # not be under the same load. Confirmed live this matters: a
            # 503 that outlasted every retry used to hard-raise here
            # instead of ever giving the fallback models a chance.
            return None, last_err

        request_ledger.settle_attempt(attempt_id, outcome="failed",
                                      status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
        raise RuntimeError(f"Gemini call failed: HTTP {resp.status_code}: {resp.text[:500]}")

    return None, last_err


def _post(payload: dict, timeout: int = 90, models: list[str] | None = None,
           url_template: str = config.GEMINI_URL,
           validate=None, role: str = "") -> dict:
    keys = _get_keys()
    last_err = None
    for model in (models if models is not None else _models()):
        result, err = _try_model(model, keys, payload, timeout,
                                 url_template=url_template, validate=validate,
                                 role=role)
        if result is not None:
            return result
        last_err = err
    raise RuntimeError(f"Gemini call failed on every model/key: {last_err[:500] if last_err else 'unknown'}")


def _require_text(response: dict) -> "str | None":
    """validate callback for generateContent responses: HTTP 200 alone is
    not success -- Gemini can return a bare finishReason=STOP with no
    parts at all (confirmed live on a Lecture 4 deck that then retried
    every timer tick indefinitely). Naming _text_of's failure conditions
    here keeps them in one place: the rotation now refuses to accept a
    body that text_call would only reject after the fact."""
    candidates = response.get("candidates") or []
    if not candidates:
        return f"no candidates (promptFeedback={response.get('promptFeedback')})"
    if not candidates[0].get("content", {}).get("parts"):
        return f"no content (finishReason={candidates[0].get('finishReason')})"
    return None


def _text_of(response: dict) -> str:
    # Gemini can return 200 with no usable text (prompt blocked before
    # generation, or a candidate that hit SAFETY/RECITATION/MAX_TOKENS with
    # nothing generated) -- confirmed live as a bare `KeyError: 'parts'`
    # that gave no clue what actually happened. Surface the reason instead.
    # (The rotation itself now validates the same conditions via
    # _require_text, so a response reaching here is normally already
    # guaranteed usable -- this stays as the backstop for direct callers
    # and for any provider-side surprise.)
    candidates = response.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates (promptFeedback={response.get('promptFeedback')})")
    candidate = candidates[0]
    parts = candidate.get("content", {}).get("parts")
    if not parts:
        raise RuntimeError(f"Gemini returned no content (finishReason={candidate.get('finishReason')})")
    return parts[0]["text"]


def text_call(prompt: str, json_mode: bool = False,
              timeout: int | None = None) -> str:
    # Creation/filing -- provider is a one-line toggle in providers.py
    # (ROLES["creation"]); default Gemini with z.ai fallback.
    import providers
    return providers.text(prompt, json_mode=json_mode, timeout=timeout)


def vision_call(prompt: str, image_bytes: bytes, mime_type: str = "image/png") -> str:
    b64 = base64.b64encode(image_bytes).decode()
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": mime_type, "data": b64}},
            ]
        }]
    }
    return _text_of(_post(payload, validate=_require_text, role="vision"))


def _extract_json_block(text: str) -> str:
    """The Ollama cloud glm-5.3-flash endpoint ignores format:"json" and
    emits reasoning prose before (and around) the JSON. Extract the LARGEST
    balanced top-level {...} or [...] structure -- the answer is always the
    biggest JSON structure in the output; analysis debris produces only
    small fragments, and nested fragments (e.g. a tags array inside the
    answer) are contained within the answer block and lose to it."""
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        return text

    def balanced_from(start: int, opener: str, closer: str) -> "int | None":
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = not in_str
            elif not in_str:
                if ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        return i + 1
        return None

    # collect maximal blocks: scan for each opener, skip past each block's
    # end so nested structures never shadow their parent
    blocks = []
    pos = 0
    while pos < len(text):
        b = text.find("{", pos)
        a = text.find("[", pos)
        if b == -1 and a == -1:
            break
        start = min(x for x in (b, a) if x != -1)
        opener, closer = ("{", "}") if start == b else ("[", "]")
        end = balanced_from(start, opener, closer)
        if end is None:
            pos = start + 1
            continue
        blocks.append(text[start:end])
        pos = end
    if not blocks:
        return text
    return max(blocks, key=len)


_JSON_DEBRIS_RE = re.compile(
    r'",\s*"(?:title|body|course|tags|needs_expansion|expansion_query|pages)"\s*:')


def _string_leaves(obj: Any) -> list[str]:
    """All string values anywhere in a parsed JSON structure."""
    out: list[str] = []
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, str):
            out.append(cur)
        elif isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return out


def json_call(prompt: str, timeout: int | None = None) -> Any:
    """Returns whatever JSON structure the prompt asked for -- callers
    expect arrays as often as objects (filing/flashcards prompts request
    JSON arrays), so no dict coercion here.

    Strict json.loads first: a strict parse is trusted as-is. LLM-generated
    JSON containing LaTeX routinely ships single backslashes (\text,
    \begin{cases}, ...) where JSON needs \\ -- seen live, not
    hypothetical -- so on strict-parse failure the call is retried once (a
    fresh sample often parses), and json_repair is the last resort. The
    repair is then checked for serialization debris before being trusted:
    json_repair never raises, and on structurally broken output it
    silently glues raw JSON into string values (observed live: a filing
    response salvaged into one note whose body contained the remaining
    notes' JSON verbatim -- five notes lost inside one note file). Debris
    raises instead: fail loud, the doc stays queued for retry."""
    block: str | None = None
    last_err: ValueError | None = None
    for _ in range(2):
        raw = text_call(prompt, json_mode=True, timeout=timeout)
        block = _extract_json_block(raw)
        try:
            return json.loads(block)
        except ValueError as e:
            last_err = e
    assert block is not None  # the loop always runs at least once
    repaired = json_repair.loads(block)
    if any(_JSON_DEBRIS_RE.search(s) for s in _string_leaves(repaired)):
        raise ValueError(
            f"JSON response unparseable even after repair "
            f"(serialization debris in string values): {last_err}") from last_err
    return repaired


# -- opt-in single-HTTP native detailed transport (for a LATER guard) -------
#
# NOT wired into any router, policy or production caller.  This primitive
# ALONE is not budget enforcement: a future RequestGuard owns reservations,
# rotation and settlement and must verify the payload it sends through
# pre_send.  It performs exactly ONE HTTP attempt: no model fallback, no
# key rotation, no retry and no sleep live here.

_NATIVE_MODEL_RE = re.compile(r"gemini-[a-z0-9.-]+")

_NATIVE_CATEGORIES = ("service unavailable", "temporarily unavailable",
                      "overloaded", "high demand", "quota", "rate limit",
                      "permission denied", "invalid api key", "api key not valid",
                      "bad gateway", "gateway timeout", "internal error")


def _native_diagnostics(resp_text: str, api_key: str) -> dict:
    """Sanitized error categories; never echoes the raw body, URL or key."""
    normalized = (resp_text.replace(api_key, "[redacted]") if api_key
                  else resp_text).casefold()
    categories = [phrase for phrase in _NATIVE_CATEGORIES
                  if phrase in normalized]
    preview = "; ".join(categories) or "[untrusted response text omitted]"
    return {"body_preview": preview[:400],
            "body_omitted": True,
            "body_bytes_total": len(resp_text.encode("utf-8",
                                                     errors="replace"))}


def _native_retry_after(resp, body, now: float | None = None) -> float | None:
    """Retry-After header (seconds or HTTP-date) or RetryInfo retryDelay,
    as seconds; never a sleep, never a URL."""
    import math
    from email.utils import parsedate_to_datetime
    delays = []
    headers = getattr(resp, "headers", None)
    ra: str | None = None
    if headers is not None:
        getter = getattr(headers, "get", None)
        if callable(getter):
            value = getter("Retry-After")
            if isinstance(value, str):
                ra = value
    if ra is not None:
        try:
            delay = float(ra)
        except (ValueError, TypeError):
            try:
                delay = parsedate_to_datetime(ra).timestamp() - (
                    time.time() if now is None else now)
            except (ValueError, TypeError, OverflowError):
                delay = -1
        if math.isfinite(delay) and delay >= 0:
            delays.append(delay)
    if isinstance(body, dict):
        for value in re.findall(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"',
                                json.dumps(body)):
            try:
                delay = float(value)
            except ValueError:
                continue
            if math.isfinite(delay):
                delays.append(delay)
    return max(delays) if delays else None


def _native_usage(body: dict) -> tuple[dict | None, str, dict | None]:
    """Validate native usageMetadata.  Returns (usage, usage_status,
    usage_reported).  Booleans are NOT integers; a missing/inconsistent or
    malformed usage must never become a zero-cost success."""
    reported = body.get("usageMetadata")
    usage_reported = reported if isinstance(reported, dict) else None
    if not isinstance(reported, dict):
        return None, "missing", None
    if any(key not in reported for key in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")):
        return None, "missing", usage_reported
    fields = {"prompt_tokens": "promptTokenCount",
              "thoughts_tokens": "thoughtsTokenCount",
              "candidates_tokens": "candidatesTokenCount",
              "tool_use_tokens": "toolUsePromptTokenCount",
              "total_tokens": "totalTokenCount"}
    usage: dict[str, int] = {}
    for name, key in fields.items():
        value = reported.get(key, 0)
        if type(value) is not int or value < 0:
            return None, "invalid", usage_reported
        usage[name] = value
    completion = usage["candidates_tokens"] + usage["thoughts_tokens"]
    if completion <= 0 or usage["prompt_tokens"] <= 0:
        return usage, "invalid", usage_reported
    if usage["total_tokens"] != (usage["prompt_tokens"]
                                 + usage["tool_use_tokens"] + completion):
        return usage, "invalid", usage_reported
    usage["completion_tokens"] = completion
    # tool use was never requested: a nonzero tool count stays ambiguous
    status = "ambiguous" if usage["tool_use_tokens"] > 0 else "ok"
    return usage, status, usage_reported


def native_chat_detailed(*, model: str, api_key: str, prompt: str,
                         max_tokens: int,
                         images: "list[tuple[str, str]] | None",
                         pre_send, timeout: "int | tuple[int, int]" = 120
                         ) -> dict:
    """ONE opt-in native generateContent HTTP attempt, no retry/fallback.

    The later RequestGuard owns reservations, rotation and settlement;
    this primitive alone is NOT budget enforcement and must not be used by
    production until that guard is wired and accepted.

    Args (all explicit; no env defaults): model (gemini-*), api_key,
    prompt, positive int max_tokens (bool rejected), images (list of
    (mime_type, base64) pairs, may be empty), mandatory callable
    pre_send(payload, endpoint) invoked with the EXACT outgoing body and
    endpoint immediately before the single requests.post -- if it raises,
    no HTTP happens.  Redirects are forbidden.

    Returns a sanitized detailed dict (exact shape):
      status_code: int
      ok: bool -- True ONLY for HTTP 200 + parsed body + a candidate whose
        finishReason is STOP with non-empty visible text + usage_status
        ok; a bare 200 is never accepted by itself
      status: "stop"|"truncated"|"refused"|"malformed"|"error"
      finish_reason: raw finishReason string or None
      text: str|None -- ONLY non-thought text parts concatenated
      retry_after: float|None seconds (Retry-After header seconds/date or
        Google RetryInfo retryDelay); never a sleep
      usage: validated counter dict or None; usage_status:
        "ok"|"ambiguous"|"invalid"|"missing" (bools are not ints; total
        must equal prompt+tool+thoughts+candidates; a nonzero tool count
        stays ambiguous because tool use was never requested)
      usage_reported: the raw usageMetadata dict, preserved untrusted for
        future overage/unknown handling
      json: parsed body dict for HTTP 200, else None
      diagnostics: sanitized categories on errors/non-JSON only; never
        echoes server bodies, headers, credential URLs or the API key.

    Network failures raise a sanitized requests.RequestException (no URL,
    no key); parse failures come back as status "malformed" with ok False.
    """
    if not isinstance(model, str) or not _NATIVE_MODEL_RE.fullmatch(model):
        raise ValueError("explicit gemini model required")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("explicit api key required")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("explicit prompt required")
    if type(max_tokens) is not int or max_tokens <= 0:
        raise ValueError("positive int max_tokens required")
    if not callable(pre_send):
        raise ValueError("mandatory callable pre_send required")
    if images is None:
        images = []
    if not isinstance(images, (list, tuple)):
        raise ValueError("images must be a list of (mime_type, base64) pairs")
    for pair in images:
        if (not isinstance(pair, tuple) or len(pair) != 2
                or not all(isinstance(x, str) and x for x in pair)):
            raise ValueError("images must be (mime_type, base64) string pairs")

    payload = {
        "contents": [{"role": "user", "parts":
            [{"text": prompt}]
            + [{"inline_data": {"mime_type": m, "data": b}}
               for m, b in images]}],
        "generationConfig": {"temperature": 0.1,
                             "maxOutputTokens": max_tokens,
                             "candidateCount": 1},
    }
    endpoint = config.GEMINI_URL.format(model=model, key=api_key)
    pre_send(payload, endpoint)  # raise here = nothing is sent
    is_vertex = _is_vertex_key(api_key)
    try:
        if is_vertex:
            request_ledger.enforce_vertex_budget(
                reserved_usd=0.005,
                cap_usd=getattr(config, "VERTEX_SPEND_CAP_USD", 15.0),
            )
            token = get_vertex_access_token()
            v_url = _vertex_endpoint(model, "generateContent")
            v_payload = _vertex_payload(payload)
            v_attempt_id = request_ledger.begin_attempt(
                provider="vertex",
                model=_vertex_model_name(model),
                key_id=_key_id(api_key, model),
                role="guarded_native",
                reserved_usd=0.005,
            )
            try:
                resp = requests.post(
                    v_url,
                    headers={"Authorization": f"Bearer {token}"},
                    json=v_payload,
                    timeout=timeout,
                    allow_redirects=False,
                )
            except Exception as exc:
                request_ledger.settle_attempt(
                    v_attempt_id, outcome="failed", error=type(exc).__name__
                )
                raise
        else:
            v_attempt_id = None
            resp = requests.post(endpoint, json=payload, timeout=timeout,
                                 allow_redirects=False)
    except requests.RequestException as exc:
        # the endpoint embeds the key: never re-echo it
        raise requests.RequestException(
            f"native generateContent failed: {type(exc).__name__}") from None

    try:
        body = resp.json()
    except ValueError:
        body = None
    if is_vertex and v_attempt_id is not None:
        if resp.status_code == 200 and isinstance(body, dict):
            u_meta = body.get("usageMetadata")
            if not isinstance(u_meta, dict):
                u_meta = {}
            pt = int(u_meta.get("promptTokenCount") or 0)
            ct = int(u_meta.get("candidatesTokenCount") or 0) + int(
                u_meta.get("thoughtsTokenCount") or 0
            )
            request_ledger.settle_attempt(
                v_attempt_id,
                outcome="ok",
                status=200,
                prompt_tokens=pt,
                completion_tokens=ct,
                cost_usd=request_ledger.compute_vertex_cost(pt, ct),
            )
        else:
            if resp.status_code == 401:
                _vertex_token_cache["token"] = None
                _vertex_token_cache["expires_at"] = 0.0
            request_ledger.settle_attempt(
                v_attempt_id,
                outcome="failed",
                status=resp.status_code,
                cost_usd=0.0,
            )
    retry_after = _native_retry_after(resp, body)

    status = "malformed" if resp.status_code == 200 else "error"
    finish_reason = None
    text = None
    usage = None
    usage_status = "missing"
    usage_reported = None
    if resp.status_code == 200 and isinstance(body, dict):
        status = "malformed"  # a parsed 200 without a valid completion
        candidates = body.get("candidates")
        feedback = body.get("promptFeedback") or {}
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            status = "refused"
        candidates = candidates if isinstance(candidates, list) else []
        if len(candidates) == 1 and isinstance(candidates[0], dict):
            first = candidates[0]
            finish_reason = first.get("finishReason")
            raw_finish = (finish_reason if isinstance(finish_reason, str)
                          else "")
            content = first.get("content")
            parts = content.get("parts") if isinstance(content, dict) else None
            parts = parts if isinstance(parts, list) else []
            texts = [part["text"] for part in parts
                     if isinstance(part, dict)
                     and isinstance(part.get("text"), str)
                     and part.get("thought", False) is False]
            visible = "".join(texts)
            if raw_finish == "STOP" and visible.strip():
                status = "stop"
                text = visible
            elif raw_finish == "MAX_TOKENS":
                status = "truncated"
            elif raw_finish in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT",
                                "BLOCKLIST", "SPII"):
                status = "refused"
            else:
                status = "malformed"
        usage, usage_status, usage_reported = _native_usage(body)
    elif isinstance(body, dict):
        # a verified error response may still carry candidates/usage:
        # normalize the error without dropping them into false non-generation
        usage, usage_status, usage_reported = _native_usage(body)
        candidates = body.get("candidates")
        if isinstance(candidates, list) and candidates:
            status = "error_with_candidates"
        error = body.get("error")
        code = error.get("status") if isinstance(error, dict) else None
        if code in ("UNAUTHENTICATED", "PERMISSION_DENIED", "FORBIDDEN"):
            status = "auth_error"
        elif resp.status_code == 429 or code == "RESOURCE_EXHAUSTED":
            status = "rate_limited"

    ok = bool(resp.status_code == 200 and status == "stop"
              and usage_status == "ok")
    no_generation = False
    if resp.status_code in (401, 403, 429) and isinstance(body, dict):
        reported = body.get("usageMetadata")
        zero_usage = "usageMetadata" not in body or (
            isinstance(reported, dict) and reported.get("totalTokenCount") == 0
            and type(reported.get("totalTokenCount")) is int
            and all(type(reported.get(field, 0)) is int and reported.get(field, 0) == 0
                    for field in ("promptTokenCount", "candidatesTokenCount",
                                  "thoughtsTokenCount", "toolUsePromptTokenCount")))
        no_generation = bool(isinstance(body.get("error"), dict) and body["error"]
                             and ("candidates" not in body or body["candidates"] == [])
                             and zero_usage)
    result: dict[str, Any] = {
        "no_generation_verified": no_generation,
        "status_code": resp.status_code,
        "ok": ok,
        "status": status,
        "finish_reason": finish_reason,
        "text": text,
        "retry_after": retry_after,
        "usage": usage,
        "usage_status": usage_status,
        "usage_reported": usage_reported,
        "json": body if (resp.status_code == 200 and isinstance(body, dict))
        else None,
    }
    if resp.status_code != 200 or not isinstance(body, dict):
        try:
            raw = resp.text
            if not isinstance(raw, str):
                raw = ""
        except Exception:  # noqa: BLE001
            raw = ""
        result["diagnostics"] = _native_diagnostics(raw, api_key)
    return result


# --- native Vertex lane (the ordinary route's failure ceiling self-
# perpetuates: every refusal refills the rolling hour, so it can never
# drain while callers keep trying -- 2026-11-08).  The native transport
# speaks Vertex directly; it has no ledger accounting of its own, so this
# helper keeps an honest local spend record and a soft ceiling.

_NATIVE_SPEND_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "logs",
    "vertex-native-spend.jsonl")
_NATIVE_SPEND_CAP_USD = float(
    os.environ.get("VERTEX_NATIVE_SPEND_CAP_USD", "140"))


def _native_spend(path: str | None = None) -> float:
    """Cumulative native-lane Vertex spend (local record)."""
    target = path or _NATIVE_SPEND_FILE
    total = 0.0
    try:
        with open(target, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    total += float(json.loads(line).get("cost_usd") or 0.0)
                except ValueError:
                    continue
    except OSError:
        pass
    return total


def native_text_call(prompt: str, *, model: str = "gemini-3.8-flash",
                      api_key: str = "vertex:adc", max_tokens: int = 8192,
                      timeout: int = 300,
                      retry_truncated: bool = True) -> str:
    """One native Vertex text call (no retry ladder, no fallback).

    A 200 whose candidate stopped at the output ceiling is retried ONCE
    with double the budget (capped at 65536): a whole-course structuring
    ask legitimately outgrows the default, and the truncated body is
    unusable JSON anyway.
    """
    result = native_chat_detailed(
        model=model, api_key=api_key, prompt=prompt, max_tokens=max_tokens,
        images=None, pre_send=lambda payload, endpoint: None,
        timeout=timeout)
    if (retry_truncated and result.get("status") == "truncated"
            and max_tokens < 65536):
        # a whole-course structuring ask can outgrow the default budget;
        # the truncated body is unusable JSON, so retry once with more room
        return native_text_call(
            prompt, model=model, api_key=api_key,
            max_tokens=min(65536, max_tokens * 2), timeout=timeout,
            retry_truncated=False)
    if result.get("status_code") != 200 or not result.get("text"):
        raise RuntimeError(
            f"native vertex failed: HTTP {result.get('status_code')} "
            f"{str(result.get('status'))[:80]}")
    usage = result.get("usage") or {}
    try:
        import request_ledger as _rl
        cost = _rl.compute_vertex_cost(
            int(usage.get("prompt_tokens") or 0),
            int(usage.get("candidates_token_count")
                or usage.get("completion_tokens") or 0))
    except Exception:  # noqa: BLE001 -- accounting must not break the call
        cost = 0.0
    try:
        os.makedirs(os.path.dirname(_NATIVE_SPEND_FILE), exist_ok=True)
        with open(_NATIVE_SPEND_FILE, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "cost_usd": cost, "model": model,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
            }) + "\n")
    except OSError:
        pass
    if _native_spend() > _NATIVE_SPEND_CAP_USD:
        raise RuntimeError(
            f"native vertex spend cap reached (${_native_spend():.2f} > "
            f"${_NATIVE_SPEND_CAP_USD:.2f})")
    return result["text"]


def native_json_call(prompt: str, **kwargs) -> Any:
    """Native Vertex text call, parsed as JSON (the repo's salvage ladder:
    strict -> fenced block -> json_repair)."""
    import json_repair
    text = native_text_call(prompt, **kwargs)
    try:
        return json.loads(text)
    except ValueError:
        pass
    block = _extract_json_block(text)
    try:
        return json.loads(block)
    except ValueError:
        pass
    try:
        return json_repair.loads(block if isinstance(block, str) else text)
    except Exception:  # noqa: BLE001
        raise RuntimeError("native json call: unparseable response")
