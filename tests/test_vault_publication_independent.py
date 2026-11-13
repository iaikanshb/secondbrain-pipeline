"""Independent publication checks: never overwrite/adopt another file."""
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import vault_staging as vs

PROPOSED=b'# New note\n\ncanonical staged body\n'


class PublicationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);self.vault=root/'vault';self.stage=root/'stage'
        (self.vault/'01-Notes').mkdir(parents=True);self.stage.mkdir()
        self.target=self.vault/'01-Notes/N.md'
        vs.initialize_stage(str(self.vault),str(self.stage))
        vs.stage_proposal(str(self.vault),str(self.stage),'01-Notes/N.md',PROPOSED,'new')
        vs.prepare_promotion(str(self.vault),str(self.stage),'new')
    def publish(self):return getattr(vs,'publish_new')(str(self.vault),str(self.stage),'new')
    def snapshot(self,root):
        return {str(p.relative_to(root)):(p.read_bytes(),p.stat().st_mtime_ns)
                for p in root.rglob('*') if p.is_file() and p.name!='.staging.lock'}
    def crash_after_link(self):
        real=os.link
        def link(*args,**kwargs):
            result=real(*args,**kwargs)
            if self.target.exists():raise RuntimeError('injected after successful target link')
            return result
        with patch.object(vs.os,'link',side_effect=link):
            with self.assertRaisesRegex(RuntimeError,'injected after successful'):self.publish()
        self.assertEqual(self.target.read_bytes(),PROPOSED)
    def test_existing_even_identical_bytes_remain_protected(self):
        self.target.write_bytes(PROPOSED);before=self.target.stat()
        with self.assertRaises((vs.StagingError,FileExistsError)):self.publish()
        self.assertEqual(self.target.read_bytes(),PROPOSED)
        self.assertEqual(self.target.stat().st_mtime_ns,before.st_mtime_ns)
    def test_target_appearing_at_atomic_link_is_never_overwritten(self):
        real=os.link
        def link(*args,**kwargs):
            self.target.write_bytes(b'personal data')
            return real(*args,**kwargs)
        with patch.object(vs.os,'link',side_effect=link):
            with self.assertRaises((vs.StagingError,FileExistsError)):self.publish()
        self.assertEqual(self.target.read_bytes(),b'personal data')
    def test_cached_replay_rewrites_nothing_and_never_links_twice(self):
        before_source=self.snapshot(self.stage/'proposals');before_prep=self.snapshot(self.stage/'preparations')
        first=self.publish();before=self.snapshot(self.stage);target_stat=self.target.stat()
        with patch.object(vs.os,'link',side_effect=AssertionError('duplicate link')):
            second=self.publish()
        self.assertEqual(first,second);self.assertEqual(before,self.snapshot(self.stage))
        self.assertEqual(self.snapshot(self.stage/'proposals'),before_source)
        self.assertEqual(self.snapshot(self.stage/'preparations'),before_prep)
        self.assertEqual(self.target.stat().st_ino,target_stat.st_ino)
        self.assertEqual(self.target.stat().st_mtime_ns,target_stat.st_mtime_ns)
    def test_post_link_crash_finishes_receipt_without_second_link(self):
        self.crash_after_link();before=self.target.stat()
        with patch.object(vs.os,'link',side_effect=AssertionError('repeated successful link')):
            self.assertIsInstance(self.publish(),dict)
        self.assertEqual(self.target.stat().st_ino,before.st_ino)
        self.assertEqual(self.target.stat().st_mtime_ns,before.st_mtime_ns)
    def test_same_content_replacement_after_crash_is_not_adopted(self):
        self.crash_after_link();old=self.target.stat().st_ino
        self.target.unlink();self.target.write_bytes(PROPOSED)
        self.assertNotEqual(old,self.target.stat().st_ino)
        with self.assertRaises(vs.StagingError):self.publish()
        self.assertEqual(self.target.read_bytes(),PROPOSED)
    def test_editing_published_target_never_changes_canonical_proposal(self):
        self.publish();self.target.write_bytes(b'user edit')
        self.assertEqual((self.stage/'proposals/new/proposal.md').read_bytes(),PROPOSED)
        with self.assertRaises(vs.StagingError):self.publish()
        self.assertEqual(self.target.read_bytes(),b'user edit')


    def _inject_after_publication_intent(self, action):
        real=vs._atomic_write_in;triggered=[]
        def write(fd,name,data):
            real(fd,name,data)
            if name=='intent.json' and b'phase0-publication-intent/1' in data:
                triggered.append(True);action()
        with patch.object(vs,'_atomic_write_in',side_effect=write):
            with self.assertRaises(vs.StagingError):self.publish()
        self.assertTrue(triggered)
    def test_target_parent_replacement_before_link_is_refused(self):
        moved=self.vault/'moved-notes'
        def swap():
            (self.vault/'01-Notes').rename(moved)
            (self.vault/'01-Notes').mkdir()
        self._inject_after_publication_intent(swap)
        self.assertFalse(self.target.exists());self.assertFalse((moved/'N.md').exists())
    def test_source_corruption_after_intent_blocks_target_creation(self):
        self._inject_after_publication_intent(lambda:(self.stage/'proposals/new/proposal.md').write_bytes(b'corrupt'))
        self.assertFalse(self.target.exists())
    def test_tampered_receipt_target_hash_is_not_accepted(self):
        self.publish();receipt=self.stage/'publications/new/manifest.json'
        doc=json.loads(receipt.read_text());doc['target']['sha256']='0'*64;receipt.write_text(json.dumps(doc))
        with self.assertRaises(vs.StagingError):self.publish()
        self.assertEqual(self.target.read_bytes(),PROPOSED)

    def test_intent_corruption_before_link_blocks_publication(self):
        def corrupt():
            intent=self.stage/'publications/new/intent.json'
            doc=json.loads(intent.read_text());doc['relative_path']='01-Notes/other.md'
            intent.write_text(json.dumps(doc))
        self._inject_after_publication_intent(corrupt)
        self.assertFalse(self.target.exists())

    def _inject_after_link_before_receipt(self, action):
        real=os.link;triggered=[]
        def link(*args,**kwargs):
            result=real(*args,**kwargs);triggered.append(True);action();return result
        with patch.object(vs.os,'link',side_effect=link):
            with self.assertRaises(vs.StagingError):self.publish()
        self.assertTrue(triggered)
        self.assertFalse((self.stage/'publications/new/manifest.json').exists())

    def test_parent_replacement_after_link_cannot_produce_success_receipt(self):
        def swap():
            (self.vault/'01-Notes').rename(self.vault/'moved-notes')
            (self.vault/'01-Notes').mkdir()
        self._inject_after_link_before_receipt(swap)
        self.assertFalse(self.target.exists())
        self.assertEqual((self.vault/'moved-notes/N.md').read_bytes(),PROPOSED)

    def test_source_corruption_after_link_cannot_produce_success_receipt(self):
        self._inject_after_link_before_receipt(
            lambda:(self.stage/'proposals/new/proposal.md').write_bytes(b'corrupt'))
        self.assertEqual(self.target.read_bytes(),PROPOSED)


if __name__=='__main__':unittest.main()
