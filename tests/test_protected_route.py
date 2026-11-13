"""Offline tests for the notes-only protected route (protected_route.py)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import vault_staging as vs


class ProtectedRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "vault"
        self.stage = Path(self.tmp.name) / "stage"
        self.vault.mkdir()
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))

    def _notes(self, title="Alpha Note", body="Body words."):
        return [{"title": title, "course": "T", "tags": ["t"],
                 "created": "2026-01-01", "status": "clean", "body": body}]

    def _stage_document(self, **kw):
        import config
        import protected_route
        old = {n: getattr(config, n) for n in ("VAULT", "NOTES")}
        config.VAULT = str(self.vault)
        config.NOTES = str(self.vault / "01-Notes")
        args = {"source_name": "deck.pdf", "stage_root": str(self.stage),
                "proposal_namespace": kw.pop("namespace", "T-doc-000"),
                "notes": kw.pop("notes", self._notes())}
        args.update(kw)
        try:
            return protected_route.stage_document(**args)
        finally:
            for n, v in old.items():
                setattr(config, n, v)

    def test_stages_note_and_reports_no_side_effects(self):
        manifest = self._stage_document()
        self.assertEqual(len(manifest["proposals"]), 1)
        self.assertEqual(manifest["live_vault_writes"], 0)
        self.assertEqual(manifest["promotions"], 0)
        self.assertEqual(manifest["git_operations"], 0)
        pid = manifest["proposals"][0]["proposal_id"]
        staged = self.stage / "proposals" / pid / "proposal.md"
        self.assertTrue(staged.exists())
        body = staged.read_text(encoding="utf-8")
        self.assertIn("Body words.", body)
        self.assertIn("deck.pdf", body)  # trusted client label wins

    def test_rejects_relative_stage_root(self):
        with self.assertRaises(ValueError):
            self._stage_document(stage_root="not/absolute")

    def test_rejects_empty_title(self):
        with self.assertRaises(ValueError):
            self._stage_document(notes=self._notes(title="  "))

    def test_rejects_missing_body(self):
        with self.assertRaises(ValueError):
            self._stage_document(notes=self._notes(body=""))

    def test_no_model_calls(self):
        import gemini_client
        with mock.patch.object(
                gemini_client, "text_call",
                side_effect=AssertionError("model called")):
            self._stage_document()


if __name__ == "__main__":
    unittest.main()
