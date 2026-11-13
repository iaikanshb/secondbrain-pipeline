"""Offline tests for the shared filing preparation and the staged candidate
route (filing-staged-8a54).

Synthetic fixtures and mocked clients only: no model call, no endpoint, no
network, no Git, no live-vault or frozen-checkout access, no install.  The
legacy route keeps its exact semantics (same prompt, same call order, same
writer kwargs, same real paths, same embedding re-read) and the staged route
stages the PREPARED/CACHED candidates with zero model, preparation,
embedding, reconcile, legacy-writer, cards or done calls.
"""
import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import courses as courses_mod
import dedupe
import embeddings
import filing
import flashcards
import gemini_client
import vault
import vault_staging as vs


_REAL_PREPARE = filing.prepare_candidates


def candidate(title, body, **overrides):
    """A prepared/cached candidate record (the shape prepare_candidates
    produces).  The forged "source" is deliberate: the staged route must
    ignore it in favour of the trusted client source."""
    record = {
        "title": title,
        "course": "CS-101",
        "tags": ["t"],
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
        self.notes = Path(tmp.name) / "notes"
        self.notes.mkdir()
        self.calls = []

    def _fake_json_call(self, proposed):
        def json_call(prompt, *args, **kwargs):
            self.calls.append(("json_call", prompt))
            return proposed
        return json_call

    def _fake_write_note(self):
        def write_note(**kwargs):
            self.calls.append(("write_note", kwargs))
            path = self.notes / (kwargs["title"] + ".md")
            path.write_text(kwargs["body"], encoding="utf-8")
            return str(path)
        return write_note

    def _fake_reindex(self):
        def reindex_note(title, body):
            self.calls.append(("reindex_note", title, body))
        return reindex_note

    def _run(self, proposed, review_flags=(1,), transcript="TRANSCRIPT-TEXT"):
        with patch.object(gemini_client, "json_call",
                          self._fake_json_call(proposed)), \
             patch.object(dedupe, "resolve_title",
                          lambda title, body, tags, pool: title), \
             patch.object(vault, "existing_notes", lambda: []), \
             patch.object(vault, "known_courses", lambda: []), \
             patch.object(vault, "write_note", self._fake_write_note()), \
             patch.object(embeddings, "reindex_note", self._fake_reindex()):
            return filing.file_transcript(transcript, "src.pdf",
                                          list(review_flags))

    def test_two_note_loop_keeps_prompt_call_order_and_kwargs(self):
        proposed = [
            {"title": "Alpha", "course": "CS-101", "tags": ["a"],
             "body": "## Alpha\n\nsee [[Beta]]", "needs_expansion": False,
             "pages": [1]},
            {"title": "Beta", "course": "CS-101", "tags": ["b"],
             "body": "## Beta\n\nplain", "needs_expansion": False,
             "pages": [2]},
        ]
        paths = self._run(proposed)

        # same call order as before: one model pass, then write+embed per
        # candidate (the embedding re-read happens between the writes)
        self.assertEqual([c[0] for c in self.calls],
                         ["json_call", "write_note", "reindex_note",
                          "write_note", "reindex_note"])

        prompt = self.calls[0][1]
        self.assertIn("src.pdf", prompt)
        self.assertIn("TRANSCRIPT-TEXT", prompt)
        self.assertIn("(vault is empty so far)", prompt)

        first = self.calls[1][1]
        self.assertEqual(first["title"], "Alpha")
        self.assertEqual(first["course"], "CS-101")
        self.assertEqual(first["tags"], ["a"])
        self.assertEqual(first["source"], "src.pdf")
        self.assertEqual(first["created"], datetime.date.today().isoformat())
        self.assertEqual(first["status"], "review-needed")
        self.assertTrue(first["body"].startswith(
            "> [!review] OCR verification flagged page(s) 1 of `src.pdf`"))
        self.assertIn("## Alpha", first["body"])
        self.assertIn("[[Beta]]", first["body"])

        second = self.calls[3][1]
        self.assertEqual(second["title"], "Beta")
        self.assertEqual(second["status"], "clean")
        self.assertEqual(second["body"], "## Beta\n\nplain")

        # the legacy route still returns the REAL live paths
        self.assertIsInstance(paths, list)
        self.assertTrue(all(isinstance(p, str) for p in paths))
        self.assertEqual(paths, [str(self.notes / "Alpha.md"),
                                 str(self.notes / "Beta.md")])
        # the embedding re-read the file from disk, not the pre-write body
        self.assertEqual(self.calls[2][1], "Alpha")
        self.assertEqual(self.calls[2][2], first["body"])

    def test_prepare_candidates_returns_the_written_kwargs(self):
        proposed = [
            {"title": "Alpha", "course": "CS-101", "tags": ["a"],
             "body": "## Alpha\n\ntext", "needs_expansion": False,
             "pages": []},
        ]
        with patch.object(gemini_client, "json_call",
                          self._fake_json_call(proposed)), \
             patch.object(dedupe, "resolve_title",
                          lambda title, body, tags, pool: title), \
             patch.object(vault, "existing_notes", lambda: []), \
             patch.object(vault, "known_courses", lambda: []):
            candidates = _REAL_PREPARE("TRANSCRIPT-TEXT", "src.pdf", [])
        self.assertEqual(len(candidates), 1)
        record = candidates[0]
        self.assertEqual(set(record),
                         {"title", "course", "tags", "source", "created",
                          "status", "body"})
        self.assertEqual(record["title"], "Alpha")
        self.assertEqual(record["source"], "src.pdf")
        self.assertEqual(record["created"], datetime.date.today().isoformat())
        self.assertEqual(record["status"], "clean")
        self.assertEqual(record["body"], "## Alpha\n\ntext")


class StagedRouteTests(unittest.TestCase):
    """The staged candidate route: prepared/cached input in, receipts out,
    nothing else."""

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

        # hard deniers: the staged route must make NONE of these calls
        self.deniers = {}
        targets = [
            ("gemini json_call", gemini_client, "json_call"),
            ("gemini text_call", gemini_client, "text_call"),
            ("preparer", filing, "prepare_candidates"),
            ("legacy writer", vault, "write_note"),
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

    def test_stages_new_and_existing_targets_with_the_exact_cached_body(self):
        existing_bytes = (
            b"---\ntitle: Beta\ntype: note\ncourse: CS-101\ntags: [old]\n"
            b"source: old.pdf\ncreated: 2020-01-01\nstatus: clean\n"
            b"---\n\nold body\n")
        (self.vault / "01-Notes" / "Beta.md").write_bytes(existing_bytes)
        alpha_body = "## Alpha\n\n  indented line\n\n[[Beta]]"
        beta_body = "## Beta\n\nnew body\n"
        candidates = [candidate("Alpha", alpha_body),
                      candidate("Beta", beta_body)]

        receipts = filing.stage_transcript(
            candidates, source_name="weird, name.pdf",
            stage_root=str(self.stage), proposal_namespace="doc-1")

        self.assertEqual(len(receipts), 2)
        self.assertTrue(all(isinstance(r, dict) for r in receipts))
        self.assertEqual([r["relative_path"] for r in receipts],
                         ["01-Notes/Alpha.md", "01-Notes/Beta.md"])
        self.assertEqual([r["target_state"] for r in receipts],
                         ["new-proposal", "protected"])

        staged_alpha = (self.stage / "proposals" / "doc-1-000"
                        / "proposal.md").read_bytes().decode()
        # the cached body is staged byte for byte (indentation included)
        self.assertTrue(staged_alpha.endswith(alpha_body))
        self.assertIn("  indented line", staged_alpha)
        # the trusted comma-bearing client label is ONE literal label
        self.assertIn("- weird, name.pdf", staged_alpha)
        # the forged candidate source identity is ignored
        self.assertNotIn("forged.pdf", staged_alpha)

        staged_beta = (self.stage / "proposals" / "doc-1-001"
                       / "proposal.md").read_bytes().decode()
        self.assertTrue(staged_beta.endswith(beta_body))
        self.assertIn("- weird, name.pdf", staged_beta)

        # the live vault is untouched: no write, no new file, original bytes
        self.assertEqual((self.vault / "01-Notes" / "Beta.md").read_bytes(),
                         existing_bytes)
        self.assertFalse((self.vault / "01-Notes" / "Alpha.md").exists())
        self.assertEqual(sorted(p.name for p in (self.vault / "01-Notes")
                                .iterdir()), ["Beta.md"])
        self._assert_deniers_untouched()

    def test_staged_route_consumes_prepared_candidates_without_remodeling(self):
        proposed = [
            {"title": "Alpha", "course": "CS-101", "tags": ["a"],
             "body": "## Alpha\n\ntext", "needs_expansion": False,
             "pages": []},
        ]
        with patch.object(gemini_client, "json_call",
                          lambda prompt, *a, **k: proposed), \
             patch.object(dedupe, "resolve_title",
                          lambda title, body, tags, pool: title), \
             patch.object(vault, "existing_notes", lambda: []), \
             patch.object(vault, "known_courses", lambda: []):
            candidates = _REAL_PREPARE("TRANSCRIPT-TEXT", "src.pdf", [])
        receipts = filing.stage_transcript(
            candidates, source_name="src.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-7")
        self.assertEqual(receipts[0]["relative_path"], "01-Notes/Alpha.md")
        staged = (self.stage / "proposals" / "doc-7-000"
                  / "proposal.md").read_bytes().decode()
        self.assertTrue(staged.endswith("## Alpha\n\ntext"))
        self._assert_deniers_untouched()

    def test_identical_cached_run_replays_without_any_model_call(self):
        candidates = [candidate("Alpha", "## Alpha\n\nbody")]
        first = filing.stage_transcript(
            candidates, source_name="src.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-2")
        manifest = (self.stage / "proposals" / "doc-2-000"
                    / "manifest.json").read_bytes()
        proposal = (self.stage / "proposals" / "doc-2-000"
                    / "proposal.md").read_bytes()
        second = filing.stage_transcript(
            candidates, source_name="src.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-2")
        self.assertEqual(first, second)
        self.assertEqual((self.stage / "proposals" / "doc-2-000"
                          / "manifest.json").read_bytes(), manifest)
        self.assertEqual((self.stage / "proposals" / "doc-2-000"
                          / "proposal.md").read_bytes(), proposal)
        self._assert_deniers_untouched()

    def test_changed_cached_body_conflicts_and_keeps_earlier_records(self):
        first_run = [candidate("Alpha", "## Alpha\n\nbody v1"),
                     candidate("Beta", "## Beta\n\nbody")]
        filing.stage_transcript(
            first_run, source_name="src.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-3")
        changed = [candidate("Alpha", "## Alpha\n\nbody v2"),
                   candidate("Beta", "## Beta\n\nbody")]
        with self.assertRaises(vs.StagingError):
            filing.stage_transcript(
                changed, source_name="src.pdf", stage_root=str(self.stage),
                proposal_namespace="doc-3")
        # the already ready proposals are retained: evidence is preserved
        self.assertTrue((self.stage / "proposals" / "doc-3-000"
                         / "manifest.json").exists())
        self.assertTrue((self.stage / "proposals" / "doc-3-001"
                         / "manifest.json").exists())
        staged = (self.stage / "proposals" / "doc-3-000"
                  / "proposal.md").read_bytes().decode()
        self.assertTrue(staged.endswith("## Alpha\n\nbody v1"))

    def test_invalid_inputs_fail_closed_before_any_artifact(self):
        fresh = self.tree / "stage-fresh"
        fresh.mkdir()
        # uninitialized stage root: no marker, no artifact, no auto-init
        with self.assertRaises(vs.StagingError):
            filing.stage_transcript(
                [candidate("Alpha", "## A")], source_name="src.pdf",
                stage_root=str(fresh), proposal_namespace="doc-4")
        self.assertEqual(list(fresh.iterdir()), [])

        # invalid proposal namespace (bad character / too long)
        for namespace in ("bad namespace", "x" * 200):
            with self.assertRaises(vs.StagingError):
                filing.stage_transcript(
                    [candidate("Alpha", "## A")], source_name="src.pdf",
                    stage_root=str(self.stage), proposal_namespace=namespace)

        # invalid trusted source label (nonempty whitespace only)
        with self.assertRaises(vault.MetadataError):
            filing.stage_transcript(
                [candidate("Alpha", "## A")], source_name="   ",
                stage_root=str(self.stage), proposal_namespace="doc-5")

        # invalid candidate data
        for bad in ("nope", [("not", "a", "dict")],
                    [candidate("", "## A")], [candidate("A", "")],
                    [candidate("A", "## A", tags="x")],
                    [candidate("A", "## A", course=5)],
                    [candidate("A", "## A", created=None)]):
            with self.assertRaises((TypeError, ValueError)):
                getattr(filing, "stage_transcript")(
                    bad, source_name="src.pdf", stage_root=str(self.stage),
                    proposal_namespace="doc-6")

        # nothing was published by any of the failing calls
        self.assertFalse((self.stage / "proposals").exists())
        self._assert_deniers_untouched()

    def test_empty_candidate_batch_publishes_nothing(self):
        receipts = filing.stage_transcript(
            [], source_name="src.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-8")
        self.assertEqual(receipts, [])
        self.assertFalse((self.stage / "proposals").exists())
        self._assert_deniers_untouched()


if __name__ == "__main__":
    unittest.main()
