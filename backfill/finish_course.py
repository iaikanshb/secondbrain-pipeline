#!/usr/bin/env python3
"""finish_course.py — the vault-side half of a concept build, runnable
without re-publishing.

The driver's publish step re-walks and re-enriches every note (~30 min per
course even when nothing changed), so a course whose publish already
landed but whose post-steps were skipped should not be rebuilt to get
them.  This runs, in order:

  1. supersede the per-slide notes whose every page is taught by a
     concept note that actually published (partial publishes included);
  2. curate figures (model call per concept) when no curation exists;
  3. place each curated figure at the passage that explains it, then tidy
     (one block per image, embed names resolved against 03-Attachments);
  4. polish (dangling links, stale MOCs/practice, clean verification
     notes), MOC frontmatter + course hub, and the single Connections
     callout per note.

Run:  finish_course.py <COURSE> [<area>] [--no-supersede]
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


def _published(area: str, vault: str) -> set[str]:
    """Concept notes actually present in the vault for this course."""
    with open(os.path.join(area, "syllabus-manifest.json"),
                              encoding="utf-8") as _fh:
        syllabus = json.load(_fh)
    notes = os.path.join(vault, "01-Notes")
    present = {f[:-3] for f in os.listdir(notes) if f.endswith(".md")}
    titles = [c.get("note_basename") or c["canonical_title"]
              for c in syllabus.get("concepts") or []]
    return {title for title in titles if title in present}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("course")
    parser.add_argument("area", nargs="?")
    parser.add_argument("--no-supersede", action="store_true")
    args = parser.parse_args(argv)
    course = args.course
    area = os.path.expanduser(args.area or driver.concept_area(course))
    vault = os.environ.get("SECONDBRAIN_VAULT") or os.path.expanduser(
        "~/Documents/second-brain-v2")
    report: dict = {"course": course}
    if not os.path.exists(os.path.join(area, "syllabus-manifest.json")):
        print(json.dumps({"refused": f"no syllabus in {area}"}))
        return 1

    if not args.no_supersede:
        published = _published(area, vault)
        removed = driver.supersede_covered_notes(vault, course, area,
                                                 published)
        report["superseded"] = len(removed)
        report["published_concepts"] = len(published)

    import direct_assess
    import integrate_figures
    curation = os.path.join(area, "figure-curation.json")
    if not os.path.exists(curation):
        report["curation"] = direct_assess.curate_figures(area)
    integrate_figures.main([area, vault, "--workers", "4"])
    integrate_figures.main([area, vault, "--tidy"])

    import polish_cn
    polish_cn.main([area, vault])

    import moc_metadata
    moc_metadata.main([vault, area])

    import connections
    report["connections"] = connections.apply(area, vault)
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
