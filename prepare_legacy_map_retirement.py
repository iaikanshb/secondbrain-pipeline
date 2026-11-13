#!/usr/bin/env python3
"""prepare_legacy_map_retirement.py - prepare (never execute) the verified
backup of every RETIRED legacy lecture map.

The user decided (docs/PROMOTION_APPROVAL.json) to retire the vault's
'CMM Lecture N MOC.md' maps, so the accepted route's 'CMM - CMM_LN MOC' names
are the only maps.  A retirement must be reversible, so each retired target
gets a VERIFIED BACKUP of its exact current bytes: the file is staged
verbatim (a proposal that proposes exactly what is there) and the accepted
prepare_promotion primitive captures those bytes as the prepared backup.

The retirement itself is NOT executed: the live vault is only read, the
backup and its journal records live below the stage root outside the vault,
and the removal stays a planned, separately approved action.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from typing import Any, Dict, List

import config
import vault
import vault_staging as vs

LIVE_VAULT = os.environ.get(
    "LIVE_VAULT", "/home/iaikansh/Documents/second-brain")
LIVE_STAGE = os.environ.get(
    "LIVE_STAGE",
    "/home/iaikansh/.local/state/secondbrain-development/live-stage")
AREA = os.environ.get(
    "COURSE_AREA",
    "/home/iaikansh/.local/state/secondbrain-development/whole-course")
RETIRED = ["CMM Lecture %d MOC.md" % n for n in range(2, 9)]


def _split(text: str):
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                return "\n".join(lines[1:index]), "\n".join(lines[index + 1:])
    return "", text


def run(live_vault: str = LIVE_VAULT, live_stage: str = LIVE_STAGE,
        area: str = AREA) -> Dict[str, Any]:
    os.makedirs(live_stage, exist_ok=True)
    vs.initialize_stage(live_vault, live_stage)
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    config.VAULT = live_vault
    config.NOTES = os.path.join(live_vault, "01-Notes")
    config.PRACTICE = os.path.join(live_vault, "04-Practice")
    config.MOCS = os.path.join(live_vault, "05-MOCs")
    prepared: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    try:
        for name in RETIRED:
            path = os.path.join(live_vault, "05-MOCs", name)
            if not os.path.exists(path):
                skipped.append({"target": name, "reason": "not present in the "
                               "live vault"})
                continue
            raw = open(path, "rb").read()
            text = raw.decode("utf-8")
            _frontmatter, body = _split(text)
            title = os.path.splitext(name)[0]
            digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
            proposal_id = "CMM-retire-%s-000" % digest
            vault.stage_markdown(
                "moc",
                title=title,
                course="CMM",
                tags=["moc", "lecture-moc"],
                source="",
                created="2026-01-01",
                status="clean",
                body=body.strip(),
                stage_root=live_stage,
                proposal_id=proposal_id,
                moc_type="lecture-moc")
            receipt = vs.prepare_promotion(live_vault, live_stage,
                                           proposal_id)
            prepared.append({
                "target": "05-MOCs/" + name,
                "proposal_id": proposal_id,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
                "backup": receipt.get("backup"),
                "retired": True,
            })
    finally:
        for name, value in old.items():
            setattr(config, name, value)
    record = {
        "schema": "secondbrain-retired-maps/1",
        "decision": "docs/PROMOTION_APPROVAL.json: the legacy 'CMM Lecture N "
                    "MOC.md' maps are retired, so the accepted route's "
                    "'CMM - CMM_LN MOC' names are the only maps",
        "note": "PREPARED, NOT EXECUTED: the live vault was only read; the "
                "backup and its journal records live below the stage root, "
                "outside the vault; the removal is a planned, separately "
                "approved action",
        "prepared": prepared,
        "not_present": skipped,
    }
    out = os.path.join(area, "retired-maps.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    return {"prepared": len(prepared), "skipped": len(skipped), "record": out}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
