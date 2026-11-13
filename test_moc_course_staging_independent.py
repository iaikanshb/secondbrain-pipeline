"""Independent observable course-map legacy and cached-staging contracts."""
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import moc


class LegacyCourseContractTests(unittest.TestCase):
    def test_real_collector_sort_body_and_overwrite_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);written=[];target=root/'result.md'
            (root/'z.md').write_text('---\ntype: lecture-moc\ncourse: CS\ntitle: First\ncreated: "2026-01-01"\n---\n\nbody')
            (root/'a.md').write_text('---\ntype: lecture-moc\ncourse: CS\ntitle: Second\ncreated: "2026-02-01"\n---\n\nbody')
            (root/'c.md').write_text('---\ntype: lecture-moc\ncourse: OTHER\ntitle: Excluded\n---\n')
            (root/'bad.md').write_text('---\nbroken: [\n---\n')
            (root/'plain.md').write_text('no frontmatter')
            def writer(**kw):written.append(kw);target.write_text(kw['body']);return str(target)
            with patch.object(moc.config,'MOCS',str(root)), \
                 patch.object(moc.vault,'write_moc',side_effect=writer), \
                 patch.object(moc.gemini_client,'text_call',side_effect=AssertionError('model')):
                result=moc.build_course_moc('CS','today')
            self.assertEqual(result,str(target));self.assertTrue(target.is_file())
            self.assertEqual(written,[dict(title='CS Course MOC',course='CS',tags=['moc','course-moc'],source='',
                created='today',moc_type='course-moc',body='## CS -- Course Overview\n\nEvery lecture processed for this course, in order:\n\n- [[First]] (2026-01-01)\n- [[Second]] (2026-02-01)',overwrite=True)])

    def test_empty_course_missing_directory_and_no_matching_lectures_skip_writer(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(moc.config,'MOCS',str(root/'missing')),patch.object(moc.vault,'write_moc') as writer:
                self.assertIsNone(moc.build_course_moc('','today'))
                self.assertIsNone(moc.build_course_moc('CS','today'))
            writer.assert_not_called()
            (root/'other.md').write_text('---\ntype: lecture-moc\ncourse: OTHER\n---\n')
            with patch.object(moc.config,'MOCS',str(root)),patch.object(moc.vault,'write_moc') as writer:
                self.assertIsNone(moc.build_course_moc('CS','today'))
            writer.assert_not_called()

    def test_read_error_is_loud_before_writer(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'broken.md').mkdir()
            with patch.object(moc.config,'MOCS',str(root)),patch.object(moc.vault,'write_moc') as writer:
                with self.assertRaises(IsADirectoryError):moc.build_course_moc('CS','today')
            writer.assert_not_called()


class ProjectedCourseBoundaryTests(unittest.TestCase):
    def test_exact_projected_rollup_order_inputs_immutable_no_live_reads(self):
        rows=[dict(title='Later',course='CS',type='lecture-moc',created='2026-02-01'),
              dict(title='First',course='CS',type='lecture-moc',created='2026-01-01'),
              dict(title='Excluded',course='OTHER',type='lecture-moc',created='2026-01-01')]
        before=deepcopy(rows)
        with patch.object(moc.os,'listdir',side_effect=AssertionError('scan')), \
             patch.object(moc.vault,'write_moc',side_effect=AssertionError('write')), \
             patch.object(moc.gemini_client,'text_call',side_effect=AssertionError('model')):
            result=getattr(moc,'prepare_course_moc')('CS','today',rows)
        self.assertEqual(before,rows)
        self.assertEqual(result['body'],'## CS -- Course Overview\n\nEvery lecture processed for this course, in order:\n\n- [[First]] (2026-01-01)\n- [[Later]] (2026-02-01)')
        self.assertEqual(result['source'],'')

    def test_empty_course_still_validates_malformed_projection(self):
        with self.assertRaises((ValueError,TypeError)):
            getattr(moc,'prepare_course_moc')('','today',[{'title':'Incomplete'}])
        self.assertIsNone(getattr(moc,'prepare_course_moc')('','today',[]))


class CachedCourseBoundaryTests(unittest.TestCase):
    def setUp(self):
        import config
        import vault_staging as vs
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        self.root=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.vault=self.root/'vault';self.stage=self.root/'stage';self.vault.mkdir();self.stage.mkdir();self.vs=vs
        for key,value in {'VAULT':self.vault,'NOTES':self.vault/'01-Notes','PRACTICE':self.vault/'04-Practice','MOCS':self.vault/'05-MOCs'}.items():
            self.stack.enter_context(patch.object(config,key,str(value)))
        vs.initialize_stage(str(self.vault),str(self.stage));self.denials=[]
        for obj,name in ((moc.gemini_client,'text_call'),(moc.gemini_client,'json_call'),
                         (moc.vault,'write_moc'),(moc,'build_course_moc'),(moc.vault,'git_commit')):
            self.denials.append(self.stack.enter_context(patch.object(obj,name,side_effect=AssertionError(name))))

    def candidate(self) -> dict:
        return dict(title='CS Course MOC',course='CS',tags=['moc','course-moc'],created='2026-10-21',
            status='clean',moc_type='forged-type',body='  ## Course route\n[[Lecture A]]\n\n',source='forged.pdf',source_page=999)

    def call(self,candidate=None,**kwargs):
        return getattr(moc,'stage_course_moc')(self.candidate() if candidate is None else candidate,
            source_name='',stage_root=str(self.stage),proposal_id='independent-course',**kwargs)

    def snapshot(self):
        return {str(p.relative_to(self.stage)):(p.read_bytes(),p.stat().st_mtime_ns)
            for p in self.stage.rglob('*') if p.is_file() and p.name!='.staging.lock'}

    def test_aggregate_identity_exact_body_replay_and_no_live_calls(self):
        candidate=self.candidate();before=deepcopy(candidate);first=self.call(candidate);snapshot=self.snapshot()
        self.assertEqual(first,self.call(candidate));self.assertEqual(snapshot,self.snapshot());self.assertEqual(before,candidate)
        artifact=next((self.stage/'proposals').glob('*/proposal.md')).read_bytes()
        fm,_=moc.vault._parse_markdown_text('test',artifact.decode())
        self.assertEqual(fm['type'],'course-moc');self.assertFalse(fm.get('source'))
        self.assertNotIn('forged',artifact.decode());self.assertNotIn('source_page',fm)
        self.assertEqual(artifact.split(b'\n---\n\n',1)[1],candidate['body'].encode())
        self.assertEqual(list(self.vault.iterdir()),[])
        for denier in self.denials:denier.assert_not_called()

    def test_changed_candidate_or_invalid_input_retains_evidence(self):
        self.call();snapshot=self.snapshot();candidate=self.candidate();candidate['body']='changed'
        with self.assertRaises(self.vs.StagingError):self.call(candidate)
        self.assertEqual(snapshot,self.snapshot())
        candidate=self.candidate();candidate['body']=object()
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)):self.call(candidate)
        self.assertEqual(snapshot,self.snapshot())


if __name__=='__main__':unittest.main()
