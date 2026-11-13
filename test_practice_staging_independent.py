"""Independent observable checks for practice production and cached staging."""
import datetime
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import practice


class LegacyPracticeContractTests(unittest.TestCase):
    def test_actual_legacy_prompt_links_flags_order_and_real_path(self):
        source = 'quiz, original.pdf'
        transcript = '1(a) Given x=2, find y.\n1(b) Prove the stated bound.\n2. Select A/B.'
        existing = [{'title': 'Bound', 'tags': ['math']}, {'title': 'Other', 'tags': []}]
        body = transcript + '\n[[Bound]] [[Unknown|lost alias]]\n'
        events = []; prompts = []; written = []
        original_date = datetime.date
        class FixedDate(original_date):
            @classmethod
            def today(cls): return cls(2026, 10, 21)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / 'real-practice.md'
            def notes(): events.append('notes'); return deepcopy(existing)
            def courses(): events.append('courses'); return ['CS1']
            def model(prompt):
                events.append('json'); prompts.append(prompt)
                return {'title': 'Quiz', 'body': body, 'course': 'CS1', 'tags': ['exam']}
            def write(**kwargs):
                events.append('write'); written.append(kwargs)
                target.write_text(kwargs['body']); return str(target)
            with patch.object(practice.datetime, 'date', FixedDate), \
                 patch.object(practice.vault, 'existing_notes', side_effect=notes), \
                 patch.object(practice.vault, 'known_courses', side_effect=courses), \
                 patch.object(practice.gemini_client, 'json_call', side_effect=model), \
                 patch.object(practice.vault, 'write_practice', side_effect=write):
                result = practice.file_practice(transcript, source, [1, '2 uncertain'])
            self.assertEqual(events, ['notes', 'courses', 'json', 'write'])
            self.assertEqual(result, str(target)); self.assertTrue(target.is_file())
            self.assertEqual(prompts, [practice.PRACTICE_PROMPT_TEMPLATE.format(
                existing_notes='- Bound -- math\n- Other -- (no tags)', known_courses='CS1',
                source_name=source, transcript=transcript)])
            self.assertEqual({k:v for k,v in written[0].items() if k != 'body'}, dict(
                title='Quiz', course='CS1', tags=['exam'], source=source,
                created='2026-10-21', status='review-needed'))
            self.assertIn(transcript, written[0]['body'])
            self.assertIn('1, 2 uncertain', written[0]['body'])
            self.assertIn('[[Bound]]', written[0]['body'])
            self.assertNotIn('[[Unknown', written[0]['body'])
            self.assertEqual(target.read_text(), written[0]['body'])

    def test_model_failure_never_calls_writer(self):
        with patch.object(practice.vault, 'existing_notes', return_value=[]), \
             patch.object(practice.vault, 'known_courses', return_value=[]), \
             patch.object(practice.gemini_client, 'json_call', side_effect=RuntimeError('offline fixture')), \
             patch.object(practice.vault, 'write_practice') as writer:
            with self.assertRaisesRegex(RuntimeError, 'offline fixture'):
                practice.file_practice('1(a) original', 'paper.pdf', [])
            writer.assert_not_called()


class CachedPracticeBoundaryTests(unittest.TestCase):
    def setUp(self):
        import config
        import vault_staging as vs
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.vault = self.root / 'vault'; self.stage = self.root / 'stage'
        self.vault.mkdir(); self.stage.mkdir(); self.vs = vs
        for key, value in {'VAULT':self.vault, 'NOTES':self.vault/'01-Notes',
                           'PRACTICE':self.vault/'04-Practice', 'MOCS':self.vault/'05-MOCs'}.items():
            self.stack.enter_context(patch.object(config, key, str(value)))
        vs.initialize_stage(str(self.vault), str(self.stage))
        self.denials = []
        for obj, name in ((practice.gemini_client, 'json_call'), (practice.gemini_client, 'text_call'),
                          (practice.vault, 'write_practice'), (practice.vault, 'git_commit')):
            self.denials.append(self.stack.enter_context(patch.object(obj, name,
                side_effect=AssertionError('forbidden ' + name))))

    def candidate(self) -> dict:
        return dict(title='Quiz', course='CS1', tags=['exam'], created='2026-10-21', status='clean',
                    body='  1(a) Given x=2.\n1(b) Prove the bound.\n\n', source='forged.pdf', source_page=999)

    def call(self, candidate=None, **kwargs):
        return getattr(practice, 'stage_practice')(
            self.candidate() if candidate is None else candidate, source_name='trusted, quiz.pdf',
            stage_root=str(self.stage), proposal_id='independent-practice', **kwargs)

    def snapshot(self):
        return {str(p.relative_to(self.stage)):(p.read_bytes(),p.stat().st_mtime_ns)
                for p in self.stage.rglob('*') if p.is_file() and p.name != '.staging.lock'}

    def test_cached_identity_body_replay_and_no_inference(self):
        candidate=self.candidate(); before=deepcopy(candidate)
        first=self.call(candidate); snapshot=self.snapshot(); second=self.call(candidate)
        self.assertEqual(first,second); self.assertEqual(snapshot,self.snapshot())
        self.assertEqual(candidate,before)
        artifact=next((self.stage/'proposals').glob('*/proposal.md')).read_bytes()
        metadata,body=practice.vault._parse_markdown_text('test',artifact.decode())
        self.assertEqual(metadata['source'],['trusted, quiz.pdf'])
        self.assertNotIn('source_page', metadata); self.assertNotIn('forged', artifact.decode())
        self.assertEqual(artifact.split(b'\n---\n\n',1)[1],candidate['body'].encode())
        self.assertEqual(list(self.vault.iterdir()),[])
        for denier in self.denials: denier.assert_not_called()

    def test_changed_cached_content_retains_ready_artifacts(self):
        self.call(); snapshot=self.snapshot()
        candidate=self.candidate(); candidate['body']='different'
        with self.assertRaises((ValueError,self.vs.StagingError)): self.call(candidate)
        self.assertEqual(snapshot,self.snapshot())

    def test_invalid_record_title_source_and_id_publish_nothing(self):
        candidate=self.candidate(); candidate['title']='///'
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)): self.call(candidate)
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)):
            getattr(practice,'stage_practice')([],source_name='paper.pdf',stage_root=str(self.stage),proposal_id='empty')
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)):
            getattr(practice,'stage_practice')(self.candidate(),source_name='   ',stage_root=str(self.stage),proposal_id='blank-source')
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)):
            getattr(practice,'stage_practice')(self.candidate(),source_name='paper.pdf',stage_root=str(self.stage),proposal_id='../bad')
        self.assertEqual([p.name for p in self.stage.iterdir()],['.stage-root-marker.json'])

    def test_bad_body_and_missing_marker_publish_nothing(self):
        candidate=self.candidate(); candidate['body']=object()
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)): self.call(candidate)
        self.assertEqual([p.name for p in self.stage.iterdir()],['.stage-root-marker.json'])
        (self.stage/'.stage-root-marker.json').unlink()
        with self.assertRaises(self.vs.StagingError): self.call()
        self.assertEqual(list(self.stage.iterdir()),[])


if __name__ == '__main__': unittest.main()
