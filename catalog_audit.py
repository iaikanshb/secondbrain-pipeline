#!/usr/bin/env python3
"""catalog_audit.py - deterministic gate: every source file is catalogued
or explicitly excluded.

The catalog completeness check the CN audit asked for (v3-upgrade P0-2):
a deck that exists in the course source folder but is missing from
docs/COURSES_V2.json silently vanishes from the vault (CN L19 Routing,
L22, L23).  This gate fails the build loudly instead.

Checks (no network, no model calls):
  1. every catalogued file exists in the resources root
  2. every file in the resources root is claimed by exactly one
     course+key (or one course's `aliases`), or listed in the global
     `_excluded` map with a reason
  3. no file is claimed twice
  4. byte-identical files (SHA-256) are declared: at most one copy may
     be catalogued as content; the others must be an explicit alias
     ({"alias.pdf": "canonical.pdf"}) or excluded with a reason
  5. a declared alias really is byte-identical, and its target is
     catalogued content of the same course

Shape validation (allowed keys, extensions) lives in
whole_course.load_catalog; this module checks the catalog against disk.

Run:  catalog_audit.py [--catalog PATH] [--resources DIR]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import Any

LIST_KEYS = ("decks", "tutorials", "tutorial_solutions", "quizzes",
             "exams", "assignments", "readings")
EXCLUDED_KEY = "_excluded"


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    return digest.hexdigest()


def _claims(catalog: dict[str, Any]) -> dict[str, list[str]]:
    """file name -> ["<course>/<key>", ...] for every content claim
    (lists and textbook).  Alias declarations are not content claims."""
    claims: dict[str, list[str]] = {}
    for course, spec in catalog.items():
        if course == EXCLUDED_KEY or not isinstance(spec, dict):
            continue
        for key in LIST_KEYS:
            for name in spec.get(key) or []:
                claims.setdefault(name, []).append(f"{course}/{key}")
        textbook = spec.get("textbook")
        if isinstance(textbook, str):
            claims.setdefault(textbook, []).append(f"{course}/textbook")
    return claims


def audit(catalog: dict[str, Any], resources: str) -> dict[str, Any]:
    """Audit one catalog against one resources root.  Pure: reads disk,
    mutates nothing, calls nothing remote."""
    excluded = catalog.get(EXCLUDED_KEY) or {}
    claims = _claims(catalog)
    aliases: set[tuple[str, str, str]] = set()  # (course, alias, target)
    for course, spec in catalog.items():
        if course == EXCLUDED_KEY or not isinstance(spec, dict):
            continue
        for alias, target in (spec.get("aliases") or {}).items():
            aliases.add((course, alias, target))

    try:
        listed = os.listdir(resources)
    except OSError as error:
        raise ValueError(
            f"cannot list resources root {resources}: {error}") from error
    on_disk = {name for name in listed
               if os.path.isfile(os.path.join(resources, name))}
    claimed = set(claims) | {alias for _, alias, _ in aliases}

    missing = sorted(name for name in claimed if name not in on_disk)
    double_claimed = [{"file": name, "claims": sorted(where)}
                      for name, where in sorted(claims.items())
                      if len(where) > 1]
    unclaimed = sorted(on_disk - claimed - set(excluded))
    stale_exclusions = sorted(
        name for name in excluded if name not in on_disk)

    # byte-identity: hash everything once, group by digest
    sha: dict[str, str] = {name: _sha256(os.path.join(resources, name))
                           for name in sorted(on_disk)}
    groups: dict[str, list[str]] = {}
    for name, digest in sha.items():
        groups.setdefault(digest, []).append(name)

    undeclared_aliases: list[dict[str, Any]] = []
    for digest, names in sorted(groups.items()):
        content = [n for n in names if n in claims]
        if len(content) > 1:
            undeclared_aliases.append(
                {"files": sorted(names), "sha256": digest,
                 "hint": "catalogue one copy and declare the others as "
                         "aliases (or exclude them with a reason)"})

    alias_mismatches = []
    alias_target_unknown = []
    for course, alias, target in sorted(aliases):
        if alias not in on_disk or target not in on_disk:
            continue  # already failed as `missing`
        if sha[alias] != sha[target]:
            alias_mismatches.append(
                {"course": course, "alias": alias, "target": target})
        elif target not in claims or not any(
                c.split("/", 1)[0] == course for c in claims[target]):
            alias_target_unknown.append(
                {"course": course, "alias": alias, "target": target})

    by_course: dict[str, dict[str, int]] = {}
    for course, spec in sorted(catalog.items()):
        if course == EXCLUDED_KEY or not isinstance(spec, dict):
            continue
        counts = {key: len(spec.get(key) or [])
                  for key in LIST_KEYS if spec.get(key)}
        if spec.get("textbook"):
            counts["textbook"] = 1
        by_course[course] = counts

    ok = not (missing or unclaimed or double_claimed
              or undeclared_aliases or alias_mismatches
              or alias_target_unknown or stale_exclusions)
    return {
        "ok": ok,
        "resources_root": resources,
        "files_on_disk": len(on_disk),
        "unclaimed": unclaimed,
        "missing": missing,
        "double_claimed": double_claimed,
        "undeclared_aliases": undeclared_aliases,
        "alias_mismatches": alias_mismatches,
        "alias_target_unknown": alias_target_unknown,
        "stale_exclusions": stale_exclusions,
        "by_course": by_course,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--catalog", default=None,
        help="catalog JSON (default: the repo catalog)")
    parser.add_argument(
        "--resources", default=None,
        help="resources root (default: whole_course.resources_root())")
    args = parser.parse_args(argv)

    import whole_course
    catalog = whole_course.load_catalog(
        args.catalog or whole_course.CATALOG_PATH)
    resources = args.resources or whole_course.resources_root()
    report = audit(catalog, resources)
    print(json.dumps(report, indent=1, sort_keys=True))
    if not report["ok"]:
        print("catalog audit FAILED -- catalogue or exclude every file "
              "listed above", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
