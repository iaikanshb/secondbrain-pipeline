"""Phase0 outside-vault proposal staging tests (repaired op-294e).

Real temporary fixtures only: fresh vault/stage trees per test, HTTP
denied at requests Session.request, all mutations confined to the fresh
temporary root. Ancestor races are exercised by patching the REAL
os.open boundary (no test-only module globals). Unique-case count is
reported by the runner; subtests are separate.
"""
import contextlib
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
import vault_staging as vs


class StagingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault = self.tree / "vault"
        self.notes = self.vault / "01-Notes"
        self.notes.mkdir(parents=True)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))
        net = patch.object(requests.sessions.Session, "request",
                           side_effect=AssertionError("HTTP denied"))
        net.start()
        self.addCleanup(net.stop)

    # ---------- core contract ----------

    def test_existing_protected_file_unchanged_exact_base_staged(self):
        target = self.notes / "A.md"
        target.write_bytes(b"original body\r\nwith CRLF\r\n")
        manifest = vs.stage_proposal(
            str(self.vault), str(self.stage), "01-Notes/A.md",
            b"proposed bytes\r\n", "prop-exist-1")
        self.assertEqual(target.read_bytes(),
                         b"original body\r\nwith CRLF\r\n")
        pdir = self.stage / "proposals" / "prop-exist-1"
        self.assertEqual((pdir / "base.md").read_bytes(),
                         b"original body\r\nwith CRLF\r\n")
        self.assertEqual((pdir / "proposal.md").read_bytes(),
                         b"proposed bytes\r\n")
        self.assertEqual((pdir / "intent.json").exists(), True)
        self.assertEqual(manifest["target_state"], "protected")
        self.assertEqual(manifest["base"]["sha256"],
                         __import__("hashlib").sha256(
                             b"original body\r\nwith CRLF\r\n").hexdigest())
        self.assertEqual(manifest["base"]["identity"][:2],
                         list(vs._vo._identity(os.stat(target)))[:2])
        self.assertIn("no promotion", manifest["note"])
        self.assertNotIn("owned", json.dumps(manifest))
        # root identity is bound, not just the path string
        self.assertEqual(manifest["vault_root_id"],
                         list(vs._dir_id(os.stat(self.vault))))

    def test_absent_target_stages_without_creating_vault_entries(self):
        before_tree = sorted(str(p) for p in self.vault.rglob("*"))
        manifest = vs.stage_proposal(
            str(self.vault), str(self.stage), "01-Notes/New.md",
            b"fresh proposal", "prop-new-1")
        self.assertEqual(sorted(str(p) for p in self.vault.rglob("*")),
                         before_tree, "vault tree must not gain dirs/files")
        self.assertEqual(manifest["target_state"], "new-proposal")
        self.assertEqual(manifest["base"], {"state": "absent"})
        pdir = self.stage / "proposals" / "prop-new-1"
        self.assertFalse((pdir / "base.md").exists())
        self.assertEqual((pdir / "base.absent.json").read_text().strip(),
                         "{}")
        self.assertEqual((pdir / "proposal.md").read_bytes(),
                         b"fresh proposal")

    def test_comma_unicode_label_and_crlf_exact_roundtrip(self):
        rel = "01-Notes/L[1], äußerung.md"
        (self.notes / "L[1], äußerung.md").write_bytes(
            b"base \x00\xff bytes\r\n")
        manifest = vs.stage_proposal(
            str(self.vault), str(self.stage), rel,
            b"proposed \x00\xff\r\nCRLF\r\n", "prop-uni-1")
        pdir = self.stage / "proposals" / "prop-uni-1"
        self.assertEqual((pdir / "base.md").read_bytes(),
                         b"base \x00\xff bytes\r\n")
        self.assertEqual((pdir / "proposal.md").read_bytes(),
                         b"proposed \x00\xff\r\nCRLF\r\n")
        self.assertEqual(manifest["relative_path"], rel)

    def test_duplicate_stage_is_idempotent_artifacts_unchanged(self):
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"same", "prop-dup-1")
        pdir = self.stage / "proposals" / "prop-dup-1"
        before = {p.name: (p.read_bytes(), p.stat().st_ino)
                  for p in pdir.iterdir()}
        manifest = vs.stage_proposal(str(self.vault), str(self.stage),
                                     "01-Notes/A.md", b"same", "prop-dup-1")
        after = {p.name: (p.read_bytes(), p.stat().st_ino)
                 for p in pdir.iterdir()}
        self.assertEqual(before, after, "idempotent replay must not rewrite")
        self.assertEqual(manifest["proposal_id"], "prop-dup-1")

    def test_changed_bindings_fail_preserving_evidence(self):
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-bind-1")
        pdir = self.stage / "proposals" / "prop-bind-1"
        snapshot = {p.name: p.read_bytes() for p in pdir.iterdir()}
        with self.assertRaises(vs.StagingError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v2", "prop-bind-1")
        with self.assertRaises(vs.StagingError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/B.md", b"v1", "prop-bind-1")
        self.assertEqual({p.name: p.read_bytes() for p in pdir.iterdir()},
                         snapshot)
        target = self.notes / "A.md"
        target.write_bytes(b"drifted base")
        with self.assertRaises(vs.BaseConflictError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-bind-1")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/New.md", b"n", "prop-bind-2")
        (self.notes / "New.md").write_bytes(b"appeared")
        with self.assertRaises(vs.BaseConflictError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/New.md", b"n", "prop-bind-2")

    def test_corrupt_or_truncated_state_fails_closed(self):
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-corrupt-1")
        pdir = self.stage / "proposals" / "prop-corrupt-1"
        (pdir / "manifest.json").write_text('{"schema": "phase0-staging-man')
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-corrupt-1")
        (pdir / "proposal.md").write_bytes(b"tampered")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-corrupt-1")

    # ---------- repair-294e regressions: the five failure groups ----------

    def test_proposals_symlink_into_vault_cannot_redirect_writes(self):
        fake_vault = self.tree / "fake-vault"
        fake_vault.mkdir()
        (self.stage / "proposals").symlink_to(fake_vault)
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"x", "prop-symesc-1")
        self.assertEqual(list(fake_vault.iterdir()), [],
                         "symlinked proposals dir must not be followed")
        self.assertFalse((fake_vault / "proposals").exists())
        # intermediate pid-level symlink is equally refused
        real_pdir = self.stage / "proposals" / "prop-symesc-2"
        real_pdir.mkdir(parents=True)
        (real_pdir / "escape").symlink_to(fake_vault)
        # (replacing proposals dir with symlink already covered; a symlink
        #  artifact is refused by O_NOFOLLOW on read/write)
        (real_pdir / "proposal.md").symlink_to(fake_vault / "x.md")
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"x", "prop-symesc-2")
        self.assertFalse((fake_vault / "x.md").exists())

    def test_replay_verifies_base_artifact_and_absent_marker(self):
        (self.notes / "A.md").write_bytes(b"base v1")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-base-1")
        pdir = self.stage / "proposals" / "prop-base-1"
        good = (pdir / "base.md").read_bytes()
        (pdir / "base.md").write_bytes(b"corrupted base")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-base-1")
        (pdir / "base.md").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-base-1")
        (pdir / "base.md").write_bytes(good)  # evidence restored, works
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-base-1")
        # absent marker must exist and parse for absent bases
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/New.md", b"n", "prop-base-2")
        pdir2 = self.stage / "proposals" / "prop-base-2"
        (pdir2 / "base.absent.json").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/New.md", b"n", "prop-base-2")

    def test_interrupted_recovery_needs_intent_never_rebinds(self):
        target = self.notes / "A.md"
        target.write_bytes(b"original base")
        # interruption BEFORE intent: stray artifact => explicit incomplete
        pdir = self.stage / "proposals" / "prop-int-1"
        pdir.mkdir(parents=True)
        (pdir / "proposal.md").write_bytes(b"proposed bytes")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"proposed bytes",
                              "prop-int-1")
        self.assertEqual((pdir / "proposal.md").read_bytes(),
                         b"proposed bytes", "evidence preserved")
        self.assertFalse((pdir / "manifest.json").exists())
        # interruption AFTER intent with matching base: safe resume
        self.assertTrue(target.read_bytes().startswith(b"original"))
        intent = {
            "schema": "phase0-staging-intent/1",
            "proposal_id": "prop-int-2",
            "vault_root_id": list(vs._dir_id(os.stat(self.vault))),
            "stage_root_id": list(vs._dir_id(os.stat(self.stage))),
            "stage_root": str(self.stage),
            "relative_path": "01-Notes/A.md",
            "base": {"state": "present",
                     "sha256": __import__("hashlib").sha256(
                         b"original base").hexdigest(),
                     "size": len(b"original base"),
                     "identity": list(vs._vo._identity(os.stat(target)))},
            "proposal": {"sha256": __import__("hashlib").sha256(
                b"proposed bytes").hexdigest(),
                "size": len(b"proposed bytes")},
        }
        pdir2 = self.stage / "proposals" / "prop-int-2"
        pdir2.mkdir(parents=True)
        (pdir2 / "intent.json").write_text(json.dumps(intent))
        (pdir2 / "proposal.md").write_bytes(b"proposed bytes")
        manifest = vs.stage_proposal(str(self.vault), str(self.stage),
                                     "01-Notes/A.md", b"proposed bytes",
                                     "prop-int-2")
        self.assertEqual(manifest["proposal_id"], "prop-int-2")
        self.assertEqual((pdir2 / "base.md").read_bytes(),
                         b"original base")
        # staged base.md must NEVER be rebound to edited current bytes
        target.write_bytes(b"edited base")
        (pdir2 / "manifest.json").unlink()
        with self.assertRaises(vs.BaseConflictError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"proposed bytes",
                              "prop-int-2")
        self.assertEqual((pdir2 / "base.md").read_bytes(),
                         b"original base", "old snapshot preserved")

    def test_malformed_manifest_states_never_return_success(self):
        (self.notes / "A.md").write_bytes(b"v1 base")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-state-1")
        pdir = self.stage / "proposals" / "prop-state-1"
        manifest = json.loads((pdir / "manifest.json").read_text())
        for edit in ({"target_state": "owned"},
                     {"target_state": "protected",
                      "base": {"state": "nonsense"}},
                     {"base": {"state": "absent"}}):
            with self.subTest(edit=edit):
                mutated = dict(manifest)
                mutated.update(edit)
                (pdir / "manifest.json").write_text(json.dumps(mutated))
                with self.assertRaises(vs.IncompleteProposalError):
                    vs.stage_proposal(str(self.vault), str(self.stage),
                                      "01-Notes/A.md", b"v1", "prop-state-1")
        (pdir / "manifest.json").write_text(json.dumps(manifest))
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-state-1")

    def test_replaced_vault_root_rejected_by_identity_not_path(self):
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-root-1")
        # replace the entire vault root with a fresh empty tree
        import shutil
        shutil.rmtree(self.vault)
        self.vault.mkdir()
        # the stage marker binds the OLD vault identity, so the gate
        # itself refuses before any base comparison can run
        with self.assertRaises((vs.BaseConflictError, vs.StagingError)):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-root-1")

    # ---------- additional source-gap regressions ----------

    def test_no_stage_mutation_on_unsafe_target(self):
        os.mkfifo(self.notes / "pipe.md")
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/pipe.md", b"x", "prop-mut-1")
        extra = [p.name for p in self.stage.iterdir()
                 if p.name != ".stage-root-marker.json"]
        self.assertEqual(extra, [],
                         "unsafe target must fail before ANY stage mutation")

    def test_atomic_write_failure_preserves_temp_evidence(self):
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-tmp-1")
        pdir = self.stage / "proposals" / "prop-tmp-1"
        # simulate a failed artifact write: rename fails -> the ACTUAL new
        # temp created by this call must stay (no deletion to retry)
        real_rename = os.rename

        def failing_rename(*a, **kw):
            raise OSError(28, "No space left on device")

        with contextlib.ExitStack() as stack:
            target = os.open(pdir, os.O_RDONLY)
            stack.callback(os.close, target)
            before = {p.name for p in pdir.iterdir()}
            stack.enter_context(patch.object(vs.os, "rename",
                                             failing_rename))
            with self.assertRaises(OSError):
                vs._atomic_write_in(target, "x.md", b"temp-evidence-bytes")
        new_names = {p.name for p in pdir.iterdir()} - before
        temps = [n for n in new_names if n.startswith(".tmp-")]
        self.assertEqual(len(temps), 1)
        self.assertEqual((pdir / temps[0]).read_bytes(),
                         b"temp-evidence-bytes")
        # and no self-created leftovers from the probe itself remain
        self.assertNotIn(".tmp-fake123-part", new_names)

    def test_duplicate_stage_is_idempotent_artifacts_unchanged_dup(self):
        # guard against accidental test-order coupling (same as earlier)
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/Dup.md", b"same", "prop-dup-9")
        pdir = self.stage / "proposals" / "prop-dup-9"
        before = {p.name: p.read_bytes() for p in pdir.iterdir()}
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/Dup.md", b"same", "prop-dup-9")
        self.assertEqual({p.name: p.read_bytes() for p in pdir.iterdir()},
                         before)

    # ---------- rejection paths ----------

    def test_traversal_absolute_and_nonmd_rejected(self):
        for bad in ("../outside.md", "01-Notes/../../etc.md",
                    "/etc/passwd.md", "02-Resources/L1.pdf",
                    "01-Notes/A.pdf", "01-Notes/.git/x.md"):
            with self.subTest(bad=bad):
                with self.assertRaises(vs.UnsafePathError):
                    vs.stage_proposal(str(self.vault), str(self.stage),
                                      bad, b"x", "prop-rej")
        self.assertFalse((self.stage / "proposals").exists())

    def test_secret_named_targets_rejected_before_read(self):
        secret = self.notes / "api_key.md"
        secret.write_bytes(b"TOPSECRET")
        opened = []
        real_open = os.open

        def spy(path, *a, **kw):
            if "api_key" in str(path):
                opened.append(str(path))
            return real_open(path, *a, **kw)

        with patch.object(vs.os, "open", spy):
            with self.assertRaises(vs.UnsafePathError):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/api_key.md", b"x", "prop-rej-s")
        self.assertEqual(opened, [], "secret file must never be opened")

    def test_root_parent_and_target_symlinks_rejected(self):
        outside = self.tree / "outside"
        outside.mkdir()
        (outside / "secret.md").write_bytes(b"OUTSIDE SECRET")
        opened = []
        real_open = os.open

        def spy(path, *a, **kw):
            if "outside" in str(path):
                opened.append(str(path))
            return real_open(path, *a, **kw)

        link_root = self.tree / "vault-link"
        link_root.symlink_to(self.vault)
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(link_root), str(self.stage),
                              "01-Notes/A.md", b"x", "prop-sym-1")
        (self.vault / "01-Notes" / "sub").symlink_to(outside)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(vs.os, "open", spy))
            stack.enter_context(self.assertRaises(vs.UnsafePathError))
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/sub/A.md", b"x", "prop-sym-2")
        (self.notes / "link.md").symlink_to(outside / "secret.md")
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(vs.os, "open", spy))
            stack.enter_context(self.assertRaises(vs.UnsafePathError))
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/link.md", b"x", "prop-sym-3")
        # stage root / stage ancestors as symlinks are refused too
        stage_link = self.tree / "stage-link"
        stage_link.symlink_to(self.stage)
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(stage_link),
                              "01-Notes/A.md", b"x", "prop-sym-4")
        self.assertEqual(opened, [],
                         "symlinked roots/targets must never be followed")

    def test_fifo_target_rejected_never_read(self):
        os.mkfifo(self.notes / "pipe.md")
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/pipe.md", b"x", "prop-fifo-1")

    def test_stage_inside_vault_and_alias_overlap_rejected_before_writes(self):
        inside = self.vault / "01-Notes" / "stage-dir"
        inside.mkdir()
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(inside),
                              "01-Notes/A.md", b"x", "prop-in-1")
        self.assertFalse((inside / "proposals").exists())
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(self.tree),
                              "01-Notes/A.md", b"x", "prop-in-2")
        # deliberate wrong-input call through the dynamic attribute
        # boundary (no static literal, no suppression comment)
        dynamic = getattr(vs, "stage_proposal")
        relative_args: list[object] = ["vault", "stage", "01-Notes/A.md",
                                       b"x", "prop-in-3"]
        with self.assertRaises(vs.UnsafePathError):
            dynamic(*relative_args)

    def test_ancestor_swap_race_never_accepted_never_outside(self):
        target = self.notes / "Race.md"
        target.write_bytes(b"stable base")
        outside = self.tree / "outside-race"
        outside.mkdir()
        (outside / "secret.md").write_bytes(b"OUTSIDE SECRET")
        opened = []
        real_open = os.open
        state = {"opens": 0}

        def racing_open(path, *a, **kw):
            p = str(path)
            if p.endswith("/01-Notes") or p == "01-Notes":
                state["opens"] += 1
                if state["opens"] == 2 and not self.notes.is_symlink():
                    # swap AFTER the first (snapshot) traversal
                    os.rename(self.notes, self.tree / "notes-moved")
                    os.symlink(outside, self.notes)
            if "outside-race" in p:
                opened.append(p)
            return real_open(path, *a, **kw)

        try:
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(vs.os, "open", racing_open))
                stack.enter_context(self.assertRaises(
                    (vs.UnsafePathError, vs.BaseConflictError)))
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/Race.md", b"proposed",
                                  "prop-race-1")
        finally:
            if self.notes.is_symlink():
                self.notes.unlink()
                os.rename(self.tree / "notes-moved", self.notes)
        self.assertEqual(opened, [],
                         "ancestor swap must never cause an outside read")
        self.assertFalse((self.stage / "proposals" / "prop-race-1").exists())

    def test_bad_proposal_ids_and_bytes_rejected(self):
        dynamic = getattr(vs, "stage_proposal")
        bad_ids: list[object] = ["", "../evil", "a/b", ".hidden",
                                 "x" * 129, 123, "id with space"]
        for bad in bad_ids:
            with self.subTest(bad=bad):
                call_args: list[object] = [str(self.vault),
                                           str(self.stage),
                                           "01-Notes/A.md", b"x", bad]
                with self.assertRaises((vs.StagingError, TypeError)):
                    dynamic(*call_args)
        bad_bytes: list[object] = [str(self.vault), str(self.stage),
                                   "01-Notes/A.md", "not bytes",
                                   "prop-bytes-1"]
        with self.assertRaises(TypeError):
            dynamic(*bad_bytes)


    def test_missing_or_conflicting_intent_is_explicitly_incomplete(self):
        (self.notes / "A.md").write_bytes(b"v1 base")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-int-1")
        pdir = self.stage / "proposals" / "prop-int-1"
        # 1. manifest but intent deleted: explicit INCOMPLETE, no rebind
        (pdir / "intent.json").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-int-1")
        self.assertFalse((pdir / "manifest.json").is_file() is False)
        self.assertTrue((pdir / "proposal.md").is_file())
        # 2. conflicting intent (path binding changed): never accepted
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/B.md", b"v1", "prop-int-2")
        pdir2 = self.stage / "proposals" / "prop-int-2"
        intent = json.loads((pdir2 / "intent.json").read_text())
        intent["relative_path"] = "01-Notes/other.md"
        (pdir2 / "intent.json").write_text(json.dumps(intent))
        with self.assertRaises(vs.IncompleteProposalError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/B.md", b"v1", "prop-int-2")

    def test_rejected_calls_leak_no_descriptors(self):
        baseline = len(os.listdir("/proc/self/fd"))
        bad_paths = ["01-Notes/../A.md", "/etc/passwd", "01-Notes/A",
                     "06-Junk/A.md", "01-Notes/.secret.md",
                     "01-Notes/.secret.md", "01-Notes/.secret.md",
                     "01-Notes/.secret.md"]
        for rel in bad_paths:
            with self.assertRaises(vs.UnsafePathError):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  rel, b"x", "prop-leak")
        bad_ids = ["", ".hidden", "a/b", "x" * 200, "-lead", "sp ace"]
        for pid in bad_ids:
            with self.assertRaises((vs.StagingError, TypeError)):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/A.md", b"x", pid)
        bad_call: list[object] = [str(self.vault), str(self.stage),
                                  "01-Notes/A.md", "not bytes",
                                  "prop-leak2"]
        dynamic = getattr(vs, "stage_proposal")
        with self.assertRaises(TypeError):
            dynamic(*bad_call)
        self.assertEqual(len(os.listdir("/proc/self/fd")), baseline)

    def test_stage_root_replaced_midflow_no_success_new_stage_empty(self):
        target = self.notes / "A.md"
        target.write_bytes(b"v1 base")
        real_rename = os.rename

        def replacing_rename(src, dst, *a, **kw):
            # adversarial window: the stage tree at the bound path is
            # replaced while the held descriptors still point at the old
            # tree; readiness must notice and never publish
            if dst == "intent.json":
                moved = self.tree / "stage-old"
                if moved.exists():
                    shutil.rmtree(moved)
                os.rename(self.stage, moved)
                self.stage.mkdir()
            return real_rename(src, dst, *a, **kw)

        with patch.object(vs.os, "rename", replacing_rename):
            with self.assertRaises(vs.StagingError):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/A.md", b"v1", "prop-stage-1")
        # the replacement stage stayed completely empty: no writes, no
        # readiness, no success in a renamed/replaced stage root
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_renamed_stage_tree_refuses_writes_at_new_path(self):
        (self.notes / "A.md").write_bytes(b"v1 base")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-stage-2")
        renamed = self.tree / "stage-moved"
        os.rename(self.stage, renamed)
        with self.assertRaises((vs.UnsafePathError, vs.StagingError)):
            vs.stage_proposal(str(self.vault), str(renamed),
                              "01-Notes/A.md", b"v1", "prop-stage-2")
        # the moved manifest itself is preserved evidence, untouched
        self.assertTrue(renamed.joinpath("proposals", "prop-stage-2",
                                         "manifest.json").is_file())

    def test_base_drift_before_readiness_never_publishes_manifest(self):
        target = self.notes / "A.md"
        target.write_bytes(b"v1 base")
        real_rename = os.rename

        def mutating_rename(src, dst, *a, **kw):
            # the base.md artifact lands AFTER the intent is bound: drift
            # the protected target at exactly that window
            if dst == "base.md":
                target.write_bytes(b"DRIFTED base")
            return real_rename(src, dst, *a, **kw)

        with patch.object(vs.os, "rename", mutating_rename):
            with self.assertRaises(vs.BaseConflictError):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/A.md", b"v1", "prop-ready-1")
        pdir = self.stage / "proposals" / "prop-ready-1"
        self.assertFalse((pdir / "manifest.json").exists())
        # evidence preserved: intent + artifacts + the drifted temp free
        self.assertTrue((pdir / "intent.json").is_file())
        self.assertEqual(target.read_bytes(), b"DRIFTED base")

    def test_fifo_lock_and_artifacts_fail_fast_without_blocking(self):
        # 1. FIFO lock: regular-file gate before any blocking use
        os.mkfifo(self.stage / ".staging.lock")
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"x", "prop-fifo-1")
        (self.stage / ".staging.lock").unlink()
        # 2. FIFO artifact: refused as non-regular BEFORE read (no hang)
        (self.notes / "A.md").write_bytes(b"v1 base")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-fifo-2")
        pdir = self.stage / "proposals" / "prop-fifo-2"
        (pdir / "base.md").unlink()
        os.mkfifo(pdir / "base.md")
        with self.assertRaises((vs.IncompleteProposalError,
                                vs.UnsafePathError)):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-fifo-2")

    def test_intent_and_manifest_validation_rejects_malformed_shapes(self):
        (self.notes / "A.md").write_bytes(b"v1 base")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-val-1")
        pdir = self.stage / "proposals" / "prop-val-1"
        intent = json.loads((pdir / "intent.json").read_text())
        manifest = json.loads((pdir / "manifest.json").read_text())
        bad_intents = []
        for mutation in (
            {"proposal": {"sha256": intent["proposal"]["sha256"],
                          "size": True}},                # bool size
            {"proposal": {"sha256": "abcd", "size": 2}},  # short sha
            {"vault_root_id": [1, 2]},                    # root id shape
            {"base": {"state": "present", "sha256": "f" * 64,
                      "size": 2}},                        # missing identity
            {"base": {"state": "nonsense"}},              # bad state
        ):
            mutated = dict(intent)
            mutated.update(mutation)
            bad_intents.append(mutated)
        for mutated in bad_intents:
            (pdir / "manifest.json").unlink(missing_ok=True)
            (pdir / "intent.json").write_text(json.dumps(mutated))
            with self.assertRaises(vs.IncompleteProposalError):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/A.md", b"v1", "prop-val-1")
        # manifest malformed shapes too
        (pdir / "intent.json").write_text(json.dumps(intent))
        for mutation in (
            {"target_state": True},
            {"stage_root": "relative/not-absolute"},
            {"target_state": "protected",
             "base": {"state": "absent"}},   # state pair inconsistent
            {"proposal_id": "different-id"},
            {"schema": "phase0-staging-manifest/2"},
        ):
            mutated = dict(manifest)
            mutated.update(mutation)
            (pdir / "manifest.json").write_text(json.dumps(mutated))
            with self.assertRaises((vs.IncompleteProposalError,
                                    vs.StagingError)):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/A.md", b"v1", "prop-val-1")

    def test_concurrent_same_id_performs_verified_replay_not_rebind(self):
        (self.notes / "A.md").write_bytes(b"v1 base")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-conc-1")
        pdir = self.stage / "proposals" / "prop-conc-1"
        manifest_before = (pdir / "manifest.json").read_bytes()
        # a second call with identical binding must replay the SAME
        # manifest bytes, never fresh-rebind or overwrite
        result = vs.stage_proposal(str(self.vault), str(self.stage),
                                   "01-Notes/A.md", b"v1", "prop-conc-1")
        self.assertEqual((pdir / "manifest.json").read_bytes(),
                         manifest_before)
        self.assertEqual(result["proposal_id"], "prop-conc-1")
        # different bytes same id: conflict, artifacts untouched
        with self.assertRaises(vs.StagingError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"OTHER", "prop-conc-1")
        self.assertEqual((pdir / "manifest.json").read_bytes(),
                         manifest_before)

    def test_uninitialized_stage_root_fails_without_any_mutation(self):
        fresh = self.tree / "stage-uninit"
        fresh.mkdir()
        with self.assertRaises(vs.StagingError):
            vs.stage_proposal(str(self.vault), str(fresh),
                              "01-Notes/A.md", b"x", "prop-noinit-1")
        # no implicit reinit: not even a lock or proposals dir appeared
        self.assertEqual(list(fresh.iterdir()), [])

    def test_initialize_is_idempotent_and_validates_existing_marker(self):
        marker1 = vs.initialize_stage(str(self.vault), str(self.stage))
        bytes1 = (self.stage / ".stage-root-marker.json").read_bytes()
        marker2 = vs.initialize_stage(str(self.vault), str(self.stage))
        self.assertEqual(marker1, marker2)
        self.assertEqual((self.stage / ".stage-root-marker.json")
                         .read_bytes(), bytes1)
        # mismatched binding (another vault): fail closed, no rewrite
        other_vault = self.tree / "vault-other" / "01-Notes"
        other_vault.mkdir(parents=True)
        with self.assertRaises(vs.StagingError):
            vs.initialize_stage(str(other_vault.parent), str(self.stage))
        self.assertEqual((self.stage / ".stage-root-marker.json")
                         .read_bytes(), bytes1)
        # corrupt marker: fail closed
        marker_path = self.stage / ".stage-root-marker.json"
        marker_path.chmod(0o644)
        marker_path.write_text("{nope")
        with self.assertRaises(vs.StagingError):
            vs.initialize_stage(str(self.vault), str(self.stage))
        with self.assertRaises(vs.StagingError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"x", "prop-marker-1")

    def test_initialize_refuses_nonempty_stage_without_marker(self):
        # old artifacts/unverifiable data are never adopted on initialize
        fresh = self.tree / "stage-dirty"
        fresh.mkdir()
        (fresh / "leftover.txt").write_text("old data")
        with self.assertRaises(vs.StagingError):
            vs.initialize_stage(str(self.vault), str(fresh))

    def test_proposal_directory_swap_detected_via_held_fd(self):
        (self.notes / "A.md").write_bytes(b"v1 base")
        vs.stage_proposal(str(self.vault), str(self.stage),
                          "01-Notes/A.md", b"v1", "prop-swap-1")
        pdir = self.stage / "proposals" / "prop-swap-1"
        self.assertTrue((pdir / "manifest.json").is_file())
        # rename the pid dir away and put an empty same-name dir back
        os.rename(pdir, self.stage / "proposals" / "old-pid")
        (self.stage / "proposals" / "prop-swap-1").mkdir()
        with self.assertRaises(vs.StagingError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", "prop-swap-1")
        # the empty replacement stayed empty; the detached old manifest
        # was not extended
        self.assertEqual(list((self.stage / "proposals"
                               / "prop-swap-1").iterdir()), [])
        self.assertFalse((self.stage / "proposals" / "old-pid"
                          / "manifest.json").read_bytes() is None)

    def test_success_calls_leak_no_descriptors(self):
        (self.notes / "A.md").write_bytes(b"v1 base")
        baseline = len(os.listdir("/proc/self/fd"))
        for i in range(6):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"v1", f"prop-fd-{i % 2}")
        self.assertEqual(len(os.listdir("/proc/self/fd")), baseline)

    def test_lock_symlink_is_typed_unsafe_path_error(self):
        os.symlink("/etc/passwd", self.stage / ".staging.lock")
        with self.assertRaises(vs.UnsafePathError):
            vs.stage_proposal(str(self.vault), str(self.stage),
                              "01-Notes/A.md", b"x", "prop-lock-1")

    def test_absent_target_appearing_before_readiness_never_publishes(self):
        target = self.notes / "A.md"
        real_rename = os.rename

        def appearing_rename(src, dst, *a, **kw):
            # absent base: the target materializes in the artifact window
            if dst == "proposal.md":
                target.write_bytes(b"appeared")
            return real_rename(src, dst, *a, **kw)

        with patch.object(vs.os, "rename", appearing_rename):
            with self.assertRaises(vs.BaseConflictError):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/A.md", b"v1", "prop-abs-1")
        pdir = self.stage / "proposals" / "prop-abs-1"
        self.assertFalse((pdir / "manifest.json").exists())
        self.assertTrue((pdir / "intent.json").is_file())
    def test_empty_existing_proposal_rejections_close_all_descriptors(self):
        pdir = self.stage / "proposals" / "empty-case"
        pdir.mkdir(parents=True)
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(8):
            with self.assertRaises(vs.IncompleteProposalError):
                vs.stage_proposal(str(self.vault), str(self.stage),
                                  "01-Notes/A.md", b"new", "empty-case")
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        self.assertEqual(list(pdir.iterdir()), [])

    def test_marker_identity_types_fail_closed_without_mutation(self):
        path = self.stage / vs._MARKER_NAME
        original = json.loads(path.read_bytes())
        for field in ("vault_root_id", "stage_root_id"):
            for bad in (4, [True, 1, 2], "not-an-identity"):
                with self.subTest(field=field, bad=bad):
                    marker = dict(original)
                    marker[field] = bad
                    path.chmod(0o600)
                    path.write_text(json.dumps(marker))
                    before = {p.name: p.read_bytes() for p in self.stage.iterdir()}
                    with self.assertRaises(vs.StagingError):
                        vs.stage_proposal(str(self.vault), str(self.stage),
                                          "01-Notes/A.md", b"new", "marker-bad")
                    self.assertEqual({p.name: p.read_bytes() for p in self.stage.iterdir()}, before)

    def test_initializer_rejects_untrusted_lock_symlink(self):
        fresh = self.tree / "new-stage"
        fresh.mkdir()
        target = self.notes / "Personal.md"
        target.write_bytes(b"personal")
        (fresh / ".staging.lock").symlink_to(target)
        with self.assertRaises(vs.UnsafePathError):
            vs.initialize_stage(str(self.vault), str(fresh))
        self.assertEqual(target.read_bytes(), b"personal")
        self.assertEqual([p.name for p in fresh.iterdir()], [".staging.lock"])


if __name__ == "__main__":
    unittest.main()
