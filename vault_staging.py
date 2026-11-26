"""Phase0 protected OUTSIDE-VAULT proposal staging primitive (repaired d6b6).

Smallest stdlib, flat, no-subprocess staging API. Stages EXACT proposed
bytes durably with immutable base evidence -- NOT promotion, NOT a live
writer, grants no permission. Staged before-bytes are a proposal snapshot,
never a verified pre-promotion backup. Promotion/ownership integration
remain later review gates.

Bounded documented limits: Markdown targets under 01-Notes, 04-Practice,
05-MOCs only; one bounded flock per stage root; manifest schema
phase0-staging-manifest/1; intent schema phase0-staging-intent/1.

Two clearly separated surfaces: stage_proposal and prepare_promotion NEVER
write a target (they only publish stage artifacts outside the vault), while
the explicit publish_new is the ONLY function that creates a vault file --
and only for an accepted proposal whose READY source and PREPARED backup
records both bind an ABSENT target, by an atomic no-overwrite link.  There
is no CLI, no driver flag, no default route, no ownership grant and no
promotion of an existing or protected target.

Boundary safety: BOTH roots and every stage ancestor are opened by literal
nofollow component walks from "/"; all vault/stage reads and writes are
dir_fd + O_NOFOLLOW|O_NONBLOCK with regular-file gates BEFORE any read (a
FIFO artifact or lock can never block); root/device identity binding uses
the STABLE directory dev/type/ino triple (mutable size/times would create
false conflicts), while target/base file identity remains the full
six-tuple. Descriptor ownership is centralized in one ExitStack so every
failure or success path closes all fds. All validation (including the
full pre-validation target snapshot/recheck) completes BEFORE the first
stage mutation.

Durability: immutable intent (proposal id, vault-root + stage-root stable
identities, path, base state/hash/identity, proposal hash/size) is bound
before other artifacts; manifest/intent are (re)loaded and revalidated
UNDER the lock, so concurrent same-ID calls perform verified replay --
never a fresh rebind, overwrite, or a lock-busy masquerade. Replay
REQUIRES both intent and manifest and compares every binding field; a
missing or conflicting intent is an explicit INCOMPLETE failure. Before
readiness the current vault root, target, stage root and proposal path are
re-walked and identity-checked -- a known conflict never publishes. Failure
messages carry path/type only; interrupted temp artifacts are never deleted.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import time

import vault_ownership as _vo

_ALLOWED_ROOTS = ("01-Notes", "04-Practice", "05-MOCs")
_MANIFEST_SCHEMA = "phase0-staging-manifest/1"
_INTENT_SCHEMA = "phase0-staging-intent/1"
_PROPOSAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LOCK_TIMEOUT_S = 10.0
_TARGET_STATES = ("protected", "new-proposal")
_BASE_STATES = ("present", "absent")


class StagingError(RuntimeError):
    """Fail-closed staging violation (messages: path/type only)."""


class UnsafePathError(StagingError):
    """Rejected path/root before any mutation or body read."""


class BaseConflictError(StagingError):
    """Current base differs from the recorded proposal base on replay."""


class IncompleteProposalError(StagingError):
    """Staged state missing/corrupt/unverifiable; fail-closed, evidence
    preserved."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dir_id(st: os.stat_result) -> tuple[int, int, int]:
    """STABLE directory identity: dev/type/ino only (dir size and times
    change on unrelated sibling writes and would cause false conflicts)."""
    return (st.st_dev, stat.S_IFMT(st.st_mode), st.st_ino)


def _is_str_hex64(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_within(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _component_open(path: str, label: str) -> tuple[int, tuple]:
    """Open a LITERAL absolute path by nofollow component walk from "/":
    any symlink ancestor is refused (swaps cannot redirect opens)."""
    if not isinstance(path, str) or not os.path.isabs(path):
        raise UnsafePathError(f"{label} must be an absolute path")
    segs = [s for s in path.rstrip("/").split("/") if s]
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for seg in segs:
            try:
                nxt = os.open(seg, os.O_RDONLY | os.O_DIRECTORY
                              | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise UnsafePathError(
                    f"{label} component refused (symlink/missing/not dir): "
                    f"{type(exc).__name__}") from exc
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd, _dir_id(os.fstat(fd))


def _validate_roots(vault_root: str,
                    stage_root: str) -> tuple[int, tuple, int, tuple]:
    """Literal nofollow opens of both roots; stage must be fully outside
    the vault. Returns (vault_fd, vault_dir_id, stage_fd, stage_dir_id)."""
    if not isinstance(stage_root, str) or not os.path.isabs(stage_root):
        raise UnsafePathError("stage_root must be an absolute path")
    v_fd, v_id = _component_open(vault_root, "vault_root")
    try:
        s_fd, s_id = _component_open(stage_root, "stage_root")
    except BaseException:
        os.close(v_fd)
        raise
    try:
        v_path = os.path.realpath(vault_root)  # literal == realpath here
        s_path = os.path.realpath(stage_root)
        if _is_within(s_path, v_path) or _is_within(v_path, s_path):
            raise UnsafePathError(
                "stage_root must be fully outside the vault (no "
                "alias/ancestry overlap)")
        if v_id == s_id:
            raise UnsafePathError("stage_root is the vault itself")
    except BaseException:
        os.close(v_fd)
        os.close(s_fd)
        raise
    return v_fd, v_id, s_fd, s_id


def _validate_relative_path(rel: str) -> list[str]:
    if not isinstance(rel, str) or not rel or os.path.isabs(rel) \
            or rel.startswith("\\") or ":" in rel:
        raise UnsafePathError("relative_path must be a relative literal path")
    parts = rel.split("/")
    for seg in parts:
        if seg in ("", ".", ".."):
            raise UnsafePathError(
                f"relative_path contains an unsafe segment: {seg!r}")
        if seg == ".git" or _vo.SECRET_DIR.search(seg):
            raise UnsafePathError(
                "relative_path contains an excluded/secret name: type "
                "excluded")
    if not parts[-1].endswith(".md"):
        raise UnsafePathError(
            "only Markdown targets are staged in this primitive")
    if parts[0] not in _ALLOWED_ROOTS:
        raise UnsafePathError(
            f"target root {parts[0]!r} is outside the allowed staging "
            f"roots {_ALLOWED_ROOTS}")
    return parts


def _validate_proposal_id(proposal_id: str) -> str:
    if not isinstance(proposal_id, str) \
            or not _PROPOSAL_ID_RE.match(proposal_id):
        raise StagingError(
            "proposal_id must match [A-Za-z0-9][A-Za-z0-9._-]{0,127}")
    return proposal_id


_MARKER_NAME = ".stage-root-marker.json"
_MARKER_SCHEMA = "phase0-stage-root-marker/1"


def _marker_dict(vault_id: tuple, stage_id: tuple, vault_path: str,
                 stage_path: str) -> dict:
    return {
        "schema": _MARKER_SCHEMA,
        "vault_root_id": list(vault_id),
        "stage_root_id": list(stage_id),
        "vault_root": vault_path,
        "stage_root": stage_path,
    }


def _validate_marker(marker: dict, vault_id: tuple, stage_id: tuple,
                     vault_path: str, stage_path: str) -> dict:
    """Full idempotent validation of an existing marker: never rewritten,
    never adopted from another root pair."""
    if not isinstance(marker, dict) or marker.get("schema") \
            != _MARKER_SCHEMA:
        raise StagingError("stage root marker schema unrecognized")
    _validate_root_id(marker.get("vault_root_id"), "marker vault")
    _validate_root_id(marker.get("stage_root_id"), "marker stage")
    if marker["vault_root_id"] != list(vault_id) \
            or marker["stage_root_id"] != list(stage_id):
        v_old, s_old = marker["vault_root_id"], marker["stage_root_id"]
        only_dev = (
            marker.get("vault_root") == vault_path
            and marker.get("stage_root") == stage_path
            and v_old[1:] == list(vault_id)[1:]
            and s_old[1:] == list(stage_id)[1:]
        )
        suffix = (
            " (only st_dev changed -- e.g. btrfs remount; seed a fresh area "
            "with --seed-from)" if only_dev else ""
        )
        raise StagingError(
            "stage root marker bound to different root identities" + suffix)
    if marker.get("vault_root") != vault_path \
            or marker.get("stage_root") != stage_path:
        raise StagingError(
            "stage root marker bound to different canonical paths")
    return marker


def initialize_stage(vault_root: str, stage_root: str) -> dict:
    """EXPLICIT one-time local initialization: binds a regular marker file
    inside the stage root ONLY (stable vault/stage dev/type/ino + canonical
    paths). Idempotent: an existing valid marker is validated without any
    rewrite; a fresh marker requires a COMPLETELY EMPTY stage root (an
    owned .staging.lock aside) -- existing artifacts are never adopted and
    a missing root on resume is never re-initialized implicitly. No
    outside-stage writes, no global registry, no ownership or promotion
    authority: the marker is a local binding snapshot, nothing more."""
    v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
    with contextlib.ExitStack() as stack:
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        vault_path = os.path.realpath(vault_root)
        stage_path = os.path.realpath(stage_root)
        existing = _read_file_in(s_fd, _MARKER_NAME)
        if existing is not None:
            try:
                marker = json.loads(existing)
            except ValueError as exc:
                raise StagingError(
                    f"stage root marker corrupt: "
                    f"{type(exc).__name__}") from exc
            return _validate_marker(marker, v_id, s_id, vault_path,
                                    stage_path)
        entries = os.listdir(s_fd)
        if any(name != ".staging.lock" for name in entries):
            raise StagingError(
                "stage root not empty; refusing to initialize over "
                "existing or unverifiable content")
        if ".staging.lock" in entries and not stat.S_ISREG(
                os.stat(".staging.lock", dir_fd=s_fd,
                        follow_symlinks=False).st_mode):
            raise UnsafePathError("initialization lock is not a regular file")
        marker = _marker_dict(v_id, s_id, vault_path, stage_path)
        fd = os.open(_MARKER_NAME,
                     os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                     0o444, dir_fd=s_fd)
        with os.fdopen(fd, "wb", closefd=True) as f:
            f.write(json.dumps(marker, indent=1).encode() + b"\n")
            f.flush()
            os.fsync(f.fileno())
        os.fsync(s_fd)
        return marker


def _require_marker(stage_fd: int, stage_id: tuple, stage_path: str,
                    vault_id: tuple, vault_path: str) -> dict:
    """Fail-closed marker gate for every stage call: missing, corrupt or
    mismatched markers never trigger implicit reinitialization."""
    data = _read_file_in(stage_fd, _MARKER_NAME)
    if data is None:
        raise StagingError(
            "stage root not initialized; refusing implicit reinit "
            "(explicit initialize_stage required)")
    try:
        marker = json.loads(data)
    except ValueError as exc:
        raise StagingError(
            f"stage root marker corrupt: {type(exc).__name__}") from exc
    return _validate_marker(marker, vault_id, stage_id, vault_path,
                            stage_path)


def _read_exact(fd: int) -> tuple[bytes, tuple]:
    """Exact bytes + stable FULL file identity; non-regular refused before
    any read (descriptor already O_NONBLOCK so a FIFO can never block)."""
    st_before = os.fstat(fd)
    if not stat.S_ISREG(st_before.st_mode):
        raise UnsafePathError(
            f"target is non-regular (type {stat.S_IFMT(st_before.st_mode):o})"
            ", refused before read")
    chunks = []
    while True:
        chunk = os.read(fd, 1 << 20)
        if not chunk:
            break
        chunks.append(chunk)
    st_after = os.fstat(fd)
    if _vo._identity(st_before) != _vo._identity(st_after):
        raise StagingError("target changed while snapshotting")
    return b"".join(chunks), _vo._identity(st_before)


def _snapshot_target(vault_fd: int, parts: list[str]
                     ) -> tuple[str, bytes | None, tuple | None]:
    """Descriptor-based nofollow snapshot below the HELD vault fd."""
    dir_fd = os.dup(vault_fd)
    try:
        for seg in parts[:-1]:
            if seg == ".git" or _vo.SECRET_DIR.search(seg):
                raise UnsafePathError("ancestor is an excluded name")
            try:
                nxt = os.open(seg, os.O_RDONLY | os.O_DIRECTORY
                              | os.O_NOFOLLOW | os.O_NONBLOCK,
                              dir_fd=dir_fd)
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    return "absent", None, None
                raise UnsafePathError(
                    f"ancestor refused: {type(exc).__name__}") from exc
            os.close(dir_fd)
            dir_fd = nxt
        name = parts[-1]
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=dir_fd)
        except FileNotFoundError:
            return "absent", None, None
        except OSError as exc:
            raise UnsafePathError(
                f"target refused: {type(exc).__name__}") from exc
        try:
            data, ident = _read_exact(fd)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    return "present", data, ident


def _recheck_target(vault_fd: int, vault_id: tuple, vault_path: str,
                    parts: list[str], state: str,
                    ident: tuple | None) -> None:
    """Held-fd re-traverse + independent literal-path re-walk."""
    if _dir_id(os.fstat(vault_fd)) != vault_id:
        raise BaseConflictError("vault root identity changed under the "
                                "held descriptor")
    state2, _, ident2 = _snapshot_target(vault_fd, parts)
    if state2 != state or (state == "present" and ident2 != ident):
        raise BaseConflictError(
            "target identity changed during staging recheck; nothing "
            "written")
    fresh_fd, fresh_id = _component_open(vault_path, "vault_root")
    try:
        if fresh_id != vault_id:
            raise BaseConflictError(
                "vault root swapped during staging recheck")
        state3, _, ident3 = _snapshot_target(fresh_fd, parts)
        if state3 != state or (state == "present" and ident3 != ident):
            raise BaseConflictError(
                "target drifted by final literal-path recheck; nothing "
                "written")
    finally:
        os.close(fresh_fd)


def _open_dir_in(parent_fd: int, name: str, must: bool) -> int | None:
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                       dir_fd=parent_fd)
    except FileNotFoundError:
        if must:
            raise UnsafePathError(
                "stage directory missing: type missing") from None
        return None
    except OSError as exc:
        raise UnsafePathError(
            f"stage path refused (symlink/not dir): "
            f"{type(exc).__name__}") from exc


def _path_exists_in(dir_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise UnsafePathError(
            f"stage path refused: {type(exc).__name__}") from exc


def _read_file_in(dir_fd: int, name: str) -> bytes | None:
    """O_NOFOLLOW|O_NONBLOCK open, then regular-file gate BEFORE read: a
    FIFO artifact can never block and is refused as non-regular."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise IncompleteProposalError(
            f"staged artifact refused: {type(exc).__name__}") from exc
    try:
        data, _ = _read_exact(fd)
    finally:
        os.close(fd)
    return data


def _atomic_write_in(dir_fd: int, name: str, data: bytes) -> None:
    """Unique temp via dir_fd + O_EXCL|O_NOFOLLOW, fsync, atomic rename,
    fsync dir. Interrupted temp artifacts are NEVER deleted."""
    tmp = f".tmp-{os.urandom(8).hex()}-{os.getpid()}"
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "wb", closefd=True) as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.rename(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        # leave the temp in place: evidence is never deleted to retry
        raise
    os.fsync(dir_fd)


def _parse_json_bytes(data: bytes, kind: str) -> dict:
    """Parse ONE already-read artifact: the bytes that are hashed are the
    bytes that are validated (no separate re-read)."""
    try:
        obj = json.loads(data)
    except ValueError as exc:
        raise IncompleteProposalError(
            f"{kind} corrupt: {type(exc).__name__}") from exc
    if not isinstance(obj, dict):
        raise IncompleteProposalError(f"{kind} is not an object")
    return obj


def _load_json_in(dir_fd: int, name: str, kind: str) -> dict:
    data = _read_file_in(dir_fd, name)
    if data is None:
        raise IncompleteProposalError(f"{kind} missing")
    return _parse_json_bytes(data, kind)


def _validate_base_block(base: object, where: str) -> None:
    if not isinstance(base, dict) or base.get("state") not in _BASE_STATES:
        raise IncompleteProposalError(
            f"{where}: base state malformed (must be present|absent)")
    if base["state"] == "absent":
        if set(base) - {"state"}:
            raise IncompleteProposalError(
                f"{where}: absent base carries unexpected fields")
        return
    if not _is_str_hex64(base.get("sha256")):
        raise IncompleteProposalError(f"{where}: base sha256 malformed")
    if not _is_strict_int(base.get("size")) or base["size"] < 0:
        raise IncompleteProposalError(f"{where}: base size malformed")
    ident = base.get("identity")
    if not isinstance(ident, list) or len(ident) != 6 \
            or not all(_is_strict_int(v) for v in ident):
        raise IncompleteProposalError(f"{where}: base identity malformed")


def _validate_root_id(root_id: object, where: str) -> None:
    if not isinstance(root_id, list) or len(root_id) != 3 \
            or not all(_is_strict_int(v) for v in root_id):
        raise IncompleteProposalError(
            f"{where}: directory root identity malformed (dev/type/ino)")


def _validate_manifest(manifest: dict, pid: str) -> None:
    if manifest.get("schema") != _MANIFEST_SCHEMA:
        raise IncompleteProposalError("manifest schema unrecognized")
    if manifest.get("proposal_id") != pid:
        raise StagingError("proposal id binding mismatch")
    _validate_root_id(manifest.get("vault_root_id"), "manifest")
    _validate_root_id(manifest.get("stage_root_id"), "manifest")
    if not isinstance(manifest.get("stage_root"), str) \
            or not os.path.isabs(manifest["stage_root"]):
        raise IncompleteProposalError("manifest stage_root malformed")
    if not isinstance(manifest.get("relative_path"), str):
        raise IncompleteProposalError("manifest relative_path malformed")
    _validate_base_block(manifest.get("base"), "manifest")
    proposal = manifest.get("proposal")
    if not isinstance(proposal, dict) \
            or not _is_str_hex64(proposal.get("sha256")) \
            or not _is_strict_int(proposal.get("size")) \
            or proposal["size"] < 0:
        raise IncompleteProposalError("manifest proposal fields malformed")
    if manifest.get("target_state") not in _TARGET_STATES:
        raise IncompleteProposalError("manifest target_state malformed")
    expected = ("protected" if manifest["base"]["state"] == "present"
                else "new-proposal")
    if manifest["target_state"] != expected:
        raise IncompleteProposalError(
            "manifest target_state inconsistent with base state")


def _validate_intent(intent: dict) -> None:
    if intent.get("schema") != _INTENT_SCHEMA:
        raise IncompleteProposalError("intent schema unrecognized")
    if not isinstance(intent.get("proposal_id"), str):
        raise IncompleteProposalError("intent proposal_id malformed")
    _validate_root_id(intent.get("vault_root_id"), "intent")
    _validate_root_id(intent.get("stage_root_id"), "intent")
    if not isinstance(intent.get("stage_root"), str) \
            or not os.path.isabs(intent["stage_root"]):
        raise IncompleteProposalError("intent stage_root malformed")
    if not isinstance(intent.get("relative_path"), str):
        raise IncompleteProposalError("intent relative_path malformed")
    _validate_base_block(intent.get("base"), "intent")
    proposal = intent.get("proposal")
    if not isinstance(proposal, dict) \
            or not _is_str_hex64(proposal.get("sha256")) \
            or not _is_strict_int(proposal.get("size")) \
            or proposal["size"] < 0:
        raise IncompleteProposalError("intent proposal fields malformed")


def _rewalk_stage(stage_path: str, stage_id: tuple, pid: str,
                  stage_fd: int, pid_fd: int) -> None:
    """Re-walk the CURRENT stage root, proposals dir and proposal dir by
    literal nofollow name and compare identities BOTH against the binding
    and against the ACTUALLY HELD descriptors -- a renamed pid dir with an
    empty same-name replacement can never keep receiving writes or
    readiness."""
    fd, cur_id = _component_open(stage_path, "stage_root")
    try:
        if cur_id != stage_id or cur_id != _dir_id(os.fstat(stage_fd)):
            raise StagingError(
                "stage root replaced/renamed since staging; refusing")
        opened = _open_dir_in(fd, "proposals", must=True)
        assert opened is not None
        try:
            opened_pid = _open_dir_in(opened, pid, must=True)
            assert opened_pid is not None
            try:
                if _dir_id(os.fstat(opened_pid)) \
                        != _dir_id(os.fstat(pid_fd)):
                    raise StagingError(
                        "current proposal directory differs from the held "
                        "proposal directory; refusing")
            finally:
                os.close(opened_pid)
        finally:
            os.close(opened)
    finally:
        os.close(fd)


def _validate_expected_base(expected: object) -> None:
    """Strict shape check for the caller-supplied expected_base
    precondition (trusted caller contract, never read from disk)."""
    if not isinstance(expected, dict):
        raise StagingError("expected_base must be a mapping")
    if expected.get("state") not in _BASE_STATES:
        raise StagingError("expected_base state must be present|absent")
    if expected["state"] == "absent":
        if set(expected) - {"state"}:
            raise StagingError(
                "expected_base absent carries unexpected fields")
        return
    if not _is_str_hex64(expected.get("sha256")):
        raise StagingError("expected_base sha256 malformed")
    if not _is_strict_int(expected.get("size")) or expected["size"] < 0:
        raise StagingError("expected_base size malformed")
    ident = expected.get("identity")
    if not isinstance(ident, list) or len(ident) != 6 \
            or not all(_is_strict_int(v) for v in ident):
        raise StagingError("expected_base identity malformed")


def stage_proposal(vault_root: str, stage_root: str, relative_path: str,
                   proposed_bytes: bytes, proposal_id: str,
                   expected_base: dict | None = None) -> dict:
    """Stage exact proposed_bytes for one protected vault Markdown target
    under stage_root with immutable intent + base evidence. Idempotent for
    identical binding (requires intent AND manifest, every field compared);
    missing/conflicting intent, changed binding, root/stage replacement,
    base drift or corrupt artifacts fail closed with evidence preserved.
    Returns the published manifest dict exactly once."""
    with contextlib.ExitStack() as stack:
        v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        # ALL remaining validation inside the stack: no descriptor can leak
        parts = _validate_relative_path(relative_path)
        pid = _validate_proposal_id(proposal_id)
        if not isinstance(proposed_bytes, (bytes, bytearray)):
            raise TypeError("proposed_bytes must be bytes")
        proposed = bytes(proposed_bytes)

        # EVERY stage call requires a valid bound root marker BEFORE any
        # mutation; a missing marker is never auto-initialized (explicit
        # initialize_stage only, so a replaced/empty root can never be
        # silently adopted on resume)
        _require_marker(s_fd, s_id, stage_root, v_id, vault_root)

        # pre-validation snapshot + recheck BEFORE the first mutation
        state, before, ident = _snapshot_target(v_fd, parts)
        _recheck_target(v_fd, v_id, vault_root, parts, state, ident)
        if expected_base is not None:
            # caller-supplied base precondition: a candidate whose metadata
            # was derived from one base can never be silently bound to a
            # changed base -- compared against the ACTUAL raw snapshot
            # before any lock/stage mutation or artifact write
            _validate_expected_base(expected_base)
            if expected_base["state"] != state:
                raise BaseConflictError(
                    "expected base presence differs from the actual "
                    "target snapshot")
            if state == "present":
                assert before is not None and ident is not None
                if _sha(before) != expected_base["sha256"] \
                        or len(before) != expected_base["size"] \
                        or list(ident) != expected_base["identity"]:
                    raise BaseConflictError(
                        "base changed since the caller read it; refusing "
                        "to stage against a different base")

        # ---- first stage mutation: open + acquire the bounded lock ----
        try:
            lock_fd = os.open(".staging.lock",
                              os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                              | os.O_NONBLOCK,
                              0o600, dir_fd=s_fd)
        except OSError as exc:
            # typed contract, errno evidence preserved in the chain
            raise UnsafePathError(
                f"stage lock refused: {type(exc).__name__}") from exc
        stack.callback(os.close, lock_fd)
        if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
            raise UnsafePathError(
                "stage lock is not a regular file: type refused")
        deadline = time.monotonic() + _LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise StagingError(
                        "stage root lock busy; concurrent staging "
                        "refused") from None
                time.sleep(0.05)
        try:
            # everything below re-reads state UNDER the lock; readiness is
            # granted ONLY on the full pre-publication recheck, so no
            # known conflict can raise after a manifest exists
            result = _stage_locked(stack, v_fd, v_id, vault_root, s_fd,
                                   s_id, stage_root, parts, proposed,
                                   pid, state, before, ident)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        return result


def _stage_locked(stack: contextlib.ExitStack, vault_fd: int,
                  vault_id: tuple, vault_path: str, stage_fd: int,
                  stage_id: tuple, stage_path: str, parts: list[str],
                  proposed: bytes, pid: str, state: str,
                  before: bytes | None, ident: tuple | None) -> dict:
    """All structure loading/publication happens UNDER the lock, from
    freshly opened descriptors (stale pre-lock reads are impossible)."""
    rel = "/".join(parts)
    proposal_sha, proposal_size = _sha(proposed), len(proposed)
    if state == "present":
        if before is None or ident is None:
            raise StagingError("present base missing bytes/identity")
        base_block: dict = {"state": "present", "sha256": _sha(before),
                            "size": len(before), "identity": list(ident)}
    else:
        base_block = {"state": "absent"}

    proposals_fd = _open_dir_in(stage_fd, "proposals", must=False)
    if proposals_fd is not None:
        stack.callback(os.close, proposals_fd)
    opened_pid, intent, manifest = _load_structures(proposals_fd, pid)
    pid_fd: int | None = opened_pid
    if pid_fd is not None:
        stack.callback(os.close, pid_fd)
    # dispatch with freshly loaded, validated structures
    if manifest is not None or intent is not None:
        if pid_fd is None:
            raise IncompleteProposalError(
                "staged structures without proposal dir; incomplete")
        if manifest is not None:
            _validate_manifest(manifest, pid)
            if intent is None:
                # readiness requires its binding intent: never accept an
                # orphaned manifest
                raise IncompleteProposalError(
                    "manifest present without binding intent; incomplete")
            _validate_intent(intent)
            result = _replay_verified(pid_fd, intent, manifest, parts,
                                      pid, rel, proposal_sha,
                                      proposal_size, base_block, vault_id,
                                      stage_id, stage_path, stage_fd)
        else:
            if intent is None:
                raise IncompleteProposalError(
                    "manifest branch without intent; incomplete")
            _validate_intent(intent)
            result = _recover_gated(vault_fd, vault_path, stage_fd,
                                    stage_path, pid_fd, intent, parts,
                                    pid, rel, proposal_sha,
                                    proposal_size, state, before, ident,
                                    base_block, vault_id, stage_id,
                                    proposed)
    else:
        result = _fresh_stage(stack, vault_fd, vault_path, stage_fd,
                              proposals_fd, parts, pid, rel, proposed,
                              proposal_sha, proposal_size, base_block,
                              vault_id, stage_id, stage_path, state,
                              before, ident)
    return result


def _load_structures(proposals_fd: int | None, pid: str
                     ) -> tuple[int | None, dict | None, dict | None]:
    """Deterministic under-lock load of the proposal structures from fresh
    descriptors; the returned pid_fd is owned by the caller."""
    if proposals_fd is None:
        return None, None, None
    pid_fd = _open_dir_in(proposals_fd, pid, must=False)
    if pid_fd is None:
        return None, None, None
    try:
        manifest = (_load_json_in(pid_fd, "manifest.json", "manifest")
                    if _path_exists_in(pid_fd, "manifest.json") else None)
        intent = (_load_json_in(pid_fd, "intent.json", "intent")
                  if _path_exists_in(pid_fd, "intent.json") else None)
        return pid_fd, intent, manifest
    except BaseException:
        os.close(pid_fd)
        raise


def _bind_intent(pid: str, rel: str, proposal_sha: str, proposal_size: int,
                 base_block: dict, vault_id: tuple, stage_id: tuple,
                 stage_path: str) -> dict:
    return {
        "schema": _INTENT_SCHEMA,
        "proposal_id": pid,
        "vault_root_id": list(vault_id),
        "stage_root_id": list(stage_id),
        "stage_root": stage_path,
        "relative_path": rel,
        "base": base_block,
        "proposal": {"sha256": proposal_sha, "size": proposal_size},
    }


def _fresh_stage(stack: contextlib.ExitStack, vault_fd: int,
                 vault_path: str, stage_fd: int, proposals_fd: int | None,
                 parts: list[str], pid: str, rel: str, proposed: bytes,
                 proposal_sha: str, proposal_size: int, base_block: dict,
                 vault_id: tuple, stage_id: tuple, stage_path: str,
                 state: str, before: bytes | None,
                 ident: tuple | None) -> dict:
    """No intent under the lock: a stray pre-intent artifact is an
    unverifiable interrupted state (fail-closed INCOMPLETE); otherwise bind
    the immutable intent BEFORE any other artifact."""
    if proposals_fd is not None:
        pid_fd = _open_dir_in(proposals_fd, pid, must=False)
        if pid_fd is not None:
            stack.callback(os.close, pid_fd)
        if pid_fd is not None and not os.listdir(pid_fd):
            # an existing EMPTY proposal directory is unverifiable prior
            # state (first staging never creates one): never rebind
            raise IncompleteProposalError(
                "existing empty proposal directory; unverifiable "
                "interrupted state, evidence preserved")
    else:
        try:
            os.mkdir("proposals", dir_fd=stage_fd)
            os.fsync(stage_fd)
        except OSError as exc:
            raise StagingError(
                f"cannot create proposals dir: "
                f"{type(exc).__name__}") from exc
        opened = _open_dir_in(stage_fd, "proposals", must=True)
        assert opened is not None
        stack.callback(os.close, opened)
        proposals_fd = opened
        pid_fd = _open_dir_in(proposals_fd, pid, must=False)
        if pid_fd is not None:
            stack.callback(os.close, pid_fd)
    if pid_fd is None:
        assert proposals_fd is not None  # created above when absent
        os.mkdir(pid, dir_fd=proposals_fd)
        os.fsync(proposals_fd)
        opened_pid = _open_dir_in(proposals_fd, pid, must=True)
        assert opened_pid is not None
        pid_fd = opened_pid
        stack.callback(os.close, pid_fd)
    for name in ("proposal.md", "base.md", "base.absent.json",
                 "manifest.json"):
        if _path_exists_in(pid_fd, name):
            raise IncompleteProposalError(
                f"pre-intent artifact {name!r} present; unverifiable "
                f"interrupted state, evidence preserved, refusing to "
                f"bind")
    intent = _bind_intent(pid, rel, proposal_sha, proposal_size,
                          base_block, vault_id, stage_id, stage_path)
    _atomic_write_in(pid_fd, "intent.json",
                     json.dumps(intent, indent=1).encode() + b"\n")
    return _publish_verified(vault_fd, vault_path, stage_fd,
                                 stage_path, pid_fd, parts, pid, intent,
                                 proposed, state, before, ident)


def _publish_verified(vault_fd: int, vault_path: str, stage_fd: int,
                      stage_path: str, pid_fd: int, parts: list[str],
                      pid: str, intent: dict, proposed: bytes,
                      state: str, before: bytes | None,
                      ident: tuple | None) -> dict:
    """Write/reuse verified artifacts, re-check current vault root, target,
    stage root and proposal path, and ONLY THEN publish the manifest
    exactly once. A known conflict never becomes readiness."""
    proposal_sha = intent["proposal"]["sha256"]
    proposal_size = intent["proposal"]["size"]
    staged_proposal = _read_file_in(pid_fd, "proposal.md")
    if staged_proposal is None:
        _atomic_write_in(pid_fd, "proposal.md", proposed)
        staged_proposal = proposed
    if _sha(staged_proposal) != proposal_sha \
            or len(staged_proposal) != proposal_size:
        raise IncompleteProposalError(
            "staged proposal bytes mismatch intent; evidence preserved")
    if intent["base"]["state"] == "present":
        if before is None or ident is None:
            raise StagingError("present base missing bytes/identity")
        staged_base = _read_file_in(pid_fd, "base.md")
        if staged_base is None:
            _atomic_write_in(pid_fd, "base.md", before)
            staged_base = before
        if _sha(staged_base) != intent["base"]["sha256"] \
                or len(staged_base) != intent["base"]["size"]:
            raise IncompleteProposalError(
                "staged base bytes mismatch intent; evidence preserved")
    else:
        marker = _read_file_in(pid_fd, "base.absent.json")
        if marker is None:
            _atomic_write_in(pid_fd, "base.absent.json", b"{}\n")
        elif marker.strip() != b"{}":
            raise IncompleteProposalError("absent marker malformed")
    # PRE-READINESS consistency for BOTH base states: fresh literal
    # vault-root + target recheck and current stage/proposal paths must
    # all verify before the manifest exists -- no readiness on a known
    # conflict (an absent target appearing now is a conflict raised
    # BEFORE publication, never after)
    if _dir_id(os.fstat(vault_fd)) != tuple(intent["vault_root_id"]):
        raise BaseConflictError(
            "vault root replaced since staging (pre-readiness)")
    expected_state = intent["base"]["state"]
    fresh_fd, fresh_id = _component_open(vault_path, "vault_root")
    try:
        if fresh_id != tuple(intent["vault_root_id"]):
            raise BaseConflictError(
                "vault root swapped before readiness (literal recheck)")
        state3, _, ident3 = _snapshot_target(fresh_fd, parts)
        if state3 != expected_state:
            raise BaseConflictError(
                "base presence changed before readiness; manifest not "
                "published")
        if expected_state == "present" and ident3 != ident:
            raise BaseConflictError(
                "base drifted before readiness; manifest not published")
    finally:
        os.close(fresh_fd)
    _rewalk_stage(stage_path, tuple(intent["stage_root_id"]), pid,
                  stage_fd, pid_fd)
    manifest = {
        "schema": _MANIFEST_SCHEMA,
        "proposal_id": pid,
        "vault_root_id": intent["vault_root_id"],
        "stage_root_id": intent["stage_root_id"],
        "stage_root": intent["stage_root"],
        "relative_path": intent["relative_path"],
        "base": intent["base"],
        "proposal": intent["proposal"],
        "target_state": ("protected"
                         if intent["base"]["state"] == "present"
                         else "new-proposal"),
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": ("staged proposal only; no promotion, no ownership granted, "
                 "before-bytes are a snapshot not a verified backup"),
    }
    if _path_exists_in(pid_fd, "manifest.json"):
        raise StagingError(
            "manifest already published; refusing double publication")
    _atomic_write_in(pid_fd, "manifest.json",
                     json.dumps(manifest, indent=1).encode() + b"\n")
    return manifest


def _replay_verified(pid_fd: int, intent: dict, manifest: dict,
                     parts: list[str], pid: str, rel: str,
                     proposal_sha: str, proposal_size: int,
                     base_block: dict, vault_id: tuple, stage_id: tuple,
                     stage_path: str, stage_fd: int) -> dict:
    """Verified replay: intent AND manifest required, every binding field
    compared (root identities, path, proposal, base, states); artifacts
    re-verified; nothing rewritten."""
    # intent <-> manifest agreement on every binding field
    for field in ("vault_root_id", "stage_root_id", "stage_root",
                  "relative_path", "base", "proposal", "proposal_id"):
        if intent.get(field) != manifest.get(field):
            raise IncompleteProposalError(
                f"intent/manifest binding mismatch: {field}")
    # manifest <-> request agreement
    if list(manifest["vault_root_id"]) != list(vault_id):
        raise BaseConflictError(
            "vault root replaced since staging (identity mismatch)")
    if list(manifest["stage_root_id"]) != list(stage_id):
        raise StagingError(
            "stage root replaced/renamed since staging (identity mismatch)")
    if manifest["stage_root"] != stage_path:
        raise StagingError(
            "stage root renamed since staging (canonical path mismatch)")
    if manifest.get("relative_path") != rel:
        raise StagingError("relative path binding mismatch")
    if manifest["proposal"]["sha256"] != proposal_sha \
            or manifest["proposal"]["size"] != proposal_size:
        raise StagingError("proposed content differs for this proposal id")
    if manifest["base"] != base_block:
        raise BaseConflictError("current base differs from recorded base")
    # artifacts re-verified
    staged = _read_file_in(pid_fd, "proposal.md")
    if staged is None:
        raise IncompleteProposalError("staged proposal.md missing")
    if _sha(staged) != manifest["proposal"]["sha256"] \
            or len(staged) != manifest["proposal"]["size"]:
        raise IncompleteProposalError("staged proposal bytes corrupt")
    if manifest["base"]["state"] == "present":
        base_data = _read_file_in(pid_fd, "base.md")
        if base_data is None:
            raise IncompleteProposalError("staged base.md missing")
        if _sha(base_data) != manifest["base"]["sha256"] \
                or len(base_data) != manifest["base"]["size"]:
            raise IncompleteProposalError("staged base bytes corrupt")
    else:
        marker = _read_file_in(pid_fd, "base.absent.json")
        if marker is None:
            raise IncompleteProposalError("absent marker missing")
        if marker.strip() != b"{}":
            raise IncompleteProposalError("absent marker malformed")
    # the CURRENT stage root/proposals/pid paths must still match the
    # HELD descriptors before a verified replay returns readiness
    _rewalk_stage(stage_path, stage_id, pid, stage_fd, pid_fd)
    return manifest


def _recover_gated(vault_fd: int, vault_path: str, stage_fd: int,
                   stage_path: str, pid_fd: int, intent: dict,
                   parts: list[str], pid: str,
                   rel: str, proposal_sha: str, proposal_size: int,
                   state: str, before: bytes | None, ident: tuple | None,
                   base_block: dict, vault_id: tuple, stage_id: tuple,
                   proposed: bytes) -> dict:
    """Interrupted post-intent staging: recover ONLY with a fully verified
    matching intent and unchanged current base; anything else is an
    explicit INCOMPLETE/conflict failure (never a blind resubmit)."""
    if intent.get("proposal_id") != pid:
        raise IncompleteProposalError("intent proposal_id mismatch")
    if list(intent["vault_root_id"]) != list(vault_id):
        raise IncompleteProposalError("intent vault root identity mismatch")
    if list(intent["stage_root_id"]) != list(stage_id):
        raise IncompleteProposalError("intent stage root identity mismatch")
    if intent["stage_root"] != stage_path:
        raise IncompleteProposalError(
            "intent stage root renamed (canonical path mismatch)")
    if intent.get("relative_path") != rel:
        raise IncompleteProposalError("intent relative_path mismatch")
    if intent["proposal"]["sha256"] != proposal_sha \
            or intent["proposal"]["size"] != proposal_size:
        raise IncompleteProposalError(
            "intent proposal binding differs from request")
    if intent["base"] != base_block:
        if intent["base"]["state"] != state:
            raise BaseConflictError(
                "base presence changed since interrupted staging")
        raise BaseConflictError(
            "base drifted since interrupted staging; recovery refused")
    return _publish_verified(vault_fd, vault_path, stage_fd, stage_path,
                             pid_fd, parts, pid, intent, proposed, state,
                             before, ident)


_PREPARATION_INTENT_SCHEMA = "phase0-preparation-intent/1"
_PREPARATION_MANIFEST_SCHEMA = "phase0-preparation-manifest/1"
_PREPARATION_STATE = "prepared-backup"


def _preparation_intent(pid: str, rel: str, vault_id: tuple, stage_id: tuple,
                        stage_path: str, source: dict, proposal: dict,
                        base: dict) -> dict:
    """The immutable binding of one preparation: the source proposal's
    intent/manifest identities, the proposal content and the fresh
    current base of the target."""
    return {
        "schema": _PREPARATION_INTENT_SCHEMA,
        "state": _PREPARATION_STATE,
        "proposal_id": pid,
        "vault_root_id": list(vault_id),
        "stage_root_id": list(stage_id),
        "stage_root": stage_path,
        "relative_path": rel,
        "source": source,
        "proposal": proposal,
        "base": base,
    }


def _rewalk_preparation(stage_path: str, stage_id: tuple, prep_fd: int,
                        pid: str, prep_pid_fd: int) -> None:
    """Re-walk the CURRENT preparation directory by literal nofollow path
    and compare it with the HELD descriptor (a replaced or renamed
    preparation directory can never keep receiving writes)."""
    fd, _current_id = _component_open(stage_path, "stage_root")
    try:
        if _dir_id(os.fstat(fd)) != stage_id:
            raise StagingError(
                "stage root replaced/renamed since preparation; refusing")
        opened = _open_dir_in(fd, "preparations", must=True)
        assert opened is not None
        try:
            # the PARENT is compared BEFORE the child is opened: a
            # mismatched parent never leaves an open child descriptor
            if _dir_id(os.fstat(opened)) != _dir_id(os.fstat(prep_fd)):
                raise StagingError(
                    "current preparations directory differs from the "
                    "held one; refusing")
            opened_pid = _open_dir_in(opened, pid, must=True)
            assert opened_pid is not None
            try:
                if _dir_id(os.fstat(opened_pid)) \
                        != _dir_id(os.fstat(prep_pid_fd)):
                    raise StagingError(
                        "current preparation directory differs from the "
                        "held preparation directory; refusing")
            finally:
                os.close(opened_pid)
        finally:
            os.close(opened)
    finally:
        os.close(fd)


def _verify_preparation_backup(prep_pid_fd: int, base: dict) -> None:
    """A PUBLISHED preparation must already carry its backup artifact: a
    missing or invalid backup fails closed and is never re-created."""
    if base["state"] == "present":
        backup = _read_file_in(prep_pid_fd, "backup.md")
        if backup is None:
            raise IncompleteProposalError(
                "published preparation is missing backup.md; evidence "
                "preserved")
        if _sha(backup) != base["sha256"] or len(backup) != base["size"]:
            raise IncompleteProposalError(
                "preparation backup bytes mismatch; evidence preserved")
    else:
        marker = _read_file_in(prep_pid_fd, "backup.absent.json")
        if marker is None:
            raise IncompleteProposalError(
                "published preparation is missing backup.absent.json; "
                "evidence preserved")
        if marker.strip() != b"{}":
            raise IncompleteProposalError(
                "preparation absent marker malformed")


def _final_readiness(v_fd: int, v_id: tuple, vault_path: str, s_fd: int,
                     s_id: tuple, stage_path: str, pid: str,
                     parts: list[str], prep_fd: int, prep_pid_fd: int,
                     pid_fd: int, intent: dict, manifest: dict,
                     expected_intent: dict, fresh_base: dict,
                     ident: tuple | None, before: bytes | None) -> None:
    """The FINAL readiness gate, run AFTER every write: the source
    proposal artifacts, the preparation artifacts, the CURRENT target and
    the root paths are all re-verified before a manifest is published."""
    _require_marker(s_fd, s_id, stage_path, v_id, vault_path)
    # Reverify the actual current source records, rather than the earlier
    # parsed objects alone, after backup writes and before readiness.
    for name, field in (("intent.json", "intent_sha256"),
                        ("manifest.json", "manifest_sha256")):
        data = _read_file_in(pid_fd, name)
        if data is None or _sha(data) != expected_intent["source"][field]:
            raise IncompleteProposalError(
                f"source {name} changed before preparation readiness")
    _replay_verified(pid_fd, intent, manifest, parts, pid,
                     manifest["relative_path"], manifest["proposal"]["sha256"],
                     manifest["proposal"]["size"], manifest["base"],
                     v_id, s_id, stage_path, s_fd)
    stored_intent = _load_json_in(prep_pid_fd, "intent.json",
                                  "preparation intent")
    if stored_intent != expected_intent:
        raise IncompleteProposalError(
            "preparation intent binding mismatch; evidence preserved")
    _verify_preparation_backup(prep_pid_fd, fresh_base)
    if _dir_id(os.fstat(v_fd)) != v_id:
        raise BaseConflictError("vault root replaced since preparation")
    fresh_fd, fresh_id = _component_open(vault_path, "vault_root")
    try:
        if fresh_id != v_id:
            raise BaseConflictError(
                "vault root swapped before readiness (literal recheck)")
        state3, data3, ident3 = _snapshot_target(fresh_fd, parts)
        if state3 != fresh_base["state"]:
            raise BaseConflictError(
                "target presence changed before readiness; preparation "
                "manifest not published")
        if fresh_base["state"] == "present":
            if ident3 != ident:
                raise BaseConflictError(
                    "target drifted before readiness; preparation manifest "
                    "not published")
            assert data3 is not None
            if _sha(data3) != fresh_base["sha256"]:
                raise BaseConflictError(
                    "target content changed before readiness; preparation "
                    "manifest not published")
    finally:
        os.close(fresh_fd)
    _rewalk_stage(stage_path, s_id, pid, s_fd, pid_fd)
    _rewalk_preparation(stage_path, s_id, prep_fd, pid, prep_pid_fd)


def _verify_preparation_manifest(published: dict,
                                 expected_fields: dict) -> dict:
    """Verified replay of a published preparation manifest: every bound
    field must still match the CURRENT bindings."""
    for field, value in expected_fields.items():
        if published.get(field) != value:
            raise IncompleteProposalError(
                f"preparation manifest binding mismatch: {field}")
    return published


def _prepare_locked(stack: contextlib.ExitStack, v_fd: int, v_id: tuple,
                    vault_path: str, s_fd: int, s_id: tuple,
                    stage_path: str, pid: str, rel: str,
                    parts: list[str]) -> dict:
    """Under the bounded cooperating lock: reload the source proposal from
    fresh descriptors, verify it, capture and verify the CURRENT target
    and publish the preparation artifacts.  The target and the staged
    artifacts are never mutated."""
    proposals_fd = _open_dir_in(s_fd, "proposals", must=True)
    assert proposals_fd is not None
    stack.callback(os.close, proposals_fd)
    pid_fd = _open_dir_in(proposals_fd, pid, must=True)
    assert pid_fd is not None
    stack.callback(os.close, pid_fd)

    # ONE read of the source artifacts: the hashed bytes ARE the validated
    # bytes (no unrelated re-read, no second hash of other content)
    source_intent_bytes = _read_file_in(pid_fd, "intent.json")
    source_manifest_bytes = _read_file_in(pid_fd, "manifest.json")
    if source_intent_bytes is None or source_manifest_bytes is None:
        raise IncompleteProposalError("staged source artifacts missing")
    intent = _parse_json_bytes(source_intent_bytes, "proposal intent")
    manifest = _parse_json_bytes(source_manifest_bytes, "proposal manifest")
    _validate_intent(intent)
    _validate_manifest(manifest, pid)
    if manifest.get("relative_path") != rel:
        raise StagingError("relative path binding mismatch")
    _replay_verified(pid_fd, intent, manifest, parts, pid, rel,
                     manifest["proposal"]["sha256"],
                     manifest["proposal"]["size"], manifest["base"],
                     v_id, s_id, stage_path, s_fd)
    source = {"intent_sha256": _sha(source_intent_bytes),
              "manifest_sha256": _sha(source_manifest_bytes)}

    # the CURRENT target, captured fresh under the held vault fd and
    # compared with the staged base: a target that changed since staging
    # is a conflict, never a silently rebound backup
    state, before, ident = _snapshot_target(v_fd, parts)
    _recheck_target(v_fd, v_id, vault_path, parts, state, ident)
    staged_base = manifest["base"]
    if state != staged_base["state"]:
        raise BaseConflictError(
            "current target presence differs from the staged base; "
            "nothing prepared")
    if state == "present":
        assert before is not None and ident is not None
        if _sha(before) != staged_base["sha256"] \
                or len(before) != staged_base["size"] \
                or list(ident) != staged_base["identity"]:
            raise BaseConflictError(
                "current target differs from the staged base; nothing "
                "prepared")
        fresh_base = {"state": "present", "sha256": _sha(before),
                      "size": len(before), "identity": list(ident)}
    else:
        fresh_base = {"state": "absent"}

    expected_intent = _preparation_intent(
        pid, rel, v_id, s_id, stage_path, source, manifest["proposal"],
        fresh_base)
    expected_fields = {
        "schema": _PREPARATION_MANIFEST_SCHEMA,
        "state": _PREPARATION_STATE,
        "proposal_id": pid,
        "vault_root_id": list(v_id),
        "stage_root_id": list(s_id),
        "stage_root": stage_path,
        "relative_path": rel,
        "source": source,
        "proposal": manifest["proposal"],
        "base": fresh_base,
        "backup": ({"state": "present", "sha256": fresh_base["sha256"],
                    "size": fresh_base["size"]}
                   if fresh_base["state"] == "present"
                   else {"state": "absent"}),
    }

    prep_fd = _open_dir_in(s_fd, "preparations", must=False)
    if prep_fd is None:
        try:
            os.mkdir("preparations", dir_fd=s_fd)
            os.fsync(s_fd)
        except OSError as exc:
            raise StagingError(
                f"cannot create preparations dir: "
                f"{type(exc).__name__}") from exc
        prep_fd = _open_dir_in(s_fd, "preparations", must=True)
        assert prep_fd is not None
    stack.callback(os.close, prep_fd)
    prep_pid_fd = _open_dir_in(prep_fd, pid, must=False)
    if prep_pid_fd is not None:
        # registered BEFORE any validation that can raise: a failing path
        # must never leak a descriptor
        stack.callback(os.close, prep_pid_fd)
    if prep_pid_fd is None:
        try:
            os.mkdir(pid, dir_fd=prep_fd)
            os.fsync(prep_fd)
        except FileExistsError:
            pass
        except OSError as exc:
            raise StagingError(
                f"cannot create preparation dir: "
                f"{type(exc).__name__}") from exc
        prep_pid_fd = _open_dir_in(prep_fd, pid, must=True)
        assert prep_pid_fd is not None
        stack.callback(os.close, prep_pid_fd)
    else:
        # an EXISTING preparation directory is adopted only when it
        # carries a verifiable intent; an empty one is an unverifiable
        # interrupted state: evidence is retained, never silently re-bound
        if not os.listdir(prep_pid_fd):
            raise IncompleteProposalError(
                "existing empty preparation directory; unverifiable "
                "interrupted state, evidence preserved")

    if _path_exists_in(prep_pid_fd, "manifest.json"):
        # PUBLISHED EVIDENCE IS NEVER REPAIRED: every artifact must
        # already be present and valid, otherwise the readiness fails
        # closed and the evidence is retained
        stored_intent = _load_json_in(prep_pid_fd, "intent.json",
                                      "preparation intent")
        if stored_intent != expected_intent:
            raise IncompleteProposalError(
                "preparation intent binding mismatch; evidence preserved")
        _verify_preparation_backup(prep_pid_fd, fresh_base)
        published = _load_json_in(prep_pid_fd, "manifest.json",
                                  "preparation manifest")
        result = _verify_preparation_manifest(published, expected_fields)
        _final_readiness(v_fd, v_id, vault_path, s_fd, s_id, stage_path,
                         pid, parts, prep_fd, prep_pid_fd, pid_fd, intent,
                         manifest, expected_intent, fresh_base, ident,
                         before)
        return result

    # RECOVERY: a matching intent may be finished, and only while nothing
    # has been published
    if _path_exists_in(prep_pid_fd, "intent.json"):
        stored_intent = _load_json_in(prep_pid_fd, "intent.json",
                                      "preparation intent")
        if stored_intent != expected_intent:
            raise IncompleteProposalError(
                "preparation intent binding mismatch; evidence preserved")
    else:
        # a stray artifact without an intent is an unverifiable
        # interrupted state: evidence is retained, never adopted
        for name in ("backup.md", "backup.absent.json", "manifest.json"):
            if _path_exists_in(prep_pid_fd, name):
                raise IncompleteProposalError(
                    f"pre-intent preparation artifact {name!r} present; "
                    f"unverifiable interrupted state, evidence preserved")
        _atomic_write_in(prep_pid_fd, "intent.json",
                         json.dumps(expected_intent, indent=1).encode()
                         + b"\n")

    if fresh_base["state"] == "present":
        backup = _read_file_in(prep_pid_fd, "backup.md")
        if backup is None:
            assert before is not None
            _atomic_write_in(prep_pid_fd, "backup.md", before)
            backup = before
        if _sha(backup) != fresh_base["sha256"] \
                or len(backup) != fresh_base["size"]:
            raise IncompleteProposalError(
                "preparation backup bytes mismatch; evidence preserved")
    else:
        marker = _read_file_in(prep_pid_fd, "backup.absent.json")
        if marker is None:
            _atomic_write_in(prep_pid_fd, "backup.absent.json", b"{}\n")
        elif marker.strip() != b"{}":
            raise IncompleteProposalError(
                "preparation absent marker malformed")

    # FINAL READINESS: after every write the source artifacts, the
    # preparation artifacts, the current base and the root paths are
    # re-verified before the manifest is published
    _final_readiness(v_fd, v_id, vault_path, s_fd, s_id, stage_path, pid,
                     parts, prep_fd, prep_pid_fd, pid_fd, intent, manifest,
                     expected_intent, fresh_base, ident, before)

    manifest_out = dict(expected_fields)
    manifest_out["created_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                 time.gmtime())
    manifest_out["note"] = ("prepared backup only; the target was NOT "
                            "changed; no promotion, no ownership granted")
    # a concurrently published manifest is verified, never overwritten
    if _path_exists_in(prep_pid_fd, "manifest.json"):
        published = _load_json_in(prep_pid_fd, "manifest.json",
                                  "preparation manifest")
        return _verify_preparation_manifest(published, expected_fields)
    _atomic_write_in(prep_pid_fd, "manifest.json",
                     json.dumps(manifest_out, indent=1).encode() + b"\n")
    return manifest_out


def prepare_promotion(vault_root: str, stage_root: str,
                      proposal_id: str) -> dict:
    """PREPARE-ONLY verified backup of the CURRENT target of one READY
    staged proposal (it stages a backup -- it never promotes).

    The inputs are trusted and explicit: the vault root, the initialized
    outside-vault stage root and the id of an ALREADY READY proposal
    (intent AND manifest).  A missing, incomplete or corrupt proposal is
    a hard failure: this function never creates or repairs a staged
    proposal (stage_proposal is never called from here).

    It captures the CURRENT target bytes exactly (untracked files
    included) -- or an explicit absence record -- and publishes the
    preparation journal records below the bound stage root:
    ``preparations/<proposal_id>/intent.json``, then ``backup.md`` OR
    ``backup.absent.json``, then ``manifest.json``.  The manifest is the
    durable ``prepared-backup`` journal state: a per-proposal record, not
    a log file, not a second framework.

    The TARGET and the existing staging artifacts are NEVER mutated, and
    the result grants NO ownership and NO promotion authority: a prepared
    backup is evidence, never a decision to write.
    """
    with contextlib.ExitStack() as stack:
        v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        pid = _validate_proposal_id(proposal_id)
        # the stage root must be initialized and bound to these exact roots
        _require_marker(s_fd, s_id, stage_root, v_id, vault_root)

        proposals_fd = _open_dir_in(s_fd, "proposals", must=True)
        assert proposals_fd is not None
        stack.callback(os.close, proposals_fd)
        pid_fd = _open_dir_in(proposals_fd, pid, must=False)
        if pid_fd is None:
            raise IncompleteProposalError(
                "no staged proposal with this id; preparation never creates "
                "one")
        stack.callback(os.close, pid_fd)

        # the proposal must already be READY: intent AND manifest, fully
        # verified against the artifacts and the current roots
        intent = _load_json_in(pid_fd, "intent.json", "proposal intent")
        manifest = _load_json_in(pid_fd, "manifest.json", "proposal manifest")
        _validate_intent(intent)
        _validate_manifest(manifest, pid)
        rel = manifest["relative_path"]
        parts = _validate_relative_path(rel)
        _replay_verified(pid_fd, intent, manifest, parts, pid, rel,
                         manifest["proposal"]["sha256"],
                         manifest["proposal"]["size"], manifest["base"],
                         v_id, s_id, stage_root, s_fd)

        # bounded cooperating lock, exactly like the staging primitive
        try:
            lock_fd = os.open(".staging.lock",
                              os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                              | os.O_NONBLOCK,
                              0o600, dir_fd=s_fd)
        except OSError as exc:
            raise UnsafePathError(
                f"stage lock refused: {type(exc).__name__}") from exc
        stack.callback(os.close, lock_fd)
        if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
            raise UnsafePathError(
                "stage lock is not a regular file: type refused")
        deadline = time.monotonic() + _LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise StagingError(
                        "stage root lock busy; concurrent preparation "
                        "refused") from None
                time.sleep(0.05)
        try:
            return _prepare_locked(stack, v_fd, v_id, vault_root, s_fd, s_id,
                                   stage_root, pid, rel, parts)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)


_PUBLICATION_INTENT_SCHEMA = "phase0-publication-intent/1"
_PUBLICATION_MANIFEST_SCHEMA = "phase0-publication-manifest/1"
_PUBLICATION_PENDING = "publishing"
_PUBLICATION_STATE = "published"


def _open_parent_dir(vault_fd: int, parts: list[str]) -> int:
    """Open the PARENT directory of the target below the held vault fd
    (literal nofollow walk).  The directory must ALREADY exist: no
    implicit vault directory creation."""
    dir_fd = os.dup(vault_fd)
    try:
        for seg in parts[:-1]:
            if seg == ".git" or _vo.SECRET_DIR.search(seg):
                raise UnsafePathError("ancestor is an excluded name")
            try:
                nxt = os.open(seg, os.O_RDONLY | os.O_DIRECTORY
                              | os.O_NOFOLLOW | os.O_NONBLOCK,
                              dir_fd=dir_fd)
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    raise UnsafePathError(
                        "target directory does not exist; refused") from exc
                raise UnsafePathError(
                    f"ancestor refused: {type(exc).__name__}") from exc
            os.close(dir_fd)
            dir_fd = nxt
        return dir_fd
    except BaseException:
        os.close(dir_fd)
        raise


def _stable_id(st: os.stat_result) -> list[int]:
    """The STABLE identity triple (dev/type/ino): a hard link changes
    ctime/nlink but never the inode."""
    return [st.st_dev, stat.S_IFMT(st.st_mode), st.st_ino]


def _verify_source_records(pid_fd: int, intent: dict, manifest: dict,
                           pid: str, rel: str) -> bytes:
    """The IMMUTABLE source proposal records: intent/manifest agreement and
    the artifacts they bind.  The CURRENT target is deliberately NOT
    compared here (a published target is present by then).  Returns the
    verified proposal bytes."""
    for field in ("vault_root_id", "stage_root_id", "stage_root",
                  "relative_path", "base", "proposal", "proposal_id"):
        if intent.get(field) != manifest.get(field):
            raise IncompleteProposalError(
                f"intent/manifest binding mismatch: {field}")
    if manifest.get("proposal_id") != pid:
        raise StagingError("proposal id binding mismatch")
    if manifest.get("relative_path") != rel:
        raise StagingError("relative path binding mismatch")
    if manifest.get("base", {}).get("state") != "absent":
        raise BaseConflictError(
            "the staged base is present: only an absent target may be "
            "published")
    staged = _read_file_in(pid_fd, "proposal.md")
    if staged is None:
        raise IncompleteProposalError("staged proposal.md missing")
    if _sha(staged) != manifest["proposal"]["sha256"] \
            or len(staged) != manifest["proposal"]["size"]:
        raise IncompleteProposalError("staged proposal bytes corrupt")
    marker = _read_file_in(pid_fd, "base.absent.json")
    if marker is None:
        raise IncompleteProposalError("absent marker missing")
    if marker.strip() != b"{}":
        raise IncompleteProposalError("absent marker malformed")
    return staged


def _load_preparation_records(prep_pid_fd: int, pid: str, rel: str,
                              v_id: tuple, s_id: tuple, stage_path: str,
                              source: dict, proposal: dict,
                              prepared: "dict | None" = None
                              ) -> "tuple[dict, dict, dict]":
    """The PREPARED records of an absent-target proposal: the immutable
    preparation intent/manifest (schema, state and bindings validated)
    plus the absence artifact.  The returned hashes are computed from the
    SAME validated bytes (never from a separate re-read)."""
    intent_bytes = _read_file_in(prep_pid_fd, "intent.json")
    manifest_bytes = _read_file_in(prep_pid_fd, "manifest.json")
    if intent_bytes is None or manifest_bytes is None:
        raise IncompleteProposalError("preparation records missing")
    intent = _parse_json_bytes(intent_bytes, "preparation intent")
    manifest = _parse_json_bytes(manifest_bytes, "preparation manifest")
    if intent.get("schema") != _PREPARATION_INTENT_SCHEMA:
        raise IncompleteProposalError(
            "preparation intent schema unrecognized")
    if intent.get("state") != _PREPARATION_STATE:
        raise IncompleteProposalError(
            "preparation intent state is not prepared-backup")
    if manifest.get("schema") != _PREPARATION_MANIFEST_SCHEMA:
        raise IncompleteProposalError(
            "preparation manifest schema unrecognized")
    if manifest.get("state") != _PREPARATION_STATE:
        raise IncompleteProposalError(
            "preparation state is not prepared-backup")
    for field in ("proposal_id", "vault_root_id", "stage_root_id",
                  "stage_root", "relative_path", "source", "proposal",
                  "base"):
        if intent.get(field) != manifest.get(field):
            raise IncompleteProposalError(
                f"preparation intent/manifest binding mismatch: {field}")
    if manifest.get("proposal_id") != pid:
        raise StagingError("preparation proposal id binding mismatch")
    if manifest.get("relative_path") != rel:
        raise StagingError("preparation relative path binding mismatch")
    if list(manifest.get("vault_root_id", [])) != list(v_id):
        raise BaseConflictError("vault root replaced since preparation")
    if list(manifest.get("stage_root_id", [])) != list(s_id):
        raise StagingError("stage root replaced since preparation")
    if manifest.get("stage_root") != stage_path:
        raise StagingError("stage root renamed since preparation")
    if manifest.get("source") != source:
        raise IncompleteProposalError(
            "preparation was made from different source records")
    if manifest.get("proposal") != proposal:
        raise IncompleteProposalError(
            "preparation binds different proposal content")
    if manifest.get("base") != {"state": "absent"}:
        raise BaseConflictError(
            "the prepared base is present: only an absent target may be "
            "published")
    if manifest.get("backup") != {"state": "absent"}:
        raise IncompleteProposalError(
            "preparation backup is not an absence record")
    marker = _read_file_in(prep_pid_fd, "backup.absent.json")
    if marker is None:
        raise IncompleteProposalError(
            "preparation absence artifact missing")
    if marker.strip() != b"{}":
        raise IncompleteProposalError(
            "preparation absence artifact malformed")
    computed = {"intent_sha256": _sha(intent_bytes),
                "manifest_sha256": _sha(manifest_bytes)}
    if prepared is not None and computed != prepared:
        raise IncompleteProposalError(
            "preparation records changed; evidence preserved")
    return intent, manifest, computed


def _open_parent_dir_literal(vault_path: str, parts: list[str]) -> int:
    """Open the target's parent directory by a LITERAL nofollow walk from
    the vault root PATH: the held-descriptor walk alone cannot detect a
    parent that was moved or replaced."""
    v_fd, _v_id = _component_open(vault_path, "vault_root")
    try:
        return _open_parent_dir(v_fd, parts)
    finally:
        os.close(v_fd)


def _recheck_parent(vault_path: str, parent_fd: int, parts: list[str]) -> None:
    """The HELD target parent must still be the directory the literal path
    names: a moved or replaced parent is refused before any write."""
    fresh = _open_parent_dir_literal(vault_path, parts)
    try:
        if _dir_id(os.fstat(fresh)) != _dir_id(os.fstat(parent_fd)):
            raise BaseConflictError(
                "target parent directory was moved or replaced; refused")
    finally:
        os.close(fresh)


def _rewalk_publication(stage_path: str, stage_id: tuple, pub_fd: int,
                        pid: str, pub_pid_fd: int) -> None:
    """Re-walk the CURRENT publication directory by literal nofollow path
    and compare it with the HELD descriptor."""
    fd, _current_id = _component_open(stage_path, "stage_root")
    try:
        if _dir_id(os.fstat(fd)) != stage_id:
            raise StagingError(
                "stage root replaced/renamed since publication; refusing")
        opened = _open_dir_in(fd, "publications", must=True)
        assert opened is not None
        try:
            if _dir_id(os.fstat(opened)) != _dir_id(os.fstat(pub_fd)):
                raise StagingError(
                    "current publications directory differs from the held "
                    "one; refusing")
            opened_pid = _open_dir_in(opened, pid, must=True)
            assert opened_pid is not None
            try:
                if _dir_id(os.fstat(opened_pid)) \
                        != _dir_id(os.fstat(pub_pid_fd)):
                    raise StagingError(
                        "current publication directory differs from the "
                        "held one; refusing")
            finally:
                os.close(opened_pid)
        finally:
            os.close(opened)
    finally:
        os.close(fd)


def _revalidate_records(pid_fd: int, prep_pid_fd: int, pid: str, rel: str,
                        v_id: tuple, s_id: tuple, stage_path: str,
                        proposal: dict, source: dict,
                        prepared: dict) -> None:
    """FRESH revalidation of the immutable source and prepared records:
    the raw bytes are read, validated and hashed from the SAME bytes
    right before a link or a receipt."""
    source_intent_bytes = _read_file_in(pid_fd, "intent.json")
    source_manifest_bytes = _read_file_in(pid_fd, "manifest.json")
    if source_intent_bytes is None or source_manifest_bytes is None:
        raise IncompleteProposalError("staged source artifacts missing")
    source_intent = _parse_json_bytes(source_intent_bytes, "proposal intent")
    source_manifest = _parse_json_bytes(source_manifest_bytes,
                                        "proposal manifest")
    _validate_intent(source_intent)
    _validate_manifest(source_manifest, pid)
    if source_manifest.get("relative_path") != rel:
        raise StagingError("relative path binding mismatch")
    proposal_bytes = _verify_source_records(pid_fd, source_intent,
                                            source_manifest, pid, rel)
    if _sha(proposal_bytes) != proposal["sha256"] \
            or len(proposal_bytes) != proposal["size"]:
        raise IncompleteProposalError(
            "staged proposal changed; evidence preserved")
    if _sha(source_intent_bytes) != source["intent_sha256"] \
            or _sha(source_manifest_bytes) != source["manifest_sha256"]:
        raise IncompleteProposalError(
            "staged source records changed; evidence preserved")
    _load_preparation_records(prep_pid_fd, pid, rel, v_id, s_id, stage_path,
                               source, proposal, prepared)


def _publication_gate(v_fd: int, v_id: tuple, vault_path: str, s_fd: int,
                      s_id: tuple, stage_path: str, pid: str,
                      parts: list[str], parent_fd: int, pid_fd: int,
                      prep_fd: int, prep_pid_fd: int, pub_fd: int,
                      pub_pid_fd: int, rel: str, proposal: dict,
                      source: dict, prepared: dict,
                      publication_intent: dict) -> None:
    """The FINAL gate before a link and before a receipt: the literal
    vault root, the HELD target parent, the bound stage/proposal/
    preparation/publication directories and the stage marker are all
    re-verified, and the immutable source and prepared records are freshly
    revalidated.  Nothing is ever written through a detached or swapped
    parent."""
    _require_marker(s_fd, s_id, stage_path, v_id, vault_path)
    if _dir_id(os.fstat(v_fd)) != v_id:
        raise BaseConflictError("vault root replaced since publication")
    fresh_v_fd, fresh_v_id = _component_open(vault_path, "vault_root")
    try:
        if fresh_v_id != v_id:
            raise BaseConflictError("vault root swapped before the link")
    finally:
        os.close(fresh_v_fd)
    _recheck_parent(vault_path, parent_fd, parts)
    _rewalk_stage(stage_path, s_id, pid, s_fd, pid_fd)
    _rewalk_preparation(stage_path, s_id, prep_fd, pid, prep_pid_fd)
    _rewalk_publication(stage_path, s_id, pub_fd, pid, pub_pid_fd)
    _revalidate_records(pid_fd, prep_pid_fd, pid, rel, v_id, s_id, stage_path,
                        proposal, source, prepared)
    if _load_json_in(pub_pid_fd, "intent.json", "publication intent") \
            != publication_intent:
        raise IncompleteProposalError(
            "publication intent changed; evidence preserved")


def _verify_published_target(parent_fd: int, target_name: str,
                             payload_identity: list[int],
                             expected_sha: str, expected_size: int) -> dict:
    """The published target must be the SAME owned payload inode with the
    exact expected bytes: the same bytes at a different inode is NEVER
    proof that this pipeline published it.  The identity read from the
    descriptor must equal the CURRENT path identity."""
    try:
        fd = os.open(target_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=parent_fd)
    except OSError as exc:
        raise StagingError(
            f"published target unreadable: {type(exc).__name__}") from exc
    try:
        data, fd_identity = _read_exact(fd)
    finally:
        os.close(fd)
    st = os.stat(target_name, dir_fd=parent_fd, follow_symlinks=False)
    if _stable_id(st) != payload_identity:
        raise IncompleteProposalError(
            "published target is not the owned payload inode")
    if list(fd_identity) != list(_vo._identity(st)):
        raise IncompleteProposalError(
            "published target changed while it was verified")
    if _sha(data) != expected_sha or len(data) != expected_size:
        raise IncompleteProposalError(
            "published target content differs from the payload")
    return {"identity": list(_vo._identity(st)), "sha256": _sha(data),
            "size": len(data)}


def _publish_locked(stack: contextlib.ExitStack, v_fd: int, v_id: tuple,
                    vault_path: str, s_fd: int, s_id: tuple,
                    stage_path: str, pid: str, rel: str,
                    parts: list[str]) -> dict:
    """Under the bounded cooperating lock: load and verify the READY source
    proposal and the PREPARED backup records, then publish ONE new target
    with an atomic no-overwrite link.  The staged source, the preparation
    records and every existing target stay untouched."""
    proposals_fd = _open_dir_in(s_fd, "proposals", must=True)
    assert proposals_fd is not None
    stack.callback(os.close, proposals_fd)
    pid_fd = _open_dir_in(proposals_fd, pid, must=True)
    assert pid_fd is not None
    stack.callback(os.close, pid_fd)

    # ONE read of each source artifact: the hashed bytes ARE the validated
    # bytes
    source_intent_bytes = _read_file_in(pid_fd, "intent.json")
    source_manifest_bytes = _read_file_in(pid_fd, "manifest.json")
    if source_intent_bytes is None or source_manifest_bytes is None:
        raise IncompleteProposalError("staged source artifacts missing")
    source_intent = _parse_json_bytes(source_intent_bytes, "proposal intent")
    source_manifest = _parse_json_bytes(source_manifest_bytes,
                                        "proposal manifest")
    _validate_intent(source_intent)
    _validate_manifest(source_manifest, pid)
    if source_manifest.get("relative_path") != rel:
        raise StagingError("relative path binding mismatch")
    proposal_bytes = _verify_source_records(pid_fd, source_intent,
                                            source_manifest, pid, rel)
    proposal = {"sha256": _sha(proposal_bytes),
                "size": len(proposal_bytes)}
    source = {"intent_sha256": _sha(source_intent_bytes),
              "manifest_sha256": _sha(source_manifest_bytes)}

    # the PREPARED backup records (immutable; the current target is NOT
    # compared here -- a published target is present by then)
    prep_fd = _open_dir_in(s_fd, "preparations", must=False)
    if prep_fd is None:
        raise IncompleteProposalError(
            "no prepared backup for this proposal")
    assert prep_fd is not None
    stack.callback(os.close, prep_fd)
    prep_pid_fd = _open_dir_in(prep_fd, pid, must=False)
    if prep_pid_fd is None:
        raise IncompleteProposalError(
            "no prepared backup for this proposal")
    assert prep_pid_fd is not None
    stack.callback(os.close, prep_pid_fd)
    _prep_intent, _prep_manifest, prepared = _load_preparation_records(
        prep_pid_fd, pid, rel, v_id, s_id, stage_path, source, proposal)

    # the target's parent directory must ALREADY exist (no implicit vault
    # directory creation)
    parent_fd = _open_parent_dir(v_fd, parts)
    stack.callback(os.close, parent_fd)
    target_name = parts[-1]
    try:
        target_stat = os.stat(target_name, dir_fd=parent_fd,
                              follow_symlinks=False)
    except FileNotFoundError:
        target_stat = None
    except OSError as exc:
        raise UnsafePathError(
            f"target refused: {type(exc).__name__}") from exc

    # an unexpected target BEFORE any publication record exists is a
    # conflict: that file is preserved, never adopted
    if target_stat is not None:
        existing_pub = _open_dir_in(s_fd, "publications", must=False)
        if existing_pub is None:
            raise BaseConflictError(
                "unexpected target present before the publication record; "
                "preserved")
        stack.callback(os.close, existing_pub)
        existing_pid = _open_dir_in(existing_pub, pid, must=False)
        if existing_pid is None:
            raise BaseConflictError(
                "unexpected target present before the publication record; "
                "preserved")
        stack.callback(os.close, existing_pid)
        if not _path_exists_in(existing_pid, "intent.json"):
            raise BaseConflictError(
                "unexpected target present before the publication intent; "
                "preserved")

    pub_fd = _open_dir_in(s_fd, "publications", must=False)
    if pub_fd is None:
        try:
            os.mkdir("publications", dir_fd=s_fd)
            os.fsync(s_fd)
        except OSError as exc:
            raise StagingError(
                f"cannot create publications dir: "
                f"{type(exc).__name__}") from exc
        pub_fd = _open_dir_in(s_fd, "publications", must=True)
        assert pub_fd is not None
    stack.callback(os.close, pub_fd)
    pub_pid_fd = _open_dir_in(pub_fd, pid, must=False)
    if pub_pid_fd is not None:
        stack.callback(os.close, pub_pid_fd)
    if pub_pid_fd is None:
        try:
            os.mkdir(pid, dir_fd=pub_fd)
            os.fsync(pub_fd)
        except FileExistsError:
            pass
        except OSError as exc:
            raise StagingError(
                f"cannot create publication dir: "
                f"{type(exc).__name__}") from exc
        pub_pid_fd = _open_dir_in(pub_fd, pid, must=True)
        assert pub_pid_fd is not None
        stack.callback(os.close, pub_pid_fd)

    published_present = _path_exists_in(pub_pid_fd, "manifest.json")
    intent_present = _path_exists_in(pub_pid_fd, "intent.json")
    if intent_present:
        stored_intent = _load_json_in(pub_pid_fd, "intent.json",
                                      "publication intent")
        if stored_intent.get("schema") != _PUBLICATION_INTENT_SCHEMA:
            raise IncompleteProposalError(
                "publication intent schema unrecognized")
        if stored_intent.get("state") != _PUBLICATION_PENDING:
            raise IncompleteProposalError(
                "publication intent state is not publishing")
        for field in ("proposal_id", "vault_root_id", "stage_root_id",
                      "stage_root", "relative_path", "source", "prepared",
                      "proposal", "base"):
            expected = {"proposal_id": pid,
                        "vault_root_id": list(v_id),
                        "stage_root_id": list(s_id),
                        "stage_root": stage_path,
                        "relative_path": rel,
                        "source": source,
                        "prepared": prepared,
                        "proposal": proposal,
                        "base": {"state": "absent"}}[field]
            if stored_intent.get(field) != expected:
                raise IncompleteProposalError(
                    f"publication intent binding mismatch: {field}")
        payload_meta = stored_intent.get("payload")
        if not isinstance(payload_meta, dict):
            raise IncompleteProposalError(
                "publication intent payload binding malformed")
        # the payload MUST bind the CANONICAL proposal, not merely be
        # self-consistent with its own recorded metadata
        if payload_meta.get("sha256") != proposal["sha256"] \
                or payload_meta.get("size") != proposal["size"]:
            raise IncompleteProposalError(
                "publication payload does not bind the canonical proposal; "
                "evidence preserved")
        payload_bytes = _read_file_in(pub_pid_fd, "payload.md")
        if payload_bytes is None:
            raise IncompleteProposalError(
                "publication payload missing; evidence preserved")
        if _sha(payload_bytes) != proposal["sha256"] \
                or len(payload_bytes) != proposal["size"]:
            raise IncompleteProposalError(
                "publication payload corrupt; evidence preserved")
        payload_stat = os.stat("payload.md", dir_fd=pub_pid_fd,
                               follow_symlinks=False)
        if _stable_id(payload_stat) != payload_meta.get("identity"):
            raise IncompleteProposalError(
                "publication payload identity mismatch; evidence preserved")
    else:
        # a stray artifact without an intent is an unverifiable interrupted
        # state: evidence is retained, never adopted
        for name in ("payload.md", "manifest.json"):
            if _path_exists_in(pub_pid_fd, name):
                raise IncompleteProposalError(
                    f"pre-intent publication artifact {name!r} present; "
                    f"unverifiable interrupted state, evidence preserved")
        if target_stat is not None:
            raise BaseConflictError(
                "unexpected target present before the publication intent; "
                "preserved")
        # a DISTINCT private payload copy of the verified proposal bytes:
        # the canonical staged proposal is never linked nor mutated
        _atomic_write_in(pub_pid_fd, "payload.md", proposal_bytes)
        payload_bytes = proposal_bytes
        payload_stat = os.stat("payload.md", dir_fd=pub_pid_fd,
                               follow_symlinks=False)
        payload_meta = {"sha256": _sha(payload_bytes),
                        "size": len(payload_bytes),
                        "identity": _stable_id(payload_stat)}
        publication_intent = {
            "schema": _PUBLICATION_INTENT_SCHEMA,
            "state": _PUBLICATION_PENDING,
            "proposal_id": pid,
            "vault_root_id": list(v_id),
            "stage_root_id": list(s_id),
            "stage_root": stage_path,
            "relative_path": rel,
            "source": source,
            "prepared": prepared,
            "proposal": proposal,
            "payload": payload_meta,
            "base": {"state": "absent"},
        }
        # the intent is persisted BEFORE the target link
        _atomic_write_in(pub_pid_fd, "intent.json",
                         json.dumps(publication_intent, indent=1).encode()
                         + b"\n")

    expected_fields = {
        "schema": _PUBLICATION_MANIFEST_SCHEMA,
        "state": _PUBLICATION_STATE,
        "proposal_id": pid,
        "vault_root_id": list(v_id),
        "stage_root_id": list(s_id),
        "stage_root": stage_path,
        "relative_path": rel,
        "source": source,
        "prepared": prepared,
        "proposal": proposal,
        "payload": payload_meta,
        "base": {"state": "absent"},
    }

    expected_intent = dict(expected_fields)
    expected_intent["schema"] = _PUBLICATION_INTENT_SCHEMA
    expected_intent["state"] = _PUBLICATION_PENDING

    if published_present:
        # PUBLISHED EVIDENCE IS NEVER REPAIRED: the receipt, every artifact
        # and the ACTUAL target are verified and the exact record returned
        published = _load_json_in(pub_pid_fd, "manifest.json",
                                  "publication manifest")
        for field, value in expected_fields.items():
            if published.get(field) != value:
                raise IncompleteProposalError(
                    f"publication manifest binding mismatch: {field}")
        _publication_gate(v_fd, v_id, vault_path, s_fd, s_id, stage_path,
                          pid, parts, parent_fd, pid_fd, prep_fd,
                          prep_pid_fd, pub_fd, pub_pid_fd, rel, proposal,
                          source, prepared, expected_intent)
        target = _verify_published_target(parent_fd, target_name,
                                          payload_meta["identity"],
                                          proposal["sha256"],
                                          proposal["size"])
        receipt_target = published.get("target")
        if not isinstance(receipt_target, dict) \
                or receipt_target.get("sha256") != target["sha256"] \
                or receipt_target.get("size") != target["size"] \
                or receipt_target.get("identity") != target["identity"]:
            raise IncompleteProposalError(
                "published receipt target does not match the actual target; "
                "evidence preserved")
        return published

    if target_stat is not None:
        # a crash AFTER the link: the target must be the SAME owned
        # payload inode with the exact expected bytes.  The same bytes at
        # a different inode is NEVER proof that this pipeline published it.
        _publication_gate(v_fd, v_id, vault_path, s_fd, s_id, stage_path,
                          pid, parts, parent_fd, pid_fd, prep_fd,
                          prep_pid_fd, pub_fd, pub_pid_fd, rel, proposal,
                          source, prepared, expected_intent)
        target = _verify_published_target(parent_fd, target_name,
                                          payload_meta["identity"],
                                          proposal["sha256"],
                                          proposal["size"])
        os.fsync(parent_fd)
        published_manifest = dict(expected_fields)
        published_manifest["target"] = target
        published_manifest["created_utc"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        published_manifest["note"] = (
            "published a NEW target from an absent base; no ownership "
            "granted; the staged source and preparation records are "
            "unchanged")
        if _path_exists_in(pub_pid_fd, "manifest.json"):
            published = _load_json_in(pub_pid_fd, "manifest.json",
                                      "publication manifest")
            for field, value in expected_fields.items():
                if published.get(field) != value:
                    raise IncompleteProposalError(
                        f"publication manifest binding mismatch: {field}")
            return published
        _atomic_write_in(pub_pid_fd, "manifest.json",
                         json.dumps(published_manifest, indent=1).encode()
                         + b"\n")
        return published_manifest

    # the target must still be absent immediately before the link: a
    # target that appeared is a conflict and is preserved
    try:
        os.stat(target_name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise UnsafePathError(
            f"target refused: {type(exc).__name__}") from exc
    else:
        raise BaseConflictError(
            "target appeared before the publication link; preserved")

    # the FINAL gate immediately before the link: the literal vault root,
    # the HELD target parent, the bound stage/proposal/preparation/
    # publication directories, the marker, the immutable source and
    # prepared records and the payload are all re-verified
    _publication_gate(v_fd, v_id, vault_path, s_fd, s_id, stage_path, pid,
                      parts, parent_fd, pid_fd, prep_fd, prep_pid_fd, pub_fd,
                      pub_pid_fd, rel, proposal, source, prepared,
                      expected_intent)
    current_payload = _read_file_in(pub_pid_fd, "payload.md")
    if current_payload is None \
            or _sha(current_payload) != proposal["sha256"] \
            or len(current_payload) != proposal["size"]:
        raise IncompleteProposalError(
            "publication payload changed before the link; evidence "
            "preserved")
    current_payload_stat = os.stat("payload.md", dir_fd=pub_pid_fd,
                                   follow_symlinks=False)
    if _stable_id(current_payload_stat) != payload_meta["identity"]:
        raise IncompleteProposalError(
            "publication payload identity changed before the link; evidence "
            "preserved")

    # ATOMIC NO-OVERWRITE publication: a hard link of the private payload
    # at the target name.  An existing target is never overwritten, never
    # unlinked and never replaced.
    try:
        os.link("payload.md", target_name, src_dir_fd=pub_pid_fd,
                dst_dir_fd=parent_fd, follow_symlinks=False)
    except FileExistsError as exc:
        raise BaseConflictError(
            "target appeared before the publication link; preserved") from exc
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise StagingError(
                "publication requires the stage root and the vault on one "
                "filesystem") from exc
        raise UnsafePathError(
            f"publication link refused: {type(exc).__name__}") from exc

    # Recheck paths, source, preparation and immutable intent after the
    # link, before reporting success. A detected race preserves evidence
    # and the created inode for explicit recovery; it never deletes data.
    _publication_gate(v_fd, v_id, vault_path, s_fd, s_id, stage_path, pid,
                      parts, parent_fd, pid_fd, prep_fd, prep_pid_fd, pub_fd,
                      pub_pid_fd, rel, proposal, source, prepared,
                      expected_intent)
    # AFTER the link: the actual target must be the SAME owned payload
    # inode with the exact expected bytes
    target = _verify_published_target(parent_fd, target_name,
                                      payload_meta["identity"],
                                      proposal["sha256"], proposal["size"])
    os.fsync(parent_fd)

    published_manifest = dict(expected_fields)
    published_manifest["target"] = target
    published_manifest["created_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                       time.gmtime())
    published_manifest["note"] = (
        "published a NEW target from an absent base; no ownership granted; "
        "the staged source and preparation records are unchanged")
    # a concurrently published manifest is verified, never overwritten
    if _path_exists_in(pub_pid_fd, "manifest.json"):
        published = _load_json_in(pub_pid_fd, "manifest.json",
                                  "publication manifest")
        for field, value in expected_fields.items():
            if published.get(field) != value:
                raise IncompleteProposalError(
                    f"publication manifest binding mismatch: {field}")
        return published
    _atomic_write_in(pub_pid_fd, "manifest.json",
                     json.dumps(published_manifest, indent=1).encode() + b"\n")
    return published_manifest


def decide_existing_promotion(vault_root: str, stage_root: str,
                              proposal_id: str,
                              trusted_commits: "list[str] | None" = None
                              ) -> dict:
    """READ-ONLY promotion DECISION for an ALREADY EXISTING target.

    The staging, backup-preparation and publication primitives each own one
    step, but nothing yet states WHO may replace a target that already
    exists.  This function supplies that authority as a decision plus its
    evidence -- it never writes, never promotes, never rolls back and never
    grants ownership.

    It decides from the actual records, never from titles, model metadata or
    equal bytes:

    ``publishable``       the target is pipeline-OWNED (the accepted
                          ownership inspector, with explicitly supplied
                          trusted commits), its current bytes still equal
                          the base that was captured when the proposal was
                          staged, and a verified backup preparation exists.
    ``approval_required`` the target is PROTECTED (edited, untracked or not
                          provably pipeline-authored) but unchanged since
                          staging and backed up: replacing it needs an
                          explicit human approval, never an automatic run.
    ``refused``           the target changed since staging, vanished, is
                          not a regular file, or has no verified backup.

    The evidence is returned with the decision: the recorded base hash, the
    fresh current hash, the ownership class and the backup state.
    """
    with contextlib.ExitStack() as stack:
        v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        pid = _validate_proposal_id(proposal_id)
        _require_marker(s_fd, s_id, stage_root, v_id, vault_root)

        proposals_fd = _open_dir_in(s_fd, "proposals", must=False)
        if proposals_fd is None:
            raise IncompleteProposalError(
                "no staged proposal with this id; the decision never "
                "creates one")
        assert proposals_fd is not None
        stack.callback(os.close, proposals_fd)
        pid_fd = _open_dir_in(proposals_fd, pid, must=False)
        if pid_fd is None:
            raise IncompleteProposalError(
                "no staged proposal with this id; the decision never "
                "creates one")
        assert pid_fd is not None
        stack.callback(os.close, pid_fd)
        manifest_bytes = _read_file_in(pid_fd, "manifest.json")
        if manifest_bytes is None:
            raise IncompleteProposalError(
                "the proposal is not ready; the decision never creates one")
        manifest = _parse_json_bytes(manifest_bytes, "proposal manifest")
        _validate_manifest(manifest, pid)
        intent = _load_json_in(pid_fd, "intent.json", "proposal intent")
        _validate_intent(intent)
        rel = manifest["relative_path"]
        parts = _validate_relative_path(rel)

        evidence = {
            "proposal_id": pid,
            "relative_path": rel,
            "recorded_base": manifest["base"],
            "target_state": manifest["target_state"],
        }

        if manifest["base"]["state"] != "present":
            return {"decision": "refused",
                    "reasons": ["the proposal binds an absent target; use "
                                "publish_new for that case"],
                    "evidence": evidence}

        # a verified backup preparation must exist before anything may
        # replace an existing target
        preparations_fd = _open_dir_in(s_fd, "preparations", must=False)
        backup_ready = False
        if preparations_fd is not None:
            stack.callback(os.close, preparations_fd)
            prep_pid_fd = _open_dir_in(preparations_fd, pid, must=False)
            if prep_pid_fd is not None:
                stack.callback(os.close, prep_pid_fd)
                prep_manifest_bytes = _read_file_in(prep_pid_fd, "manifest.json")
                if prep_manifest_bytes is not None:
                    prep_manifest = _parse_json_bytes(
                        prep_manifest_bytes, "preparation manifest")
                    backup_ready = (prep_manifest.get("base", {}).get("state")
                                    == "present")
        evidence["backup_ready"] = backup_ready
        if not backup_ready:
            return {"decision": "refused",
                    "reasons": ["no verified backup preparation for this "
                                "existing target"],
                    "evidence": evidence}

        # FRESH current bytes of the target, below the held vault fd
        state, data, _ident = _snapshot_target(v_fd, parts)
        if state != "present" or data is None:
            return {"decision": "refused",
                    "reasons": ["the target is no longer present"],
                    "evidence": evidence}
        current_sha = _sha(data)
        evidence["current_sha256"] = current_sha
        evidence["current_size"] = len(data)
        if current_sha != manifest["base"]["sha256"]:
            return {"decision": "refused",
                    "reasons": ["the target changed since the proposal was "
                                "staged; the whole edited file stays "
                                "protected"],
                    "evidence": evidence}

        ownership = inspect_target_ownership(vault_root, rel,
                                             list(trusted_commits or []))
        evidence["ownership"] = ownership.get("class")
        if evidence["ownership"] == "owned":
            return {"decision": "publishable",
                    "reasons": ["the target is pipeline-owned, unchanged "
                                "since staging and backed up"],
                    "evidence": evidence}
        if evidence["ownership"] == "protected":
            return {"decision": "approval_required",
                    "reasons": ["the target is protected (edited, untracked "
                                "or not provably pipeline-authored); "
                                "replacing it needs an explicit approval"],
                    "evidence": evidence}
        return {"decision": "refused",
                "reasons": ["the target ownership is unknown: "
                            + str(evidence["ownership"])],
                "evidence": evidence}


_EXISTING_PUBLICATION_INTENT_SCHEMA = "phase0-existing-publication-intent/1"
_EXISTING_PUBLICATION_MANIFEST_SCHEMA = "phase0-existing-publication-manifest/1"
_EXISTING_ROLLBACK_SCHEMA = "phase0-existing-rollback/1"


def _load_present_preparation(prep_pid_fd: int, pid: str, rel: str,
                              v_id: tuple, s_id: tuple, stage_path: str,
                              source: dict, proposal: dict) -> tuple[dict, dict]:
    """The PREPARED records of an EXISTING-target proposal.

    The absent-target loader refuses a present base; this one refuses an
    absent base instead.  Both verify the schema, the state and every
    binding, and the backup artifact is verified against the recorded
    base bytes -- a missing or altered backup fails closed.
    """
    intent_bytes = _read_file_in(prep_pid_fd, "intent.json")
    manifest_bytes = _read_file_in(prep_pid_fd, "manifest.json")
    if intent_bytes is None or manifest_bytes is None:
        raise IncompleteProposalError("preparation records missing")
    intent = _parse_json_bytes(intent_bytes, "preparation intent")
    manifest = _parse_json_bytes(manifest_bytes, "preparation manifest")
    if intent.get("schema") != _PREPARATION_INTENT_SCHEMA:
        raise IncompleteProposalError("preparation intent schema unrecognized")
    if intent.get("state") != _PREPARATION_STATE:
        raise IncompleteProposalError("preparation intent state is not prepared-backup")
    if manifest.get("schema") != _PREPARATION_MANIFEST_SCHEMA:
        raise IncompleteProposalError("preparation manifest schema unrecognized")
    if manifest.get("state") != _PREPARATION_STATE:
        raise IncompleteProposalError("preparation state is not prepared-backup")
    for field in ("proposal_id", "vault_root_id", "stage_root_id",
                  "stage_root", "relative_path", "source", "proposal",
                  "base"):
        if intent.get(field) != manifest.get(field):
            raise IncompleteProposalError(
                f"preparation intent/manifest binding mismatch: {field}")
    if manifest.get("proposal_id") != pid:
        raise StagingError("preparation proposal id binding mismatch")
    if manifest.get("relative_path") != rel:
        raise StagingError("preparation relative path binding mismatch")
    if list(manifest.get("vault_root_id", [])) != list(v_id):
        raise BaseConflictError("vault root replaced since preparation")
    if list(manifest.get("stage_root_id", [])) != list(s_id):
        raise StagingError("stage root replaced since preparation")
    if manifest.get("stage_root") != stage_path:
        raise StagingError("stage root renamed since preparation")
    if manifest.get("source") != source:
        raise IncompleteProposalError("preparation was made from different source records")
    if manifest.get("proposal") != proposal:
        raise IncompleteProposalError("preparation binds different proposal content")
    base = manifest.get("base")
    if not isinstance(base, dict) or base.get("state") != "present":
        raise BaseConflictError(
            "the prepared base is absent: only an existing target may be replaced")
    _validate_base_block(base, "preparation manifest")
    backup = manifest.get("backup")
    if not isinstance(backup, dict) or backup.get("state") != "present":
        raise IncompleteProposalError("preparation backup is not a present-target record")
    if backup.get("sha256") != base.get("sha256") or \
            backup.get("size") != base.get("size"):
        raise IncompleteProposalError("preparation backup does not match the base")
    _verify_preparation_backup(prep_pid_fd, base)
    return intent, manifest


def _atomic_replace_in(parent_fd: int, name: str, data: bytes,
                        temp_name: str) -> "list[int]":
    """Replace a file's content ATOMICALLY inside a held directory fd.

    The new bytes are written to a fresh file in the SAME directory,
    fsynced, and renamed over the target: the target is never missing and
    never half-written.  Returns the new file's identity.
    """
    try:
        tmp_fd = os.open(temp_name,
                          os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                          0o600, dir_fd=parent_fd)
    except OSError as exc:
        raise StagingError(
            f"cannot create the replacement file: {type(exc).__name__}") from exc
    try:
        with os.fdopen(tmp_fd, "wb", closefd=True) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp_name, dir_fd=parent_fd)
        raise
    try:
        os.rename(temp_name, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(temp_name, dir_fd=parent_fd)
        raise StagingError(
            f"atomic replacement failed: {type(exc).__name__}") from exc
    os.fsync(parent_fd)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                 dir_fd=parent_fd)
    try:
        ident = _stable_id(os.fstat(fd))
    finally:
        os.close(fd)
    return ident


def publish_existing(vault_root: str, stage_root: str, proposal_id: str,
                      trusted_commits: "list[str] | None" = None,
                      approved: bool = False) -> dict:
    """Atomically REPLACE an EXISTING target from a prepared proposal.

    Preconditions, all verified BEFORE the first byte is written:

      * the proposal is READY (staged) and PREPARED (a verified backup of
        the current target);
      * the target still holds exactly the base captured at staging (the
        conflict re-check) -- an edited file is never silently rebound;
      * the promotion decision is ``publishable`` (pipeline-owned), or
        ``approval_required`` WITH an explicit ``approved`` flag.  A
        protected target is never replaced automatically.

    The replace is ATOMIC: the new bytes are written to a fresh file in
    the target's own directory, fsynced and renamed over the target, so
    the target is never missing and never half-written.

    The journal lives outside the vault under
    ``publications/<proposal_id>/``: an immutable intent written BEFORE
    the rename, the private payload copy, and the published manifest with
    the new target identity plus the identity of the replaced file (the
    rollback source).

    Crash/replay: an interrupted replace may be completed only when the
    target really IS the published payload (identity and bytes); the
    intent is never rewritten and a target that still holds the old bytes
    is reported, not replaced twice.

    This function never creates or repairs a staged or prepared record,
    never rolls back, never grants ownership and is not wired into any
    default route.
    """
    with contextlib.ExitStack() as stack:
        v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        pid = _validate_proposal_id(proposal_id)
        _require_marker(s_fd, s_id, stage_root, v_id, vault_root)

        proposals_fd = _open_dir_in(s_fd, "proposals", must=False)
        if proposals_fd is None:
            raise IncompleteProposalError(
                "no staged proposal with this id; publication never creates one")
        stack.callback(os.close, proposals_fd)
        pid_fd = _open_dir_in(proposals_fd, pid, must=False)
        if pid_fd is None:
            raise IncompleteProposalError(
                "no staged proposal with this id; publication never creates one")
        stack.callback(os.close, pid_fd)
        manifest_bytes = _read_file_in(pid_fd, "manifest.json")
        if manifest_bytes is None:
            raise IncompleteProposalError(
                "the proposal is not ready; publication never creates one")
        manifest = _parse_json_bytes(manifest_bytes, "proposal manifest")
        _validate_manifest(manifest, pid)
        intent = _load_json_in(pid_fd, "intent.json", "proposal intent")
        _validate_intent(intent)
        rel = manifest["relative_path"]
        parts = _validate_relative_path(rel)
        if manifest["base"]["state"] != "present":
            raise BaseConflictError(
                "the proposal binds an absent target; use publish_new for that case")

        # bounded cooperating lock, exactly like the staging primitive
        try:
            lock_fd = os.open(".staging.lock",
                              os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                              | os.O_NONBLOCK, 0o600, dir_fd=s_fd)
        except OSError as exc:
            raise UnsafePathError(
                f"stage lock refused: {type(exc).__name__}") from exc
        stack.callback(os.close, lock_fd)
        if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
            raise UnsafePathError("stage lock is not a regular file: type refused")
        deadline = time.monotonic() + _LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise StagingError(
                        "stage root lock busy; concurrent publication refused") from None
                time.sleep(0.05)
        try:
            return _publish_existing_locked(
                stack, v_fd, v_id, vault_root, s_fd, s_id, stage_root, pid,
                rel, parts, pid_fd, manifest, intent, trusted_commits or [],
                approved)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)


def _publish_existing_locked(stack, v_fd, v_id, vault_root, s_fd, s_id,
                             stage_path, pid, rel, parts, pid_fd, manifest,
                             intent, trusted_commits, approved) -> dict:
    """The locked body of publish_existing (see its docstring)."""
    # the staged proposal bytes and the fresh source records
    source_intent_bytes = _read_file_in(pid_fd, "intent.json")
    source_manifest_bytes = _read_file_in(pid_fd, "manifest.json")
    if source_intent_bytes is None or source_manifest_bytes is None:
        raise IncompleteProposalError("staged source artifacts missing")
    source = {"intent_sha256": _sha(source_intent_bytes),
              "manifest_sha256": _sha(source_manifest_bytes)}
    proposal_bytes = _read_file_in(pid_fd, "proposal.md")
    if proposal_bytes is None:
        raise IncompleteProposalError("staged proposal artifact missing")
    proposal = {"sha256": _sha(proposal_bytes), "size": len(proposal_bytes)}
    if proposal != manifest["proposal"]:
        raise IncompleteProposalError("staged proposal changed; evidence preserved")

    # the PREPARED backup of the CURRENT target
    preparations_fd = _open_dir_in(s_fd, "preparations", must=False)
    if preparations_fd is None:
        raise IncompleteProposalError(
            "no backup preparation for this target; publication never creates one")
    stack.callback(os.close, preparations_fd)
    prep_pid_fd = _open_dir_in(preparations_fd, pid, must=False)
    if prep_pid_fd is None:
        raise IncompleteProposalError(
            "no backup preparation for this target; publication never creates one")
    stack.callback(os.close, prep_pid_fd)
    _load_present_preparation(prep_pid_fd, pid, rel, v_id, s_id, stage_path,
                              source, proposal)
    backup_bytes = _read_file_in(prep_pid_fd, "backup.md")
    if backup_bytes is None:
        raise IncompleteProposalError("preparation backup artifact missing")

    # the CURRENT target, captured fresh under the held vault fd
    state, before, ident = _snapshot_target(v_fd, parts)
    if state != "present" or before is None or ident is None:
        raise BaseConflictError("the target is no longer present")
    before_sha = _sha(before)
    replay = before_sha == proposal["sha256"]
    if not replay and before_sha != manifest["base"]["sha256"]:
        raise BaseConflictError(
            "the target changed since the proposal was staged; the whole "
            "edited file stays protected")

    # the promotion decision: only an owned target, or an approved one.
    # A REPLAY (the target already IS the published payload) is not a new
    # decision: it only completes the journal of an interrupted replace.
    if not replay:
        ownership = inspect_target_ownership(vault_root, rel, list(trusted_commits))
        klass = ownership.get("class")
        if klass == "owned":
            pass
        elif klass == "protected" and approved:
            pass
        else:
            raise BaseConflictError(
                f"the target is {klass!r}: replacing it needs an explicit approval")
    else:
        klass = "replay"

    # the journal records, outside the vault
    publications_fd = _open_dir_in(s_fd, "publications", must=False)
    if publications_fd is None:
        try:
            os.mkdir("publications", dir_fd=s_fd)
            os.fsync(s_fd)
        except OSError as exc:
            raise StagingError(
                f"cannot create publications dir: {type(exc).__name__}") from exc
        publications_fd = _open_dir_in(s_fd, "publications", must=True)
        assert publications_fd is not None
    stack.callback(os.close, publications_fd)
    pub_pid_fd = _open_dir_in(publications_fd, pid, must=False)
    if pub_pid_fd is None:
        os.mkdir(pid, dir_fd=publications_fd)
        os.fsync(publications_fd)
        pub_pid_fd = _open_dir_in(publications_fd, pid, must=True)
        assert pub_pid_fd is not None
    stack.callback(os.close, pub_pid_fd)

    publication_intent = {
        "schema": _EXISTING_PUBLICATION_INTENT_SCHEMA,
        "proposal_id": pid,
        "relative_path": rel,
        "vault_root_id": list(v_id),
        "stage_root_id": list(s_id),
        "stage_root": stage_path,
        "source": source,
        "proposal": proposal,
        "replaced": {"sha256": _sha(before), "size": len(before),
                     "identity": list(ident)},
        "ownership": klass,
        "approved": bool(approved),
        "state": "replacing",
    }
    existing_intent = _read_file_in(pub_pid_fd, "intent.json")
    if existing_intent is None:
        _atomic_write_in(pub_pid_fd, "intent.json",
                         json.dumps(publication_intent, indent=1).encode() + b"\n")
    else:
        recorded = _parse_json_bytes(existing_intent, "publication intent")
        for field in ("proposal_id", "relative_path", "source", "proposal"):
            if recorded.get(field) != publication_intent.get(field):
                raise IncompleteProposalError(
                    "publication intent changed; evidence preserved")
        # the recorded intent is immutable and authoritative: it holds the
        # identity of the file that was replaced
        publication_intent = recorded

    # a private payload copy outside the vault: the canonical staged
    # proposal is never linked into the vault, so a later edit of the
    # target can never mutate the staged evidence
    payload = _read_file_in(pub_pid_fd, "payload.md")
    if payload is None:
        _atomic_write_in(pub_pid_fd, "payload.md", proposal_bytes)
        payload = proposal_bytes
    if _sha(payload) != proposal["sha256"] or len(payload) != proposal["size"]:
        raise IncompleteProposalError("publication payload changed; evidence preserved")

    parent_fd = _open_parent_dir(v_fd, parts)
    stack.callback(os.close, parent_fd)
    target_name = parts[-1]
    temp_name = f".secondbrain-replace-{pid}"

    # crash replay: the target may ALREADY be the published payload
    if replay:
        fd = os.open(target_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=parent_fd)
        try:
            new_ident = list(_stable_id(os.fstat(fd)))
        finally:
            os.close(fd)
    else:
        new_ident = list(_atomic_replace_in(parent_fd, target_name, payload,
                                            temp_name))

    published = {
        "schema": _EXISTING_PUBLICATION_MANIFEST_SCHEMA,
        "proposal_id": pid,
        "relative_path": rel,
        "vault_root_id": list(v_id),
        "stage_root_id": list(s_id),
        "stage_root": stage_path,
        "source": source,
        "proposal": proposal,
        "replaced": publication_intent["replaced"],
        "published": {"sha256": proposal["sha256"],
                      "size": proposal["size"],
                      "identity": new_ident},
        "backup": {"sha256": _sha(backup_bytes), "size": len(backup_bytes)},
        "ownership": klass,
        "approved": bool(approved),
        "state": "replaced",
    }
    if _read_file_in(pub_pid_fd, "manifest.json") is None:
        _atomic_write_in(pub_pid_fd, "manifest.json",
                         json.dumps(published, indent=1).encode() + b"\n")

    # the VAULT-SIDE records: the owned-output manifest and the promotion
    # journal live inside the vault, so they are backed up with it.  They
    # are written only by an actual (approved) promotion.
    try:
        import vault_journal
        vault_journal.record_promotion(
            vault_root, proposal_id=pid, relative_path=rel,
            new_sha256=published["published"]["sha256"],
            old_sha256=published["replaced"]["sha256"],
            backup_sha256=published["backup"]["sha256"],
            approved=bool(approved))
    except Exception as exc:  # noqa: BLE001 -- the promotion already happened
        raise StagingError(
            f"the vault-side promotion journal could not be written: "
            f"{type(exc).__name__}") from exc
    return published


def rollback_existing(vault_root: str, stage_root: str,
                      proposal_id: str) -> dict:
    """Restore the PREPARED backup of a replaced target, atomically.

    The rollback source is the verified backup of the target as it was
    before the replace -- never a copy taken now.  The restore is
    ATOMIC (a fresh file in the target's own directory, fsynced and
    renamed over the target) and the current target must still be the
    published payload: a file edited after the replace is NOT overwritten
    by a rollback.

    The rollback record is written outside the vault next to the
    publication records.
    """
    with contextlib.ExitStack() as stack:
        v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        pid = _validate_proposal_id(proposal_id)
        _require_marker(s_fd, s_id, stage_root, v_id, vault_root)

        publications_fd = _open_dir_in(s_fd, "publications", must=False)
        if publications_fd is None:
            raise IncompleteProposalError("no publication records for this target")
        stack.callback(os.close, publications_fd)
        pub_pid_fd = _open_dir_in(publications_fd, pid, must=False)
        if pub_pid_fd is None:
            raise IncompleteProposalError("no publication records for this target")
        stack.callback(os.close, pub_pid_fd)
        manifest_bytes = _read_file_in(pub_pid_fd, "manifest.json")
        if manifest_bytes is None:
            raise IncompleteProposalError(
                "the publication is not complete; rollback never invents one")
        published = _parse_json_bytes(manifest_bytes, "publication manifest")
        if published.get("schema") != _EXISTING_PUBLICATION_MANIFEST_SCHEMA:
            raise IncompleteProposalError("publication manifest schema unrecognized")
        rel = published["relative_path"]
        parts = _validate_relative_path(rel)

        preparations_fd = _open_dir_in(s_fd, "preparations", must=False)
        if preparations_fd is None:
            raise IncompleteProposalError("no backup preparation for this target")
        stack.callback(os.close, preparations_fd)
        prep_pid_fd = _open_dir_in(preparations_fd, pid, must=False)
        if prep_pid_fd is None:
            raise IncompleteProposalError("no backup preparation for this target")
        stack.callback(os.close, prep_pid_fd)
        backup_bytes = _read_file_in(prep_pid_fd, "backup.md")
        if backup_bytes is None:
            raise IncompleteProposalError("preparation backup artifact missing")
        if _sha(backup_bytes) != published["backup"]["sha256"] or \
                len(backup_bytes) != published["backup"]["size"]:
            raise IncompleteProposalError(
                "the backup no longer matches the publication record; "
                "evidence preserved")

        state, current, ident = _snapshot_target(v_fd, parts)
        if state != "present" or current is None:
            raise BaseConflictError("the target is no longer present")
        if _sha(current) != published["proposal"]["sha256"]:
            raise BaseConflictError(
                "the target was edited after the replace; a rollback never "
                "overwrites it")

        parent_fd = _open_parent_dir(v_fd, parts)
        stack.callback(os.close, parent_fd)
        target_name = parts[-1]
        new_ident = list(_atomic_replace_in(
            parent_fd, target_name, backup_bytes,
            f".secondbrain-rollback-{pid}"))

        state2, restored, _ident2 = _snapshot_target(v_fd, parts)
        if state2 != "present" or restored is None or \
                _sha(restored) != published["backup"]["sha256"]:
            raise StagingError("the rollback could not be verified")

        record = {
            "schema": _EXISTING_ROLLBACK_SCHEMA,
            "proposal_id": pid,
            "relative_path": rel,
            "vault_root_id": list(v_id),
            "stage_root_id": list(s_id),
            "restored": {"sha256": published["backup"]["sha256"],
                         "size": published["backup"]["size"],
                         "identity": new_ident},
            "replaced": published["published"],
            "state": "rolled-back",
        }
        if _read_file_in(pub_pid_fd, "rollback.json") is None:
            _atomic_write_in(pub_pid_fd, "rollback.json",
                             json.dumps(record, indent=1).encode() + b"\n")
        # the vault-side records: a rollback that is not paired with the
        # manifest would leave the reverted file looking user-edited
        try:
            import vault_journal
            vault_journal.record_rollback(
                vault_root, proposal_id=pid, relative_path=rel,
                restored_sha256=published["backup"]["sha256"],
                replaced_sha256=published["proposal"]["sha256"])
        except Exception as exc:  # noqa: BLE001 -- the rollback already happened
            raise StagingError(
                f"the vault-side rollback journal could not be written: "
                f"{type(exc).__name__}") from exc
        return record


def publish_new(vault_root: str, stage_root: str,
                proposal_id: str) -> dict:
    """Publish ONE NEW target from an accepted ABSENT-target proposal.

    The proposal must already be READY (staged) AND already PREPARED (a
    verified backup preparation) and BOTH must bind an ABSENT target: a
    present/protected legacy target is always refused.  Nothing is
    inferred from equal bytes, titles or model metadata -- only the
    explicit records bind.

    Publication is ATOMIC and NO-OVERWRITE: a private payload copy of the
    verified proposal bytes is created outside the vault and hard-linked
    at the target name.  An existing target is never overwritten, never
    unlinked and never replaced, and the canonical staged proposal is
    never linked (so a later edit of the target can never mutate the
    staged evidence).

    The publication records live outside the vault under
    ``publications/<proposal_id>/``: an immutable intent, the private
    payload and the published manifest (the durable journal record).

    The returned receipt carries the verified target identity and content
    plus every binding.  Crash/replay: an interrupted publication may
    finish only with a full binding verification, and a receipt may be
    completed only when the actual target IS the owned payload inode --
    the same bytes at a different inode is never proof.

    This function never calls prepare_promotion or stage_proposal: it
    never creates or repairs a staged or prepared record, never promotes
    an existing target, never rolls back, never grants ownership and is
    not wired into any default route.
    """
    with contextlib.ExitStack() as stack:
        v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        pid = _validate_proposal_id(proposal_id)
        # the stage root must be initialized and bound to these exact roots
        _require_marker(s_fd, s_id, stage_root, v_id, vault_root)

        proposals_fd = _open_dir_in(s_fd, "proposals", must=True)
        assert proposals_fd is not None
        stack.callback(os.close, proposals_fd)
        pid_fd = _open_dir_in(proposals_fd, pid, must=False)
        if pid_fd is None:
            raise IncompleteProposalError(
                "no staged proposal with this id; publication never creates "
                "one")
        assert pid_fd is not None
        stack.callback(os.close, pid_fd)
        manifest_bytes = _read_file_in(pid_fd, "manifest.json")
        if manifest_bytes is None:
            raise IncompleteProposalError(
                "the proposal is not ready; publication never creates one")
        manifest = _parse_json_bytes(manifest_bytes, "proposal manifest")
        _validate_manifest(manifest, pid)
        rel = manifest["relative_path"]
        parts = _validate_relative_path(rel)

        # bounded cooperating lock, exactly like the staging primitive
        try:
            lock_fd = os.open(".staging.lock",
                              os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                              | os.O_NONBLOCK,
                              0o600, dir_fd=s_fd)
        except OSError as exc:
            raise UnsafePathError(
                f"stage lock refused: {type(exc).__name__}") from exc
        stack.callback(os.close, lock_fd)
        if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
            raise UnsafePathError(
                "stage lock is not a regular file: type refused")
        deadline = time.monotonic() + _LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise StagingError(
                        "stage root lock busy; concurrent publication "
                        "refused") from None
                time.sleep(0.05)
        try:
            return _publish_locked(stack, v_fd, v_id, vault_root, s_fd, s_id,
                                   stage_root, pid, rel, parts)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)


_ROLLBACK_INTENT_SCHEMA = "phase0-rollback-intent/1"
_ROLLBACK_MANIFEST_SCHEMA = "phase0-rollback-manifest/1"
_ROLLBACK_CAPTURING = "capturing"
_ROLLBACK_STATE = "rolled-back"
_RENAME_NOREPLACE = 1


def _rename_noreplace(old_dirfd: int, old_name: str, new_dirfd: int,
                      new_name: str) -> None:
    """Atomic NO-OVERWRITE rename (renameat2 RENAME_NOREPLACE) through
    libc with explicit dir_fds.  An unsupported platform, a cross-device
    path or an occupied destination fails closed: there is NO unsafe
    rename-over, overwrite or unlink fallback.

    The native boundary emits the ordinary os.rename audit event BEFORE
    the libc call, so the same write guard that covers a Python rename
    also covers this native one."""
    sys.audit("os.rename", old_name, new_name, old_dirfd, new_dirfd)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = libc.renameat2
    except (OSError, AttributeError) as exc:
        raise StagingError(
            "atomic no-overwrite rename is unavailable on this platform; "
            "refusing") from exc
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                          ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    result = renameat2(old_dirfd, old_name.encode(), new_dirfd,
                        new_name.encode(), _RENAME_NOREPLACE)
    if result != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), old_name, new_name)


def _unlock_stage_lock(lock_fd: int) -> None:
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _acquire_stage_lock(stack: contextlib.ExitStack, s_fd: int) -> int:
    """The bounded cooperating stage lock -- the SAME lock the accepted
    staging, preparation and publication primitives use.  The descriptor is
    owned by the stack and the lock is released before it is closed."""
    try:
        lock_fd = os.open(".staging.lock",
                          os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                          | os.O_NONBLOCK,
                          0o600, dir_fd=s_fd)
    except OSError as exc:
        raise UnsafePathError(
            f"stage lock refused: {type(exc).__name__}") from exc
    stack.callback(os.close, lock_fd)
    if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
        raise UnsafePathError(
            "stage lock is not a regular file: type refused")
    deadline = time.monotonic() + _LOCK_TIMEOUT_S
    while True:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise StagingError(
                    "stage root lock busy; concurrent rollback refused") from None
            time.sleep(0.05)
    stack.callback(_unlock_stage_lock, lock_fd)
    return lock_fd


def _rewalk_rollback(stage_path: str, stage_id: tuple, rb_fd: int,
                     pid: str, rb_pid_fd: int) -> None:
    """Re-walk the CURRENT rollback directory by literal nofollow path and
    compare it with the HELD descriptor."""
    fd, _current_id = _component_open(stage_path, "stage_root")
    try:
        if _dir_id(os.fstat(fd)) != stage_id:
            raise StagingError(
                "stage root replaced/renamed since rollback; refusing")
        opened = _open_dir_in(fd, "rollbacks", must=True)
        assert opened is not None
        try:
            if _dir_id(os.fstat(opened)) != _dir_id(os.fstat(rb_fd)):
                raise StagingError(
                    "current rollbacks directory differs from the held one; "
                    "refusing")
            opened_pid = _open_dir_in(opened, pid, must=True)
            assert opened_pid is not None
            try:
                if _dir_id(os.fstat(opened_pid)) \
                        != _dir_id(os.fstat(rb_pid_fd)):
                    raise StagingError(
                        "current rollback directory differs from the held "
                        "one; refusing")
            finally:
                os.close(opened_pid)
        finally:
            os.close(opened)
    finally:
        os.close(fd)


def _load_publication_records(pub_pid_fd: int, pid: str, rel: str,
                              v_id: tuple, s_id: tuple, stage_path: str,
                              source: dict, prepared: dict, proposal: dict
                              ) -> "tuple[dict, dict, dict, dict]":
    """The IMMUTABLE publication evidence of an accepted publication: the
    intent, the published receipt and the private payload.  The returned
    hashes are computed from the SAME validated bytes."""
    intent_bytes = _read_file_in(pub_pid_fd, "intent.json")
    manifest_bytes = _read_file_in(pub_pid_fd, "manifest.json")
    if intent_bytes is None or manifest_bytes is None:
        raise IncompleteProposalError("publication records missing")
    intent = _parse_json_bytes(intent_bytes, "publication intent")
    receipt = _parse_json_bytes(manifest_bytes, "publication manifest")
    if intent.get("schema") != _PUBLICATION_INTENT_SCHEMA:
        raise IncompleteProposalError(
            "publication intent schema unrecognized")
    if intent.get("state") != _PUBLICATION_PENDING:
        raise IncompleteProposalError(
            "publication intent state is not publishing")
    if receipt.get("schema") != _PUBLICATION_MANIFEST_SCHEMA:
        raise IncompleteProposalError(
            "publication manifest schema unrecognized")
    if receipt.get("state") != _PUBLICATION_STATE:
        raise IncompleteProposalError(
            "publication state is not published")
    for field in ("proposal_id", "vault_root_id", "stage_root_id",
                  "stage_root", "relative_path", "source", "prepared",
                  "proposal", "base"):
        if intent.get(field) != receipt.get(field):
            raise IncompleteProposalError(
                f"publication intent/manifest binding mismatch: {field}")
    if receipt.get("proposal_id") != pid:
        raise StagingError("publication proposal id binding mismatch")
    if receipt.get("relative_path") != rel:
        raise StagingError("publication relative path binding mismatch")
    if list(receipt.get("vault_root_id", [])) != list(v_id):
        raise BaseConflictError("vault root replaced since publication")
    if list(receipt.get("stage_root_id", [])) != list(s_id):
        raise StagingError("stage root replaced since publication")
    if receipt.get("stage_root") != stage_path:
        raise StagingError("stage root renamed since publication")
    if receipt.get("source") != source:
        raise IncompleteProposalError(
            "publication was made from different source records")
    if receipt.get("prepared") != prepared:
        raise IncompleteProposalError(
            "publication was made from different preparation records")
    if receipt.get("proposal") != proposal:
        raise IncompleteProposalError(
            "publication binds different proposal content")
    if receipt.get("base") != {"state": "absent"}:
        raise BaseConflictError("the published base is not absent")
    payload_meta = receipt.get("payload")
    if not isinstance(payload_meta, dict):
        raise IncompleteProposalError(
            "publication payload binding malformed")
    if payload_meta.get("sha256") != proposal["sha256"] \
            or payload_meta.get("size") != proposal["size"]:
        raise IncompleteProposalError(
            "publication payload does not bind the canonical proposal")
    if intent.get("payload") != payload_meta:
        raise IncompleteProposalError(
            "publication intent/receipt payload binding mismatch")
    # Validate the actual private payload inode as well as its bytes; an
    # equal-byte replacement is not the immutable publication evidence.
    _verify_published_target(pub_pid_fd, "payload.md",
                             payload_meta.get("identity", []),
                             proposal["sha256"], proposal["size"])
    target = receipt.get("target")
    if not isinstance(target, dict):
        raise IncompleteProposalError("publication receipt target malformed")
    computed = {"intent_sha256": _sha(intent_bytes),
                "manifest_sha256": _sha(manifest_bytes)}
    return intent, receipt, payload_meta, computed


def _verify_capture(rb_pid_fd: int, expected_identity: list[int],
                    expected_sha: str, expected_size: int) -> dict:
    """The captured file must be the EXACT owned inode with the exact
    expected bytes.  The identity read from the descriptor must equal the
    CURRENT path identity, so bytes read through an old descriptor can
    never be bound to a replaced capture."""
    try:
        fd = os.open("captured.md", os.O_RDONLY | os.O_NOFOLLOW
                     | os.O_NONBLOCK, dir_fd=rb_pid_fd)
    except OSError as exc:
        raise IncompleteProposalError(
            f"rollback capture unreadable: {type(exc).__name__}") from exc
    try:
        data, fd_identity = _read_exact(fd)
    finally:
        os.close(fd)
    st = os.stat("captured.md", dir_fd=rb_pid_fd, follow_symlinks=False)
    if list(fd_identity) != list(_vo._identity(st)):
        raise IncompleteProposalError(
            "rollback capture changed while it was verified")
    if _stable_id(st) != expected_identity:
        raise IncompleteProposalError(
            "rollback capture is not the owned inode")
    if _sha(data) != expected_sha or len(data) != expected_size:
        raise IncompleteProposalError(
            "rollback capture content differs")
    return {"sha256": _sha(data), "size": len(data),
            "identity": _stable_id(st)}


def _assert_target_absent(parent_fd: int, target_name: str) -> None:
    """The original path must be absent after a capture: an absent target
    alone is never proof of anything."""
    try:
        os.stat(target_name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise UnsafePathError(
            f"target refused: {type(exc).__name__}") from exc
    raise BaseConflictError(
        "the published target is still present; refusing")


def _restore_capture(rb_pid_fd: int, parent_fd: int, capture_name: str,
                     target_name: str) -> str:
    """Restore a wrongly captured file to its original path WITHOUT
    overwriting anything: when the path is occupied the capture is
    RETAINED and a conflict is recorded instead."""
    try:
        _rename_noreplace(rb_pid_fd, capture_name, parent_fd, target_name)
        return "restored"
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            return "conflict-retained"
        raise StagingError(
            f"restore refused: {exc.strerror}") from exc


def rollback_new(vault_root: str, stage_root: str,
                 proposal_id: str) -> dict:
    """Reversibly capture an existing published NEW output (fixture-only).

    Only an ALREADY published output whose source and prepared base were
    ABSENT can be rolled back.  The source proposal, the preparation
    records, the publication intent, the published receipt and the private
    payload must all be present and intact, and the stage root must be
    initialized and bound; this function never calls a staging,
    preparation or publication writer to create or repair missing evidence.

    The current target must be EXACTLY the accepted published output: its
    stable dev/type/inode AND its bytes AND the receipt's recorded target
    identity must match the accepted publication.  An edited, replaced,
    unexpected or missing target fails closed before any mutation.

    The capture is REVERSIBLE and never destructive: the target is moved
    with an atomic no-overwrite rename (renameat2 RENAME_NOREPLACE) into
    ``rollbacks/<proposal_id>/captured.md`` OUTSIDE the vault, and ALL
    captured bytes are retained in this milestone -- nothing is ever
    deleted.  A pre-check followed by an unlink is never used.

    The immutable rollback intent precedes the capture; a verified rollback
    manifest follows it.  The source, preparation and publication records
    and the immutable rollback intent are FRESHLY re-verified immediately
    BEFORE the mutation and again after the capture; the source parent and
    the capture directory are fsynced at the durable boundaries.  If an
    unexpected file was captured at the exact rename boundary it is
    preserved (restored to the original path when that path is safely
    absent, otherwise retained with a recorded conflict) and the rollback
    fails.

    No ownership is inferred or granted, no default route or CLI exists
    and no legacy-existing target is ever touched.
    """
    with contextlib.ExitStack() as stack:
        v_fd, v_id, s_fd, s_id = _validate_roots(vault_root, stage_root)
        stack.callback(os.close, v_fd)
        stack.callback(os.close, s_fd)
        pid = _validate_proposal_id(proposal_id)
        _require_marker(s_fd, s_id, stage_root, v_id, vault_root)
        # the bounded cooperating stage lock BEFORE any shared record is
        # read or the rollback journal is changed
        _acquire_stage_lock(stack, s_fd)

        # the IMMUTABLE source proposal
        proposals_fd = _open_dir_in(s_fd, "proposals", must=True)
        assert proposals_fd is not None
        stack.callback(os.close, proposals_fd)
        pid_fd = _open_dir_in(proposals_fd, pid, must=True)
        assert pid_fd is not None
        stack.callback(os.close, pid_fd)
        source_intent_bytes = _read_file_in(pid_fd, "intent.json")
        source_manifest_bytes = _read_file_in(pid_fd, "manifest.json")
        if source_intent_bytes is None or source_manifest_bytes is None:
            raise IncompleteProposalError("staged source artifacts missing")
        source_intent = _parse_json_bytes(source_intent_bytes,
                                          "proposal intent")
        source_manifest = _parse_json_bytes(source_manifest_bytes,
                                            "proposal manifest")
        _validate_intent(source_intent)
        _validate_manifest(source_manifest, pid)
        rel = source_manifest["relative_path"]
        proposal_bytes = _verify_source_records(pid_fd, source_intent,
                                                source_manifest, pid, rel)
        proposal = {"sha256": _sha(proposal_bytes),
                    "size": len(proposal_bytes)}
        source = {"intent_sha256": _sha(source_intent_bytes),
                  "manifest_sha256": _sha(source_manifest_bytes)}

        # the IMMUTABLE preparation records
        prep_fd = _open_dir_in(s_fd, "preparations", must=False)
        if prep_fd is None:
            raise IncompleteProposalError(
                "no prepared backup for this proposal")
        assert prep_fd is not None
        stack.callback(os.close, prep_fd)
        prep_pid_fd = _open_dir_in(prep_fd, pid, must=False)
        if prep_pid_fd is None:
            raise IncompleteProposalError(
                "no prepared backup for this proposal")
        assert prep_pid_fd is not None
        stack.callback(os.close, prep_pid_fd)
        _prep_intent, _prep_manifest, prepared = _load_preparation_records(
            prep_pid_fd, pid, rel, v_id, s_id, stage_root, source, proposal)

        # the IMMUTABLE publication evidence
        pub_fd = _open_dir_in(s_fd, "publications", must=False)
        if pub_fd is None:
            raise IncompleteProposalError(
                "no publication for this proposal")
        assert pub_fd is not None
        stack.callback(os.close, pub_fd)
        pub_pid_fd = _open_dir_in(pub_fd, pid, must=False)
        if pub_pid_fd is None:
            raise IncompleteProposalError(
                "no publication for this proposal")
        assert pub_pid_fd is not None
        stack.callback(os.close, pub_pid_fd)
        _pub_intent, receipt, payload_meta, publication = (
            _load_publication_records(pub_pid_fd, pid, rel, v_id, s_id,
                                      stage_root, source, prepared, proposal))

        # the receipt's target must bind the accepted payload and the
        # canonical proposal: the receipt is never ignored
        receipt_target = receipt["target"]
        receipt_identity = receipt_target.get("identity")
        if not isinstance(receipt_identity, list) \
                or len(receipt_identity) != 6:
            raise IncompleteProposalError(
                "publication receipt target identity malformed")
        if list(receipt_identity[:3]) != list(payload_meta["identity"]):
            raise IncompleteProposalError(
                "publication receipt target identity does not match the "
                "bound payload")
        if receipt_target.get("sha256") != proposal["sha256"] \
                or receipt_target.get("size") != proposal["size"]:
            raise IncompleteProposalError(
                "publication receipt target does not bind the canonical "
                "proposal")

        # the target's parent directory (it must already exist)
        parts = _validate_relative_path(rel)
        parent_fd = _open_parent_dir(v_fd, parts)
        stack.callback(os.close, parent_fd)
        target_name = parts[-1]

        # the rollback records
        rb_fd = _open_dir_in(s_fd, "rollbacks", must=False)
        if rb_fd is None:
            try:
                os.mkdir("rollbacks", dir_fd=s_fd)
                os.fsync(s_fd)
            except OSError as exc:
                raise StagingError(
                    f"cannot create rollbacks dir: "
                    f"{type(exc).__name__}") from exc
            rb_fd = _open_dir_in(s_fd, "rollbacks", must=True)
            assert rb_fd is not None
        stack.callback(os.close, rb_fd)
        rb_pid_fd = _open_dir_in(rb_fd, pid, must=False)
        if rb_pid_fd is not None:
            stack.callback(os.close, rb_pid_fd)
        if rb_pid_fd is None:
            try:
                os.mkdir(pid, dir_fd=rb_fd)
                os.fsync(rb_fd)
            except FileExistsError:
                pass
            except OSError as exc:
                raise StagingError(
                    f"cannot create rollback dir: "
                    f"{type(exc).__name__}") from exc
            rb_pid_fd = _open_dir_in(rb_fd, pid, must=True)
            assert rb_pid_fd is not None
            stack.callback(os.close, rb_pid_fd)

        if _path_exists_in(rb_pid_fd, "conflict.json"):
            raise IncompleteProposalError(
                "rollback conflict requires review; all evidence preserved")

        expected_identity = payload_meta["identity"]
        rollback_intent = {
            "schema": _ROLLBACK_INTENT_SCHEMA,
            "state": _ROLLBACK_CAPTURING,
            "proposal_id": pid,
            "vault_root_id": list(v_id),
            "stage_root_id": list(s_id),
            "stage_root": stage_root,
            "relative_path": rel,
            "source": source,
            "prepared": prepared,
            "publication": publication,
            "proposal": proposal,
            "target": {"identity": list(expected_identity),
                       "sha256": proposal["sha256"],
                       "size": proposal["size"]},
            "capture": {"name": "captured.md",
                        "path": f"rollbacks/{pid}/captured.md"},
            "base": {"state": "absent"},
        }
        expected_fields = {
            "schema": _ROLLBACK_MANIFEST_SCHEMA,
            "state": _ROLLBACK_STATE,
            "proposal_id": pid,
            "vault_root_id": list(v_id),
            "stage_root_id": list(s_id),
            "stage_root": stage_root,
            "relative_path": rel,
            "source": source,
            "prepared": prepared,
            "publication": publication,
            "proposal": proposal,
            "target": rollback_intent["target"],
            "base": {"state": "absent"},
        }

        def final_gate() -> None:
            """The FRESH final gate: the literal vault root, the HELD
            target parent, the bound stage/proposal/preparation/
            publication/rollback directories, the stage marker, the
            immutable source/prepared/publication records and the
            immutable rollback intent are ALL re-verified."""
            _publication_gate(v_fd, v_id, vault_root, s_fd, s_id, stage_root,
                              pid, parts, parent_fd, pid_fd, prep_fd,
                              prep_pid_fd, pub_fd, pub_pid_fd, rel, proposal,
                              source, prepared, _pub_intent)
            _rewalk_rollback(stage_root, s_id, rb_fd, pid, rb_pid_fd)
            _revalidate_records(pid_fd, prep_pid_fd, pid, rel, v_id, s_id,
                                stage_root, proposal, source, prepared)
            _i2, _r2, _p2, publication2 = _load_publication_records(
                pub_pid_fd, pid, rel, v_id, s_id, stage_root, source, prepared,
                proposal)
            if publication2 != publication:
                raise IncompleteProposalError(
                    "publication records changed; evidence preserved")
            stored = _load_json_in(rb_pid_fd, "intent.json", "rollback intent")
            if stored != rollback_intent:
                raise IncompleteProposalError(
                    "rollback intent binding mismatch; evidence preserved")
            payload_now = _read_file_in(pub_pid_fd, "payload.md")
            if payload_now is None \
                    or _sha(payload_now) != proposal["sha256"] \
                    or len(payload_now) != proposal["size"]:
                raise IncompleteProposalError(
                    "publication payload does not bind the canonical "
                    "proposal")

        manifest_present = _path_exists_in(rb_pid_fd, "manifest.json")
        intent_present = _path_exists_in(rb_pid_fd, "intent.json")
        capture_present = _path_exists_in(rb_pid_fd, "captured.md")

        if intent_present:
            stored_intent = _load_json_in(rb_pid_fd, "intent.json",
                                          "rollback intent")
            if stored_intent != rollback_intent:
                raise IncompleteProposalError(
                    "rollback intent binding mismatch; evidence preserved")
        else:
            if capture_present or manifest_present:
                raise IncompleteProposalError(
                    "pre-intent rollback artifact present; unverifiable "
                    "interrupted state, evidence preserved")
            # the immutable intent precedes the capture
            _atomic_write_in(rb_pid_fd, "intent.json",
                             json.dumps(rollback_intent, indent=1).encode()
                             + b"\n")

        if manifest_present:
            # A COMPLETED receipt is verified and returned exactly: the
            # SAME final gates run, the capture and the original path's
            # absence are checked and NOTHING is rewritten.
            rollback_manifest = _load_json_in(rb_pid_fd, "manifest.json",
                                              "rollback manifest")
            for field, value in expected_fields.items():
                if rollback_manifest.get(field) != value:
                    raise IncompleteProposalError(
                        f"rollback manifest binding mismatch: {field}")
            final_gate()
            capture = _verify_capture(rb_pid_fd, expected_identity,
                                      proposal["sha256"], proposal["size"])
            if rollback_manifest.get("capture") != capture:
                raise IncompleteProposalError(
                    "rollback manifest capture mismatch; evidence preserved")
            _assert_target_absent(parent_fd, target_name)
            return rollback_manifest

        if capture_present:
            # a crash AFTER the capture: the capture must be the exact
            # owned file and the original path must be absent; the receipt
            # is finished WITHOUT a second capture
            final_gate()
            _verify_capture(rb_pid_fd, expected_identity, proposal["sha256"],
                            proposal["size"])
            _assert_target_absent(parent_fd, target_name)
            os.fsync(parent_fd)
            os.fsync(rb_pid_fd)
        else:
            # the FRESH gate immediately BEFORE the mutation
            final_gate()
            # the current target must be EXACTLY the accepted published
            # output: stable dev/type/inode, the receipt's recorded
            # identity and the bytes
            try:
                target_stat = os.stat(target_name, dir_fd=parent_fd,
                                      follow_symlinks=False)
            except FileNotFoundError:
                raise BaseConflictError(
                    "the published target is missing; refusing") from None
            except OSError as exc:
                raise UnsafePathError(
                    f"target refused: {type(exc).__name__}") from exc
            if _stable_id(target_stat) != expected_identity:
                raise BaseConflictError(
                    "the current target is not the accepted published "
                    "output; refusing")
            if list(_vo._identity(target_stat)) != list(receipt_identity):
                raise BaseConflictError(
                    "the current target identity differs from the accepted "
                    "publication; refusing")
            target_bytes = _read_file_in(parent_fd, target_name)
            if target_bytes is None \
                    or _sha(target_bytes) != proposal["sha256"] \
                    or len(target_bytes) != proposal["size"]:
                raise IncompleteProposalError(
                    "the current target content differs from the accepted "
                    "publication; refusing")

            # ATOMIC NO-OVERWRITE CAPTURE: the target is MOVED (never
            # copied, never deleted) into the rollback directory outside
            # the vault.
            try:
                _rename_noreplace(parent_fd, target_name, rb_pid_fd,
                                  "captured.md")
            except OSError as exc:
                if exc.errno == errno.EEXIST:
                    raise IncompleteProposalError(
                        "the rollback capture already exists; refusing to "
                        "overwrite") from exc
                if exc.errno == errno.EXDEV:
                    raise StagingError(
                        "rollback capture requires the stage root and the "
                        "vault on one filesystem") from exc
                raise StagingError(
                    f"rollback capture refused: {exc.strerror}") from exc
            # durability: BOTH the source parent and the capture directory
            os.fsync(parent_fd)
            os.fsync(rb_pid_fd)
            try:
                _verify_capture(rb_pid_fd, expected_identity,
                                proposal["sha256"], proposal["size"])
            except IncompleteProposalError:
                # an UNEXPECTED file was captured at the rename boundary:
                # it is preserved (restored when the original path is
                # safely absent, otherwise retained) and the rollback fails
                outcome = _restore_capture(rb_pid_fd, parent_fd,
                                           "captured.md", target_name)
                os.fsync(parent_fd)
                os.fsync(rb_pid_fd)
                # Retain the conflict durably; a later invocation must not
                # silently retry a capture after a user-file race.
                conflict = {
                    "schema": "phase0-rollback-conflict/1",
                    "state": "conflict",
                    "proposal_id": pid,
                    "relative_path": rel,
                    "outcome": outcome,
                    "note": "unexpected captured file preserved; review required",
                }
                _atomic_write_in(rb_pid_fd, "conflict.json",
                                 json.dumps(conflict, indent=1).encode()
                                 + b"\n")
                raise IncompleteProposalError(
                    "an unexpected file was captured; preserved as "
                    f"{outcome}") from None
            _assert_target_absent(parent_fd, target_name)

        # FINAL: the same fresh gate after the capture, then the receipt
        final_gate()
        capture = _verify_capture(rb_pid_fd, expected_identity,
                                  proposal["sha256"], proposal["size"])
        _assert_target_absent(parent_fd, target_name)
        os.fsync(parent_fd)
        os.fsync(rb_pid_fd)

        rollback_manifest = dict(expected_fields)
        rollback_manifest["capture"] = capture
        rollback_manifest["created_utc"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        rollback_manifest["note"] = (
            "the published new output was captured (all bytes retained, "
            "nothing deleted); no ownership granted; the source, "
            "preparation and publication records are unchanged")
        if _path_exists_in(rb_pid_fd, "manifest.json"):
            published = _load_json_in(rb_pid_fd, "manifest.json",
                                      "rollback manifest")
            for field, value in expected_fields.items():
                if published.get(field) != value:
                    raise IncompleteProposalError(
                        f"rollback manifest binding mismatch: {field}")
            return published
        _atomic_write_in(rb_pid_fd, "manifest.json",
                         json.dumps(rollback_manifest, indent=1).encode()
                         + b"\n")
        return rollback_manifest


def _identity_list(meta: dict | None) -> list | None:
    """The full file identity in the inspector's order (dev/type/ino/size/
    mtime/ctime) from ONE verified snapshot."""
    if not meta:
        return None
    return [meta["device"], stat.S_IFMT(meta["mode"]), meta["inode"],
            meta["size"], meta["mtime_ns"], meta["ctime_ns"]]


def inspect_target_ownership(vault_root: str, relative_path: str,
                             trusted_commits: list[str]) -> dict:
    """READ-ONLY ownership SNAPSHOT for ONE target path.

    The snapshot composes the accepted helpers: the literal nofollow root
    walk, the accepted relative-path rules, the accepted target snapshot /
    recheck (which also performs an independent literal-path re-walk) and
    the existing read-only inspector.  No traversal, inventory or parser is
    duplicated, nothing is written and a snapshot is NEVER permission to
    overwrite: it reports what is true right now and nothing more.

    The class is one of:

    ``owned``              only when the LATEST commit of the path is an
                            EXPLICITLY supplied trusted commit, the current
                            bytes equal that commit's raw blob EXACTLY, and
                            the file, its parent, the vault root and HEAD
                            are all stable across the inspection;
    ``protected``          everything else that is readable: untracked,
                            empty trust, edited bytes, a later untrusted
                            commit, or a demotion after a change;
    ``protected-unknown``  a symlink, a non-regular file, a read/stat
                            error, a change during the snapshot or a
                            vanished target;
    ``absent``             the target (or its parent) does not exist, as
                            confirmed by FRESH validated root walks against
                            the CURRENT literal path.

    Trusted commits are ALWAYS supplied explicitly and are validated as
    full ids by the existing validator; ownership is never inferred from an
    author, a message or a title.  An empty trust list leaves everything
    protected.  The literal root is validated BEFORE any Git trust, HEAD,
    history or blob query happens.
    """
    if not isinstance(vault_root, str) or not vault_root:
        raise ValueError("vault_root must be a non-empty str")
    if not os.path.isabs(vault_root):
        raise ValueError("vault_root must be an absolute path")
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("relative_path must be a non-empty str")
    if not isinstance(trusted_commits, list) or not all(
            isinstance(cid, str) for cid in trusted_commits):
        raise TypeError("trusted_commits must be a list of str")
    # the accepted path rules: allowed Markdown roots, no traversal, no
    # excluded names -- never broadened to arbitrary resources or config
    parts = _validate_relative_path(relative_path)
    name = parts[-1]
    if _vo.SECRET_FILE.search(name):
        raise UnsafePathError(
            "relative_path contains an excluded/secret name: type excluded")

    with contextlib.ExitStack() as stack:
        # the LITERAL nofollow root validation happens BEFORE any Git
        # trust/HEAD/history/blob query
        v_fd, v_id = _component_open(vault_root, "vault_root")
        stack.callback(os.close, v_fd)
        trusted = _vo.validate_trusted(vault_root, list(trusted_commits))
        head_before = _vo._head(vault_root)

        def snapshot(cls: str, reason: str, digest: str | None = None,
                     meta: dict | None = None,
                     head_after: str | None = None) -> dict:
            return {
                "vault_root": vault_root,
                "vault_root_identity": list(v_id),
                "relative_path": relative_path,
                "class": cls,
                "reason": reason,
                "trusted_commits": list(trusted),
                "head_before": head_before,
                "head_after": head_after,
                "sha256": digest,
                "size": (meta or {}).get("size"),
                "identity": _identity_list(meta),
                "note": ("read-only snapshot; a snapshot is never "
                         "permission to overwrite"),
            }

        # the target observation below the HELD root fd; a missing
        # target/parent is only CURRENT absence when a FRESH literal root
        # walk agrees (the held root may be detached or replaced)
        state = "absent"
        before: bytes | None = None
        ident: tuple | None = None
        for attempt in (0, 1):
            state, before, ident = _snapshot_target(v_fd, parts)
            if state != "absent":
                break
            try:
                _recheck_target(v_fd, v_id, vault_root, parts, state, ident)
            except BaseConflictError:
                if attempt:
                    raise
                fresh_fd, fresh_id = _component_open(vault_root, "vault_root")
                stack.callback(os.close, fresh_fd)
                if fresh_id != v_id:
                    raise BaseConflictError(
                        "vault root replaced during ownership inspection")
                v_fd, v_id = fresh_fd, fresh_id
                continue
            break

        if state == "absent":
            # the parent may still exist (only the final component is
            # missing): a stat boundary decides whether the target appears
            # between the snapshot and the decision
            try:
                probe_fd = _open_parent_dir(v_fd, parts)
            except UnsafePathError:
                probe_fd = None
            if probe_fd is not None:
                stack.callback(os.close, probe_fd)
                try:
                    os.stat(name, dir_fd=probe_fd, follow_symlinks=False)
                    appeared = True
                except FileNotFoundError:
                    appeared = False
                except OSError:
                    appeared = None
                if appeared:
                    state, before, ident = _snapshot_target(v_fd, parts)

        if state == "absent":
            # CURRENT absence is confirmed by a FRESH literal root walk:
            # the held root may be detached or replaced
            for attempt in (0, 1):
                try:
                    _recheck_target(v_fd, v_id, vault_root, parts, state,
                                    ident)
                except BaseConflictError:
                    if attempt:
                        raise
                    fresh_fd, fresh_id = _component_open(vault_root,
                                                         "vault_root")
                    stack.callback(os.close, fresh_fd)
                    if fresh_id != v_id:
                        raise BaseConflictError(
                            "vault root replaced during ownership inspection")
                    v_fd, v_id = fresh_fd, fresh_id
                    state, before, ident = _snapshot_target(v_fd, parts)
                    if state != "absent":
                        break
                    continue
                break
            if state == "absent":
                return snapshot("absent",
                                "target does not exist; confirmed by a fresh "
                                "literal root walk",
                                head_after=_vo._head(vault_root))

        # the parent exists (the snapshot proved it)
        parent_fd = _open_parent_dir(v_fd, parts)
        stack.callback(os.close, parent_fd)

        # a stat boundary on the final component: the file may appear or
        # vanish between the snapshot and the classification
        vanished = False
        try:
            os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            vanished = True
        except OSError:
            vanished = None
        if vanished is True:
            state, before, ident = _snapshot_target(v_fd, parts)
            if state == "absent":
                return snapshot("protected-unknown",
                                "the target vanished during the inspection",
                                head_after=_vo._head(vault_root))

        # the ONE verified snapshot of the file (the digest and the identity
        # come from the SAME read) through the accepted inspector
        blob_cache: dict = {}
        cls, reason, digest, meta = _vo.classify_file(
            vault_root, parent_fd, name, relative_path, trusted, blob_cache)

        # the FINAL HEAD observation, captured ONCE and used for both the
        # decision and the returned snapshot
        head_final = _vo._head(vault_root)

        if cls == "owned":
            if head_before is None or head_final is None:
                cls = "protected"
                reason = ("HEAD evidence unavailable; ownership demoted")
            elif head_final != head_before:
                cls = "protected"
                reason = "HEAD moved during the inspection; ownership demoted"
            else:
                try:
                    # the held file, the literal root and the literal
                    # target path are re-verified together
                    _recheck_target(v_fd, v_id, vault_root, parts, state,
                                    ident)
                    _recheck_parent(vault_root, parent_fd, parts)
                except (StagingError, UnsafePathError) as exc:
                    cls = "protected"
                    reason = (f"the target or its parent changed during the "
                              f"inspection; ownership demoted: "
                              f"{type(exc).__name__}")
        return snapshot(cls, reason, digest, meta, head_after=head_final)
