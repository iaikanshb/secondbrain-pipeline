#!/usr/bin/env python3
"""stage_course_practice.py - stage the practice file of every lecture.

The practice file is the retrieval-practice half of a lecture: it asks the
question each note teaches, so the reader can answer from memory before
reading the note again.

The body is DETERMINISTIC: it is built from the staged notes (their
central question, their title and the page each came from), so no model
call is made and nothing is invented.  The files are STAGED as protected
proposals in the isolated course area: nothing is written to the live vault
and nothing is promoted.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from typing import Any, Dict, List

import config
import merge_topic_proposals as mtp
import practice

AREA = mtp.AREA
STAGE = os.path.join(AREA, "stage")
VAULT = os.path.join(AREA, "vault")
COURSE = os.environ.get("COURSE_NAME", "CMM")
TODAY = "2026-01-01"


def _notes_by_lecture(area: str) -> Dict[str, List[Dict[str, Any]]]:
    sources: Dict[str, tuple] = {}
    with open(os.path.join(area, "course-manifest.json"), encoding="utf-8") as h:
        manifest = json.load(h)
    for source in manifest["sources"]:
        name = os.path.basename(source["file"])
        for page in source["pages"]:
            sources["sha256:%s:p%06d" % (source["document_sha256"], page)] = (
                name, page)
    by_lecture: Dict[str, List[Dict[str, Any]]] = {}
    for candidate in mtp.candidate_proposals(area):
        payload = candidate["payload"]
        if payload.get("non_note_proposal"):
            continue
        pages = [sources.get(pid) for pid in payload.get("page_ids") or []]
        pages = [page for page in pages if page]
        if not pages:
            continue
        by_lecture.setdefault(pages[0][0], []).append({
            "title": payload.get("title"),
            "question": (payload.get("central_question") or "").strip(),
            "pages": sorted({page for _doc, page in pages}),
        })
    for entries in by_lecture.values():
        entries.sort(key=lambda e: (e["pages"][0], e["title"] or ""))
    return by_lecture


def _title(document: str) -> str:
    match = re.search(r"_L(\d+)", document)
    return f"{COURSE} L{match.group(1)} Practice" if match else document


def _body(document: str, entries: List[Dict[str, Any]]) -> str:
    lines = [f"# Practice - {document}", "",
             f"{len(entries)} questions from {document}. Answer each one from "
             "memory first, then open the linked note and check.", ""]
    for index, entry in enumerate(entries, start=1):
        pages = ", ".join(f"p{page:03d}" for page in entry["pages"])
        question = entry["question"] or f"What does {entry['title']} teach?"
        lines.append(f"{index}. **{question}**")
        lines.append(f"   - recall: [[{entry['title']}]] ({document} {pages})")
        lines.append("")
    return "\n".join(lines)


def run(area: str = AREA, stage_root: str = STAGE,
        vault_root: str = VAULT) -> Dict[str, Any]:
    by_lecture = _notes_by_lecture(area)
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    config.VAULT = vault_root
    config.NOTES = os.path.join(vault_root, "01-Notes")
    config.PRACTICE = os.path.join(vault_root, "04-Practice")
    config.MOCS = os.path.join(vault_root, "05-MOCs")
    staged: List[Dict[str, Any]] = []
    try:
        for document, entries in sorted(by_lecture.items()):
            if len(entries) < 2:
                continue
            candidate = {
                "title": _title(document),
                "course": COURSE,
                "tags": ["practice"],
                "created": TODAY,
                "status": "clean",
                "body": _body(document, entries),
            }
            digest = hashlib.sha256(document.encode("utf-8")).hexdigest()[:8]
            proposal_id = f"{COURSE}-practice-{digest}-000"
            receipt = practice.stage_practice(candidate, source_name=document,
                                              stage_root=stage_root,
                                              proposal_id=proposal_id)
            staged.append({"document": document, "proposal_id": proposal_id,
                           "title": candidate["title"], "questions": len(entries),
                           "relative_path": receipt.get("relative_path")})
    finally:
        for name, value in old.items():
            setattr(config, name, value)
    out = os.path.join(area, "practice.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump({"schema": "secondbrain-course-practice/1",
                   "practice": staged}, handle, indent=1, sort_keys=True)
    return {"practice_files": len(staged), "record": out, "staged": staged}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    args = parser.parse_args()
    result = run(args.area)
    print(json.dumps({"practice_files": result["practice_files"],
                      "record": result["record"]}, indent=1))
