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


def _denies_every_figure(section: str) -> bool:
    """Does the whole Figures section say 'no figure' and nothing else?

    A merged note covers several pages and some of them carry no figure, so
    it legitimately writes 'this page carries no figure' for those pages
    while describing the figures of the others.  A denial is only a
    contradiction with the record when the section makes no other claim;
    parenthetical asides explain the denial and do not count as claims.
    """
    without_asides = re.sub(r"\([^)]*\)", " ", section)
    claims = [claim for claim in re.split(r"(?<=[.!?;])\s+|\n\s*[-*]\s+",
                                          without_asides) if claim.strip()]
    return bool(claims) and all("no figure" in claim.lower()
                                for claim in claims)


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
        figures = [figure for figure in payload.get("figure_observations")
                   or [] if mtp.figure_carries_content(figure)]
        _fm2, body = mtp.split_document(
            open(os.path.join(root, name, "proposal.md"),
                 encoding="utf-8").read())
        section = _section(body, "Figures")
        text = section.lower()
        problems: List[str] = []
        if not section.strip():
            problems.append("the note has no Figures section")
        elif figures and _denies_every_figure(section):
            problems.append("the note claims it carries no figure, but the "
                            "record carries %d" % len(figures))
        else:
            missing = []
            for figure in figures:
                labels = [label for label in mtp.figure_label_texts(figure)
                          if len(label) > 2]
                if labels and not any(
                        mtp.figure_label_named(text, label)
                        for label in labels):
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
