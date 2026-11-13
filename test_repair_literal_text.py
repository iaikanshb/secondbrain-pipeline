"""The repair prompt must carry the page's OWN text.

The repair path re-authors a note from its analysis record, and the record is
a structured summary: the page's titles and bullets live only in the page.  A
repair prompt without them cannot restore what the assessment found missing,
so this test pins the literal text into the prompt input.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import repair_prose_notes as rpn
import slice_author


def _area(tmp: str, page: int, sha: str) -> dict:
    with open(os.path.join(tmp, "course-manifest.json"), "w",
              encoding="utf-8") as handle:
        json.dump({"sources": [{"file": os.path.join(tmp, "L4.pdf"),
                                "document_sha256": sha, "pages": [page]}]},
                  handle)
    return {"page_ids": ["sha256:%s:p%06d" % (sha, page)]}


class LiteralTextTests(unittest.TestCase):
    def test_the_pages_own_text_reaches_the_repair_prompt(self) -> None:
        sha = "a" * 64
        with tempfile.TemporaryDirectory() as tmp:
            payload = _area(tmp, 5, sha)
            original = slice_author._native_text
            slice_author._native_text = lambda path, page: "Degree Of Freedom" \
                if page == 5 else ""
            try:
                text = rpn._literal_text(tmp, payload)
            finally:
                slice_author._native_text = original
        self.assertIn("Degree Of Freedom", text)
        self.assertIn("physical page 5", text)

    def test_a_missing_page_contributes_nothing(self) -> None:
        sha = "b" * 64
        with tempfile.TemporaryDirectory() as tmp:
            _area(tmp, 5, sha)
            text = rpn._literal_text(tmp, {"page_ids": ["sha256:%s:p%06d"
                                                        % ("c" * 64, 9)]})
        self.assertEqual(text, "")

    def test_the_figure_inventory_names_the_record_labels(self) -> None:
        inventory = rpn._figure_inventory({"figure_observations": [
            {"axes": [{"axis": "time (ms)"}],
             "labels": ["Walking", "Gait"]}]})
        self.assertIn("Walking", inventory)
        self.assertIn("Gait", inventory)
        self.assertIn("time (ms)", inventory)


if __name__ == "__main__":
    unittest.main()
