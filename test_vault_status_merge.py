"""Offline test: a review state must be resolvable, other flags must not.

Temporary vault only: no model call, no endpoint, no network, no Git, no
live-vault or frozen-checkout access, no install.

The legacy merge UNIONED the previous status with the new one, so a note
that once carried 'review-needed' kept it forever, even after a later
verification pass found the source clean.  'llm-expanded' records what
happened to the note's content and must stay.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import vault


class StatusMergeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault_dir = root / "vault"
        (self.vault_dir / "01-Notes").mkdir(parents=True)
        for attr, value in (("VAULT", str(self.vault_dir)),
                            ("NOTES", str(self.vault_dir / "01-Notes"))):
            patcher = patch.object(config, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.model_calls = 0

    def _write(self, status, body="body text"):
        import gemini_client
        with patch.object(gemini_client, "text_call",
                          return_value=body) as call:
            path = vault.write_note(title="Alpha", course="C1", tags=[],
                                    source="src.pdf", created="2026-01-01",
                                    status=status, body=body)
        self.model_calls += 1
        return path

    def _status_of(self, path):
        content = Path(path).read_text(encoding="utf-8")
        front = content.split("---")[1]
        for line in front.splitlines():
            if line.startswith("status:"):
                return line.split(":", 1)[1].strip()
        return ""

    def test_a_clean_write_resolves_a_stale_review_flag(self):
        path = self._write("review-needed")
        self.assertEqual(self._status_of(path), "review-needed")
        path = self._write("clean", body="re-verified body")
        self.assertEqual(self._status_of(path), "clean")

    def test_a_new_review_flag_is_kept(self):
        self._write("clean")
        path = self._write("review-needed")
        self.assertEqual(self._status_of(path), "review-needed")

    def test_the_llm_expanded_fact_is_never_lost(self):
        path = self._write("llm-expanded")
        path = self._write("clean", body="rewritten body")
        self.assertEqual(self._status_of(path), "llm-expanded")

    def test_review_and_expanded_flags_merge(self):
        self._write("review-needed")
        path = self._write("llm-expanded", body="expanded body")
        status = self._status_of(path)
        self.assertIn("llm-expanded", status)
        self.assertNotIn("review-needed", status)


if __name__ == "__main__":
    unittest.main()
