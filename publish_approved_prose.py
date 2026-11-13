#!/usr/bin/env python3
"""publish_approved_prose.py — RETIRED completed one-off publication (do not run).

This was the one-off CMM prose publication job (7 study maps + 7 practice
files published; 7 legacy ``CMM Lecture N MOC`` maps retired).  It ran once,
recorded its receipt, and is now retired: its ``run()`` replayed broad
``approved=True`` replacements over every staged target and raw ``os.unlink``
retirements, trusting a hardcoded approval string instead of verifying
current ownership and evidence.  It therefore has NO per-run current
authority.

The latest user direction DOES authorize a future full-vault promotion --
but only once better verified.  Current verified promotion must use the
reviewed primitives (``vault_staging.prepare_promotion`` /
``publish_existing`` / ``publish_new`` with their ownership re-checks,
verified backups and journals) driven by CURRENT evidence and the current authorization -- never by replaying this completed job.

``run()`` and the CLI therefore FAIL CLOSED before any stage, config,
model, write or delete helper.  There is no override or force flag and no
live-default execution.  The historical body is preserved only in Git
history; past receipts and raw data are untouched.
"""
from __future__ import annotations

import os
import sys

# Historical constants, preserved read-only (incl. the legacy env fallbacks
# the completed run used).  Nothing reads them for execution decisions.
LIVE_VAULT = os.environ.get(
    "LIVE_VAULT", "/home/iaikansh/Documents/second-brain")
LIVE_STAGE = os.environ.get(
    "LIVE_STAGE",
    "/home/iaikansh/.local/state/secondbrain-development/live-stage")
AREA = os.environ.get(
    "COURSE_AREA",
    "/home/iaikansh/.local/state/secondbrain-development/whole-course")
RETIRED = [f"CMM Lecture {n} MOC.md" for n in range(2, 9)]

_REJECTION = (
    "publish_approved_prose is a RETIRED completed one-off: it replayed "
    "broad approved=True replacements and raw unlink retirements without "
    "per-run current authority.  Current verified promotion must use the "
    "reviewed staging/publication primitives with current ownership "
    "re-checks, verified backups and journals; this job must not be "
    "replayed.")


def run(live_vault: str = LIVE_VAULT, live_stage: str = LIVE_STAGE,
        area: str = AREA) -> dict:
    """Refuse unconditionally, BEFORE any stage/config/model/write/delete
    helper runs.  Both the default invocation and caller-supplied paths
    are refused; there is no override or force flag."""
    raise RuntimeError(_REJECTION)


if __name__ == "__main__":
    print(_REJECTION, file=sys.stderr)
    raise SystemExit(2)
