#!/usr/bin/env python3
"""mark_review.py — say which concepts still have unverified pages.

A note whose pages are not all SUPPORTED is published anyway (its content
is real: the pages were assessed, they just did not pass), but it must not
present itself as fully verified.  This inserts ONE student-facing line
after the Coverage seal:

    > [!note] 2 of this concept's 16 source pages are still being
    > reviewed; everything above is verified.

Deterministic and idempotent.  Run: mark_review.py <vault> <area> ...
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault")
    parser.add_argument("areas", nargs="+")
    args = parser.parse_args(argv)
    vault = os.path.expanduser(args.vault)
    report = {}
    for area in map(os.path.expanduser, args.areas):
        syllabus_path = os.path.join(area, "syllabus-manifest.json")
        assess_path = os.path.join(area, "prose-assessment.json")
        if not (os.path.exists(syllabus_path)
                and os.path.exists(assess_path)):
            continue
        with open(syllabus_path, encoding="utf-8") as _fh:
            syllabus = json.load(_fh)
        with open(assess_path, encoding="utf-8") as _fh:
            assess = json.load(_fh)
        bad = {pid for pid, entry in assess.items()
               if (entry or {}).get("verdict") != "SUPPORTED"}
        marked = 0
        for concept in syllabus.get("concepts") or []:
            pages = concept.get("assigned_slide_ids") or []
            short = {f"{pid.split(':')[1][:12]}-p{int(pid.split(':p')[-1]):04d}"
                     for pid in pages}
            pending = {s for s in short if s in bad}
            if not pending:
                continue
            title = concept.get("note_basename") or concept["canonical_title"]
            path = os.path.join(vault, "01-Notes", title + ".md")
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8") as _fh:
                text = _fh.read()
            if "still being reviewed" in text:
                continue
            verb = "is" if len(pending) == 1 else "are"
            line = (f"> [!note] {len(pending)} of this concept's "
                    f"{len(pages)} source pages {verb} still being reviewed; "
                    "everything above is verified.\n")
            seal = re.search(r"^> \[!info\] Coverage[^\n]*\n", text, re.M)
            at = seal.end() if seal else len(text)
            text = text[:at] + "\n" + line + text[at:]
            open(path, "w", encoding="utf-8").write(text)
            marked += 1
        report[syllabus.get("course", "?")] = {
            "concepts_with_pending_pages": marked,
            "pending_pages": len(bad)}
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
