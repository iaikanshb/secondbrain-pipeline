"""Offline tests: Teaching Policy V2 contracts.

No model calls, no network, no vault writes: the authoring prompt
contract, the assessment exemption rule, the loud course identity
resolution and the validated course catalog are all checked offline.
"""
import json
import os
import tempfile
import unittest
from unittest import mock

import author_prose_notes
import slice_assess
import whole_course


class ProsePromptV2ContractTests(unittest.TestCase):
    def test_analysis_placeholder_intact(self) -> None:
        # repair_prose_notes.py formats PROSE_PROMPT with {analysis} only
        self.assertIn("{analysis}", author_prose_notes.PROSE_PROMPT)
        prompt = author_prose_notes.PROSE_PROMPT.format(analysis="A-PAYLOAD")
        self.assertIn("A-PAYLOAD", prompt)
        self.assertNotIn("{", prompt.replace("{analysis}", ""))

    def test_explanation_requires_mechanism_why(self) -> None:
        text = author_prose_notes.PROSE_PROMPT
        self.assertIn("WHY", text)
        self.assertIn("150-320 words", text)
        self.assertIn("mechanism", text)

    def test_figures_reading_not_label_inventory(self) -> None:
        text = author_prose_notes.PROSE_PROMPT
        self.assertIn("HOW", text)
        self.assertIn("DEMONSTRATES", text)
        self.assertIn("ONE compact caption line", text)
        self.assertIn("Do NOT write an exhaustive label inventory", text)

    def test_constructed_example_marking(self) -> None:
        text = author_prose_notes.PROSE_PROMPT
        self.assertIn("(constructed)", text)

    def test_inferred_marking_and_inline_attribution(self) -> None:
        text = author_prose_notes.PROSE_PROMPT
        self.assertIn("(inferred)", text)
        self.assertIn("(CMM_Book.pdf p.212)", text)

    def test_kept_headings_and_rules(self) -> None:
        text = author_prose_notes.PROSE_PROMPT
        for heading in ("## Central question", "## Explanation", "## Figures",
                        "## Worked example", "## Where each source item went",
                        "## Sources"):
            self.assertIn(heading, text)
        self.assertIn("no JSON", text)
        self.assertIn("keep the label exactly as it is written", text)

    def test_textbook_block_with_passages(self) -> None:
        payload = {"title": "Size Principle", "course": "CMM"}
        with mock.patch("textbook_index.has_book_for",
                        return_value=True) as has_book, \
             mock.patch("textbook_index.search", return_value=[
                 {"page": 212, "text": "  motor\nunits  recruit  in "
                                       "size  order.  ", "book": "CMM_Book.pdf"}]) as search:
            block = author_prose_notes._textbook_block("CMM", payload)
        has_book.assert_called_once_with("CMM")
        search.assert_called_once_with("CMM", "Size Principle", top_k=3)
        self.assertIn("TEXTBOOK PASSAGES", block)
        self.assertIn("[CMM_Book.pdf p.212]", block)
        self.assertIn("motor units recruit in size order.", block)

    def test_textbook_block_no_book_says_inferred(self) -> None:
        with mock.patch("textbook_index.has_book_for", return_value=False):
            block = author_prose_notes._textbook_block("EVS", {"title": "x"})
        self.assertIn("None available", block)
        self.assertIn('(inferred)', block)

    def test_textbook_block_no_hits_says_inferred(self) -> None:
        with mock.patch("textbook_index.has_book_for", return_value=True), \
             mock.patch("textbook_index.search", return_value=[]):
            block = author_prose_notes._textbook_block("CMM", {"title": "x"})
        self.assertIn("None retrieved", block)
        self.assertIn('(inferred)', block)


class AssessExemptionTests(unittest.TestCase):
    def test_textbook_passage_exemption_present(self) -> None:
        text = slice_assess.ASSESS_PROMPT
        self.assertIn("TEXTBOOK-PASSAGE EXEMPTION", text)
        self.assertIn("p.N", text)
        self.assertIn("NOT\n   judged against the page image", text)
        self.assertIn("must NOT fail", text)
        self.assertIn("real indexed book", text)

    def test_constructed_example_rule_present(self) -> None:
        self.assertIn("(constructed)", slice_assess.ASSESS_PROMPT)
        self.assertIn("internal correctness only", slice_assess.ASSESS_PROMPT)

    def test_strict_clauses_not_loosened(self) -> None:
        text = slice_assess.ASSESS_PROMPT
        self.assertIn("SUPPORTED, CONTRADICTED, UNSUPPORTED or NOT_ON_PAGE",
                      text)
        self.assertIn("Never answer with a", text)
        self.assertIn("exactly as strictly as above", text)


class CourseIdentityTests(unittest.TestCase):
    def test_course_from_payload(self) -> None:
        self.assertEqual(author_prose_notes._course_for(
            {"course": "BDA"}, "/nonexistent"), "BDA")

    def test_course_from_area_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "course-manifest.json"), "w") as fh:
                json.dump({"schema": "secondbrain-whole-course/1",
                           "course": "EML"}, fh)
            self.assertEqual(
                author_prose_notes._course_for({}, tmp), "EML")

    def test_course_missing_is_loud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "course-manifest.json"), "w") as fh:
                json.dump({"schema": "secondbrain-whole-course/1"}, fh)
            with self.assertRaises(ValueError):
                author_prose_notes._course_for({}, tmp)
        with self.assertRaises(ValueError):
            author_prose_notes._course_for({}, "/nonexistent-area")

    def test_run_stages_payload_course_not_cmm(self) -> None:
        # the CMM hardcode is gone: the staged course comes from the payload
        candidate = {"id": "u1",
                     "payload": {"title": "T", "course": "BDA",
                                 "source_name": "s.pdf"},
                     "relative_path": "r"}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(author_prose_notes, "candidates",
                               return_value=[candidate]), \
             mock.patch.object(author_prose_notes, "author_one",
                               return_value="## Central question\n" + "word " * 40), \
             mock.patch.object(author_prose_notes, "AREA", tmp), \
             mock.patch("vault.stage_markdown") as stage:
            author_prose_notes.run(area=tmp, limit=1)
        self.assertEqual(stage.call_args.kwargs["course"], "BDA")


class CatalogTests(unittest.TestCase):
    def test_repo_catalog_loads_and_is_validated(self) -> None:
        catalog = whole_course.load_catalog()
        for course in ("CMM", "BDA", "CN", "EML", "EVS"):
            self.assertIn(course, catalog)
            self.assertTrue(catalog[course]["decks"])
        self.assertEqual(catalog["EVS"]["textbook"], "EVS_Intro_to_env.pdf")
        self.assertEqual(catalog["CMM"]["textbook"], "CMM_Book.pdf")

    def test_unknown_keys_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "catalog.json")
            with open(path, "w") as fh:
                json.dump({"CMM": {"decks": ["a.pdf"], "bogus": 1}}, fh)
            with self.assertRaises(ValueError) as ctx:
                whole_course.load_catalog(path)
            self.assertIn("unknown keys", str(ctx.exception))

    def test_missing_or_empty_decks_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "catalog.json")
            with open(path, "w") as fh:
                json.dump({"CMM": {"decks": []}}, fh)
            with self.assertRaises(ValueError):
                whole_course.load_catalog(path)
            with open(path, "w") as fh:
                fh.write("not json")
            with self.assertRaises(ValueError):
                whole_course.load_catalog(path)

    def test_unknown_course_is_loud(self) -> None:
        with self.assertRaises(ValueError):
            whole_course.course_decks("XYZ")

    def test_env_override_for_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            override = os.path.join(tmp, "v2res")
            os.makedirs(override)
            old = os.environ.get(whole_course.RESOURCE_ENV)
            try:
                os.environ[whole_course.RESOURCE_ENV] = override
                self.assertEqual(whole_course.resources_root(), override)
            finally:
                if old is None:
                    os.environ.pop(whole_course.RESOURCE_ENV, None)
                else:
                    os.environ[whole_course.RESOURCE_ENV] = old
            self.assertNotEqual(whole_course.resources_root(), override)

    def test_build_manifest_respects_env_and_catalog(self) -> None:
        import pymupdf
        with tempfile.TemporaryDirectory() as tmp:
            res = os.path.join(tmp, "res")
            os.makedirs(res)
            pdf = os.path.join(res, "X_L1.pdf")
            doc = pymupdf.open()
            doc.new_page().insert_text((72, 72), "title page")
            doc.save(pdf)
            doc.close()
            catalog_path = os.path.join(tmp, "catalog.json")
            with open(catalog_path, "w") as fh:
                json.dump({"XXX": {"decks": ["X_L1.pdf"], "textbook": None,
                                   "readings": [], "practice": []}}, fh)
            old = os.environ.get(whole_course.RESOURCE_ENV)
            os.environ[whole_course.RESOURCE_ENV] = res
            try:
                area = os.path.join(tmp, "area")
                manifest = whole_course.build_manifest(
                    "XXX", area, catalog_path=catalog_path)
            finally:
                if old is None:
                    os.environ.pop(whole_course.RESOURCE_ENV, None)
                else:
                    os.environ[whole_course.RESOURCE_ENV] = old
            self.assertEqual(manifest["course"], "XXX")
            self.assertEqual(manifest["sources"][0]["file"], pdf)
            with open(os.path.join(area, "course-manifest.json")) as fh:
                self.assertEqual(json.load(fh)["course"], "XXX")

    def test_build_manifest_missing_deck_is_loud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = os.path.join(tmp, "res")
            os.makedirs(res)
            catalog_path = os.path.join(tmp, "catalog.json")
            with open(catalog_path, "w") as fh:
                json.dump({"YYY": {"decks": ["missing.pdf"],
                                   "textbook": None}}, fh)
            old = os.environ.get(whole_course.RESOURCE_ENV)
            os.environ[whole_course.RESOURCE_ENV] = res
            try:
                with self.assertRaises(ValueError) as ctx:
                    whole_course.build_manifest(
                        "YYY", os.path.join(tmp, "area"),
                        catalog_path=catalog_path)
                self.assertIn("missing", str(ctx.exception))
            finally:
                if old is None:
                    os.environ.pop(whole_course.RESOURCE_ENV, None)
                else:
                    os.environ[whole_course.RESOURCE_ENV] = old


if __name__ == "__main__":
    unittest.main()
