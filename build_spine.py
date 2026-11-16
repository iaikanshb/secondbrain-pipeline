"""build_spine.py — the theory spine of a course.

Clusters the course's cached per-page analysis records (staged by the
authoring lane; ZERO re-extraction, zero image calls) into examinable
CONCEPT units -- the syllabus the study vault is organized around.  The
deck's pagination is evidence, not structure: a unit may draw pages from
a lecture deck AND its tutorial, and one deck usually spans several
units.

One model call per course through the ordinary client (retry, circuit
breaker, ledger).  Output: <area>/syllabus-manifest.json, schema
"secondbrain-syllabus/1" (frozen -- coverage_audit.py, study_plan.py and
author_concepts.py read exactly this).  Resumable: an existing manifest
is returned untouched; --refresh rebuilds it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gemini_client
import merge_topic_proposals as mtp
import vault

SCHEMA = "secondbrain-syllabus/1"
# projection caps: keep the whole course inside one flash call
MAX_PROJECTION_CHARS = 240_000


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value).split())
    return text[:limit]


def _clip_list(values: list[Any] | None, items: int, chars: int) -> list[str]:
    out = []
    for value in (values or [])[:items]:
        if isinstance(value, dict):
            value = " ".join(str(v) for v in value.values())
        out.append(_clip(value, chars))
    return out


def project_pages(area: str) -> list[dict[str, Any]]:
    """One compact, deck-ordered record per analysis candidate."""
    records = []
    for candidate in mtp.candidate_proposals(area):
        payload = candidate.get("payload") or {}
        page_ids = [str(p) for p in payload.get("page_ids") or []
                    if str(p).startswith("sha256:")]
        if not page_ids:
            continue
        # tight caps: the whole course must fit ONE structuring call
        # (515 CN pages measured 314K chars unclipped; title+question+
        # symbols carry the clustering signal, relationships/teaching do
        # not repay their tokens at this scale)
        records.append({
            "page_id": page_ids[0],
            "deck": os.path.basename(str(payload.get("source_name") or "?")),
            "title": _clip(payload.get("title"), 80),
            "central_question": _clip(payload.get("central_question"), 100),
            "symbols": _clip_list(payload.get("symbols"), 4, 20),
        })
    return records


SPINE_PROMPT = """You are the course architect building the THEORY SPINE of a university course for exam study. You receive one compact inventory line per lecture/tutorial slide page (deck, page id, title, the question the page raises, its symbols and relationships), in course order. The page ids look like sha256:<hash>:p<N> -- treat the trailing p<N> as the page number inside its deck.

TASK: partition ALL of these pages into {min_units}-{max_units} examinable CONCEPT units -- the theory-first syllabus a student studies sequentially. This is NOT a slide split:

* Units follow the subject's conceptual structure, not the deck layout. One deck usually spans several units; a unit may legitimately gather a lecture deck's core pages AND the tutorial/quiz pages that drill the same idea.
* Merge micro-continuations (a derivation spread over 6 slides, the same diagram re-explained, "example part 2") into the ONE unit they serve. Divider, admin, roadmap and "slide-use policy" pages attach to the adjacent unit that follows them.
* Typical unit: 5-25 pages. Do not slice a coherent idea into fragments; do not glue two unrelated exam topics into one unit to stay under the count.
* Order units the way the theory builds. Mark prerequisites: the concept_ids of units a student must already know (only ids from your own output; no cycles; the first unit(s) have none).
* concept_id: short stable kebab-case (e.g. "tcp-congestion-control"). canonical_title: how an exam syllabus would name it, <= 70 chars.

HARD RULES (the build fails without them):
1. Every page id in the inventory appears in EXACTLY ONE unit's assigned_slide_ids. None dropped, none duplicated.
2. Only ids from the inventory may be assigned.
3. prerequisites reference concept_ids that exist in your output.
4. Answer with a JSON array only, no prose: [{{"concept_id": "...", "canonical_title": "...", "assigned_slide_ids": ["sha256:..."], "prerequisites": ["..."], "textbook_ref": "optional section/page hint"}}]

INVENTORY ({count} pages):
{inventory}"""


def build_prompt(area: str) -> tuple[str, list[dict[str, Any]]]:
    records = project_pages(area)
    if not records:
        raise ValueError(f"{area}: no staged analysis candidates -- run the "
                         "authoring lane first")
    inventory = "\n".join(
        "- {page_id} [{deck}] {title} | Q: {central_question} | sym: {symbols}"
        .format(**dict(record, symbols="; ".join(record["symbols"])))
        for record in records)
    if len(inventory) > MAX_PROJECTION_CHARS:
        raise ValueError(
            f"projection is {len(inventory)} chars (> {MAX_PROJECTION_CHARS}) -- "
            "needs a per-deck digest pass; refusing to guess")
    count = len(records)
    return (SPINE_PROMPT.format(min_units=max(12, count // 20),
                                max_units=max(20, count // 10),
                                count=count, inventory=inventory), records)


def _validate(raw: Any, records: list[dict[str, Any]],
              area: str) -> tuple[list[dict[str, Any]], list[list[str]]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{area}: spine model returned no concept array")
    known = {r["page_id"] for r in records}
    seen: dict[str, str] = {}
    ids: set[str] = set()
    concepts: list[dict[str, Any]] = []
    for item in raw:
        cid = str(item.get("concept_id") or "").strip()
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", cid or ""):
            raise ValueError(f"{area}: bad concept_id {cid!r} (kebab-case)")
        if cid in ids:
            raise ValueError(f"{area}: duplicate concept_id {cid}")
        ids.add(cid)
        pages = [str(p) for p in item.get("assigned_slide_ids") or []]
        if not pages:
            raise ValueError(f"{area}: concept {cid} assigns no pages")
        for page in pages:
            if page not in known:
                raise ValueError(f"{area}: concept {cid} assigns unknown page "
                                 f"{page[:30]}...")
            if page in seen:
                raise ValueError(f"{area}: page {page[:30]} assigned to both "
                                 f"{seen[page]} and {cid}")
            seen[page] = cid
        concepts.append({"concept_id": cid,
                         "canonical_title": _clip(item.get("canonical_title"), 70),
                         "type": "concept",
                         "textbook_ref": _clip(item.get("textbook_ref"), 120),
                         "assigned_slide_ids": pages,
                         "prerequisites": [str(p) for p in
                                           item.get("prerequisites") or []],
                         "_pages": pages})
    missing = sorted(known - set(seen))
    if missing:
        raise ValueError(f"{area}: {len(missing)} pages unassigned, first: "
                         f"{missing[0][:30]}... -- rerun the spine with this gap")
    bad = [(c["concept_id"], p) for c in concepts
           for p in c["prerequisites"] if p not in ids]
    if bad:
        raise ValueError(f"{area}: dangling prerequisite {bad[0][1]} "
                         f"(on {bad[0][0]})")
    # a prerequisite cycle would only surface in study_plan AFTER the
    # paid run; catch it here and PRUNE the closing edge (prerequisites
    # are study-order hints, not content -- dropping one back-edge beats
    # dying or paying another structuring call).  Every prune is recorded.
    by_id = {c["concept_id"]: c for c in concepts}
    pruned: list[list[str]] = []
    while True:
        state: dict[str, int] = {}  # 1=on-stack 2=done
        cycle_edge: tuple[str, str] | None = None

        def _walk(node: str, path: list[str], state=state) -> None:
            nonlocal cycle_edge
            if cycle_edge is not None or node not in by_id:
                return
            if state.get(node) == 1:
                # node repeats: the edge path[-1] -> node closes the cycle
                cycle_edge = (path[-1], node)
                return
            if state.get(node) == 2:
                return
            state[node] = 1
            for nxt in by_id[node]["prerequisites"]:
                _walk(nxt, path + [node])
            state[node] = 2

        for concept in concepts:
            _walk(concept["concept_id"], [])
            if cycle_edge is not None:
                break
        if cycle_edge is None:
            break
        parent, child = cycle_edge
        by_id[parent]["prerequisites"].remove(child)
        pruned.append([parent, child])
    for concept in concepts:  # a concept may prune to its own ancestor
        concept["prerequisites"] = [p for p in concept["prerequisites"]
                                    if p != concept["concept_id"]]
    basenames = [vault.sanitize_title(c["canonical_title"])
                 for c in concepts]
    if len(set(basenames)) != len(basenames):
        dupes = sorted({b for b in basenames
                        if basenames.count(b) > 1})
        raise ValueError(f"{area}: canonical titles sanitize to the same "
                         f"note name: {', '.join(dupes[:3])} -- one note "
                         "would silently win the other's publish slot")
    if not 8 <= len(concepts) <= 80:
        raise ValueError(f"{area}: {len(concepts)} concepts is outside 8-80")
    return concepts, pruned


def _sort_key(concept: dict[str, Any], deck_order: dict[str, int],
              page_of: dict[str, tuple[int, int]]) -> tuple[int, int]:
    first = min(page_of.get(p, (9999, 9999))
                for p in concept["_pages"])
    return first


def run(area: str, refresh: bool = False,
        caller: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Build (or return the existing) syllabus-manifest.json for the area."""
    area = os.path.expanduser(area)
    mtp.STAGE = os.path.join(area, "stage")  # area-bound like the v2 driver
    out_path = os.path.join(area, "syllabus-manifest.json")
    if not refresh and os.path.exists(out_path):
        with open(out_path, encoding="utf-8") as _fh:
            return json.load(_fh)
    with open(os.path.join(area, "course-manifest.json"),
                              encoding="utf-8") as _fh:
        manifest = json.load(_fh)
    page_of: dict[str, tuple[int, int]] = {}
    for index, source in enumerate(manifest["sources"]):
        for page in source["pages"]:
            page_of[f"sha256:{source['document_sha256']}:p{page:06d}"] = (
                index, page)
    prompt, records = build_prompt(area)
    # a whole-course structuring prompt is tens of thousands of tokens:
    # the default 90s read timeout times out before the model answers
    # native text lane (the ordinary route's failure ceiling
    # self-perpetuates); a whole-course structuring prompt needs minutes
    call = caller or (lambda p: gemini_client.native_json_call(
        p, max_tokens=24576, timeout=900))
    # The model occasionally mis-types a page id.  _validate refusing it is
    # right, but a whole-course answer is too expensive to throw away over
    # one bad id: re-ask ONCE with the validator's complaint attached.
    last_error: ValueError | None = None
    for _attempt in range(2):
        ask = prompt if last_error is None else (
            prompt + "\n\nYOUR PREVIOUS ANSWER WAS REJECTED: "
            + str(last_error)[:300]
            + "\nReturn the same structure, copying page ids exactly as "
              "they appear above.")
        raw = call(ask)
        try:
            concepts, pruned = _validate(raw, records, area)
            break
        except ValueError as exc:
            last_error = exc
            concepts: list[dict[str, Any]] = []
            pruned: list[list[str]] = []
    else:
        raise last_error or ValueError("spine: no answer")
    for concept in concepts:
        concept["note_basename"] = vault.sanitize_title(
            concept["canonical_title"])
        concept.pop("_pages")
    concepts.sort(key=lambda c: _sort_key(
        dict(c, _pages=c["assigned_slide_ids"]), {}, page_of))
    syllabus = {"schema": SCHEMA, "course": manifest.get("course", "?"),
                "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "concepts": concepts}
    if pruned:
        syllabus["pruned_prerequisite_edges"] = pruned
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(syllabus, handle, indent=1, sort_keys=True)
    return syllabus


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("--refresh", action="store_true",
                        help="rebuild even if a manifest exists")
    args = parser.parse_args(argv)
    syllabus = run(args.area, refresh=args.refresh)
    pages = sum(len(c["assigned_slide_ids"]) for c in syllabus["concepts"])
    print(json.dumps({"course": syllabus["course"],
                      "concepts": len(syllabus["concepts"]),
                      "pages": pages}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())


EDGE_REASONS_PROMPT = """You are annotating the prerequisite edges of a course's concept spine. For EACH edge below (a prerequisite -> a unit that builds on it), write ONE short line (<=110 chars) stating WHAT the prerequisite supplies that the dependent unit then uses -- the reason the link exists.

Edges:
{edges}

Return JSON only: {{"reasons": [{{"from": "<prereq id>", "to": "<dependent id>", "reason": "<what flows along the edge>"}}]}}"""


def add_edge_reasons(area: str, caller=None) -> dict:
    """One lightweight call per course: a human reason for every spine edge.

    Stored in the syllabus manifest as edge_reasons["<from>|<to>"], so the
    notes and the study plan can say WHY two concepts are linked instead of
    listing bare links (user requirement, 2026-11-11).  Idempotent."""
    import gemini_client
    area = os.path.expanduser(area)
    path = os.path.join(area, "syllabus-manifest.json")
    with open(path, encoding="utf-8") as _fh:
        syllabus = json.load(_fh)
    existing = syllabus.get("edge_reasons") or {}
    titles = {c["concept_id"]: c["canonical_title"]
              for c in syllabus.get("concepts") or []}
    edges = [(p, c["concept_id"]) for c in syllabus.get("concepts") or []
             for p in c.get("prerequisites") or []]
    todo = [(a, b) for a, b in edges if f"{a}|{b}" not in existing]
    if not todo:
        return {"edges": len(edges), "added": 0}
    lines = [f"- {a} ({titles.get(a, a)}) -> {b} ({titles.get(b, b)})"
             for a, b in todo]
    prompt = EDGE_REASONS_PROMPT.format(edges="\n".join(lines))
    raw = (caller or (lambda p: gemini_client.native_json_call(
        p, max_tokens=4096, timeout=240)))(prompt)
    reasons = raw.get("reasons") if isinstance(raw, dict) else None
    if not isinstance(reasons, list):
        raise ValueError(f"{area}: edge-reason call returned no reasons list")
    known = {f"{a}|{b}" for a, b in todo}
    added = 0
    for item in reasons:
        if not isinstance(item, dict):
            continue
        key = f"{item.get('from')}|{item.get('to')}"
        reason = " ".join(str(item.get("reason") or "").split())[:130]
        if key in known and reason:
            existing[key] = reason
            added += 1
    syllabus["edge_reasons"] = existing
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(syllabus, handle, indent=1, sort_keys=True)
    return {"edges": len(edges), "added": added}
