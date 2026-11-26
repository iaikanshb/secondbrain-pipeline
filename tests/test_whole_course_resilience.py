"""Regression tests for CN live-run resilience fixes:
- whole_course safe staging filename when slide title matches SECRET_DIR
- whole_course + author_concepts fail fast on ProviderExhaustedError /
  BudgetExceeded without poisoning done.json
- moc_metadata skips _excluded and resolves split catalog role keys
- vault_staging._validate_marker keeps failing closed with a btrfs st_dev hint
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import author_concepts as ac
import backfill.moc_metadata as moc_metadata
import gemini_client
import request_ledger
import vault_staging as vs
import whole_course as wc


class WholeCourseResilienceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wc-resilience-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.area = os.path.join(self.tmp, "area")
        self.sha = "a" * 64
        self.manifest = {
            "schema": "secondbrain-whole-course/1",
            "course": "CN",
            "name": "whole-course-CN",
            "sources": [{
                "file": "/abs/CN_L22.pdf",
                "document_sha256": self.sha,
                "pages": [1, 2, 3],
                "page_count": 3,
            }],
        }

    def test_safe_stage_title_avoids_secret_dir_and_preserves_body_title(self):
        titles = {1: "Token Passing MAC Protocol", 2: "CSMA/CD Overview", 3: "Shared Secret Key"}
        def fake_author(spec, page):
            return {
                "page_ids": [f"sha256:{spec['document_sha256']}:p{page:06d}"],
                "title": titles[page],
                "central_question": "q",
                "explanation": [{"text": "body"}],
                "figure_observations": [],
                "symbols": [],
                "relationships": [],
                "teaching_interpretation": [],
                "prerequisites": [],
            }
        with patch.object(wc, "build_manifest", return_value=self.manifest), \
             patch.object(wc.slice_route, "is_blank_page", return_value=False), \
             patch.object(wc.slice_author, "author_page", side_effect=fake_author):
            res = wc.run(course="CN", area=self.area)
        self.assertEqual(res["processed_now"], 3)
        done = json.load(open(os.path.join(self.area, "done.json")))
        self.assertEqual(len(done), 3)
        p1 = f"sha256:{self.sha}:p000001"
        self.assertEqual(done[p1]["status"], "authored")
        self.assertEqual(done[p1]["title"], "Token Passing MAC Protocol")
        prop_md = os.path.join(
            self.area, "stage", "proposals", done[p1]["staged"], "proposal.md")
        self.assertIn("Token Passing MAC Protocol", open(prop_md).read())

    def test_provider_exhausted_halts_without_poisoning_done(self):
        called = []
        def fake_author(spec, page):
            called.append(page)
            if page == 2:
                raise gemini_client.ProviderExhaustedError("all keys 429")
            return {
                "page_ids": [f"sha256:{spec['document_sha256']}:p{page:06d}"],
                "title": f"Slide {page}",
                "central_question": "q",
                "explanation": [{"text": "body"}],
            }
        with patch.object(wc, "build_manifest", return_value=self.manifest), \
             patch.object(wc.slice_route, "is_blank_page", return_value=False), \
             patch.object(wc.slice_author, "author_page", side_effect=fake_author):
            with self.assertRaises(gemini_client.ProviderExhaustedError):
                wc.run(course="CN", area=self.area)
        self.assertEqual(called, [1, 2])  # did NOT grind into page 3
        done = json.load(open(os.path.join(self.area, "done.json")))
        self.assertEqual(list(done.keys()), [f"sha256:{self.sha}:p000001"])

    def test_budget_exceeded_halts_without_poisoning_done(self):
        called = []
        def fake_author(spec, page):
            called.append(page)
            raise request_ledger.BudgetExceeded("ceiling hit")
        with patch.object(wc, "build_manifest", return_value=self.manifest), \
             patch.object(wc.slice_route, "is_blank_page", return_value=False), \
             patch.object(wc.slice_author, "author_page", side_effect=fake_author):
            with self.assertRaises(request_ledger.BudgetExceeded):
                wc.run(course="CN", area=self.area)
        self.assertEqual(called, [1])
        self.assertFalse(os.path.exists(os.path.join(self.area, "done.json")))

    def test_author_concepts_halts_on_provider_exhausted(self):
        area = os.path.join(self.tmp, "concepts")
        os.makedirs(os.path.join(area, "stage", "proposals"), exist_ok=True)
        sha = "b" * 64
        pid1 = f"sha256:{sha}:p000001"
        pid2 = f"sha256:{sha}:p000002"
        for idx, pid in enumerate((pid1, pid2), 1):
            pdir = os.path.join(area, "stage", "proposals", f"CN-bbbbbbbb-00{idx}-000")
            os.makedirs(pdir)
            with open(os.path.join(pdir, "proposal.md"), "w") as h:
                h.write("---\ntitle: t\ncourse: CN\n---\n\n" + json.dumps({
                    "page_ids": [pid], "title": f"P{idx}", "explanation": [{"text": "e"}],
                    "source_name": "CN_L1.pdf"}))
            with open(os.path.join(pdir, "manifest.json"), "w") as h:
                json.dump({"proposal_id": os.path.basename(pdir)}, h)
        syllabus = {"schema": "secondbrain-syllabus/1", "course": "CN", "concepts": [
            {"concept_id": "c1", "canonical_title": "Concept One",
             "note_basename": "Concept One", "assigned_slide_ids": [pid1], "prerequisites": []},
            {"concept_id": "c2", "canonical_title": "Concept Two",
             "note_basename": "Concept Two", "assigned_slide_ids": [pid2], "prerequisites": []},
            {"concept_id": "c3", "canonical_title": "Concept Three",
             "note_basename": "Concept Three", "assigned_slide_ids": [pid2], "prerequisites": []},
        ]}
        with open(os.path.join(area, "syllabus-manifest.json"), "w") as h:
            json.dump(syllabus, h)
        calls = []
        body = "> [!abstract]\n" + "word " * 90

        def caller(prompt):
            calls.append(1)
            if len(calls) == 2:
                raise gemini_client.ProviderExhaustedError("keys dry")
            return body

        with patch.object(ac.mtp, "STAGE", os.path.join(area, "stage")):
            with self.assertRaises(gemini_client.ProviderExhaustedError):
                ac.run(area, caller=caller, stage=False)
        self.assertEqual(len(calls), 2)  # stopped before c3
        ledger = json.load(open(os.path.join(area, "prose-authored.json")))
        self.assertIn("CN-concept-c1-000", ledger)
        self.assertNotIn("CN-concept-c2-000", ledger)

    def test_moc_metadata_skips_excluded_and_reads_split_roles(self):
        catalog = {
            "_excluded": {"L0.pdf": "unclear", "decks": "trap"},
            "CN": {
                "decks": ["CN_L1.pdf"],
                "tutorials": ["CN_Tutorial6.pdf"],
                "quizzes": ["CN_QUIZ1.pdf"],
                "exams": ["CN_MIDSEM.pdf"],
                "assignments": ["CN_A1.pdf"],
                "readings": [],
                "textbook": "Kurose.pdf",
                "aliases": {"CN_L20_copy.pdf": "CN_L1.pdf"},
            },
        }
        self.assertEqual(moc_metadata._courses_from_catalog(catalog, "CN_Tutorial6"), "CN")
        self.assertEqual(moc_metadata._courses_from_catalog(catalog, "CN_MIDSEM"), "CN")
        self.assertEqual(moc_metadata._courses_from_catalog(catalog, "CN_A1"), "CN")
        self.assertEqual(moc_metadata._courses_from_catalog(catalog, "CN_L20_copy"), "CN")
        self.assertIsNone(moc_metadata._courses_from_catalog(catalog, "L0"))

    def test_validate_marker_st_dev_hint_still_fails_closed(self):
        marker = {
            "schema": vs._MARKER_SCHEMA,
            "vault_root_id": [31, 16384, 1001],
            "stage_root_id": [31, 16384, 1002],
            "vault_root": "/v",
            "stage_root": "/s",
        }
        with self.assertRaises(vs.StagingError) as ctx:
            vs._validate_marker(marker, (58, 16384, 1001), (58, 16384, 1002), "/v", "/s")
        self.assertIn("stage root marker bound to different root identities", str(ctx.exception))
        self.assertIn("only st_dev changed", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
