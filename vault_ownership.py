"""Phase0 step4: READ-ONLY vault ownership inspector (op-debc, repaired d3c0).

Smallest stdlib flat inspector -- NOT a promotion framework and never a
writer. Inventories regular files via DESCRIPTOR-BASED nofollow traversal
(directory fds + openat-style dir_fd opens, so ancestor swaps cannot redirect
reads) and classifies conservatively:

  owned                only with EXPLICIT verified pipeline commit evidence:
                       last commit is a supplied trusted commit AND the
                       snapshot bytes EQUAL that commit's blob bytes exactly
                       (raw bytes, binary and CRLF included; fetched via
                       read-only cat-file, never text-decoded), AND the
                       final stat identity still matches. The Git blob SHA1
                       is Git's own object-id format, not a security hash.
  protected-unknown    symlinks (never followed, file or dir), non-regular
                       files (raced FIFOs etc.), stat/read errors, changes
                       during the snapshot, walk errors, HEAD
                       disappeared/moved while trusted evidence exists
  protected-unread     credential/config files AND directories (.env*,
                       *.key, gemini-keys/gemini_keys, api[_-]?key,
                       credential/secret/token/keyfile, .obsidian, .config)
                       -- recorded with UNKNOWN descendant counts, never
                       entered, read or hashed
  protected            everything else: untracked, missing history, later
                       non-pipeline commits, dirty bytes

Git is READ-ONLY with LITERAL pathspecs and byte-exact subprocess captures
(no text decoding of blob data). Each .git scope is counted exactly once.
Ownership is never inferred from messages/authors. The report is written
atomically to a UNIQUE temp file outside the vault; inside-vault output is
refused. Never imports config/.env or pipeline modules.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HEX40 = re.compile(r"^[0-9a-f]{40}$")
SECRET_FILE = re.compile(
    r"(^\.env|\.env$|\.env\.|\.key$|gemini[-_]keys|api[_-]?key|credential|"
    r"secret|keyfile|(?<!\w)token(?!\w).*(?<!\.md)$)", re.I)
SECRET_DIR = re.compile(
    r"(^\.env|\.env$|\.env\.|\.key$|gemini[-_]keys|api[_-]?key|credential|"
    r"secret|keyfile|^\.obsidian$|^\.config$)", re.I)
GIT_ENV = {
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_LITERAL_PATHSPECS": "1",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_PAGER": "cat",
    "GIT_PAGER_IN_USE": "true",
}
READ_ONLY_GIT = {"log", "rev-parse", "cat-file", "ls-files"}


class OwnershipError(RuntimeError):
    """Fail-closed inspector precondition violation."""


def _git_bytes(vault: str, *argv: str) -> bytes:
    """Read-only git query; RAW byte capture (binary blobs never decoded)."""
    if argv[0] not in READ_ONLY_GIT:
        raise OwnershipError(f"non-read-only git command refused: {argv[0]}")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k != "EDITOR"}
    env.update(GIT_ENV)
    try:
        res = subprocess.run(
            ["/usr/bin/git", "-C", vault, "-c", "core.fsmonitor=false",
             "-c", "core.autocrlf=false", "-c", "core.eol=lf", *argv],
            capture_output=True, timeout=120, env=env)  # bytes, no text=True
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OwnershipError(f"git query failed: {type(exc).__name__}") from exc
    if res.returncode != 0:
        # message only, never blob/secret content
        raise OwnershipError(f"git {argv[0]} failed: "
                             f"{res.stderr.decode('utf-8', 'replace')[:200]}")
    return res.stdout


def _git(vault: str, *argv: str) -> str:
    """Text view (surrogateescape) for non-content queries."""
    return _git_bytes(vault, *argv).decode("utf-8", "surrogateescape")


def validate_trusted(vault: str, trusted: list[str]) -> list[str]:
    """Every supplied ID must be a full hex commit that exists; fail closed."""
    seen: list[str] = []
    for cid in trusted:
        cid = cid.strip().lower()
        if not HEX40.match(cid):
            raise OwnershipError(
                f"trusted commit is not a full 40-hex id: {cid[:8]}...")
        try:
            _git(vault, "rev-parse", "--verify", "--quiet", cid + "^{commit}")
        except OwnershipError as exc:
            raise OwnershipError(
                f"trusted commit does not exist: {cid}") from exc
        if cid not in seen:
            seen.append(cid)
    return seen


def _head(vault: str) -> str | None:
    try:
        return _git(vault, "rev-parse", "HEAD").strip()
    except OwnershipError:
        return None


def _last_commits(vault: str, rel: str, limit: int = 2) -> list[str]:
    try:
        out = _git(vault, "log", "-n", str(limit), "--format=%H",
                   "--", rel)  # GIT_LITERAL_PATHSPECS=1 in env
    except OwnershipError:
        return []
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def _snapshot_fd(fd: int) -> tuple[str | None, dict, str | None]:
    """One stable snapshot from an already-opened descriptor: fstat before
    and after, digest of EXACTLY the bytes read. Non-regular files (e.g. a
    file raced to a FIFO before open) are refused, not read."""
    try:
        st_before = os.fstat(fd)
        if not stat.S_ISREG(st_before.st_mode):
            return None, {}, "non-regular file (possible FIFO/socket)"
        h = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            h.update(chunk)
        st_after = os.fstat(fd)
    except OSError as exc:
        return None, {}, f"read error: {type(exc).__name__}"
    identity = (st_before.st_dev, st_before.st_mode, st_before.st_ino,
                st_before.st_size, st_before.st_mtime_ns,
                st_before.st_ctime_ns)
    after = (st_after.st_dev, st_after.st_mode, st_after.st_ino,
             st_after.st_size, st_after.st_mtime_ns, st_after.st_ctime_ns)
    if identity != after:
        return None, {}, "file changed while snapshotting"
    return (h.hexdigest(),
            {"size": st_after.st_size, "mtime_ns": st_after.st_mtime_ns,
             "inode": st_after.st_ino, "device": st_after.st_dev,
             "ctime_ns": st_after.st_ctime_ns, "mode": st_after.st_mode},
            None)


def _identity(st: os.stat_result) -> tuple:
    """Full stable identity: device, type, ctime included."""
    return (st.st_dev, stat.S_IFMT(st.st_mode), st.st_ino, st.st_size,
            st.st_mtime_ns, st.st_ctime_ns)


def _root_identity_matches(root_fd: int, rel: str, meta: dict) -> bool:
    """Held descriptors prevent outside reads; re-walk from the root to
    verify the reported path still names that snapshot before ownership."""
    parent = os.dup(root_fd)
    try:
        parts = Path(rel).parts
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=parent)
            os.close(parent)
            parent = child
        current = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        expected = (meta["device"], stat.S_IFMT(meta["mode"]), meta["inode"],
                    meta["size"], meta["mtime_ns"], meta["ctime_ns"])
        return _identity(current) == expected
    except OSError:
        return False
    finally:
        os.close(parent)


def _trusted_blob_bytes(vault: str, commit: str, rel: str) -> bytes | None:
    """The trusted commit's blob as EXACT RAW BYTES via read-only
    rev-parse + cat-file (binary PDFs and CRLF preserved bit for bit)."""
    try:
        blob = _git(vault, "rev-parse", "--verify", "--quiet",
                    f"{commit}:{rel}").strip()
        if not blob:
            return None
        return _git_bytes(vault, "cat-file", "blob", blob)
    except OwnershipError:
        return None


def classify_file(vault: str, dir_fd: int, name: str, rel: str,
                  trusted: list[str], blob_cache: dict
                  ) -> tuple[str, str, str | None, dict]:
    """Ownership decision for one entry, opened dir_fd-relative with
    O_NOFOLLOW|O_NONBLOCK so neither the final component nor any ancestor
    can redirect the read. Returns (class, reason, sha256, stat_meta)."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=dir_fd)
    except OSError as exc:
        return "protected-unknown", f"open error: {type(exc).__name__}", \
            None, {}
    try:
        digest, meta, err = _snapshot_fd(fd)
    finally:
        os.close(fd)
    if err is not None:
        return "protected-unknown", err, None, meta
    if not trusted:
        return "protected", "no trusted commits supplied (default)", \
            digest, meta
    commits = _last_commits(vault, rel)
    if not commits:
        return "protected", "no commit history (untracked)", digest, meta
    last = commits[0]
    if last not in trusted:
        return "protected", ("last commit is not a trusted pipeline "
                             "version"), digest, meta
    key = (last, rel)
    if key not in blob_cache:
        blob_cache[key] = _trusted_blob_bytes(vault, last, rel)
    blob = blob_cache[key]
    if blob is None:
        return "protected", "trusted commit lacks the path (ambiguous)", \
            digest, meta
    if digest != hashlib.sha256(blob).hexdigest():
        return "protected", "bytes differ from trusted pipeline version", \
            digest, meta
    # final identity: the dir_fd-relative lstat must still equal the
    # snapshot's full identity (device/type/ctime included)
    try:
        st_final = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return "protected-unknown", "file vanished after snapshot", None, meta
    if _identity(st_final) != (meta["device"], stat.S_IFMT(meta["mode"]),
                               meta["inode"], meta["size"],
                               meta["mtime_ns"], meta["ctime_ns"]):
        return "protected-unknown", "file changed after snapshot", None, meta
    return "owned", (f"last commit {last[:12]} is trusted and snapshot bytes "
                     "match its blob exactly"), digest, meta


def scan_vault(vault: str, trusted: list[str],
               head_start: str | None = None) -> dict:
    """Full read-only inventory via descriptor-based traversal."""
    vault_path = Path(vault).resolve()
    if not vault_path.is_dir():
        raise OwnershipError(f"vault is not a directory: {vault}")
    trusted = validate_trusted(vault, trusted)
    head_before = head_start if head_start is not None else _head(vault)
    entries: list[dict] = []
    blob_cache: dict = {}
    counts = {"owned": 0, "protected": 0, "protected-unknown": 0,
              "protected-unread": 0, "excluded-git-internal": 0,
              "walk-errors": 0}

    def record(rel: str, cls: str, reason: str) -> None:
        entries.append({"path": rel, "class": cls, "reason": reason,
                        "sha256": None, "descendants": "unknown"})

    root_fd = os.open(vault_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    root_stat = os.fstat(root_fd)

    def walk(dir_fd: int, rel_root: str) -> None:
        try:
            entries_iter = os.scandir(dir_fd)
        except OSError as exc:
            counts["walk-errors"] += 1
            record(rel_root + "/", "protected-unknown",
                   f"walk error: {type(exc).__name__}")
            return
        with entries_iter:
            dirs, files = [], []
            for entry in entries_iter:  # names only; no ancestor opens
                rel = os.path.join(rel_root, entry.name) \
                    if rel_root != "." else entry.name
                try:
                    if entry.is_symlink():
                        record(rel, "protected-unknown",
                               "symlink not followed")
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name == ".git":
                            # counted EXACTLY once here; scope record keeps
                            # the unknown-descendant honesty
                            counts["excluded-git-internal"] += 1
                            record(rel + "/", "excluded-git-internal",
                                   "git internals excluded; descendant "
                                   "count unknown")
                        elif SECRET_DIR.search(entry.name):
                            record(rel + "/", "protected-unread",
                                   "credential/config directory not "
                                   "entered; descendant count unknown")
                        else:
                            dirs.append((entry.name, rel))
                    elif entry.is_file(follow_symlinks=False):
                        if SECRET_FILE.search(entry.name):
                            record(rel, "protected-unread",
                                   "credential-looking file not read/hashed")
                        else:
                            files.append((entry.name, rel))
                    else:
                        record(rel, "protected-unknown", "non-regular file")
                except OSError as exc:
                    counts["walk-errors"] += 1
                    record(rel, "protected-unknown",
                           f"walk error: {type(exc).__name__}")
        for name, rel in sorted(files):
            cls, reason, digest, meta = classify_file(
                vault, dir_fd, name, rel, trusted, blob_cache)
            if cls == "owned" and not _root_identity_matches(root_fd, rel, meta):
                cls, reason, digest = ("protected-unknown",
                                       "vault path changed after snapshot", None)
            entries.append({"path": rel, "class": cls, "reason": reason,
                            "sha256": digest, **meta})
        for name, rel in sorted(dirs):
            try:
                sub_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY
                                 | os.O_NOFOLLOW, dir_fd=dir_fd)
            except OSError as exc:
                counts["walk-errors"] += 1
                record(rel + "/", "protected-unknown",
                       f"descendant open error: {type(exc).__name__}")
                continue
            try:
                walk(sub_fd, rel)
            finally:
                os.close(sub_fd)

    try:
        walk(root_fd, ".")
    finally:
        os.close(root_fd)
    try:
        current_root = os.stat(vault_path, follow_symlinks=False)
        root_uncertain = (current_root.st_dev, current_root.st_ino,
                          stat.S_IFMT(current_root.st_mode)) != (
                              root_stat.st_dev, root_stat.st_ino,
                              stat.S_IFMT(root_stat.st_mode))
    except OSError:
        root_uncertain = True
    head_after = _head(vault)
    head_uncertain = (trusted and
                      (head_before is None or head_after is None or
                       head_before != head_after))
    if head_uncertain or root_uncertain:
        for e in entries:
            if e["class"] == "owned":
                e["class"] = "protected-unknown"
                e["reason"] = ("HEAD/root disappeared/moved during scan: "
                               + e["reason"])
    for e in entries:
        if e["class"] == "excluded-git-internal":
            continue  # already counted exactly once at discovery
        counts[e["class"]] = counts.get(e["class"], 0) + 1
    return {
        "schema": "phase0-ownership-inventory/3",
        "vault": str(vault_path),
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                       time.gmtime()),
        "trusted_commits": list(trusted),
        "head_before": head_before,
        "head_after": head_after,
        "head_uncertain_during_scan": bool(head_uncertain),
        "root_uncertain_during_scan": root_uncertain,
        "counts": counts,
        "files": entries,
    }


def write_report(report: dict, out: Path) -> None:
    """Atomic write via a UNIQUE mkstemp file in the output's own directory
    (outside the vault, pre-validated); never a predictable name that a
    preexisting symlink could hijack."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=".ownership-report-", suffix=".tmp", dir=str(out.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp_name, out)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vault", required=True)
    ap.add_argument("--output", required=True,
                    help="report path; must be OUTSIDE the vault")
    ap.add_argument("--trusted-commit", action="append", default=[],
                    metavar="HEX40", help="verified pipeline commit id "
                    "(repeatable; default: NONE -- everything protected)")
    args = ap.parse_args(argv)
    vault = str(Path(args.vault).resolve())
    out = Path(args.output).resolve()
    if not os.path.isdir(vault):
        print(f"error: vault is not a directory: {vault}", file=sys.stderr)
        return 2
    if out == Path(vault) or out.is_relative_to(Path(vault)):
        print("error: output path resolves inside the vault", file=sys.stderr)
        return 2
    if not os.path.isdir(out.parent):
        print(f"error: output directory missing: {out.parent}",
              file=sys.stderr)
        return 2
    try:
        report = scan_vault(vault, args.trusted_commit)
        write_report(report, out)
    except OwnershipError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: cannot write report: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report["counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
