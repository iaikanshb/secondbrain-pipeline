"""Offline regression checks for backfill/figure_visual_stage.py (no network,
no PDFs, no state-dir writes): classifier boundaries, ID verification, page
pairing, guarded PROMPT contents, and the merged-record shape.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from figure_visual_stage import (PROMPT, SPARSE_TEXT_CHARS, MIN_IMAGE_AREA,
                                 check_ids, classify, merged_record,
                                 pair_pages)


class ClassifyTest(unittest.TestCase):
    def test_includes_sparse_figure_pages(self):
        for ntxt, area in ((19, 0.39), (13, 0.49), (113, 0.38), (130, 0.25)):
            self.assertTrue(classify(ntxt, area), (ntxt, area))

    def test_excludes_text_dense_or_imageless(self):
        for ntxt, area in ((131, 0.9), (140, 0.109), (19, 0.24), (200, 0.561)):
            self.assertFalse(classify(ntxt, area), (ntxt, area))

    def test_threshold_constants_match_decision(self):
        self.assertEqual((SPARSE_TEXT_CHARS, MIN_IMAGE_AREA), (130, 0.25))


class CheckIdsTest(unittest.TestCase):
    IDS = ["CMM_L3.pdf:p5", "CMM_L3.pdf:p13"]

    def arr(self, *ids):
        return [{"page_id": i, "x": 1} for i in ids]

    def test_ok_in_order_once_each(self):
        self.assertIsNone(check_ids(self.arr(*self.IDS), self.IDS))

    def test_rejects_swap_dup_missing_and_nonarray(self):
        self.assertIn("mismatch", check_ids(
            self.arr(*reversed(self.IDS)), self.IDS))
        self.assertIn("mismatch", check_ids(
            self.arr(self.IDS[0], self.IDS[0]), self.IDS))
        self.assertIn("expected", check_ids(self.arr(self.IDS[0]), self.IDS))
        self.assertIn("not a JSON array", check_ids({"page_id": 1}, self.IDS))
        bad = [{"page_id": self.IDS[0]}, {"no_id": 1}]
        self.assertIn("no page_id", check_ids(bad, self.IDS))


class PairPagesTest(unittest.TestCase):
    def test_same_pdf_pairs_in_page_order(self):
        needs = ["A.pdf:p16", "A.pdf:p2", "A.pdf:p13", "A.pdf:p4",
                 "B.pdf:p17", "B.pdf:p9"]
        self.assertEqual(pair_pages(needs),
                         [("A.pdf:p2", "A.pdf:p4"), ("A.pdf:p13", "A.pdf:p16"),
                          ("B.pdf:p9", "B.pdf:p17")])

    def test_cross_pdf_leftover_and_odd_raises(self):
        self.assertEqual(pair_pages(["A.pdf:p2", "B.pdf:p9"]),
                         [("A.pdf:p2", "B.pdf:p9")])
        with self.assertRaises(RuntimeError):
            pair_pages(["A.pdf:p2"])


class PromptTest(unittest.TestCase):
    def test_guarded_prompt_carries_all_three_authoring_guards(self):
        self.assertIn("not_on_slide", PROMPT)
        self.assertIn("exact count with its breakdown", PROMPT)
        self.assertIn("approx.", PROMPT)
        self.assertIn("%s", PROMPT)  # page-id slot still formats

    def test_prompt_formats_without_error(self):
        s = PROMPT % '["CMM_L3.pdf:p5", "CMM_L3.pdf:p13"]'
        self.assertIn("CMM_L3.pdf:p13", s)


class MergedRecordTest(unittest.TestCase):
    def test_strings_from_ocr_structure_from_visual(self):
        ocr = {"text": "T", "source": "local", "reasons": ["r"]}
        vis = {"page_id": "A.pdf:p1", "teachable_items": ["x"],
               "not_on_slide": ["inference"]}
        rec = merged_record("A.pdf:p1", {"native_text_chars": 5}, ocr, vis,
                            "ok")
        self.assertEqual(rec["exact_strings"]["ocr_text"], "T")
        self.assertEqual(rec["visual_structure"]["not_on_slide"],
                         ["inference"])
        self.assertEqual(rec["provenance"]["id_check"], "ok")
        self.assertIn("not_on_slide", rec["authoring_guards"])


if __name__ == "__main__":
    unittest.main()
