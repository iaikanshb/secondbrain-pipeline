"""author_concepts.py — one THEORY note per syllabus concept.

Reads <area>/syllabus-manifest.json (build_spine) and the area's staged
page-analysis records, authors each concept note through the ordinary
client (retry, breaker, ledger), and stages it exactly the way the
assessment lane expects:

  stage/proposals/<course>-concept-<slug>-000/       base record (page_ids)
  stage/proposals/<course>-concept-<slug>-000-prose/ the note markdown

so assess_prose_notes / repair / gates / publish work unmodified.  The
note body is the ADHD study format: a 10-second intuition, a collapsible
recall question BEFORE the theory, dense mechanism, exam traps and a
collapsible worked drill -- no filled-in template, sections only where
the content supports them.  Coverage Seal, frontmatter and Sources are
assembled deterministically from the syllabus (code, not model).

Resumable: <area>/prose-authored.json keyed by concept id; already-done
concepts cost zero calls.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any
from collections.abc import Callable

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
import connections
import gemini_client
import merge_topic_proposals as mtp
import request_ledger
import vault

DRILL_MARKERS = ("tutorial", "quiz", "assignment", "midsem", "solution")

CONCEPT_PROMPT = """You are writing ONE concept note for exam study -- part of a sequential course spine, not a slide summary. The evidence below is the course's own material: per-page analysis of the lecture/tutorial pages assigned to THIS concept, plus optional textbook passages.

Write MARKDOWN BODY ONLY (no frontmatter, no code fences around the whole answer). Structure it for an ADHD student: grab in 10 seconds, challenge before reading, then dense theory. REQUIRED shape:

> [!abstract]
2-3 plain sentences: what this concept is and why it matters for the exam. No filler.

> [!question]- Recall primer (collapsed -- try to answer before reading)
ONE question that tests the core invariant of the concept, then, still inside the callout, a one-paragraph answer the student compares against after reading.

## Core mechanism
The theory: definitions, formulas, state transitions, algorithms -- whatever THIS concept actually is. Dense beats long: every sentence must teach. Use short paragraphs, lists, and inline math as the material warrants. If the pages build a narrative, build it; do not fragment per slide.

Then ONLY the sections the content supports, in a natural order (omit any that does not apply):
## Worked derivation or example -- when the pages carry one
> [!danger] Exam traps -- the confusions this concept actually causes (mixing up X and Y, forgetting the precondition on Z); only traps the material supports, not invented ones
> [!example]- Drill (collapsed) -- one worked problem. Prefer a real tutorial/quiz problem from the evidence (say which); otherwise write one and mark it (constructed). End with the solution inside the callout.

Rules:
- Ground every claim in the evidence. Anything beyond it: mark (inferred). Cite textbook passages inline exactly as given, e.g. (Kurose p.268).
- Never invent numbers, standards names, or history.
- NO [[wikilinks]] anywhere (a link to a missing note fails the whole build), and NO <angle-bracket> placeholders like <name> -- plain text only.
- Do NOT write a "Sources" section, a "Central question" heading, any frontmatter, or any per-slide breakdown -- the pipeline adds Sources and owns the title.
- Length: as long as the concept needs, typically 200-600 words.

CONCEPT: {title}
Prerequisites (already studied): {prereqs}
PAGES ASSIGNED TO THIS CONCEPT:
{pages}
TEXTBOOK PASSAGES (optional aid):
{textbook}"""


def _page_evidence(record: dict[str, Any]) -> str:
    explanation = " ".join(
        (item.get("text") if isinstance(item, dict) else str(item)) or ""
        for item in record.get("explanation") or [])
    figures = "; ".join(
        " ".join(str(v) for v in (f.values() if isinstance(f, dict) else [f]))
        for f in (record.get("figure_observations") or [])[:3])
    deck = os.path.basename(str(record.get("source_name") or "?"))
    page = "?"
    page_ids = record.get("page_ids") or [""]
    tail = str(page_ids[0]).rsplit(":p", 1)
    if len(tail) == 2 and tail[1].isdigit():
        page = str(int(tail[1]))
    drill = " [DRILL MATERIAL]" if any(
        m in deck.lower() for m in DRILL_MARKERS) else ""
    body = f"- {deck} p.{page}{drill} -- {record.get('title', '?')}: {explanation[:1200]}"
    if figures:
        body += f" Figures: {figures[:400]}"
    return body


def _textbook_block(course: str, concept: dict[str, Any]) -> str:
    try:
        import textbook_index
        if not textbook_index.has_book_for(course):
            return "(none)"
        query = concept["canonical_title"]
        passages = textbook_index.search(course, query, top_k=3)
        return "\n".join(f"- {p}" for p in passages) or "(none)"
    except Exception:  # noqa: BLE001 -- the book is an aid, never a gate
        return "(none)"


def concept_prompt(area: str, concept: dict[str, Any],
                   records: list[dict[str, Any]]) -> str:
    assigned = set(concept["assigned_slide_ids"])
    owned = [r for r in records
             if assigned & {str(p) for p in r.get("page_ids") or []}]
    owned.sort(key=lambda r: str((r.get("page_ids") or [""])[0]))
    prereqs = concept.get("prerequisites") or []
    return CONCEPT_PROMPT.format(
        title=concept["canonical_title"],
        prereqs=", ".join(prereqs) or "(none)",
        pages="\n".join(_page_evidence(r) for r in owned) or "(none)",
        textbook=_textbook_block(concept.get("_course", ""), concept))


def assemble(concept: dict[str, Any], body: str,
             records: list[dict[str, Any]],
             syllabus: dict[str, Any] | None = None) -> str:
    """Frontmatter + Coverage Seal + model body + deterministic Sources,
    plus the connection callout: prerequisite/leads-to wikilinks resolved
    from the syllabus, each carrying the reason the edge exists, so the
    spine renders as graph edges and reads as prose."""
    decks: dict[str, list[int]] = {}
    for page_id in concept["assigned_slide_ids"]:
        for record in records:
            if page_id in [str(p) for p in record.get("page_ids") or []]:
                deck = os.path.basename(str(record.get("source_name") or "?"))
                tail = page_id.rsplit(":p", 1)
                number = int(tail[1]) if len(tail) == 2 and tail[1].isdigit() else 0
                decks.setdefault(deck, []).append(number)
    # plain "deck p.N" text: link_enrichment converts these to
    # wikilinks + page embeds AFTER publish (staged wikilinks to PDFs
    # would fail the dangling-link gate, which resolves only .md targets)
    seal = " ".join(
        f"{deck} p.{n}"
        for deck, numbers in sorted(decks.items())
        for n in sorted(numbers))
    sources = [f"- {deck} p.{n}"
               for deck, numbers in sorted(decks.items())
               for n in sorted(numbers)]
    if concept.get("textbook_ref"):
        sources.append(f"- Textbook: {concept['textbook_ref']}")
    # one connection surface: prerequisites, children, and (when the
    # link pass judged one) genuine side-links -- each with its reason
    connected = connections.render_callout(syllabus or {}, concept) \
        if syllabus else ""
    return (f"> [!info] Coverage -- {len(concept['assigned_slide_ids'])} "
            f"pages: {seal}\n\n"
            + (connected + "\n" if connected else "")
            + body.strip()
            + "\n\n## Sources\n" + "\n".join(sources) + "\n")


def _extra_frontmatter(concept: dict[str, Any],
                       records: list[dict[str, Any]]) -> list[str]:
    """Literal YAML lines beyond the fixed schema (validated single lines
    by stage_markdown): concept identity + spine prerequisites + the full
    deck list (the fixed source field carries only the primary deck)."""
    decks = sorted({
        os.path.basename(str(r.get("source_name") or "?"))
        for r in records
        if set(map(str, r.get("page_ids") or []))
        & set(concept["assigned_slide_ids"])})
    lines = [f"concept_id: {concept['concept_id']}"]
    prereqs = concept.get("prerequisites") or []
    lines.append("prerequisites:"
                 + (" [" + ", ".join(prereqs) + "]" if prereqs else " []"))
    lines.append("decks: [" + ", ".join(decks) + "]")
    return lines


def run(area: str, limit: int = 10 ** 6,
        caller: Callable[[str], str] | None = None,
        stage: bool = True) -> dict[str, Any]:
    """Author and stage every un-authored concept note in the syllabus."""
    area = os.path.expanduser(area)
    mtp.STAGE = os.path.join(area, "stage")
    syllabus = json.load(open(os.path.join(area, "syllabus-manifest.json"),
                              encoding="utf-8"))
    course = syllabus.get("course", "?")
    # only the seeded page-analysis records: the concept bases this lane
    # stages ALSO carry page_ids, and re-reading them after staging would
    # duplicate every seal/source line on repairs and resumes
    records = [c.get("payload") or {} for c in mtp.candidate_proposals(area)
               if not c["id"].startswith(f"{course}-concept-")]
    done_path = os.path.join(area, "prose-authored.json")
    done: dict[str, Any] = {}
    if os.path.exists(done_path):
        done = json.load(open(done_path, encoding="utf-8"))
    written: list[dict[str, Any]] = []
    for concept in syllabus["concepts"]:
        cid = concept["concept_id"]
        base_id = f"{course}-concept-{cid}-000"
        if base_id in done and done[base_id].get("status") == "authored":
            continue
        if len(written) >= limit:
            break
        concept = dict(concept, _course=course)
        prompt = concept_prompt(area, concept, records)
        try:
            body = (caller or gemini_client.native_text_call)(prompt)
        except (request_ledger.BudgetExceeded,
                gemini_client.ProviderExhaustedError):
            raise
        except RuntimeError as exc:
            print(f"author_failed {cid}: {str(exc)[:120]}", flush=True)
            continue
        if not body or len(body.strip()) < 80:
            done[base_id] = {"status": "author_failed"}
            continue
        note = assemble(concept, body.strip(), records, syllabus)
        rel = os.path.join("01-Notes", concept["note_basename"] + ".md")
        proposal_id = base_id
        if stage:
            primary_deck = _primary_deck(concept, records)
            _stage_concept(area, proposal_id, concept, rel, note,
                           primary_deck, _extra_frontmatter(concept,
                                                            records))
        # the ledger key is the proposal BASE id: reconcile_prose_orphans
        # adopts crash-orphans under exactly this key
        done[proposal_id] = {"status": "authored",
                             "proposal_id": proposal_id + "-prose",
                             "relative_path": rel,
                             "words": len(note.split())}
        written.append({"proposal_id": proposal_id + "-prose",
                        "relative_path": rel})
        with open(done_path, "w", encoding="utf-8") as handle:
            json.dump(done, handle, indent=1, sort_keys=True)
    return {"concepts": len(syllabus["concepts"]),
            "written": len(written),
            "authored_total": sum(1 for v in done.values()
                                  if v.get("status") == "authored"),
            "failed": sum(1 for v in done.values()
                          if v.get("status") == "author_failed")}


def _primary_deck(concept: dict[str, Any],
                  records: list[dict[str, Any]]) -> str:
    """The deck of the concept's earliest assigned page (label for staging)."""
    assigned = set(concept["assigned_slide_ids"])
    for record in sorted(records, key=lambda r: str((r.get("page_ids")
                                                     or [""])[0])):
        if assigned & {str(p) for p in record.get("page_ids") or []}:
            return os.path.basename(str(record.get("source_name") or "?"))
    return "?"


def _stage_concept(area: str, proposal_id: str, concept: dict[str, Any],
                   rel: str, note: str, primary_deck: str = "",
                   extra_frontmatter: list | None = None) -> None:
    """Stage the base record (page_ids for the assessor) and the prose note
    exactly as the assessment lane expects to find them."""
    root = os.path.join(area, "stage", "proposals")
    base = os.path.join(root, proposal_id)
    os.makedirs(base, exist_ok=True)
    payload = {"page_ids": concept["assigned_slide_ids"],
               "concept_id": concept["concept_id"],
               "title": concept["canonical_title"],
               "prerequisites": concept.get("prerequisites") or [],
               "source_name": primary_deck}
    with open(os.path.join(base, "proposal.md"), "w",
              encoding="utf-8") as handle:
        handle.write(f"---\ntitle: {concept['canonical_title']}\n"
                     f"course: {concept.get('_course', '?')}\n---\n\n"
                     + json.dumps(payload, indent=1))
    with open(os.path.join(base, "manifest.json"), "w",
              encoding="utf-8") as handle:
        json.dump({"proposal_id": proposal_id, "relative_path": rel},
                  handle, indent=1)
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    area_vault = os.path.join(area, "vault")
    config.VAULT = area_vault
    config.NOTES = os.path.join(area_vault, "01-Notes")
    config.PRACTICE = os.path.join(area_vault, "04-Practice")
    config.MOCS = os.path.join(area_vault, "05-MOCs")
    try:
        vault.stage_markdown(
            "note", title=concept["canonical_title"],
            course=concept.get("_course", "?"), tags=["concept"],
            source=primary_deck,
            created="2026-01-01", status="clean", body=note,
            stage_root=os.path.join(area, "stage"),
            proposal_id=proposal_id + "-prose",
            extra_frontmatter=extra_frontmatter)
    finally:
        for name, value in old.items():
            setattr(config, name, value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("--limit", type=int, default=10 ** 6)
    args = parser.parse_args(argv)
    print(json.dumps(run(args.area, limit=args.limit), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())


def repair_one(area: str, proposal_id: str, omissions: list[str]) -> str:
    """Re-author one concept note with the assessor's omissions, staged
    under a fresh -rN id (an id is immutable; the same shape as
    repair_prose_notes.repair_one, with the concept prompt and evidence)."""
    area = os.path.expanduser(area)
    base = proposal_id[:-len("-prose")] if proposal_id.endswith("-prose") \
        else proposal_id
    record_path = os.path.join(area, "stage", "proposals", base,
                               "proposal.md")
    mtp_doc = open(record_path, encoding="utf-8").read()
    _fm, body = mtp.split_document(mtp_doc)
    payload = json.loads(body.strip())
    syllabus = json.load(open(os.path.join(area, "syllabus-manifest.json"),
                              encoding="utf-8"))
    concept = next((c for c in syllabus["concepts"]
                    if c["concept_id"] == payload.get("concept_id")), None)
    if concept is None:
        raise ValueError(f"{area}: {base} has no syllabus concept -- cannot "
                         "repair a non-concept proposal here")
    records = [c.get("payload") or {}
               for c in mtp.candidate_proposals(area)
               if not c["id"].startswith(
                   f"{syllabus['course']}-concept-")]
    prompt = concept_prompt(area, dict(concept, _course=syllabus["course"]),
                            records)
    prompt += ("\n\nA PREVIOUS DRAFT OF THIS NOTE WAS ASSESSED AGAINST ITS "
               "PAGES AND THE ASSESSOR FOUND THESE ITEMS MISSING OR "
               "UNSUPPORTED:\n"
               + "\n".join(f"- {item}" for item in omissions)
               + "\n\nWrite the note again and INCLUDE every missing item "
                 "above, grounded in the page evidence. Keep the required "
                 "callout shape. Worked-example NUMBERS and step-by-step "
                 "arithmetic from the pages go INSIDE the collapsed "
                 "> [!example]- drill callout, compactly (one line per "
                 "step is fine) -- that callout may be long; the rest of "
                 "the note stays dense and conceptual.")
    prose = gemini_client.native_text_call(prompt)
    prose = (prose or "").strip()
    if len(prose) < 80:
        return ""
    index = 1
    while os.path.exists(os.path.join(
            area, "stage", "proposals", f"{base}-r{index}")):
        index += 1
    new_id = f"{base}-r{index}"
    note = assemble(concept, prose, records, syllabus)
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    area_vault = os.path.join(area, "vault")
    config.VAULT = area_vault
    config.NOTES = os.path.join(area_vault, "01-Notes")
    config.PRACTICE = os.path.join(area_vault, "04-Practice")
    config.MOCS = os.path.join(area_vault, "05-MOCs")
    try:
        vault.stage_markdown(
            "note", title=concept["canonical_title"],
            course=syllabus["course"], tags=["concept"],
            source=_primary_deck(concept, records),
            created="2026-01-01", status="clean", body=note,
            stage_root=os.path.join(area, "stage"),
            proposal_id=new_id,
            extra_frontmatter=_extra_frontmatter(concept, records))
    finally:
        for name, value in old.items():
            setattr(config, name, value)
    return new_id
