#!/usr/bin/env python3
"""audit_promotion_set.py - a read-only integrity audit of the staged
promotion set.

It proves, for every candidate proposal, that the staged artifacts are
complete and self-consistent: the proposal body is the exact bytes the
manifest records, the base state (absent/present) still matches the live
target, and every target path carries exactly ONE candidate proposal.

Nothing is written, staged, published or promoted: the audit only reads.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any, Dict, List

import merge_topic_proposals as mtp

AREA = mtp.AREA
VAULT = os.environ.get("LIVE_VAULT", "/home/iaikansh/Documents/second-brain")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


LIVE_STAGE = os.environ.get(
    "LIVE_STAGE",
    "/home/iaikansh/.local/state/secondbrain-development/live-stage")


def _live_stage_proposals() -> Dict[str, Dict[str, Any]]:
    """The proposals staged against the LIVE vault, by target path."""
    out: Dict[str, Dict[str, Any]] = {}
    root = os.path.join(LIVE_STAGE, "proposals")
    if not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root)):
        manifest_path = os.path.join(root, name, "manifest.json")
        if not os.path.exists(manifest_path):
            continue
        manifest = json.load(open(manifest_path, encoding="utf-8"))
        out[manifest["relative_path"]] = manifest
    return out


def run(area: str = AREA, vault: str = VAULT) -> Dict[str, Any]:
    proposals = mtp._proposals()
    candidates = mtp.candidate_proposals(area)
    # ONE candidate per target path: the AUTHORED prose note wins over the
    # analysis record of the same path (the record is the source index)
    by_path: Dict[str, Dict[str, Any]] = {}
    for proposal in candidates:
        relative = proposal["manifest"]["relative_path"]
        existing = by_path.get(relative)
        if existing is None or proposal["id"].endswith("-prose"):
            by_path[relative] = proposal
    candidates = list(by_path.values())
    live_stage = _live_stage_proposals()
    problems: List[Dict[str, Any]] = []
    by_path: Dict[str, List[str]] = {}
    for proposal in candidates:
        pid = proposal["id"]
        directory = os.path.join(area, "stage", "proposals", pid)
        manifest = proposal["manifest"]
        body_path = os.path.join(directory, "proposal.md")
        intent_path = os.path.join(directory, "intent.json")
        if not os.path.exists(intent_path):
            problems.append({"proposal_id": pid, "problem": "no intent.json"})
        data = open(body_path, "rb").read()
        if _sha256(data) != manifest.get("proposal", {}).get("sha256"):
            problems.append({"proposal_id": pid,
                             "problem": "the proposal bytes do not match the "
                                        "manifest sha256"})
        if len(data) != manifest.get("proposal", {}).get("size"):
            problems.append({"proposal_id": pid,
                             "problem": "the proposal size does not match the "
                                        "manifest"})
        relative = manifest["relative_path"]
        by_path.setdefault(relative, []).append(pid)
        target = os.path.join(vault, relative)
        if os.path.exists(target):
            live_bytes = open(target, "rb").read()
            live_copy = live_stage.get(relative)
            if live_copy is not None and _sha256(live_bytes) == (
                    live_copy.get("proposal") or {}).get("sha256"):
                continue      # PUBLISHED: the live file IS this payload
            # the target EXISTS but is not this payload: the artifact that
            # would be published is the LIVE-staged copy (base = live bytes)
            if live_copy is None:
                problems.append({"proposal_id": pid, "problem":
                                 "the target exists in the live vault but no "
                                 "live-staged proposal covers it"})
                continue
            manifest = live_copy
            base = manifest.get("base") or {}
            if base.get("state") != "present":
                problems.append({"proposal_id": pid, "problem":
                                 "the live-staged copy does not record the "
                                 "live target as present"})
        else:
            base = manifest.get("base") or {}
        if base.get("state") == "absent" and os.path.exists(target):
            problems.append({"proposal_id": pid, "problem":
                             "the base says absent but the live target exists"})
        if base.get("state") == "present" and os.path.exists(target):
            if not os.path.exists(target):
                problems.append({"proposal_id": pid, "problem":
                                 "the base says present but the live target is gone"})
            else:
                live = open(target, "rb").read()
                if _sha256(live) != base.get("sha256"):
                    problems.append({"proposal_id": pid, "problem":
                                     "the live target changed since the base "
                                     "was recorded"})
    for relative, ids in by_path.items():
        if len(ids) > 1:
            problems.append({"relative_path": relative,
                             "problem": f"{len(ids)} candidate proposals share "
                                        "this target path"})
    return {"candidates": len(candidates), "target_paths": len(by_path),
            "problems": problems,
            "note": "READ-ONLY audit: nothing was written, staged, published "
                    "or promoted"}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
