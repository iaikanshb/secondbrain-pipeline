"""Independent observable contract checks for the legacy filing loop."""
import datetime
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import filing


class LegacyFilingContractTests(unittest.TestCase):
    def test_real_filing_keeps_prompt_flags_dedupe_links_order_and_disk_embeddings(self):
        original_date = datetime.date
        class FixedDate(original_date):
            @classmethod
            def today(cls):
                return cls(2026, 10, 21)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); events=[]; emitted=[]; pools=[]; prompts=[]
            existing=[{'title':'Old','tags':['cross-course'],'course':'OTHER'}]
            proposed=[
                {'title':'Proposed: A','body':'[[B]] [[Old]] [[Unreal]]','course':'CS1','tags':['one'],'pages':[1]},
                {'title':'B','body':'terse','course':'CS1','tags':['two'],'pages':[2],'needs_expansion':True},
                {'title':'C','body':'[[Proposed A]]','course':'CS1','tags':[]},
            ]
            source='lecture, original.pdf'
            def json_call(prompt):
                events.append('json');prompts.append(prompt);return deepcopy(proposed)
            def text_call(prompt):
                events.append('expand');return 'expanded [[Proposed A]] [[Unreal]]'
            def resolve(title,body,tags,pool):
                events.append('dedupe:'+title);pools.append(deepcopy(pool))
                return {'Proposed: A':'ExistingA','B':'FinalB','C':'C'}[title]
            def write(**kwargs):
                events.append('write:'+kwargs['title']);emitted.append(deepcopy(kwargs))
                path=root/(kwargs['title']+'.md');path.write_text('merged-on-disk '+kwargs['title'])
                return str(path)
            def index(title,body):
                events.append('embed:'+title)
                self.assertEqual(body,'merged-on-disk '+title)
            with patch.object(filing.datetime,'date',FixedDate), \
                 patch.object(filing.vault,'existing_notes',return_value=existing), \
                 patch.object(filing.vault,'known_courses',return_value=['CS1']), \
                 patch.object(filing.gemini_client,'json_call',side_effect=json_call), \
                 patch.object(filing.gemini_client,'text_call',side_effect=text_call), \
                 patch.object(filing.textbook_index,'has_book_for',return_value=False), \
                 patch.object(filing.dedupe,'resolve_title',side_effect=resolve), \
                 patch.object(filing.vault,'write_note',side_effect=write), \
                 patch.object(filing.embeddings,'reindex_note',side_effect=index):
                result=filing.file_transcript('source transcript',source,['page 1 uncertain','unpaged warning'])
            self.assertEqual(events,['json','dedupe:Proposed: A','expand','dedupe:B','dedupe:C',
                                     'write:ExistingA','embed:ExistingA','write:FinalB','embed:FinalB','write:C','embed:C'])
            self.assertEqual(result,[str(root/(title+'.md')) for title in ('ExistingA','FinalB','C')])
            self.assertTrue(all(isinstance(p,str) and Path(p).is_file() for p in result))
            self.assertEqual(prompts,[filing.FILING_PROMPT_TEMPLATE.format(existing_notes='- Old -- cross-course',
                known_courses='CS1',source_name=source,transcript='source transcript')])
            self.assertEqual([len(p) for p in pools],[1,2,3])
            self.assertEqual(pools[0],existing)
            self.assertEqual([p['title'] for p in pools[2]],['Old','ExistingA','FinalB'])
            self.assertEqual([p['status'] for p in emitted],['review-needed','llm-expanded','review-needed'])
            self.assertEqual([p['source'] for p in emitted],[source]*3)
            self.assertEqual([p['created'] for p in emitted],['2026-10-21']*3)
            self.assertIn('[[FinalB|B]] [[Old]] Unreal',emitted[0]['body'])
            self.assertNotIn('unpaged warning',emitted[0]['body'])
            self.assertIn('Expanded from general knowledge',emitted[1]['body'])
            self.assertIn('[[ExistingA|Proposed A]] Unreal',emitted[1]['body'])
            self.assertIn('unpaged warning',emitted[2]['body'])
            self.assertIn('[[ExistingA|Proposed A]]',emitted[2]['body'])



    def test_later_link_failure_keeps_earlier_write_and_embedding_order(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);events=[]
            proposed=[dict(title="A",body="ok"),dict(title="B",body="bad")]
            original=filing.vault.defuse_invalid_links
            def defuse(body,titles):
                events.append("links:"+body)
                if body=="bad":raise ValueError("later invalid body")
                return original(body,titles)
            def write(**kw):
                events.append("write:"+kw["title"])
                path=root/(kw["title"]+".md");path.write_text(kw["body"]);return str(path)
            with patch.object(filing.vault,"existing_notes",return_value=[]), \
                 patch.object(filing.vault,"known_courses",return_value=[]), \
                 patch.object(filing.gemini_client,"json_call",return_value=proposed), \
                 patch.object(filing.dedupe,"resolve_title",side_effect=lambda title,*a:title), \
                 patch.object(filing.vault,"defuse_invalid_links",side_effect=defuse), \
                 patch.object(filing.vault,"write_note",side_effect=write), \
                 patch.object(filing.embeddings,"reindex_note",side_effect=lambda title,body:events.append("embed:"+title)):
                with self.assertRaises(ValueError):filing.file_transcript("text","src.pdf",[])
            self.assertEqual(events,["links:ok","write:A","embed:A","links:bad"])
            self.assertTrue((root/"A.md").is_file());self.assertFalse((root/"B.md").exists())


class CachedFilingBoundaryTests(unittest.TestCase):
    def setUp(self):
        import config
        import vault_staging as vs
        from contextlib import ExitStack
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        temp=self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root=Path(temp);self.vault=self.root/'vault';self.stage=self.root/'stage'
        self.vault.mkdir();self.stage.mkdir()
        self.config=config;self.vs=vs
        for key, value in {'VAULT':self.vault,'NOTES':self.vault/'01-Notes',
                           'PRACTICE':self.vault/'04-Practice','MOCS':self.vault/'05-MOCs'}.items():
            self.stack.enter_context(patch.object(config,key,str(value)))
        vs.initialize_stage(str(self.vault),str(self.stage))
        self.denials=[]
        for obj,name in ((filing.gemini_client,'json_call'),(filing.gemini_client,'text_call'),
                         (filing.embeddings,'reindex_note'),(filing.vault,'write_note'),
                         (filing.vault,'git_commit')):
            denier=self.stack.enter_context(patch.object(obj,name,side_effect=AssertionError('forbidden '+name)))
            self.denials.append(denier)
    def candidates(self) -> list[dict]:
        return [dict(title='Cached A',course='CS',tags=['one'],created='2026-10-21',status='clean',
                     body='    exact cached content\n\n',source='forged.pdf',source_page=999)]
    def call(self, rows: list[dict] | None=None, **kwargs):
        return getattr(filing,'stage_transcript')(
            self.candidates() if rows is None else rows,source_name='trusted, lecture.pdf',
            stage_root=str(self.stage),proposal_namespace='independent',**kwargs)
    def test_cached_input_and_forged_source_are_not_mutated_or_trusted(self):
        rows=self.candidates();before=deepcopy(rows)
        receipts=self.call(rows)
        self.assertEqual(rows,before)
        self.assertEqual(len(receipts),1)
        proposals=list((self.stage/'proposals').iterdir());self.assertEqual(len(proposals),1)
        artifact=(proposals[0]/'proposal.md').read_bytes()
        fm,unused=filing.vault._parse_markdown_text('test',artifact.decode())
        self.assertEqual(fm['source'],['trusted, lecture.pdf'])
        self.assertNotIn('source_page',fm)
        self.assertNotIn('forged',artifact.decode())
        self.assertEqual(artifact.split(b'\n---\n\n',1)[1],rows[0]['body'].encode())
        self.assertEqual(list(self.vault.iterdir()),[])
        for denier in self.denials:denier.assert_not_called()
    def test_known_invalid_later_candidate_cannot_publish_earlier_candidate(self):
        rows=self.candidates()+[dict(title='Bad',course='CS',tags=[],created='date',status='clean',body=object())]
        with self.assertRaises((ValueError,TypeError,self.vs.StagingError)):self.call(rows)
        self.assertEqual([p.name for p in self.stage.iterdir()],['.stage-root-marker.json'])
        for denier in self.denials:denier.assert_not_called()
    def test_same_cached_inputs_replay_without_cloud_or_artifact_rewrites(self):
        rows=self.candidates();first=self.call(rows)
        before={str(p.relative_to(self.stage)):(p.read_bytes(),p.stat().st_mtime_ns)
                for p in self.stage.rglob('*') if p.is_file() and p.name!='.staging.lock'}
        second=self.call(rows)
        after={str(p.relative_to(self.stage)):(p.read_bytes(),p.stat().st_mtime_ns)
               for p in self.stage.rglob('*') if p.is_file() and p.name!='.staging.lock'}
        self.assertEqual(first,second);self.assertEqual(before,after)
        for denier in self.denials:denier.assert_not_called()
    def test_later_sanitized_empty_title_and_empty_batch_bad_namespace_fail_early(self):
        rows=self.candidates()+[dict(title="///",course="CS",tags=[],created="date",status="clean",body="body")]
        with self.assertRaises(ValueError):self.call(rows)
        with self.assertRaises(self.vs.StagingError):
            getattr(filing,"stage_transcript")([],source_name="source",stage_root=str(self.stage),proposal_namespace="bad namespace")
        self.assertEqual([p.name for p in self.stage.iterdir()],[".stage-root-marker.json"])
    def test_marker_absence_with_cached_input_publishes_nothing(self):
        (self.stage/'.stage-root-marker.json').unlink()
        with self.assertRaises(self.vs.StagingError):self.call()
        self.assertEqual(list(self.stage.iterdir()),[])
        for denier in self.denials:denier.assert_not_called()


if __name__=='__main__':unittest.main()
