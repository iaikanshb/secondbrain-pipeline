"""Offline tests for the read-only single-target ownership snapshot.

Real temporary Git roots and real commits with an isolated environment
(fixed /usr/bin/git, no global/system config, no hooks, no fixtures in the
actual vault or the actual repository).  The inspection never writes, never
calls a model and never mutates Git.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import vault_ownership as vo
import vault_staging as vs

REPO_REL = "01-Notes"


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """A read-only/writable git call with an isolated environment."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(repo),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "pipeline",
        "GIT_AUTHOR_EMAIL": "pipeline@example.invalid",
        "GIT_COMMITTER_NAME": "pipeline",
        "GIT_COMMITTER_EMAIL": "pipeline@example.invalid",
    }
    return subprocess.run(
        ["/usr/bin/git", "-C", str(repo), "-c", "user.name=pipeline",
         "-c", "user.email=pipeline@example.invalid", *args],
        cwd=str(repo), env=env, capture_output=True, text=True, check=True)


class TargetOwnershipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.repo = self.tree / "vault"
        (self.repo / REPO_REL).mkdir(parents=True)
        git(self.repo, "init")
        git(self.repo, "config", "user.name", "pipeline")
        git(self.repo, "config", "user.email", "pipeline@example.invalid")

        # hard deniers: the inspection must not write, spawn or model
        self.deniers = {}
        import gemini_client
        for name, module, attr in (("text_call", gemini_client, "text_call"),
                                   ("json_call", gemini_client, "json_call")):
            mock_obj = Mock(side_effect=AssertionError(name + " called"))
            self.deniers[name] = mock_obj
            patcher = patch.object(module, attr, mock_obj)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _commit(self, name: str, data: bytes) -> str:
        path = self.repo / REPO_REL / name
        path.write_bytes(data)
        git(self.repo, "add", "--", f"{REPO_REL}/{name}")
        git(self.repo, "commit", "-m", f"add {name}")
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        return head

    def _assert_deniers_untouched(self):
        for name, mock_obj in self.deniers.items():
            self.assertIsNone(mock_obj.call_args, name)

    # ---------- the classification -----------------------------------------

    def test_absent_target_is_reported_absent(self):
        result = vs.inspect_target_ownership(str(self.repo),
                                             f"{REPO_REL}/missing.md", [])
        self.assertEqual(result["class"], "absent")
        self.assertEqual(result["relative_path"], f"{REPO_REL}/missing.md")
        self.assertIsNone(result["sha256"])
        self.assertIsNone(result["identity"])
        self.assertEqual(result["trusted_commits"], [])
        self._assert_deniers_untouched()

    def test_empty_trust_leaves_a_committed_file_protected(self):
        head = self._commit("N.md", b"# note\n")
        result = vs.inspect_target_ownership(str(self.repo),
                                             f"{REPO_REL}/N.md", [])
        self.assertEqual(result["class"], "protected")
        self.assertEqual(result["trusted_commits"], [])
        self.assertIsNotNone(result["sha256"])
        self.assertIn("no trusted commits", result["reason"])
        self.assertEqual(result["head_before"], head)
        self._assert_deniers_untouched()

    def test_untracked_file_is_protected(self):
        (self.repo / REPO_REL / "U.md").write_bytes(b"# untracked\n")
        result = vs.inspect_target_ownership(str(self.repo),
                                             f"{REPO_REL}/U.md", [])
        self.assertEqual(result["class"], "protected")
        self._assert_deniers_untouched()

    def test_exact_trusted_commit_with_binary_and_comma_name_is_owned(self):
        data = b"# note\r\n\x00\x01binary\r\n"
        head = self._commit("A, B.md", data)
        result = vs.inspect_target_ownership(str(self.repo),
                                             f"{REPO_REL}/A, B.md", [head])
        self.assertEqual(result["class"], "owned")
        self.assertEqual(result["trusted_commits"], [head])
        self.assertEqual(result["sha256"], __import__("hashlib").sha256(
            data).hexdigest())
        self.assertEqual(result["size"], len(data))
        self.assertIsNotNone(result["identity"])
        self.assertIsNotNone(result["head_before"])
        self.assertEqual(result["head_before"], result["head_after"])
        self._assert_deniers_untouched()

    def test_edited_bytes_are_protected(self):
        head = self._commit("E.md", b"# note\n")
        (self.repo / REPO_REL / "E.md").write_bytes(b"# edited\n")
        result = vs.inspect_target_ownership(str(self.repo),
                                             f"{REPO_REL}/E.md", [head])
        self.assertEqual(result["class"], "protected")
        self._assert_deniers_untouched()

    def test_a_later_untrusted_commit_is_protected(self):
        head = self._commit("L.md", b"# note\n")
        (self.repo / REPO_REL / "L.md").write_bytes(b"# note v2\n")
        git(self.repo, "add", "--", f"{REPO_REL}/L.md")
        git(self.repo, "commit", "-m", "second")
        result = vs.inspect_target_ownership(str(self.repo),
                                             f"{REPO_REL}/L.md", [head])
        self.assertEqual(result["class"], "protected")
        self._assert_deniers_untouched()

    # ---------- invalid inputs --------------------------------------------

    def test_bad_trusted_ids_and_types_fail_clearly(self):
        with self.assertRaises(Exception):
            vs.inspect_target_ownership(str(self.repo), f"{REPO_REL}/N.md",
                                         ["not-a-commit"])
        with self.assertRaises(Exception):
            vs.inspect_target_ownership(str(self.repo), f"{REPO_REL}/N.md",
                                         ["0" * 40])
        wrong_list: Any = "notalist"
        wrong_items: Any = [123]
        with self.assertRaises(TypeError):
            vs.inspect_target_ownership(str(self.repo), f"{REPO_REL}/N.md",
                                         wrong_list)
        with self.assertRaises(TypeError):
            vs.inspect_target_ownership(str(self.repo), f"{REPO_REL}/N.md",
                                         wrong_items)
        with self.assertRaises(ValueError):
            vs.inspect_target_ownership("relative/path", f"{REPO_REL}/N.md", [])
        with self.assertRaises(ValueError):
            vs.inspect_target_ownership(str(self.repo), "", [])

    # ---------- demotion on change ----------------------------------------

    def test_head_change_during_the_inspection_demotes_ownership(self):
        head = self._commit("H.md", b"# note\n")
        real_head = vo._head
        calls = []

        def moving_head(vault):
            calls.append(vault)
            if len(calls) == 1:
                return real_head(vault)
            return "0" * 40

        with patch.object(vo, "_head", moving_head):
            result = vs.inspect_target_ownership(str(self.repo),
                                                 f"{REPO_REL}/H.md", [head])
        self.assertEqual(result["class"], "protected")
        self.assertIn("HEAD", result["reason"])

    def test_file_change_during_the_inspection_demotes_ownership(self):
        head = self._commit("C.md", b"# note\n")
        real_classify = vo.classify_file

        def classifying(vault, dir_fd, name, rel, trusted, cache):
            # the file changes on disk while it is being classified
            (self.repo / REPO_REL / "C.md").write_bytes(b"# changed\n")
            return real_classify(vault, dir_fd, name, rel, trusted, cache)

        with patch.object(vo, "classify_file", classifying):
            result = vs.inspect_target_ownership(str(self.repo),
                                                 f"{REPO_REL}/C.md", [head])
        self.assertNotEqual(result["class"], "owned")

    # ---------- excluded and unsafe paths ---------------------------------

    def test_excluded_paths_are_refused_before_any_read(self):
        head = self._commit("X.md", b"# note\n")
        for rel in (".git/config", f"{REPO_REL}/.env", f"{REPO_REL}/api_key.md",
                    f"{REPO_REL}/../escape.md", "02-Resources/r.md"):
            with self.subTest(rel=rel):
                with self.assertRaises(vs.UnsafePathError):
                    vs.inspect_target_ownership(str(self.repo), rel, [head])
        self._assert_deniers_untouched()

    def test_symlinked_ancestor_is_refused(self):
        outside = self.tree / "outside"
        outside.mkdir()
        (self.repo / "linked").symlink_to(outside)
        with self.assertRaises(vs.UnsafePathError):
            vs.inspect_target_ownership(str(self.repo),
                                         "linked/01-Notes/N.md", [])

    def test_final_symlink_is_refused_without_being_followed(self):
        head = self._commit("S.md", b"# note\n")
        target = self.repo / REPO_REL / "S.md"
        outside = self.tree / "outside.md"
        outside.write_bytes(b"# outside\n")
        target.unlink()
        target.symlink_to(outside)
        with self.assertRaises(vs.UnsafePathError):
            vs.inspect_target_ownership(str(self.repo),
                                         f"{REPO_REL}/S.md", [head])
        # the symlink was never followed and the outside bytes stay out
        self.assertEqual(outside.read_bytes(), b"# outside\n")

    def test_fifo_target_is_refused_without_hanging(self):
        os.mkfifo(self.repo / REPO_REL / "F.md")
        with self.assertRaises(vs.UnsafePathError):
            vs.inspect_target_ownership(str(self.repo),
                                         f"{REPO_REL}/F.md", [])

    # ---------- hygiene ----------------------------------------------------

    def test_inspection_writes_nothing_and_mutates_no_git_state(self):
        head = self._commit("G.md", b"# note\n")
        before_head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        before = {p.name: p.read_bytes() for p in (self.repo / REPO_REL).iterdir()
                  if p.is_file()}
        vs.inspect_target_ownership(str(self.repo), f"{REPO_REL}/G.md", [head])
        after_head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        after = {p.name: p.read_bytes() for p in (self.repo / REPO_REL).iterdir()
                 if p.is_file()}
        self.assertEqual(before_head, after_head)
        self.assertEqual(before, after)
        self._assert_deniers_untouched()

    def test_descriptor_hygiene_across_repeated_inspections(self):
        head = self._commit("D.md", b"# note\n")
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            vs.inspect_target_ownership(str(self.repo), f"{REPO_REL}/D.md",
                                        [head])
        self.assertLessEqual(len(os.listdir("/proc/self/fd")) - before, 1)


if __name__ == "__main__":
    unittest.main()
