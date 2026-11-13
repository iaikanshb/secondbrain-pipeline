"""Parent-owned ownership checks against isolated real Git/file fixtures."""
import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import vault_staging as vs
from test_vault_ownership import Fixture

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


if __name__ == '__main__':
    unittest.main()
