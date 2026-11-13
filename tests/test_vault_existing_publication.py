"""Offline tests: atomic replace of an EXISTING target, and its rollback.

Temporary fixtures only: no live-vault, no frozen-checkout, no network, no
Git operation outside a disposable repository, no install.  The replace and
the rollback are the real functions; the vault is a throwaway tree.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import vault_staging as vs


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_SYSTEM="/dev/null", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", str(repo), *args], env=env,
                          check=True, capture_output=True).stdout


class ExistingPublicationTests(unittest.TestCase):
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

    def _trusted_commit(self):
        git(self.vault, "-c", "init.templateDir=", "init", "-b", "main")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "add", "--", "01-Notes/N.md")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", "pipeline authored")
        return git(self.vault, "rev-parse", "HEAD").decode().strip()

    # -- the replace ---------------------------------------------------

    def test_a_protected_target_is_refused_without_an_approval(self):
        with self.assertRaises(vs.BaseConflictError):
            vs.publish_existing(str(self.vault), str(self.stage), "one", [])
        self.assertEqual(self.target.read_bytes(), b"original body\n")

    def test_an_approved_protected_target_is_replaced(self):
        result = vs.publish_existing(str(self.vault), str(self.stage), "one",
                                     [], approved=True)
        self.assertEqual(self.target.read_bytes(), b"candidate body\n")
        self.assertEqual(result["state"], "replaced")
        self.assertEqual(result["published"]["sha256"],
                         result["proposal"]["sha256"])
        # the replaced file is recorded for the rollback
        self.assertEqual(result["replaced"]["sha256"],
                         vs._sha(b"original body\n"))

    def test_an_owned_target_is_replaced_without_an_approval(self):
        head = self._trusted_commit()
        result = vs.publish_existing(str(self.vault), str(self.stage), "one",
                                     [head])
        self.assertEqual(self.target.read_bytes(), b"candidate body\n")
        self.assertEqual(result["ownership"], "owned")

    def test_a_target_changed_since_staging_is_refused(self):
        self.target.write_bytes(b"user edited after staging\n")
        with self.assertRaises(vs.BaseConflictError):
            vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                                approved=True)
        self.assertEqual(self.target.read_bytes(), b"user edited after staging\n")

    def test_a_missing_preparation_is_refused(self):
        # a proposal without a verified backup must never be replaced
        fresh = Path(self.stage).parent / "fresh-stage"
        fresh.mkdir()
        vs.initialize_stage(str(self.vault), str(fresh))
        with self.assertRaises(vs.IncompleteProposalError):
            vs.publish_existing(str(self.vault), str(fresh), "one", [],
                                approved=True)
        self.assertEqual(self.target.read_bytes(), b"original body\n")

    def test_the_journal_records_the_intent_the_payload_and_the_manifest(self):
        vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                            approved=True)
        records = self.stage / "publications" / "one"
        self.assertTrue((records / "intent.json").exists())
        self.assertTrue((records / "payload.md").exists())
        self.assertTrue((records / "manifest.json").exists())
        self.assertEqual((records / "payload.md").read_bytes(),
                         b"candidate body\n")

    def test_a_replay_does_not_replace_twice(self):
        first = vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                                    approved=True)
        second = vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                                     approved=True)
        self.assertEqual(first["published"]["identity"],
                         second["published"]["identity"])
        self.assertEqual(self.target.read_bytes(), b"candidate body\n")

    def test_no_temporary_file_is_left_in_the_vault(self):
        vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                            approved=True)
        leftovers = [p.name for p in (self.vault / "01-Notes").iterdir()]
        self.assertEqual(leftovers, ["N.md"])

    # -- the rollback --------------------------------------------------

    def test_the_rollback_restores_the_prepared_backup(self):
        vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                            approved=True)
        self.assertEqual(self.target.read_bytes(), b"candidate body\n")
        record = vs.rollback_existing(str(self.vault), str(self.stage), "one")
        self.assertEqual(self.target.read_bytes(), b"original body\n")
        self.assertEqual(record["state"], "rolled-back")
        self.assertTrue((self.stage / "publications" / "one" /
                         "rollback.json").exists())

    def test_a_rollback_never_overwrites_a_later_edit(self):
        vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                            approved=True)
        self.target.write_bytes(b"edited after the replace\n")
        with self.assertRaises(vs.BaseConflictError):
            vs.rollback_existing(str(self.vault), str(self.stage), "one")
        self.assertEqual(self.target.read_bytes(), b"edited after the replace\n")

    def test_a_rollback_without_a_publication_is_refused(self):
        with self.assertRaises(vs.IncompleteProposalError):
            vs.rollback_existing(str(self.vault), str(self.stage), "one")
        self.assertEqual(self.target.read_bytes(), b"original body\n")


if __name__ == "__main__":
    unittest.main()
