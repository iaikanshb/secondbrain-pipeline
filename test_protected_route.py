"""Offline tests for the Phase0 protected route (protected_route.py).

Temporary fixtures and prepared records only: no model call, no endpoint, no
network, no Git, no live-vault or frozen-checkout access, no install.  The
route stages proposals below an initialized outside-vault stage root and
records READ-ONLY ownership facts; the live vault must stay byte-identical.
"""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import courses as courses_mod
import embeddings
import filing
import flashcards
import gemini_client
import moc
import practice
import protected_route
import vault
import vault_staging as vs


def prepared_note(title, body):
    """A prepared/cached candidate record (what prepare_candidates produces)."""
    return {"title": title, "course": "CS-101", "tags": ["t"],
            "source": "forged.pdf", "created": "2026-01-01",
            "status": "clean", "body": body}


def prepared_practice(title, body):
    return {"title": title, "course": "CS-101", "tags": ["t"],
            "source": "forged.pdf", "created": "2026-01-01",
            "status": "clean", "body": body}


def prepared_lecture_moc(title, body):
    return {"title": title, "course": "CS-101", "tags": ["t"],
            "source": "forged.pdf", "created": "2026-01-01",
            "moc_type": "lecture-moc", "status": "clean", "body": body}


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(str(path.relative_to(root)).encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


class ProtectedRouteTests(unittest.TestCase):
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

        # hard deniers: the protected route must make NONE of these calls
        self.deniers = {}
        targets = [
            ("gemini json_call", gemini_client, "json_call"),
            ("gemini text_call", gemini_client, "text_call"),
            ("live note writer", vault, "write_note"),
            ("live practice writer", vault, "write_practice"),
            ("live moc writer", vault, "write_moc"),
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

    # -- the route ----------------------------------------------------

    def test_stages_notes_practice_and_mocs_without_touching_the_vault(self):
        before = tree_digest(self.vault)
        manifest = protected_route.stage_document(
            source_name="lecture.pdf",
            stage_root=str(self.stage),
            proposal_namespace="doc-1",
            notes=[prepared_note("Alpha", "alpha body")],
            practice_candidate=prepared_practice("Alpha Practice", "q body"),
            lecture_moc_candidate=prepared_lecture_moc("Alpha MOC", "moc body"),
            course_moc_candidate={
                "title": "CS-101 Course", "course": "CS-101", "tags": [],
                "source": "", "created": "2026-01-01",
                "moc_type": "course-moc", "status": "clean",
                "body": "course body"},
            vault_root=str(self.vault))
        self._assert_deniers_untouched()
        self.assertEqual(tree_digest(self.vault), before)
        self.assertEqual(len(manifest["proposals"]), 4)
        self.assertEqual(manifest["live_vault_writes"], 0)
        self.assertEqual(manifest["promotions"], 0)
        self.assertEqual(manifest["git_operations"], 0)
        self.assertEqual(manifest["flashcard_appends"], 0)
        self.assertEqual(manifest["done_marks"], 0)
        paths = {p["relative_path"] for p in manifest["proposals"]}
        self.assertIn("01-Notes/Alpha.md", paths)
        self.assertIn("04-Practice/Alpha Practice.md", paths)
        self.assertIn("05-MOCs/Alpha MOC.md", paths)
        self.assertIn("05-MOCs/CS-101 Course.md", paths)
        for proposal in manifest["proposals"]:
            self.assertFalse(proposal["ownership_is_permission"])
            self.assertIn(proposal["ownership"],
                          ("owned", "protected", "protected-unknown", "absent"))

    def test_ownership_snapshot_is_fresh_and_read_only(self):
        manifest = protected_route.stage_document(
            source_name="lecture.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-2",
            notes=[prepared_note("Alpha", "alpha body")],
            vault_root=str(self.vault))
        proposal = manifest["proposals"][0]
        # the target does not exist in the vault yet
        self.assertEqual(proposal["ownership"], "absent")
        self.assertEqual(proposal["target_state"], "new-proposal")
        # a second run is idempotent and still reports the same fact
        again = protected_route.stage_document(
            source_name="lecture.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-2",
            notes=[prepared_note("Alpha", "alpha body")],
            vault_root=str(self.vault))
        self.assertEqual(again["proposals"][0]["proposal_id"],
                         proposal["proposal_id"])
        self.assertEqual(again["proposals"][0]["ownership"], "absent")

    def test_an_existing_target_is_reported_protected_not_owned(self):
        target = self.vault / "01-Notes" / "Alpha.md"
        target.write_text("user edited\n", encoding="utf-8")
        manifest = protected_route.stage_document(
            source_name="lecture.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-3",
            notes=[prepared_note("Alpha", "alpha body")],
            vault_root=str(self.vault))
        proposal = manifest["proposals"][0]
        self.assertEqual(proposal["ownership"], "protected")
        self.assertEqual(proposal["target_state"], "protected")
        # the user's bytes are untouched
        self.assertEqual(target.read_text(encoding="utf-8"), "user edited\n")

    def test_uninitialized_stage_root_is_refused(self):
        fresh = self.tree / "fresh-stage"
        fresh.mkdir()
        with self.assertRaises(Exception):
            protected_route.stage_document(
                source_name="lecture.pdf", stage_root=str(fresh),
                proposal_namespace="doc-4",
                notes=[prepared_note("Alpha", "alpha body")],
                vault_root=str(self.vault))
        self._assert_deniers_untouched()

    def test_run_manifest_is_written_outside_the_vault_only(self):
        outside = self.tree / "run.json"
        manifest = protected_route.stage_document(
            source_name="lecture.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-5",
            notes=[prepared_note("Alpha", "alpha body")],
            vault_root=str(self.vault),
            run_manifest_path=str(outside))
        self.assertTrue(outside.exists())
        self.assertEqual(manifest["proposals"][0]["relative_path"],
                         "01-Notes/Alpha.md")
        with self.assertRaises(ValueError):
            protected_route.stage_document(
                source_name="lecture.pdf", stage_root=str(self.stage),
                proposal_namespace="doc-6",
                notes=[prepared_note("Alpha", "alpha body")],
                vault_root=str(self.vault),
                run_manifest_path=str(self.vault / "run.json"))

    def test_forged_candidate_provenance_never_reaches_the_proposal(self):
        manifest = protected_route.stage_document(
            source_name="trusted.pdf", stage_root=str(self.stage),
            proposal_namespace="doc-7",
            notes=[prepared_note("Alpha", "alpha body")],
            vault_root=str(self.vault))
        self.assertEqual(manifest["proposals"][0]["relative_path"],
                         "01-Notes/Alpha.md")
        staged = (self.stage / "proposals" / "doc-7-000" /
                  "proposal.md").read_text(encoding="utf-8")
        self.assertIn("trusted.pdf", staged)
        self.assertNotIn("forged.pdf", staged)


if __name__ == "__main__":
    unittest.main()
