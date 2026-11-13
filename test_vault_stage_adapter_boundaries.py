"""Independent caller-boundary tests for staged Markdown; synthetic files only."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import config
import vault
import vault_staging as vs


class AdapterBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / 'vault'
        self.stage = self.root / 'stage'
        self.vault.mkdir(); self.stage.mkdir()
        for name, value in {'VAULT':self.vault, 'NOTES':self.vault/'01-Notes',
                            'PRACTICE':self.vault/'04-Practice', 'MOCS':self.vault/'05-MOCs'}.items():
            p=patch.object(config,name,str(value));p.start();self.addCleanup(p.stop)
        vs.initialize_stage(str(self.vault),str(self.stage))
    def call(self, **changes):
        args: dict=dict(title='A',course='CS-1',tags=[],source='lecture, 1.pdf',created='2026-10-21',
                  status='clean',body='    indented code\n\n',stage_root=str(self.stage),proposal_id='boundary')
        args.update(changes)
        return vault.stage_markdown('note',**args)
    def no_snapshot(self, error):
        before={p.name:p.read_bytes() for p in self.stage.iterdir()}
        with patch.object(vs,'_snapshot_target',side_effect=AssertionError('target read before validation')) as snapshot:
            with self.assertRaises(error): self.call()
            snapshot.assert_not_called()
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.stage.iterdir()})
    def test_configured_directory_escape_refused_before_target_read(self):
        outside=self.root/'outside';outside.mkdir()
        (outside/'A.md').write_text('private fixture')
        with patch.object(config,'NOTES',str(outside)):
            self.no_snapshot(vs.UnsafePathError)
    def test_excluded_category_path_refused_before_target_read(self):
        with patch.object(config,'NOTES',str(self.vault/'01-Notes'/'.git')):
            self.no_snapshot(vs.UnsafePathError)
    def test_uninitialized_root_refused_before_target_read(self):
        (self.stage/'.stage-root-marker.json').unlink()
        self.no_snapshot(vs.StagingError)
    def test_wrong_vault_binding_refused_before_target_read(self):
        other=self.root/'other';other.mkdir()
        with patch.object(config,'VAULT',str(other)),patch.object(config,'NOTES',str(other/'01-Notes')):
            self.no_snapshot(vs.StagingError)
    def test_stage_inside_vault_refused_before_target_read(self):
        nested=self.vault/'stage';nested.mkdir()
        with patch.object(vs,'_snapshot_target',side_effect=AssertionError('target read')) as snap:
            with self.assertRaises(vs.UnsafePathError): self.call(stage_root=str(nested))
        snap.assert_not_called()
    def test_body_exact_bytes_include_indentation_and_final_newlines(self):
        for i, body in enumerate(('    indented code\n\n', '\n\n $x$\n ', '', 'no final newline')):
            with self.subTest(body=body):
                self.call(body=body,proposal_id=f'body-{i}')
                data=(self.stage/'proposals'/f'body-{i}'/'proposal.md').read_bytes()
                # Split once at the serializer's closing metadata delimiter.
                self.assertEqual(data.split(b'\n---\n\n',1)[1],body.encode())
    def test_blank_label_rejected_without_read_or_artifacts(self):
        for source in (' ', '\t', '\n'):
            with self.subTest(source=source),patch.object(vs,'_snapshot_target',side_effect=AssertionError('target read')) as snap:
                with self.assertRaises(vault.MetadataError):self.call(source=source)
                snap.assert_not_called()
        self.assertEqual([p.name for p in self.stage.iterdir()],['.stage-root-marker.json'])
    def test_present_to_absent_and_absent_to_present_races_fail_before_publication(self):
        notes=self.vault/'01-Notes';notes.mkdir()
        target=notes/'A.md';target.write_text('---\naliases: [Personal]\n---\noriginal')
        real=vs.stage_proposal
        for present in (True,False):
            if present:target.write_text('---\naliases: [Personal]\n---\noriginal')
            elif target.exists():target.unlink()
            def raced(*args,**kwargs):
                if present:target.unlink()
                else:target.write_text('newly created personal note')
                return real(*args,**kwargs)
            with self.subTest(present=present),patch.object(vs,'stage_proposal',side_effect=raced):
                with self.assertRaises(vs.BaseConflictError):self.call(proposal_id=f'race-{present}')
            self.assertFalse((self.stage/'proposals'/f'race-{present}'/'manifest.json').exists())
    def test_existing_practice_and_moc_keep_personal_metadata_and_base_bytes(self):
        for category, directory in (("practice","04-Practice"),("moc","05-MOCs")):
            target=self.vault/directory/'A.md';target.parent.mkdir()
            original=b"---\naliases: [Personal]\ncreated: 2020-01-01\nsources: {personal: [one, two]}\n---\npersonal body\n"
            target.write_bytes(original)
            with self.subTest(category=category):
                receipt=vault.stage_markdown(category,title="A",course="CS",tags=[],source="x, y.pdf",
                    created="2026-01-01",status="clean",body="candidate",stage_root=str(self.stage),proposal_id=category)
                self.assertEqual(receipt["target_state"],"protected")
                artifact=self.stage/'proposals'/category
                self.assertEqual((artifact/'base.md').read_bytes(),original)
                self.assertEqual(target.read_bytes(),original)
                fm,_=vault._parse_markdown_text("fixture",(artifact/'proposal.md').read_text())
                self.assertEqual(fm["aliases"],["Personal"])
                self.assertEqual(fm["sources"],{"personal":["one","two"]})
                self.assertEqual(str(fm["created"]),"2020-01-01")
                self.assertEqual(fm["source"],["x, y.pdf"])
    def test_marker_failure_closes_all_snapshot_root_descriptors(self):
        (self.stage/'.stage-root-marker.json').unlink()
        before=len(os.listdir('/proc/self/fd'))
        for _ in range(12):
            with self.assertRaises(vs.StagingError):self.call()
        self.assertEqual(len(os.listdir('/proc/self/fd')),before)


if __name__=='__main__':unittest.main()
