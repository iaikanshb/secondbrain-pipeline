#!/usr/bin/env python3
"""moc_metadata.py — give the MOC layer frontmatter + a course hub.

The MOCs were written as bare markdown (no properties), so a filter on
`course: CN` renders them as empty nodes and they cannot carry navigation.
This pass:
  * adds frontmatter (title/type/course/courses/tags/status) to every MOC,
  * writes one course hub per course: the study order of concept notes,
    the deck MOCs, and the concept MOCs for that course.

Idempotent: notes that already carry frontmatter are left untouched.
Run:  moc_metadata.py <vault> <course-area-dir> [<course> ...]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys


def _courses_from_catalog(catalog: dict, deck: str) -> str | None:
    """The course that owns a deck.  The MOC title drops the file's
    extension (`CN_L6 MOC` for `CN_L6.pdf`), so compare stems -- matching
    the raw names made every such deck fall back to whichever course area
    was being processed, which mislabelled 15 CN deck MOCs as EVS."""
    stem = os.path.splitext(deck)[0]
    for course, spec in catalog.items():
        if course.startswith("_") or not isinstance(spec, dict):
            continue
        names = [spec.get("textbook") or ""] + list((spec.get("aliases") or {}).keys())
        for key in ("decks", "tutorials", "tutorial_solutions", "quizzes",
                    "exams", "assignments", "readings", "practice"):
            names.extend(spec.get(key) or [])
        if any(os.path.splitext(str(n))[0] == stem for n in names if n):
            return str(course)
    return None


def _frontmatter(lines: list[str]) -> str:
    return "---\n" + "\n".join(lines) + "\n---\n\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault")
    parser.add_argument("area")
    args = parser.parse_args(argv)
    vault = os.path.expanduser(args.vault)
    area = os.path.expanduser(args.area)
    mocs = os.path.join(vault, "05-MOCs")
    catalog_path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "docs", "COURSES_V2.json")
    catalog = json.load(open(catalog_path, encoding="utf-8"))
    syllabus_path = os.path.join(area, "syllabus-manifest.json")
    syllabus = json.load(open(syllabus_path, encoding="utf-8")) \
        if os.path.exists(syllabus_path) else {"concepts": []}
    course: str = str(syllabus.get("course") or "?")

    tagged = 0
    for name in sorted(os.listdir(mocs)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(mocs, name)
        text = open(path, encoding="utf-8").read()
        if text.startswith("---\n"):
            continue
        title = name[:-3]
        if title.endswith(" MOC"):
            deck = title[:-len(" MOC")]
            deck_course = _courses_from_catalog(catalog, deck) or course
            fm = _frontmatter([
                f"title: {title}", "type: moc",
                f"course: {deck_course}", "tags:", "- moc",
                f"- {deck_course.lower()}",
                "created: '2026-01-01'", "status: clean"])
            tagged += 1
        elif title.startswith(("Concept - ", "Concept ")):
            courses = sorted(set(re.findall(r"^###\s+([A-Z]{2,4})\s*$",
                                            text, re.M)))
            fm = _frontmatter([
                f"title: {title}", "type: moc",
                *( [f"course: {courses[0]}"] if len(courses) == 1 else
                   ["course: multi"] ),
                "courses: [" + ", ".join(courses) + "]" if courses else
                "courses: []",
                "tags:", "- moc", "- concept",
                "created: '2026-01-01'", "status: clean"])
            tagged += 1
        elif title == "Course Index":
            fm = _frontmatter(["title: Course Index", "type: moc",
                               "course: multi", "tags:", "- moc", "- index",
                               "created: '2026-01-01'", "status: clean"])
            tagged += 1
        else:
            fm = _frontmatter([f"title: {title}", "type: moc",
                               f"course: {course}", "tags:", "- moc",
                               "created: '2026-01-01'", "status: clean"])
            tagged += 1
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(fm + text)

    # course hub: the study order, decks, and concept MOCs for this course
    hub_path = os.path.join(mocs, f"{course} Course MOC.md")
    titles = {c["concept_id"]: (c.get("note_basename")
                                or c["canonical_title"])
              for c in syllabus.get("concepts") or []}
    lines = [f"# {course} — course map", "",
             "Study order (the concept spine; prerequisites first):", ""]
    for index, concept in enumerate(syllabus.get("concepts") or [], 1):
        title = titles[concept["concept_id"]]
        prereqs = concept.get("prerequisites") or []
        after = (" — after "
                 + ", ".join(f"[[{titles[p]}]]" for p in prereqs if p in titles)
                 if prereqs else "")
        lines.append(f"{index}. [[{title}]]{after}")
    decks = sorted({
        os.path.basename(str(s.get("file")))
        for s in (json.load(open(os.path.join(area, "course-manifest.json"),
                                 encoding="utf-8")).get("sources") or [])
    }) if os.path.exists(os.path.join(area, "course-manifest.json")) else []
    if decks:
        lines += ["", "Decks:", ""]
        lines += [f"- [[{deck[:-4]} MOC]]" for deck in decks]
    with open(hub_path, "w", encoding="utf-8") as handle:
        handle.write(_frontmatter([
            f"title: {course} Course MOC", "type: moc",
            f"course: {course}", "tags:", "- moc", "- hub",
            "created: '2026-01-01'", "status: clean"])
            + "\n".join(lines) + "\n")
    print(json.dumps({"mocs_tagged": tagged, "hub": hub_path}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
