"""Offline tests for the deterministic course-MOC preparation and the staged
course-MOC route (moc-course-staged-6915).

Synthetic fixtures and mocked clients only: no model call, no endpoint, no
network, no Git, no live-vault or frozen-checkout access, no install.  The
legacy route keeps its exact semantics (early None cases, sorted filename
reads, YAML skip, read-error propagation, (created, title) sort, exact
body/title/tags/empty source/date/type and write_moc(overwrite=True)) and the
staged route stages the PREPARED/CACHED candidate with zero model,
preparation, live-scan, reconcile, legacy-writer, embedding, cards or done
calls.
"""
import builtins
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import courses as courses_mod
import embeddings
import flashcards
import gemini_client
import moc
import vault
import vault_staging as vs


def lecture_moc(title, course="CS-1", created="2026-01-01", moc_type="lecture-moc"):
    return ("---\n"
            f"title: {title}\n"
            f"type: {moc_type}\n"
            f"course: {course}\n"
            f"tags: [moc]\n"
            f"source: []\n"
            f"created: {created}\n"
            "status: clean\n"
            "---\n\n"
            f"{title} body\n")


def record(title, course="CS-1", created="2026-01-01", moc_type="lecture-moc"):
    """A cached lecture-MOC projection record (exactly title/course/type/
    created)."""
    return {"title": title, "course": course, "type": moc_type,
            "created": created}


def candidate(body, **overrides):
    """A prepared/cached course-MOC candidate record.  The forged "source"
    and the forged "moc_type" are deliberate: the staged route must ignore
    both (the trusted source and the entrypoint decide)."""
    record_ = {
        "title": "CS-1 Course MOC",
        "course": "CS-1",
        "tags": ["moc", "course-moc"],
        "source": "forged.pdf",
        "created": "2026-02-01",
        "moc_type": "lecture-moc",
        "status": "clean",
        "body": body,
    }
    record_.update(overrides)
    return record_


EXPECTED_BODY = (
    "## CS-1 -- Course Overview\n"
    "\n"
    "Every lecture processed for this course, in order:\n"
    "\n"
    "- [[L1]] (2026-01-01)\n"
    "- [[L2]] (2026-01-02)"
)


class LegacyCourseRouteTests(unittest.TestCase):
    """The legacy live course-MOC route is unchanged by the refactor."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.moc_dir = self.tree / "05-MOCs"
        self.moc_dir.mkdir()
        for attr, value in (
                ("VAULT", str(self.tree / "vault")),
                ("MOCS", str(self.moc_dir)),
                ("NOTES", str(self.tree / "01-Notes")),
                ("PRACTICE", str(self.tree / "04-Practice"))):
            patcher = patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.write_calls = []

    def _write_moc(self, **kwargs):
        self.write_calls.append(kwargs)
        path = self.moc_dir / (kwargs["title"] + ".md")
        path.write_text(kwargs["body"], encoding="utf-8")
        return str(path)

    def _seed_vault(self):
        (self.moc_dir / "A lecture.md").write_text(
            lecture_moc("L2", created="2026-01-02"))
        (self.moc_dir / "B lecture.md").write_text(
            lecture_moc("L1", created="2026-01-01"))
        (self.moc_dir / "C course.md").write_text(
            lecture_moc("CM", moc_type="course-moc"))
        (self.moc_dir / "D other course.md").write_text(
            lecture_moc("OL", course="CS-2"))
        (self.moc_dir / "E malformed.md").write_text(
            "---\ntitle: [unclosed\n---\n\nbody\n")
        (self.moc_dir / "F plain.md").write_text("no frontmatter here\n")
        (self.moc_dir / "notes.txt").write_text("not a markdown file\n")

    def test_collector_sort_and_writer_kwargs(self):
        self._seed_vault()
        with patch.object(vault, "write_moc", self._write_moc):
            path = moc.build_course_moc("CS-1", "2026-02-01")

        self.assertEqual(len(self.write_calls), 1)
        kwargs = self.write_calls[0]
        self.assertEqual(kwargs["title"], "CS-1 Course MOC")
        self.assertEqual(kwargs["course"], "CS-1")
        self.assertEqual(kwargs["tags"], ["moc", "course-moc"])
        self.assertEqual(kwargs["source"], "")
        self.assertEqual(kwargs["created"], "2026-02-01")
        self.assertEqual(kwargs["moc_type"], "course-moc")
        self.assertTrue(kwargs["overwrite"])
        # only the matching lecture MOCs, sorted by (created, title)
        self.assertEqual(kwargs["body"], EXPECTED_BODY)
        # the legacy route returns the REAL live path
        self.assertIsInstance(path, str)
        self.assertEqual(path, str(self.moc_dir / "CS-1 Course MOC.md"))

    def test_early_none_cases_without_any_write(self):
        self._seed_vault()
        with patch.object(vault, "write_moc", self._write_moc):
            self.assertIsNone(moc.build_course_moc("", "2026-02-01"))
            self.assertIsNone(moc.build_course_moc("CS-9", "2026-02-01"))
        self.assertEqual(self.write_calls, [])
        # a missing MOC directory is an early None, not an error
        patcher = patch.object(config, "MOCS", str(self.tree / "missing"))
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch.object(vault, "write_moc", self._write_moc):
            self.assertIsNone(moc.build_course_moc("CS-1", "2026-02-01"))
        self.assertEqual(self.write_calls, [])

    def test_read_error_is_not_swallowed(self):
        (self.moc_dir / "A lecture.md").write_text(
            lecture_moc("L1"))
        real_open = builtins.open

        def failing_open(path, *args, **kwargs):
            if str(path).endswith("A lecture.md"):
                raise OSError("simulated read failure")
            return real_open(path, *args, **kwargs)

        with patch.object(vault, "write_moc", self._write_moc), \
             patch.object(builtins, "open", failing_open):
            with self.assertRaises(OSError):
                moc.build_course_moc("CS-1", "2026-02-01")
        self.assertEqual(self.write_calls, [])


class ProjectionPreparationTests(unittest.TestCase):
    """The explicit projection preparation: no scan, no model, no mutation."""

    def test_projection_preparation_without_any_scan_or_model(self):
        scan = Mock(side_effect=AssertionError("live scan called"))
        opener = Mock(side_effect=AssertionError("live read called"))
        records = [record("L2", created="2026-01-02"), record("L1")]
        before = [dict(r) for r in records]
        with patch.object(moc.os, "listdir", scan), \
             patch.object(builtins, "open", opener), \
             patch.object(gemini_client, "text_call", scan), \
             patch.object(gemini_client, "json_call", scan):
            candidate_ = moc.prepare_course_moc("CS-1", "2026-02-01", records)
        self.assertIsNone(scan.call_args)
        self.assertIsNone(opener.call_args)
        assert candidate_ is not None
        self.assertEqual(candidate_["title"], "CS-1 Course MOC")
        self.assertEqual(candidate_["course"], "CS-1")
        self.assertEqual(candidate_["tags"], ["moc", "course-moc"])
        self.assertEqual(candidate_["source"], "")
        self.assertEqual(candidate_["created"], "2026-02-01")
        self.assertEqual(candidate_["moc_type"], "course-moc")
        self.assertEqual(candidate_["body"], EXPECTED_BODY)
        # the caller's records are never mutated
        self.assertEqual(records, before)

    def test_no_matching_lectures_is_none(self):
        records = [record("L1", course="CS-2"), record("CM", moc_type="course-moc")]
        self.assertIsNone(moc.prepare_course_moc("CS-1", "2026-02-01", records))

    def test_invalid_projections_fail_loudly_and_early(self):
        writer = Mock(side_effect=AssertionError("writer called"))
        model = Mock(side_effect=AssertionError("model called"))
        cases = [
            ([{"title": "L1", "course": "CS-1", "type": "lecture-moc"}],
             ValueError),                                   # missing key
            ([{"title": "L1", "course": "CS-1", "type": "lecture-moc",
               "created": "2026-01-01", "extra": 1}], ValueError),  # extra key
            ([{"title": "L1", "course": "CS-1", "type": "lecture-moc",
               "created": 5}], TypeError),                   # wrong type
            ([("not", "a", "dict")], TypeError),             # wrong record
            ("not-a-list", TypeError),                       # wrong container
            ([{"title": " ", "course": "CS-1", "type": "lecture-moc",
               "created": "2026-01-01"}], ValueError),      # empty title
        ]
        for records, expected in cases:
            with patch.object(vault, "write_moc", writer), \
                 patch.object(gemini_client, "text_call", model), \
                 patch.object(gemini_client, "json_call", model):
                with self.assertRaises(expected):
                    getattr(moc, 'prepare_course_moc')("CS-1", "2026-02-01", records)
        self.assertIsNone(writer.call_args)
        self.assertIsNone(model.call_args)


class StagedCourseRouteTests(unittest.TestCase):
    """The staged course-MOC route: one prepared/cached record in, one
    manifest out, nothing else."""

    ORIGINAL = (
        b"---\ntitle: CS-1 Course MOC\ntype: course-moc\ncourse: CS-1\n"
        b"tags: [moc]\nsource: []\ncreated: 2020-01-01\nstatus: clean\n"
        b"user_pref: keepme\nnested:\n  deep: value\n---\n\nold body\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault_root = self.tree / "vault"
        for sub in ("01-Notes", "04-Practice", "05-MOCs"):
            (self.vault_root / sub).mkdir(parents=True)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        for attr, value in (
                ("VAULT", str(self.vault_root)),
                ("NOTES", str(self.vault_root / "01-Notes")),
                ("PRACTICE", str(self.vault_root / "04-Practice")),
                ("MOCS", str(self.vault_root / "05-MOCs"))):
            patcher = patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        vs.initialize_stage(str(self.vault_root), str(self.stage))

        # hard deniers: the staged route must make NONE of these calls
        self.deniers = {}
        targets = [
            ("gemini text_call", gemini_client, "text_call"),
            ("gemini json_call", gemini_client, "json_call"),
            ("preparer", moc, "prepare_course_moc"),
            ("live scan", moc, "_collect_lecture_mocs"),
            ("legacy writer", vault, "write_moc"),
            ("reconcile", courses_mod, "reconcile"),
            ("embedding", embeddings, "reindex_note"),
            ("git", vault, "git_commit"),
            ("cards", flashcards, "append_flashcards"),
        ]
        for name, module, attr in targets:
            mock_obj = Mock(side_effect=AssertionError(name + " called"))
            self.deniers[name] = mock_obj
            patcher = patch.object(module, attr, mock_obj)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _assert_deniers_untouched(self):
        for name, mock_obj in self.deniers.items():
            self.assertIsNone(mock_obj.call_args, name)

    def test_stages_protected_course_proposal(self):
        (self.vault_root / "05-MOCs" / "CS-1 Course MOC.md").write_bytes(
            self.ORIGINAL)
        body = EXPECTED_BODY

        manifest = moc.stage_course_moc(
            candidate(body), source_name="weird, name.pdf",
            stage_root=str(self.stage), proposal_id="course-1")

        self.assertIsInstance(manifest, dict)
        self.assertEqual(manifest["relative_path"],
                         "05-MOCs/CS-1 Course MOC.md")
        self.assertEqual(manifest["target_state"], "protected")
        self.assertEqual(manifest["proposal_id"], "course-1")

        staged = (self.stage / "proposals" / "course-1"
                  / "proposal.md").read_bytes().decode()
        # the supplied body bytes are staged exactly
        self.assertTrue(staged.endswith(body))
        # the KIND is fixed by the entrypoint (the forged type is ignored)
        self.assertIn("type: course-moc", staged)
        # the trusted comma-bearing client label is ONE literal label and
        # the forged candidate identity is ignored
        self.assertIn("- weird, name.pdf", staged)
        self.assertNotIn("forged.pdf", staged)
        # the accepted adapter protects the existing personal metadata and
        # the earlier date of the existing target
        self.assertIn("user_pref: keepme", staged)
        self.assertIn("deep: value", staged)
        self.assertIn("created: 2020-01-01", staged)

        # the live vault is untouched: original bytes intact, nothing new
        self.assertEqual(
            (self.vault_root / "05-MOCs" / "CS-1 Course MOC.md").read_bytes(),
            self.ORIGINAL)
        self.assertEqual([p.name for p in
                          (self.vault_root / "05-MOCs").iterdir()],
                         ["CS-1 Course MOC.md"])
        self._assert_deniers_untouched()

    def test_empty_trusted_source_is_allowed_for_the_aggregate(self):
        manifest = moc.stage_course_moc(
            candidate(EXPECTED_BODY), source_name="",
            stage_root=str(self.stage), proposal_id="course-2")
        self.assertEqual(manifest["target_state"], "new-proposal")
        staged = (self.stage / "proposals" / "course-2"
                  / "proposal.md").read_bytes().decode()
        self.assertIn("source: []", staged)
        self.assertNotIn("forged.pdf", staged)
        self._assert_deniers_untouched()

    def test_cached_replay_makes_no_request_and_rewrites_nothing(self):
        first = moc.stage_course_moc(
            candidate(EXPECTED_BODY), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="course-3")
        manifest_bytes = (self.stage / "proposals" / "course-3"
                          / "manifest.json").read_bytes()
        proposal_bytes = (self.stage / "proposals" / "course-3"
                          / "proposal.md").read_bytes()

        second = moc.stage_course_moc(
            candidate(EXPECTED_BODY), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="course-3")

        self.assertEqual(first, second)
        self.assertEqual((self.stage / "proposals" / "course-3"
                          / "manifest.json").read_bytes(), manifest_bytes)
        self.assertEqual((self.stage / "proposals" / "course-3"
                          / "proposal.md").read_bytes(), proposal_bytes)
        self._assert_deniers_untouched()

    def test_conflict_retains_the_ready_artifact(self):
        moc.stage_course_moc(
            candidate(EXPECTED_BODY), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="course-4")
        manifest_bytes = (self.stage / "proposals" / "course-4"
                          / "manifest.json").read_bytes()
        proposal_bytes = (self.stage / "proposals" / "course-4"
                          / "proposal.md").read_bytes()

        with self.assertRaises(vs.StagingError):
            moc.stage_course_moc(
                candidate(EXPECTED_BODY + "- [[EXTRA]] (2026-03-01)\n"),
                source_name="src.pdf", stage_root=str(self.stage),
                proposal_id="course-4")

        # the ready proposal is retained unchanged: evidence is preserved
        self.assertEqual((self.stage / "proposals" / "course-4"
                          / "manifest.json").read_bytes(), manifest_bytes)
        self.assertEqual((self.stage / "proposals" / "course-4"
                          / "proposal.md").read_bytes(), proposal_bytes)

    def test_invalid_stage_inputs_fail_closed_before_any_artifact(self):
        good = candidate(EXPECTED_BODY)

        with self.assertRaises(ValueError):
            moc.stage_course_moc(candidate(""), source_name="src.pdf",
                                 stage_root=str(self.stage),
                                 proposal_id="course-5")
        for bad in ("not-a-dict", candidate("## x", title=""),
                    candidate("## x", tags="notalist"),
                    candidate("## x", course=5),
                    candidate("## x", created=None)):
            with self.assertRaises((TypeError, ValueError)):
                getattr(moc, 'stage_course_moc')(bad, source_name="src.pdf",
                                     stage_root=str(self.stage),
                                     proposal_id="course-5")
        for bad_id in ("bad id", "x" * 200, ""):
            with self.assertRaises((vs.StagingError, TypeError)):
                moc.stage_course_moc(good, source_name="src.pdf",
                                     stage_root=str(self.stage),
                                     proposal_id=bad_id)
        with self.assertRaises(vault.MetadataError):
            moc.stage_course_moc(good, source_name="   ",
                                 stage_root=str(self.stage),
                                 proposal_id="course-5")
        # an uninitialized stage root is never auto-initialized
        fresh = self.tree / "stage-fresh"
        fresh.mkdir()
        with self.assertRaises(vs.StagingError):
            moc.stage_course_moc(good, source_name="src.pdf",
                                 stage_root=str(fresh), proposal_id="course-5")
        self.assertEqual(list(fresh.iterdir()), [])

        # nothing was published by any of the failing calls
        self.assertFalse((self.stage / "proposals").exists())
        self._assert_deniers_untouched()


if __name__ == "__main__":
    unittest.main()
