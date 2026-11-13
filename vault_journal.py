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
    <vault>/.secondbrain/.journal.lock          flock serializing manifest writes

The manifest is rewritten atomically (a fresh temp, fsynced, renamed over
the old one) and the journal records are immutable: an existing record is
never rewritten, only verified.

Path discipline (no writes through links, no outside-vault escape):

  * every journal write resolves the vault root and each component below
    it through HELD DIRECTORY FILE DESCRIPTORS, opened with O_NOFOLLOW;
  * ``.secondbrain`` and ``promotions``/``rollbacks`` that are symlinks or
    non-directories are refused BEFORE anything is created or written;
  * the ancestor binding is re-verified (path inode == held-fd inode)
    under the journal lock immediately before every manifest mutation, so
    a swap between the preflight and the write fails closed;
  * journal record creation is atomic AND no-clobber (O_EXCL temp +
    hardlink), and the temporary file is removed on EVERY outcome,
    including a lost creation race.

Concurrency: the manifest read-modify-write transaction runs under an
exclusive ``flock`` on ``.journal.lock`` (per-open-file-description, so it
serializes both cooperating processes and threads).  A blocked writer
retries with a bounded deadline and then fails closed; it never deadlocks
on a slow reader.

Replay semantics (crash/replay across clocks):

  * a replay with the SAME semantic payload is a no-op: the original event
    timestamp stands (implicit timestamps reuse it; an explicit, altered
    timestamp never rewrites evidence), and a completed journal+manifest
    state is rewritten NOWHERE -- bytes and mtimes are preserved;
  * an INTERRUPTED transaction (journal record present, manifest entry
    missing or stale) is completed from the journal record's original
    timestamp;
  * a LATER legitimate state (a rollback after the promotion, a later
    promotion after the rollback) is never reverted or resurrected by a
    replay, and a manifest entry owned by a DIFFERENT proposal is a
    conflicting state: fail closed, write nothing.

A malformed or mis-shaped owned-outputs manifest is never silently
replaced by a fresh empty one (that would erase evidence and silently
bootstrap ownership); only the standard library is used.
"""
from __future__ import annotations

import contextlib
import datetime
import errno
import fcntl
import json
import os
import re
import time
import uuid
from typing import Any

DIR_NAME = ".secondbrain"
MANIFEST_NAME = "owned-outputs.json"
MANIFEST_SCHEMA = "secondbrain-owned-outputs/1"
PROMOTION_SCHEMA = "secondbrain-vault-promotion/1"
ROLLBACK_SCHEMA = "secondbrain-vault-rollback/1"

RECORD_SUBDIRS = {"promotions", "rollbacks"}
LOCK_NAME = ".journal.lock"
LOCK_DEADLINE_S = 10.0

_RECORD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _base_dir(vault_root: str) -> str:
    return os.path.join(vault_root, DIR_NAME)


def manifest_path(vault_root: str) -> str:
    return os.path.join(_base_dir(vault_root), MANIFEST_NAME)


def _validate_record_id(record_id: str) -> str:
    """A record id is one path segment: no separators, no '..'."""
    if not isinstance(record_id, str) or not _RECORD_ID_RE.fullmatch(record_id) \
            or ".." in record_id:
        raise ValueError(
            "proposal id must match [A-Za-z0-9][A-Za-z0-9._-]{0,127} "
            "without '..'")
    return record_id


# -- fd-held directory resolution -----------------------------------------


def _open_journal_dir(parent_fd: int, name: str, create: bool) -> int:
    """Open ``name`` under the held ``parent_fd`` as a REAL directory.

    The component is never followed through a symlink (O_NOFOLLOW) and is
    never a plain file (O_DIRECTORY).  ``create`` may mkdir it first; an
    existing symlink makes the mkdir a no-op (EEXIST) and the open then
    refuses with ELOOP, so a planted link can never be traversed.
    """
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno != errno.EEXIST:
                raise
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                       dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(
                f"journal path component is a symlink; refused: {name}"
            ) from exc
        if exc.errno == errno.ENOTDIR:
            raise RuntimeError(
                f"journal path component is not a directory; refused: {name}"
            ) from exc
        raise


def _verify_base_bound(root_fd: int, base_fd: int, vault_root: str) -> None:
    """The ``.secondbrain`` PATH must still be the held directory INODE.

    A preflight check alone is not enough: this re-verification runs under
    the journal lock immediately before every manifest mutation, so a root
    or ancestor swap between open and write is refused, not traversed.
    """
    from vault_staging import _component_open
    fresh_fd, _ = _component_open(vault_root, "vault_root")
    try:
        if not os.path.samestat(os.fstat(fresh_fd), os.fstat(root_fd)):
            raise RuntimeError("vault root path changed during journal transaction")
    finally:
        os.close(fresh_fd)
    try:
        st = os.stat(DIR_NAME, dir_fd=root_fd, follow_symlinks=False)
    except OSError as exc:
        raise RuntimeError(
            "the journal metadata root vanished during the transaction"
        ) from exc
    held = os.fstat(base_fd)
    if not os.path.samestat(st, held):
        raise RuntimeError(
            "the journal metadata root was swapped during the transaction; "
            "refusing to mutate")


# -- low-level atomic byte writes (all fd-relative) ------------------------


def _temp_name(name: str) -> str:
    return f"{name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"


def _write_temp(dir_fd: int, final_name: str, data: bytes) -> str:
    """Write ``data`` to a fresh O_EXCL|O_NOFOLLOW temp in ``dir_fd``."""
    temp = _temp_name(final_name)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=dir_fd)
        raise
    return temp


def _fsync_dir(dir_fd: int) -> None:
    os.fsync(dir_fd)


def _atomic_write_in(dir_fd: int, name: str, data: bytes) -> None:
    """Atomically replace ``name`` in the held directory with ``data``."""
    temp = _write_temp(dir_fd, name, data)
    try:
        os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=dir_fd)
        raise
    _fsync_dir(dir_fd)


def _create_record(path: str, data: bytes, dir_fd: int | None = None
                   ) -> bool:
    """Atomically create a NEW journal record, never clobbering one that
    exists (hardlink create-if-absent).  Returns False when a record
    already exists -- and removes the temporary file on EVERY outcome,
    including the lost-creation race.

    With ``dir_fd`` the path is a plain name inside that held directory;
    without it, ``path`` is a filesystem path (standalone/test use).
    """
    owned_fd: int | None = None
    if dir_fd is None:
        parent = os.path.dirname(path) or "."
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(f"journal directory unusable: {exc}") from exc
        owned_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        dir_fd = owned_fd
        path = os.path.basename(path)
    try:
        temp = _write_temp(dir_fd, path, data)
        created = False
        try:
            try:
                os.link(temp, path, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except OSError as exc:
                if exc.errno != errno.EEXIST:
                    raise
            else:
                created = True
                _fsync_dir(dir_fd)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temp, dir_fd=dir_fd)
        return created
    finally:
        if owned_fd is not None:
            os.close(owned_fd)


def _read_record_in(dir_fd: int, name: str) -> dict[str, Any] | None:
    """An existing journal record, or None when absent.

    The read refuses a symlinked record (O_NOFOLLOW): evidence is never
    taken from, or written through, a link.  An unreadable record fails
    closed instead of being replaced.
    """
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(
                "journal record is a symlink; evidence refused") from exc
        raise
    with os.fdopen(fd, "rb") as handle:
        data = handle.read()
    try:
        record = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(
            "journal record unreadable; evidence preserved") from exc
    if not isinstance(record, dict):
        raise RuntimeError(
            "journal record is not an object; evidence preserved")
    return record


# -- the journal lock ------------------------------------------------------


@contextlib.contextmanager
def _journal_lock(base_fd: int):
    """Serialize manifest read-modify-write transactions.

    ``flock`` is held per open file description, so separate ``open()``
    calls serialize both cooperating PROCESSES and THREADS.  A blocked
    writer retries until a bounded deadline and then fails closed; it
    never waits forever on a slow reader.
    """
    fd = os.open(LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600,
                 dir_fd=base_fd)
    try:
        deadline = time.monotonic() + LOCK_DEADLINE_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "journal lock busy; refusing to mutate the manifest"
                    ) from None
                time.sleep(0.02)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# -- manifest reads --------------------------------------------------------


def _manifest_bytes(base_fd: int) -> bytes | None:
    """The manifest bytes via the held base fd; None when absent.

    A symlinked manifest is refused: evidence is never read through a
    link that could have been planted over the real record.
    """
    try:
        fd = os.open(MANIFEST_NAME, os.O_RDONLY | os.O_NOFOLLOW,
                     dir_fd=base_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(
                "owned-outputs manifest is a symlink; evidence refused"
            ) from exc
        raise
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def _parse_manifest(data: bytes | None) -> dict[str, Any] | None:
    if data is None:
        return None
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(
            "owned-outputs manifest is malformed; refusing to rewrite it "
            "(evidence preserved)") from exc
    if not isinstance(parsed, dict) or not isinstance(
            parsed.get("outputs"), dict):
        raise RuntimeError(
            "owned-outputs manifest has an unrecognized shape; refusing to "
            "rewrite it (evidence preserved)")
    return parsed


def _read_manifest_for_write(vault_root: str) -> dict[str, Any]:
    """The manifest for a WRITING transaction.

    Unlike :func:`read_manifest` (the lenient inspection read), a missing
    metadata root yields a fresh manifest, but a malformed or mis-shaped
    one fails closed: rewriting it from scratch would erase the evidence
    of every prior entry and silently bootstrap ownership.
    """
    try:
        from vault_staging import _component_open
        root_fd, _ = _component_open(vault_root, "vault_root")
    except OSError as exc:
        raise RuntimeError(f"vault root unusable: {exc}") from exc
    try:
        base_fd = _open_journal_dir(root_fd, DIR_NAME, create=False)
        try:
            parsed = _parse_manifest(_manifest_bytes(base_fd))
        finally:
            os.close(base_fd)
    finally:
        os.close(root_fd)
    return parsed or {"schema": MANIFEST_SCHEMA, "updated_at": None,
                      "outputs": {}}


def read_manifest(vault_root: str) -> dict[str, Any]:
    """The current manifest, or an empty one when it does not exist yet."""
    try:
        with open(manifest_path(vault_root), encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, OSError, ValueError):
        return {"schema": MANIFEST_SCHEMA, "updated_at": None, "outputs": {}}
    if not isinstance(data, dict) or not isinstance(data.get("outputs"), dict):
        return {"schema": MANIFEST_SCHEMA, "updated_at": None, "outputs": {}}
    return data


def owned_outputs(vault_root: str) -> list:
    """The relative paths the manifest currently claims as pipeline-owned."""
    manifest = read_manifest(vault_root)
    return sorted(rel for rel, entry in manifest["outputs"].items()
                  if isinstance(entry, dict) and entry.get("status") == "owned")


# -- the locked transaction ------------------------------------------------


def _require_same_semantics(existing: dict[str, Any],
                            semantic: dict[str, Any]) -> None:
    """The immutable record must match every semantic field (``at`` excluded)."""
    for key, value in semantic.items():
        if existing.get(key) != value:
            raise RuntimeError("journal record changed; evidence preserved")
    if not isinstance(existing.get("at"), str) or not existing["at"]:
        raise RuntimeError(
            "journal record has no timestamp; evidence preserved")


def _author_record(subdir_fd: int, record_id: str, candidate: dict[str, Any]
                   ) -> dict[str, Any]:
    """Create-or-read the immutable record; the existing one is authoritative."""
    data = (json.dumps(candidate, indent=1, sort_keys=True) + "\n").encode()
    if not _create_record(record_id + ".json", data, dir_fd=subdir_fd):
        existing = _read_record_in(subdir_fd, record_id + ".json")
        if existing is None:
            raise RuntimeError("journal record vanished during creation")
        return existing
    return candidate


def _write_manifest(base_fd: int, manifest: dict[str, Any], stamp: str
                    ) -> None:
    manifest["schema"] = MANIFEST_SCHEMA
    manifest["updated_at"] = stamp
    _atomic_write_in(base_fd, MANIFEST_NAME,
                     (json.dumps(manifest, indent=1, sort_keys=True)
                      + "\n").encode())


def record_promotion(vault_root: str, *, proposal_id: str, relative_path: str,
                     new_sha256: str, old_sha256: str, backup_sha256: str,
                     approved: bool, at: str | None = None) -> dict[str, Any]:
    """Record ONE approved promotion in the vault and claim the output.

    The manifest entry is what makes the file pipeline-owned: without it a
    rolled back file looks user-edited.

    Replay (see the module docstring): a matching record is authoritative,
    its original timestamp is reused, a completed manifest state is left
    untouched (bytes and mtime preserved), a later rollback is never
    resurrected, an interrupted transaction is completed from the record,
    and a manifest entry owned by a different proposal fails closed.
    """
    pid = _validate_record_id(proposal_id)
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("relative_path must be a non-empty str")
    semantic = {
        "schema": PROMOTION_SCHEMA,
        "proposal_id": pid,
        "relative_path": relative_path,
        "published_sha256": new_sha256,
        "replaced_sha256": old_sha256,
        "backup_sha256": backup_sha256,
        "approved": bool(approved),
    }
    from vault_staging import _component_open
    root_fd, _ = _component_open(vault_root, "vault_root")
    try:
        base_fd = _open_journal_dir(root_fd, DIR_NAME, create=True)
        try:
            with _journal_lock(base_fd):
                promos_fd = _open_journal_dir(base_fd, "promotions",
                                              create=True)
                try:
                    _verify_base_bound(root_fd, base_fd, vault_root)
                    record = _author_record(
                        promos_fd, pid,
                        dict(semantic, at=at or _now_iso()))
                    _require_same_semantics(record, semantic)
                    stamp = record["at"]
                    # re-verify the ancestor binding under the held lock
                    # BEFORE reading and again BEFORE mutating
                    _verify_base_bound(root_fd, base_fd, vault_root)
                    manifest = _read_manifest_for_write(vault_root)
                    entry = manifest["outputs"].get(relative_path)
                    desired = {"proposal_id": pid, "sha256": new_sha256,
                               "status": "owned", "approved": bool(approved),
                               "at": stamp}
                    mutate = None
                    if isinstance(entry, dict):
                        if (entry.get("status") == "owned"
                                and entry.get("proposal_id") == pid
                                and entry.get("sha256") == new_sha256):
                            return record  # complete: a replay rewrites nothing
                        if entry.get("status") == "rolled-back":
                            rolled = entry.get("rolled_back_at")
                            if not isinstance(rolled, str) or not rolled:
                                raise RuntimeError(
                                    "manifest rollback entry has no "
                                    "timestamp; refusing to reorder evidence")
                            if rolled >= stamp:
                                return record  # a LATER rollback stands
                            mutate = desired  # the promotion is the later state
                        else:
                            raise RuntimeError(
                                "manifest entry conflicts with the promotion "
                                "journal; failing closed")
                    else:
                        mutate = desired  # interrupted transaction: complete it
                    manifest["outputs"][relative_path] = mutate
                    _verify_base_bound(root_fd, base_fd, vault_root)
                    _write_manifest(base_fd, manifest, stamp)
                    return record
                finally:
                    os.close(promos_fd)
        finally:
            os.close(base_fd)
    finally:
        os.close(root_fd)


def record_rollback(vault_root: str, *, proposal_id: str, relative_path: str,
                    restored_sha256: str, replaced_sha256: str,
                    at: str | None = None) -> dict[str, Any]:
    """Record ONE rollback and release the manifest claim.

    A rollback that is not paired with the manifest would leave the
    reverted file looking user-edited; the entry is therefore kept with
    the status 'rolled-back' (the history stays) and no longer counts as
    owned.  Replay semantics mirror :func:`record_promotion`: a later
    promotion of the same proposal is never reverted, a different
    proposal's entry fails closed, and a completed state is a no-op.
    """
    pid = _validate_record_id(proposal_id)
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("relative_path must be a non-empty str")
    semantic = {
        "schema": ROLLBACK_SCHEMA,
        "proposal_id": pid,
        "relative_path": relative_path,
        "restored_sha256": restored_sha256,
        "replaced_sha256": replaced_sha256,
    }
    from vault_staging import _component_open
    root_fd, _ = _component_open(vault_root, "vault_root")
    try:
        base_fd = _open_journal_dir(root_fd, DIR_NAME, create=True)
        try:
            with _journal_lock(base_fd):
                rollbacks_fd = _open_journal_dir(base_fd, "rollbacks",
                                                 create=True)
                try:
                    _verify_base_bound(root_fd, base_fd, vault_root)
                    record = _author_record(
                        rollbacks_fd, pid,
                        dict(semantic, at=at or _now_iso()))
                    _require_same_semantics(record, semantic)
                    stamp = record["at"]
                    _verify_base_bound(root_fd, base_fd, vault_root)
                    manifest = _read_manifest_for_write(vault_root)
                    entry = manifest["outputs"].get(relative_path)
                    if isinstance(entry, dict):
                        if (entry.get("status") == "rolled-back"
                                and entry.get("proposal_id") == pid
                                and entry.get("restored_sha256")
                                == restored_sha256):
                            return record  # complete: a replay rewrites nothing
                        if entry.get("status") == "owned":
                            if entry.get("proposal_id") != pid:
                                raise RuntimeError(
                                    "manifest entry conflicts with the "
                                    "rollback journal; failing closed")
                            owned_at = entry.get("at")
                            if not isinstance(owned_at, str) or not owned_at:
                                raise RuntimeError(
                                    "manifest promotion entry has no "
                                    "timestamp; refusing to reorder evidence")
                            if owned_at > stamp:
                                return record  # a LATER promotion stands
                            entry["status"] = "rolled-back"
                            entry["rolled_back_at"] = stamp
                            entry["restored_sha256"] = restored_sha256
                            _verify_base_bound(root_fd, base_fd, vault_root)
                            _write_manifest(base_fd, manifest, stamp)
                            return record
                        raise RuntimeError(
                            "manifest entry has an unrecognized status; "
                            "failing closed")
                    manifest["outputs"][relative_path] = {
                        "proposal_id": pid, "sha256": restored_sha256,
                        "status": "rolled-back", "rolled_back_at": stamp,
                        "restored_sha256": restored_sha256,
                    }
                    _verify_base_bound(root_fd, base_fd, vault_root)
                    _write_manifest(base_fd, manifest, stamp)
                    return record
                finally:
                    os.close(rollbacks_fd)
        finally:
            os.close(base_fd)
    finally:
        os.close(root_fd)
