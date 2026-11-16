#!/usr/bin/env python3
"""coverage_audit.py - a deterministic, model-free coverage gate for a
course working area.

Every required page of the course must be claimed by the syllabus:
required pages are the course-manifest pages whose done.json status is
not "blank" (a missing done entry counts as required), and a page is
claimed when some concept assigns it in assigned_slide_ids.  The
syllabus itself must be consistent: no duplicate concept ids, no concept
without assigned pages, no prerequisite naming a concept that does not
exist, and every assigned slide id a real course-manifest page.

Reads course-manifest.json, syllabus-manifest.json and done.json; no
network, no model calls.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Set


def _load_json(area: str, name: str) -> Any:
    """Read one area manifest; missing or unreadable fails loud."""
    path = os.path.join(area, name)
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as error:  # ValueError = invalid JSON
        raise ValueError(f"cannot read {path}: {error}") from error


def audit(area: str) -> Dict[str, Any]:
    manifest = _load_json(area, "course-manifest.json")
    syllabus = _load_json(area, "syllabus-manifest.json")
    done_path = os.path.join(area, "done.json")
    done: Dict[str, Any] = {}
    if os.path.exists(done_path):
        done = _load_json(area, "done.json")

    page_ids: Set[str] = set()
    blank: Set[str] = set()
    for source in manifest["sources"]:
        sha = source["document_sha256"]
        for page in source["pages"]:
            page_id = f"sha256:{sha}:p{page:06d}"
            page_ids.add(page_id)
            status = (done.get(page_id) or {}).get("status")
            if status == "blank":
                blank.add(page_id)
    required = page_ids - blank

    concepts = syllabus["concepts"]
    seen_ids: Set[str] = set()
    duplicates: Set[str] = set()
    assigned: Set[str] = set()
    empty: Set[str] = set()
    for concept in concepts:
        concept_id = concept["concept_id"]
        if concept_id in seen_ids:
            duplicates.add(concept_id)
        seen_ids.add(concept_id)
        slides = concept.get("assigned_slide_ids") or []
        if not slides:
            empty.add(concept_id)
        assigned.update(slides)

    unknown = assigned - page_ids
    unassigned = required - assigned
    missing_by_id: Dict[str, Set[str]] = {}
    for concept in concepts:
        missing = set(concept.get("prerequisites") or []) - seen_ids
        if missing:
            missing_by_id.setdefault(concept["concept_id"], set()).update(
                missing)
    bad_prerequisites: List[Dict[str, Any]] = [
        {"concept_id": concept_id, "missing": sorted(missing)}
        for concept_id, missing in sorted(missing_by_id.items())]

    return {
        "ok": not (unassigned or unknown or empty or duplicates
                   or bad_prerequisites),
        "required_pages": len(required),
        "assigned_pages": len(assigned),
        "unassigned": sorted(unassigned),
        "unknown_ids": sorted(unknown),
        "empty_concepts": sorted(empty),
        "duplicate_ids": sorted(duplicates),
        "bad_prerequisites": bad_prerequisites,
        "blank_pages": len(blank),
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: coverage_audit.py <area>", file=sys.stderr)
        raise SystemExit(2)
    report = audit(sys.argv[1])
    print(json.dumps(report, indent=1, sort_keys=True))
    raise SystemExit(0 if report["ok"] else 1)
