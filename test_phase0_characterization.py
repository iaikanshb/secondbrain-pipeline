"""Phase0 step3: characterization of backfill.backfill._process_doc (op-b6eb).

These tests pin the CURRENT driver behavior with all model/filing/coverage/
moc/card/exercise/git boundaries mocked and real tiny note files on a
temporary vault. Findings that describe unsafe current behavior are labeled
LEGACY CHARACTERIZATION: passing here documents what the driver does today
and implies NO safety approval; the desired repairs are pending in Phase0.

Runs fully offline: the runner denies network and any mutation outside the
fresh temporary run tree before importing config/backfill.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config

# backfill/ is ALSO a namespace package directory; load the actual driver
# module from its file so attribute patching targets the real code.
_DRIVER = Path(__file__).resolve().parent / "backfill" / "backfill.py"
_spec = importlib.util.spec_from_file_location("backfill_driver", _DRIVER)
assert _spec is not None and _spec.loader is not None
backfill = importlib.util.module_from_spec(_spec)
sys.modules["backfill_driver"] = backfill
_spec.loader.exec_module(backfill)
assert backfill.__file__ is not None
assert Path(backfill.__file__).resolve() == _DRIVER
for _attr in ("ERRORS", "DONE", "TRANSCRIPTS", "_process_doc", "_mark_done"):
    assert hasattr(backfill, _attr), _attr

NOTE_BODY = "original concept body\n"
RECOVERED_BODY = "unique recovered concept body\n"


class ProcessDocCharacterizationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name)
        self.pdf = str(self.vault / "lec.pdf")
        Path(self.pdf).write_bytes(b"%PDF-fake")
        # temporary driver state paths (never the repo backfill/ dir)
        self.transcripts = self.vault / "transcripts"
        self.transcripts.mkdir()
        self.state = {}
        for attr, val in (("TRANSCRIPTS", str(self.transcripts)),
                          ("DONE", str(self.vault / "done.json")),
                          ("ERRORS", str(self.vault / "errors.log"))):
            # driver state must never touch the repo backfill/ directory
            assert hasattr(backfill, attr), attr  # module-level, pyright-quiet
            self.state[attr] = getattr(backfill, attr)
            self.addCleanup(setattr, backfill, attr, self.state[attr])
            setattr(backfill, attr, val)
        # recorded driver outcomes
        self.commits = []
        self.events = []
        self.marked = []
        self.calls = {"moc_titles": None, "card_bodies": None,
                      "practice_calls": [], "filing_calls": []}

        def rec_mark(name, info):
            self.events.append("done")
            self.marked.append((name, info))

        self._mark_patch = patch.object(backfill, "_mark_done",
                                        side_effect=rec_mark)
        self._mark_patch.start()
        self.addCleanup(self._mark_patch.stop)

    # ---------- boundary helpers ----------

    def _write_note(self, rel) -> str:
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(RECOVERED_BODY if p.name == "rec" else NOTE_BODY)
        return str(p)

    def _transcript(self, pages=("page one text " * 30,)):
        return list(pages), []

    def _filing_writer(self, rels_per_call):
        """filing.file_transcript fake that writes REAL tiny note files and
        records its calls, returning the written paths."""
        def file_transcript(transcript, name, review):
            i = min(len(self.calls["filing_calls"]), len(rels_per_call) - 1)
            rels = rels_per_call[i]
            self.calls["filing_calls"].append(
                {"name": name, "transcript_head": transcript[:40]})
            return [self._write_note(r) for r in rels]
        return file_transcript

    def _patch_boundaries(self, doc_type="lecture", written_rels=(("01-Notes/a",),),
                          missing=(), recovered_rels=(("01-Notes/rec",),),
                          exercises_frag=""):
        import coverage
        import exercises
        import filing
        import flashcards
        import moc
        import practice
        p = patch.object(backfill, "_full_transcript",
                         return_value=self._transcript())
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(backfill.classify, "classify_document",
                         return_value=doc_type)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(filing, "file_transcript",
                         side_effect=self._filing_writer(list(written_rels)))
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(coverage, "check_coverage", return_value=missing)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(coverage, "missing_text", return_value="missing text")
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(backfill, "_assessment_flags", return_value=[])
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(moc, "build_lecture_moc",
                         side_effect=lambda name, course, titles, today:
                         (self.calls.__setitem__("moc_titles", list(titles)),
                          str(self.vault / "05-MOCs" / "moc.md"))[1])
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(moc, "build_course_moc", return_value=None)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(flashcards, "generate_flashcards",
                         side_effect=lambda bodies:
                         (self.calls.__setitem__("card_bodies", list(bodies)),
                          [{"front": "f", "back": "b"}])[1])
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(flashcards, "append_flashcards",
                         return_value=str(self.vault / "06-Flashcards" / "f.md"))
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(practice, "file_practice",
                         side_effect=lambda frag, name, review:
                         (self.calls["practice_calls"].append(name),
                          str(self.vault / "04-Practice" / "p.md"))[1])
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(exercises, "extract_embedded_exercises",
                         return_value=exercises_frag)
        p.start()
        self.addCleanup(p.stop)
        def commit(msg, paths):
            self.events.append("commit")
            self.commits.append({"msg": msg, "paths": list(paths)})
        p = patch.object(backfill.vault, "git_commit", side_effect=commit)
        p.start()
        self.addCleanup(p.stop)
        self.lecture_boundaries = [coverage.check_coverage, coverage.missing_text,
                                   moc.build_lecture_moc, moc.build_course_moc,
                                   flashcards.generate_flashcards,
                                   flashcards.append_flashcards,
                                   exercises.extract_embedded_exercises]

    # ---------- case 1 ----------

    def test_lecture_coverage_recovery_commits_recovered_but_skips_layers(self):
        self._patch_boundaries(
            written_rels=[("01-Notes/a",), ("01-Notes/rec",)],
            missing=[{"page": 1}])
        # assessments cached by the (mocked) transcription stage
        (self.transcripts / "lec.pdf.pages.json").write_text(
            json.dumps({"assessments": [{"ok": True}]}))
        backfill._process_doc(self.pdf)
        # committed paths include BOTH the original and recovered notes,
        # original first, then recovery, then MOC, then flashcards
        self.assertEqual(len(self.commits), 1)
        paths = self.commits[0]["paths"]
        self.assertEqual(paths, [str(self.vault / "01-Notes/a"),
                                 str(self.vault / "01-Notes/rec"),
                                 str(self.vault / "05-MOCs/moc.md"),
                                 str(self.vault / "06-Flashcards/f.md")])
        self.assertEqual(self.events, ["commit", "done"])
        self.assertEqual((self.vault / "01-Notes/rec").read_text(), RECOVERED_BODY)
        recovered = [p for p in paths if p.endswith("rec")]
        self.assertEqual(len(recovered), 1, "recovered note must be committed")
        self.assertLess(paths.index(paths[0]), paths.index(recovered[0]))
        self.assertIn(self.vault / "05-MOCs", [Path(p).parent for p in paths])
        # LEGACY CHARACTERIZATION: the lecture MOC titles are built from the
        # first filing pass only -- the recovered note is absent -- and the
        # flashcard bodies come from the same pre-recovery note bodies.
        self.assertEqual(self.calls["moc_titles"], ["a"])
        self.assertNotIn("rec", self.calls["moc_titles"])
        self.assertEqual(self.calls["card_bodies"], [NOTE_BODY])
        self.assertNotIn(RECOVERED_BODY, self.calls["card_bodies"])
        # done recorded once with the aggregate count
        self.assertEqual(self.marked, [("lec.pdf",
                                        {"type": "lecture", "notes": len(paths),
                                         "date": self.marked[0][1]["date"]})])

    # ---------- case 2 ----------

    def test_practice_branch_skips_lecture_layers_and_commits_before_done(self):
        self._patch_boundaries(doc_type="practice",
                               written_rels=[("04-Practice/p",)])
        backfill._process_doc(self.pdf)
        # lecture-only layers never invoked on the practice branch
        for boundary in self.lecture_boundaries:
            boundary.assert_not_called()
        self.assertEqual(self.calls["filing_calls"], [])
        self.assertIsNone(self.calls["moc_titles"])
        self.assertIsNone(self.calls["card_bodies"])
        self.assertEqual(self.calls["practice_calls"],
                         ["lec.pdf"])  # direct practice path only
        self.assertEqual(self.commits, [{"msg": "Backfill lec.pdf as practice material",
                                         "paths": [str(self.vault / "04-Practice" / "p.md")]}])
        # commit happened before done-marking (mock records, no real git)
        self.assertEqual([m[0] for m in self.marked], ["lec.pdf"])
        self.assertEqual(self.events, ["commit", "done"])
        self.assertNotIn(str(backfill.DONE), self.commits[0]["paths"])

    # ---------- case 3 ----------

    def test_filing_failure_commits_nothing_and_never_marks_done(self):
        import filing
        self._patch_boundaries()
        with patch.object(filing, "file_transcript",
                          side_effect=RuntimeError("filing exploded")), \
                self.assertRaises(RuntimeError):
            backfill._process_doc(self.pdf)
        self.assertEqual(self.commits, [], "no commit on filing failure")
        self.assertEqual(self.marked, [], "doc must NOT be marked done")
        self.assertFalse(Path(backfill.DONE).exists())

    # ---------- case 4 ----------

    def test_commit_failure_leaves_doc_unmarked_for_retry(self):
        self._patch_boundaries()
        with patch.object(backfill.vault, "git_commit",
                          side_effect=RuntimeError("git failed")), \
                self.assertRaises(RuntimeError):
            backfill._process_doc(self.pdf)
        self.assertEqual(self.marked, [], "failed commit must not mark done")
        self.assertFalse(Path(backfill.DONE).exists())

    # ---------- case 5 ----------

    def test_embedded_exercise_failure_is_logged_but_still_commits_and_marks(self):
        import exercises
        self._patch_boundaries(exercises_frag="")  # extraction raises below
        with patch.object(exercises, "extract_embedded_exercises",
                          side_effect=RuntimeError("extractor blew up")):
            backfill._process_doc(self.pdf)  # does NOT propagate today
        err = Path(backfill.ERRORS).read_text()
        self.assertIn("embedded-exercise extraction failed", err)
        self.assertIn("extractor blew up", err)
        # LEGACY CHARACTERIZATION: extraction failure is swallowed; the run
        # still commits and marks done (partial lecture, exercises dropped).
        self.assertEqual(len(self.commits), 1)
        self.assertNotIn("embedded exercises", self.commits[0]["msg"])
        self.assertEqual([m[0] for m in self.marked], ["lec.pdf"])


if __name__ == "__main__":
    unittest.main()
