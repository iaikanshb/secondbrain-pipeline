"""Deterministic study-plan generator for a course working area.

Reads the frozen-scheme syllabus manifest (secondbrain-syllabus/1) and
the course manifest, orders the concepts topologically (deterministic
tie-break by earliest assigned page), estimates minutes per concept and
writes 00-Daily-Study-Plan.md at the vault root.  Pure stdlib, zero
model calls, byte-identical output for the same input.
"""
from __future__ import annotations

import argparse
import json
import math
import os

PLAN_FILENAME = "00-Daily-Study-Plan.md"
SYLLABUS_SCHEMA = "secondbrain-syllabus/1"


def _load_manifest(path: str, what: str) -> dict:
    """Read a manifest: missing or unreadable fails closed (ValueError)."""
    if not os.path.exists(path):
        raise ValueError(f"no {what} in the area: fail closed")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{what} is malformed: {exc} - fail closed") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{what} is not an object: fail closed")
    return data


def _check_schema(manifest: dict, schema: str, what: str) -> None:
    declared = manifest.get("schema")
    if declared is not None and declared != schema:
        raise ValueError(f"{what} schema is unsupported ({declared!r}): "
                         "fail closed")


def _deck_index(manifest: dict) -> dict[str, int]:
    """sha256 -> position of the deck in the course manifest (its order
    is the trusted reading order for tie-breaks)."""
    sources = manifest.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("course-manifest.json carries no sources: "
                         "fail closed")
    index: dict[str, int] = {}
    for position, source in enumerate(sources):
        if not isinstance(source, dict):
            raise ValueError("course-manifest source entry is not an "
                             "object: fail closed")
        digest = source.get("document_sha256")
        if not isinstance(digest, str) or not digest:
            raise ValueError("course-manifest source identity is "
                             "malformed: fail closed")
        index.setdefault(digest, position)
    return index


def _earliest_page_key(concept: dict, deck_index: dict[str, int]
                       ) -> tuple[float, float, str]:
    """(deck order, page number, concept_id) of the concept's earliest
    assigned page -- the deterministic sort key.  Unpaginated concepts
    sort last (math.inf), still deterministically by concept_id."""
    slides = concept.get("assigned_slide_ids") or []
    best: tuple[float, float, str] = (math.inf, math.inf,
                                      concept["concept_id"])
    for slide_id in slides:
        parts = slide_id.split(":")
        digest, page = (parts[1], parts[2]) if len(parts) == 3 else ("", "")
        if (len(parts) != 3 or parts[0] != "sha256" or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or not (page.startswith("p") and page[1:].isdigit())):
            raise ValueError(f"{concept['concept_id']}: assigned slide id "
                             f"{slide_id!r} is malformed: fail closed")
        if digest not in deck_index:
            raise ValueError(f"{concept['concept_id']}: assigned slide id "
                             f"{slide_id!r} names a deck absent from the "
                             "course-manifest: fail closed")
        key = (deck_index[digest], int(page[1:]), concept["concept_id"])
        if key < best:
            best = key
    return best


def order_concepts(syllabus: dict, manifest: dict) -> list[dict]:
    """Topological order over prerequisites; ready concepts are emitted
    smallest-earliest-page first (deck order in the manifest, then page
    number, then concept_id).  A prerequisite cycle raises ValueError
    naming the concepts on the cycle."""
    concepts = syllabus.get("concepts")
    if not isinstance(concepts, list):
        raise ValueError("syllabus-manifest.json carries no concepts: "
                         "fail closed")
    by_id: dict[str, dict] = {}
    for concept in concepts:
        if not isinstance(concept, dict):
            raise ValueError("syllabus concept entry is not an object: "
                             "fail closed")
        for field in ("concept_id", "canonical_title", "note_basename"):
            if not isinstance(concept.get(field), str) or not concept[field]:
                raise ValueError(f"syllabus concept entry is missing a "
                                 f"valid {field!r}: fail closed")
        cid = concept["concept_id"]
        if cid in by_id:
            raise ValueError(f"duplicate syllabus concept {cid!r}: "
                             "fail closed")
        by_id[cid] = concept

    prereqs: dict[str, list[str]] = {}
    for cid, concept in by_id.items():
        declared = concept.get("prerequisites") or []
        if not isinstance(declared, list):
            raise ValueError(f"{cid}: prerequisites must be a list: "
                             "fail closed")
        for prereq in declared:
            if prereq not in by_id:
                raise ValueError(f"{cid}: prerequisite {prereq!r} is not a "
                                 "syllabus concept: fail closed")
        prereqs[cid] = list(declared)

    deck_index = _deck_index(manifest)
    key = {cid: _earliest_page_key(concept, deck_index)
           for cid, concept in by_id.items()}

    placed: set[str] = set()
    ordered: list[dict] = []
    while len(ordered) < len(by_id):
        ready = [cid for cid in by_id
                 if cid not in placed and all(p in placed for p in prereqs[cid])]
        if not ready:
            break  # every remaining concept waits on a remaining one: cycle
        cid = min(ready, key=lambda c: key[c])
        placed.add(cid)
        ordered.append(by_id[cid])

    if len(ordered) != len(by_id):
        raise ValueError("prerequisite cycle: "
                         + _name_cycle(by_id, prereqs, placed))
    return ordered


def _name_cycle(by_id: dict[str, dict], prereqs: dict[str, list[str]],
                placed: set[str]) -> str:
    """Walk prerequisites among the unplaced concepts until a node
    repeats; every unplaced concept has at least one unplaced
    prerequisite, so the walk must close a cycle."""
    remaining = set(by_id) - placed
    seen: dict[str, int] = {}
    path: list[str] = []
    node = min(remaining)
    while node not in seen:
        seen[node] = len(path)
        path.append(node)
        node = next(p for p in prereqs[node] if p in remaining)
    cycle = list(reversed(path[seen[node]:]))
    return " -> ".join(f"{cid} ({by_id[cid]['canonical_title']})"
                       for cid in cycle + [cycle[0]])


def estimate_minutes(concept: dict) -> int:
    """4 minutes + 1 per assigned slide, rounded UP to the nearest 5."""
    slides = concept.get("assigned_slide_ids") or []
    return int(math.ceil((4 + len(slides)) / 5) * 5)


def _render(course: str, ordered: list[dict]) -> str:
    """The plan markdown: title, one summary line, one checklist item
    per concept in study order.  Nothing else."""
    estimates = [estimate_minutes(concept) for concept in ordered]
    titles = {c["concept_id"]: c["canonical_title"] for c in ordered}
    lines = [
        f"# {course} — sequential study plan",
        "",
        f"{len(ordered)} concept notes · ~{sum(estimates)} min total",
        "",
    ]
    for concept, estimate in zip(ordered, estimates, strict=False):
        item = (f"- [ ] [[{concept['note_basename']}]] — "
                f"{concept['canonical_title']} [~{estimate} min]")
        declared = concept.get("prerequisites") or []
        if declared:
            item += (" (after: "
                     + ", ".join(titles[prereq] for prereq in declared) + ")")
        lines.append(item)
    return "\n".join(lines) + "\n"


def generate(area: str, vault: str | None = None) -> dict:
    """Read the area's manifests, order the concepts, write the plan at
    the vault root when a vault is given; deterministic overwrite."""
    syllabus = _load_manifest(os.path.join(area, "syllabus-manifest.json"),
                              "syllabus-manifest.json")
    _check_schema(syllabus, SYLLABUS_SCHEMA, "syllabus-manifest.json")
    course = syllabus.get("course")
    if not isinstance(course, str) or not course:
        raise ValueError("syllabus-manifest.json carries no course: "
                         "fail closed")
    manifest = _load_manifest(os.path.join(area, "course-manifest.json"),
                              "course-manifest.json")

    ordered = order_concepts(syllabus, manifest)
    total = sum(estimate_minutes(concept) for concept in ordered)

    path: str | None = None
    if vault is not None:
        os.makedirs(vault, exist_ok=True)
        path = os.path.join(vault, PLAN_FILENAME)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(_render(course, ordered))
    return {"concepts": len(ordered),
            "ordered": [c["concept_id"] for c in ordered],
            "total_minutes": total, "path": path}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the sequential study plan for a course area.")
    parser.add_argument("area", help="course working area holding the "
                                     "manifests")
    parser.add_argument("vault", nargs="?", default=None,
                        help="vault root to write 00-Daily-Study-Plan.md "
                             "into (omit to plan only)")
    args = parser.parse_args(argv)
    print(json.dumps(generate(args.area, args.vault), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
