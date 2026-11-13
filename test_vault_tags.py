"""Offline tests: the pre-visual-<course> release tag and its rollback report.

Temporary Git repository only: no live-vault, no frozen-checkout, no
network, no install.  The report never executes a destructive command; the
tests prove that.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

import vault_tags


def git(repo, *args):
    env = {k: v for k, v in __import__("os").environ.items()
           if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_SYSTEM="/dev/null", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", str(repo), *args], env=env,
                          check=True, capture_output=True, text=True).stdout


class ReleaseTagTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name) / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        (self.vault / "01-Notes" / "N.md").write_text("body\n", encoding="utf-8")
        git(self.vault, "-c", "init.templateDir=", "init", "-b", "main")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "add", "--", ".")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", "first")
        self.head = git(self.vault, "rev-parse", "HEAD").strip()

    def test_the_tag_is_created_at_the_current_head(self):
        result = vault_tags.create_pre_visual_tag(str(self.vault), "CS-101")
        self.assertTrue(result["created"])
        self.assertEqual(result["tag"], "pre-visual-CS-101")
        self.assertEqual(result["tag_head"], self.head)

    def test_an_existing_tag_is_never_moved(self):
        vault_tags.create_pre_visual_tag(str(self.vault), "CS-101")
        (self.vault / "01-Notes" / "N.md").write_text("changed\n", encoding="utf-8")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-am", "second")
        second_head = git(self.vault, "rev-parse", "HEAD").strip()
        result = vault_tags.create_pre_visual_tag(str(self.vault), "CS-101")
        self.assertFalse(result["created"])
        self.assertEqual(result["tag_head"], self.head)
        self.assertNotEqual(result["tag_head"], second_head)
        self.assertIn("NOT moved", result["note"])

    def test_a_dirty_tree_is_refused_without_an_expected_head(self):
        (self.vault / "01-Notes" / "N.md").write_text("uncommitted\n",
                                                      encoding="utf-8")
        with self.assertRaises(RuntimeError):
            vault_tags.create_pre_visual_tag(str(self.vault), "CS-101")

    def test_a_moved_head_is_refused(self):
        with self.assertRaises(RuntimeError):
            vault_tags.create_pre_visual_tag(str(self.vault), "CS-101",
                                             expected_head="0" * 40)

    def test_the_report_names_the_commands_and_executes_nothing(self):
        vault_tags.create_pre_visual_tag(str(self.vault), "CS-101")
        (self.vault / "01-Notes" / "N.md").write_text("changed\n", encoding="utf-8")
        git(self.vault, "-c", "user.name=Fixture",
            "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-am", "second")
        report = vault_tags.pre_visual_tag_report(str(self.vault), "CS-101")
        self.assertTrue(report["exists"])
        self.assertEqual(report["commits_after_tag"], 1)
        self.assertIn("01-Notes/N.md", report["changed_paths"])
        self.assertFalse(report["executed"])
        # nothing was executed: the working tree still holds the second commit
        self.assertEqual(
            git(self.vault, "rev-parse", "HEAD").strip(), report["head"])
        self.assertEqual((self.vault / "01-Notes" / "N.md").read_text(),
                         "changed\n")

    def test_a_missing_tag_is_reported_not_guessed(self):
        report = vault_tags.pre_visual_tag_report(str(self.vault), "CS-101")
        self.assertFalse(report["exists"])
        self.assertEqual(report["commands"], [])

    def test_a_course_name_is_validated(self):
        with self.assertRaises(ValueError):
            vault_tags.tag_name("bad course/name")
        with self.assertRaises(ValueError):
            vault_tags.tag_name("")


if __name__ == "__main__":
    unittest.main()
