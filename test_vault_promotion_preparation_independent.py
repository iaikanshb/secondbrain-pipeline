"""Independent regressions for immutable readiness and failed-call fd ownership."""
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import vault_staging as vs


class PreparationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);self.vault=root/'vault';self.stage=root/'stage'
        (self.vault/'01-Notes').mkdir(parents=True);self.stage.mkdir()
        (self.vault/'01-Notes/N.md').write_bytes(b'original\r\n')
        vs.initialize_stage(str(self.vault),str(self.stage))
        vs.stage_proposal(str(self.vault),str(self.stage),'01-Notes/N.md',b'candidate','one')
    def prepare(self):return vs.prepare_promotion(str(self.vault),str(self.stage),'one')
    def test_missing_backup_of_published_preparation_fails_without_repair(self):
        self.prepare();directory=self.stage/'preparations/one';backup=directory/'backup.md';backup.unlink()
        before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in directory.iterdir()}
        with self.assertRaises(vs.IncompleteProposalError):self.prepare()
        self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in directory.iterdir()})
        self.assertFalse(backup.exists())
    def test_existing_empty_preparation_failures_do_not_leak_descriptors(self):
        (self.stage/'preparations/one').mkdir(parents=True)
        before=len(os.listdir('/proc/self/fd'))
        for _ in range(5):
            with self.assertRaises(vs.IncompleteProposalError):self.prepare()
        self.assertLessEqual(len(os.listdir('/proc/self/fd'))-before,1)

    def _source_changes_after_backup(self, filename):
        write=vs._atomic_write_in
        def corrupt(fd,name,data):
            write(fd,name,data)
            if name=='backup.md':
                target=(self.stage/'.stage-root-marker.json' if filename=='marker' else self.stage/'proposals/one'/filename)
                if filename=='marker':target.unlink()  # initialized marker is read-only
                target.write_bytes(b'{corrupt')
        with patch.object(vs,'_atomic_write_in',side_effect=corrupt):
            with self.assertRaises(vs.StagingError):self.prepare()
        self.assertFalse((self.stage/'preparations/one/manifest.json').exists())
    def test_source_intent_changed_after_backup_blocks_readiness(self):
        self._source_changes_after_backup('intent.json')
    def test_source_manifest_changed_after_backup_blocks_readiness(self):
        self._source_changes_after_backup('manifest.json')
    def test_initialized_marker_changed_after_backup_blocks_readiness(self):
        self._source_changes_after_backup('marker')
