#!/usr/bin/env python3
"""verify_legacy_metadata_preserved.py - check that a re-authored note keeps
the curated metadata of the legacy note it overlaps.

The approved decision requires that where a re-authored topic overlaps an
existing legacy note, that note's curated tags, aliases, dates and
provenance keys are preserved instead of dropped.  This check compares the
staged (live-bound) proposal's frontmatter with the CURRENT live note's
frontmatter and reports every curated key that is lost.

Read-only: it reads the live vault and the stage, and writes nothing.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

import merge_topic_proposals as mtp

LIVE_VAULT = os.environ.get(
    "LIVE_VAULT", "/home/iaikansh/Documents/second-brain")
LIVE_STAGE = os.environ.get(
    "LIVE_STAGE",
    "/home/iaikansh/.local/state/secondbrain-development/live-stage")
CURATED = ("aliases", "tags", "created", "updated", "verified", "audited",
           "status", "source", "sources")


def _frontmatter(path: str) -> Dict[str, Any]:
    import yaml
    text = open(path, encoding="utf-8").read()
    try:
        front, _body = mtp.split_document(text)
    except Exception:
        return {}
    try:
        data = yaml.safe_load(front) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def run(live_vault: str = LIVE_VAULT, live_stage: str = LIVE_STAGE
        ) -> Dict[str, Any]:
    root = os.path.join(live_stage, "proposals")
    checked: List[Dict[str, Any]] = []
    lost: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(root)):
        manifest_path = os.path.join(root, name, "manifest.json")
        body_path = os.path.join(root, name, "proposal.md")
        if not (os.path.exists(manifest_path) and os.path.exists(body_path)):
            continue
        manifest = json.load(open(manifest_path, encoding="utf-8"))
        relative = manifest["relative_path"]
        target = os.path.join(live_vault, relative)
        if not os.path.exists(target):
            continue          # an absent target has no curated metadata
        live = _frontmatter(target)
        staged = _frontmatter(body_path)
        missing = []
        for key in CURATED:
            if key not in live:
                continue
            value = live.get(key)
            if key == "tags":
                have = set(staged.get("tags") or [])
                if not set(value or []) <= have:
                    missing.append({"key": key, "live": value,
                                    "staged": staged.get(key)})
            elif key == "source":
                live_labels = live.get("source")
                if isinstance(live_labels, str):
                    live_labels = [live_labels]
                staged_labels = staged.get("source") or []
                if isinstance(staged_labels, str):
                    staged_labels = [staged_labels]
                if not set(live_labels or []) <= set(staged_labels):
                    missing.append({"key": key, "live": live_labels,
                                    "staged": staged_labels})
            else:
                if key not in staged:
                    missing.append({"key": key, "live": value,
                                    "staged": None})
                elif staged.get(key) != value and key in ("aliases",):
                    missing.append({"key": key, "live": value,
                                    "staged": staged.get(key)})
        record = {"relative_path": relative, "proposal_id": name,
                  "missing": missing}
        checked.append(record)
        if missing:
            lost.append(record)
    return {"existing_targets_checked": len(checked),
            "targets_losing_curated_metadata": len(lost),
            "detail": lost, "checked": checked}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1)[:3000])
