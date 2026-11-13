"""Offline tests for the READ-ONLY promotion decision of an EXISTING target.

Temporary fixtures only: no live-vault, no frozen-checkout, no network, no
Git operation outside a disposable repository, no install.  The decision
function writes NOTHING: it only states who may replace an existing target
and with which evidence.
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


class ExistingTargetDecisionTests(unittest.TestCase):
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

    def _stage(self, body=b"original body\n"):
        self.target.write_bytes(body)
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/N.md",
                          b"candidate body\n", "one")
        vs.prepare_promotion(str(self.vault), str(self.stage), "one")

    def _decision(self, trusted=()):
        return vs.decide_existing_promotion(str(self.vault), str(self.stage),
                                            "one", list(trusted))

    # -- decisions ----------------------------------------------------

    def test_untracked_target_is_protected_and_needs_approval(self):
        self._stage()
        result = self._decision()
        self.assertEqual(result["decision"], "approval_required")
        self.assertEqual(result["evidence"]["ownership"], "protected")
        self.assertTrue(result["evidence"]["backup_ready"])
        self.assertIn("approval", " ".join(result["reasons"]))

    def test_target_changed_since_staging_is_refused(self):
        self._stage()
        self.target.write_bytes(b"user edited after staging\n")
        result = self._decision()
        self.assertEqual(result["decision"], "refused")
        self.assertIn("changed since", " ".join(result["reasons"]))
        self.assertNotEqual(result["evidence"]["current_sha256"],
                            result["evidence"]["recorded_base"]["sha256"])

    def test_missing_backup_preparation_is_refused(self):
        self.target.write_bytes(b"original body\n")
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/N.md",
                          b"candidate body\n", "one")
        result = self._decision()
        self.assertEqual(result["decision"], "refused")
        self.assertFalse(result["evidence"]["backup_ready"])

    def test_absent_target_proposal_is_not_an_existing_target_case(self):
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/New.md",
                          b"candidate body\n", "two")
        vs.prepare_promotion(str(self.vault), str(self.stage), "two")
        result = vs.decide_existing_promotion(str(self.vault), str(self.stage),
                                              "two", [])
        self.assertEqual(result["decision"], "refused")
        self.assertIn("absent target", " ".join(result["reasons"]))

    def test_unknown_proposal_id_never_creates_a_record(self):
        with self.assertRaises(vs.IncompleteProposalError):
            vs.decide_existing_promotion(str(self.vault), str(self.stage),
                                         "missing", [])

    def test_the_decision_writes_nothing(self):
        self._stage()
        before = sorted(str(p.relative_to(self.stage)) for p in self.stage.rglob("*"))
        vault_before = sorted(str(p.relative_to(self.vault)) for p in self.vault.rglob("*"))
        self._decision()
        after = sorted(str(p.relative_to(self.stage)) for p in self.stage.rglob("*"))
        vault_after = sorted(str(p.relative_to(self.vault)) for p in self.vault.rglob("*"))
        self.assertEqual(before, after)
        self.assertEqual(vault_before, vault_after)
        self.assertEqual(self.target.read_bytes(), b"original body\n")

    def test_owned_target_is_publishable_with_explicit_trust(self):
        # a real Git repository whose only commit is the pipeline's own
        # trusted commit: the target is then pipeline-owned
        self.target.write_bytes(b"original body\n")
        git(self.vault, "-c", "init.templateDir=", "init", "-b", "main")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "add", "--", "01-Notes/N.md")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", "pipeline authored")
        head = git(self.vault, "rev-parse", "HEAD").decode().strip()
        self._stage()
        result = self._decision(trusted=[head])
        self.assertEqual(result["decision"], "publishable")
        self.assertEqual(result["evidence"]["ownership"], "owned")
        # without the explicit trust the same target stays protected
        result = self._decision()
        self.assertEqual(result["decision"], "approval_required")


if __name__ == "__main__":
    unittest.main()
