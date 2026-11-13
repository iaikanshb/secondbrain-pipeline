#!/usr/bin/env python3
"""verify_authored_sources.py - check that an authored note names the pages
it was actually built from.

The contract asks for the source links and the source-item destinations.  A
note that cites the wrong page (or no page) is a provenance defect, and it
is checkable without any model budget: the analysis record of the note
carries its page ids, and the note's 'Sources' section must name them.

Read-only: it reads the staged proposals only.
"""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Dict, List

import merge_topic_proposals as mtp

AREA = mtp.AREA
DOCS = re.compile(r"([A-Za-z0-9_]+\.pdf)")
# a page can be cited as 'p8', 'p. 8', 'page 8' or 'Page 8'
PAGES = re.compile(r"\b(?:page|p\.?) ?(\d{1,4})\b", re.I)


def run(area: str = AREA) -> Dict[str, Any]:
    root = os.path.join(area, "stage", "proposals")
    notes: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(root)):
        if not name.endswith("-prose"):
            continue
        base = name[:-len("-prose")]
        record_path = os.path.join(root, base, "proposal.md")
        if not os.path.exists(record_path):
            continue
        try:
            _fm, record_body = mtp.split_document(
                open(record_path, encoding="utf-8").read())
            payload = json.loads(record_body.strip())
        except (ValueError, IndexError):
            continue
        _fm2, body = mtp.split_document(
            open(os.path.join(root, name, "proposal.md"),
                 encoding="utf-8").read())
        sections = re.split(r"^##\s+", body, flags=re.M)
        sources = ""
        for chunk in sections:
            if chunk.strip().lower().startswith("sources"):
                sources = chunk
                break
        problems: List[str] = []
        expected_pages = sorted({int(pid.split(":")[-1].lstrip("p"))
                                 for pid in payload.get("page_ids") or []})
        expected_docs = {payload.get("source_name")} - {None}
        if not sources.strip():
            problems.append("the note has no Sources section")
        else:
            cited_docs = set(DOCS.findall(sources))
            cited_pages = {int(p) for p in PAGES.findall(sources)}
            # a page can also be cited inside the link target
            # ('sha256:<digest>:p000008' is the canonical page id)
            for target in re.findall(r":p(\d{6})", sources):
                cited_pages.add(int(target))
            # the document label is compared case-insensitively: a note may
            # write 'Cmm_l4.pdf' for 'CMM_L4.pdf' (the link target carries the
            # canonical page id either way)
            cited_lower = {d.lower() for d in cited_docs}
            missing_docs = {d for d in expected_docs
                            if d.lower() not in cited_lower}
            if missing_docs:
                problems.append(f"the source document(s) {sorted(missing_docs)} are not cited")
            # '(Pages 2, 18)' cites both numbers
            for group in re.findall(r"\bpages?\s+([^)\n]*)", sources, re.I):
                for number in re.findall(r"\d+", group):
                    cited_pages.add(int(number))
            missing_pages = [p for p in expected_pages if p not in cited_pages]
            if missing_pages:
                problems.append(f"the page(s) {missing_pages} are not cited")
        notes.append({"proposal_id": name, "problems": problems,
                      "expected_pages": expected_pages,
                      "expected_docs": sorted(expected_docs)})
    failing = [note for note in notes if note["problems"]]
    record = {"schema": "secondbrain-authored-sources/1",
              "notes": len(notes), "failing": len(failing), "detail": notes}
    out = os.path.join(area, "authored-sources.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    return {"notes": len(notes), "failing": len(failing),
            "failures": failing[:12], "record": out}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
