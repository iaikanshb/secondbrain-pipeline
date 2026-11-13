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
import re
import sys

import merge_topic_proposals as mtp
from typing import Any, Dict, List

AREA = os.environ.get(
    "COURSE_AREA",
    "/home/iaikansh/.local/state/secondbrain-development/whole-course")
VAULT = os.environ.get("LIVE_VAULT", "/home/iaikansh/Documents/second-brain")
OUT = os.path.join(AREA, "promotion-preview")
LIVE_STAGE = os.environ.get(
    "LIVE_STAGE",
    "/home/iaikansh/.local/state/secondbrain-development/live-stage")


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


def _sha256_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _retirements() -> Dict[str, Any]:
    """The legacy maps the user decided to retire (backups prepared)."""
    try:
        with open(os.path.join(AREA, "retired-maps.json"), encoding="utf-8") as h:
            return json.load(h)
    except (OSError, ValueError):
        return {}


def _live_stage_proposals() -> Dict[str, Dict[str, Any]]:
    """The proposals staged against the LIVE vault, by target path.

    A target that EXISTS in the live vault must be published from a proposal
    whose base is the live bytes: the course-area copies are bound to the
    isolated (empty) area, so their base says absent and a publication of
    them would be refused by the base precondition.
    """
    out: Dict[str, Dict[str, Any]] = {}
    root = os.path.join(LIVE_STAGE, "proposals")
    if not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root)):
        manifest_path = os.path.join(root, name, "manifest.json")
        body_path = os.path.join(root, name, "proposal.md")
        if not (os.path.exists(manifest_path) and os.path.exists(body_path)):
            continue
        manifest = json.load(open(manifest_path, encoding="utf-8"))
        out[manifest["relative_path"]] = {"id": name, "manifest": manifest,
                                          "body": body_path}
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
    _frontmatter, body = mtp.split_document(text)
    return body.strip()


def _decisions() -> Dict[str, Any]:
    """The recorded page decisions of the course area (the acceptance facts)."""
    try:
        with open(os.path.join(AREA, "page-decisions.json"), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _page_ids() -> Dict[str, str]:
    """'CMM_L5.pdf p3' -> the canonical page id of the course."""
    out: Dict[str, str] = {}
    try:
        with open(os.path.join(AREA, "course-manifest.json"), encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        return out
    for source in manifest.get("sources", []):
        name = os.path.basename(source["file"])
        for page in source["pages"]:
            out[f"{name} p{page}"] = "sha256:%s:p%06d" % (
                source["document_sha256"], page)
    return out


def _blank_pages() -> Dict[str, str]:
    """The pages recorded as carrying no teachable content -> their page id."""
    ids = _page_ids()
    out: Dict[str, str] = {}
    for record in _decisions().get("blank_pages") or []:
        key = "%s p%s" % (record["document"], record["page"])
        out[ids.get(key, key)] = key
    return out


def _proposal_page_ids(body_path: str) -> List[str]:
    """The page ids a proposal body claims to be about."""
    with open(body_path, encoding="utf-8") as handle:
        text = handle.read()
    return sorted(set(re.findall(r"sha256:[0-9a-f]{64}:p\d{6}", text)))


def build() -> Dict[str, Any]:
    os.makedirs(OUT, exist_ok=True)
    proposals = _proposals()
    live_stage = _live_stage_proposals()
    blanks = _blank_pages()
    superseded = mtp.superseded_proposal_ids(AREA)
    merges = mtp.merge_records(AREA)
    components = mtp.component_proposal_ids(merges)
    entries: List[Dict[str, Any]] = []
    void: List[Dict[str, Any]] = []
    mixed: List[Dict[str, Any]] = []
    missing_live_staged: List[str] = []
    source_index: List[Dict[str, Any]] = []
    counts = {"new": 0, "modified": 0, "unchanged": 0, "blocked": 0,
              "published": 0}
    for proposal in proposals:
        manifest = proposal["manifest"]
        relative = manifest["relative_path"]
        body = _body_of(proposal["body"])
        proposal_id = manifest.get("proposal_id")
        page_ids = _proposal_page_ids(proposal["body"])
        blank_hits = [pid for pid in page_ids if pid in blanks]
        if page_ids and len(blank_hits) == len(page_ids):
            # every page this proposal is about is recorded as carrying no
            # teachable content: the proposal is VOID (the plan records such
            # pages, it never authors them) and it is not a promotion candidate
            void.append({"proposal_id": proposal_id,
                         "relative_path": relative,
                         "pages": [blanks[pid] for pid in blank_hits]})
            continue
        if blank_hits:
            mixed.append({"proposal_id": proposal_id,
                          "relative_path": relative,
                          "blank_pages": [blanks[pid] for pid in blank_hits]})
        if proposal_id in superseded:
            continue          # superseded by a repair: evidence, not a candidate
        if proposal_id in components:
            continue          # merged into one topic note: evidence
        body_text = _body_of(proposal["body"])
        if body_text.lstrip().startswith("{"):
            # a raw analysis record: the Phase 2 source index, NOT a note
            # file (the approved decision keeps them outside 01-Notes)
            source_index.append({"proposal_id": proposal_id,
                                 "relative_path": relative,
                                 "kind": "json_record"})
            continue
        current = _current(relative)
        stage_root = "course"
        if current is not None:
            # the target EXISTS in the live vault: the promotion artifact is
            # the copy staged against the live bytes
            live_copy = live_stage.get(relative)
            if live_copy is not None:
                proposal_id = live_copy["manifest"].get("proposal_id")
                body = _body_of(live_copy["body"])
                proposal = {"id": live_copy["id"],
                            "manifest": live_copy["manifest"]}
                stage_root = "live"
            else:
                missing_live_staged.append(relative)
        published = False
        if current is None:
            state = "new"
            diff = []
        elif stage_root == "live" and _sha256_text(current) == (
                live_stage.get(relative, {}).get("manifest", {})
                .get("proposal", {}).get("sha256")):
            state = "published"
            published = True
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
                        "stage_root": stage_root,
                        "promotion_requirement": requirement})
    # ONE entry per target path: the LIVE-staged copy wins (its base is the
    # live bytes, so a publication is not refused by the base precondition);
    # the course-area copy is the fallback for an absent target
    by_path: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        existing = by_path.get(entry["relative_path"])
        if existing is None or (entry.get("stage_root") == "live"
                                and existing.get("stage_root") != "live"):
            by_path[entry["relative_path"]] = entry
    entries = list(by_path.values())
    counts = {"new": 0, "modified": 0, "unchanged": 0, "blocked": 0}
    for entry in entries:
        counts[entry["state"]] = counts.get(entry["state"], 0) + 1
    missing_live_staged = sorted(set(missing_live_staged))

    decisions = _decisions()
    material_open = len(decisions.get("remaining_material_omissions") or [])
    noncritical = len(decisions.get("accepted_noncritical") or {})
    verdicts = decisions.get("course_verdicts") or {}
    supported = verdicts.get("SUPPORTED", 0)
    by_path: Dict[str, List[str]] = {}
    for entry in entries:
        by_path.setdefault(entry["relative_path"], []).append(
            entry["proposal_id"])
    competing = {path: ids for path, ids in by_path.items() if len(ids) > 1}
    preview = {
        "schema": "secondbrain-promotion-preview/1",
        "kind": "a READ-ONLY preview: nothing was written, promoted or changed",
        "vault_read_only": VAULT,
        "proposals": len(entries),
        "superseded_proposals": len(superseded),
        "merged_topic_proposals": len(merges),
        "live_staged_targets": sum(1 for e in entries
                                   if e.get("stage_root") == "live"),
        "targets_missing_a_live_staged_proposal": missing_live_staged,
        "planned_retirements": _retirements(),
        "source_index_records": {
            "count": len(source_index),
            "note": "the raw analysis records are the Phase 2 source index, "
                    "NOT note files: the approved decision keeps them in the "
                    "stage, reachable through the read-only source index, and "
                    "the Phase 3 authored notes will replace them as the "
                    "promotion candidates",
            "records": source_index},
        "void_proposals": len(void),
        "counts": counts,
        "summary": {
            "absent_targets": counts.get("new", 0),
            "existing_targets_needing_a_backup_and_an_approval":
                counts.get("modified", 0),
            "unique_target_paths": len(by_path),
            "target_paths_with_competing_proposals": len(competing),
            "note": "an existing target is a legacy note: the accepted "
                    "decision layer refuses it unless it is pipeline-owned "
                    "or an approval is recorded; the live vault is only "
                    "ever READ here",
        },
        "entries": entries,
        "competing_targets": [
            {"relative_path": path, "proposals": ids}
            for path, ids in sorted(competing.items())],
        "void_proposals_list": void,
        "mixed_blank_and_content_proposals": mixed,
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
            (f"{material_open} pages with material omissions are still open, so "
             "this preview is not yet a promotion candidate" if material_open else
             f"no page carries an open material omission: {supported} course pages "
             f"are SUPPORTED and {noncritical} are accepted as the plan's "
             "noncritical class (the reason is recorded for each)"),
            f"the {len(void)} proposals for the pages recorded as carrying no "
            "teachable content are VOID and are excluded from any promotion "
            "(the stage keeps them as evidence)",
            (f"{len(competing)} of the {len(by_path)} target paths carry more than "
             "one competing proposal (the per-page notes of one topic): they must "
             "be merged into a single note per target, or given distinct per-page "
             "names, before any promotion - otherwise the last publish would "
             "silently replace the others" if competing else
             "every target path carries exactly one proposal"),
        ],
    }
    with open(os.path.join(OUT, "promotion-preview.json"), "w", encoding="utf-8") as handle:
        json.dump(preview, handle, indent=1, sort_keys=True)
    lines = ["# Promotion-ready preview (READ-ONLY)", "",
             f"Proposals: {preview['proposals']} | {counts}", "",
             "## Summary", ""]
    for key, value in sorted(preview["summary"].items()):
        lines.append(f"- {key}: {value}")
    lines.append("")
    lines.append("## What is NOT done")
    lines.append("")
    for note in preview["not_done"]:
        lines.append(f"- {note}")
    lines.append("")
    if competing:
        lines.append("## Target paths with competing proposals")
        lines.append("")
        for path, ids in sorted(competing.items()):
            lines.append(f"- {path} -> {', '.join(ids)}")
        lines.append("")
    if void:
        lines.append("## VOID proposals (pages with no teachable content)")
        lines.append("")
        for item in void:
            lines.append(f"- {item['proposal_id']} -> {item['relative_path']} "
                         f"({', '.join(item['pages'])})")
        lines.append("")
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
