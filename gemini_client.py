import base64
import hashlib
import itertools
import json
import os
import random
import re
import threading
import time
from typing import Any

import json_repair
import requests

import config
import request_ledger

_KEY_RE = re.compile(r"key=[^&\s\"']+")
_DAILY_QUOTA_RE = re.compile(
    r"perday|per_day|daily|generaterequestsperday", re.I
)
_COOLDOWN_LOCK = threading.Lock()
_LAST_KEY_USE: dict[str, float] = {}
_KEY_USE_COUNT: dict[str, int] = {}
_KEY_429_STREAK: dict[str, int] = {}
_LAST_GLOBAL_FREE_USE = 0.0


class ProviderExhaustedError(RuntimeError):
    """Raised when every configured model/key is exhausted, cooling down,
    or blocked by the circuit breaker -- callers should stop cleanly rather
    than grinding through remaining items."""


_keys = None
_key_cycle = itertools.count()
_sticky_key_idx = 0

COOLDOWN_FILE = config.AI_COOLDOWN_FILE


def _get_keys() -> list[str]:
    global _keys, _key_cycle, _sticky_key_idx
    if _keys is None:
        _keys = config.load_gemini_keys()
        _key_cycle = itertools.cycle(range(len(_keys)))
        _sticky_key_idx = 0
    return _keys


def _models() -> list[str]:
    return [config.GEMINI_MODEL] + list(getattr(config, "GEMINI_MODEL_FALLBACKS", []))


def _load_cooldowns() -> dict:
    if not os.path.exists(COOLDOWN_FILE):
        return {}
    try:
        with open(COOLDOWN_FILE, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_cooldowns(cooldowns: dict) -> None:
    try:
        tmp = COOLDOWN_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cooldowns, f, sort_keys=True)
        os.replace(tmp, COOLDOWN_FILE)
    except OSError:
        pass


def _key_id(key: str, model: str) -> str:
    """SHA-256 hashed key identifier — zero raw key characters on disk."""
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"{digest}:{model}"


def _mark_cooldown(key: str, model: str, seconds: float) -> None:
    with _COOLDOWN_LOCK:
        cooldowns = _load_cooldowns()
        cooldowns[_key_id(key, model)] = time.time() + float(seconds)
        _save_cooldowns(cooldowns)


def _cooldown_remaining(key: str, model: str, now: float | None = None) -> float:
    cooldowns = _load_cooldowns()
    until = cooldowns.get(_key_id(key, model))
    if until is None:
        return 0.0
    cur = time.time() if now is None else now
    return max(0.0, float(until) - cur)


def _is_cooling_down(key: str, model: str) -> bool:
    return _cooldown_remaining(key, model) > 0.0


def _pace_free_key(key: str, model: str) -> None:
    """Per-key AND global IP spacing with jitter to avoid burst 429s and
    automated multi-key abuse flagging from one IP."""
    key_gap = float(getattr(config, "AI_FREE_MIN_GAP_S", 0.0) or 0.0)
    if key_gap <= 0:
        return
    global_gap = float(getattr(config, "AI_GLOBAL_MIN_GAP_S", 0.0) or 0.0)
    kid = _key_id(key, model)
    with _COOLDOWN_LOCK:
        global _LAST_GLOBAL_FREE_USE
        now = time.time()
        last_key = _LAST_KEY_USE.get(kid, 0.0)
        key_wait = (last_key + key_gap) - now
        global_wait = ((_LAST_GLOBAL_FREE_USE + global_gap) - now) if global_gap > 0 else 0.0
        jitter = random.uniform(0.05, 0.25) if global_gap > 0 else 0.0
        wait = max(0.0, key_wait, global_wait)
        if wait > 0:
            wait += jitter
        # clamp before recording: an unclamped target lets concurrent callers
        # push _LAST_GLOBAL_FREE_USE arbitrarily far ahead of the wall clock
        clamped_wait = min(wait, max(key_gap, global_gap) + 0.5)
        target = now + clamped_wait
        _LAST_KEY_USE[kid] = target
        _LAST_GLOBAL_FREE_USE = target
        _KEY_USE_COUNT[kid] = _KEY_USE_COUNT.get(kid, 0) + 1
    if clamped_wait > 0:
        time.sleep(clamped_wait)


def _ordered_free_keys(keys: list[str], model: str) -> list[str]:
    """Spread load across non-cooling keys by least-recently-used + session
    count (tie-breaking by original index so 1-shot/first calls stay orderly)."""
    with _COOLDOWN_LOCK:
        ranked = [
            (_KEY_USE_COUNT.get(_key_id(k, model), 0),
             _LAST_KEY_USE.get(_key_id(k, model), 0.0),
             idx,
             k)
            for idx, k in enumerate(keys)
        ]
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in ranked]


def _record_free_success(key: str, model: str) -> None:
    kid = _key_id(key, model)
    with _COOLDOWN_LOCK:
        _KEY_429_STREAK.pop(kid, None)


def _cooldown_for_error(key: str, model: str, status_code: int,
                        resp_text: str = "", retry_after: float | None = None,
                        daily_exhausted: bool = False) -> float:
    """Anti-flagging cooldown schedule:
      - 401/403/402 (revoked, permission denied, prepayment depleted): 24h
        so dead keys are never repeatedly poked.
      - 429 daily exhausted: >= 6h + jitter.
      - 429 transient: RetryInfo + jitter, else exponential backoff by streak.
      - 503: 5m + jitter.
    """
    kid = _key_id(key, model)
    if status_code in (401, 402, 403):
        return 86400.0
    if status_code == 429:
        if daily_exhausted or _is_daily_quota_error(resp_text, retry_after):
            return max(float(retry_after or 0.0), 21600.0) + random.uniform(5.0, 25.0)
        with _COOLDOWN_LOCK:
            streak = _KEY_429_STREAK.get(kid, 0) + 1
            _KEY_429_STREAK[kid] = streak
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            return float(retry_after) + random.uniform(0.5, 2.5)
        return min(1800.0, 60.0 * (2 ** min(streak - 1, 5))) + random.uniform(1.0, 5.0)
    return 300.0 + random.uniform(1.0, 5.0)


def _is_daily_quota_error(resp_text: str, retry_after: float | None) -> bool:
    if isinstance(retry_after, (int, float)) and retry_after > 600.0:
        return True
    return bool(_DAILY_QUOTA_RE.search(resp_text or ""))


def _request_url_and_headers(url_template: str, model: str, key: str) -> tuple[str, dict[str, str]]:
    """Build Gemini endpoint URL using header auth (x-goog-api-key).
    Never embeds the API key in the URL unless a caller passed a legacy {key} template."""
    if "{key}" in url_template:
        # Strip legacy ?key={key} query parameter and move key to header.
        cleaned = re.sub(r"[?&]key=\{key\}", "", url_template)
        url = cleaned.format(model=model)
    else:
        url = url_template.format(model=model)
    return url, {"x-goog-api-key": key}


_BREAKER_THRESHOLD = config.AI_BREAKER_THRESHOLD
_BREAKER_BASE_S = config.AI_BREAKER_BASE_S
_BREAKER_CAP_S = config.AI_BREAKER_CAP_S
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
    try:
        for detail in resp.json()["error"].get("details", []):
            if detail.get("@type", "").endswith("RetryInfo"):
                delay_str = detail["retryDelay"]
                return float(delay_str.rstrip("s")) + 1
    except (ValueError, KeyError, TypeError):
        pass
    return config.AI_RETRY_BASE_S * (attempt + 1)


def _try_model(model: str, keys: list[str], payload: dict, timeout: int,
               url_template: str = config.GEMINI_URL,
               validate=None, role: str = "",
               course: str = "", stage: str = "") -> tuple[dict | None, str | None]:
    global _sticky_key_idx
    max_attempts = len(keys) + 3
    last_err = None
    keys_tried = 0

    if _model_breaker_open(model):
        return None, (f"{model}: circuit breaker open (repeated 503s) "
                      "and the free key rotation is the only lane")
    ordered_keys = _ordered_free_keys(keys, model)
    active_keys = [k for k in ordered_keys if not _is_cooling_down(k, model)]
    if not active_keys:
        return None, f"{model}: every free key is cooling down"
    key_idx = 0

    for attempt in range(max_attempts):
        current_key = active_keys[key_idx % len(active_keys)]
        request_ledger.enforce()
        request_ledger.guard_key_tier(current_key, tier="free")
        _pace_free_key(current_key, model)
        url, headers = _request_url_and_headers(url_template, model, current_key)

        attempt_id = request_ledger.begin_attempt(
            provider="gemini", model=model,
            key_id=_key_id(current_key, model), role=role,
            course=course, stage=stage)
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except Exception as e:
            last_err = _KEY_RE.sub("key=[redacted]", str(e)).replace(current_key, "[redacted]")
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
            cached = int(usage_meta.get("cachedContentTokenCount") or 0)
            thoughts = int(usage_meta.get("thoughtsTokenCount") or 0)
            ct = int(usage_meta.get("candidatesTokenCount") or 0) + thoughts
            if problem is None:
                _sticky_key_idx = (keys.index(current_key)
                                   if current_key in keys else 0)
                _record_free_success(current_key, model)
                _clear_free_503(model)
                request_ledger.settle_attempt(
                    attempt_id, outcome="ok", status=resp.status_code,
                    prompt_tokens=pt, completion_tokens=ct,
                    cached_tokens=cached, thoughts_tokens=thoughts)
                return body, None
            last_err = f"{model}: 200 with unusable content ({problem})"
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=resp.status_code,
                error=last_err, prompt_tokens=pt, completion_tokens=ct,
                cached_tokens=cached, thoughts_tokens=thoughts)
            if attempt < max_attempts - 1:
                time.sleep(_retry_delay(resp, attempt))
                continue
            return None, last_err

        if resp.status_code in (429, 401, 402, 403):
            raw_delay = _retry_delay(resp, attempt) if resp.status_code == 429 else None
            delay = _cooldown_for_error(
                current_key, model, resp.status_code,
                resp_text=resp.text, retry_after=raw_delay)
            _mark_cooldown(current_key, model, delay)
            last_err = resp.text.replace(current_key, "[redacted]")
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=resp.status_code,
                error=last_err)
            if keys_tried < len(active_keys) - 1:
                key_idx = (key_idx + 1) % len(active_keys)
                next_key = active_keys[key_idx]
                _sticky_key_idx = (keys.index(next_key)
                                   if next_key in keys else 0)
                keys_tried += 1
                continue
            return None, last_err

        if resp.status_code == 503:
            last_err = resp.text.replace(current_key, "[redacted]")
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=resp.status_code,
                error=last_err)
            _note_free_503(model)
            if _model_breaker_open(model):
                return None, (f"{model}: circuit breaker open (repeated "
                              "503s) and the free key rotation is the "
                              "only lane")
            if attempt < max_attempts - 1:
                time.sleep(_retry_delay(resp, attempt))
                continue
            return None, last_err

        request_ledger.settle_attempt(attempt_id, outcome="failed",
                                      status=resp.status_code,
                                      error=f"HTTP {resp.status_code}")
        safe_txt = resp.text[:500].replace(current_key, "[redacted]")
        raise RuntimeError(f"Gemini call failed: HTTP {resp.status_code}: {safe_txt}")

    return None, last_err


def _post(payload: dict, timeout: int = config.AI_TIMEOUT_S, models: list[str] | None = None,
          url_template: str = config.GEMINI_URL,
          validate=None, role: str = "",
          course: str = "", stage: str = "") -> dict:
    keys = _get_keys()
    last_err = None
    for model in (models if models is not None else _models()):
        result, err = _try_model(model, keys, payload, timeout,
                                 url_template=url_template, validate=validate,
                                 role=role, course=course, stage=stage)
        if result is not None:
            return result
        last_err = err
    raise ProviderExhaustedError(
        f"Gemini call failed on every model/key: {last_err[:500] if last_err else 'unknown'}")


def _require_text(response: dict) -> "str | None":
    candidates = response.get("candidates") or []
    if not candidates:
        return f"no candidates (promptFeedback={response.get('promptFeedback')})"
    if not candidates[0].get("content", {}).get("parts"):
        return f"no content (finishReason={candidates[0].get('finishReason')})"
    return None


def _text_of(response: dict) -> str:
    candidates = response.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates (promptFeedback={response.get('promptFeedback')})")
    candidate = candidates[0]
    parts = candidate.get("content", {}).get("parts")
    if not parts:
        raise RuntimeError(f"Gemini returned no content (finishReason={candidate.get('finishReason')})")
    texts = [p["text"] for p in parts
             if isinstance(p, dict) and isinstance(p.get("text"), str)
             and not p.get("thought", False)]
    return "".join(texts) if texts else parts[0]["text"]


def text_call(prompt: str, json_mode: bool = False,
              timeout: int | None = None,
              role: str = "author_heavy") -> str:
    import providers
    return providers.text(prompt, json_mode=json_mode, timeout=timeout, role=role)


def vision_call(prompt: str, image_bytes: bytes, mime_type: str = "image/png",
                *, thinking_level: str = "LOW", json_mode: bool = True,
                max_tokens: int = 8192, temperature: float = 0.1) -> str:
    b64 = base64.b64encode(image_bytes).decode()
    gen_cfg: dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": int(max_tokens),
        "candidateCount": 1,
        "thinkingConfig": {
            "thinkingLevel": str(thinking_level).upper(),
            "includeThoughts": False,
        },
    }
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": mime_type, "data": b64}},
            ]
        }],
        "generationConfig": gen_cfg,
    }
    return _text_of(_post(payload, validate=_require_text, role="vision"))


def count_gemini_tokens(prompt: str, images: list[tuple[str, str]],
                        api_key: str, model: str, timeout: int = 30) -> dict:
    """One non-generating Gemini countTokens call via x-goog-api-key header."""
    if not isinstance(model, str) or not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise ValueError("explicit Gemini model required")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("explicit Gemini key required")
    key_clean = api_key.strip()
    request_ledger.guard_key_tier(
        key_clean, tier="paid" if config.is_paid_key(key_clean) else "free")
    payload = {"contents": [{"role": "user", "parts":
        [{"text": prompt}] + [{"inlineData": {"mimeType": m, "data": b}}
                              for m, b in images]}]}
    try:
        response = requests.post(
            config.AI_COUNT_ENDPOINT.format(model=model),
            headers={"x-goog-api-key": key_clean}, json=payload,
            timeout=timeout, allow_redirects=False)
        status = response.status_code
        body = response.json() if status == 200 else None
    except Exception:
        return {"status_code": None, "total_tokens": None}
    count = body.get("totalTokens") if isinstance(body, dict) else None
    if type(count) is not int or count <= 0:
        count = None
    return {"status_code": status, "total_tokens": count}


def _extract_json_block(text: str) -> str:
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


def json_call(prompt: str, timeout: int | None = None,
              role: str = "text_fast") -> Any:
    block: str | None = None
    last_err: ValueError | None = None
    for _ in range(2):
        raw = text_call(prompt, json_mode=True, timeout=timeout, role=role)
        block = _extract_json_block(raw)
        try:
            return json.loads(block)
        except ValueError as e:
            last_err = e
    assert block is not None
    repaired = json_repair.loads(block)
    if any(_JSON_DEBRIS_RE.search(s) for s in _string_leaves(repaired)):
        raise ValueError(
            f"JSON response unparseable even after repair "
            f"(serialization debris in string values): {last_err}") from last_err
    return repaired


_NATIVE_MODEL_RE = re.compile(r"gemini-[a-z0-9.-]+")

_NATIVE_CATEGORIES = ("service unavailable", "temporarily unavailable",
                      "overloaded", "high demand", "quota", "rate limit",
                      "permission denied", "invalid api key", "api key not valid",
                      "bad gateway", "gateway timeout", "internal error")


def _native_diagnostics(resp_text: str, api_key: str) -> dict:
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
    cached = reported.get("cachedContentTokenCount")
    if type(cached) is int and cached >= 0:
        usage["cached_tokens"] = cached
    completion = usage["candidates_tokens"] + usage["thoughts_tokens"]
    if completion <= 0 or usage["prompt_tokens"] <= 0:
        return usage, "invalid", usage_reported
    if usage["total_tokens"] != (usage["prompt_tokens"]
                                 + usage["tool_use_tokens"] + completion):
        return usage, "invalid", usage_reported
    usage["completion_tokens"] = completion
    status = "ambiguous" if usage["tool_use_tokens"] > 0 else "ok"
    return usage, status, usage_reported


def native_chat_detailed(*, model: str, api_key: str, prompt: str,
                         max_tokens: int,
                         images: "list[tuple[str, str]] | None",
                         pre_send, timeout: "int | tuple[int, int]" = 120,
                         thinking_level: str | None = None,
                         json_mode: bool = False,
                         temperature: float = 0.1) -> dict:
    """ONE opt-in native generateContent HTTP attempt using x-goog-api-key header."""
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

    gen_cfg: dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": max_tokens,
        "candidateCount": 1,
    }
    request_ledger.guard_key_tier(
        api_key, tier="paid" if config.is_paid_key(api_key) else "free")
    if thinking_level:
        gen_cfg["thinkingConfig"] = {
            "thinkingLevel": str(thinking_level).upper(),
            "includeThoughts": False,
        }
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"

    payload = {
        "contents": [{"role": "user", "parts":
            [{"text": prompt}]
            + [{"inline_data": {"mime_type": m, "data": b}}
               for m, b in images]}],
        "generationConfig": gen_cfg,
    }
    endpoint, headers = _request_url_and_headers(config.GEMINI_URL, model, api_key)
    pre_send(payload, endpoint)
    try:
        resp = requests.post(endpoint, headers=headers, json=payload,
                             timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        raise requests.RequestException(
            f"native generateContent failed: {type(exc).__name__}") from None

    try:
        body = resp.json()
    except ValueError:
        body = None
    retry_after = _native_retry_after(resp, body)

    status = "malformed" if resp.status_code == 200 else "error"
    finish_reason = None
    text = None
    usage = None
    usage_status = "missing"
    usage_reported = None
    if resp.status_code == 200 and isinstance(body, dict):
        status = "malformed"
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
    raw_text_for_daily = ""
    if resp.status_code != 200 or not isinstance(body, dict):
        try:
            raw = resp.text
            if not isinstance(raw, str):
                raw = ""
        except Exception:  # noqa: BLE001
            raw = ""
        raw_text_for_daily = raw
    result: dict[str, Any] = {
        "no_generation_verified": no_generation,
        "status_code": resp.status_code,
        "ok": ok,
        "status": status,
        "finish_reason": finish_reason,
        "text": text,
        "retry_after": retry_after,
        "daily_exhausted": (
            resp.status_code == 429
            and _is_daily_quota_error(raw_text_for_daily, retry_after)
        ),
        "usage": usage,
        "usage_status": usage_status,
        "usage_reported": usage_reported,
        "json": body if (resp.status_code == 200 and isinstance(body, dict))
        else None,
    }
    if resp.status_code != 200 or not isinstance(body, dict):
        result["diagnostics"] = _native_diagnostics(raw_text_for_daily, api_key)
    return result


def _ledgered_native_attempt(
    *, model: str, key: str, provider: str, prompt: str,
    max_tokens: int, timeout: int,
    images: "list[tuple[str, str]] | None",
    thinking_level: str | None, json_mode: bool, temperature: float,
    role: str, course: str, stage: str,
) -> dict[str, Any]:
    """Run one native_chat_detailed call with full request_ledger accounting."""
    if provider == "gemini_paid":
        est_in = max(1, len(prompt) // 4) + 1300 * len(images or [])
        est_usd = request_ledger.estimate_gemini_cost(model, est_in, 1200)
        request_ledger.enforce_paid_budget(estimated_usd=est_usd)
    else:
        request_ledger.enforce()

    attempt_id = request_ledger.begin_attempt(
        provider=provider,
        model=model,
        key_id=_key_id(key, model),
        role=role,
        course=course,
        stage=stage,
    )
    try:
        res = native_chat_detailed(
            model=model, api_key=key, prompt=prompt, max_tokens=max_tokens,
            images=images, pre_send=lambda payload, endpoint: None,
            timeout=timeout, thinking_level=thinking_level,
            json_mode=json_mode, temperature=temperature,
        )
    except Exception as exc:  # noqa: BLE001
        request_ledger.settle_attempt(
            attempt_id, outcome="failed", error=type(exc).__name__
        )
        raise

    u = res.get("usage") or {}
    pt = int(u.get("prompt_tokens") or 0)
    ct = int(u.get("completion_tokens") or 0)
    cached = int(u.get("cached_tokens") or 0)
    thoughts = int(u.get("thoughts_tokens") or 0)
    cost = (
        request_ledger.estimate_gemini_cost(model, pt, ct, cached_tokens=cached)
        if provider == "gemini_paid" and (pt > 0 or ct > 0)
        else None
    )
    ok = res.get("status_code") == 200 and bool(res.get("text"))
    request_ledger.settle_attempt(
        attempt_id,
        outcome="ok" if ok else "failed",
        status=res.get("status_code"),
        error="" if ok else str(res.get("status") or ""),
        prompt_tokens=pt,
        completion_tokens=ct,
        cached_tokens=cached,
        thoughts_tokens=thoughts,
        cost_usd=cost,
    )
    return res


def native_text_call_detailed(
    prompt: str, *, model: str | None = None,
    api_key: str | None = None, max_tokens: int = 8192,
    timeout: int = 300,
    images: "list[tuple[str, str]] | None" = None,
    retry_truncated: bool = True,
    thinking_level: str | None = None,
    json_mode: bool = False,
    temperature: float = 0.1,
    role: str = "native",
    course: str = "",
    stage: str = "",
    wait_for_free: bool = True,
    allow_paid_spillover: bool = True,
) -> dict[str, Any]:
    """Smart Free-First Quota Scheduler for Gemini native calls:
      1. Rotates across all FREE AI Studio keys with gentle per-key spacing.
      2. If all free keys are merely on short RPM cooldown (<= AI_FREE_WAIT_MAX_S)
         and wait_for_free=True, sleeps until the soonest free key wakes up and
         retries FREE — NEVER burning paid credits over an RPM blip.
      3. Only spills over to GEMINI_PAID_API_KEY when:
           - allow_paid_spillover=True and api_key is None,
           - all free keys are daily-exhausted / long-cooled,
           - request_ledger.paid_allowed() is True (paid_enabled=true & >= not_before),
           - request_ledger.enforce_paid_budget() passes daily ($1) & monthly ($8.50) caps.
    """
    model = model or config.GEMINI_MODEL
    free_only_env = os.environ.get("SECONDBRAIN_FREE_ONLY", "0") == "1"
    paid_only_env = os.environ.get("SECONDBRAIN_PAID_ONLY", "0") == "1"

    def _run_one(key: str, provider: str, cur_max: int, can_retry_trunc: bool):
        res = _ledgered_native_attempt(
            model=model, key=key, provider=provider, prompt=prompt,
            max_tokens=cur_max, timeout=timeout, images=images,
            thinking_level=thinking_level, json_mode=json_mode,
            temperature=temperature, role=role, course=course, stage=stage,
        )
        if can_retry_trunc and res.get("status") == "truncated" and cur_max < 65536:
            return _run_one(key, provider, min(65536, cur_max * 2), False)
        return res

    # Explicit single key (tests / direct callers)
    if api_key is not None:
        res = _run_one(api_key, "gemini", max_tokens, retry_truncated)
        if res.get("status_code") == 200 and res.get("text"):
            _clear_free_503(model)
            return {**res, "provider": "gemini"}
        sc = res.get("status_code")
        msg = f"{sc} {str(res.get('status'))[:60]}"
        if str(sc) in ("401", "403", "429", "503"):
            raise ProviderExhaustedError(f"native call failed for {model}: {msg}")
        raise RuntimeError(f"native call failed for {model}: {msg}")

    # Paid-only mode (explicitly requested by caller/env, still budget-gated!)
    if paid_only_env:
        paid_key = config.load_gemini_paid_key()
        if not paid_key:
            raise ProviderExhaustedError("SECONDBRAIN_PAID_ONLY=1 but GEMINI_PAID_API_KEY missing")
        res = _run_one(paid_key, "gemini_paid", max_tokens, retry_truncated)
        if res.get("status_code") == 200 and res.get("text"):
            return {**res, "provider": "gemini_paid"}
        raise ProviderExhaustedError(
            f"paid native call failed for {model}: {res.get('status_code')} {res.get('status')}"
        )

    # Tier 1: Smart Free Key Rotation (up to 2 passes if all keys hit short RPM wait)
    keys = _get_keys()
    failures: list[str] = []
    max_wait_s = float(getattr(config, "AI_FREE_WAIT_MAX_S", 180.0))

    for wait_round in range(2):
        tried_any = False
        for key in _ordered_free_keys(keys, model):
            if _is_cooling_down(key, model):
                continue
            tried_any = True
            _pace_free_key(key, model)
            res = _run_one(key, "gemini", max_tokens, retry_truncated)
            if res.get("status_code") == 200 and res.get("text"):
                _record_free_success(key, model)
                _clear_free_503(model)
                return {**res, "provider": "gemini"}
            sc = res.get("status_code")
            failures.append(f"{sc} {str(res.get('status'))[:60]}")
            if sc in (401, 402, 403, 429, 503):
                cd = _cooldown_for_error(
                    key, model, int(sc),
                    retry_after=res.get("retry_after"),
                    daily_exhausted=bool(res.get("daily_exhausted")),
                )
                _mark_cooldown(key, model, cd)
                continue
            # Non-quota error (e.g. 400): stop immediately
            raise RuntimeError(f"native call failed for {model}: {'; '.join(failures)}")

        # All free keys are cooling down: check if it's a SHORT RPM blip we should wait out!
        remaining = [_cooldown_remaining(k, model) for k in keys]
        soonest = min(remaining) if remaining else 9999.0
        if wait_for_free and wait_round == 0 and 0.0 < soonest <= max_wait_s:
            time.sleep(soonest + 0.5)
            continue
        break

    # Tier 2: Strictly Gated Paid Credit Key Spillover (ONLY if genuinely daily-exhausted & enabled!)
    paid_key = config.load_gemini_paid_key()
    if (allow_paid_spillover and not free_only_env and paid_key
            and not _is_cooling_down(paid_key, model)):
        ok_paid, _reason = request_ledger.paid_allowed()
        if ok_paid:
            res = _run_one(paid_key, "gemini_paid", max_tokens, retry_truncated)
            if res.get("status_code") == 200 and res.get("text"):
                return {**res, "provider": "gemini_paid"}
            psc = res.get("status_code")
            if psc == 402:
                _mark_cooldown(paid_key, model, 86400.0)
                request_ledger.mark_paid_exhausted("HTTP 402 prepayment depleted")
            failures.append(f"paid:{psc} {str(res.get('status'))[:60]}")

    if not failures:
        raise ProviderExhaustedError(
            f"native call: every free key is cooling down for {model}")
    if all(f.split(" ", 1)[0].replace("paid:", "") in ("401", "402", "403", "429", "503")
           for f in failures):
        raise ProviderExhaustedError(
            f"native call failed for {model}: {'; '.join(failures)}")
    raise RuntimeError(
        f"native call failed for {model}: {'; '.join(failures)}")


def native_text_call(prompt: str, *, model: str | None = None,
                     api_key: str | None = None, max_tokens: int = 8192,
                     timeout: int = 300,
                     images: "list[tuple[str, str]] | None" = None,
                     retry_truncated: bool = True,
                     thinking_level: str | None = None,
                     json_mode: bool = False,
                     temperature: float = 0.1,
                     role: str = "native",
                     course: str = "",
                     stage: str = "",
                     wait_for_free: bool = True,
                     allow_paid_spillover: bool = True) -> str:
    return native_text_call_detailed(
        prompt, model=model, api_key=api_key, max_tokens=max_tokens,
        timeout=timeout, images=images, retry_truncated=retry_truncated,
        thinking_level=thinking_level, json_mode=json_mode,
        temperature=temperature, role=role, course=course, stage=stage,
        wait_for_free=wait_for_free, allow_paid_spillover=allow_paid_spillover,
    )["text"]


def native_json_call(prompt: str, **kwargs) -> Any:
    kwargs.setdefault("json_mode", True)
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
        raise RuntimeError(
            "native json call: unparseable response") from None
