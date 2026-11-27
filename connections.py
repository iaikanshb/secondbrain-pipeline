#!/usr/bin/env python3
"""connections.py — ONE connection surface per concept note.

The lane used to write two: a `> [!info] Spine` line at authoring time and
a `## Related notes` footer from link enrichment.  A student had to read
both to see the same thing, and the footer's targets were resolved
against notes that supersession later deleted.

This collapses them into a single callout that answers "where am I, and
why does each of these notes matter":

    > [!info] Connections
    > **Builds on** [[A]] — reason · [[B]] — reason
    > **Leads to** [[C]] — reason
    > **Also see** [[D]] — reason

Rules:
  * every link carries its reason (the spine's edge_reasons);
  * `Also see` only lists a note that EXISTS in the vault -- a dead
    target is dropped, never rendered as plain text;
  * idempotent: strips the old Spine line / old Connections block /
    `## Related notes` section, then writes exactly one callout.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

COVERAGE_LINE = re.compile(r"^> \[!info\] Coverage[^\n]*\n", re.M)
SPINE_LINE = re.compile(r"^> \[!info\] Spine -- [^\n]*\n?", re.M)
CONNECTIONS_BLOCK = re.compile(
    r"^> \[!info\] Connections\n(?:> [^\n]*\n)*", re.M)
RELATED_SECTION = re.compile(r"\n## Related notes\n(?:- [^\n]*\n)*", re.M)
RELATED_BULLET = re.compile(r"^- \[\[([^\]]+)\]\](?: — ([^\n]*))?\s*$", re.M)
ALSO_LINK = re.compile(r"\[\[([^\]|]+)\]\](?: — ([^·\n]+))?")


def _titles(syllabus: dict) -> dict[str, str]:
    return {c["concept_id"]: (c.get("note_basename") or c["canonical_title"])
            for c in syllabus.get("concepts") or []}


def _link(syllabus: dict, titles: dict[str, str], cid: str, key: str) -> str:
    title = titles.get(cid, cid)
    reason = (syllabus.get("edge_reasons") or {}).get(key)
    return f"[[{title}]] — {reason}" if reason else f"[[{title}]]"


def neighbours(syllabus: dict, concept: dict) -> tuple[list[str], list[str]]:
    """(prerequisite ids, child ids) as the syllabus states them."""
    cid = concept["concept_id"]
    prereqs = [p for p in concept.get("prerequisites") or []
               if p in _titles(syllabus)]
    children = sorted(
        c["concept_id"] for c in syllabus.get("concepts") or []
        if cid in (c.get("prerequisites") or []))
    return prereqs, children


def render_callout(syllabus: dict, concept: dict,
                   also_see: list[tuple[str, str]] | None = None,
                   existing: set[str] | None = None) -> str:
    """The callout text, or "" when the note sits alone in the course."""
    titles = _titles(syllabus)
    cid = concept["concept_id"]
    prereqs, children = neighbours(syllabus, concept)
    near = set(prereqs) | set(children) | {cid}
    lines: list[str] = []
    if prereqs:
        lines.append("> **Builds on** " + " · ".join(
            _link(syllabus, titles, p, f"{p}|{cid}") for p in prereqs))
    if children:
        lines.append("> **Leads to** " + " · ".join(
            _link(syllabus, titles, c, f"{cid}|{c}") for c in children))
    # `Also see` may not repeat a spine neighbour, and may not name a note
    # that is not in the vault (a dead link is worse than no link)
    forbidden = {titles.get(n, n) for n in near}
    if existing is not None:
        forbidden |= set(titles.values()) - set(existing)
    extra = []
    for title, reason in also_see or []:
        if not title or title in forbidden:
            continue
        forbidden.add(title)
        extra.append(f"[[{title}]] — {reason}" if reason
                     else f"[[{title}]]")
    if extra:
        lines.append("> **Also see** " + " · ".join(extra))
    if not lines:
        return ""
    return "> [!info] Connections\n" + "\n".join(lines) + "\n"


def _note_basenames(vault: str) -> set[str]:
    notes = os.path.join(vault, "01-Notes")
    return {f[:-3] for f in os.listdir(notes) if f.endswith(".md")}


def apply(area: str, vault: str) -> dict:
    """Rewrite every concept note's connection surface. Model-free."""
    with open(os.path.join(area, "syllabus-manifest.json"),
              encoding="utf-8") as handle:
        syllabus = json.load(handle)
    by_id = {c["concept_id"]: c for c in syllabus.get("concepts") or []}
    basenames = _note_basenames(vault)
    notes_dir = os.path.join(vault, "01-Notes")
    rewritten = unchanged = skipped = 0
    for name in sorted(os.listdir(notes_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(notes_dir, name)
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        match = re.search(r"^concept_id:\s*(\S+)", text, re.M)
        if not match or match.group(1) not in by_id:
            skipped += 1
            continue
        concept = by_id[match.group(1)]
        # `Also see` comes from (a) a `## Related notes` footer the link
        # pass added -- absorbed once, then deleted -- and (b) whatever an
        # earlier run of this pass already wrote, so reruns are stable.
        also = [(t.strip(), (reason or "").strip())
                for t, reason in RELATED_BULLET.findall(text)
                if t.strip() in basenames]
        current = CONNECTIONS_BLOCK.search(text)
        if current:
            for line in current.group(0).splitlines():
                if "Also see" in line:
                    also += [(t.strip(), (r or "").strip())
                             for t, r in ALSO_LINK.findall(line)]
        callout = render_callout(syllabus, concept, also_see=also,
                                 existing=basenames)
        body = RELATED_SECTION.sub("\n", text)
        body = CONNECTIONS_BLOCK.sub("", body)
        body = SPINE_LINE.sub("", body)
        coverage = COVERAGE_LINE.search(body)
        if callout:
            if coverage:
                body = (body[:coverage.end()] + "\n" + callout
                        + body[coverage.end():])
            else:
                # never above the frontmatter: the file must still parse
                front = re.match(r"^---\n.*?\n---\n", body, re.S)
                at = front.end() if front else 0
                body = (body[:at] + "\n" + callout + "\n" + body[at:]) \
                    if at else callout + "\n" + body
        body = re.sub(r"\n{3,}", "\n\n", body)
        if not body.endswith("\n"):
            body += "\n"
        if body == text:
            unchanged += 1
            continue
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(body)
        rewritten += 1
    return {"rewritten": rewritten, "unchanged": unchanged, "skipped": skipped}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("vault")
    args = parser.parse_args(argv)
    print(json.dumps(apply(os.path.expanduser(args.area),
                           os.path.expanduser(args.vault)), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
