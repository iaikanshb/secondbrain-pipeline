#!/usr/bin/env python3
"""direct_assess.py -- dispatch concept-lane page assessments through the
ordinary client lane (gemini_client: free key rotation, 503 breaker,
request ledger) instead of the RequestGuard's native transport.

WHY (2026-11-06): the guard's native transport was the only path and the
free lane was down for hours -- every one of 515 dispatches went
sent_ambiguous and the concept run froze at zero verdicts.  The
verification rigor lives in the per-page judgment (page image + note text
through the SAME prompt builder), not in the guard's reservation
accounting; every call here is still fail-closed by the request ledger.
There is no paid lane any more: free AI Studio keys, rotated, and work
that the quota will not serve stays retryable.

Receipts are written in the exact schema assess_prose_notes accepts:
identity fields computed by the shared builders (byte-identical prompt
and trusted page image), plus the model's raw text.  Resumable per page.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Callable
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)


def _short(page_id: str) -> str:
    sha, _, page = page_id.split(":")[1], None, page_id.split(":p")[1]
    return f"{sha[:12]}-p{int(page):04d}"


def _read_text(path: str, limit: int | None = None) -> str:
    """Read a text file, failing loudly with the file's name (never its
    contents) so a bad path is obvious in the log."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as handle:
            return handle.read() if limit is None else handle.read(limit)
    except OSError as exc:
        raise RuntimeError(
            f"cannot read {os.path.basename(path)}: "
            f"{type(exc).__name__}") from exc


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"cannot read {os.path.basename(path)}: "
            f"{type(exc).__name__}") from exc


def _model_label() -> str:
    """The pinned model, for the receipt's provenance field."""
    import config
    return config.GEMINI_MODEL


def _native_caller(prompt: str, image: bytes, *,
                   session_id: str | None = None,
                   course: str = "") -> dict[str, Any]:
    """One vision-assessment call routed through the 2-model chain
    (opencode-go/deepseek-v4.1-flash low primary with per-concept session affinity
    for 98% cacheRead -> gemini-4-hydrogen MEDIUM fallback)."""
    import providers
    return providers.call_detailed(
        "vision_assess",
        prompt,
        images=[("image/png", image)],
        json_mode=True,
        timeout=240,
        session_id=session_id,
        course=course,
        stage="direct_assess",
    )


def _assess_one(area, full_id, ident, spec, results_dir, call,
                anp, slice_assess, selection,
                session_id: str | None = None, course: str = "") -> str:
    """Assess ONE page and write its receipt (including token usage metadata).
    selection comes from the caller's IN-MEMORY sections (race-free)."""
    import json as _json
    pre = os.path.join(results_dir, full_id + ".json")
    if os.path.exists(pre):
        with contextlib.suppress(Exception):
            prior = _read_json(pre)
            if (prior.get("note_sections")
                    and anp._raw_record(pre, ident) is not None
                    and anp._read_result(pre) is not None):
                return "skip"
    page = int(ident["physical_page"])
    prompt = slice_assess.page_prompt(
        selection, [full_id], f"page {page}",
        concept_bar=slice_assess.concept_area(area))
    image = slice_assess.source_page_image(spec, page)
    text = None
    usage = None
    model_used = _model_label()
    provider_used = "direct-client"
    last = ""
    for attempt in range(3):
        try:
            if call is _native_caller:
                res = _native_caller(prompt, image, session_id=session_id, course=course)
                text = res.get("text")
                usage = res.get("usage")
                model_used = res.get("model") or model_used
                provider_used = res.get("provider") or provider_used
            else:
                text = call(prompt, image)
            break
        except Exception as exc:  # noqa: BLE001 -- one page never stops
            last = str(exc)[:110]
            if attempt < 2:
                time.sleep(4 * (attempt + 1))
    if text is None:
        print(f"dispatch_failed {full_id}: {last}", flush=True)
        return "failed"
    if not text or len(text.strip()) < 20:
        return "failed"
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
        "model": model_used,
        "provider": provider_used,
        "transport": "direct-client",
        "status": "completed",
        "deferred": False,
        "replayed": False,
        "usage": usage,
        "text": text,
        "dispatched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    tmp = os.path.join(results_dir, full_id + ".json.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            _json.dump(receipt, handle, indent=1)
    except OSError as exc:
        raise RuntimeError(
            f"cannot write receipt {os.path.basename(tmp)}: "
            f"{type(exc).__name__}") from exc
    os.replace(tmp, pre)
    return "done"


def dispatch(area: str, limit: int = 10 ** 6,
             caller: Callable[[str, bytes], str] | None = None) -> dict:
    """Assess every unassessed page of the concept area, one call each."""
    import assess_prose_notes as anp
    import slice_assess

    area = os.path.expanduser(area)
    slice_assess.ACTIVE_ROOT = area
    sections, refused, _bodies = anp.build_sections(area)
    identities = anp._identities(area, sections, _bodies)
    manifest = _read_json(os.path.join(area, "course-manifest.json"))
    specs = {s["document_sha256"]: s for s in manifest["sources"]}

    # pages needing work: not in the recorded ledger AND without an
    # identity-matching settled receipt
    results_dir = os.path.join(area, "results")
    os.makedirs(results_dir, exist_ok=True)
    todo: list[tuple[str, dict, dict]] = []
    for full_id, ident in sorted(identities.items()):
        path = os.path.join(results_dir, full_id + ".json")
        if os.path.exists(path):
            # unreadable evidence is not evidence: the page is re-assessed
            with contextlib.suppress(Exception):
                prior = _read_json(path)
                if (prior.get("note_sections")
                        and anp._raw_record(path, ident) is not None
                        and anp._read_result(path) is not None):
                    continue  # usable evidence already on disk  # no verdict is inferred from a broken receipt
        spec = specs.get(ident.get("document_sha256") or "")
        if spec is None:
            continue
        todo.append((full_id, ident, spec))

    workers = max(1, min(int(os.environ.get("SECONDBRAIN_ASSESS_WORKERS",
                                               "3")), len(todo[:limit]) or 1))
    done = failed = 0
    import concurrent.futures
    import uuid

    by_page: dict[str, list[dict]] = {}
    for section in sections:
        for pid in section.get("page_ids") or []:
            by_page.setdefault(_short(str(pid)), []).append(section)

    # Group pending pages BY CONCEPT so consecutive requests share the exact
    # ASSESS_PROMPT + concept_note prefix and stable per-concept session_id
    # (unlocking 98% DeepSeek cacheRead and 95% Gemini implicit caching).
    concept_sessions: dict[str, str] = {}
    course_name = str(manifest.get("course") or "")

    def _concept_key(item):
        sel = by_page.get(item[0], [])
        return (sel[0].get("title") if sel else "", item[0])

    todo.sort(key=_concept_key)
    for item in todo:
        ck = _concept_key(item)[0]
        if ck not in concept_sessions:
            concept_sessions[ck] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"sb:{course_name}:{ck}"))

    def _one(item):
        ck = _concept_key(item)[0]
        return _assess_one(area, item[0], item[1], item[2], results_dir,
                           caller or _native_caller, anp, slice_assess,
                           by_page.get(item[0], []),
                           session_id=concept_sessions[ck],
                           course=course_name)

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
    import merge_topic_proposals as mtp
    area = os.path.expanduser(area)
    mtp.STAGE = os.path.join(area, "stage")
    syllabus = _read_json(os.path.join(area, "syllabus-manifest.json"))
    records = {r["page_id"]: r for r in project_page_records(area)}
    out_path = os.path.join(area, "figure-curation.json")
    curated: dict[str, Any] = {}
    if os.path.exists(out_path):
        curated = _read_json(out_path)
    candidates_all = {}
    concept_pages = {c["concept_id"]: c["assigned_slide_ids"]
                     for c in syllabus["concepts"]}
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
                          "title": str(rec.get("title") or ""),
                          "what": " ".join(str(v) for f in rich[:2]
                                           for v in (f.values() if isinstance(f, dict) else [f]))[:220]})
        candidates_all[cid] = {"title": concept["canonical_title"],
                               "candidates": cands}
    todo = {k: v for k, v in candidates_all.items() if k not in curated}
    for cid, payload in list(todo.items())[:limit]:
        lines = [f"- {c['page_id']} [{c['deck']} p.{c['page']}] (slide title: {c['title']}) shows: {c['what']}"
                 for c in payload["candidates"]]
        if not lines:
            curated[cid] = {"figures": []}
            continue
        prompt = (FIGURE_PROMPT
                  + f"\n\nCONCEPT: {payload['title']}\nCANDIDATE FIGURES:\n"
                  + "\n".join(lines))
        try:
            if caller is not None:
                raw = caller(prompt)
            else:
                import providers
                txt = providers.call(
                    "text_fast", prompt, json_mode=True, timeout=180,
                    course=str(syllabus.get("course") or ""),
                    stage="curate_figures",
                )
                raw = json.loads(gemini_client._extract_json_block(txt))
        except Exception as exc:  # noqa: BLE001
            print(f"figure_curation_failed {cid}: {str(exc)[:90]}", flush=True)
            continue
        figures = raw.get("figures") if isinstance(raw, dict) else None
        if not isinstance(figures, list):
            continue
        valid = {c["page_id"] for c in payload["candidates"]}
        kept = [f for f in figures
                if isinstance(f, dict) and f.get("page_id") in valid]
        import figure_align
        pages = {p: figure_align._page_info(records[p])
                 for p in concept_pages[cid] if p in records}
        curated[cid] = {"figures": figure_align.align(kept, pages)}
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
                        "title": payload.get("title"),
                        "figure_observations": payload.get("figure_observations")})
    return out


def append_figure_callouts(area: str, vault: str) -> dict:
    """Purely additive: append a collapsed figures callout AFTER Sources in
    each concept note that has curated figures.  NEVER touches anything
    above the Sources heading.  Idempotent."""
    import re as _re
    area = os.path.expanduser(area); vault = os.path.expanduser(vault)
    curated = _read_json(os.path.join(area, "figure-curation.json"))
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
            head = _read_text(path, 600)
            if f"concept_id: {cid}" in head:
                note_path = path
                break
        if not note_path:
            continue
        text = _read_text(note_path)
        if "## Figures for this concept" in text:
            skipped += 1
            continue  # idempotent
        # render cited pages
        embeds = []
        import pymupdf
        res_dir = os.path.join(vault, "03-Attachments")
        try:
            os.makedirs(res_dir, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(
                f"cannot create {os.path.basename(res_dir)}: "
                f"{type(exc).__name__}") from exc
        for fig in figures:
            page_id = fig.get("page_id") or ""
            deck_m = re.match(r"sha256:([0-9a-f]{64}):p(\d+)", page_id)
            if not deck_m:
                continue
            page = int(deck_m.group(2))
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
                except Exception as exc:  # noqa: BLE001
                    # a page that will not render costs one missing figure,
                    # not the whole callout set
                    print(f"figure_render_failed {base}: "
                          f"{type(exc).__name__}", flush=True)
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
