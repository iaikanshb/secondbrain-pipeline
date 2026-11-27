#!/usr/bin/env python3
"""moc_metadata.py — give the MOC layer accurate frontmatter + visual Course MOCs.

Fixes:
  * Always re-syncs Deck MOC frontmatter from COURSES_V2.json (heals mis-tagged
    `course: EVS` decks on BDA/CMM/EML).
  * Orders every `<COURSE> Course MOC.md` topologically via study_plan.order_concepts()
    (fixes EML's forward prerequisite bug).
  * Renders a clickable Mermaid `flowchart TD` prerequisite DAG at the top of each
    Course MOC for ADHD visual spatial scaffolding.
  * Lists ONLY deck MOCs that actually exist on disk (0 dangling links, 0 empty Decks:).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import study_plan  # noqa: E402


def _courses_from_catalog(catalog: dict, deck: str) -> str | None:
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


def _strip_frontmatter(text: str) -> str:
    m = re.match(r"^---\n.*?\n---\n*", text, re.S)
    return text[m.end():] if m else text


def _mermaid_label(text: str, limit: int = 44) -> str:
    clean = re.sub(r'["\[\](){}<>#&]', "", text).strip()
    clean = re.sub(r"\s+", " ", clean)
    if len(clean) > limit:
        clean = clean[:limit - 1].rstrip() + "…"
    return clean


def render_mermaid_dag(ordered: list[dict]) -> list[str]:
    """Deterministic Mermaid flowchart TD of the course prerequisite spine."""
    if not ordered:
        return []
    id_map = {c["concept_id"]: f"C{i}" for i, c in enumerate(ordered, 1)}
    lines = ["```mermaid", "flowchart TD"]
    for idx, c in enumerate(ordered, 1):
        nid = id_map[c["concept_id"]]
        lbl = _mermaid_label(f"{idx}. {c['canonical_title']}")
        lines.append(f'    {nid}["{lbl}"]')
    edges = 0
    for c in ordered:
        dst = id_map[c["concept_id"]]
        for p in c.get("prerequisites") or []:
            if p in id_map:
                lines.append(f"    {id_map[p]} --> {dst}")
                edges += 1
    if edges == 0 and len(ordered) > 1:
        for i in range(1, len(ordered)):
            lines.append(f"    C{i} --> C{i + 1}")
    lines.append("```")
    return lines


def build_course_hub(vault: str, area: str, catalog: dict | None = None) -> dict:
    vault = os.path.expanduser(vault)
    area = os.path.expanduser(area)
    mocs = os.path.join(vault, "05-MOCs")
    os.makedirs(mocs, exist_ok=True)
    if catalog is None:
        catalog_path = os.path.join(REPO, "docs", "COURSES_V2.json")
        catalog = json.load(open(catalog_path, encoding="utf-8"))

    syllabus_path = os.path.join(area, "syllabus-manifest.json")
    manifest_path = os.path.join(area, "course-manifest.json")
    syllabus = json.load(open(syllabus_path, encoding="utf-8")) \
        if os.path.exists(syllabus_path) else {"concepts": []}
    course: str = str(syllabus.get("course") or "?")

    # Topological order (fixes EML forward-prerequisite bug!)
    ordered = list(syllabus.get("concepts") or [])
    if os.path.exists(manifest_path) and ordered:
        try:
            manifest = json.load(open(manifest_path, encoding="utf-8"))
            ordered = study_plan.order_concepts(syllabus, manifest)
        except ValueError:
            pass

    # Re-sync ALL Deck MOC frontmatter (heals mis-tagged course: EVS decks!)
    tagged = 0
    today = time.strftime("%Y-%m-%d")
    existing_deck_mocs: dict[str, str] = {}
    for name in sorted(os.listdir(mocs)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(mocs, name)
        text = open(path, encoding="utf-8").read()
        title = name[:-3]
        if title.endswith(" MOC") and not title.endswith(" Course MOC"):
            deck = title[:-len(" MOC")]
            deck_course = _courses_from_catalog(catalog, deck)
            if deck_course:
                existing_deck_mocs[title] = deck_course
                body = _strip_frontmatter(text)
                new_fm = _frontmatter([
                    f"title: {title}", "type: moc",
                    f"course: {deck_course}", "tags:", "- moc",
                    f"- {deck_course.lower()}",
                    f"created: '{today}'", "status: clean",
                ])
                if not text.startswith("---\n") or f"course: {deck_course}\n" not in text[:400]:
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(new_fm + body)
                    tagged += 1
        elif not text.startswith("---\n"):
            if title.startswith(("Concept - ", "Concept ")):
                courses = sorted(set(re.findall(r"^###\s+([A-Z]{2,4})\s*$", text, re.M)))
                fm = _frontmatter([
                    f"title: {title}", "type: moc",
                    *( [f"course: {courses[0]}"] if len(courses) == 1 else ["course: multi"] ),
                    "courses: [" + ", ".join(courses) + "]" if courses else "courses: []",
                    "tags:", "- moc", "- concept",
                    f"created: '{today}'", "status: clean",
                ])
            elif title == "Course Index":
                fm = _frontmatter([
                    "title: Course Index", "type: moc", "course: multi",
                    "tags:", "- moc", "- index",
                    f"created: '{today}'", "status: clean",
                ])
            else:
                fm = _frontmatter([
                    f"title: {title}", "type: moc", f"course: {course}",
                    "tags:", "- moc", f"created: '{today}'", "status: clean",
                ])
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(fm + text)
            tagged += 1

    # Course hub: Mermaid DAG + topological study order + quick links + Deck->Concept table
    hub_path = os.path.join(mocs, f"{course} Course MOC.md")
    titles = {c["concept_id"]: (c.get("note_basename") or c["canonical_title"])
              for c in ordered}
    lines = [
        f"# {course} — Course Map",
        "",
        f"> [!tip] Quick navigation",
        f"> - [[{course} Study Plan]] (sessionized study flow + built-in spaced warmups)",
        f"> - [[{course} Mixed Drills]] (interleaved exam practice — no topic hints)",
    ]
    if os.path.exists(os.path.join(vault, "04-Practice", f"{course} Exam Bank.md")):
        lines.append(f"> - [[{course} Exam Bank]] (real professor exams, quizzes & tutorials)")
    if os.path.exists(os.path.join(mocs, f"{course} Cheat Sheet.md")):
        lines.append(f"> - [[{course} Cheat Sheet]] (master formulas + X vs Y comparison tables)")
    lines += ["", "## Knowledge Flow (Prerequisite DAG)", ""]
    lines += render_mermaid_dag(ordered)
    lines += ["", "## Study Order (Prerequisites First)", ""]
    for index, concept in enumerate(ordered, 1):
        title = titles[concept["concept_id"]]
        prereqs = concept.get("prerequisites") or []
        after = (" — after " + ", ".join(f"[[{titles[p]}]]" for p in prereqs if p in titles)
                 if prereqs else "")
        est = study_plan.estimate_minutes(concept)
        lines.append(f"{index}. [[{title}]] `[~{est} min]`{after}")

    # Only link Deck MOCs that ACTUALLY exist on disk for this course (0 dangling links!)
    course_decks = sorted(
        moc_title for moc_title, c in existing_deck_mocs.items() if c == course
    )
    if course_decks:
        lines += ["", "## Deck Index", ""]
        lines += [f"- [[{moc_title}]]" for moc_title in course_decks]

    with open(hub_path, "w", encoding="utf-8") as handle:
        handle.write(_frontmatter([
            f"title: {course} Course MOC", "type: moc",
            f"course: {course}", "tags:", "- moc", "- hub",
            f"created: '{today}'", "status: clean",
        ]) + "\n".join(lines) + "\n")
    return {"mocs_tagged": tagged, "hub": hub_path, "concepts": len(ordered)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault")
    parser.add_argument("area")
    args = parser.parse_args(argv)
    res = build_course_hub(args.vault, args.area)
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
