#!/usr/bin/env python3
"""publish_approved_prose.py - publish ONLY the approved prose targets.

The approved decision (docs/PROMOTION_APPROVAL.json, promotion_decision):
the 7 study maps and the 7 practice files are prose and ARE approved to
publish; the 121 analysis records are NOT (they stay the source index
outside 01-Notes).  This publication also executes the already-approved
retirement of the 7 legacy 'CMM Lecture N MOC' maps, whose verified backups
are the rollback path.

Every write goes through the accepted primitives: stage_proposal (live
bytes), prepare_promotion (the verified backup or the absence record),
publish_new (an absent target) and publish_existing(approved=True) (an
existing target, replaced atomically with the prepared backup as the
rollback source).  The retirement removes exactly the 7 approved paths.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any, Dict, List

import config
import merge_topic_proposals as mtp
import moc
import practice
import vault
import vault_staging as vs

LIVE_VAULT = os.environ.get(
    "LIVE_VAULT", "/home/iaikansh/Documents/second-brain")
LIVE_STAGE = os.environ.get(
    "LIVE_STAGE",
    "/home/iaikansh/.local/state/secondbrain-development/live-stage")
AREA = mtp.AREA
COURSE_STAGE = os.path.join(AREA, "stage")
RETIRED = ["CMM Lecture %d MOC.md" % n for n in range(2, 9)]


def _sha(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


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
    published: List[Dict[str, Any]] = []
    retired: List[Dict[str, Any]] = []
    try:
        for directory, kind in (("05-MOCs", "moc"), ("04-Practice", "practice")):
            root = os.path.join(COURSE_STAGE, "proposals")
            for name in sorted(os.listdir(root)):
                manifest_path = os.path.join(root, name, "manifest.json")
                body_path = os.path.join(root, name, "proposal.md")
                if not (os.path.exists(manifest_path)
                        and os.path.exists(body_path)):
                    continue
                manifest = json.load(open(manifest_path, encoding="utf-8"))
                relative = manifest["relative_path"]
                if not relative.startswith(directory + "/"):
                    continue
                frontmatter, body = mtp.split_document(
                    open(body_path, encoding="utf-8").read())
                import yaml
                meta = yaml.safe_load(frontmatter) or {}
                labels = meta.get("source") or []
                label = (labels[0] if isinstance(labels, list) and labels
                         else labels if isinstance(labels, str) else "")
                title = meta.get("title")
                if kind == "moc":
                    moc.stage_lecture_moc(
                        {"title": title, "course": "CMM",
                         "tags": meta.get("tags") or ["moc", "lecture-moc"],
                         "source": label, "created": meta.get("created")
                         or "2026-01-01", "moc_type": "lecture-moc",
                         "status": meta.get("status") or "clean",
                         "body": body.strip()},
                        source_name=label, stage_root=live_stage,
                        proposal_id=name)
                else:
                    practice.stage_practice(
                        {"title": title, "course": "CMM",
                         "tags": meta.get("tags") or ["practice"],
                         "created": meta.get("created") or "2026-01-01",
                         "status": meta.get("status") or "clean",
                         "body": body.strip()},
                        source_name=label, stage_root=live_stage,
                        proposal_id=name)
                vs.prepare_promotion(live_vault, live_stage, name)
                target = os.path.join(live_vault, relative)
                if os.path.exists(target):
                    receipt = vs.publish_existing(live_vault, live_stage, name,
                                                  approved=True)
                else:
                    receipt = vs.publish_new(live_vault, live_stage, name)
                published.append({"target": relative, "proposal_id": name,
                                  "kind": kind,
                                  "sha256": _sha(target),
                                  "size": os.path.getsize(target),
                                  "receipt": str(receipt)[:200]})
        # the approved retirement: exactly the 7 legacy maps, whose verified
        # backups are the rollback path
        for name in RETIRED:
            path = os.path.join(live_vault, "05-MOCs", name)
            if not os.path.exists(path):
                continue
            digest = _sha(path)
            size = os.path.getsize(path)
            os.unlink(path)
            retired.append({"target": "05-MOCs/" + name, "sha256": digest,
                            "size": size, "removed": True})
    finally:
        for name, value in old.items():
            setattr(config, name, value)
    record = {
        "schema": "secondbrain-approved-publication/1",
        "approved": "docs/PROMOTION_APPROVAL.json (promotion_decision): the 7 "
                    "study maps and the 7 practice files are prose and are "
                    "approved to publish; the 121 analysis records are NOT",
        "published": published,
        "retired": retired,
        "not_published": "the 121 analysis records stay in the stage as the "
                         "read-only source index; they are not note files",
    }
    out = os.path.join(area, "approved-publication.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    return {"published": len(published), "retired": len(retired),
            "record": out}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
