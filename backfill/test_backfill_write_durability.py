"""Characterization: the ACTUAL vault write and Git commit of the driver.

Temporary vault and a disposable Git repository only: no live-vault, no
frozen-checkout, no network, no install.  The vault writer and the Git
commit are the REAL implementations; only the model call, the
transcription and the analysis boundaries are faked.

This is the Phase 0 step 3 item that the mocked golden master left open:
what actually lands in the vault, what actually reaches the commit, and
what survives an interruption between the write and the commit.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
sys.path[:] = [entry for entry in sys.path
               if not entry or Path(entry).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parent))

import backfill.backfill as driver  # noqa: E402
import config  # noqa: E402
import vault  # noqa: E402


def git(repo, *args, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_SYSTEM="/dev/null", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", str(repo), *args], env=env,
                          check=check, capture_output=True, text=True).stdout


class ActualWriteDurabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / "vault"
        for sub in ("01-Notes", "04-Practice", "05-MOCs", "06-Flashcards"):
            (self.vault / sub).mkdir(parents=True)
        for attr, value in (
                ("VAULT", str(self.vault)),
                ("NOTES", str(self.vault / "01-Notes")),
                ("PRACTICE", str(self.vault / "04-Practice")),
                ("MOCS", str(self.vault / "05-MOCs")),
                ("FLASHCARDS", str(self.vault / "06-Flashcards"))):
            patcher = patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        git(self.vault, "-c", "init.templateDir=", "init", "-b", "main")
        git(self.vault, "config", "user.name", "Fixture")
        git(self.vault, "config", "user.email", "fixture@example.invalid")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty",
            "-m", "empty baseline")

        # a real, unrelated staged change that must NOT be swept in
        self.unrelated = self.vault / "unrelated.md"
        self.unrelated.write_text("personal note\n", encoding="utf-8")
        git(self.vault, "add", "--", "unrelated.md")

        self.patches = [
            patch.object(driver, "_full_transcript",
                         return_value=(["page text " * 60], [])),
            patch.object(driver.classify, "classify_document",
                         return_value="lecture"),
            patch.object(driver.coverage, "check_coverage", return_value=[]),
            patch.object(driver.exercises, "extract_embedded_exercises",
                         return_value=""),
            patch.object(driver.flashcards, "generate_flashcards",
                         return_value=[]),
            patch.object(driver.flashcards, "append_flashcards",
                         return_value=None),
            patch.object(driver.moc, "build_lecture_moc", return_value=None),
            patch.object(driver.moc, "build_course_moc", return_value=None),
            patch.object(driver, "_mark_done"),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_note(self, body="body"):
        import gemini_client
        return patch.object(gemini_client, "text_call", return_value=body)

    def test_the_note_lands_in_the_vault_and_in_the_commit(self):
        with self._write_note("Alpha body\n"), \
             patch.object(driver.filing, "file_transcript",
                          side_effect=lambda transcript, source_name, review_flags:
                          [vault.write_note(title="Alpha", course="C1", tags=[],
                                            source="src.pdf", created="2026-01-01",
                                            status="clean", body="Alpha body\n")]):
            driver._process_doc(str(self.vault / "lecture.pdf"))
        note = self.vault / "01-Notes" / "Alpha.md"
        self.assertTrue(note.exists())
        self.assertIn("Alpha body", note.read_text(encoding="utf-8"))
        committed = git(self.vault, "show", "--name-only", "--format=", "HEAD")
        self.assertIn("01-Notes/Alpha.md", committed)
        # the unrelated staged file was NOT swept into the commit
        self.assertNotIn("unrelated.md", committed)
        # and it is still staged, exactly as it was
        self.assertIn("unrelated.md",
                      git(self.vault, "diff", "--cached", "--name-only"))

    def test_a_write_that_never_reaches_the_commit_stays_on_disk(self):
        # an interruption between the write and the commit leaves the file
        # on disk, uncommitted: the work is not lost and not half-applied
        with self._write_note("Alpha body\n"), \
             patch.object(driver.filing, "file_transcript",
                          side_effect=lambda transcript, source_name, review_flags:
                          [vault.write_note(title="Alpha", course="C1", tags=[],
                                            source="src.pdf", created="2026-01-01",
                                            status="clean", body="Alpha body\n")]), \
             patch.object(vault, "git_commit",
                          side_effect=RuntimeError("interrupted before commit")):
            with self.assertRaises(RuntimeError):
                driver._process_doc(str(self.vault / "lecture.pdf"))
        note = self.vault / "01-Notes" / "Alpha.md"
        self.assertTrue(note.exists())
        self.assertIn("Alpha body", note.read_text(encoding="utf-8"))
        self.assertNotIn("01-Notes/Alpha.md",
                         git(self.vault, "show", "--name-only", "--format=", "HEAD"))

    def _recovery_fixture(self, note_title="Alpha",
                          recovered_title="Beta", recovered_body="Beta body\n"):
        """Shared recovery fixture: first filing writes one note, the
        recovery pass writes another; coverage check results are scripted."""
        initial = vault.write_note(title=note_title, course="C1", tags=[],
                                   source="src.pdf", created="2026-01-01",
                                   status="clean", body=f"{note_title} body\n")
        recovered = vault.write_note(title=recovered_title, course="C1", tags=[],
                                     source="src.pdf", created="2026-01-01",
                                     status="clean", body=recovered_body)
        return initial, recovered

    def test_recovery_that_closes_gaps_commits_with_recovered_notes(self):
        # recovery closes the gap: the second coverage check is clean, the
        # recovered note keeps its body/title in cards/map and in the commit
        initial, recovered = self._recovery_fixture()
        moc_titles = []
        card_bodies = []
        with self._write_note("Alpha body\n"), \
             patch.object(driver.filing, "file_transcript",
                          side_effect=[[initial], [recovered]]), \
             patch.object(driver.coverage, "check_coverage",
                          side_effect=[[{"page": 2}], []]), \
             patch.object(driver.coverage, "missing_text",
                          return_value="missing page text " * 60), \
             patch.object(driver.moc, "build_lecture_moc",
                          side_effect=lambda n, c, titles, t:
                          moc_titles.extend(titles)), \
             patch.object(driver.flashcards, "generate_flashcards",
                          side_effect=lambda bodies: card_bodies.extend(bodies)), \
             patch.object(driver, "_mark_done") as mark_done:
            driver._process_doc(str(self.vault / "lecture.pdf"))
        self.assertIn("Beta", moc_titles)  # recovered title reaches the map
        self.assertIn("Beta body", " ".join(card_bodies))  # and its body the cards
        self.assertIn("01-Notes/Beta.md",
                      git(self.vault, "show", "--name-only", "--format=", "HEAD"))
        self.assertIn("01-Notes/Alpha.md",
                      git(self.vault, "show", "--name-only", "--format=", "HEAD"))
        mark_done.assert_called_once()

    def test_residual_coverage_after_recovery_blocks_commit_and_done(self):
        # recovery still leaves pages uncovered: no commit, no mark-done,
        # concise diagnostic; the document stays retryable
        initial, recovered = self._recovery_fixture()
        with self._write_note("Alpha body\n"), \
             patch.object(driver.filing, "file_transcript",
                          side_effect=[[initial], [recovered]]), \
             patch.object(driver.coverage, "check_coverage",
                          side_effect=[[{"page": 2}], [{"page": 3}]]), \
             patch.object(driver.coverage, "missing_text",
                          return_value="missing page text " * 60), \
             patch.object(driver, "_log_err") as log_err, \
             patch.object(driver, "_mark_done") as mark_done, \
             patch.object(vault, "git_commit") as git_commit, \
             self.assertRaises(RuntimeError):
            driver._process_doc(str(self.vault / "lecture.pdf"))
        git_commit.assert_not_called()
        mark_done.assert_not_called()  # retryable: never marked done
        self.assertTrue(
            any("still uncovered" in str(call) or "uncovered" in str(call)
                for call in log_err.call_args_list),
            "the residual-coverage diagnostic must be preserved")
        self.assertNotIn("01-Notes/Alpha.md",
                         git(self.vault, "show", "--name-only", "--format=", "HEAD"))
        self.assertNotIn("01-Notes/Beta.md",
                         git(self.vault, "show", "--name-only", "--format=", "HEAD"))

    def test_extraction_failure_leaves_document_uncommitted_and_retryable(self):
        # embedded-exercise extraction failure must not commit or complete
        # the document: retries must reach it again, with the diagnostic kept
        with self._write_note("Alpha body\n"), \
             patch.object(driver.filing, "file_transcript",
                          side_effect=lambda transcript, source_name, review_flags:
                          [vault.write_note(title="Alpha", course="C1", tags=[],
                                            source="src.pdf", created="2026-01-01",
                                            status="clean", body="Alpha body\n")]), \
             patch.object(driver.exercises, "extract_embedded_exercises",
                          side_effect=RuntimeError("exercise splitter exploded")), \
             patch.object(driver, "_log_err") as log_err, \
             patch.object(driver, "_mark_done") as mark_done, \
             patch.object(vault, "git_commit") as git_commit, \
             self.assertRaises(RuntimeError):
            driver._process_doc(str(self.vault / "lecture.pdf"))
        git_commit.assert_not_called()
        mark_done.assert_not_called()  # retryable: never marked done
        self.assertTrue(
            any("embedded-exercise extraction failed" in str(call)
                for call in log_err.call_args_list),
            "the extraction diagnostic must be preserved")
        self.assertNotIn("01-Notes/Alpha.md",
                         git(self.vault, "show", "--name-only", "--format=", "HEAD"))


class DoneStateDurabilityTests(unittest.TestCase):
    """Fixture-only: done.json is completion state -- a corrupt/unreadable
    ledger must fail loudly (never silently reprocess the corpus) and
    _mark_done must write atomically and durably (no truncation, no
    partial file, no stray temp on success)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.done = self.tmp / "done.json"
        patcher = patch.object(driver, "DONE", str(self.done))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_corrupt_done_json_fails_loud_and_run_aborts(self):
        self.done.write_text("{not json at all", encoding="utf-8")
        with self.assertRaises(RuntimeError) as caught:
            driver._load_done()
        self.assertIn(str(self.done), str(caught.exception))
        # _run aborts before processing any document
        with patch.object(driver, "_reindex_sources"), \
             patch.object(driver, "_doc_order",
                          return_value=[(str(self.tmp / "x.pdf"), "k")]), \
             patch.object(driver, "_process_doc") as process_doc, \
             self.assertRaises(RuntimeError):
            driver._run(False)
        process_doc.assert_not_called()

    def test_unreadable_done_json_fails_loud_with_path(self):
        self.done.mkdir()  # a directory at the ledger path: unreadable
        with self.assertRaises(RuntimeError) as caught:
            driver._load_done()
        self.assertIn(str(self.done), str(caught.exception))

    def test_missing_done_json_is_a_fresh_start(self):
        self.assertEqual(driver._load_done(), {})
        with patch.object(driver, "_reindex_sources"), \
             patch.object(driver, "_doc_order",
                          return_value=[(str(self.tmp / "x.pdf"), "k")]), \
             patch.object(driver, "_process_doc") as process_doc:
            driver._run(False)
        process_doc.assert_called_once()

    def test_mark_done_preserves_prior_entries_and_stays_valid_json(self):
        self.done.write_text('{"old.pdf": {"type": "lecture", "notes": 3}}',
                             encoding="utf-8")
        driver._mark_done("new.pdf", {"type": "practice", "notes": 1})
        state = json.loads(self.done.read_text(encoding="utf-8"))
        self.assertEqual(state["old.pdf"], {"type": "lecture", "notes": 3})
        self.assertEqual(state["new.pdf"], {"type": "practice", "notes": 1})

    def test_failed_write_keeps_previous_complete_state_and_no_stray_temp(self):
        driver._mark_done("a.pdf", {"type": "lecture", "notes": 2})
        before = self.done.read_text(encoding="utf-8")
        with patch.object(driver, "_log_err") as log_err, \
             patch.object(driver.json, "dump",
                          side_effect=OSError("disk full")):
            driver._mark_done("b.pdf", {"type": "lecture", "notes": 9})
        # the on-disk ledger still holds the previous COMPLETE state
        self.assertEqual(self.done.read_text(encoding="utf-8"), before)
        self.assertNotIn("b.pdf", json.loads(before))
        self.assertTrue(log_err.called)  # failure logged, not silent
        # and the success path leaves no stray temp file behind
        driver._mark_done("c.pdf", {"type": "practice", "notes": 1})
        self.assertEqual(list(self.tmp.glob("done.json.*")), [])
        state = json.loads(self.done.read_text(encoding="utf-8"))
        self.assertIn("a.pdf", state)
        self.assertIn("c.pdf", state)
        self.assertNotIn("b.pdf", state)


if __name__ == "__main__":
    unittest.main()
