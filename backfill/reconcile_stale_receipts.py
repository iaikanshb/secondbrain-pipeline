#!/usr/bin/env python3
"""reconcile_stale_receipts.py -- release held assessment attempts whose
receipts can never match the current identity (2026-11-04 CN stall).

Every repair rewrites a note; the note text is part of the assessment
prompt identity, so all receipts recorded against the PRE-repair body are
dead weight: the assessor will not reuse them (identity mismatch) and the
RequestGuard still counts their held cost-bearing attempts against the
page's cap, freezing dispatch.  The October recipe: move the stale
receipts aside (never delete -- evidence), advance the run_dir,
re-dispatch.

Usage: reconcile_stale_receipts.py <area> [--apply]
Default is a dry run printing counts; --apply moves files to
<area>/results/stale-<date>/ preserving names.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

os.environ.setdefault("COURSE_AREA", "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    area = os.path.expanduser(args.area)

    from build_course_v2 import _modules, _winners
    import assess_prose_notes as anp

    mods = _modules(area)
    sections, refused, _bodies = anp.build_sections(area)
    identities = anp._identities(area, sections, _bodies)

    results = os.path.join(area, "results")
    stale: list[str] = []
    kept = 0
    for name in sorted(os.listdir(results)):
        if not name.endswith(".json"):
            continue
        page = re.sub(r"\.r\d+\.json$", "", name)[:-len(".json")]
        path = os.path.join(results, name)
        try:
            record = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            stale.append(name)  # unreadable evidence cannot match either
            continue
        ident = identities.get(page)
        # non-proof receipts (ambiguous/deferred/blocked attempts, no
        # verdict text) hold their page's attempts hostage without
        # carrying evidence -- archive regardless of identity match
        if record.get("status") in ("blocked_unknown", "deferred") \
                or not record.get("text"):
            stale.append(name)
            continue
        if ident is None:
            stale.append(name)  # page no longer in scope at all
            continue
        if all(record.get(field) == ident.get(field)
               for field in anp.IDENTITY_FIELDS):
            kept += 1
        else:
            stale.append(name)

    print(json.dumps({"pages_in_scope": len(identities),
                      "receipts_matching_current_identity": kept,
                      "stale_receipts": len(stale),
                      "refused_sections": len(refused)}, indent=1))
    if not args.apply or not stale:
        return 0
    dest = os.path.join(results, "stale-" + time.strftime("%Y%m%d"))
    os.makedirs(dest, exist_ok=True)
    for name in stale:
        shutil.move(os.path.join(results, name), os.path.join(dest, name))
    print(f"moved {len(stale)} receipts to {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
