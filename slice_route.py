#!/usr/bin/env python3
"""slice_route.py — the route pieces the Phase 1 gate still needs.

The slice has notes and assessments; the plan's route also needs

  * a **course plan** over the source-item ledger (central questions,
    knowledge units, prerequisites, lecture contributions and the links
    between units), and
  * a **practice** authoring step: the ORIGINAL questions of the lecture,
    with their wording, numbering, subparts, givens and page references
    preserved, and
  * a **retrieval** step: the relevant passages of the lecture sources for
    a unit, from an ISOLATED index (the live vault is never read for
    indexing and never written).

Everything here runs in the slice area and is staged through the accepted
protected route: no live-vault write, no promotion, no ownership grant.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from typing import Any, Dict, List, Optional, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config  # noqa: E402
import slice_author  # noqa: E402
import slice_assess  # noqa: E402

PLAN_MODEL = "gemini-flash-latest"

PLAN_PROMPT = """You are building the COURSE PLAN for a two-lecture slice from the
source-item ledger below. The ledger is the CLIENT'S record of what each
page actually contains; it is authoritative about WHAT EXISTS, never about
what to conclude.

LEDGER (one entry per page):
{ledger}

Produce JSON only, in exactly this shape:
{{"central_questions": ["..."],
 "units": [{{"unit_id": "...", "title": "...", "central_question": "...",
   "prerequisites": ["unit_id or title"], "lecture": "CMM_L5|EML_Lecture4_GC",
   "contribution": "what this page contributes to the course"}}],
 "links": [{{"from": "unit_id", "to": "unit_id", "reason": "..."}}],
 "course_map": "a short narrative of the course's route through the units"}}"""


def _call(prompt: str, image: Optional[bytes] = None) -> str:
    """One accounted call through the ordinary route (the free keys)."""
    import gemini_client
    old = config.EXTRA_GEMINI_KEYS_FILES
    old_model = config.GEMINI_MODEL
    config.EXTRA_GEMINI_KEYS_FILES = (
        *old, "/home/iaikansh/secondbrain-pipeline/gemini_keys.txt")
    config.GEMINI_MODEL = PLAN_MODEL
    try:
        if image is None:
            return gemini_client.text_call(prompt)
        return gemini_client.vision_call(prompt, image, "image/png")
    finally:
        config.EXTRA_GEMINI_KEYS_FILES = old
        config.GEMINI_MODEL = old_model


# --------------------------------------------------------------- the plan

def build_cloud_plan(root: str = slice_assess.SLICE_ROOT) -> Dict[str, Any]:
    """One cloud plan over the source-item ledger (one accounted call)."""
    sections = json.load(open(os.path.join(root, "authored-sections.json"),
                              encoding="utf-8"))
    ledger = []
    for section in sections:
        pid = (section.get("page_ids") or [""])[0]
        lecture = "EML_Lecture4_GC" if pid.startswith("sha256:79aedbb") else "CMM_L5"
        page = int(pid[-4:]) if pid[-4:].isdigit() else 0
        ledger.append({"unit_id": f"{lecture}-p{page:02d}", "lecture": lecture,
                       "page": page, "title": section.get("title"),
                       "central_question": section.get("central_question")})
    prompt = PLAN_PROMPT.format(ledger=json.dumps(ledger, indent=1)[:24000])
    text = _call(prompt)
    plan = slice_assess._extract_json(text)
    if not isinstance(plan, dict):
        return {"status": "no_parseable_plan", "raw_chars": len(text or "")}
    plan["kind"] = "cloud course plan over the client source-item ledger"
    plan["ledger_units"] = len(ledger)
    path = os.path.join(root, "course-plan-cloud.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(plan, handle, indent=1, sort_keys=True)
    return plan


# ------------------------------------------------------------ the practice

# a REAL question marker: a question mark, an explicit exercise/question
# label, or a numbered exercise item.  A bare keyword match is far too noisy
# (it matched "variance ... That is, even ...").
QUESTION_HINTS = re.compile(
    r"(^|\b)(mental exercise|question|exercise|problem|homework|"
    r"assignment|quiz|problem set|self-test)\b", re.I)


def _page_text(doc: Any, page: int) -> str:
    """The page's text layer, always as a string."""
    text = doc[page - 1].get_text()
    return text if isinstance(text, str) else ""


def original_questions(spec: Dict[str, Any], page: int) -> List[str]:
    """The ORIGINAL questions of a page, verbatim from the source's text.

    Nothing is reworded: the plan requires the original wording, the
    numbering, the subparts and the givens to be preserved.
    """
    import pymupdf
    with pymupdf.open(spec["file"]) as doc:
        if not 1 <= page <= doc.page_count:
            return []
        text = doc[page - 1].get_text("text")
        if not isinstance(text, str):
            text = ""
    questions: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if len(stripped) < 8 or len(stripped) > 400:
            continue
        if stripped.endswith("?") or QUESTION_HINTS.search(stripped):
            questions.append(stripped)
        elif re.match(r"^\(?\d+[.)]\s+\S", stripped) and len(stripped) > 12:
            questions.append(stripped)
    return questions


def author_practice(spec: Dict[str, Any], page: int) -> Optional[Dict[str, Any]]:
    """One practice record for a page, with the original questions kept."""
    questions = original_questions(spec, page)
    if not questions:
        return None
    page_id = f"sha256:{spec['document_sha256']}:p{page:06d}"
    listing = "\n".join(f"- {q}" for q in questions)
    prompt = (
        "You are writing the PRACTICE material for ONE lecture page. The "
        "ORIGINAL questions of the page are listed below; they are the "
        "source of truth and MUST be reproduced with their original "
        "wording, numbering, subparts, givens and units. Add only the "
        "worked guidance a learner needs; never invent a new question and "
        "never change a number.\n\nORIGINAL QUESTIONS:\n" + listing + "\n\n"
        'Answer with JSON only: {"practice": [{"page_ids": ["' + page_id + '"], '
        '"title": "...", "question": "the original question, verbatim", '
        '"givens": ["..."], "guidance": "..."}]}')
    text = _call(prompt)
    data = slice_assess._extract_json(text)
    if not isinstance(data, dict) or not (data.get("practice") or []):
        return None
    record = data["practice"][0]
    record["page_ids"] = [page_id]
    record["original_questions"] = questions
    return record


# -------------------------------------------------------------- retrieval

def is_blank_page(spec: Dict[str, Any], page: int,
                  dpi: int = 72, max_ink: float = 0.015) -> bool:
    """True when the rendered page carries no visible content.

    The plan requires that a page verified blank by pixels is recorded with
    that reason and gets NO model call: a slide deck's build-up frames are
    empty on purpose, and asking a model to teach an empty page wastes the
    allowance and invents content.
    """
    import pymupdf
    with pymupdf.open(spec["file"]) as doc:
        if not 1 <= page <= doc.page_count:
            return True
        text = doc[page - 1].get_text("text")
        text = text if isinstance(text, str) else ""
        pixmap = doc[page - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    if len(text.strip()) >= 3:
        return False          # it has words: it is not blank
    samples = pixmap.samples
    if not samples:
        return True
    ink = sum(1 for value in samples if value < 245)
    # an empty slide frame is about 0.9% of the pixels; any real content
    # (a title, a figure, a table) is well above that
    return (ink / len(samples)) < max_ink


def build_isolated_index(root: str = slice_assess.SLICE_ROOT) -> Dict[str, Any]:
    """An ISOLATED FTS index over the slice's own sources (no vault access)."""
    import pymupdf
    manifest = slice_assess.load_manifest(root)
    db_path = os.path.join(root, "slice-index.sqlite")
    if os.path.exists(db_path):
        os.unlink(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE VIRTUAL TABLE pages USING fts5("
                     "document, page, body)")
        rows = 0
        for spec in manifest["sources"]:
            with pymupdf.open(spec["file"]) as doc:
                for page in range(1, doc.page_count + 1):
                    text = _page_text(doc, page)
                    conn.execute("INSERT INTO pages VALUES (?,?,?)",
                                 (os.path.basename(spec["file"]), str(page), text))
                    rows += 1
        conn.commit()
    finally:
        conn.close()
    return {"index": db_path, "pages": rows,
            "note": "the live vault is never indexed and never written"}


def retrieve(index_path: str, query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """The relevant passages of the slice's sources for a query."""
    conn = sqlite3.connect(index_path)
    try:
        rows = conn.execute(
            "SELECT document, page, snippet(pages, 2, '<', '>', '...', 12) "
            "FROM pages WHERE pages MATCH ? ORDER BY rank LIMIT ?",
            (query, limit)).fetchall()
    finally:
        conn.close()
    return [{"document": d, "page": int(p), "passage": s} for d, p, s in rows]
