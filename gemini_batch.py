"""gemini_batch.py — Resumable Gemini Paid Tier 1 Batch API (50% discount).

Uses the Gemini REST Files API + `models/{model}:batchGenerateContent`:
  1. Checks request_ledger.guard_key_tier(tier="paid") BEFORE any HTTP --
     when paid_enabled=false (or daily/monthly cap reached), it raises
     BudgetExceeded immediately with zero network traffic.
  2. Persists active batch job names in <area>/batch-jobs.json so interrupted
     runs resume polling without duplicate submissions.
  3. Sends auth exclusively via `x-goog-api-key` header (never in URLs).
  4. Settles exact per-item tokens and 50%-discounted batch USD spend into
     request_ledger.jsonl on completion.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

import requests

import config
import request_ledger

_TERMINAL_STATES = {
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
}


def _key_hash(key: str) -> str:
    return "paid:" + hashlib.sha256(key.encode()).hexdigest()[:12]


def build_batch_item(
    item_key: str,
    prompt: str,
    *,
    images: list[tuple[str, str]] | None = None,
    thinking_level: str = "LOW",
    json_mode: bool = False,
    max_tokens: int = 8192,
    temperature: float = 0.1,
) -> dict[str, Any]:
    """Construct one JSONL line for Gemini Batch API."""
    parts: list[dict[str, Any]] = [{"text": prompt}]
    for mime, b64 in (images or []):
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})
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
    return {
        "key": item_key,
        "request": {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen_cfg,
        },
    }


def estimate_batch_usd(items: list[dict[str, Any]],
                       model: str = config.AI_MODEL,
                       est_out_per_item: int = 900) -> float:
    """Conservative pre-flight USD estimate at 50% batch rates."""
    est_in = 0
    for item in items:
        parts = item.get("request", {}).get("contents", [{}])[0].get("parts", [])
        for part in parts:
            if "text" in part:
                est_in += max(1, len(part["text"]) // 4)
            elif "inline_data" in part:
                est_in += 1300
    est_out = len(items) * est_out_per_item
    return request_ledger.estimate_gemini_cost(
        model, est_in, est_out, cached_tokens=0, is_batch=True
    )


def _load_jobs(state_path: str) -> dict[str, Any]:
    if not state_path or not os.path.exists(state_path):
        return {}
    try:
        with open(state_path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_jobs(state_path: str, jobs: dict[str, Any]) -> None:
    if not state_path:
        return
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    tmp = state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(jobs, handle, indent=1, sort_keys=True)
    os.replace(tmp, state_path)


def _upload_jsonl(jsonl_bytes: bytes, api_key: str, display_name: str,
                  timeout: int = 120) -> str:
    """Upload JSONL via Gemini Files resumable upload and return file resource name."""
    headers = {
        "x-goog-api-key": api_key,
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(len(jsonl_bytes)),
        "X-Goog-Upload-Header-Content-Type": "application/jsonl",
        "Content-Type": "application/json",
    }
    request_ledger.guard_key_tier(api_key, tier="paid", estimated_usd=0.0)
    start = requests.post(
        config.AI_FILES_UPLOAD_ENDPOINT,
        headers=headers,
        json={"file": {"display_name": display_name}},
        timeout=timeout,
    )
    if not start.ok:
        raise RuntimeError(f"batch file upload start failed: HTTP {start.status_code}")
    upload_url = start.headers.get("x-goog-upload-url") or start.headers.get("X-Goog-Upload-URL")
    if not upload_url:
        raise RuntimeError("batch file upload missing x-goog-upload-url")
    put = requests.post(
        upload_url,
        headers={
            "Content-Length": str(len(jsonl_bytes)),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
        data=jsonl_bytes,
        timeout=timeout,
    )
    if not put.ok:
        raise RuntimeError(f"batch file upload finalize failed: HTTP {put.status_code}")
    body = put.json()
    name = (body.get("file") or {}).get("name") or body.get("name")
    if not name:
        raise RuntimeError("batch file upload returned no file name")
    return str(name)


def parse_batch_output_jsonl(raw_text: str) -> dict[str, dict[str, Any]]:
    """Parse Gemini Batch output JSONL into {item_key: {ok, text, usage, error}}."""
    out: dict[str, dict[str, Any]] = {}
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        key = str(row.get("key") or "")
        if not key:
            continue
        if row.get("error"):
            out[key] = {"ok": False, "text": None, "usage": {},
                        "error": str(row["error"])[:120]}
            continue
        resp = row.get("response") or {}
        cands = resp.get("candidates") or []
        parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
        visible = "".join(
            p["text"] for p in parts
            if isinstance(p, dict) and isinstance(p.get("text"), str)
            and not p.get("thought", False)
        )
        um = resp.get("usageMetadata") or {}
        pt = int(um.get("promptTokenCount") or 0)
        cached = int(um.get("cachedContentTokenCount") or 0)
        thoughts = int(um.get("thoughtsTokenCount") or 0)
        ct = int(um.get("candidatesTokenCount") or 0) + thoughts
        out[key] = {
            "ok": bool(visible.strip()),
            "text": visible if visible.strip() else None,
            "usage": {
                "prompt_tokens": pt,
                "cached_tokens": cached,
                "thoughts_tokens": thoughts,
                "completion_tokens": ct,
            },
            "error": "" if visible.strip() else "empty response",
        }
    return out


def run_batch(
    items: list[dict[str, Any]],
    *,
    job_id_key: str,
    state_path: str = "",
    model: str = config.AI_MODEL,
    course: str = "",
    stage: str = "",
    poll_interval_s: float = 20.0,
    max_wait_s: float = 7200.0,
    api_key: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Submit (or resume) a Paid Tier 1 Batch job, poll until done, settle ledger."""
    if not items:
        return {}
    key = (api_key or config.load_gemini_paid_key() or "").strip()
    if not key:
        raise RuntimeError("GEMINI_PAID_API_KEY not configured for Batch API")

    est_usd = estimate_batch_usd(items, model=model)
    # Fail closed BEFORE any upload or submission.
    request_ledger.guard_key_tier(key, tier="paid", estimated_usd=est_usd)

    jobs = _load_jobs(state_path)
    batch_name = (jobs.get(job_id_key) or {}).get("batch_name")
    attempt_id = (jobs.get(job_id_key) or {}).get("attempt_id")

    if not batch_name:
        jsonl_bytes = ("\n".join(json.dumps(it) for it in items) + "\n").encode("utf-8")
        file_name = _upload_jsonl(jsonl_bytes, key, display_name=f"sb-{job_id_key[:40]}")
        attempt_id = request_ledger.begin_attempt(
            provider="gemini_paid",
            model=model,
            key_id=_key_hash(key),
            role=f"batch:{stage or 'batch'}",
            reserved_usd=est_usd,
            course=course,
            stage=stage,
            is_batch=True,
        )
        create = requests.post(
            config.AI_BATCH_ENDPOINT.format(model=model),
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={
                "batch": {
                    "display_name": f"secondbrain-{job_id_key[:40]}",
                    "input_config": {"file_name": file_name},
                }
            },
            timeout=120,
        )
        if not create.ok:
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=create.status_code,
                error=f"batch create HTTP {create.status_code}",
            )
            raise RuntimeError(f"batchGenerateContent failed: HTTP {create.status_code}")
        batch_name = str(create.json().get("name") or "")
        if not batch_name:
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", status=200,
                error="batch create missing name",
            )
            raise RuntimeError("batchGenerateContent returned no batch name")
        jobs[job_id_key] = {
            "batch_name": batch_name,
            "attempt_id": attempt_id,
            "items": len(items),
            "submitted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        _save_jobs(state_path, jobs)

    # Poll until terminal state.
    deadline = time.time() + max_wait_s
    meta: dict[str, Any] = {}
    state = ""
    while time.time() < deadline:
        poll = requests.get(
            f"{config.AI_BASE_ENDPOINT}/{batch_name}",
            headers={"x-goog-api-key": key},
            timeout=60,
        )
        if poll.ok:
            meta = poll.json()
            state = str((meta.get("metadata") or {}).get("state") or meta.get("state") or "")
            if state in _TERMINAL_STATES or meta.get("done"):
                break
        time.sleep(poll_interval_s)

    if state != "JOB_STATE_SUCCEEDED" and not meta.get("response"):
        if attempt_id:
            request_ledger.settle_attempt(
                attempt_id, outcome="failed", error=f"batch state={state or 'timeout'}"
            )
        raise RuntimeError(f"Gemini Batch job did not succeed (state={state or 'timeout'})")

    resp_obj = meta.get("response") or meta.get("dest") or {}
    out_file = resp_obj.get("responsesFile") or resp_obj.get("file_name")
    if out_file:
        dl = requests.get(
            f"{config.AI_BASE_ENDPOINT}/{out_file}:download?alt=media",
            headers={"x-goog-api-key": key},
            timeout=180,
        )
        if not dl.ok:
            raise RuntimeError(f"batch download failed: HTTP {dl.status_code}")
        parsed = parse_batch_output_jsonl(dl.text)
    else:
        inlined = (resp_obj.get("inlinedResponses") or {}).get("inlinedResponses") or []
        parsed = {}
        for idx, entry in enumerate(inlined):
            k = items[idx]["key"] if idx < len(items) else str(idx)
            parsed.update(parse_batch_output_jsonl(json.dumps({"key": k, **entry})))

    tot_in = sum(v["usage"].get("prompt_tokens", 0) for v in parsed.values())
    tot_cached = sum(v["usage"].get("cached_tokens", 0) for v in parsed.values())
    tot_th = sum(v["usage"].get("thoughts_tokens", 0) for v in parsed.values())
    tot_out = sum(v["usage"].get("completion_tokens", 0) for v in parsed.values())
    cost = request_ledger.estimate_gemini_cost(
        model, tot_in, tot_out, cached_tokens=tot_cached, is_batch=True
    )
    if attempt_id:
        request_ledger.settle_attempt(
            attempt_id,
            outcome="ok",
            status=200,
            prompt_tokens=tot_in,
            completion_tokens=tot_out,
            cached_tokens=tot_cached,
            thoughts_tokens=tot_th,
            cost_usd=cost,
        )
    jobs.pop(job_id_key, None)
    _save_jobs(state_path, jobs)
    return parsed
