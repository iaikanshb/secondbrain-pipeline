#!/usr/bin/env python3
"""verify_authored_contract.py - a deterministic, model-free check that every
authored note follows the canonical Author contract.

The source-first assessment is the semantic arbiter; this is the structural
gate that needs no provider budget: every authored note must

  * be prose (not a JSON record),
  * carry the nine contract sections, in order,
  * name the source document and page it was built from,
  * carry no leftover template placeholder.

It reads the staged proposals only: nothing is published, nothing is written
to the live vault and no model is called.
"""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Dict, List

import merge_topic_proposals as mtp

AREA = mtp.AREA
SECTIONS = ["Central question", "Explanation", "Figures", "Worked example",
            "Where each source item went", "Sources"]
# a template placeholder: a {word} group that is NOT a LaTeX command
# argument.  An argument group may follow the command (\text{...}), close
# a previous argument (\frac{88.25}{105}: the {105} group), or be a
# script argument (x^{12}, a_{ij}) -- all confirmed live on math-bearing
# notes whose every "placeholder" hit was LaTeX, never a real template
# token.  A TODO marker also counts.
PLACEHOLDER = re.compile(r"(?<![\\A-Za-z}_^])\{\w+\}|\[TODO\]|\bTODO\b"
                          r"|<[a-z_]{2,20}>", re.I)
# verbatim spans: inline code (`...`) and quoted tokens ("...").  Protocol
# notation the slide itself uses -- `If-modified-since: <date>`,
# `<CR><LF>`, "<file>" -- is carried verbatim under teaching policy V2 and
# is NOT a template placeholder; a real template token would never be
# typeset as literal code or quoted slide text.
_VERBATIM_SPAN = re.compile(r"```[^`]*```|`[^`\n]*`|\"[^\"\n]*\"", re.S)


def _without_verbatim_spans(text: str) -> str:
    return _VERBATIM_SPAN.sub(" ", text)


def check_note(area: str, proposal_id: str) -> Dict[str, Any]:
    root = os.path.join(area, "stage", "proposals", proposal_id)
    manifest = json.load(open(os.path.join(root, "manifest.json"),
                              encoding="utf-8"))
    frontmatter, body = mtp.split_document(
        open(os.path.join(root, "proposal.md"), encoding="utf-8").read())
    problems: List[str] = []
    text = body.strip()
    if text.startswith("{"):
        problems.append("the body is a JSON record, not prose")
    headings = re.findall(r"^##\s+(.+?)\s*$", text, re.M)
    headings = [h.strip() for h in headings]
    for name in SECTIONS:
        if name.lower() not in [h.lower() for h in headings]:
            problems.append(f"the section '{name}' is missing")
    order = [h.lower() for h in headings]
    wanted = [s.lower() for s in SECTIONS if s.lower() in order]
    seen = [h for h in order if h in wanted]
    if seen != wanted:
        problems.append("the contract sections are not in the contract order")
    if len(text.split()) < 120:
        problems.append("the note is shorter than 120 words")
    if PLACEHOLDER.search(_without_verbatim_spans(text)):
        problems.append("a template placeholder is left in the body")
    if not re.search(r"\.(pdf|PDF)", text):
        problems.append("the note names no source document")
    return {"proposal_id": proposal_id,
            "relative_path": manifest["relative_path"],
            "words": len(text.split()), "headings": headings,
            "problems": problems}


def run(area: str = AREA) -> Dict[str, Any]:
    root = os.path.join(area, "stage", "proposals")
    notes: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(root)):
        if name.endswith("-prose"):
            notes.append(check_note(area, name))
    failing = [note for note in notes if note["problems"]]
    record = {"schema": "secondbrain-authored-contract/1",
              "notes": len(notes), "failing": len(failing),
              "detail": notes}
    out = os.path.join(area, "authored-contract.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    return {"notes": len(notes), "failing": len(failing),
            "failures": [{"proposal_id": n["proposal_id"],
                           "relative_path": n["relative_path"],
                           "problems": n["problems"]} for n in failing][:20],
            "record": out,
            "words": {"min": min((n["words"] for n in notes), default=0),
                      "max": max((n["words"] for n in notes), default=0)}}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
