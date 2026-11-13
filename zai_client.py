"""z.ai GLM client -- the arbitration tier for OCR disagreements.

Arbitration only (a handful of calls per document, a few K tokens each);
OpenAI-compatible chat completions against the z.ai endpoint configured via
the environment. Entitlement/billing coverage of this endpoint by any
subscription is NOT asserted here -- callers must verify that separately.
Reads ZAI_API_KEY (and optionally ZAI_URL,
ZAI_MODEL) from the environment -- config.py's dotenv load has already
run by the time any caller needs this, via the `import config` below.
"""
import json
from collections.abc import Mapping
import hashlib
import os
import re
import math
import time
from email.utils import parsedate_to_datetime

import requests

import request_ledger

import config  # noqa: F401 -- side effect: loads .env into os.environ

DEFAULT_URL = "https://api.z.ai/api/paas/v4/chat/completions"
DEFAULT_MODEL = "glm-5.3-flash"


def available() -> bool:
    return bool(os.environ.get("ZAI_API_KEY", "").strip())


def chat_detailed(prompt: str, image_b64: str | None = None,
                  mime_type: str = "image/png",
                  timeout: int | tuple[int, int] = 120,
                  images: list[tuple[str, str]] | None = None,
                  max_tokens: int = 4096,
                  pre_send=None, url: str | None = None,
                  allow_redirects: bool = True,
                  api_key: str | None = None,
                  model: str | None = None,
                  reasoning_effort: str | None = None) -> dict:
    """Single HTTP request; returns detailed response metadata.

    images: optional list of (mime_type, base64) pairs -- multi-image,
    appended after the legacy single image_b64. timeout: int (both phases)
    or (connect_timeout, read_timeout), forwarded unchanged to requests.post.
    Read timeout limits inactivity, not total wallclock duration.
    pre_send: optional callable(payload, url), immediately before send with
    the EXACT payload and endpoint about to be used; if it raises, no
    request goes out. url: explicit endpoint override (the guard passes
    its computed endpoint so the actual send cannot diverge). api_key and
    model: explicit overrides for opt-in guarded multi-key callers (e.g.
    Gemini's OpenAI-compatible endpoint); defaults stay env-driven. The
    result includes provider retry-delay metadata ("retry_after", seconds)
    parsed from Retry-After / RetryInfo WITHOUT credential URLs. There is
    exactly one HTTP path here and no retry, fallback or rotation.
    Returns {status_code, ok, json, text, retry_after}, plus safe
    diagnostics for errors/unparseable bodies (no raw body/header echo).
    """
    key = (api_key or os.environ.get("ZAI_API_KEY", "")).strip()
    if not key:
        raise RuntimeError("no API key configured")
    url = url or os.environ.get("ZAI_URL", "").strip() or DEFAULT_URL
    model = model or os.environ.get("ZAI_MODEL", "").strip() or DEFAULT_MODEL

    content: list = [{"type": "text", "text": prompt}]
    if image_b64:
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{image_b64}"}})
    for m, b in (images or []):
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:{m};base64,{b}"}})
    payload = {"model": model,
               "messages": [{"role": "user", "content": content}],
               "temperature": 0.1, "max_tokens": max_tokens}
    if reasoning_effort is not None:
        payload["reasoning_effort"] = reasoning_effort
    if pre_send is not None:
        pre_send(payload, url)  # raise here = nothing is sent
    # Accounting at the HTTP boundary: the attempt is recorded before the
    # request leaves, so a failed request consumes the budget and a request
    # whose outcome never arrives stays HELD (unknown), never free.  The
    # guarded research path (a pre_send hook) owns its own reservation
    # ledger and is therefore not counted twice here.
    attempt_id = None
    if pre_send is None:
        # Budget gate before the request: the ordinary route fails closed
        # when the accumulated failed/held attempts exceed the ceiling.
        request_ledger.enforce()
        attempt_id = request_ledger.begin_attempt(
            provider="zai", model=model,
            key_id=hashlib.sha256(key.encode()).hexdigest()[:16], role="chat")
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {key}"},
            json=payload,
            timeout=timeout,
            allow_redirects=allow_redirects,
        )
    except Exception as exc:  # noqa: BLE001 -- the outcome is unknown
        if attempt_id is not None:
            request_ledger.settle_attempt(attempt_id, outcome="failed",
                                          error=f"{type(exc).__name__}")
        raise
    if attempt_id is not None:
        request_ledger.settle_attempt(
            attempt_id, outcome="ok" if resp.status_code == 200 else "failed",
            status=resp.status_code)
    body = None
    try:
        body = resp.json()
    except ValueError:
        body = None
    # Safe retry-delay metadata: Retry-After header or Google RetryInfo
    # "retryDelay": "Ns" inside the body. Never includes URLs/keys.
    delays = []
    headers = getattr(resp, "headers", None)
    headers = headers if isinstance(headers, Mapping) else {}
    ra = headers.get("Retry-After")
    if ra is not None:
        try:
            delay = float(ra)
        except (ValueError, TypeError):
            try:
                delay = parsedate_to_datetime(ra).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                delay = -1
        if math.isfinite(delay) and delay >= 0:
            delays.append(delay)
    if isinstance(body, dict):
        for value in re.findall(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', json.dumps(body)):
            delay = float(value)
            if math.isfinite(delay):
                delays.append(delay)
    retry_after = max(delays) if delays else None
    text = None
    if isinstance(body, dict):
        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            text = None
    result = {"status_code": resp.status_code, "ok": resp.ok,
              "json": body, "text": text, "retry_after": retry_after}
    if not resp.ok or body is None:
        # Bounded, sanitized error diagnostics: raw non-JSON bodies (e.g.
        # HTML 503 pages) are otherwise lost. Conservative redaction over
        # raw logging: allowlisted headers only, bounded preview, no URLs.
        result["diagnostics"] = _error_diagnostics(resp, key)
    return result


_DIAG_PREVIEW_LIMIT = 400


def _error_diagnostics(resp, key: str) -> dict:
    """Keep fixed error categories, never echo untrusted body/header values.

    Even an unfamiliar secret can be echoed by a gateway. Raw bytes and
    opaque request IDs stay omitted; presence/length still aid diagnosis.
    """
    headers = getattr(resp, "headers", None)
    headers = headers if isinstance(headers, Mapping) else {}
    lowered = {k.lower(): v for k, v in headers.items() if isinstance(k, str)}
    content_type = lowered.get("content-type")
    if isinstance(content_type, str):
        content_type = content_type.split(";", 1)[0].strip().lower()
    if content_type not in ("text/html", "text/plain", "application/json"):
        content_type = None
    request_id_present = any(k in lowered for k in
                             ("request-id", "x-request-id", "x-requestid"))
    try:
        raw = resp.text
        if not isinstance(raw, str):
            raw = ""
    except Exception:
        raw = ""
    normalized = raw.replace(key, "[redacted]").casefold() if key else raw.casefold()
    categories = [phrase for phrase in (
        "service unavailable", "temporarily unavailable", "overloaded",
        "high demand", "quota", "rate limit", "permission denied",
        "invalid argument", "invalid api key", "bad gateway", "gateway timeout")
        if phrase in normalized]
    preview = "; ".join(categories) or "[untrusted response text omitted]"
    return {"content_type": content_type, "request_id": None,
            "request_id_present": request_id_present,
            "body_preview": preview[:_DIAG_PREVIEW_LIMIT],
            "body_truncated": bool(raw), "body_omitted": True,
            "body_bytes_total": len(raw.encode("utf-8", errors="replace"))}


def chat(prompt: str, image_b64: str | None = None,
         mime_type: str = "image/png", timeout: int = 120) -> str:
    key = os.environ.get("ZAI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ZAI_API_KEY not configured")
    d = chat_detailed(prompt, image_b64=image_b64, mime_type=mime_type,
                      timeout=timeout)
    if not d["ok"]:
        raise requests.HTTPError(f"HTTP {d['status_code']} from chat endpoint")
    if not isinstance(d["text"], str) or not d["text"].strip():
        raise ValueError("malformed/empty chat response body")
    return d["text"]


def count_gemini_tokens(prompt: str, images: list[tuple[str, str]],
                        api_key: str, model: str, timeout: int = 30) -> dict:
    """One non-generating Gemini countTokens call; no retry or fallback.

    Uses the same text/full images as guarded chat. Native token counting
    can differ from compatibility framing, so callers still reserve margin.
    No credentials in URLs, returned metadata or exception messages.
    """
    if not isinstance(model, str) or not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise ValueError("explicit Gemini model required")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("explicit Gemini key required")
    key_clean = api_key.strip()
    payload = {"contents": [{"role": "user", "parts":
        [{"text": prompt}] + [{"inlineData": {"mimeType": m, "data": b}}
                             for m, b in images]}]}
    try:
        if key_clean == getattr(config, "VERTEX_SENTINEL", "vertex:adc"):
            import gemini_client
            token = gemini_client.get_vertex_access_token(timeout=timeout)
            v_url = gemini_client._vertex_endpoint(model, "countTokens")
            response = requests.post(
                v_url,
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
                timeout=timeout,
                allow_redirects=False,
            )
        else:
            response = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:countTokens",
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
