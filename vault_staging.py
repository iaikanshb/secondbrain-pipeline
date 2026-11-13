"""Phase0 protected OUTSIDE-VAULT proposal staging primitive (repaired d6b6).

Smallest stdlib, flat, no-subprocess staging API. Stages EXACT proposed
bytes durably with immutable base evidence -- NOT promotion, NOT a live
writer, grants no permission. Staged before-bytes are a proposal snapshot,
never a verified pre-promotion backup. Promotion/ownership integration
remain later review gates.

Bounded documented limits: Markdown targets under 01-Notes, 04-Practice,
05-MOCs only; one bounded flock per stage root; manifest schema
phase0-staging-manifest/1; intent schema phase0-staging-intent/1.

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
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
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
        raise StagingError(
            "stage root marker bound to different root identities")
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


def _load_json_in(dir_fd: int, name: str, kind: str) -> dict:
    data = _read_file_in(dir_fd, name)
    if data is None:
        raise IncompleteProposalError(f"{kind} missing")
    try:
        obj = json.loads(data)
    except ValueError as exc:
        raise IncompleteProposalError(
            f"{kind} corrupt: {type(exc).__name__}") from exc
    if not isinstance(obj, dict):
        raise IncompleteProposalError(f"{kind} is not an object")
    return obj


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
