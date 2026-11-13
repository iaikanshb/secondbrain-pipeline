#!/usr/bin/env python3
"""apply_dag_spine.py — keep the CLI, delegate to the one connections
renderer.

The spine used to be its own `> [!info] Spine` line written by this pass,
while link enrichment appended a `## Related notes` footer: two surfaces
for the same question.  `connections.py` now owns both (a single callout,
every link carrying its reason, dead targets dropped), so this module is
only the old entry point -- and, being idempotent, it removes the old
Spine line from notes that still carry one.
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

import connections  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("vault")
    args = parser.parse_args(argv)
    print(json.dumps(connections.apply(os.path.expanduser(args.area),
                                       os.path.expanduser(args.vault)),
                     indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
