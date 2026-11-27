"""opencode_client.py — OpenCode Go client strictly pinned to deepseek-v4.1-flash.

Verified live requirements (2026-11-27 Phase 0):
  * Mandatory header `x-opencode-session: <uuid>` (400 MissingSessionID without it).
    Passing a stable per-concept/per-course UUID also activates replica cache affinity
    ($0.003/1M cacheRead = 98% off).
  * Allowed reasoning_effort values: "low", "high", "max" ONLY ("medium" is rejected).
  * DeepSeek counts reasoning tokens inside max_tokens -> default 16384 (24576 for
    high/max) and assert finish_reason == "stop".
  * Full request_ledger accounting including prompt/completion/cached/thoughts tokens
    and OpenCode Go `usage.opencode.allowance`.
"""
from __future__ import annotations

import hashlib
import math
import time
import uuid
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from typing import Any

import requests

import config
import request_ledger

ALLOWED_THINKING = ("low", "high", "max")
_DEFAULT_SESSION_ID = str(uuid.uuid4())


class OpenCodeError(RuntimeError):
    """Non-retryable OpenCode Go client error."""


class OpenCodeExhaustedError(RuntimeError):
    """Raised when OpenCode Go is unavailable or rate-limited past retry budget."""


def available() -> bool:
    return bool(config.load_opencode_go_key())


def _key_hash(key: str) -> str:
    return "ocg:" + hashlib.sha256(key.encode()).hexdigest()[:12]


def _retry_after(resp: requests.Response, attempt: int) -> float:
    headers = getattr(resp, "headers", None)
    headers = headers if isinstance(headers, Mapping) else {}
    ra = headers.get("Retry-After")
    if ra is not None:
        try:
            delay = float(ra)
            if math.isfinite(delay) and delay >= 0:
                return min(120.0, delay + 1.0)
        except (ValueError, TypeError):
            try:
                delay = parsedate_to_datetime(ra).timestamp() - time.time()
                if math.isfinite(delay) and delay >= 0:
                    return min(120.0, delay + 1.0)
            except (ValueError, TypeError, OverflowError):
                pass
    return min(60.0, 5.0 * (2 ** attempt))


def chat_detailed(
    prompt: str,
    *,
    thinking: str = "low",
    images: list[tuple[str, str]] | None = None,
    json_mode: bool = False,
    max_tokens: int | None = None,
    temperature: float = 0.1,
    timeout: int = 180,
    session_id: str | None = None,
    role: str = "opencode",
    course: str = "",
    stage: str = "",
    max_retries: int = 3,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Send one chat completion to opencode-go/deepseek-v4.1-flash with polite backoff."""
    effort = str(thinking or "").strip().lower()
    if effort not in ALLOWED_THINKING:
        raise ValueError(
            f"deepseek-v4.1-flash only supports thinking in {ALLOWED_THINKING}, "
            f"got {thinking!r}"
        )
    key = (api_key or config.load_opencode_go_key() or "").strip()
    if not key:
        raise OpenCodeExhaustedError("OPENCODE_GO_API_KEY not configured")

    if max_tokens is None:
        max_tokens = 24576 if effort in ("high", "max") else 16384
    if max_tokens < 4096:
        max_tokens = 4096

    content: Any
    if images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for mime, b64 in images:
            parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            })
        content = parts
    else:
        content = prompt

    payload: dict[str, Any] = {
        "model": config.OPENCODE_GO_MODEL,
        "messages": [{"role": "user", "content": content}],
        "temperature": temperature,
        "max_tokens": int(max_tokens),
        "thinking": {"type": "enabled"},
        "reasoning_effort": effort,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    sid = session_id or _DEFAULT_SESSION_ID
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "x-opencode-session": sid,
    }

    last_err = ""
    for attempt in range(max_retries):
        request_ledger.enforce()
        attempt_id = request_ledger.begin_attempt(
            provider="opencode-go",
            model=config.OPENCODE_GO_MODEL,
            key_id=_key_hash(key),
            role=role,
            course=course,
            stage=stage,
        )
        try:
            resp = requests.post(
                config.OPENCODE_GO_ENDPOINT,
                headers=headers,
                json=payload,
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}"
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", error=last_err
            )
            if attempt < max_retries - 1:
                time.sleep(min(30.0, 4.0 * (attempt + 1)))
                continue
            raise OpenCodeExhaustedError(
                f"opencode-go request failed: {last_err}"
            ) from None

        if resp.status_code == 200:
            try:
                body = resp.json()
                choice = body["choices"][0]
                text = (choice.get("message") or {}).get("content") or ""
                finish = choice.get("finish_reason")
            except (ValueError, KeyError, IndexError, TypeError):
                request_ledger.settle_attempt(
                    attempt_id, outcome="failed", status=200,
                    error="malformed json body",
                )
                last_err = "malformed 200 body"
                if attempt < max_retries - 1:
                    time.sleep(3.0)
                    continue
                raise OpenCodeError("opencode-go returned malformed 200 body")

            usage = body.get("usage") if isinstance(body, dict) else {}
            usage = usage if isinstance(usage, dict) else {}
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            pdet = usage.get("prompt_tokens_details") or {}
            cdet = usage.get("completion_tokens_details") or {}
            cached = int((pdet.get("cached_tokens") if isinstance(pdet, dict) else 0) or 0)
            thoughts = int((cdet.get("reasoning_tokens") if isinstance(cdet, dict) else 0) or 0)
            oc = usage.get("opencode") if isinstance(usage.get("opencode"), dict) else {}
            allowance = oc.get("allowance")
            allowance_f = float(allowance) if isinstance(allowance, (int, float)) else None

            if finish == "length" or not text.strip():
                request_ledger.settle_attempt(
                    attempt_id, outcome="failed", status=200,
                    error=f"unusable finish={finish}",
                    prompt_tokens=pt, completion_tokens=ct,
                    cached_tokens=cached, thoughts_tokens=thoughts,
                    allowance_usd=allowance_f,
                )
                last_err = f"truncated or empty (finish_reason={finish})"
                if finish == "length" and payload["max_tokens"] < 32768 and attempt < max_retries - 1:
                    payload["max_tokens"] = min(32768, payload["max_tokens"] * 2)
                    continue
                if attempt < max_retries - 1:
                    time.sleep(3.0)
                    continue
                raise OpenCodeError(f"opencode-go {last_err}")

            request_ledger.settle_attempt(
                attempt_id, outcome="ok", status=200,
                prompt_tokens=pt, completion_tokens=ct,
                cached_tokens=cached, thoughts_tokens=thoughts,
                allowance_usd=allowance_f,
            )
            return {
                "ok": True,
                "text": text,
                "finish_reason": finish,
                "usage": {
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "cached_tokens": cached,
                    "thoughts_tokens": thoughts,
                    "allowance_usd": allowance_f,
                },
            }

        if resp.status_code in (429, 500, 502, 503, 504):
            last_err = f"HTTP {resp.status_code}"
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=resp.status_code,
                error=last_err,
            )
            if attempt < max_retries - 1:
                time.sleep(_retry_after(resp, attempt))
                continue
            raise OpenCodeExhaustedError(
                f"opencode-go exhausted after {max_retries} attempts: {last_err}"
            )

        request_ledger.settle_attempt(
            attempt_id, outcome="failed", status=resp.status_code,
            error=f"HTTP {resp.status_code}",
        )
        raise OpenCodeError(
            f"opencode-go failed: HTTP {resp.status_code} "
            f"(body len={len(resp.text or '')})"
        )

    raise OpenCodeExhaustedError(f"opencode-go exhausted: {last_err}")


def chat(prompt: str, **kwargs) -> str:
    return chat_detailed(prompt, **kwargs)["text"]
