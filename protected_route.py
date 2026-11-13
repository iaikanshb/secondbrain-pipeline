#!/usr/bin/env python3
"""protected_route.py — the Phase0 protected route over accepted primitives.

The staging primitive, the four staged producers and the read-only ownership
inspector were accepted independently.  What was missing is the *route*: one
coherent, explicit way to run a prepared source document through them and to
record what would happen, without touching the live vault.

This module supplies exactly that.  It

  * consumes PREPARED records only (the same cached shape the accepted
    staged producers consume) and therefore makes **no model call**,
  * stages every document through the accepted staged producers below an
    explicitly initialized outside-vault stage root,
  * takes a **read-only** ownership snapshot of every staged target
    (``vault_staging.inspect_target_ownership``) and records it next to the
    proposal, and
  * returns/optionally persists one run manifest.

It never writes the live vault, never commits, never touches flashcards,
``done.json`` or embeddings, and never promotes.  An ownership snapshot is
evidence about the current state of a target; it is **never** permission to
overwrite that target.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Sequence

import config
import vault
import vault_staging as vs

RUN_MANIFEST_SCHEMA = "phase0-protected-route/1"


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    return value



def _outside_vault(vault_root: str, path: str) -> bool:
    root = os.path.abspath(vault_root)
    target = os.path.abspath(path)
    return not (target == root or target.startswith(root + os.sep))


def ownership_snapshot(vault_root: str, relative_path: str,
                       trusted_commits: Sequence[str] = ()) -> Dict[str, Any]:
    """READ-ONLY ownership snapshot of one existing target.

    Delegates to the accepted inspector; the trusted commit list is always
    supplied explicitly and is never inferred.
    """
    return vs.inspect_target_ownership(vault_root, relative_path,
                                       list(trusted_commits))


def _stage_notes(candidates, *, source_name, stage_root, proposal_namespace):
    """Stage prepared note candidates as proposals (STAGES ONLY).

    The trusted client ``source_name`` OVERRIDES any provenance field the
    candidate carries.  Validates every input before the first artifact; a
    failure after an earlier candidate keeps its evidence.  No model calls,
    no live-vault writes.
    """
    if source_name:
        vault.read_source_labels([source_name], path="<source>")
    vs._validate_proposal_id(proposal_namespace)
    prepared = []
    for index, record in enumerate(candidates):
        if not isinstance(record, dict):
            raise TypeError(f"candidate {index}: must be a dict")
        title = record.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"candidate {index}: title must be a non-empty str")
        sanitized_title = vault.sanitize_title(title)
        if not sanitized_title:
            raise ValueError(f"candidate {index}: title sanitizes to empty")
        vs._validate_relative_path(os.path.relpath(
            os.path.join(config.NOTES, sanitized_title + ".md"), config.VAULT))
        course = record.get("course", "")
        if not isinstance(course, str):
            raise TypeError(f"candidate {index}: course must be a str")
        tags = record.get("tags", [])
        if not isinstance(tags, list) or not all(isinstance(x, str) for x in tags):
            raise TypeError(f"candidate {index}: tags must be a list of str")
        created = record.get("created")
        if not isinstance(created, str):
            raise TypeError(f"candidate {index}: created must be a str")
        status = record.get("status")
        if not isinstance(status, str):
            raise TypeError(f"candidate {index}: status must be a str")
        body = record.get("body")
        if not isinstance(body, str) or not body.strip():
            raise ValueError(f"candidate {index}: body must be a non-empty str")
        prepared.append({"title": title, "course": course, "tags": list(tags),
                         "created": created, "status": status, "body": body})
    # literal root binding + marker gate BEFORE the first artifact
    v_fd, v_id, s_fd, s_id = vs._validate_roots(config.VAULT, stage_root)
    try:
        vs._require_marker(s_fd, s_id, stage_root, v_id, config.VAULT)
    finally:
        os.close(v_fd)
        os.close(s_fd)
    if not prepared:
        return []
    receipts = []
    for index, candidate in enumerate(prepared):
        proposal_id = f"{proposal_namespace}-{index:03d}"
        receipts.append(vault.stage_markdown(
            "note",
            title=candidate["title"],
            course=candidate["course"],
            tags=candidate["tags"],
            source=source_name,
            created=candidate["created"],
            status=candidate["status"],
            body=candidate["body"],
            stage_root=stage_root,
            proposal_id=proposal_id))
    return receipts


def stage_document(
    *,
    source_name: str,
    stage_root: str,
    proposal_namespace: str,
    notes: Sequence[dict] = (),
    vault_root: Optional[str] = None,
    trusted_commits: Sequence[str] = (),
    run_manifest_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Stage one prepared source document's notes as protected proposals.

    ``notes`` are PREPARED records; this function never prepares, expands
    or merges anything itself.  Returns the run manifest: the staged
    proposals with fresh read-only ownership snapshots, plus the explicit
    facts that no live write, promotion, Git operation or done-mark
    happened.
    """
    source_name = _require_str(source_name, "source_name")
    stage_root = _require_str(stage_root, "stage_root")
    if not stage_root:
        raise ValueError("stage_root must not be empty")
    if not os.path.isabs(stage_root):
        raise ValueError("stage_root must be an absolute path")
    proposal_namespace = _require_str(proposal_namespace, "proposal_namespace")
    if not proposal_namespace:
        raise ValueError("proposal_namespace must not be empty")
    vs._validate_proposal_id(proposal_namespace)
    if not isinstance(notes, (list, tuple)):
        raise TypeError("notes must be a list/tuple of prepared records")

    vault = os.path.abspath(vault_root or config.VAULT)
    trusted = list(trusted_commits or [])

    receipts: List[Dict[str, Any]] = _stage_notes(
        list(notes), source_name=source_name, stage_root=stage_root,
        proposal_namespace=proposal_namespace)

    proposals = []
    for receipt in receipts:
        relative_path = receipt.get("relative_path")
        if not isinstance(relative_path, str) or not relative_path:
            raise ValueError("staged receipt without a relative_path")
        snapshot = ownership_snapshot(vault, relative_path, trusted)
        proposals.append({
            "proposal_id": receipt.get("proposal_id"),
            "relative_path": relative_path,
            "target_state": receipt.get("target_state"),
            "ownership": snapshot.get("class"),
            "ownership_is_permission": False,
        })

    manifest = {
        "schema": RUN_MANIFEST_SCHEMA,
        "source_name": source_name,
        "proposal_namespace": proposal_namespace,
        "vault_root": vault,
        "stage_root": stage_root,
        "proposals": proposals,
        "live_vault_writes": 0,
        "promotions": 0,
        "git_operations": 0,
        "flashcard_appends": 0,
        "done_marks": 0,
        "ownership_authority": "read-only evidence; never overwrite permission",
    }

    if run_manifest_path is not None:
        path = _require_str(run_manifest_path, "run_manifest_path")
        if not os.path.isabs(path):
            raise ValueError("run_manifest_path must be an absolute path")
        if not _outside_vault(vault, path):
            raise ValueError("run_manifest_path must be outside the vault")
        parent = os.path.dirname(path)
        if parent and not os.path.isdir(parent):
            raise ValueError("run_manifest_path parent directory does not exist")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=1, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
    return manifest
