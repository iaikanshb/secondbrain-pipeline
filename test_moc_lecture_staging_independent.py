"""Independent contracts for legacy lecture maps and cached proposal staging."""
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import moc


class LegacyLectureContractTests(unittest.TestCase):
    def test_legacy_read_model_link_completion_write_order_and_real_path(self):
        events=[]; prompts=[]; written=[]
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'lecture.md'
            def opening(title): events.append('read:'+title); return 'opening '+title
            def model(prompt): events.append('model'); prompts.append(prompt); return '## Route\n[[A]] [[Ghost]]'
            def writer(**kwargs):
                events.append('write'); written.append(kwargs);path.write_text(kwargs['body']);return str(path)
            with patch.object(moc,'_opening_line',side_effect=opening), \
                 patch.object(moc.gemini_client,'text_call',side_effect=model), \
                 patch.object(moc.vault,'write_moc',side_effect=writer):
                result=moc.build_lecture_moc('lecture, source.pdf','CS',['A','B','A'],'2026-10-21')
            self.assertEqual(events,['read:A','read:B','model','write'])
            self.assertEqual(prompts,[moc.LECTURE_MOC_PROMPT.format(source_name='lecture, source.pdf',
                notes_desc='- "A" -- opening A\n- "B" -- opening B')])
            self.assertEqual(written,[dict(title='CS - lecture, source MOC',course='CS',
                tags=['moc','lecture-moc'],source='lecture, source.pdf',created='2026-10-21',
                moc_type='lecture-moc',body='## Route\n[[A]] Ghost\n\n### Also from this lecture\n- [[B]]')])
            self.assertEqual(result,str(path));self.assertTrue(path.is_file())

    def test_zero_or_one_distinct_note_never_reads_models_or_writes(self):
        with patch.object(moc,'_opening_line',side_effect=AssertionError('read')) as read, \
             patch.object(moc.gemini_client,'text_call',side_effect=AssertionError('model')) as model, \
             patch.object(moc.vault,'write_moc',side_effect=AssertionError('write')) as writer:
            for titles in ([],['A'],['A','A']):
                self.assertIsNone(moc.build_lecture_moc('lecture.pdf','CS',titles,'today'))
            for action in (read,model,writer):action.assert_not_called()

    def test_opening_read_failure_precedes_model_and_writer(self):
        events=[]
        def opening(title):
            events.append(title)
            if title=='B':raise OSError('offline fixture')
            return 'opening'
        with patch.object(moc,'_opening_line',side_effect=opening), \
             patch.object(moc.gemini_client,'text_call') as model, \
             patch.object(moc.vault,'write_moc') as writer:
            with self.assertRaisesRegex(OSError,'offline fixture'):
                moc.build_lecture_moc('lecture.pdf','CS',['A','B','C'],'today')
            self.assertEqual(events,['A','B']);model.assert_not_called();writer.assert_not_called()


class ProjectedLectureBoundaryTests(unittest.TestCase):
    def test_short_input_still_validates_explicit_projection(self):
        with patch.object(moc,'_opening_line',side_effect=AssertionError('read')), \
             patch.object(moc.gemini_client,'text_call',side_effect=AssertionError('model')):
            with self.assertRaises(ValueError):
                getattr(moc,'prepare_lecture_candidate')('lecture.pdf','CS',[], 'today',opening_lines={'Invented':'extra'})
            with self.assertRaises(TypeError):
                getattr(moc,'prepare_lecture_candidate')('lecture.pdf','CS',['A'],'today',opening_lines='bad')

    def test_projected_inputs_are_immutable_and_reach_exact_prompt(self):
        projections={'B':'cached B','A':'cached A'};before=deepcopy(projections);prompts=[]
        def model(prompt):prompts.append(prompt);return '## Cached route\n[[B]] [[A]]'
        with patch.object(moc,'_opening_line',side_effect=AssertionError('live read')), \
             patch.object(moc.vault,'write_moc',side_effect=AssertionError('writer')), \
             patch.object(moc.gemini_client,'text_call',side_effect=model):
            candidate=getattr(moc,'prepare_lecture_candidate')('lecture.pdf','CS',['A','B','A'],'today',opening_lines=projections)
        self.assertEqual(projections,before)
        self.assertEqual(prompts,[moc.LECTURE_MOC_PROMPT.format(source_name='lecture.pdf',notes_desc='- "A" -- cached A\n- "B" -- cached B')])
        self.assertEqual(candidate['body'],'## Cached route\n[[B]] [[A]]')


class CachedLectureBoundaryTests(unittest.TestCase):
    def setUp(self):
        import config
        import vault_staging as vs
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        self.root=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.vault=self.root/'vault';self.stage=self.root/'stage';self.vault.mkdir();self.stage.mkdir();self.vs=vs
        for key,value in {'VAULT':self.vault,'NOTES':self.vault/'01-Notes',
                          'PRACTICE':self.vault/'04-Practice','MOCS':self.vault/'05-MOCs'}.items():
            self.stack.enter_context(patch.object(config,key,str(value)))
        vs.initialize_stage(str(self.vault),str(self.stage))
        self.denials=[]
        for obj,name in ((moc,'_opening_line'),(moc.gemini_client,'text_call'),
                         (moc.gemini_client,'json_call'),(moc.vault,'write_moc'),(moc.vault,'git_commit')):
            self.denials.append(self.stack.enter_context(patch.object(obj,name,side_effect=AssertionError(name))))

    def candidate(self) -> dict:
        return dict(title='Lecture MOC',course='CS',tags=['moc','lecture-moc'],created='2026-10-21',
            status='clean',moc_type='lecture-moc',body='  ## Route\n[[A]]\n[[B]]\n\n',
            source='forged.pdf',source_page=999)

    def call(self,candidate=None,proposal_id='independent-lecture'):
        return getattr(moc,'stage_lecture_moc')(self.candidate() if candidate is None else candidate,
            source_name='trusted, lecture.pdf',stage_root=str(self.stage),proposal_id=proposal_id)

    def snapshot(self):
        return {str(p.relative_to(self.stage)):(p.read_bytes(),p.stat().st_mtime_ns)
            for p in self.stage.rglob('*') if p.is_file() and p.name!='.staging.lock'}

    def test_cached_replay_exact_body_trusted_label_and_no_live_effects(self):
        candidate=self.candidate();before=deepcopy(candidate)
        first=self.call(candidate);snapshot=self.snapshot();second=self.call(candidate)
        self.assertEqual(first,second);self.assertEqual(snapshot,self.snapshot());self.assertEqual(candidate,before)
        artifact=next((self.stage/'proposals').glob('*/proposal.md')).read_bytes()
        fm,_=moc.vault._parse_markdown_text('test',artifact.decode())
        self.assertEqual(fm['source'],['trusted, lecture.pdf']);self.assertEqual(fm['type'],'lecture-moc')
        self.assertNotIn('forged',artifact.decode());self.assertNotIn('source_page',fm)
        self.assertEqual(artifact.split(b'\n---\n\n',1)[1],candidate['body'].encode())
        self.assertEqual(list(self.vault.iterdir()),[])
        for denier in self.denials:denier.assert_not_called()

    def test_changed_candidate_keeps_ready_evidence(self):
        self.call();snapshot=self.snapshot();candidate=self.candidate();candidate['body']='different'
        with self.assertRaises((ValueError,self.vs.StagingError)):self.call(candidate)
        self.assertEqual(snapshot,self.snapshot())

    def test_invalid_title_body_id_or_marker_cannot_publish(self):
        for field,value in [('title','///'),('body',object())]:
            candidate=self.candidate();candidate[field]=value
            with self.assertRaises((ValueError,TypeError,self.vs.StagingError)):self.call(candidate)
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)):self.call(proposal_id='../bad')
        self.assertEqual([p.name for p in self.stage.iterdir()],['.stage-root-marker.json'])
        (self.stage/'.stage-root-marker.json').unlink()
        with self.assertRaises(self.vs.StagingError):self.call()
        self.assertEqual(list(self.stage.iterdir()),[])


if __name__=='__main__':unittest.main()
