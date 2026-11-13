"""Offline tests: the vault-side owned-output manifest and promotion journal.

Temporary vault only: no live-vault, no frozen-checkout, no network, no
Git operation outside a disposable repository, no install.

The records live INSIDE the vault so they are backed up with it: they
describe the vault's meaning.  A rollback that is not paired with the
manifest would leave the reverted file looking user-edited.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

import vault_journal
import vault_staging as vs


class VaultJournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        self.stage = root / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))
        self.target = self.vault / "01-Notes" / "N.md"
        self.target.write_bytes(b"original body\n")
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/N.md",
                          b"candidate body\n", "one")
        vs.prepare_promotion(str(self.vault), str(self.stage), "one")

    def _promote(self):
        return vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                                   approved=True)

    # -- the manifest --------------------------------------------------

    def test_a_promotion_claims_the_output_in_the_vault(self):
        self._promote()
        manifest = vault_journal.read_manifest(str(self.vault))
        entry = manifest["outputs"]["01-Notes/N.md"]
        self.assertEqual(entry["status"], "owned")
        self.assertEqual(entry["proposal_id"], "one")
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)),
                         ["01-Notes/N.md"])

    def test_the_manifest_and_the_journal_live_inside_the_vault(self):
        self._promote()
        base = self.vault / ".secondbrain"
        self.assertTrue((base / "owned-outputs.json").exists())
        self.assertTrue((base / "promotions" / "one.json").exists())
        # the journal record is immutable and carries the bindings
        record = json.loads((base / "promotions" / "one.json").read_text())
        self.assertEqual(record["published_sha256"],
                         vs._sha(b"candidate body\n"))
        self.assertEqual(record["replaced_sha256"], vs._sha(b"original body\n"))
        self.assertTrue(record["approved"])

    def test_a_rollback_releases_the_manifest_claim(self):
        self._promote()
        vs.rollback_existing(str(self.vault), str(self.stage), "one")
        manifest = vault_journal.read_manifest(str(self.vault))
        entry = manifest["outputs"]["01-Notes/N.md"]
        self.assertEqual(entry["status"], "rolled-back")
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])
        self.assertTrue((self.vault / ".secondbrain" / "rollbacks" /
                         "one.json").exists())

    def test_the_manifest_is_rewritten_atomically(self):
        self._promote()
        manifest_path = vault_journal.manifest_path(str(self.vault))
        before = Path(manifest_path).read_bytes()
        vs.rollback_existing(str(self.vault), str(self.stage), "one")
        after = Path(manifest_path).read_bytes()
        self.assertNotEqual(before, after)
        # no temporary file is left behind
        leftovers = [p.name for p in Path(manifest_path).parent.iterdir()
                     if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_a_journal_record_is_never_rewritten(self):
        self._promote()
        path = self.vault / ".secondbrain" / "promotions" / "one.json"
        original = path.read_bytes()
        # a second promotion of the same proposal verifies the record
        vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                            approved=True)
        self.assertEqual(path.read_bytes(), original)

    def test_an_empty_vault_has_no_manifest(self):
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])
        self.assertEqual(vault_journal.read_manifest(str(self.vault))["outputs"],
                         {})

    def test_a_malformed_manifest_is_ignored_not_trusted(self):
        base = self.vault / ".secondbrain"
        base.mkdir(parents=True, exist_ok=True)
        (base / "owned-outputs.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])


if __name__ == "__main__":
    unittest.main()
