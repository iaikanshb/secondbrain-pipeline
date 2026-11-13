#!/usr/bin/env python3
"""assess_prose_notes.py - source-first assessment of the AUTHORED notes.

The assessor (slice_assess) reads the notes it audits from
``authored-sections.json``.  This module rebuilds that file from the
AUTHORED PROSE notes (the '-prose' proposals), keeping the analysis records
as the read-only source index (the previous file is kept beside it as
evidence), and then runs the accepted assessment over a batch of pages.

Nothing is published and the live vault is never written.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from typing import Any, Dict, List, Optional

import merge_topic_proposals as mtp
import slice_assess

AREA = mtp.AREA
STAGE = os.path.join(AREA, "stage")


def build_sections(area: str = AREA) -> List[Dict[str, Any]]:
    """The authored prose notes as the sections the assessor audits."""
    sections_path = os.path.join(area, "authored-sections.json")
    keep_path = os.path.join(area, "authored-sections.analysis-records.json")
    if os.path.exists(sections_path) and not os.path.exists(keep_path):
        shutil.copyfile(sections_path, keep_path)
    sections: List[Dict[str, Any]] = []
    root = os.path.join(area, "stage", "proposals")
    repaired: Dict[str, str] = {}
    try:
        for page, value in (json.load(open(os.path.join(
                area, "prose-repairs.json"), encoding="utf-8")) or {}).items():
            if value.get("status") == "repaired":
                repaired[value["proposal_id"]] = value["repaired_proposal_id"]
    except (OSError, ValueError):
        repaired = {}
    for name in sorted(os.listdir(root)):
        if not name.endswith("-prose"):
            continue
        if repaired.get(name):
            continue          # superseded by its repair
        body_path = os.path.join(root, name, "proposal.md")
        if not os.path.exists(body_path):
            continue
        frontmatter, body = mtp.split_document(
            open(body_path, encoding="utf-8").read())
        manifest = json.load(open(os.path.join(root, name, "manifest.json"),
                                  encoding="utf-8"))
        payload: Dict[str, Any] = {}
        record_path = os.path.join(area, "stage", "proposals",
                                   name[:-len("-prose")], "proposal.md")
        if os.path.exists(record_path):
            try:
                _fm, record_body = mtp.split_document(
                    open(record_path, encoding="utf-8").read())
                payload = json.loads(record_body.strip())
            except (ValueError, IndexError):
                payload = {}
        repair_id = None
        for original, replacement in repaired.items():
            if name == original:
                repair_id = replacement
        if repair_id:
            repair_body = mtp.split_document(open(os.path.join(
                root, repair_id, "proposal.md"), encoding="utf-8").read())[1]
            body = repair_body
        sections.append({
            "page_ids": payload.get("page_ids") or [],
            "title": manifest.get("relative_path", "").split("/")[-1][:-3],
            "text": body.strip(),
        })
    payload = json.dumps(sections, indent=1, sort_keys=True)
    current = None
    if os.path.exists(sections_path):
        current = open(sections_path, encoding="utf-8").read()
    if current != payload:
        # only rewrite when the content changes: the file's mtime is the
        # boundary between the analysis-record and the prose assessments
        with open(sections_path, "w", encoding="utf-8") as handle:
            handle.write(payload)
    return sections


def pages_of(sections: List[Dict[str, Any]]) -> List[str]:
    out = []
    for section in sections:
        for page_id in section.get("page_ids") or []:
            parts = str(page_id).split(":")
            if len(parts) == 3 and parts[2].startswith("p"):
                out.append(f"{parts[1][:12]}-p{int(parts[2][1:]):04d}")
    return sorted(set(out))


def _assessed(area: str) -> Dict[str, Any]:
    """The pages already assessed against the PROSE notes (resumable).

    A result is a prose assessment when it is NEWER than the prose sections
    file: the analysis-record assessments are older and are not repeated.
    """
    record_path = os.path.join(area, "prose-assessment.json")
    record: Dict[str, Any] = {}
    if os.path.exists(record_path):
        try:
            record = json.load(open(record_path, encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
    sections_path = os.path.join(area, "authored-sections.json")
    boundary = os.path.getmtime(sections_path) if os.path.exists(sections_path) else 0
    results = os.path.join(area, "results")
    if os.path.isdir(results):
        for name in os.listdir(results):
            if not name.endswith(".json"):
                continue
            page_id = name.split(".r")[0].replace(".json", "")
            path = os.path.join(results, name)
            if os.path.getmtime(path) <= boundary:
                continue          # an earlier (analysis-record) assessment
            if page_id in record:
                continue
            try:
                data = json.load(open(path, encoding="utf-8"))
            except (OSError, ValueError):
                continue
            parsed = slice_assess._extract_json(data.get("text") or "") or {}
            record[page_id] = {"verdict": parsed.get("verdict"),
                               "omissions": parsed.get("omissions") or []}
    return record


def run(area: str = AREA, limit: int = 20,
        only: Optional[List[str]] = None) -> Dict[str, Any]:
    sections = build_sections(area)
    pages = pages_of(sections)
    record = _assessed(area)
    with open(os.path.join(area, "prose-assessment.json"), "w",
              encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    batch = [page for page in pages if page not in record]
    if only:
        batch = [page for page in batch if page in set(only)]
    batch = batch[:limit]
    result = slice_assess.run(root=area, dispatch=True, recovery_round=20,
                               transport="native",
                               model="gemini-flash-lite-latest",
                               only_pages=batch)
    verdicts: Dict[str, Any] = {}
    for page_id in batch:
        path = os.path.join(area, "results", page_id + ".json")
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        parsed = slice_assess._extract_json(data.get("text") or "") or {}
        verdicts[page_id] = {"verdict": parsed.get("verdict"),
                             "omissions": len(parsed.get("omissions") or [])}
    for page_id, value in verdicts.items():
        record[page_id] = {"verdict": value["verdict"],
                           "omissions": value["omissions"]}
    with open(os.path.join(area, "prose-assessment.json"), "w",
              encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    unsupported = sorted(page for page, value in record.items()
                         if value.get("verdict") != "SUPPORTED")
    return {"sections": len(sections), "pages_in_scope": len(pages),
            "assessed_total": len(record), "this_batch": len(verdicts),
            "unsupported": unsupported, "verdicts": verdicts,
            "dispatch": result.get("dispatched") if isinstance(result, dict)
            else None}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args()
    print(json.dumps(run(args.area, args.limit, args.only), indent=1)[:4000])
