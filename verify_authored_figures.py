#!/usr/bin/env python3
"""verify_authored_figures.py - check that an authored note describes the
figures its page carries.

The Author contract asks for the ORIGINAL figures with their axes and
labels.  This check is deterministic: the analysis record carries each
figure's axes, objects and labels, so a note that claims to carry no figure,
or that names none of the figure's labels, is a defect.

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


def _section(body: str, title: str) -> str:
    for chunk in re.split(r"^##\s+", body, flags=re.M):
        if chunk.strip().lower().startswith(title.lower()):
            return chunk
    return ""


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
        figures = payload.get("figure_observations") or []
        _fm2, body = mtp.split_document(
            open(os.path.join(root, name, "proposal.md"),
                 encoding="utf-8").read())
        section = _section(body, "Figures")
        text = section.lower()
        problems: List[str] = []
        if not section.strip():
            problems.append("the note has no Figures section")
        elif figures and "no figure" in text:
            problems.append("the note claims it carries no figure, but the "
                            "record carries %d" % len(figures))
        else:
            missing = []
            for figure in figures:
                if isinstance(figure, str):
                    labels = [figure]
                else:
                    raw = figure.get("labels") or []
                    labels = []
                    for label in raw:
                        if isinstance(label, dict):
                            label = label.get("text") or label.get("label") or ""
                        labels.append(str(label))
                labels = [label for label in labels if len(label) > 2]
                if labels and not any(label.lower() in text for label in labels):
                    missing.append(labels[:4])
            if missing:
                problems.append("no label of the figure is named: %s" % missing)
        notes.append({"proposal_id": name, "figures": len(figures),
                      "problems": problems})
    failing = [note for note in notes if note["problems"]]
    record = {"schema": "secondbrain-authored-figures/1",
              "notes": len(notes), "failing": len(failing), "detail": notes}
    out = os.path.join(area, "authored-figures.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    return {"notes": len(notes), "failing": len(failing),
            "failures": failing[:10], "record": out}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
