"""Vault resource identity: exact-byte PDF identity and literal-path Git handling."""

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

import os

import subprocess

import tempfile

import unittest

from pathlib import Path

from unittest.mock import patch, Mock

import config

import vault


# ---- merged from test_phase0_vault.py ----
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



# ---- merged from test_vault_resource_git.py ----
def make_pdf(path: Path, payload: bytes | None = None,
             text: str | None = None) -> None:
    """Real PDF. Default: distinct byte content via incremental metadata
    (producer string) without visible text; text= inserts visible text."""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    if payload is not None:
        doc.set_metadata({"producer": payload.decode("latin-1")})
    doc.save(str(path))
    doc.close()


class ResourceGitSafetyTest(unittest.TestCase):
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
        isolated = patch.dict(os.environ, {
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_TERMINAL_PROMPT": "0"})
        isolated.start()
        self.addCleanup(isolated.stop)
        os.makedirs(self.fresh["VAULT"], exist_ok=True)
        os.makedirs(self.fresh["RESOURCES"], exist_ok=True)
        # hard network denial at the real boundary
        patcher = patch.object(
            __import__("requests").sessions.Session, "request",
            side_effect=AssertionError("network denied"))
        patcher.start()
        self.addCleanup(patcher.stop)

    # ---------- exact-byte resource identity ----------

    def test_same_visible_text_different_bytes_archived_separately(self):
        """Re-export hazard: identical visible text, distinct trailers.
        Exact-byte identity must keep both archives."""
        a = self.tree / "a.pdf"
        b = self.tree / "b.pdf"
        make_pdf(a, payload=b"export-A", text="same visible words")
        make_pdf(b, payload=b"export-B", text="same visible words")
        self.assertNotEqual(a.read_bytes(), b.read_bytes())
        import pymupdf
        da, db = pymupdf.open(str(a)), pymupdf.open(str(b))
        self.assertEqual("".join(str(p.get_text()) for p in da),
                         "".join(str(p.get_text()) for p in db),
                         "fixtures must render identical visible text")
        da.close(); db.close()
        d1, n1 = vault.stage_resource(str(a))
        d2, n2 = vault.stage_resource(str(b))
        self.assertTrue(n1)
        self.assertTrue(n2, "different bytes must not be treated as a "
                            "re-drop of the same source")
        self.assertNotEqual(Path(d1).read_bytes(), Path(d2).read_bytes())
        self.assertEqual(len(os.listdir(self.fresh["RESOURCES"])), 2)
        same_name = self.tree / "reexport" / "a.pdf"
        same_name.parent.mkdir()
        make_pdf(same_name, payload=b"export-C", text="same visible words")
        d3, n3 = vault.stage_resource(str(same_name))
        self.assertTrue(n3)
        self.assertNotEqual(d3, d1)
        self.assertEqual(Path(d3).read_bytes(), same_name.read_bytes())
        self.assertEqual(Path(d1).read_bytes(), a.read_bytes())

    def test_byte_identical_renamed_source_reuses_archive(self):
        src = self.tree / "L1.pdf"
        make_pdf(src, payload=b"identity-bytes-8444")
        dest1, new1 = vault.stage_resource(str(src))
        self.assertTrue(new1)
        copy = self.tree / "L1 (renamed).pdf"
        copy.write_bytes(src.read_bytes())
        dest2, new2 = vault.stage_resource(str(copy))
        self.assertFalse(new2, "byte-identical re-drop must reuse archive")
        self.assertEqual(dest1, dest2)
        self.assertEqual(len(os.listdir(self.fresh["RESOURCES"])), 1)

    def test_unreadable_and_missing_sources_fail_without_copy(self):
        src = self.tree / "locked.pdf"
        make_pdf(src)
        os.chmod(src, 0o000)
        self.addCleanup(os.chmod, src, 0o644)
        try:
            with open(src, "rb"):
                pass  # running as root would defeat this; check below
            readable = True
        except OSError:
            readable = False
        if not readable:
            with self.assertRaises(OSError):
                vault.stage_resource(str(src))
            self.assertEqual(os.listdir(self.fresh["RESOURCES"]), [],
                             "no bogus archive from an unreadable source")
        missing = self.tree / "gone.pdf"
        with self.assertRaises(OSError):
            vault.stage_resource(str(missing))
        self.assertEqual(os.listdir(self.fresh["RESOURCES"]), [],
                         "no bogus archive from a missing source")

    # ---------- literal path-only Git commits ----------

    def setUp_repo(self):
        repo = self.tree / "gitrepo"
        repo.mkdir()
        templates = self.tree / "empty-templates"
        templates.mkdir()
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GIT_") and k != "EDITOR"}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CONFIG_SYSTEM="/dev/null", GIT_TERMINAL_PROMPT="0",
                   GIT_LITERAL_PATHSPECS="1")
        def git(*argv):
            return subprocess.run([GIT, *argv], cwd=str(repo), check=True,
                                  env=env, capture_output=True, text=True)
        git("init", "--quiet", f"--template={templates}")
        git("config", "user.name", "phase0-fixture")
        git("config", "user.email", "phase0-fixture@invalid")
        git("config", "core.quotepath", "false")
        base = repo / ".base.md"
        base.write_text("repo seed\n")
        git("add", "--", ".base.md")
        git("commit", "-q", "-m", "seed")
        return repo, git

    def test_noop_unchanged_paths_leave_head_and_index_intact(self):
        repo, git = self.setUp_repo()
        mine = repo / "mine.md"
        mine.write_text("v1\n")
        unrelated = repo / "user-staged.txt"
        unrelated.write_text("user content\n")
        git("add", "--", "mine.md", "user-staged.txt")
        git("commit", "-q", "-m", "base")
        unrelated.write_text("user staged update\n")
        git("add", "--", "user-staged.txt")
        head_before = git("rev-parse", "HEAD").stdout
        real_run = subprocess.run
        spy = Mock(side_effect=real_run)
        with patch.object(vault.subprocess, "run", spy), \
                patch.object(config, "VAULT", str(repo)):
            vault.git_commit("no change", [str(mine)])
        self.assertFalse(any(call.args[0][1] == "commit"
                             for call in spy.call_args_list),
                         "unchanged paths must not invoke commit/hooks")
        self.assertEqual(git("rev-parse", "HEAD").stdout, head_before)
        self.assertEqual(git("status", "--porcelain").stdout.strip(),
                         "M  user-staged.txt",
                         "unrelated staged entry must be untouched")

    def test_empty_paths_is_noop(self):
        repo, git = self.setUp_repo()
        staged = repo / "x.txt"
        staged.write_text("staged\n")
        git("add", "--", "x.txt")
        head_before = git("rev-parse", "HEAD").stdout
        with patch.object(config, "VAULT", str(repo)):
            vault.git_commit("empty", [])
        self.assertEqual(git("rev-parse", "HEAD").stdout, head_before)
        self.assertIn("A  x.txt", git("status", "--porcelain").stdout)

    def test_literal_bracket_comma_unicode_path_committed_exactly(self):
        repo, git = self.setUp_repo()
        weird = "L[1], äußerung.pdf"
        target = repo / weird
        target.write_text("lecture pdf placeholder\n")
        other = repo / "other.md"
        other.write_text("unrelated worktree edit\n")
        other.write_text("unrelated worktree edit v2\n")
        git("add", "--", "other.md")
        git("commit", "-q", "-m", "other base")
        other.write_text("worktree drift\n")  # unstaged, must stay out
        with patch.object(config, "VAULT", str(repo)):
            vault.git_commit("archive lecture", [str(target)])
        files = git("show", "--name-only", "--format=").stdout.split("\n")
        self.assertIn(weird, files)
        self.assertNotIn("other.md", files)
        status = git("status", "--porcelain").stdout
        self.assertIn(" M other.md", status,
                      "unrelated unstaged edit stays in the worktree")
        self.assertNotIn(f"A  {weird}", status,
                         "requested path was committed, not left staged")

    def test_outside_vault_and_missing_paths_rejected_before_git(self):
        repo, git = self.setUp_repo()
        outside = self.tree / "outside.md"
        outside.write_text("not in the vault\n")
        with patch.object(config, "VAULT", str(repo)):
            with self.assertRaises(ValueError):
                vault.git_commit("bad", [str(outside)])
            with self.assertRaises(ValueError):
                vault.git_commit("bad", [str(repo / "missing.md")])
        self.assertEqual(git("status", "--porcelain").stdout.strip(), "",
                         "no git mutation may precede validation")

    def test_symlinks_and_git_internals_rejected_before_git(self):
        repo, _ = self.setUp_repo()
        target = repo / "private.md"
        target.write_text("private edit")
        link = repo / "alias.md"
        link.symlink_to(target)
        with patch.object(config, "VAULT", str(repo)), \
             patch.object(vault.subprocess, "run") as run:
            for path in [link, repo / ".git" / "config"]:
                with self.assertRaises(ValueError):
                    vault.git_commit("unsafe", [str(path)])
            run.assert_not_called()

    def test_read_and_archive_enumeration_fail_before_copy(self):
        src = self.tree / "source.pdf"
        make_pdf(src)
        with patch("builtins.open", side_effect=PermissionError), \
             patch("shutil.copy2") as copy:
            with self.assertRaises(PermissionError):
                vault.stage_resource(str(src))
            copy.assert_not_called()
        with patch.object(vault.os, "listdir", side_effect=PermissionError), \
             patch("shutil.copy2") as copy:
            with self.assertRaises(PermissionError):
                vault.stage_resource(str(src))
            copy.assert_not_called()

    def test_explicit_global_identity_config_still_works(self):
        repo, git = self.setUp_repo()
        git("config", "--unset", "user.name")
        git("config", "--unset", "user.email")
        cfg = self.tree / "identity.gitconfig"
        cfg.write_text("[user]\nname = fixture-global\nemail = fixture@invalid\n")
        target = repo / "global.md"
        target.write_text("owned")
        with patch.object(config, "VAULT", str(repo)), \
             patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(cfg)}):
            vault.git_commit("global identity", [str(target)])
        self.assertEqual(git("show", "--name-only", "--format=").stdout.strip(),
                         "global.md")

    def test_unrelated_staged_blob_and_worktree_both_preserved(self):
        repo, git = self.setUp_repo()
        user = repo / "user.md"
        user.write_text("staged version")
        git("add", "--", "user.md")
        staged_before = git("ls-files", "--stage", "--", "user.md").stdout
        user.write_text("unstaged personal edit")
        mine = repo / "mine.md"
        mine.write_text("pipeline output")
        with patch.object(config, "VAULT", str(repo)):
            vault.git_commit("owned only", [str(mine)])
        self.assertEqual(git("ls-files", "--stage", "--", "user.md").stdout,
                         staged_before)
        self.assertEqual(git("show", ":user.md").stdout, "staged version")
        self.assertEqual(user.read_text(), "unstaged personal edit")
        self.assertEqual(git("show", "--name-only", "--format=").stdout.strip(),
                         "mine.md")
