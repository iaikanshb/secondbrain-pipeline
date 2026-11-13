"""Offline test: recovered notes must reach the map and the cards.

Temporary fixtures and mocked writers only: no model call, no endpoint, no
network, no Git, no live-vault or frozen-checkout access, no install.

The legacy driver wrote the recovered notes and committed them, but never
passed them to the map builder or to the flashcard generator, so the
recovered material was invisible in the study output.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_HERE = Path(__file__).resolve().parent
sys.path[:] = [entry for entry in sys.path
               if not entry or Path(entry).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parent))

import backfill.backfill as driver  # noqa: E402
import config  # noqa: E402


class RecoveredOutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault = self.tree / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        (self.vault / "05-MOCs").mkdir(parents=True)
        for attr, value in (
                ("VAULT", str(self.vault)),
                ("NOTES", str(self.vault / "01-Notes")),
                ("MOCS", str(self.vault / "05-MOCs")),
                ("PRACTICE", str(self.vault / "04-Practice"))):
            patcher = patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.initial = self.vault / "01-Notes" / "Initial.md"
        self.initial.write_text("initial body\n", encoding="utf-8")
        self.recovered = self.vault / "01-Notes" / "Recovered.md"
        self.recovered.write_text("recovered body\n", encoding="utf-8")

        self.moc_titles = []
        self.card_bodies = []
        self.committed = []

        def file_transcript(transcript, source_name, review_flags):
            if "coverage recovery" in source_name:
                return [str(self.recovered)]
            return [str(self.initial)]

        def build_lecture_moc(source_name, course, note_titles, today):
            self.moc_titles.extend(note_titles)
            return str(self.vault / "05-MOCs" / "M.md")

        def generate_flashcards(bodies):
            self.card_bodies.extend(bodies)
            return ["card"]

        self.patchers = [
            patch.object(driver, "_full_transcript",
                         return_value=(["page text " * 60, "second page " * 60], [1])),
            patch.object(driver.classify, "classify_document", return_value="lecture"),
            patch.object(driver.filing, "file_transcript", side_effect=file_transcript),
            patch.object(driver.coverage, "check_coverage",
                         side_effect=[[{"page": 2}], []]),
            patch.object(driver.coverage, "missing_text",
                         return_value="missing page text " * 60),
            patch.object(driver.moc, "build_lecture_moc", side_effect=build_lecture_moc),
            patch.object(driver.moc, "build_course_moc", return_value=None),
            patch.object(driver.flashcards, "generate_flashcards",
                         side_effect=generate_flashcards),
            patch.object(driver.flashcards, "append_flashcards", return_value=None),
            patch.object(driver.vault, "note_course", return_value="CS-101"),
            patch.object(driver.vault, "git_commit",
                         side_effect=lambda msg, paths: self.committed.append((msg, list(paths)))),
            patch.object(driver.exercises, "extract_embedded_exercises",
                         return_value=""),
            patch.object(driver, "_mark_done"),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_recovered_notes_reach_the_map_and_the_cards(self):
        driver._process_doc(str(self.tree / "lecture.pdf"))
        # the map is built from the initial AND the recovered note titles
        self.assertEqual(self.moc_titles, ["Initial", "Recovered"])
        # the cards are generated from both bodies
        self.assertIn("initial body", " ".join(self.card_bodies))
        self.assertIn("recovered body", " ".join(self.card_bodies))
        # and both notes are still committed
        committed_paths = self.committed[0][1]
        self.assertIn(str(self.initial), committed_paths)
        self.assertIn(str(self.recovered), committed_paths)

    def test_without_recovery_the_map_and_cards_are_unchanged(self):
        with patch.object(driver.coverage, "check_coverage", return_value=[]):
            driver._process_doc(str(self.tree / "lecture.pdf"))
        self.assertEqual(self.moc_titles, ["Initial"])
        self.assertEqual(len(self.card_bodies), 1)
        self.assertNotIn("recovered body", " ".join(self.card_bodies))


if __name__ == "__main__":
    unittest.main()
