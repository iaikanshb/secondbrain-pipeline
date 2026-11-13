#!/usr/bin/env python3
"""stage_course_mocs.py - stage the lecture study maps of a course.

The course area staged the topic notes only.  A lecture map (a study map)
is the other half of the reading experience: it is the checklist that links
every note a lecture produced, so a reader can walk the lecture in order.

The map body is DETERMINISTIC: it is built from the staged notes (their
title, their central question and the page each came from), so no model
call is made, nothing is guessed and every note of the lecture is linked
exactly once.  The maps are STAGED as protected proposals in the isolated
course area: nothing is written to the live vault and nothing is promoted.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any, Dict, List

import config
import merge_topic_proposals as mtp
import moc

AREA = os.environ.get(
    "COURSE_AREA",
    "/home/iaikansh/.local/state/secondbrain-development/whole-course")
STAGE = os.path.join(AREA, "stage")
VAULT = os.path.join(AREA, "vault")
COURSE = os.environ.get("COURSE_NAME", "CMM")
TODAY = "2026-01-01"


def _page_sources(area: str) -> Dict[str, tuple]:
    """page id -> (document file, page number)."""
    with open(os.path.join(area, "course-manifest.json"), encoding="utf-8") as h:
        manifest = json.load(h)
    out: Dict[str, tuple] = {}
    for source in manifest["sources"]:
        name = os.path.basename(source["file"])
        for page in source["pages"]:
            out["sha256:%s:p%06d" % (source["document_sha256"], page)] = (
                name, page)
    return out


def _notes_by_lecture(area: str) -> Dict[str, List[Dict[str, Any]]]:
    """Every candidate note, grouped by the lecture its pages came from."""
    sources = _page_sources(area)
    by_lecture: Dict[str, List[Dict[str, Any]]] = {}
    for candidate in mtp.candidate_proposals(area):
        payload = candidate["payload"]
        pages = [sources.get(pid) for pid in payload.get("page_ids") or []]
        pages = [page for page in pages if page]
        if not pages:
            continue
        document = pages[0][0]
        entry = {
            "title": payload.get("title"),
            "question": payload.get("central_question") or "",
            "document": document,
            "pages": sorted({page for _doc, page in pages}),
            "relative_path": candidate["manifest"]["relative_path"],
        }
        by_lecture.setdefault(document, []).append(entry)
    for entries in by_lecture.values():
        entries.sort(key=lambda e: (e["document"], e["pages"][0], e["title"] or ""))
    return by_lecture


def _body(document: str, entries: List[Dict[str, Any]]) -> str:
    lines = [f"# Study map - {document}", "",
             f"{len(entries)} notes from {document}. Every note of this "
             "lecture is linked exactly once, in the order the pages were "
             "filed.", "",
             "## Notes in order", ""]
    for entry in entries:
        pages = ", ".join(f"p{page:03d}" for page in entry["pages"])
        question = (entry["question"] or "").strip()
        lines.append(f"- [[{entry['title']}]] ({document} {pages})"
                     + (f" - {question}" if question else ""))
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
                continue        # a walkthrough of one note is noise
            base = os.path.splitext(document)[0]
            candidate = {
                "title": f"{COURSE} - {base} MOC",
                "course": COURSE,
                "tags": ["moc", "lecture-moc"],
                "source": document,
                "created": TODAY,
                "moc_type": "lecture-moc",
                "status": "clean",
                "body": _body(document, entries),
            }
            digest = hashlib.sha256(document.encode("utf-8")).hexdigest()[:8]
            proposal_id = f"{COURSE}-moc-{digest}-000"
            receipt = moc.stage_lecture_moc(candidate, source_name=document,
                                            stage_root=stage_root,
                                            proposal_id=proposal_id)
            staged.append({"document": document, "proposal_id": proposal_id,
                           "title": candidate["title"],
                           "notes": len(entries),
                           "relative_path": receipt.get("relative_path")})
    finally:
        for name, value in old.items():
            setattr(config, name, value)
    out = os.path.join(area, "mocs.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump({"schema": "secondbrain-course-mocs/1",
                   "mocs": staged}, handle, indent=1, sort_keys=True)
    return {"lecture_mocs": len(staged), "record": out, "staged": staged}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    args = parser.parse_args()
    result = run(args.area)
    print(json.dumps({"lecture_mocs": result["lecture_mocs"],
                      "record": result["record"]}, indent=1))
