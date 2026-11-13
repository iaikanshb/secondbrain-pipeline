"""Characterization: the ACTUAL vault write and Git commit of the driver.

Temporary vault and a disposable Git repository only: no live-vault, no
frozen-checkout, no network, no install.  The vault writer and the Git
commit are the REAL implementations; only the model call, the
transcription and the analysis boundaries are faked.

This is the Phase 0 step 3 item that the mocked golden master left open:
what actually lands in the vault, what actually reaches the commit, and
what survives an interruption between the write and the commit.
"""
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


if __name__ == "__main__":
    unittest.main()
