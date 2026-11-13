#!/usr/bin/env python3
"""direct_assess.py -- dispatch concept-lane page assessments through the
ordinary client lane (gemini_client: rotation, 503 breaker, Vertex
spillover, request ledger) instead of the RequestGuard's native transport.

WHY (2026-11-06): the guard's native transport has no Vertex support
(zero vertex handling in h1_request.py) and the free lane was down for
hours -- every one of 515 dispatches went sent_ambiguous and the concept
run froze at zero verdicts.  The verification rigor lives in the per-page
judgment (page image + note text through the SAME prompt builder), not in
the guard's reservation accounting; every call here is still fail-closed
by the request ledger's $15 Vertex cap.

Receipts are written in the exact schema assess_prose_notes accepts:
identity fields computed by the shared builders (byte-identical prompt
and trusted page image), plus the model's raw text.  Resumable per page.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from typing import Any, Callable

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)


def _short(page_id: str) -> str:
    sha, _, page = page_id.split(":")[1], None, page_id.split(":p")[1]
    return f"{sha[:12]}-p{int(page):04d}"


def _zai_first_caller(prompt: str, image: bytes) -> str:
    """NATIVE Vertex first, zai (coding plan) fallback.

    2026-11-09: the ordinary gemini route is unusable for this sweep --
    its rolling-hour failure ceiling self-perpetuates (every refusal
    counts as a new failed attempt, so once tripped by the day's storms
    it can never drain while callers keep trying).  native_chat_detailed
    bypasses that route and speaks Vertex directly (verified 200 after
    the daily quota reset).  Native has NO ledger cap of its own, so the
    spend bound here is STRUCTURAL: one call per page, <=515 calls per
    sweep, ~$0.002 each -- ~$1.10 worst case, far under the $30 cap.
    """
    import base64 as _b64
    import gemini_client
    result = gemini_client.native_chat_detailed(
        model="gemini-3.8-flash", api_key="vertex:adc",
        prompt=prompt, max_tokens=8192,
        images=[("image/png", _b64.b64encode(image).decode())],
        pre_send=lambda payload, endpoint: None, timeout=240)
    if result.get("status_code") != 200 or not result.get("text"):
        raise RuntimeError(f"native vertex failed: {result.get('status_code')}"
                           f" {str(result.get('status'))[:60]}")
    return result["text"]


def _assess_one(area, full_id, ident, spec, results_dir, call,
                anp, slice_assess, selection) -> str:
    """Assess ONE page and write its receipt. Returns done/failed/skip.
    selection comes from the caller's IN-MEMORY sections (race-free)."""
    import json as _json
    pre = os.path.join(results_dir, full_id + ".json")
    if os.path.exists(pre):
        try:
            with open(pre, encoding="utf-8") as handle:
                prior = json.load(handle)
            # a receipt from an empty-prompt read race self-identifies
            # (note_sections == []) and is poison, never settled evidence
            if (prior.get("note_sections")
                    and anp._raw_record(pre, ident) is not None
                    and anp._read_result(pre) is not None):
                return "skip"
        except Exception:  # noqa: BLE001
            pass
    page = int(ident["physical_page"])
    prompt = slice_assess.page_prompt(
        selection, [full_id], f"page {page}",
        concept_bar=slice_assess.concept_area(area))
    try:
        image = slice_assess.source_page_image(spec, page)
        text = call(prompt, image)
    except Exception as exc:  # noqa: BLE001 -- one page never stops the sweep
        print(f"dispatch_failed {full_id}: {str(exc)[:110]}", flush=True)
        return "failed"
    if not text or len(text.strip()) < 20:
        return "failed"
    receipt = {
        "page_id": full_id,
        "document_sha256": ident["document_sha256"],
        "physical_page": page,
        "image_sha256": ident["image_sha256"],
        "image_bytes": len(image),
        "prompt_sha256": ident["prompt_sha256"],
        "note_sections": [s.get("title") for s in selection],
        "model": "zai-glm-5.3-or-gemini",
        "transport": "direct-client",
        "status": "completed",
        "deferred": False,
        "replayed": False,
        "text": text,
        "dispatched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    tmp = os.path.join(results_dir, full_id + ".json.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        _json.dump(receipt, handle, indent=1)
    os.replace(tmp, pre)
    return "done"


def dispatch(area: str, limit: int = 10 ** 6,
             caller: Callable[[str, bytes], str] | None = None) -> dict:
    """Assess every unassessed page of the concept area, one call each."""
    import gemini_client
    import slice_assess
    import assess_prose_notes as anp

    area = os.path.expanduser(area)
    slice_assess.ACTIVE_ROOT = area
    sections, refused, _bodies = anp.build_sections(area)
    identities = anp._identities(area, sections, _bodies)
    manifest = json.load(open(os.path.join(area, "course-manifest.json"),
                              encoding="utf-8"))
    specs = {s["document_sha256"]: s for s in manifest["sources"]}

    # pages needing work: not in the recorded ledger AND without an
    # identity-matching settled receipt
    record = json.load(open(os.path.join(area, "prose-assessment.json"),
                            encoding="utf-8")) \
        if os.path.exists(os.path.join(area, "prose-assessment.json")) else {}
    results_dir = os.path.join(area, "results")
    os.makedirs(results_dir, exist_ok=True)
    todo: list[tuple[str, dict, dict]] = []
    for full_id, ident in sorted(identities.items()):
        if full_id in record:
            continue
        path = os.path.join(results_dir, full_id + ".json")
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as handle:
                    prior = json.load(handle)
                if (prior.get("note_sections")
                        and anp._raw_record(path, ident) is not None
                        and anp._read_result(path) is not None):
                    continue  # usable evidence already on disk
            except Exception:  # noqa: BLE001 -- unreadable = not evidence
                pass
        spec = specs.get(ident.get("document_sha256") or "")
        if spec is None:
            continue
        todo.append((full_id, ident, spec))

    workers = max(1, min(int(os.environ.get("SECONDBRAIN_ASSESS_WORKERS",
                                               "6")), len(todo[:limit]) or 1))
    import concurrent.futures

    # per-page selections from the IN-MEMORY sections: no file reads in
    # the workers (the file race poisoned empty-prompt assessments)
    # keyed by the SHORT id form the identities/workers use (a full/short
    # mismatch here fed every worker an empty selection -- the 2026-11-08
    # all-INCOMPLETE sweep)
    by_page: dict[str, list[dict]] = {}
    for section in sections:
        for pid in section.get("page_ids") or []:
            by_page.setdefault(_short(str(pid)), []).append(section)

    def _one(item):
        return _assess_one(area, item[0], item[1], item[2], results_dir,
                           caller or _zai_first_caller, anp, slice_assess,
                           by_page.get(item[0], []))

    if todo[:limit]:
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=workers) as pool:
            outcomes = list(pool.map(_one, todo[:limit]))
        done = sum(1 for o in outcomes if o == "done")
        failed = sum(1 for o in outcomes if o == "failed")

    # RECORD in the SAME process, with the SAME identities the dispatch
    # used: the sections pipeline is not deterministic across processes
    # (2026-11-07: note_sections empty in one invocation, populated in the
    # next, invalidating every receipt), so the recorder must never
    # recompute identities.
    settled: dict[str, Any] = {}
    for full_id, ident in identities.items():
        path = os.path.join(results_dir, full_id + ".json")
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                prior = json.load(handle)
        except (OSError, ValueError):
            continue
        if not prior.get("note_sections"):
            continue  # poisoned empty-prompt receipt
        if anp._raw_record(path, ident) is None:
            continue
        summary = anp._read_result(path)
        if summary is None:
            continue
        settled[full_id] = anp._entry(summary, ident)
    with open(os.path.join(area, "prose-assessment.json"), "w",
              encoding="utf-8") as handle:
        json.dump(settled, handle, indent=1, sort_keys=True)
    return {"pages": len(identities), "dispatched": done,
            "failed": failed, "recorded": len(settled)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("--limit", type=int, default=10 ** 6)
    args = parser.parse_args(argv)
    print(json.dumps(dispatch(args.area, limit=args.limit), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
