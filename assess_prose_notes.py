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
from typing import Any, Dict, List, Optional, Tuple

import merge_topic_proposals as mtp
import slice_assess

AREA = mtp.AREA
STAGE = os.path.join(AREA, "stage")


def build_sections(area: str = AREA,
                  use_repair: bool = True) -> List[Dict[str, Any]]:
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
        if use_repair and repaired.get(name):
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
    payload_json = json.dumps(sections, indent=1, sort_keys=True)
    current: Optional[str] = None
    if os.path.exists(sections_path):
        current = open(sections_path, encoding="utf-8").read()
    if current != payload_json:
        # only rewrite when the content changes: the file's mtime is the
        # boundary between the analysis-record and the prose assessments
        with open(sections_path, "w", encoding="utf-8") as handle:
            handle.write(payload_json)
    return sections


def pages_of(sections: List[Dict[str, Any]]) -> List[str]:
    out = []
    for section in sections:
        for page_id in section.get("page_ids") or []:
            parts = str(page_id).split(":")
            if len(parts) == 3 and parts[2].startswith("p"):
                out.append(f"{parts[1][:12]}-p{int(parts[2][1:]):04d}")
    return sorted(set(out))


def _summary(parsed: Dict[str, Any]) -> Dict[str, Any]:
    """What the assessment said, with its reasons kept.

    The claim detail is why a verdict is not SUPPORTED: without it a
    CONTRADICTED page reaches the repair with nothing named, and the
    contradiction cannot be reported to the reader either.
    """
    contradicted: List[str] = []
    for claim in parsed.get("claims") or []:
        if not isinstance(claim, dict):
            continue
        verdict = str(claim.get("verdict") or "").upper()
        if verdict not in ("CONTRADICTED", "UNSUPPORTED", "NOT_ON_PAGE"):
            continue
        contradicted.append("%s: %s (the page shows: %s)" % (
            verdict, str(claim.get("claim") or "").strip(),
            str(claim.get("evidence") or "").strip()))
    omissions: List[str] = []
    for item in parsed.get("omissions") or []:
        text = str(item).strip()
        if text:
            omissions.append(text)
    return {"verdict": parsed.get("verdict"), "omissions": omissions,
            "contradicted": contradicted,
            "notes": str(parsed.get("notes") or "").strip()}


def _read_result(path: str) -> Optional[Dict[str, Any]]:
    """One result file summarised, or None when it cannot be read.

    A truncated or empty response is NOT an assessment: recording it would
    pin the page to a verdict it never got and hide the failure, so the page
    is left out of the record and assessed again.
    """
    try:
        data = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None
    parsed = slice_assess._extract_json(data.get("text") or "")
    if not isinstance(parsed, dict) or not parsed.get("verdict"):
        return None
    return _summary(parsed)


def _newest_result(area: str, page_id: str) -> Optional[str]:
    """The newest result file of one page (attempts are numbered ``.rN``)."""
    results = os.path.join(area, "results")
    if not os.path.isdir(results):
        return None
    found = [os.path.join(results, name) for name in os.listdir(results)
             if name.split(".r")[0].replace(".json", "") == page_id]
    return max(found, key=os.path.getmtime) if found else None


def _assessed(area: str) -> Tuple[Dict[str, Any], List[str]]:
    """The pages already assessed against the PROSE notes (resumable).

    A result is a prose assessment when it is NEWER than the prose sections
    file: the analysis-record assessments are older and are not repeated.
    A page whose response could not be read is returned as unassessed, not
    recorded.
    """
    record_path = os.path.join(area, "prose-assessment.json")
    record: Dict[str, Any] = {}
    unassessed: List[str] = []
    if os.path.exists(record_path):
        try:
            persisted = json.load(open(record_path, encoding="utf-8"))
        except (OSError, ValueError):
            persisted = {}
        for page, value in persisted.items():
            if isinstance(value, dict) and value.get("verdict"):
                record[page] = value
            else:
                unassessed.append(page)   # a response that was never read
    sections_path = os.path.join(area, "authored-sections.json")
    boundary = os.path.getmtime(sections_path) if os.path.exists(sections_path) else 0
    results = os.path.join(area, "results")
    if os.path.isdir(results):
        # only the NEWEST result per page is the truth, and only results
        # newer than the prose sections are prose assessments: this keeps the
        # re-seed cheap (one file per page, not one per file)
        newest: Dict[str, str] = {}
        for name in os.listdir(results):
            if not name.endswith(".json"):
                continue
            path = os.path.join(results, name)
            if os.path.getmtime(path) <= boundary:
                continue          # an earlier (analysis-record) assessment
            page_id = name.split(".r")[0].replace(".json", "")
            current = newest.get(page_id)
            if current is None or os.path.getmtime(path) > os.path.getmtime(
                    os.path.join(results, current)):
                newest[page_id] = name
        for page_id, name in newest.items():
            summary = _read_result(os.path.join(results, name))
            if summary is None:
                record.pop(page_id, None)
                if page_id not in unassessed:
                    unassessed.append(page_id)
                continue
            record[page_id] = summary
    return record, sorted(unassessed)


def run(area: str = AREA, limit: int = 20,
        only: Optional[List[str]] = None,
        use_repair: bool = True) -> Dict[str, Any]:
    sections = build_sections(area, use_repair)
    pages = pages_of(sections)
    record, unassessed = _assessed(area)
    # the record is the coverage of the notes the sections carry: a page no
    # note carries any more (an entry left behind by the earlier
    # analysis-record phase) is not coverage and is dropped, not counted
    wanted = set(pages)
    out_of_scope = sorted(page for page in record if page not in wanted)
    for page in out_of_scope:
        record.pop(page)
    with open(os.path.join(area, "prose-assessment.json"), "w",
              encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    batch = [page for page in pages if page not in record]
    if only:
        batch = [page for page in batch if page in set(only)]
    batch = batch[:limit]
    result = slice_assess.run(root=area, dispatch=True, recovery_round=20,
                               transport="native",
                               model="gemini-flash-latest",
                               only_pages=batch)
    verdicts: Dict[str, Any] = {}
    for page_id in batch:
        path = _newest_result(area, page_id)
        summary = _read_result(path) if path else None
        if summary is None:
            if page_id not in unassessed:
                unassessed.append(page_id)
            continue
        verdicts[page_id] = summary
    for page_id, value in verdicts.items():
        record[page_id] = value
    with open(os.path.join(area, "prose-assessment.json"), "w",
              encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    unsupported = sorted(page for page, value in record.items()
                         if value.get("verdict") != "SUPPORTED")
    return {"sections": len(sections), "pages_in_scope": len(pages),
            "assessed_total": len(record), "this_batch": len(verdicts),
            "unsupported": unsupported, "verdicts": verdicts,
            "unassessed": sorted(unassessed),
            "out_of_scope": out_of_scope,
            "dispatch": result.get("dispatched") if isinstance(result, dict)
            else None}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--use-pre-repair", action="store_true",
                        help="audit the PRE-repair notes (the restore)")
    args = parser.parse_args()
    print(json.dumps(run(args.area, args.limit, args.only,
                           not args.use_pre_repair), indent=1)[:4000])
