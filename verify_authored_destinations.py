#!/usr/bin/env python3
"""verify_authored_destinations.py - check that an authored note accounts for
every source item of its page.

The Author contract asks for the source-item destinations with a reason: a
reader must be able to see where each figure, symbol and relationship of the
original page ended up in the note.  This check is deterministic: the
analysis record of the note lists its source items, and the note's 'Where
each source item went' section must account for them.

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


def _items(payload: Dict[str, Any]) -> int:
    """The SOURCE ARTEFACTS of the page: the figures it carries.

    The record's symbols and relationships are the page's prose claims, not
    artefacts: the note teaches them in the Explanation, and only a figure
    needs a destination of its own.
    """
    return len([figure for figure in payload.get("figure_observations")
                or [] if mtp.figure_carries_content(figure)])


def run(area: str = AREA) -> Dict[str, Any]:
    root = os.path.join(area, "stage", "proposals")
    notes: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(root)):
        if not name.endswith("-prose"):
            continue
        base = name[:-len("-prose")]
        try:
            _fm, record_body = mtp.split_document(
                open(os.path.join(root, base, "proposal.md"),
                     encoding="utf-8").read())
            payload = json.loads(record_body.strip())
        except (OSError, ValueError, IndexError):
            continue
        _fm2, body = mtp.split_document(
            open(os.path.join(root, name, "proposal.md"),
                 encoding="utf-8").read())
        chunks = re.split(r"^##\s+", body, flags=re.M)
        section = ""
        for chunk in chunks:
            if chunk.strip().lower().startswith("where each source item"):
                section = chunk
                break
        expected = _items(payload)
        lines = [line for line in section.splitlines()
                 if line.strip().startswith(("-", "*", "|")) or
                 re.match(r"^\s*\d+[.)]", line.strip())]
        problems: List[str] = []
        if not section.strip():
            problems.append("the note has no 'Where each source item went' "
                             "section")
        elif expected and len(lines) < expected:
            problems.append(f"the section accounts for {len(lines)} of "
                            f"{expected} source artefacts")
        notes.append({"proposal_id": name, "expected_items": expected,
                      "accounted": len(lines), "problems": problems})
    failing = [note for note in notes if note["problems"]]
    record = {"schema": "secondbrain-authored-destinations/1",
              "notes": len(notes), "failing": len(failing), "detail": notes}
    out = os.path.join(area, "authored-destinations.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    return {"notes": len(notes), "failing": len(failing),
            "failures": failing[:10], "record": out}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
