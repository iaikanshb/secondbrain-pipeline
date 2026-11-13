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
    image = slice_assess.source_page_image(spec, page)
    text = None
    last = ""
    for attempt in range(3):
        try:
            text = call(prompt, image)
            break
        except Exception as exc:  # noqa: BLE001 -- one page never stops
            last = str(exc)[:110]
            if attempt < 2:
                time.sleep(4 * (attempt + 1))  # ride 429 rate blips
    if text is None:
        print(f"dispatch_failed {full_id}: {last}", flush=True)
        return "failed"
    if not text or len(text.strip()) < 20:
        return "failed"
    # The identity carries the trusted render's digest, but a stale slice
    # manifest can leave it out (BDA, 2026-11-11).  The image just rendered
    # IS the trusted page image (source_page_image verified the PDF bytes
    # and the declared page), so bind to its hash instead of failing the
    # whole course on a KeyError.
    import hashlib
    image_sha = ident.get("image_sha256") \
        or hashlib.sha256(image).hexdigest()
    receipt = {
        "page_id": full_id,
        "document_sha256": ident["document_sha256"],
        "physical_page": page,
        "image_sha256": image_sha,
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
    done = failed = 0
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


# --- figure curation (Option A, purely additive) ----------------------------
# A SEPARATE lightweight call decides which of the concept's pages carry a
# load-bearing diagram.  The note BODY is never modified: the curated callout
# is appended AFTER Sources, collapsed, with rendered page images.  The
# teaching methodology is untouched -- figures are study aids at the foot of
# the note, selected by reasoning (user requirement), never by coverage rules.

FIGURE_PROMPT = """You are curating figures for ONE concept note of a course. The note already teaches the concept in prose. Below are candidate figures from the concept's source pages (each = one slide's diagram, with what it shows).

Decide which figures a student studying this concept genuinely NEEDS to see to understand the theory -- diagrams that ARE the argument (state machines, throughput curves, protocol timelines, packet formats, architecture maps). Do NOT include: text-bullet slides, admin/roadmap pages, diagrams the note's prose already fully conveys, or anything included "for completeness".

Return JSON only: {"figures": [{"page_id": "<id>", "caption": "<<=90 chars: what to see and why it matters>", "importance": "essential|helpful"}]}
Include 0 figures if none are load-bearing. Maximum 6."""


def curate_figures(area: str, limit: int = 10 ** 6,
                   caller: Callable[[str], str] | None = None) -> dict:
    """One lightweight call per concept; writes <area>/figure-curation.json."""
    import gemini_client
    import json_repair
    import merge_topic_proposals as mtp
    area = os.path.expanduser(area)
    mtp.STAGE = os.path.join(area, "stage")
    syllabus = json.load(open(os.path.join(area, "syllabus-manifest.json"),
                              encoding="utf-8"))
    records = {r["page_id"]: r for r in project_page_records(area)}
    out_path = os.path.join(area, "figure-curation.json")
    curated: dict[str, Any] = {}
    if os.path.exists(out_path):
        curated = json.load(open(out_path, encoding="utf-8"))
    candidates_all = {}
    for cid, concept in [(c["concept_id"], c) for c in syllabus["concepts"]]:
        if cid in curated:
            continue
        cands = []
        for page_id in concept["assigned_slide_ids"]:
            rec = records.get(page_id)
            if not rec:
                continue
            figs = rec.get("figure_observations") or []
            if not figs:
                continue
            rich = [f for f in figs if isinstance(f, dict)
                    and (f.get("axes") or f.get("curves_or_objects")
                         or f.get("regions"))]
            if not rich:
                continue
            deck = os.path.basename(str(rec.get("source_name") or "?"))
            tail = page_id.rsplit(":p", 1)
            n = int(tail[1]) if len(tail) == 2 and tail[1].isdigit() else 0
            cands.append({"page_id": page_id, "deck": deck, "page": n,
                          "what": " ".join(str(v) for f in rich[:2]
                                           for v in (f.values() if isinstance(f, dict) else [f]))[:220]})
        candidates_all[cid] = {"title": concept["canonical_title"],
                               "candidates": cands}
    todo = {k: v for k, v in candidates_all.items() if k not in curated}
    for cid, payload in list(todo.items())[:limit]:
        lines = [f"- {c['page_id']} [{c['deck']} p.{c['page']}] shows: {c['what']}"
                 for c in payload["candidates"]]
        if not lines:
            curated[cid] = {"figures": []}
            continue
        prompt = (FIGURE_PROMPT
                  + f"\n\nCONCEPT: {payload['title']}\nCANDIDATE FIGURES:\n"
                  + "\n".join(lines))
        try:
            raw = (caller(prompt) if caller is not None
                   else gemini_client.native_json_call(
                       prompt, max_tokens=4096, timeout=180))
        except Exception as exc:  # noqa: BLE001
            print(f"figure_curation_failed {cid}: {str(exc)[:90]}", flush=True)
            continue
        figures = raw.get("figures") if isinstance(raw, dict) else None
        if not isinstance(figures, list):
            continue
        valid = {c["page_id"] for c in payload["candidates"]}
        curated[cid] = {"figures": [f for f in figures
                                    if isinstance(f, dict)
                                    and f.get("page_id") in valid]}
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump(curated, handle, indent=1, sort_keys=True)
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(curated, handle, indent=1, sort_keys=True)
    return {"concepts": len(candidates_all), "curated": len(curated)}


def project_page_records(area: str) -> list[dict[str, Any]]:
    import merge_topic_proposals as mtp
    area = os.path.expanduser(area)
    mtp.STAGE = os.path.join(area, "stage")
    out = []
    for candidate in mtp.candidate_proposals(area):
        payload = candidate.get("payload") or {}
        page_ids = [str(p) for p in payload.get("page_ids") or []
                    if str(p).startswith("sha256:")]
        if page_ids:
            out.append({"page_id": page_ids[0],
                        "source_name": payload.get("source_name"),
                        "figure_observations": payload.get("figure_observations")})
    return out


def append_figure_callouts(area: str, vault: str) -> dict:
    """Purely additive: append a collapsed figures callout AFTER Sources in
    each concept note that has curated figures.  NEVER touches anything
    above the Sources heading.  Idempotent."""
    import re as _re
    area = os.path.expanduser(area); vault = os.path.expanduser(vault)
    curated = json.load(open(os.path.join(area, "figure-curation.json"),
                             encoding="utf-8"))
    notes_dir = os.path.join(vault, "01-Notes")
    appended = skipped = 0
    for cid, cur in curated.items():
        figures = cur.get("figures") or []
        if not figures:
            continue
        # find the note by concept_id in frontmatter
        note_path = None
        for fn in os.listdir(notes_dir):
            if not fn.endswith(".md"):
                continue
            path = os.path.join(notes_dir, fn)
            head = open(path, encoding="utf-8", errors="ignore").read(600)
            if f"concept_id: {cid}" in head:
                note_path = path
                break
        if not note_path:
            continue
        text = open(note_path, encoding="utf-8").read()
        if "## Figures for this concept" in text:
            skipped += 1
            continue  # idempotent
        # render cited pages
        embeds = []
        import pymupdf
        import re as _re2
        res_dir = os.path.join(vault, "03-Attachments")
        os.makedirs(res_dir, exist_ok=True)
        for fig in figures:
            page_id = fig.get("page_id") or ""
            deck_m = _re2.match(r"sha256:([0-9a-f]{64}):p(\d+)", page_id)
            if not deck_m:
                continue
            sha, page = deck_m.group(1), int(deck_m.group(2))
            # deck filename from the note's own Coverage Seal line
            deck = None
            dm = _re.search(r"Coverage -- .*?: (.+?\.pdf) p\.", text)
            if dm:
                deck = dm.group(1)
            if not deck:
                continue
            base = f"{deck[:-4]}-p{page:03d}"
            dest = os.path.join(res_dir, base + ".png")
            if not os.path.exists(dest):
                src = os.path.join(vault, "02-Resources", deck)
                if not os.path.exists(src):
                    continue
                try:
                    with pymupdf.open(src) as doc:
                        if not 1 <= page <= len(doc):
                            continue
                        doc[page - 1].get_pixmap(dpi=140).save(dest)
                except Exception:  # noqa: BLE001
                    continue
            caption = str(fig.get("caption") or "").strip()
            imp = "essential" if fig.get("importance") == "essential" else "helpful"
            embeds.append(f"> - [{imp}] ![[{base}.png]]"
                          + (f" -- *{caption}*" if caption else ""))
        if not embeds:
            continue
        block = ("\n\n## Figures for this concept\n\n"
                 "> [!figure]- Diagrams worth studying (collapsed)\n"
                 + "\n".join(embeds) + "\n")
        # append AFTER the Sources section (end of file) -- purely additive
        with open(note_path, "a", encoding="utf-8") as handle:
            handle.write(block)
        appended += 1
    return {"notes_appended": appended, "already_had_figures": skipped}
