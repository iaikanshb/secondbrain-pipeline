"""Offline tests for the driver's explicit protected route (backfill).

Temporary fixtures and mocked preparation only: no model call, no endpoint,
no network, no Git, no live-vault or frozen-checkout access, no install.
The legacy live route must stay the default and must not be changed by the
opt-in protected route.
"""
import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

_HERE = Path(__file__).resolve().parent
# The script's own directory holds backfill.py; drop it so that
# ``backfill.backfill`` resolves as the repository's module (and so pyright
# sees the same target).
sys.path[:] = [entry for entry in sys.path
               if not entry or Path(entry).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parent))

import backfill.backfill as driver  # noqa: E402
import config  # noqa: E402
import coverage  # noqa: E402
import filing  # noqa: E402
import flashcards  # noqa: E402
import moc  # noqa: E402
import practice  # noqa: E402
import vault  # noqa: E402
import vault_staging as vs  # noqa: E402


def prepared_note(title, body):
    return {"title": title, "course": "CS-101", "tags": ["t"],
            "source": "forged.pdf", "created": "2026-01-01",
            "status": "clean", "body": body}


class ProtectedDriverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault = self.tree / "vault"
        for sub in ("01-Notes", "04-Practice", "05-MOCs"):
            (self.vault / sub).mkdir(parents=True)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        for attr, value in (
                ("VAULT", str(self.vault)),
                ("NOTES", str(self.vault / "01-Notes")),
                ("PRACTICE", str(self.vault / "04-Practice")),
                ("MOCS", str(self.vault / "05-MOCs"))):
            patcher = patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        vs.initialize_stage(str(self.vault), str(self.stage))

        self.deniers = {}
        for name, module, attr in (
                ("live note writer", vault, "write_note"),
                ("live practice writer", vault, "write_practice"),
                ("live moc writer", vault, "write_moc"),
                ("git", vault, "git_commit"),
                ("cards", flashcards, "append_flashcards"),
                ("source reindex", driver, "_reindex_sources")):
            mock_obj = Mock(side_effect=AssertionError(name + " called"))
            self.deniers[name] = mock_obj
            patcher = patch.object(module, attr, mock_obj)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _assert_deniers_untouched(self):
        for name, mock_obj in self.deniers.items():
            self.assertIsNone(mock_obj.call_args, name)

    # -- the opt-in flag ----------------------------------------------

    def test_protected_stage_flag_requires_an_absolute_path(self):
        self.assertIsNone(driver._protected_stage_root(["backfill.py"]))
        self.assertEqual(driver._protected_stage_root(
            ["backfill.py", "--protected-stage", "/tmp/stage"]), "/tmp/stage")
        with self.assertRaises(SystemExit):
            driver._protected_stage_root(["backfill.py", "--protected-stage"])
        with self.assertRaises(SystemExit):
            driver._protected_stage_root(
                ["backfill.py", "--protected-stage", "relative/stage"])

    def test_legacy_route_is_the_default(self):
        # Without the flag the driver still re-indexes sources and calls the
        # legacy document path.
        with patch.object(driver, "_reindex_sources") as reindex, \
             patch.object(driver, "_doc_order", return_value=[]):
            driver._run(False)
        self.assertTrue(reindex.called)

    def test_uninitialized_stage_root_is_refused_before_any_work(self):
        fresh = self.tree / "fresh"
        fresh.mkdir()
        with patch.object(driver, "_doc_order", return_value=[]):
            with self.assertRaises(SystemExit):
                driver._run(False, str(fresh))
        self._assert_deniers_untouched()

    # -- the protected document path ----------------------------------

    def _run_protected(self, doc_type="lecture", exercise_fragment=None,
                       exercise_error=None):
        pages = ["page one text " * 40, "page two text " * 40]

        def extract_embedded(transcript):
            if exercise_error is not None:
                raise exercise_error
            return exercise_fragment or ""

        def prepare_candidate(transcript, source_name, review):
            # practice-branch call keeps today's title; the lecture branch's
            # embedded-exercise call derives its own staged title
            title = ("Alpha Practice" if source_name == "lecture.pdf"
                     else "Embedded Exercises")
            return {"title": title, "course": "CS-101", "tags": [],
                    "source": "forged", "created": "2026-01-01",
                    "status": "clean", "body": "practice body"}

        with patch.object(driver, "_full_transcript", return_value=(pages, [1])), \
             patch.object(driver.classify, "classify_document", return_value=doc_type), \
             patch.object(driver.filing, "prepare_candidates", return_value=[
                 prepared_note("Alpha", "# heading\nfirst line of alpha"),
                 prepared_note("Beta", "beta body")]), \
             patch.object(driver.moc, "prepare_lecture_candidate", return_value={
                 "title": "Alpha MOC", "course": "CS-101", "tags": [],
                 "source": "forged", "created": "2026-01-01",
                 "moc_type": "lecture-moc", "status": "clean", "body": "moc body"}), \
             patch.object(driver.exercises, "extract_embedded_exercises",
                          side_effect=extract_embedded) as extract_mock, \
             patch.object(driver.practice, "prepare_candidate",
                          side_effect=prepare_candidate):
            self.last_extract = extract_mock
            return driver._process_doc_protected(
                str(self.tree / "lecture.pdf"), str(self.stage))

    def test_protected_document_stages_without_writing_the_vault(self):
        before = sorted(p.name for p in self.vault.rglob("*"))
        manifest = self._run_protected()
        self._assert_deniers_untouched()
        self.assertEqual(sorted(p.name for p in self.vault.rglob("*")), before)
        self.assertEqual(len(manifest["proposals"]), 3)
        paths = {p["relative_path"] for p in manifest["proposals"]}
        self.assertEqual(paths, {"01-Notes/Alpha.md", "01-Notes/Beta.md",
                                 "05-MOCs/Alpha MOC.md"})
        for proposal in manifest["proposals"]:
            self.assertEqual(proposal["ownership"], "absent")
            self.assertFalse(proposal["ownership_is_permission"])

    def test_protected_practice_document_stages_the_practice_route(self):
        manifest = self._run_protected(doc_type="practice")
        self._assert_deniers_untouched()
        self.assertEqual([p["relative_path"] for p in manifest["proposals"]],
                         ["04-Practice/Alpha Practice.md"])
        # the practice branch never extracts embedded exercises
        self.assertIsNone(self.last_extract.call_args)

    def _vault_snapshot(self):
        return sorted((str(p.relative_to(self.vault)), p.read_bytes())
                      for p in self.vault.rglob("*") if p.is_file())

    def test_lecture_fragment_stages_notes_practice_and_moc(self):
        before = self._vault_snapshot()
        manifest = self._run_protected(exercise_fragment="Q1...\nQ2...")
        self._assert_deniers_untouched()
        self.assertEqual(self._vault_snapshot(), before)  # zero live writes
        self.assertEqual(len(manifest["proposals"]), 4)
        paths = {p["relative_path"] for p in manifest["proposals"]}
        self.assertEqual(paths, {"01-Notes/Alpha.md", "01-Notes/Beta.md",
                                 "04-Practice/Embedded Exercises.md",
                                 "05-MOCs/Alpha MOC.md"})
        for proposal in manifest["proposals"]:
            self.assertFalse(proposal["ownership_is_permission"])

    def test_extraction_failure_raises_and_stages_nothing(self):
        before = sorted(p.name for p in self.stage.rglob("*"))
        with self.assertRaises(RuntimeError):
            self._run_protected(exercise_error=RuntimeError("splitter exploded"))
        self._assert_deniers_untouched()
        # nothing was staged for this document (only the stage marker exists)
        self.assertEqual(sorted(p.name for p in self.stage.rglob("*")), before)
        # and the diagnostic is preserved
        with patch.object(driver, "_log_err") as log_err, \
                self.assertRaises(RuntimeError):
            self._run_protected(
                exercise_error=RuntimeError("splitter exploded again"))
        self.assertTrue(
            any("embedded-exercise extraction failed" in str(call)
                for call in log_err.call_args_list))

    def test_lecture_without_fragment_stages_exactly_three_proposals(self):
        manifest = self._run_protected(exercise_fragment="")
        self._assert_deniers_untouched()
        self.assertEqual(len(manifest["proposals"]), 3)
        paths = {p["relative_path"] for p in manifest["proposals"]}
        self.assertEqual(paths, {"01-Notes/Alpha.md", "01-Notes/Beta.md",
                                 "05-MOCs/Alpha MOC.md"})

    def test_protected_route_never_marks_done_or_commits(self):
        with patch.object(driver, "_mark_done") as mark_done:
            self._run_protected()
        self.assertIsNone(mark_done.call_args)

    def test_opening_projection_comes_from_the_prepared_body(self):
        projection = driver._opening_projection([
            prepared_note("Alpha", "# heading\nfirst line of alpha\nsecond"),
            prepared_note("Beta", "")])
        self.assertEqual(projection["Alpha"], "first line of alpha")
        self.assertEqual(projection["Beta"], "")

    def test_proposal_namespace_is_valid_and_stable(self):
        first = driver._proposal_namespace("Lecture 3: intro (part 1).pdf")
        second = driver._proposal_namespace("Lecture 3: intro (part 1).pdf")
        self.assertEqual(first, second)
        vs._validate_proposal_id(first)
        self.assertNotEqual(first, driver._proposal_namespace("other.pdf"))


if __name__ == "__main__":
    unittest.main()
