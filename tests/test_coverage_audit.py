"""Tests for the coverage gate: required pages vs syllabus assignment.

Fixture areas only: no network, no model calls.
"""

import json
import os
import tempfile
import unittest

from coverage_audit import audit

SOURCE = os.path.join(tempfile.gettempdir(), "CN_L1.pdf")

SHA = "a" * 64
SHA2 = "b" * 64


def page(sha: str, number: int) -> str:
    return f"sha256:{sha}:p{number:06d}"


class CoverageAuditTests(unittest.TestCase):
    """audit() on temp working areas."""

    def setUp(self) -> None:
        self.area = tempfile.mkdtemp()

    def _write(self, name: str, payload) -> None:
        with open(os.path.join(self.area, name), "w",
                  encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1, sort_keys=True)

    def _manifest(self, sources=None) -> None:
        self._write("course-manifest.json",
                    {"schema": "secondbrain-whole-course/1", "course": "CN",
                     "sources": sources or [
                         {"file": SOURCE, "document_sha256": SHA,
                          "pages": [1, 2, 3]}]})

    def _done(self, entries) -> None:
        self._write("done.json", entries)

    def _syllabus(self, concepts) -> None:
        self._write("syllabus-manifest.json",
                    {"schema": "secondbrain-syllabus/1", "course": "CN",
                     "concepts": concepts})

    @staticmethod
    def _concept(concept_id: str, slides=None, prereqs=None) -> dict:
        return {"concept_id": concept_id,
                "canonical_title": concept_id, "note_basename": concept_id,
                "type": "concept",
                "assigned_slide_ids": slides or [],
                "prerequisites": prereqs or []}

    def test_full_coverage_ok(self):
        self._manifest()
        self._done({page(SHA, 1): {"status": "authored"},
                    page(SHA, 2): {"status": "blank"}})
        self._syllabus([self._concept(
            "page-one", slides=[page(SHA, 1), page(SHA, 3)])])
        report = audit(self.area)
        self.assertTrue(report["ok"])
        self.assertEqual(report["required_pages"], 2)   # p1 authored + p3 missing
        self.assertEqual(report["assigned_pages"], 2)
        self.assertEqual(report["blank_pages"], 1)
        self.assertEqual(report["unassigned"], [])
        self.assertEqual(report["unknown_ids"], [])
        self.assertEqual(report["empty_concepts"], [])
        self.assertEqual(report["duplicate_ids"], [])
        self.assertEqual(report["bad_prerequisites"], [])

    def test_unassigned_page_fails(self):
        self._manifest()
        self._done({page(SHA, 1): {"status": "authored"}})
        self._syllabus([self._concept("page-one", slides=[page(SHA, 1)])])
        report = audit(self.area)
        self.assertFalse(report["ok"])
        self.assertEqual(report["unassigned"],
                         [page(SHA, 2), page(SHA, 3)])

    def test_blank_page_excluded_from_required(self):
        self._manifest(sources=[{"file": SOURCE,
                                 "document_sha256": SHA, "pages": [1, 2]}])
        self._done({page(SHA, 1): {"status": "authored"},
                    page(SHA, 2): {"status": "blank"}})
        self._syllabus([self._concept("page-one", slides=[page(SHA, 1)])])
        report = audit(self.area)
        self.assertTrue(report["ok"])
        self.assertNotIn(page(SHA, 2), report["unassigned"])
        self.assertEqual(report["required_pages"], 1)
        self.assertEqual(report["blank_pages"], 1)

    def test_unknown_assigned_id_fails(self):
        self._manifest()
        self._done({page(SHA, n): {"status": "authored"}
                    for n in (1, 2, 3)})
        self._syllabus([self._concept(
            "all", slides=[page(SHA, 1), page(SHA, 2), page(SHA, 3),
                           page(SHA2, 9)])])
        report = audit(self.area)
        self.assertFalse(report["ok"])
        self.assertEqual(report["unknown_ids"], [page(SHA2, 9)])
        self.assertEqual(report["unassigned"], [])

    def test_empty_concept_fails(self):
        self._manifest()
        self._done({page(SHA, n): {"status": "authored"}
                    for n in (1, 2, 3)})
        self._syllabus([self._concept(
            "page-one", slides=[page(SHA, 1), page(SHA, 2), page(SHA, 3)]),
            self._concept("ghost")])
        report = audit(self.area)
        self.assertFalse(report["ok"])
        self.assertEqual(report["empty_concepts"], ["ghost"])
        self.assertEqual(report["unassigned"], [])

    def test_duplicate_concept_id_fails(self):
        self._manifest()
        self._done({page(SHA, n): {"status": "authored"}
                    for n in (1, 2, 3)})
        self._syllabus([self._concept(
            "dup", slides=[page(SHA, 1), page(SHA, 2), page(SHA, 3)]),
            self._concept("dup", slides=[page(SHA, 1)])])
        report = audit(self.area)
        self.assertFalse(report["ok"])
        self.assertEqual(report["duplicate_ids"], ["dup"])
        self.assertEqual(report["empty_concepts"], [])

    def test_dangling_prerequisite_fails(self):
        self._manifest(sources=[{"file": SOURCE,
                                 "document_sha256": SHA, "pages": [1, 2]}])
        self._done({page(SHA, 1): {"status": "authored"},
                    page(SHA, 2): {"status": "authored"}})
        self._syllabus([self._concept("one", slides=[page(SHA, 1)]),
                        self._concept("two", slides=[page(SHA, 2)],
                                      prereqs=["one", "ghost"])])
        report = audit(self.area)
        self.assertFalse(report["ok"])
        self.assertEqual(report["bad_prerequisites"],
                         [{"concept_id": "two", "missing": ["ghost"]}])

    def test_missing_syllabus_file_raises(self):
        self._manifest()
        self._done({})
        with self.assertRaises(ValueError):
            audit(self.area)

    def test_missing_course_manifest_raises(self):
        with self.assertRaises(ValueError):
            audit(self.area)

    def test_unreadable_syllabus_raises(self):
        self._manifest()
        with open(os.path.join(self.area, "syllabus-manifest.json"), "w",
                  encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(ValueError):
            audit(self.area)


if __name__ == "__main__":
    unittest.main()
