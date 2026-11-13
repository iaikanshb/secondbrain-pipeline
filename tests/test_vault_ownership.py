"""Tests for the read-only vault ownership inspector (op-debc).

Every case builds a FRESH temporary Git fixture and drives the REAL
inspector code path (no ownership decision is mocked). Git runs as
/usr/bin/git with isolated config; the runner denies everything else.
"""
import importlib.util
import os
import subprocess
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_SPEC = importlib.util.spec_from_file_location(
    "vault_ownership",
    Path(__file__).resolve().parent.parent / "vault_ownership.py")
assert _SPEC is not None and _SPEC.loader is not None
vo = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(vo)

GIT = "/usr/bin/git"
PIPELINE_IDENTITY = ["-c", "user.name=pipeline-bot",
                     "-c", "user.email=pipeline@invalid"]
USER_IDENTITY = ["-c", "user.name=human", "-c", "user.email=human@invalid"]


class Fixture:
    """Fresh throwaway Git repo with isolated config."""

    def __init__(self, root: Path):
        self.repo = root / "repo"
        self.repo.mkdir()
        templates = root / "tpl"
        templates.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_CONFIG_SYSTEM="/dev/null",
                        GIT_TERMINAL_PROMPT="0")
        self.git("init", "--quiet", f"--template={templates}")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@invalid")

    def git(self, *argv: str, identity=None) -> str:
        cmd = [GIT, *(identity or []), "-C", str(self.repo), *argv]
        res = subprocess.run(cmd, capture_output=True, text=True, env=self.env)
        assert res.returncode == 0, res.stderr
        return res.stdout

    def write(self, rel: str, content: str) -> Path:
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        return p

    def pipeline_commit(self, rel: str, content: str) -> str:
        self.write(rel, content)
        self.git("add", "--", rel)
        self.git(*PIPELINE_IDENTITY, "commit", "-q", "-m", "pipeline upload")
        return self.git("rev-parse", "HEAD").strip()


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fx = Fixture(self.root)
        self.out = self.root / "report.json"

    def scan(self, trusted=(), output=None):
        rc = vo.main(["--vault", str(self.fx.repo),
                      "--output", str(output or self.out),
                      *[f"--trusted-commit={t}" for t in trusted]])
        self.assertEqual(rc, 0, "inspector must succeed")
        import json
        return json.loads((output or self.out).read_text())

    def by_path(self, report, rel):
        return next(e for e in report["files"] if e["path"] == rel)

    def test_explicit_trusted_unedited_pipeline_file_is_owned(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "lecture body\n")
        self.fx.write("notes/L2.md", "untracked\n")  # noise
        report = self.scan(trusted=[cid])
        entry = self.by_path(report, "notes/L1.md")
        self.assertEqual(entry["class"], "owned")
        self.assertIn("bytes match", entry["reason"])
        self.assertEqual(entry["sha256"],
                         __import__("hashlib").sha256(
                             b"lecture body\n").hexdigest())
        self.assertEqual(report["counts"]["owned"], 1)

    def test_dirty_edited_and_untracked_are_protected(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "original\n")
        self.fx.write("notes/L1.md", "hand-edited different bytes\n")
        self.fx.write("notes/new.md", "never committed\n")
        report = self.scan(trusted=[cid])
        self.assertEqual(self.by_path(report, "notes/L1.md")["class"],
                         "protected")
        self.assertEqual(self.by_path(report, "notes/new.md")["class"],
                         "protected")
        self.assertEqual(report["counts"]["owned"], 0)

    def test_later_nonpipeline_commit_protects_even_with_identical_bytes(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        # a human later touches the path and restores IDENTICAL bytes
        self.fx.write("notes/L1.md", "temp edit\n")
        self.fx.git("add", "--", "notes/L1.md")
        self.fx.git(*USER_IDENTITY, "commit", "-q", "-m", "manual restore")
        self.fx.write("notes/L1.md", "body\n")  # back to identical bytes
        report = self.scan(trusted=[cid])
        entry = self.by_path(report, "notes/L1.md")
        self.assertEqual(entry["class"], "protected")
        self.assertIn("not a trusted pipeline version", entry["reason"])

    def test_empty_trust_protects_everything_without_git_history_lookups(self):
        self.fx.pipeline_commit("notes/L1.md", "body\n")
        counter = Mock(side_effect=vo._last_commits)
        with patch.object(vo, "_last_commits", counter):
            report = self.scan(trusted=[])
        self.assertEqual(report["counts"]["owned"], 0)
        self.assertEqual(report["trusted_commits"], [])
        self.assertEqual(counter.call_count, 0,
                         "empty trust must skip per-file git lookups")
        regular = [e for e in report["files"]
                   if e["class"] != "excluded-git-internal"]
        self.assertTrue(regular)
        self.assertEqual({e["class"] for e in regular} - {"protected"},
                         set())

    def test_symlinks_and_secrets_are_listed_never_read(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        self.fx.write(".env", "SHOULD_NOT_BE_READ=1")  # secret: never hashed
        self.fx.write("api.key", "SHOULD_NOT_BE_READ")
        (self.fx.repo / "notes" / "link.md").symlink_to(
            self.fx.repo / "notes" / "L1.md")
        hashed = {}

        real_open = vo.os.open

        def spying_open(file, *a, **kw):
            p = os.fsdecode(file)
            if "api.key" in p or Path(p).name == ".env":
                hashed[p] = True
                raise AssertionError("credential open attempted")
            return real_open(file, *a, **kw)

        with patch.object(vo.os, "open", spying_open):
            report = self.scan(trusted=[cid])
        self.assertEqual(self.by_path(report, ".env")["class"],
                         "protected-unread")
        self.assertEqual(self.by_path(report, "api.key")["class"],
                         "protected-unread")
        self.assertEqual(self.by_path(report, "notes/link.md")["class"],
                         "protected-unknown")
        self.assertEqual(self.by_path(report, "notes/link.md")["sha256"], None)
        self.assertEqual(hashed, {}, "credential files must not be opened")
        # sanity: the trusted note is still owned by its bytes
        self.assertEqual(self.by_path(report, "notes/L1.md")["class"],
                         "owned")

    def test_output_inside_vault_is_refused(self):
        rc = vo.main(["--vault", str(self.fx.repo),
                      "--output", str(self.fx.repo / "inside.json")])
        self.assertEqual(rc, 2)
        self.assertFalse((self.fx.repo / "inside.json").exists())

    def test_malformed_or_unknown_trusted_commit_fails_closed(self):
        self.fx.pipeline_commit("notes/L1.md", "body\n")
        for bad in ("short12", "f" * 41, "z" * 40):
            with self.subTest(bad):
                rc = vo.main(["--vault", str(self.fx.repo),
                              "--output", str(self.out),
                              f"--trusted-commit={bad}"])
                self.assertEqual(rc, 2, "must fail closed")


    def test_file_raced_to_fifo_is_never_read(self):
        """FIFO entries are refused, not read: enumeration records them as
        non-regular, and _snapshot_fd on a FIFO fd refuses via S_ISREG
        before any os.read."""
        self.fx.pipeline_commit("notes/L1.md", "body\n")
        fifo_path = self.fx.repo / "notes" / "pipe.fifo"
        os.mkfifo(fifo_path)
        report = vo.scan_vault(str(self.fx.repo), [])
        entry = next(e for e in report["files"]
                     if e["path"] == "notes/pipe.fifo")
        self.assertEqual(entry["class"], "protected-unknown")
        self.assertIn("non-regular", entry["reason"])

        # descriptor-level proof: opened FIFO fd is refused before reading
        fd = os.open(fifo_path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            digest, meta, err = vo._snapshot_fd(fd)
        finally:
            os.close(fd)
        self.assertIsNone(digest)
        self.assertIn("non-regular", err)
        self.assertEqual(meta, {})

    def test_ancestor_symlink_swap_never_reads_outside_secret(self):
        """Replacing the notes/ directory with a symlink to an OUTSIDE
        secret mid-scan must not open/read the secret: traversal holds
        directory descriptors, so the swap is invisible and harmless."""
        outside = self.root / "outside-secret"
        outside.mkdir()
        (outside / "api_keys.txt").write_text("TOPSECRET")
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        real_log = vo._last_commits
        opened = []

        real_open = vo.os.open

        def spy_open(path, *a, **kw):
            p = path if isinstance(path, str) else path
            if "outside-secret" in str(p):
                opened.append(str(p))
            return real_open(path, *a, **kw)

        def log_then_swap(vault, rel, limit=2):
            shutil.rmtree(os.path.join(vault, "notes"))
            os.symlink(str(outside), os.path.join(vault, "notes"))
            return real_log(vault, rel, limit)

        with patch.object(vo, "_last_commits", log_then_swap), \
                patch.object(vo.os, "open", spy_open):
            report = vo.scan_vault(str(self.fx.repo), [cid])
        self.assertEqual(opened, [],
                         "outside secret path must never be opened")
        self.assertEqual((outside / "api_keys.txt").read_text(),
                         "TOPSECRET")
        # the scan finished on the held descriptor view, nothing owned
        self.assertEqual(report["counts"]["owned"], 0)




class AdversarialFixtureTest(unittest.TestCase):
    """Repair-32c7 fixtures: literal history, committed restores, excluded
    directory scopes, boundary races and HEAD loss -- fail-closed proven."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fx = Fixture(self.root)
        self.out = self.root / "report.json"

    def scan(self, trusted=(), output=None):
        rc = vo.main(["--vault", str(self.fx.repo),
                      "--output", str(output or self.out),
                      *[f"--trusted-commit={t}" for t in trusted]])
        self.assertEqual(rc, 0)
        import json
        return json.loads((output or self.out).read_text())

    def by_path(self, report, rel):
        entry = next((e for e in report["files"] if e["path"] == rel), None)
        self.assertIsNotNone(entry, f"missing report entry: {rel}")
        assert entry is not None  # narrowed for type checkers
        return entry

    def test_committed_restore_by_user_still_protects(self):
        # the restore is actually COMMITTED this time (not just rewritten)
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        self.fx.write("notes/L1.md", "temp edit\n")
        self.fx.git("add", "--", "notes/L1.md")
        self.fx.git(*USER_IDENTITY, "commit", "-q", "-m", "manual change")
        self.fx.write("notes/L1.md", "body\n")  # identical restored bytes
        self.fx.git("add", "--", "notes/L1.md")
        self.fx.git(*USER_IDENTITY, "commit", "-q", "-m", "manual restore")
        report = self.scan(trusted=[cid])
        entry = self.by_path(report, "notes/L1.md")
        self.assertEqual(entry["class"], "protected")
        self.assertIn("not a trusted pipeline version", entry["reason"])

    def test_literal_pathspec_bracket_comma_unicode_history(self):
        # a bracket filename is a git pathspec wildcard; a non-literal log
        # query could miss later user commits on it
        rel = "notes/L[1], äußerung.md"
        cid = self.fx.pipeline_commit(rel, "original\n")
        self.fx.write(rel, "changed by user\n")
        self.fx.git("add", "--", rel)
        self.fx.git(*USER_IDENTITY, "commit", "-q", "-m", "user edit")
        report = self.scan(trusted=[cid])
        entry = self.by_path(report, rel)
        self.assertIsNotNone(entry, "unicode/bracket name must be inventoried")
        self.assertEqual(entry["class"], "protected",
                         "later user commit must protect despite wildcards")

    def test_excluded_directory_scopes_recorded_before_pruning(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        (self.fx.repo / ".git Homemade").mkdir(exist_ok=True)
        (self.fx.repo / ".obsidian").mkdir()
        (self.fx.repo / ".obsidian" / "app.json").write_text("{}")
        (self.fx.repo / ".config").mkdir()
        (self.fx.repo / "gemini-keys.txt").write_text("SHOULD_NOT_BE_READ")
        (self.fx.repo / "my_credentials").mkdir()
        (self.fx.repo / "my_credentials" / "a.txt").write_text("x")
        (self.fx.repo / "notes" / "linkdir").symlink_to(
            self.fx.repo / "notes", target_is_directory=True)
        report = self.scan(trusted=[cid])
        self.assertGreaterEqual(report["counts"]["excluded-git-internal"], 1)
        for rel, cls in [(".obsidian/", "protected-unread"),
                         (".config/", "protected-unread"),
                         ("my_credentials/", "protected-unread"),
                         ("notes/linkdir", "protected-unknown")]:
            entry = self.by_path(report, rel)
            self.assertIsNotNone(entry, f"{rel} must be recorded")
            self.assertEqual(entry["class"], cls)
            self.assertEqual(entry["descendants"], "unknown")
        self.assertIsNotNone(self.by_path(report, "gemini-keys.txt"))
        self.assertEqual(
            self.by_path(report, "gemini-keys.txt")["class"],
            "protected-unread")
        # notes/L1.md still owned; directory scopes did not eat it
        self.assertEqual(self.by_path(report, "notes/L1.md")["class"],
                         "owned")

    def test_unknown_valid_hex_commit_fails_closed(self):
        self.fx.pipeline_commit("notes/L1.md", "body\n")
        unknown = "b" * 40  # valid hex40, guaranteed nonexistent here
        rc = vo.main(["--vault", str(self.fx.repo),
                      "--output", str(self.out),
                      f"--trusted-commit={unknown}"])
        self.assertEqual(rc, 2)

    def test_file_change_injected_at_git_boundary_fails_closed(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        real_log = vo._last_commits

        def racing_log(vault, rel, limit=2):
            # mutate the file DURING the git query, after the snapshot:
            # the final-identity check must deny owned
            (Path(vault) / rel).write_text("changed mid-query\n")
            return real_log(vault, rel, limit)

        with patch.object(vo, "_last_commits", racing_log):
            report = self.scan(trusted=[cid])
        entry = self.by_path(report, "notes/L1.md")
        self.assertEqual(entry["class"], "protected-unknown")
        self.assertEqual(report["counts"]["owned"], 0)

    def test_head_disappearance_downgrades_owned_to_unknown(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        real_head = vo._head

        state = {"calls": 0}

        def losing_head(vault):
            state["calls"] += 1
            if state["calls"] >= 2:
                return None  # HEAD gone/unknown by scan end
            return real_head(vault)

        with patch.object(vo, "_head", losing_head):
            report = vo.scan_vault(str(self.fx.repo), [cid])
        entry = next(e for e in report["files"]
                     if e["path"] == "notes/L1.md")
        self.assertEqual(entry["class"], "protected-unknown")
        self.assertTrue(report["head_uncertain_during_scan"])
        self.assertEqual(report["counts"]["owned"], 0)

    def test_preexisting_partial_symlink_cannot_clobber_vault_target(self):
        vault_target = self.fx.repo / "victim.md"
        vault_target.write_text("do not clobber\n")
        victim_link = self.root / "report.json.partial"
        victim_link.symlink_to(vault_target)
        rc = vo.main(["--vault", str(self.fx.repo),
                      "--output", str(self.root / "report.json")])
        self.assertEqual(rc, 0)
        self.assertEqual(vault_target.read_text(), "do not clobber\n",
                         "predictable temp name must not be used")
        self.assertTrue((self.root / "report.json").exists())
        self.assertTrue(victim_link.is_symlink())  # untouched

    def test_same_bytes_mtime_bump_after_snapshot_denies_owned(self):
        """Post-snapshot identity change with IDENTICAL bytes must still
        deny owned: the final dir_fd lstat is compared to the snapshot."""
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        real_log = vo._last_commits

        def log_then_touch(vault, rel, limit=2):
            os.utime(os.path.join(vault, rel), (0, 0))  # same bytes, new mtim
            return real_log(vault, rel, limit)

        with patch.object(vo, "_last_commits", log_then_touch):
            report = vo.scan_vault(str(self.fx.repo), [cid])
        entry = next(e for e in report["files"]
                     if e["path"] == "notes/L1.md")
        self.assertEqual(entry["class"], "protected-unknown")
        self.assertEqual(report["counts"]["owned"], 0)

    def test_binary_and_crlf_trusted_files_owned_exact_bytes(self):
        """Raw-byte identity: binary PDF-ish bytes and CRLF text stay owned
        when the trusted blob matches exactly (no text decoding anywhere)."""
        binary = bytes(range(256)) * 4 + b"%PDF-1.7 fake \x00\xff tail"
        crlf = "line one\r\nline two\r\n"
        self.fx.write("notes/raw.pdf", "")
        (self.fx.repo / "notes/raw.pdf").write_bytes(binary)
        self.fx.git("add", "--", "notes/raw.pdf")
        self.fx.git(*PIPELINE_IDENTITY, "commit", "-q", "-m", "raw binary")
        cid_bin = self.fx.git("rev-parse", "HEAD").strip()
        cid_crlf = self.fx.pipeline_commit("notes/crlf.md", crlf)
        report = self.scan(trusted=[cid_bin, cid_crlf])
        self.assertEqual(self.by_path(report, "notes/raw.pdf")["class"],
                         "owned")
        self.assertEqual(self.by_path(report, "notes/crlf.md")["class"],
                         "owned")
        self.assertEqual(report["counts"]["owned"], 2)

    def test_git_scope_counted_exactly_once(self):
        self.fx.pipeline_commit("notes/L1.md", "body\n")
        report = self.scan(trusted=[])
        records = [e for e in report["files"]
                   if e["class"] == "excluded-git-internal"]
        self.assertEqual(report["counts"]["excluded-git-internal"],
                         len(records),
                         "count must equal actual scope records")
        self.assertEqual(len(records), 1)  # one fixture repo => one .git




    def test_renamed_ancestor_with_symlink_replacement_cannot_remain_owned(self):
        cid = self.fx.pipeline_commit("notes/L1.md", "body\n")
        outside = self.root / "outside"
        outside.mkdir()
        target = outside / "L1.md"
        target.write_bytes(b"OUTSIDE_SENTINEL")
        outside_identity = target.stat()
        real_log, real_open, real_read = vo._last_commits, os.open, os.read
        outside_reads = []
        def checked_open(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) == (outside_identity.st_dev, outside_identity.st_ino):
                outside_reads.append("open")
            return fd
        def checked_read(fd, size):
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) == (outside_identity.st_dev, outside_identity.st_ino):
                outside_reads.append("read")
            return real_read(fd, size)
        def swap(vault, rel, limit=2):
            os.rename(Path(vault) / "notes", self.root / "held")
            os.symlink(outside, Path(vault) / "notes")
            return real_log(vault, rel, limit)
        with patch.object(vo, "_last_commits", swap), \
             patch.object(vo.os, "open", checked_open), \
             patch.object(vo.os, "read", checked_read):
            report = vo.scan_vault(str(self.fx.repo), [cid])
        self.assertEqual(outside_reads, [])
        self.assertEqual(self.by_path(report, "notes/L1.md")["class"], "protected-unknown")
        self.assertEqual(report["counts"]["owned"], 0)


if __name__ == "__main__":
    unittest.main()
