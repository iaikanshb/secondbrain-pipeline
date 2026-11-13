#!/usr/bin/env python3
"""vault_journal.py — the vault-side owned-output manifest and promotion journal.

The canonical plan puts these records **inside** the vault
(``<vault>/.secondbrain/``) so they are backed up with the vault: they
describe the vault's *meaning*.  If a vault rollback is not paired with a
matching manifest, every reverted file looks user-edited.

They are written ONLY by an explicit, approved promotion or rollback --
never by a staging step, never by a test run against the live vault.

Layout::

    <vault>/.secondbrain/owned-outputs.json     the manifest (one entry per target)
    <vault>/.secondbrain/promotions/<id>.json   one append-only record per promotion
    <vault>/.secondbrain/rollbacks/<id>.json    one append-only record per rollback

The manifest is rewritten atomically (a fresh file, fsynced, renamed over
the old one) and the journal records are immutable: an existing record is
never rewritten, only verified.
"""
from __future__ import annotations

import datetime
import json
import os
from typing import Any, Dict, List, Optional

DIR_NAME = ".secondbrain"
MANIFEST_NAME = "owned-outputs.json"
MANIFEST_SCHEMA = "secondbrain-owned-outputs/1"
PROMOTION_SCHEMA = "secondbrain-vault-promotion/1"
ROLLBACK_SCHEMA = "secondbrain-vault-rollback/1"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _base_dir(vault_root: str) -> str:
    return os.path.join(vault_root, DIR_NAME)


def manifest_path(vault_root: str) -> str:
    return os.path.join(_base_dir(vault_root), MANIFEST_NAME)


def _atomic_write(path: str, data: bytes) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    fd = os.open(parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_manifest(vault_root: str) -> Dict[str, Any]:
    """The current manifest, or an empty one when it does not exist yet."""
    try:
        with open(manifest_path(vault_root), encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, OSError, ValueError):
        return {"schema": MANIFEST_SCHEMA, "updated_at": None, "outputs": {}}
    if not isinstance(data, dict) or not isinstance(data.get("outputs"), dict):
        return {"schema": MANIFEST_SCHEMA, "updated_at": None, "outputs": {}}
    return data


def owned_outputs(vault_root: str) -> List[str]:
    """The relative paths the manifest currently claims as pipeline-owned."""
    manifest = read_manifest(vault_root)
    return sorted(rel for rel, entry in manifest["outputs"].items()
                  if isinstance(entry, dict) and entry.get("status") == "owned")


def _write_journal_record(vault_root: str, kind: str, record_id: str,
                          record: Dict[str, Any]) -> Dict[str, Any]:
    """Append one immutable journal record (never rewritten)."""
    path = os.path.join(_base_dir(vault_root), kind, record_id + ".json")
    data = (json.dumps(record, indent=1, sort_keys=True) + "\n").encode()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            existing = json.load(handle)
        if existing != record:
            raise RuntimeError("journal record changed; evidence preserved")
        return existing
    _atomic_write(path, data)
    return record


def record_promotion(vault_root: str, *, proposal_id: str, relative_path: str,
                      new_sha256: str, old_sha256: str, backup_sha256: str,
                      approved: bool, at: Optional[str] = None) -> Dict[str, Any]:
    """Record ONE approved promotion in the vault and claim the output.

    The manifest entry is what makes the file pipeline-owned: without it a
    rolled back file looks user-edited.
    """
    stamp = at or _now_iso()
    record = {
        "schema": PROMOTION_SCHEMA,
        "proposal_id": proposal_id,
        "relative_path": relative_path,
        "published_sha256": new_sha256,
        "replaced_sha256": old_sha256,
        "backup_sha256": backup_sha256,
        "approved": bool(approved),
        "at": stamp,
    }
    _write_journal_record(vault_root, "promotions", proposal_id, record)
    manifest = read_manifest(vault_root)
    manifest["schema"] = MANIFEST_SCHEMA
    manifest["updated_at"] = stamp
    manifest["outputs"][relative_path] = {
        "proposal_id": proposal_id,
        "sha256": new_sha256,
        "status": "owned",
        "approved": bool(approved),
        "at": stamp,
    }
    _atomic_write(manifest_path(vault_root),
                  (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode())
    return record


def record_rollback(vault_root: str, *, proposal_id: str, relative_path: str,
                    restored_sha256: str, replaced_sha256: str,
                    at: Optional[str] = None) -> Dict[str, Any]:
    """Record ONE rollback and release the manifest claim.

    A rollback that is not paired with the manifest would leave the
    reverted file looking user-edited; the entry is therefore kept with
    the status 'rolled-back' (the history stays) and no longer counts as
    owned.
    """
    stamp = at or _now_iso()
    record = {
        "schema": ROLLBACK_SCHEMA,
        "proposal_id": proposal_id,
        "relative_path": relative_path,
        "restored_sha256": restored_sha256,
        "replaced_sha256": replaced_sha256,
        "at": stamp,
    }
    _write_journal_record(vault_root, "rollbacks", proposal_id, record)
    manifest = read_manifest(vault_root)
    manifest["schema"] = MANIFEST_SCHEMA
    manifest["updated_at"] = stamp
    entry = manifest["outputs"].get(relative_path)
    if isinstance(entry, dict):
        entry["status"] = "rolled-back"
        entry["rolled_back_at"] = stamp
        entry["restored_sha256"] = restored_sha256
    _atomic_write(manifest_path(vault_root),
                  (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode())
    return record
