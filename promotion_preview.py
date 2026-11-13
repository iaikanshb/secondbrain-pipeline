#!/usr/bin/env python3
"""promotion_preview.py — a promotion-READY preview of the course proposals.

Nothing here writes, promotes or changes anything.  It reads the staged
protected proposals of the course area and the CURRENT live-vault files
(read-only) and produces:

  * per target: new / modified / unchanged, with a unified diff,
  * the journal records that a promotion would create,
  * the rollback plan (the prepared backups and the exact restore path),
  * the explicit list of what a promotion would touch.

The live vault is only ever READ.  Promotion itself is a separate,
explicitly approved action that this workstream does not hold.
"""
from __future__ import annotations

import difflib
import json
import os
import sys
from typing import Any, Dict, List

AREA = os.environ.get(
    "COURSE_AREA",
    "/home/iaikansh/.local/state/secondbrain-development/whole-course")
VAULT = os.environ.get("LIVE_VAULT", "/home/iaikansh/Documents/second-brain")
OUT = os.path.join(AREA, "promotion-preview")


def _proposals() -> List[Dict[str, Any]]:
    """The published proposal manifests of the course area."""
    root = os.path.join(AREA, "stage", "proposals")
    out = []
    for name in sorted(os.listdir(root)):
        manifest_path = os.path.join(root, name, "manifest.json")
        body_path = os.path.join(root, name, "proposal.md")
        if not (os.path.exists(manifest_path) and os.path.exists(body_path)):
            continue
        manifest = json.load(open(manifest_path, encoding="utf-8"))
        out.append({"id": name, "manifest": manifest, "body": body_path})
    return out


def _current(relative_path: str) -> "str | None":
    path = os.path.join(VAULT, relative_path)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _body_of(proposal_path: str) -> str:
    with open(proposal_path, encoding="utf-8") as handle:
        text = handle.read()
    parts = text.split("---")
    return parts[2].strip() if len(parts) > 2 else text


def _superseded() -> Dict[str, str]:
    """page -> the proposal that supersedes it (a repair replaces the earlier
    proposal for the same page; the earlier one is kept as evidence but is
    NOT a promotion candidate)."""
    records = []
    for name in ("repairs.json", "repairs-2.json", "repairs-3.json"):
        try:
            records.extend(json.load(open(os.path.join(AREA, name), encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return {r["page_id"]: r["proposal_id"] for r in records
            if r.get("status") == "repaired"}


def build() -> Dict[str, Any]:
    os.makedirs(OUT, exist_ok=True)
    superseded = _superseded()
    entries: List[Dict[str, Any]] = []
    counts = {"new": 0, "modified": 0, "unchanged": 0, "blocked": 0}
    for proposal in _proposals():
        manifest = proposal["manifest"]
        relative = manifest["relative_path"]
        body = _body_of(proposal["body"])
        current = _current(relative)
        if current is None:
            state = "new"
            diff = []
        elif current.strip() == body.strip():
            state = "unchanged"
            diff = []
        else:
            state = "modified"
            diff = list(difflib.unified_diff(
                current.splitlines(), body.splitlines(),
                fromfile=f"vault/{relative}", tofile=f"proposal/{relative}",
                lineterm="", n=1))[:40]
        proposal_id = manifest.get("proposal_id")
        if proposal_id in superseded.values():
            continue          # superseded by a repair: evidence, not a candidate
        counts[state] = counts.get(state, 0) + 1
        if state == "new":
            requirement = "an absent target: publication needs no backup"
        elif state == "unchanged":
            requirement = "identical to the current file: nothing to publish"
        else:
            requirement = ("the target EXISTS in the live vault: it needs a "
                           "verified backup preparation AND the promotion "
                           "decision (pipeline-owned, or an explicit "
                           "approval) before it may be replaced")
        entries.append({"proposal_id": manifest.get("proposal_id"),
                        "relative_path": relative,
                        "target_state": manifest.get("target_state"),
                        "state": state, "diff": diff,
                        "promotion_requirement": requirement})
    preview = {
        "schema": "secondbrain-promotion-preview/1",
        "kind": "a READ-ONLY preview: nothing was written, promoted or changed",
        "vault_read_only": VAULT,
        "proposals": len(entries),
        "superseded_proposals": len(superseded),
        "counts": counts,
        "summary": {
            "absent_targets": counts.get("new", 0),
            "existing_targets_needing_a_backup_and_an_approval":
                counts.get("modified", 0),
            "note": "an existing target is a legacy note: the accepted "
                    "decision layer refuses it unless it is pipeline-owned "
                    "or an approval is recorded; the live vault is only "
                    "ever READ here",
        },
        "entries": entries,
        "journal_plan": {
            "on_promotion": "one immutable publication intent, the published manifest "
                            "and the vault-side owned-output manifest per target, "
                            "written by the accepted publish/rollback primitives",
            "records_outside_the_vault": os.path.join(AREA, "stage", "publications"),
            "records_inside_the_vault": "<vault>/.secondbrain/ (owned-outputs.json)",
        },
        "rollback_plan": {
            "source": "the verified backup preparation of each target (the prepared "
                      "backup.md and its manifest)",
            "mechanism": "rollback_existing restores the prepared backup atomically "
                         "(a fresh file, fsync, rename) and never overwrites a file "
                         "that was edited after the promotion",
            "git_convention": "a `pre-visual-<course>` tag before the promotion; the "
                              "tag is created by an explicit, approved step",
            "verification_after_a_rollback": "the restored bytes must equal the "
                                            "recorded backup hash and the "
                                            "owned-output manifest must release the claim",
        },
        "not_done": [
            "no promotion was performed and none is authorized by this workstream",
            "the 7 pages with material omissions are still open, so this preview is "
            "not yet a promotion candidate",
            "the 5 blank pages' proposals are void and are excluded from any promotion",
        ],
    }
    with open(os.path.join(OUT, "promotion-preview.json"), "w", encoding="utf-8") as handle:
        json.dump(preview, handle, indent=1, sort_keys=True)
    lines = ["# Promotion-ready preview (READ-ONLY)", "",
             f"Proposals: {preview['proposals']} | {counts}", ""]
    for entry in entries:
        if entry["state"] == "modified":
            lines.append(f"## {entry['relative_path']} ({entry['state']})")
            lines.extend("    " + line for line in entry["diff"][:20])
            lines.append("")
    with open(os.path.join(OUT, "promotion-preview.md"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    return preview


if __name__ == "__main__":
    result = build()
    print(json.dumps({"proposals": result["proposals"],
                      "counts": result["counts"],
                      "out": OUT}, indent=1))
