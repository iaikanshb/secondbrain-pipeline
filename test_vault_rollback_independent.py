"""Parent-owned rollback checks against real temporary files and journals."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import vault_staging as vs

PROPOSAL = b'# New note\n\nOriginal canonical bytes.\n'


class RollbackBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.vault, self.stage = root / 'vault', root / 'stage'
        (self.vault / '01-Notes').mkdir(parents=True)
        self.stage.mkdir()
        self.target = self.vault / '01-Notes/N.md'
        self.capture = self.stage / 'rollbacks/new/captured.md'
        vs.initialize_stage(str(self.vault), str(self.stage))
        vs.stage_proposal(str(self.vault), str(self.stage),
                          '01-Notes/N.md', PROPOSAL, 'new')
        vs.prepare_promotion(str(self.vault), str(self.stage), 'new')
        vs.publish_new(str(self.vault), str(self.stage), 'new')

    def rollback(self):
        return getattr(vs, 'rollback_new')(str(self.vault), str(self.stage), 'new')

    def snapshot(self, root):
        return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in root.rglob('*')
                if p.is_file() and p.name != '.staging.lock'}

    def test_rollback_restores_absence_and_retains_exact_owned_inode(self):
        before = self.target.stat()
        sources = {n: self.snapshot(self.stage / n)
                   for n in ('proposals', 'preparations', 'publications')}
        self.assertIsInstance(self.rollback(), dict)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.capture.read_bytes(), PROPOSAL)
        after = self.capture.stat()
        self.assertEqual((before.st_dev, before.st_ino), (after.st_dev, after.st_ino))
        for name, snapshot in sources.items():
            self.assertEqual(self.snapshot(self.stage / name), snapshot)

    def test_user_edit_is_preserved_in_place(self):
        self.target.write_bytes(b'user-owned edit')
        before = self.target.stat()
        with self.assertRaises(vs.StagingError):
            self.rollback()
        self.assertEqual(self.target.read_bytes(), b'user-owned edit')
        self.assertEqual(self.target.stat().st_ino, before.st_ino)
        self.assertFalse(self.capture.exists())

    def test_equal_bytes_at_different_inode_are_not_owned(self):
        replacement = self.vault / 'replacement.md'
        replacement.write_bytes(PROPOSAL)
        self.assertNotEqual(replacement.stat().st_ino, self.target.stat().st_ino)
        replacement.replace(self.target)
        before = self.target.stat()
        with self.assertRaises(vs.StagingError):
            self.rollback()
        self.assertEqual(self.target.stat().st_ino, before.st_ino)
        self.assertEqual(self.target.read_bytes(), PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_successful_replay_does_not_rewrite_evidence(self):
        first = self.rollback()
        before = self.snapshot(self.stage)
        second = self.rollback()
        self.assertEqual(first, second)
        self.assertEqual(self.snapshot(self.stage), before)
        self.assertFalse(self.target.exists())

    def test_missing_publication_receipt_never_recreated(self):
        receipt = self.stage / 'publications/new/manifest.json'
        receipt.unlink()
        with self.assertRaises(vs.StagingError):
            self.rollback()
        self.assertFalse(receipt.exists())
        self.assertEqual(self.target.read_bytes(), PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_tampered_publication_identity_blocks_capture(self):
        receipt = self.stage / 'publications/new/manifest.json'
        doc = json.loads(receipt.read_text())
        doc['target']['identity'][2] += 1
        receipt.write_text(json.dumps(doc))
        with self.assertRaises(vs.StagingError):
            self.rollback()
        self.assertEqual(self.target.read_bytes(), PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_crash_after_capture_recovers_without_losing_bytes(self):
        real_write = vs._atomic_write_in
        failed = []

        def crash_before_receipt(fd, name, data):
            if name == 'manifest.json' and self.capture.exists() and not self.target.exists():
                failed.append(True)
                raise RuntimeError('injected rollback receipt crash')
            return real_write(fd, name, data)

        with patch.object(vs, '_atomic_write_in', side_effect=crash_before_receipt):
            with self.assertRaisesRegex(RuntimeError, 'rollback receipt crash'):
                self.rollback()
        self.assertTrue(failed)
        before = self.capture.stat()
        self.assertEqual(self.capture.read_bytes(), PROPOSAL)
        self.assertIsInstance(self.rollback(), dict)
        self.assertEqual(self.capture.stat().st_ino, before.st_ino)
        self.assertEqual(self.capture.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertFalse(self.target.exists())

    def _inject_after_intent(self, action):
        real=vs._atomic_write_in;triggered=[]
        def write(fd,name,data):
            real(fd,name,data)
            if name=='intent.json' and b'phase0-rollback-intent/1' in data:
                triggered.append(True);action()
        with patch.object(vs,'_atomic_write_in',side_effect=write):
            with self.assertRaises(vs.StagingError):self.rollback()
        self.assertTrue(triggered)

    def test_source_corruption_after_intent_blocks_capture(self):
        self._inject_after_intent(
            lambda:(self.stage/'proposals/new/proposal.md').write_bytes(b'corrupt'))
        self.assertEqual(self.target.read_bytes(),PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_moved_parent_after_intent_blocks_capture_from_detached_parent(self):
        moved=self.vault/'moved-notes'
        def swap():
            (self.vault/'01-Notes').rename(moved)
            (self.vault/'01-Notes').mkdir()
        self._inject_after_intent(swap)
        self.assertEqual((moved/'N.md').read_bytes(),PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_rollback_intent_corruption_before_capture_blocks_mutation(self):
        def corrupt():
            p=self.stage/'rollbacks/new/intent.json'
            doc=json.loads(p.read_text());doc['relative_path']='01-Notes/other.md'
            p.write_text(json.dumps(doc))
        self._inject_after_intent(corrupt)
        self.assertEqual(self.target.read_bytes(),PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_publication_intent_payload_must_match_receipt(self):
        p=self.stage/'publications/new/intent.json'
        doc=json.loads(p.read_text());doc['payload']['identity'][2]+=1
        p.write_text(json.dumps(doc))
        with self.assertRaises(vs.StagingError):self.rollback()
        self.assertEqual(self.target.read_bytes(),PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_replaced_equal_bytes_private_payload_blocks_capture(self):
        payload=self.stage/'publications/new/payload.md'
        other=self.stage/'replacement.md';other.write_bytes(PROPOSAL)
        self.assertNotEqual(other.stat().st_ino,payload.stat().st_ino)
        other.replace(payload)
        with self.assertRaises(vs.StagingError):self.rollback()
        self.assertEqual(self.target.read_bytes(),PROPOSAL)
        self.assertFalse(self.capture.exists())

    def test_late_foreign_capture_and_new_occupant_are_retained_with_conflict(self):
        real=vs._rename_noreplace;injected=[]
        def swap(oldfd,old,newfd,new):
            if old=='N.md' and not injected:
                injected.append(True)
                replacement=self.vault/'foreign.md';replacement.write_bytes(b'foreign captured data')
                replacement.replace(self.target)
                real(oldfd,old,newfd,new)
                self.target.write_bytes(b'new occupant')
            else:real(oldfd,old,newfd,new)
        with patch.object(vs,'_rename_noreplace',side_effect=swap):
            with self.assertRaises(vs.StagingError):self.rollback()
        self.assertEqual(self.target.read_bytes(),b'new occupant')
        self.assertEqual(self.capture.read_bytes(),b'foreign captured data')
        conflict=self.stage/'rollbacks/new/conflict.json'
        self.assertTrue(conflict.is_file())
        self.assertIn('conflict',conflict.read_text())
        before=self.snapshot(self.stage)
        with self.assertRaises(vs.StagingError):self.rollback()
        self.assertEqual(before,self.snapshot(self.stage))
        self.assertFalse((self.stage/'rollbacks/new/manifest.json').exists())

    def test_both_directories_fsynced_after_actual_capture_before_receipt(self):
        real=os.fsync;synced=[]
        def sync(fd):
            if self.capture.exists() and not self.target.exists() and not (self.capture.parent/'manifest.json').exists():
                synced.append(os.readlink('/proc/self/fd/'+str(fd)))
            return real(fd)
        with patch.object(vs.os,'fsync',side_effect=sync):self.rollback()
        self.assertIn(str(self.target.parent),synced)
        self.assertIn(str(self.capture.parent),synced)


if __name__ == '__main__':
    unittest.main()
