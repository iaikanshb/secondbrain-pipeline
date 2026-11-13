"""Offline tests for the shared lecture-MOC preparation and the staged
lecture-MOC route (moc-lecture-staged-ea28).

Synthetic fixtures and mocked clients only: no model call, no endpoint, no
network, no Git, no live-vault or frozen-checkout access, no install.  The
legacy route keeps its exact semantics (opening-line reads before the model
call, same prompt, same writer kwargs, same real path, the <2 early None)
and the staged route stages the PREPARED/CACHED record with zero model,
preparation, opening-line, live-note-scan, legacy-writer, reconcile,
embedding, cards or done calls.
"""
import datetime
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


NARRATIVE = "## Lecture walkthrough\n\n[[A]] explains the first idea.\n"


def candidate(body, **overrides):
    """A prepared/cached lecture-MOC candidate record (the shape
    prepare_lecture_candidate produces).  The forged "source" is
    deliberate: the staged route must ignore it."""
    record = {
        "title": "CS-1 - src MOC",
        "course": "CS-1",
        "tags": ["moc", "lecture-moc"],
        "source": "forged.pdf",
        "created": "2026-01-01",
        "moc_type": "lecture-moc",
        "status": "clean",
        "body": body,
    }
    record.update(overrides)
    return record


class LegacyRouteTests(unittest.TestCase):
    """The legacy live route is unchanged by the shared-helper extraction."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.moc_dir = Path(tmp.name) / "mocs"
        self.moc_dir.mkdir()
        self.calls = []

    def _patched(self, narrative=NARRATIVE, note_titles=("A", "B", "A")):
        def opening_line(title):
            self.calls.append(("opening_line", title))
            return f"opening of {title}"
        def text_call(prompt, *args, **kwargs):
            self.calls.append(("text_call", prompt))
            return narrative
        def write_moc(**kwargs):
            self.calls.append(("write_moc", kwargs))
            path = self.moc_dir / (kwargs["title"] + ".md")
            path.write_text(kwargs["body"], encoding="utf-8")
            return str(path)
        return (patch.object(moc, "_opening_line", opening_line),
                patch.object(gemini_client, "text_call", text_call),
                patch.object(vault, "write_moc", write_moc))

    def test_opening_reads_precede_the_model_call_and_kwargs_match(self):
        p_open, p_text, p_write = self._patched()
        with p_open, p_text, p_write:
            path = moc.build_lecture_moc("src.pdf", "CS-1",
                                         ["A", "B", "A"], "2026-01-01")

        # duplicate titles are de-duplicated, order preserved, and every
        # opening line is read BEFORE the model call
        self.assertEqual([c[0] for c in self.calls],
                         ["opening_line", "opening_line", "text_call",
                          "write_moc"])
        self.assertEqual([c[1] for c in self.calls[:2]], ["A", "B"])

        prompt = self.calls[2][1]
        self.assertIn('- "A" -- opening of A', prompt)
        self.assertIn('- "B" -- opening of B', prompt)
        self.assertNotIn('- "A" -- opening of A\n- "B" -- opening of B\n- "A"',
                         prompt)
        self.assertIn("src.pdf", prompt)

        kwargs = self.calls[3][1]
        self.assertEqual(kwargs["title"], "CS-1 - src MOC")
        self.assertEqual(kwargs["course"], "CS-1")
        self.assertEqual(kwargs["tags"], ["moc", "lecture-moc"])
        self.assertEqual(kwargs["source"], "src.pdf")
        self.assertEqual(kwargs["created"], "2026-01-01")
        self.assertEqual(kwargs["moc_type"], "lecture-moc")
        # the narrative is staged/written with the missing-note links added
        self.assertTrue(kwargs["body"].startswith("## Lecture walkthrough"))
        self.assertIn("[[A]]", kwargs["body"])
        self.assertTrue(kwargs["body"].endswith(
            "### Also from this lecture\n- [[B]]"))

        # the legacy route returns the REAL live path
        self.assertIsInstance(path, str)
        self.assertEqual(path, str(self.moc_dir / "CS-1 - src MOC.md"))
        assert path is not None
        self.assertTrue(Path(path).exists())

    def test_fewer_than_two_notes_returns_none_without_any_call(self):
        p_open, p_text, p_write = self._patched()
        with p_open, p_text, p_write:
            result = moc.build_lecture_moc("src.pdf", "CS-1", ["A"],
                                           "2026-01-01")
        self.assertIsNone(result)
        self.assertEqual(self.calls, [])

    def test_legacy_title_without_course(self):
        p_open, p_text, p_write = self._patched()
        with p_open, p_text, p_write:
            moc.build_lecture_moc("src.pdf", "", ["A", "B"], "2026-01-01")
        self.assertEqual(self.calls[3][1]["title"], "src MOC")

    def test_prepare_lecture_candidate_record(self):
        p_open, p_text, p_write = self._patched()
        with p_open, p_text, p_write:
            record = moc.prepare_lecture_candidate("src.pdf", "CS-1",
                                                   ["A", "B"], "2026-01-01")
        assert record is not None
        self.assertEqual(set(record),
                         {"title", "course", "tags", "source", "created",
                          "moc_type", "status", "body"})
        self.assertEqual(record["title"], "CS-1 - src MOC")
        self.assertEqual(record["course"], "CS-1")
        self.assertEqual(record["tags"], ["moc", "lecture-moc"])
        self.assertEqual(record["source"], "src.pdf")
        self.assertEqual(record["created"], "2026-01-01")
        self.assertEqual(record["moc_type"], "lecture-moc")
        self.assertEqual(record["status"], "clean")
        self.assertTrue(record["body"].endswith(
            "### Also from this lecture\n- [[B]]"))


class ProjectionTests(unittest.TestCase):
    """The explicit, narrow opening-line projection contract."""

    def test_projected_openings_avoid_any_live_read(self):
        denier = Mock(side_effect=AssertionError("live read called"))
        prompts = []

        def text_call(prompt, *args, **kwargs):
            prompts.append(prompt)
            return NARRATIVE

        with patch.object(moc, "_opening_line", denier), \
             patch.object(gemini_client, "text_call", text_call):
            record = moc.prepare_lecture_candidate(
                "src.pdf", "CS-1", ["A", "B"], "2026-01-01",
                opening_lines={"A": "cached opening A", "B": "cached opening B"})
        assert record is not None
        # no live note file was read at all
        self.assertIsNone(denier.call_args)
        # the projected opening lines reach the prompt (not the body)
        self.assertIn('- "A" -- cached opening A', prompts[0])
        self.assertIn('- "B" -- cached opening B', prompts[0])
        self.assertNotIn("opening of A", prompts[0])
        # the rest of the preparation is unchanged
        self.assertEqual(record["title"], "CS-1 - src MOC")
        self.assertTrue(record["body"].endswith(
            "### Also from this lecture\n- [[B]]"))

    def test_projection_contract_fails_loudly_before_the_model_call(self):
        denier = Mock(side_effect=AssertionError("model called"))
        cases = [
            ({"A": "op A"}, ValueError),            # missing title
            ({"A": "op A", "B": "op B", "C": "op C"}, ValueError),  # invented
            ({"A": "op A", "B": 7}, TypeError),       # wrong value type
            ("not-a-dict", TypeError),                # wrong container
        ]
        for projection, expected in cases:
            with patch.object(gemini_client, "text_call", denier):
                with self.assertRaises(expected):
                    moc.prepare_lecture_candidate(
                        "src.pdf", "CS-1", ["A", "B"], "2026-01-01",
                        opening_lines=projection)
        self.assertIsNone(denier.call_args)


class StagedRouteTests(unittest.TestCase):
    """The staged lecture-MOC route: one prepared/cached record in, one
    manifest out, nothing else."""

    ORIGINAL = (
        b"---\ntitle: CS-1 - src MOC\ntype: lecture-moc\ncourse: CS-1\n"
        b"tags: [moc]\nsource: old.pdf\ncreated: 2020-01-01\n"
        b"status: clean\nuser_pref: keepme\nnested:\n  deep: value\n"
        b"---\n\nold body\n")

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
            ("preparer", moc, "prepare_lecture_candidate"),
            ("opening line", moc, "_opening_line"),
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

    def test_stages_protected_moc_artifact_with_the_exact_body(self):
        (self.vault_root / "05-MOCs" / "CS-1 - src MOC.md").write_bytes(
            self.ORIGINAL)
        body = "## Lecture walkthrough\n\n[[A]] explains the first idea.\n"

        manifest = moc.stage_lecture_moc(
            candidate(body), source_name="weird, name.pdf",
            stage_root=str(self.stage), proposal_id="moc-1")

        self.assertIsInstance(manifest, dict)
        self.assertEqual(manifest["relative_path"], "05-MOCs/CS-1 - src MOC.md")
        self.assertEqual(manifest["target_state"], "protected")
        self.assertEqual(manifest["proposal_id"], "moc-1")

        staged = (self.stage / "proposals" / "moc-1"
                  / "proposal.md").read_bytes().decode()
        # the supplied body bytes are staged exactly
        self.assertTrue(staged.endswith(body))
        # the trusted comma-bearing client label is ONE literal label and
        # the forged candidate identity is ignored
        self.assertIn("- weird, name.pdf", staged)
        self.assertNotIn("forged.pdf", staged)
        # the accepted adapter preserves the unknown personal metadata and
        # the earlier date of the existing target
        self.assertIn("user_pref: keepme", staged)
        self.assertIn("deep: value", staged)
        self.assertIn("created: 2020-01-01", staged)
        self.assertIn("type: lecture-moc", staged)

        # the live vault is untouched: original bytes intact, nothing new
        self.assertEqual(
            (self.vault_root / "05-MOCs" / "CS-1 - src MOC.md").read_bytes(),
            self.ORIGINAL)
        self.assertEqual([p.name for p in
                          (self.vault_root / "05-MOCs").iterdir()],
                         ["CS-1 - src MOC.md"])
        self._assert_deniers_untouched()

    def test_cached_replay_makes_no_client_call_and_rewrites_nothing(self):
        body = "## Lecture walkthrough\n\n[[A]] explains the first idea.\n"
        first = moc.stage_lecture_moc(
            candidate(body), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="moc-2")
        manifest_bytes = (self.stage / "proposals" / "moc-2"
                          / "manifest.json").read_bytes()
        proposal_bytes = (self.stage / "proposals" / "moc-2"
                          / "proposal.md").read_bytes()

        second = moc.stage_lecture_moc(
            candidate(body), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="moc-2")

        self.assertEqual(first, second)
        self.assertEqual((self.stage / "proposals" / "moc-2"
                          / "manifest.json").read_bytes(), manifest_bytes)
        self.assertEqual((self.stage / "proposals" / "moc-2"
                          / "proposal.md").read_bytes(), proposal_bytes)
        self._assert_deniers_untouched()

    def test_conflict_retains_the_ready_artifact(self):
        first_body = "## Lecture walkthrough\n\n[[A]] explains it.\n"
        moc.stage_lecture_moc(
            candidate(first_body), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="moc-3")
        manifest_bytes = (self.stage / "proposals" / "moc-3"
                          / "manifest.json").read_bytes()
        proposal_bytes = (self.stage / "proposals" / "moc-3"
                          / "proposal.md").read_bytes()

        with self.assertRaises(vs.StagingError):
            moc.stage_lecture_moc(
                candidate("## Lecture walkthrough\n\n[[A]] CHANGED.\n"),
                source_name="src.pdf", stage_root=str(self.stage),
                proposal_id="moc-3")

        # the ready proposal is retained unchanged: evidence is preserved
        self.assertEqual((self.stage / "proposals" / "moc-3"
                          / "manifest.json").read_bytes(), manifest_bytes)
        self.assertEqual((self.stage / "proposals" / "moc-3"
                          / "proposal.md").read_bytes(), proposal_bytes)

    def test_invalid_inputs_fail_closed_before_any_artifact(self):
        good = candidate("## Lecture walkthrough\n")

        with self.assertRaises(ValueError):
            moc.stage_lecture_moc(candidate(""), source_name="src.pdf",
                                  stage_root=str(self.stage),
                                  proposal_id="moc-4")
        for bad in ("not-a-dict", candidate("## x", title=""),
                    candidate("## x", tags="notalist"),
                    candidate("## x", course=5),
                    candidate("## x", created=None),
                    candidate("## x", moc_type="course-moc")):
            with self.assertRaises((TypeError, ValueError)):
                getattr(moc, 'stage_lecture_moc')(bad, source_name="src.pdf",
                                      stage_root=str(self.stage),
                                      proposal_id="moc-4")
        for bad_id in ("bad id", "x" * 200, ""):
            with self.assertRaises((vs.StagingError, TypeError)):
                moc.stage_lecture_moc(good, source_name="src.pdf",
                                      stage_root=str(self.stage),
                                      proposal_id=bad_id)
        with self.assertRaises(vault.MetadataError):
            moc.stage_lecture_moc(good, source_name="   ",
                                  stage_root=str(self.stage),
                                  proposal_id="moc-4")
        # an uninitialized stage root is never auto-initialized
        fresh = self.tree / "stage-fresh"
        fresh.mkdir()
        with self.assertRaises(vs.StagingError):
            moc.stage_lecture_moc(good, source_name="src.pdf",
                                  stage_root=str(fresh), proposal_id="moc-4")
        self.assertEqual(list(fresh.iterdir()), [])

        # nothing was published by any of the failing calls
        self.assertFalse((self.stage / "proposals").exists())
        self._assert_deniers_untouched()


if __name__ == "__main__":
    unittest.main()
