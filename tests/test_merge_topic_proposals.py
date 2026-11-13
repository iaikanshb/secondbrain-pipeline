"""Contract tests for merge_topic_proposals, which the lane still uses.

build_course_v2 and repair_prose_notes both go through this module: the
builder reads candidate_proposals() to merge competing per-page proposals,
and the repair path splits a staged proposal with split_document().  These
tests pin those two contracts against a temporary course area; nothing here
touches a real vault or a model.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

import merge_topic_proposals as mtp  # noqa: E402

SHA = "a" * 64


def _stage(area: str, proposal_id: str, payload: dict) -> None:
    root = os.path.join(area, "stage", "proposals", proposal_id)
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({"title": payload.get("title", "t"), "source": "CN_L1.pdf"}, fh)
    with open(os.path.join(root, "proposal.md"), "w", encoding="utf-8") as fh:
        fh.write("---\ntype: proposal\n---\n"
                 + json.dumps(payload, indent=1) + "\n")


def _write(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


class SplitDocumentTest(unittest.TestCase):
    def test_frontmatter_ends_at_the_next_line_that_is_only_a_rule(self):
        text = "---\ntype: proposal\n---\nbody\n---\nmore body"
        frontmatter, body = mtp.split_document(text)
        self.assertEqual(frontmatter, "type: proposal")
        self.assertEqual(body, "body\n---\nmore body")

    def test_a_document_without_frontmatter_is_all_body(self):
        self.assertEqual(mtp.split_document("plain body"),
                         ("", "plain body"))


class CandidateProposalsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.area = os.path.join(tmp.name, "area")
        os.makedirs(os.path.join(self.area, "stage", "proposals"))
        self._old_stage, self._old_course = mtp.STAGE, mtp.COURSE
        mtp.STAGE = os.path.join(self.area, "stage")
        # the original proposal id of a repaired page is derived with the
        # course prefix; build_course_v2 leaves the module default in place
        mtp.COURSE = "CN"
        self.addCleanup(setattr, mtp, "COURSE", self._old_course)
        self.addCleanup(setattr, mtp, "STAGE", self._old_stage)
        _write(os.path.join(self.area, "course-manifest.json"), {
            "schema": "x", "course": "CN",
            "sources": [{"file": "CN_L1.pdf", "document_sha256": SHA,
                         "pages": [1, 2]}]})
        _write(os.path.join(self.area, "page-decisions.json"),
               {"blank_pages": [{"document": "CN_L1.pdf", "page": 2}]})

    def _blank_id(self) -> str:
        return f"sha256:{SHA}:p{2:06d}"

    def test_a_normal_proposal_is_a_candidate(self):
        _stage(self.area, "cn-001", {"title": "A", "page_ids": ["p1"]})
        ids = [p["id"] for p in mtp.candidate_proposals(self.area)]
        self.assertEqual(ids, ["cn-001"])

    def test_a_proposal_whose_only_page_is_blank_is_not_a_candidate(self):
        _stage(self.area, "cn-blank", {"title": "B",
                                       "page_ids": [self._blank_id()]})
        _stage(self.area, "cn-001", {"title": "A",
                                     "page_ids": [self._blank_id(), "p1"]})
        ids = [p["id"] for p in mtp.candidate_proposals(self.area)]
        self.assertEqual(ids, ["cn-001"])

    def test_the_original_proposal_of_a_repaired_page_is_not_a_candidate(self):
        # a repair record names the page and the proposal that now carries it;
        # the course's original proposal for that page stays as evidence
        _stage(self.area, "CN-deadbeef-001-000",
               {"title": "A", "page_ids": ["p1"]})
        _stage(self.area, "cn-001-repaired",
               {"title": "A repaired", "page_ids": ["p1"]})
        _write(os.path.join(self.area, "repairs.json"), [
            {"status": "repaired", "page_id": "deadbeef-p0001",
             "proposal_id": "cn-001-repaired"}])
        proposals = {p["id"] for p in mtp.candidate_proposals(self.area)}
        self.assertEqual(proposals, {"cn-001-repaired"})

    def test_an_intermediate_repair_is_also_evidence(self):
        _stage(self.area, "CN-deadbeef-001-000",
               {"title": "A", "page_ids": ["p1"]})
        _stage(self.area, "cn-001-r1", {"title": "r1", "page_ids": ["p1"]})
        _stage(self.area, "cn-001-r2", {"title": "r2", "page_ids": ["p1"]})
        _write(os.path.join(self.area, "repairs.json"), [
            {"status": "repaired", "page_id": "deadbeef-p0001",
             "proposal_id": "cn-001-r1"},
            {"status": "repaired", "page_id": "deadbeef-p0001",
             "proposal_id": "cn-001-r2"}])
        proposals = {p["id"] for p in mtp.candidate_proposals(self.area)}
        self.assertEqual(proposals, {"cn-001-r2"})

    def test_a_merged_component_is_not_a_candidate(self):
        _stage(self.area, "cn-001", {"title": "A", "page_ids": ["p1"]})
        _write(os.path.join(self.area, "merges.json"), {"merges": {
            "cn-topic": {"component_proposal_ids": ["cn-001"]}}})
        self.assertEqual(mtp.candidate_proposals(self.area), [])

    def test_a_study_map_proposal_is_still_listed_and_never_carries_pages(self):
        root = os.path.join(self.area, "stage", "proposals", "study-map")
        os.makedirs(root)
        _write(os.path.join(root, "manifest.json"),
               {"title": "map", "source": "CN_L1.pdf"})
        with open(os.path.join(root, "proposal.md"), "w", encoding="utf-8") as fh:
            fh.write("---\ntype: study-map\n---\nnot json at all\n")
        proposals = {p["id"]: p for p in mtp.candidate_proposals(self.area)}
        self.assertIn("study-map", proposals)
        self.assertEqual(proposals["study-map"]["payload"]["page_ids"], [])
        self.assertTrue(proposals["study-map"]["payload"]["non_note_proposal"])


if __name__ == "__main__":
    unittest.main()
