#!/usr/bin/env python3
"""study_plan_all.py — ONE study plan for the whole vault.

`study_plan.generate` writes the plan for a single course and overwrites
the vault file, so the last build left a plan covering only EVS.  This
renders every course's spine into the same checklist (same ordering rules,
same time estimates), one section per course.

Run:  study_plan_all.py <vault> [<area> ...]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

import study_plan  # noqa: E402

PLAN = "00-Daily-Study-Plan.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault")
    parser.add_argument("areas", nargs="*")
    args = parser.parse_args(argv)
    vault = os.path.expanduser(args.vault)
    state = os.path.expanduser("~/.local/state/secondbrain-development")
    areas = [os.path.expanduser(a) for a in args.areas] or [
        os.path.join(state, f"v2-concepts-{c}")
        for c in ("CN", "CMM", "BDA", "EML", "EVS")]
    sections, grand = [], 0
    for area in areas:
        syllabus_path = os.path.join(area, "syllabus-manifest.json")
        if not os.path.exists(syllabus_path):
            continue
        with open(syllabus_path, encoding="utf-8") as _fh:
            syllabus = json.load(_fh)
        with open(os.path.join(area, "course-manifest.json"),
                                  encoding="utf-8") as _fh:
            manifest = json.load(_fh)
        ordered = study_plan.order_concepts(syllabus, manifest)
        total = sum(study_plan.estimate_minutes(c) for c in ordered)
        grand += total
        lines = [f"## {syllabus.get('course')} — {len(ordered)} concepts "
                 f"(~{total} min)", ""]
        done: list[str] = []
        titles = {c["concept_id"]: (c.get("note_basename")
                                    or c["canonical_title"])
                  for c in syllabus.get("concepts") or []}
        for concept in ordered:
            title = titles[concept["concept_id"]]
            after = [titles[p] for p in concept.get("prerequisites") or []
                     if p in titles and p in done]
            suffix = (f" (after: {', '.join(after)})" if after else "")
            minutes = study_plan.estimate_minutes(concept)
            lines.append(f"- [ ] [[{title}]]{suffix} [~{minutes} min]")
            done.append(concept["concept_id"])
        sections.append("\n".join(lines) + "\n")
    header = ("# All courses — sequential study plan\n\n"
              f"{len(areas)} courses · ~{grand} min total\n\n")
    path = os.path.join(vault, PLAN)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(header + "\n".join(sections))
    print(json.dumps({"path": path, "courses": len(sections),
                      "minutes": grand}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
