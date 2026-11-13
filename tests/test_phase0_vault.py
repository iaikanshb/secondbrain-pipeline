"""Phase0 vault/resource/Git characterization (op-0b83).

Drives the REAL vault.py helpers against temporary fixtures only. Passing
goldens document CURRENT (partly unsafe) V1 behavior -- LEGACY
CHARACTERIZATION, explicitly NOT Phase0 acceptance and no repair approval.

Runner guarantees: config paths patched into a fresh temporary tree, all
model/client/network boundaries denied/mocked, real /usr/bin/git allowed
only inside the fresh run tree with isolated config (runner-enforced).
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import courses as courses_mod
import gemini_client
import vault

GIT = "/usr/bin/git"


class VaultFixtureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.fresh = {
            "VAULT": str(self.tree / "vault"),
            "NOTES": str(self.tree / "vault" / "01-Notes"),
            "MOCS": str(self.tree / "vault" / "05-MOCs"),
            "RESOURCES": str(self.tree / "vault" / "02-Resources"),
            "PRACTICE": str(self.tree / "vault" / "04-Practice"),
        }
        for attr, val in self.fresh.items():
            patcher = patch.object(config, attr, val)
            patcher.start()
            self.addCleanup(patcher.stop)
        os.makedirs(self.fresh["VAULT"], exist_ok=True)

    # ---------- case 1 ----------

    def test_same_title_write_merges_via_model_and_preserves_metadata(self):
        """REPAIRED across two ops: unknown frontmatter keys, aliases and
        nested metadata are preserved opaquely; tags/status/course keep
        legacy merge semantics; source serializes as an explicit ARRAY of
        exact labels. The ORIGINAL ambiguous comma-scalar source in this
        golden's fixture ('L1, v2.pdf') is now PROTECTED -- it raises
        vault.SourceAmbiguityError before any model call with original
        bytes intact -- instead of being guessed into fragments; the
        comma-split behavior itself is documented as an OPEN unsafe issue
        for pre-repair corpus, never re-derived here."""
        os.makedirs(self.fresh["NOTES"], exist_ok=True)
        note = Path(self.fresh["NOTES"]) / "Auth.md"
        base = (
            "---\n"
            "title: Auth\n"
            "type: note\n"
            "course: OLD\n"
            "tags: [t1]\n"
            "source: L1.pdf\n"
            "created: '2020-01-01'\n"
            "status: review\n"
            "aliases: [AuthAlias]\n"
            "custom_keep_me: precious\n"
            "---\n\n"
            "old body\n")
        note.write_text(base)
        merge = Mock(return_value="merged body")
        reconcile = Mock(return_value="RECONCILED")
        with patch.object(gemini_client, "text_call", merge), \
                patch.object(courses_mod, "reconcile", reconcile):
            path = vault.write_note("Auth", "ignored", ["t2"], "L2.pdf",
                                    "2024-01-01", "clean", "new body")
        self.assertEqual(path, str(note))
        self.assertEqual(merge.call_count, 1)
        prompt = merge.call_args.args[0]
        self.assertIn("Auth", prompt)
        self.assertIn("old body", prompt)
        self.assertIn("new body", prompt)
        fm_text, body = vault._read_markdown(str(note))
        self.assertEqual(body.strip(), "merged body")
        self.assertEqual(fm_text["tags"], ["t1", "t2"])
        self.assertEqual(fm_text["created"], "2020-01-01")  # earlier kept
        self.assertEqual(fm_text["status"], "review")  # sticky flag kept
        self.assertEqual(fm_text["course"], "RECONCILED")
        # REPAIRED: source is an exact-label ARRAY, no comma guessing
        self.assertEqual(fm_text["source"], ["L1.pdf", "L2.pdf"])
        self.assertEqual(fm_text["aliases"], ["AuthAlias"])
        self.assertEqual(fm_text["custom_keep_me"], "precious")

        # original ambiguous golden input is now protected, not guessed
        ambiguous = base.replace("source: L1.pdf",
                                 "source: 'L1, v2.pdf'")
        note.write_text(ambiguous)
        original = note.read_bytes()
        merge.reset_mock()
        reconcile.reset_mock()
        with patch.object(gemini_client, "text_call", merge), \
                patch.object(courses_mod, "reconcile", reconcile):
            with self.assertRaises(vault.SourceAmbiguityError):
                vault.write_note("Auth", "ignored", ["t2"], "L2.pdf",
                                 "2024-01-01", "clean", "new body")
        self.assertEqual(merge.call_count, 0,
                         "ambiguous legacy source must fail pre-model")
        self.assertEqual(reconcile.call_count, 0)
        self.assertEqual(note.read_bytes(), original,
                         "ambiguous note bytes must be untouched")

    # ---------- case 2 ----------

    def test_write_moc_overwrite_replaces_without_model_merge(self):
        moc_dir = Path(self.fresh["MOCS"])
        moc_dir.mkdir(parents=True)
        with patch.object(courses_mod, "reconcile", return_value="c1"), \
                patch.object(gemini_client, "text_call",
                             side_effect=AssertionError("unexpected model call")):
            first = Path(vault.write_moc("Course X", "c1", ["a"], "s1",
                                         "2020-01-01", "course", "old roll-up",
                                         overwrite=True))
        self.assertTrue(first.exists())
        self.assertIn("old roll-up", first.read_text())
        # give the first MOC user metadata the repair must carry over
        text = first.read_text()
        text = text.replace("created: '2020-01-01'",
                            "created: '2020-01-01'\n"
                            "aliases: [CourseXAlias]\n"
                            "personal: {nested: {keep: me}}")
        first.write_text(text)
        merge = Mock(side_effect=AssertionError("model merge must not run"))
        reconcile = Mock(return_value="c2")
        with patch.object(gemini_client, "text_call", merge), \
                patch.object(courses_mod, "reconcile", reconcile):
            second = vault.write_moc("Course X", "c2", ["b"], "s2",
                                     "2024-01-01", "course", "new roll-up",
                                     overwrite=True)
        self.assertEqual(second, str(first))
        self.assertEqual(merge.call_count, 0, "overwrite skips the merge")
        text = first.read_text()
        self.assertIn("new roll-up", text)
        self.assertNotIn("old roll-up", text)
        fm, _ = vault._read_markdown(str(first))
        self.assertEqual(fm["tags"], ["b"])
        # REPAIRED: overwrite regeneration preserves user metadata + date
        self.assertEqual(fm["created"], "2020-01-01")
        self.assertEqual(fm["aliases"], ["CourseXAlias"])
        self.assertEqual(fm["personal"], {"nested": {"keep": "me"}})
        self.assertEqual(fm["status"], "clean")

    # ---------- case 3 (REPAIRED op-resource-git-safety-8444) ----------

    def test_stage_resource_distinct_blank_text_pdfs_stay_separate(self):
        """REPAIRED: source identity is exact raw bytes, so two byte- and
        visually-distinct text-empty vector PDFs are both archived. The
        old extracted-text identity collapsed them; that text-based check
        and its hazards remain documented in the canonical plan."""
        import pymupdf
        pdfs = []
        for color in ((1, 0, 0), (0, 0, 1)):  # red vs blue vector square
            doc = pymupdf.open()
            page = doc.new_page()
            page.draw_rect(pymupdf.Rect(50, 50, 200, 200),
                           color=None, fill=color)
            p = self.tree / f"pdf-{len(pdfs)}.pdf"
            doc.save(str(p))
            doc.close()
            pdfs.append(p)
        self.assertNotEqual(pdfs[0].read_bytes(), pdfs[1].read_bytes(),
                            "fixtures must be byte-distinct")
        os.makedirs(self.fresh["RESOURCES"], exist_ok=True)
        dest1, new1 = vault.stage_resource(str(pdfs[0]))
        self.assertTrue(new1)
        dest2, new2 = vault.stage_resource(str(pdfs[1]))
        self.assertTrue(new2, "byte-distinct source must be archived")
        self.assertNotEqual(dest1, dest2)
        self.assertEqual(sorted(os.listdir(self.fresh["RESOURCES"])),
                         sorted({os.path.basename(dest1),
                                 os.path.basename(dest2)}))
        self.assertNotEqual(Path(dest1).read_bytes(), Path(dest2).read_bytes())

    # ---------- case 4 (REPAIRED op-resource-git-safety-8444) ----------

    def test_git_commit_leaves_unrelated_prestaged_file_staged(self):
        """REPAIRED: the commit contains exactly the requested paths; an
        unrelated PRE-STAGED file stays staged in the index and out of the
        commit. The old full-index commit swept it in (git history keeps
        that unsafe behavior as evidence)."""
        repo = Path(self.tree / "gitrepo")
        repo.mkdir()
        templates = self.tree / "empty-templates"
        templates.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CONFIG_SYSTEM="/dev/null", GIT_TERMINAL_PROMPT="0")
        def git(*argv):
            return subprocess.run([GIT, *argv], cwd=str(repo), check=True,
                                  env=env, capture_output=True, text=True)
        git("init", "--quiet", f"--template={templates}")
        git("config", "user.name", "phase0-fixture")
        git("config", "user.email", "phase0-fixture@invalid")
        unrelated = repo / "unrelated-prestaged.txt"
        unrelated.write_text("queued before the pipeline ran\n")
        git("add", "--", "unrelated-prestaged.txt")  # PRE-STAGED, not ours
        pipeline = repo / "pipeline-file.md"
        pipeline.write_text("note written by the driver\n")
        with patch.object(config, "VAULT", str(repo)), \
                patch.dict(os.environ, env, clear=True):
            vault.git_commit("Backfill lec.pdf: 1 note(s)",
                             [str(pipeline)])
        files = git("show", "--name-only", "--format=").stdout.split()
        self.assertEqual(files, ["pipeline-file.md"])
        # unrelated file remains STAGED, byte-identical, out of the commit
        self.assertEqual(git("status", "--porcelain").stdout.strip(),
                         "A  unrelated-prestaged.txt")
        self.assertEqual(unrelated.read_text(),
                         "queued before the pipeline ran\n")


if __name__ == "__main__":
    unittest.main()
