"""Offline tests for the read-only single-target ownership gate + independent real-disk checks."""

import os

import subprocess

import tempfile

import unittest

from pathlib import Path

from typing import Any

from unittest.mock import Mock, patch

import vault_ownership as vo

import vault_staging as vs

import hashlib

import os

import shutil

import tempfile

import unittest

from pathlib import Path

from unittest.mock import patch

import vault_staging as vs

from test_vault_ownership import Fixture


# ---- merged from test_target_ownership.py ----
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



# ---- merged from test_target_ownership_independent.py ----
REL = '01-Notes/Lecture, 1.md'


BODY = b'---\r\ntitle: Lecture\r\n---\r\nexact bytes\x00\r\n'


class TargetOwnershipBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fx = Fixture(self.root)
        self.path = self.fx.repo / REL
        self.path.parent.mkdir()
        self.path.write_bytes(BODY)
        self.fx.git('add', '--', REL)
        self.fx.git('commit', '-q', '-m', 'explicit trusted fixture')
        self.cid = self.fx.git('rev-parse', 'HEAD').strip()

    def inspect(self, trusted=None, rel=REL):
        return getattr(vs, 'inspect_target_ownership')(
            str(self.fx.repo), rel, [self.cid] if trusted is None else trusted)

    def test_explicit_latest_commit_and_exact_bytes_are_owned_snapshot(self):
        result = self.inspect()
        self.assertEqual(result['class'], 'owned')
        self.assertEqual(result['sha256'], hashlib.sha256(BODY).hexdigest())
        self.assertNotIn('authorized', result)
        self.assertEqual(self.path.read_bytes(), BODY)

    def test_empty_trust_and_edit_do_not_inherit_ownership(self):
        self.assertNotEqual(self.inspect([])['class'], 'owned')
        self.path.write_bytes(b'personal change')
        self.assertNotEqual(self.inspect()['class'], 'owned')
        self.assertEqual(self.path.read_bytes(), b'personal change')

    def test_later_untrusted_touch_protects_even_restored_bytes(self):
        self.path.write_bytes(b'changed')
        self.fx.git('add', '--', REL)
        self.fx.git('commit', '-q', '-m', 'later untrusted touch')
        self.path.write_bytes(BODY)
        self.assertNotEqual(self.inspect()['class'], 'owned')

    def test_root_replacement_during_classifier_cannot_return_owned(self):
        original = vs._vo.classify_file
        swapped = []

        def classify(*args, **kwargs):
            result = original(*args, **kwargs)
            if not swapped:
                self.fx.repo.rename(self.root / 'moved-repo')
                self.fx.repo.mkdir()
                swapped.append(True)
            return result

        with patch.object(vs._vo, 'classify_file', side_effect=classify):
            try:
                result = self.inspect()
            except (vs.StagingError, vs._vo.OwnershipError):
                result = {'class': 'protected-unknown'}
        self.assertTrue(swapped)
        self.assertNotEqual(result['class'], 'owned')

    def test_excluded_paths_rejected_before_snapshot_or_hash(self):
        excluded = ['01-Notes/api_key.md', '01-Notes/.env.md',
                    '01-Notes/.obsidian/X.md', '01-Notes/.git/X.md']
        with patch.object(vs, '_snapshot_target', side_effect=AssertionError('excluded target read')), \
             patch.object(vs._vo, '_snapshot_fd', side_effect=AssertionError('excluded target hashed')):
            for rel in excluded:
                with self.subTest(rel=rel):
                    with self.assertRaises((vs.StagingError, vs._vo.OwnershipError)):
                        self.inspect([], rel)

    def test_target_appearing_after_absent_snapshot_cannot_return_absent(self):
        rel = '01-Notes/new.md'
        original = os.stat
        appeared = []

        def observe(path, *args, **kwargs):
            try:
                return original(path, *args, **kwargs)
            except FileNotFoundError:
                if path == 'new.md' and not appeared:
                    appeared.append(True)
                    (self.fx.repo / rel).write_bytes(b'new personal file')
                raise

        with patch.object(os, 'stat', side_effect=observe):
            try:
                result = self.inspect([], rel)
            except (vs.StagingError, vs._vo.OwnershipError):
                result = {'class': 'protected-unknown'}
        self.assertTrue(appeared)
        self.assertNotEqual(result['class'], 'absent')
        self.assertEqual((self.fx.repo / rel).read_bytes(), b'new personal file')

    def test_api_does_not_write_or_create_state(self):
        def snapshot():
            return {str(p.relative_to(self.fx.repo)): (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in self.fx.repo.rglob('*') if p.is_file()}
        before = snapshot()
        with patch.object(vs, '_atomic_write_in', side_effect=AssertionError('journal write')), \
             patch.object(os, 'mkdir', side_effect=AssertionError('mkdir')), \
             patch.object(os, 'write', side_effect=AssertionError('write')), \
             patch.object(os, 'rename', side_effect=AssertionError('rename')):
            self.assertEqual(self.inspect()['class'], 'owned')
        self.assertEqual(before, snapshot())

    def test_final_head_observation_cannot_disagree_with_owned_class(self):
        real=vs._vo._head;calls=[]
        def observe(vault):
            calls.append(True)
            return real(vault) if len(calls)<3 else '0'*40
        with patch.object(vs._vo,'_head',side_effect=observe):
            result=self.inspect()
        if result['head_before'] != result['head_after']:
            self.assertNotEqual(result['class'],'owned')

    def test_missing_head_evidence_cannot_yield_owned(self):
        with patch.object(vs._vo,'_head',return_value=None):
            result=self.inspect()
        self.assertNotEqual(result['class'],'owned')

    def test_absent_parent_in_detached_root_is_not_current_absence(self):
        real=vs._vo._head;swapped=[];rel='01-Notes/missing/N.md'
        def observe(vault):
            value=real(vault)
            if not swapped:
                self.fx.repo.rename(self.root/'moved-repo')
                (self.fx.repo/'01-Notes/missing').mkdir(parents=True)
                (self.fx.repo/rel).write_bytes(b'current personal target')
                swapped.append(True)
            return value
        with patch.object(vs._vo,'_head',side_effect=observe):
            try:result=self.inspect([],rel)
            except (vs.StagingError,vs._vo.OwnershipError):result={'class':'protected-unknown'}
        self.assertTrue(swapped)
        self.assertNotEqual(result['class'],'absent')

    def test_literal_root_validated_before_any_git_trust_query(self):
        alias=self.root/'alias';alias.symlink_to(self.fx.repo,target_is_directory=True)
        with patch.object(vs._vo,'validate_trusted',side_effect=AssertionError('Git reached before root validation')):
            with self.assertRaises(vs.StagingError):
                getattr(vs,'inspect_target_ownership')(str(alias),REL,[self.cid])

    def test_replaced_root_with_same_head_cannot_gain_owned_via_absent_retry(self):
        self.path.unlink()
        real=vs._vo._head;swapped=[]
        def observe(vault):
            value=real(vault)
            if not swapped:
                moved=self.root/'old-repo'
                self.fx.repo.rename(moved)
                shutil.copytree(moved,self.fx.repo)
                self.path.write_bytes(BODY)
                swapped.append(True)
            return value
        with patch.object(vs._vo,'_head',side_effect=observe):
            try:result=self.inspect()
            except (vs.StagingError,vs._vo.OwnershipError):result={'class':'protected-unknown'}
        self.assertTrue(swapped)
        self.assertNotEqual(result['class'],'owned')
        self.assertEqual(self.path.read_bytes(),BODY)
