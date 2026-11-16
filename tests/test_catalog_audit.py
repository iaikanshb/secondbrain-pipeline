"""catalog_audit tests -- the P0-2 gate (catalog completeness, aliases).

Offline: fixtures are plain files in a temp resources root; no vault, no
model, no network.  Shape validation (keys/extensions) is exercised via
whole_course.load_catalog on temp catalogs.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import catalog_audit  # noqa: E402
import whole_course  # noqa: E402


def _catalog(**course: list[str] | dict[str, str]) -> dict:
    return {"XXX": {"decks": ["X_L1.pdf", "X_L2.pdf"], "textbook": None,
                    "readings": [], **course}}


class CatalogAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.res = os.path.join(self._tmp.name, "res")
        os.makedirs(self.res)
        self.addCleanup(self._tmp.cleanup)

    def write(self, name: str, payload: bytes | None = None) -> str:
        path = os.path.join(self.res, name)
        with open(path, "wb") as fh:
            fh.write(payload if payload is not None
                     else f"content of {name}".encode())
        return path

    def test_all_files_claimed_ok(self) -> None:
        self.write("X_L1.pdf")
        self.write("X_L2.pdf")
        report = catalog_audit.audit(_catalog(), self.res)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["files_on_disk"], 2)

    def test_uncatalogued_file_fails_by_name(self) -> None:
        self.write("X_L1.pdf")
        self.write("X_L2.pdf")
        self.write("X_L3_Routing.pptx")
        report = catalog_audit.audit(_catalog(), self.res)
        self.assertFalse(report["ok"])
        self.assertEqual(report["unclaimed"], ["X_L3_Routing.pptx"])

    def test_excluded_with_reason_passes(self) -> None:
        self.write("X_L1.pdf")
        self.write("X_L2.pdf")
        self.write("old_quiz.pdf")
        catalog = _catalog()
        catalog[catalog_audit.EXCLUDED_KEY] = {
            "old_quiz.pdf": "past-year paper"}
        report = catalog_audit.audit(catalog, self.res)
        self.assertTrue(report["ok"], report)

    def test_stale_exclusion_fails(self) -> None:
        self.write("X_L1.pdf")
        self.write("X_L2.pdf")
        catalog = _catalog()
        catalog[catalog_audit.EXCLUDED_KEY] = {
            "gone.pdf": "deleted but still excluded"}
        report = catalog_audit.audit(catalog, self.res)
        self.assertFalse(report["ok"])
        self.assertEqual(report["stale_exclusions"], ["gone.pdf"])

    def test_missing_catalogued_file_fails(self) -> None:
        self.write("X_L1.pdf")  # X_L2.pdf catalogued but absent
        report = catalog_audit.audit(_catalog(), self.res)
        self.assertFalse(report["ok"])
        self.assertEqual(report["missing"], ["X_L2.pdf"])

    def test_double_claim_fails(self) -> None:
        self.write("X_L1.pdf")
        self.write("X_L2.pdf")
        catalog = _catalog(tutorials=["X_L2.pdf"])
        report = catalog_audit.audit(catalog, self.res)
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["double_claimed"]), 1)
        self.assertEqual(
            sorted(report["double_claimed"][0]["claims"]),
            ["XXX/decks", "XXX/tutorials"])

    def test_undeclared_byte_identical_copy_fails(self) -> None:
        payload = b"identical bytes"
        self.write("X_L1.pdf", payload)
        self.write("X_L2.pdf", payload)
        report = catalog_audit.audit(_catalog(), self.res)
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["undeclared_aliases"]), 1)
        self.assertEqual(sorted(report["undeclared_aliases"][0]["files"]),
                         ["X_L1.pdf", "X_L2.pdf"])

    def test_declared_alias_passes_and_mismatch_fails(self) -> None:
        payload = b"identical bytes"
        self.write("X_L1.pdf", payload)
        self.write("X_L21.pdf", payload)  # a true duplicate of X_L1
        self.write("X_L2.pdf")  # the other default deck, distinct content
        catalog = _catalog(aliases={"X_L21.pdf": "X_L1.pdf"})
        report = catalog_audit.audit(catalog, self.res)
        self.assertTrue(report["ok"], report)

        # the pair drifts apart: the alias declaration becomes a lie
        self.write("X_L21.pdf", b"different now")
        report = catalog_audit.audit(catalog, self.res)
        self.assertFalse(report["ok"])
        self.assertEqual(
            report["alias_mismatches"],
            [{"course": "XXX", "alias": "X_L21.pdf", "target": "X_L1.pdf"}])

        # alias of a file the course does not catalogue
        self.write("X_L21.pdf", payload)
        catalog = _catalog(aliases={"X_L21.pdf": "not_catalogued.pdf"})
        self.write("not_catalogued.pdf", payload)
        report = catalog_audit.audit(catalog, self.res)
        self.assertFalse(report["ok"])
        self.assertEqual(report["alias_target_unknown"],
                         [{"course": "XXX", "alias": "X_L21.pdf",
                           "target": "not_catalogued.pdf"}])

    def test_identical_copy_of_claimed_file_may_be_excluded(self) -> None:
        payload = b"identical bytes"
        self.write("X_L1.pdf", payload)
        self.write("X_L1_spare.pdf", payload)  # duplicate kept as a spare
        self.write("X_L2.pdf")  # the other default deck, distinct content
        catalog = _catalog()
        catalog[catalog_audit.EXCLUDED_KEY] = {
            "X_L1_spare.pdf": "byte-identical to X_L1.pdf, spare copy"}
        report = catalog_audit.audit(catalog, self.res)
        self.assertTrue(report["ok"], report)

    def test_missing_resources_root_is_loud(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            catalog_audit.audit(_catalog(),
                                os.path.join(self.res, "nope"))
        self.assertIn("cannot list resources root", str(ctx.exception))


class CatalogSchemaTests(unittest.TestCase):
    """Shape validation moved with the schema: photos are legal only
    under quizzes/exams, and the retired `practice` key is rejected."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "catalog.json")

    def load(self, catalog: dict) -> None:
        with open(self.path, "w") as fh:
            json.dump(catalog, fh)
        whole_course.load_catalog(self.path)

    def test_new_keys_accepted(self) -> None:
        self.load({"XXX": {"decks": ["X_L1.pdf"], "textbook": None,
                           "tutorials": ["X_T1.pdf"],
                           "quizzes": ["X_Quiz2.jpg"],
                           "exams": ["X_MIDSEM.png"],
                           "assignments": ["X_A1.pdf"],
                           "aliases": {"X_L21.pdf": "X_L1.pdf"}}})

    def test_retired_practice_key_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.load({"XXX": {"decks": ["X_L1.pdf"], "practice": []}})
        self.assertIn("unknown keys", str(ctx.exception))

    def test_photo_only_in_assessment_keys(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.load({"XXX": {"decks": ["X_L1.pdf"],
                               "tutorials": ["X_T1.jpg"]}})
        self.assertIn("must be a .pdf", str(ctx.exception))

    def test_pptx_deck_rejected_until_ingest_lands(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.load({"XXX": {"decks": ["X_L19.pptx"]}})
        self.assertIn("not a .pdf", str(ctx.exception))

    def test_global_excluded_map_validated(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.load({"_excluded": ["not", "a", "map"],
                       "XXX": {"decks": ["X_L1.pdf"]}})
        self.assertIn("_excluded", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
