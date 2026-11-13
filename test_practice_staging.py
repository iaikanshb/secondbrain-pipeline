"""Offline tests for the shared practice preparation and the staged
practice route (practice-staged-0386).

Synthetic fixtures and mocked clients only: no model call, no endpoint, no
network, no Git, no live-vault or frozen-checkout access, no install.  The
legacy route keeps its exact semantics (same prompt, same json client call,
same writer kwargs, same real path) and the staged route stages the
PREPARED/CACHED record with zero model, preparation, embedding, reconcile,
legacy-writer, cards or done calls.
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
import practice
import vault
import vault_staging as vs


PROPOSED = {
    "title": "Ex1",
    "course": "CS-1",
    "tags": ["paper"],
    "body": (
        "## Problems\n\n"
        "1. First question\n"
        "   (a) sub-part one\n"
        "   (b) sub-part two\n\n"
        "2. Second question\n\n"
        "(tests: [[Concept A]], [[Ghost Note]])\n"
    ),
}


def candidate(body, **overrides):
    """A prepared/cached candidate record (the shape prepare_candidate
    produces).  The forged "source" is deliberate: the staged route must
    ignore it in favour of the trusted client source."""
    record = {
        "title": "Ex1",
        "course": "CS-1",
        "tags": ["paper"],
        "source": "forged.pdf",
        "created": "2026-01-01",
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
        self.practice_dir = Path(tmp.name) / "practice"
        self.practice_dir.mkdir()
        self.calls = []
        self.existing = [{"title": "Concept A", "tags": ["x"],
                          "course": "CS-1"}]

    def _fake_json_call(self):
        def json_call(prompt, *args, **kwargs):
            self.calls.append(("json_call", prompt))
            return dict(PROPOSED)
        return json_call

    def _fake_write_practice(self):
        def write_practice(**kwargs):
            self.calls.append(("write_practice", kwargs))
            path = self.practice_dir / (kwargs["title"] + ".md")
            path.write_text(kwargs["body"], encoding="utf-8")
            return str(path)
        return write_practice

    def _run(self, review_flags=(2,)):
        with patch.object(gemini_client, "json_call",
                          self._fake_json_call()), \
             patch.object(vault, "existing_notes", lambda: list(self.existing)), \
             patch.object(vault, "known_courses", lambda: ["CS-1"]), \
             patch.object(vault, "write_practice", self._fake_write_practice()):
            return practice.file_practice("TRANSCRIPT-TEXT", "src.pdf",
                                          list(review_flags))

    def test_legacy_prompt_flags_numbering_and_writer_kwargs(self):
        path = self._run()

        self.assertEqual([c[0] for c in self.calls],
                         ["json_call", "write_practice"])
        prompt = self.calls[0][1]
        self.assertIn("- Concept A -- x", prompt)
        self.assertIn("CS-1", prompt)
        self.assertIn("src.pdf", prompt)
        self.assertIn("TRANSCRIPT-TEXT", prompt)

        kwargs = self.calls[1][1]
        self.assertEqual(kwargs["title"], "Ex1")
        self.assertEqual(kwargs["course"], "CS-1")
        self.assertEqual(kwargs["tags"], ["paper"])
        self.assertEqual(kwargs["source"], "src.pdf")
        self.assertEqual(kwargs["created"], datetime.date.today().isoformat())
        self.assertEqual(kwargs["status"], "review-needed")
        # the original numbered problem and its sub-parts are kept verbatim
        self.assertIn("1. First question\n   (a) sub-part one\n   (b) sub-part two",
                      kwargs["body"])
        # the valid link survives, the invented one is defused to plain text
        self.assertIn("[[Concept A]]", kwargs["body"])
        self.assertNotIn("[[Ghost Note]]", kwargs["body"])
        self.assertIn("Ghost Note", kwargs["body"])
        # the review flag note is prepended
        self.assertTrue(kwargs["body"].startswith(
            "> [!review] OCR verification flagged page(s) 2 of `src.pdf`"))
        # the legacy route returns the REAL live path
        self.assertIsInstance(path, str)
        self.assertEqual(path, str(self.practice_dir / "Ex1.md"))
        self.assertTrue(Path(path).exists())

    def test_prepare_candidate_returns_the_written_kwargs(self):
        with patch.object(gemini_client, "json_call", self._fake_json_call()), \
             patch.object(vault, "existing_notes", lambda: list(self.existing)), \
             patch.object(vault, "known_courses", lambda: ["CS-1"]):
            record = practice.prepare_candidate("TRANSCRIPT-TEXT", "src.pdf",
                                                 [2])
        self.assertEqual(set(record),
                         {"title", "course", "tags", "source", "created",
                          "status", "body"})
        self.assertEqual(record["title"], "Ex1")
        self.assertEqual(record["course"], "CS-1")
        self.assertEqual(record["tags"], ["paper"])
        self.assertEqual(record["source"], "src.pdf")
        self.assertEqual(record["created"], datetime.date.today().isoformat())
        self.assertEqual(record["status"], "review-needed")
        self.assertIn("1. First question", record["body"])


class StagedRouteTests(unittest.TestCase):
    """The staged practice route: one prepared/cached record in, one
    manifest out, nothing else."""

    ORIGINAL = (
        b"---\ntitle: Ex1\ntype: practice\ncourse: CS-1\ntags: [old]\n"
        b"source: old.pdf\ncreated: 2020-01-01\nstatus: clean\n"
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
            ("gemini json_call", gemini_client, "json_call"),
            ("gemini text_call", gemini_client, "text_call"),
            ("preparer", practice, "prepare_candidate"),
            ("legacy writer", vault, "write_practice"),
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

    def test_stages_protected_practice_target_with_the_exact_body(self):
        (self.vault_root / "04-Practice" / "Ex1.md").write_bytes(self.ORIGINAL)
        body = "## Problems\n\n1. First question\n   (a) sub-part one\n"

        manifest = practice.stage_practice(
            candidate(body), source_name="weird, name.pdf",
            stage_root=str(self.stage), proposal_id="practice-1")

        self.assertIsInstance(manifest, dict)
        self.assertEqual(manifest["relative_path"], "04-Practice/Ex1.md")
        self.assertEqual(manifest["target_state"], "protected")
        self.assertEqual(manifest["proposal_id"], "practice-1")

        staged = (self.stage / "proposals" / "practice-1"
                  / "proposal.md").read_bytes().decode()
        # the cached body is staged byte for byte
        self.assertTrue(staged.endswith(body))
        self.assertIn("   (a) sub-part one", staged)
        # the trusted comma-bearing client label is ONE literal label, and
        # the forged candidate identity is ignored
        self.assertIn("- weird, name.pdf", staged)
        self.assertNotIn("forged.pdf", staged)
        # the accepted adapter preserves the unknown personal metadata and
        # the earlier date of the existing target
        self.assertIn("user_pref: keepme", staged)
        self.assertIn("deep: value", staged)
        self.assertIn("created: 2020-01-01", staged)

        # the live vault is untouched: original bytes intact, nothing new
        self.assertEqual(
            (self.vault_root / "04-Practice" / "Ex1.md").read_bytes(),
            self.ORIGINAL)
        self.assertEqual([p.name for p in
                          (self.vault_root / "04-Practice").iterdir()],
                         ["Ex1.md"])
        self._assert_deniers_untouched()

    def test_exact_cached_replay_makes_no_request_and_rewrites_nothing(self):
        body = "## Problems\n\n1. First question\n"
        first = practice.stage_practice(
            candidate(body), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="practice-2")
        manifest_bytes = (self.stage / "proposals" / "practice-2"
                          / "manifest.json").read_bytes()
        proposal_bytes = (self.stage / "proposals" / "practice-2"
                          / "proposal.md").read_bytes()

        second = practice.stage_practice(
            candidate(body), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="practice-2")

        self.assertEqual(first, second)
        self.assertEqual((self.stage / "proposals" / "practice-2"
                          / "manifest.json").read_bytes(), manifest_bytes)
        self.assertEqual((self.stage / "proposals" / "practice-2"
                          / "proposal.md").read_bytes(), proposal_bytes)
        self._assert_deniers_untouched()

    def test_changed_candidate_conflicts_and_retains_the_ready_artifact(self):
        first_body = "## Problems\n\n1. First question\n"
        practice.stage_practice(
            candidate(first_body), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="practice-3")
        manifest_bytes = (self.stage / "proposals" / "practice-3"
                          / "manifest.json").read_bytes()
        proposal_bytes = (self.stage / "proposals" / "practice-3"
                          / "proposal.md").read_bytes()

        with self.assertRaises(vs.StagingError):
            practice.stage_practice(
                candidate("## Problems\n\n1. CHANGED question\n"),
                source_name="src.pdf", stage_root=str(self.stage),
                proposal_id="practice-3")

        # the ready proposal is retained unchanged: evidence is preserved
        self.assertEqual((self.stage / "proposals" / "practice-3"
                          / "manifest.json").read_bytes(), manifest_bytes)
        self.assertEqual((self.stage / "proposals" / "practice-3"
                          / "proposal.md").read_bytes(), proposal_bytes)

    def test_changed_base_conflicts_and_retains_the_ready_artifact(self):
        (self.vault_root / "04-Practice" / "Ex1.md").write_bytes(self.ORIGINAL)
        body = "## Problems\n\n1. First question\n"
        practice.stage_practice(
            candidate(body), source_name="src.pdf",
            stage_root=str(self.stage), proposal_id="practice-4")
        manifest_bytes = (self.stage / "proposals" / "practice-4"
                          / "manifest.json").read_bytes()

        # the live target changes underneath the staged proposal
        (self.vault_root / "04-Practice" / "Ex1.md").write_bytes(
            self.ORIGINAL.replace(b"old body", b"changed body"))

        with self.assertRaises(vs.StagingError):
            practice.stage_practice(
                candidate(body), source_name="src.pdf",
                stage_root=str(self.stage), proposal_id="practice-4")
        self.assertEqual((self.stage / "proposals" / "practice-4"
                          / "manifest.json").read_bytes(), manifest_bytes)

    def test_invalid_inputs_fail_closed_before_any_artifact(self):
        good = candidate("## Problems\n\n1. First question\n")

        # invalid body
        with self.assertRaises(ValueError):
            practice.stage_practice(candidate(""), source_name="src.pdf",
                                    stage_root=str(self.stage),
                                    proposal_id="practice-5")
        # invalid cached shapes
        for bad in ("not-a-dict", candidate("## x", title=""),
                    candidate("## x", tags="notalist"),
                    candidate("## x", course=5),
                    candidate("## x", created=None),
                    candidate("## x", status=None)):
            with self.assertRaises((TypeError, ValueError)):
                getattr(practice, 'stage_practice')(bad, source_name="src.pdf",
                                        stage_root=str(self.stage),
                                        proposal_id="practice-5")
        # invalid proposal id
        for bad_id in ("bad id", "x" * 200, ""):
            with self.assertRaises((vs.StagingError, TypeError)):
                practice.stage_practice(good, source_name="src.pdf",
                                        stage_root=str(self.stage),
                                        proposal_id=bad_id)
        # invalid trusted source label (nonempty whitespace only)
        with self.assertRaises(vault.MetadataError):
            practice.stage_practice(good, source_name="   ",
                                    stage_root=str(self.stage),
                                    proposal_id="practice-5")
        # invalid root: an uninitialized stage root is never auto-initialized
        fresh = self.tree / "stage-fresh"
        fresh.mkdir()
        with self.assertRaises(vs.StagingError):
            practice.stage_practice(good, source_name="src.pdf",
                                    stage_root=str(fresh),
                                    proposal_id="practice-5")
        self.assertEqual(list(fresh.iterdir()), [])
        # invalid root: a stage root inside the vault is refused
        inside = self.vault_root / "stage-inside"
        inside.mkdir()
        with self.assertRaises(vs.UnsafePathError):
            practice.stage_practice(good, source_name="src.pdf",
                                    stage_root=str(inside),
                                    proposal_id="practice-5")

        # nothing was published by any of the failing calls
        self.assertFalse((self.stage / "proposals").exists())
        self._assert_deniers_untouched()


if __name__ == "__main__":
    unittest.main()
