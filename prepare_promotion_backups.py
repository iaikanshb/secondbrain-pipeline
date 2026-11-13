#!/usr/bin/env python3
"""prepare_promotion_backups.py - prepare (never execute) the verified
backup of every EXISTING live-vault target that a promotion would replace.

Preparation is not promotion: the live target is only READ, the backup and
its journal records are written BELOW the stage root (outside the vault),
and the live vault is never mutated.  The prepared backup is the rollback
source of the promotion plan.

For every existing target the merged topic proposal is staged against the
LIVE vault (so the proposal's base is the live bytes, not a copy) and the
accepted `vault_staging.prepare_promotion` primitive captures those exact
bytes as the prepared backup.

Nothing here publishes, promotes or grants ownership.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

import config
import merge_topic_proposals as mtp
import practice
import yaml
import vault
import vault_staging as vs

AREA = os.environ.get(
    "COURSE_AREA",
    "/home/iaikansh/.local/state/secondbrain-development/whole-course")
LIVE_VAULT = os.environ.get(
    "LIVE_VAULT", "/home/iaikansh/Documents/second-brain")
LIVE_STAGE = os.environ.get(
    "LIVE_STAGE",
    "/home/iaikansh/.local/state/secondbrain-development/live-stage")


def _course_stage(area: str) -> str:
    return os.path.join(area, "stage")


def _proposal_body(stage_root: str, proposal_id: str) -> Dict[str, Any]:
    path = os.path.join(stage_root, "proposals", proposal_id, "proposal.md")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    _frontmatter, body = mtp.split_document(text)
    return json.loads(body.strip())


def _markdown_body(course_stage: str, proposal_id: str) -> bool:
    """True when the staged proposal body is markdown (an authored note)."""
    path = os.path.join(course_stage, "proposals", proposal_id, "proposal.md")
    if not os.path.exists(path):
        return False
    _frontmatter, body = mtp.split_document(
        open(path, encoding="utf-8").read())
    return not body.strip().startswith("{")


def run(area: str = AREA, live_vault: str = LIVE_VAULT,
        live_stage: str = LIVE_STAGE) -> Dict[str, Any]:
    course_stage = _course_stage(area)
    candidates = mtp.candidate_proposals(area)
    prepared: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    os.makedirs(live_stage, exist_ok=True)   # outside the vault
    vs.initialize_stage(live_vault, live_stage)
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    config.VAULT = live_vault
    config.NOTES = os.path.join(live_vault, "01-Notes")
    config.PRACTICE = os.path.join(live_vault, "04-Practice")
    config.MOCS = os.path.join(live_vault, "05-MOCs")
    try:
        for candidate in candidates:
            relative = candidate["manifest"]["relative_path"]
            target = os.path.join(live_vault, relative)
            if not os.path.exists(target):
                continue          # an absent target needs no backup
            proposal_id = candidate["id"]
            payload = candidate["payload"]
            sources = sorted({item.get("source_name")
                              for item in payload.get("merged_from") or []
                              if item.get("source_name")}
                             | ({payload.get("source_name")}
                                if payload.get("source_name") else set()))
            try:
                if relative.startswith("04-Practice/"):
                    frontmatter, body = mtp.split_document(
                        open(os.path.join(course_stage, "proposals",
                                           proposal_id, "proposal.md"),
                             encoding="utf-8").read())
                    meta = yaml.safe_load(frontmatter) or {}
                    labels = meta.get("source") or []
                    label = (labels[0] if isinstance(labels, list) and labels
                             else labels if isinstance(labels, str) else "")
                    practice.stage_practice(
                        {"title": meta.get("title") or payload.get("title"),
                         "course": "CMM", "tags": meta.get("tags") or [],
                         "created": meta.get("created") or "2026-01-01",
                         "status": meta.get("status") or "clean",
                         "body": body.strip()},
                        source_name=label, stage_root=live_stage,
                        proposal_id=proposal_id)
                elif _markdown_body(course_stage, proposal_id):
                    # an AUTHORED prose note: the body is markdown and its own
                    # frontmatter carries the metadata, so the curated legacy
                    # tags/aliases/dates of an existing target are preserved
                    # by the accepted adapter
                    import yaml
                    frontmatter, note_body = mtp.split_document(
                        open(os.path.join(course_stage, "proposals",
                                           proposal_id, "proposal.md"),
                             encoding="utf-8").read())
                    meta = yaml.safe_load(frontmatter) or {}
                    labels = meta.get("source") or []
                    label = (labels[0] if isinstance(labels, list) and labels
                             else labels if isinstance(labels, str) else "")
                    vault.stage_markdown(
                        "note",
                        title=meta.get("title") or payload.get("title"),
                        course="CMM",
                        tags=meta.get("tags") or ["whole-course"],
                        source=label,
                        created=meta.get("created") or "2026-01-01",
                        status=meta.get("status") or "clean",
                        body=note_body.strip(),
                        stage_root=live_stage,
                        proposal_id=proposal_id)
                else:
                    vault.stage_markdown(
                        "note",
                        title=payload.get("title"),
                        course="CMM",
                        tags=["whole-course"],
                        source=sources,
                        created="202601-01",
                        status="clean",
                        body=json.dumps(payload, ensure_ascii=False, indent=1),
                        stage_root=live_stage,
                        proposal_id=proposal_id)
                receipt = vs.prepare_promotion(live_vault, live_stage,
                                               proposal_id)
            except Exception as exc:  # noqa: BLE001 -- one target must not stop the run
                # the accepted adapter refuses an existing target whose legacy
                # source field is an ambiguous comma scalar: that refusal is
                # recorded, never worked around, and no stage artifact of a
                # refused target is left behind (the preconditions are checked
                # before the first artifact mutation)
                blocked.append({
                    "relative_path": relative,
                    "proposal_id": proposal_id,
                    "error": type(exc).__name__,
                    "reason": str(exc),
                })
                continue
            prepared.append({
                "relative_path": relative,
                "proposal_id": proposal_id,
                "target_state": receipt.get("target_state"),
                "backup": receipt.get("backup"),
                "manifest": receipt.get("manifest"),
            })
        for candidate in candidates:
            relative = candidate["manifest"]["relative_path"]
            if os.path.exists(os.path.join(live_vault, relative)):
                continue
            skipped.append({"relative_path": relative,
                            "proposal_id": candidate["id"],
                            "reason": "the target is absent in the live vault: "
                                      "publication needs no backup"})
    finally:
        for name, value in old.items():
            setattr(config, name, value)
    evidence = {
        "schema": "secondbrain-prepared-backups/1",
        "live_vault": live_vault,
        "live_stage": live_stage,
        "prepared": prepared,
        "absent_targets_without_a_backup": skipped,
        "blocked_targets": blocked,
        "note": "PREPARATION ONLY: the live vault was only READ; the backup "
                "and its journal records live below the stage root, outside "
                "the vault; nothing was published or promoted",
    }
    out = os.path.join(area, "prepared-backups.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(evidence, handle, indent=1, sort_keys=True)
    return {"prepared": len(prepared), "without_backup": len(skipped),
            "blocked": len(blocked), "evidence": out}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    parser.add_argument("--live-vault", default=LIVE_VAULT)
    parser.add_argument("--live-stage", default=LIVE_STAGE)
    args = parser.parse_args()
    result = run(args.area, args.live_vault, args.live_stage)
    print(json.dumps(result, indent=1))
