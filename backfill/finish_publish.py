#!/usr/bin/env python3
"""finish_publish.py — publish the concept notes a build left behind, then
supersede the per-slide notes they replaced.

A course build that ends with a few notes excluded for unverified pages
leaves the vault in a half state: the concept notes are there, the old
per-slide notes are still there too (blanket supersession would delete
coverage that has no replacement).  Re-running the driver would republish
everything and re-enrich the whole course (~30 min); this publishes ONLY
the missing notes, so the run costs minutes.

Steps:
  1. Re-dispatch the pages whose verdict is stale/unverified (their
     receipts are archived, not deleted).
  2. Publish the concept notes whose file is not in the vault yet.
  3. Supersede every per-slide note of the course (its replacement now
     exists), then regenerate the deterministic MOCs.

Run:  finish_publish.py <COURSE> [<area>] [--dry-run]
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

import build_course_concepts as driver  # noqa: E402
import build_course_v2 as bv2  # noqa: E402

FRESH_VAULT_ENV = bv2.FRESH_VAULT_ENV


def _missing(area: str, vault: str) -> tuple[dict[str, str], dict[str, str]]:
    mods = bv2._modules(area)
    winners, _conflicts = bv2._winners(area, mods)
    notes = os.path.join(vault, "01-Notes")
    present = {f for f in os.listdir(notes) if f.endswith(".md")}
    missing = {rel: pid for rel, pid in winners.items()
               if os.path.basename(rel) not in present}
    return missing, winners


def _mark_review(note_path: str, pending: list[str]) -> None:
    """Say plainly which pages are still unverified -- never publish a note
    as if every page had been checked."""
    import re
    with open(note_path, encoding="utf-8") as _fh:
        text = _fh.read()
    marker = (f"> [!note] {len(pending)} of this concept's source pages are "
              "still being reviewed; everything above is verified.\n")
    if "still being reviewed" in text:
        return
    coverage = re.search(r"^> \[!info\] Coverage[^\n]*\n", text, re.M)
    at = coverage.end() if coverage else len(text)
    text = text[:at] + "\n" + marker + text[at:]
    open(note_path, "w", encoding="utf-8").write(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("course")
    parser.add_argument("area", nargs="?")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    course = args.course
    area = os.path.expanduser(args.area or driver.concept_area(course))
    vault = os.environ.get(FRESH_VAULT_ENV) or os.path.expanduser(
        "~/Documents/second-brain-v2")
    report: dict = {"course": course, "area": area}

    supported = bv2.gate_supported_pages(area)
    failing = {f["page_id"] for f in supported["failing"]}
    report["failing_pages"] = sorted(failing)
    report["taught"] = supported["taught"]

    missing, winners = _missing(area, vault)
    report["missing_notes"] = sorted(missing)
    if args.dry_run:
        print(json.dumps(report, indent=1))
        return 0
    if not missing:
        report["published"] = 0
    else:
        results = bv2.publish_winners(vault, area, missing, course)
        report["publish_results"] = [
            {k: r.get(k) for k in ("target", "result")} for r in results]
        report["published"] = sum(1 for r in results
                                  if r.get("result") in
                                  ("published", "skipped_unchanged"))

    keep = {os.path.basename(rel)[:-3] for rel in winners}
    # NEVER delete a per-slide note while its replacement was refused: an
    # earlier version of this script superseded 343 notes after every
    # publish was refused (2026-11-11), and the vault only had them back
    # because they were committed to git.
    # "enriched" is a stage marker in the same list, not a refusal
    refused = [r for r in report.get("publish_results") or []
               if str(r.get("result")) not in ("published",
                                               "skipped_unchanged",
                                               "enriched")]
    if refused:
        report["supersede_skipped"] = (
            f"{len(refused)} target(s) refused -- per-slide notes kept")
        removed: list[str] = []
    else:
        removed = driver.supersede_old_notes(vault, course, keep, area)
    report["superseded"] = len(removed)
    # A note published with unverified pages says so, in the note itself.
    if failing:
        with open(os.path.join(area, "syllabus-manifest.json"),
                                  encoding="utf-8") as _fh:
            syllabus = json.load(_fh)
        for concept in syllabus.get("concepts") or []:
            bad = [p for p in concept.get("assigned_slide_ids") or []
                   if p.split("sha256:")[-1][-13:] in failing
                   or p[-13:] in failing]
            if not bad:
                continue
            title = concept.get("note_basename") or concept["canonical_title"]
            path = os.path.join(vault, "01-Notes", title + ".md")
            if os.path.exists(path):
                _mark_review(path, bad)
                report.setdefault("marked_for_review", []).append(
                    {"note": title, "pages": len(bad)})
    if removed:
        import concept_linking
        import link_enrichment
        os.makedirs(os.path.join(vault, "linking"), exist_ok=True)
        concept_linking.write_concept_mocs(vault)
        link_enrichment.synthesize_mocs(vault)
    print(json.dumps(report, indent=1))
    return 0 if not failing else 2


if __name__ == "__main__":
    sys.exit(main())
