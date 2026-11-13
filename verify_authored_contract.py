#!/usr/bin/env python3
"""verify_authored_contract.py - a deterministic, model-free check that every
authored note follows the concept-note contract.

The source-first assessment is the semantic arbiter; this is the structural
gate that needs no provider budget: every authored concept note must

  * be prose (not a JSON record),
  * carry an `> [!abstract]` callout and a `## Sources` heading (any other
    structure is free),
  * name the source document it was built from,
  * carry at least 80 words of body,
  * carry no leftover template placeholder.

It reads the staged proposals only: nothing is published, nothing is written
to the live vault and no model is called.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List

import merge_topic_proposals as mtp

AREA = mtp.AREA
# a template placeholder: a {word} group that is NOT a LaTeX command
# argument.  An argument group may follow the command (\text{...}), close
# a previous argument (\frac{88.25}{105}: the {105} group), or be a
# script argument (x^{12}, a_{ij}) -- all confirmed live on math-bearing
# notes whose every "placeholder" hit was LaTeX, never a real template
# token.  A TODO marker also counts.
# <br>, <sub>, <sup>, <em>, <strong> are Obsidian-legitimate HTML in
# tables/math, not template leftovers -- the free-structure concept notes
# use them routinely (the 2026-11-04 false positives)
_HTML_TAGS = r"br|sub|sup|em|strong|b|i|u|code|span|mark|kbd"
PLACEHOLDER = re.compile(r"(?<![\\A-Za-z}_^])\{\w+\}|\[TODO\]|\bTODO\b"
                          rf"|<(?!{_HTML_TAGS}>)[a-z_]{{2,20}}>", re.I)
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
    if not re.search(r"(?m)^\s*>\s*\[!abstract\]", text, re.I):
        problems.append("missing [!abstract] callout")
    headings = re.findall(r"^##\s+(.+?)\s*$", text, re.M)
    headings = [h.strip() for h in headings]
    if "sources" not in [h.lower() for h in headings]:
        problems.append("the note has no '## Sources' heading")
    if len(text.split()) < 80:
        problems.append("note is too short")
    if not re.search(r"\.(pdf|PDF)", text):
        problems.append("the note names no source document")
    if PLACEHOLDER.search(_without_verbatim_spans(text)):
        problems.append("a template placeholder is left in the body")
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
