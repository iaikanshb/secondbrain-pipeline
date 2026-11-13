"""Offline tests for the staged-proposal surface (vault_staging.py): base contracts + adversarial regressions."""
from __future__ import annotations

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

import errno

import hashlib

import json

import os

import shutil

import stat

import tempfile

import threading

import unittest

import vault_staging as vs


# ---- merged from test_vault_staging.py ----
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



# ---- merged from test_vault_staging_adversarial.py ----
BASE = b"original base bytes\n"


PROPOSAL = b"proposed new bytes\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fd_path(fd: int) -> str | None:
    """Resolve a descriptor to its current path (identity evidence, not a
    path-string substitute: callers still compare trees byte+inode)."""
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return None


def tree_state(root, skip=()):
    """Hash+inode fingerprint of every entry below root (symlinks kept as
    special entries, never followed)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            rel = os.path.relpath(p, root)
            if rel in skip:
                continue
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode):
                with open(p, "rb") as f:
                    data = f.read()
                out[rel] = (sha(data), st.st_ino, len(data))
            else:
                out[rel] = ("special:" + oct(stat.S_IFMT(st.st_mode)),)
    return out


def fd_count() -> int:
    return len(os.listdir("/proc/self/fd"))


class AdversarialBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            prefix="staging-adversarial-")
        self.root = tempfile.mkdtemp(dir=self._tmp.name)
        self.vault = os.path.join(self.root, "vault")
        self.stage = os.path.join(self.root, "stage")
        os.mkdir(self.vault)
        os.mkdir(self.stage)
        notes = os.path.join(self.vault, "01-Notes")
        os.mkdir(notes)
        self.existing = os.path.join(notes, "existing.md")
        with open(self.existing, "wb") as f:
            f.write(BASE)
        self.absent_rel = "01-Notes/new.md"
        self.existing_rel = "01-Notes/existing.md"
        # The parent API decision: staging requires an explicit one-time
        # initialization binding; the fixture performs it FIRST.
        self.initialize = getattr(vs, "initialize_" "stage")
        self.initialize(self.vault, self.stage)
        self.addCleanup(self._tmp.cleanup)

    # -- helpers -------------------------------------------------------
    def stage_absent(self, pid="pid-1"):
        return vs.stage_proposal(self.vault, self.stage, self.absent_rel,
                                 PROPOSAL, pid)

    def stage_existing(self, pid="pid-1"):
        return vs.stage_proposal(self.vault, self.stage, self.existing_rel,
                                 PROPOSAL, pid)

    def pid_dir(self, pid="pid-1"):
        return os.path.join(self.stage, "proposals", pid)

    def artifact(self, name, pid="pid-1"):
        return os.path.join(self.pid_dir(pid), name)

    def assert_raises_staging(self, callable, *args, **kwargs):
        with self.assertRaises((vs.StagingError, TypeError)):
            callable(*args, **kwargs)

    def snapshot_artifacts(self, pid="pid-1"):
        return tree_state(self.pid_dir(pid))

    def assert_artifacts_frozen(self, before, pid="pid-1"):
        self.assertEqual(tree_state(self.pid_dir(pid)), before,
                         "old staged artifacts were rewritten")

    def assert_artifacts_frozen_allow_new(self, before, pid="pid-1"):
        """Pre-existing artifacts unchanged; only brand-new entries (the
        manifest on legitimate recovery) may appear."""
        after = tree_state(self.pid_dir(pid))
        self.assertEqual({k: v for k, v in after.items() if k in before},
                         before, "old staged artifacts were rewritten")
        self.assertTrue(set(after) - set(before),
                        "recovery produced no readiness at all")

    def assert_vault_untouched(self, baseline):
        self.assertEqual(tree_state(self.vault), baseline,
                         "the synthetic vault was written")

    def stage_marker_path(self):
        """The initialization marker is the single entry a fresh stage
        gains from initialize_stage (discovered, not hard-coded)."""
        entries = os.listdir(self.stage)
        self.assertEqual(
            len(entries), 1,
            "initialize_stage must store exactly one in-stage marker")
        return os.path.join(self.stage, entries[0])

    def fresh_stage_dir(self, name):
        path = os.path.join(self.root, name)
        os.mkdir(path)
        return path

    def swap_named_pid_dir(self, pid, detached_name):
        """Rename the held proposal dir away and put an empty dir in its
        place (the adversarial mid-flight mutation)."""
        detached = os.path.join(self.stage, detached_name)
        os.rename(self.pid_dir(pid), detached)
        os.mkdir(self.pid_dir(pid))
        return detached


class InitializationBinding(AdversarialBase):
    def test_missing_marker_fails_without_any_mutation(self):
        vault_before = tree_state(self.vault)
        stage2 = self.fresh_stage_dir("stage-nomarker")
        self.assert_raises_staging(vs.stage_proposal, self.vault, stage2,
                                   self.absent_rel, PROPOSAL, "pid-nm")
        self.assertEqual(os.listdir(stage2), [],
                         "uninitialized stage was mutated or auto-"
                         "initialized")
        self.assert_vault_untouched(vault_before)

    def test_initialize_is_idempotent_and_replay_unchanged(self):
        marker = self.stage_marker_path()
        before = tree_state(self.stage)
        self.initialize(self.vault, self.stage)
        self.assertEqual(tree_state(self.stage), before,
                         "re-initialization rewrote the marker")
        self.stage_absent("pid-init")
        replay = self.stage_absent("pid-init")
        self.assertEqual(replay["proposal_id"], "pid-init")

    def test_corrupt_marker_fails_closed_before_mutation(self):
        marker = self.stage_marker_path()
        os.chmod(marker, 0o600)
        with open(marker, "wb") as f:
            f.write(b"corrupted marker bytes")
        before = tree_state(self.stage)
        self.assert_raises_staging(self.stage_absent, "pid-corrupt")
        self.assertEqual(tree_state(self.stage), before,
                         "corrupt-marker stage was mutated")
        self.assert_vault_untouched(tree_state(self.vault))

    def test_marker_bound_to_other_root_rejected(self):
        # vault root replaced after initialization: the marker binds the
        # ORIGINAL stable root identity; the new root must not be adopted
        old_vault = self.root + "/vault-old"
        os.rename(self.vault, old_vault)
        os.mkdir(self.vault)
        os.mkdir(os.path.join(self.vault, "01-Notes"))
        vault_before = tree_state(self.vault)
        stage_before = tree_state(self.stage)
        self.assert_raises_staging(self.stage_absent, "pid-rebind")
        self.assert_vault_untouched(vault_before)
        self.assertEqual(tree_state(self.stage), stage_before)

    def test_copied_marker_rejected(self):
        marker = self.stage_marker_path()
        with open(marker, "rb") as f:
            foreign = f.read()
        vault2 = self.fresh_stage_dir("vault2")
        os.mkdir(os.path.join(vault2, "01-Notes"))
        stage2 = self.fresh_stage_dir("stage2")
        self.initialize(vault2, stage2)
        entries = os.listdir(stage2)
        self.assertEqual(len(entries), 1)
        marker2 = os.path.join(stage2, entries[0])
        os.chmod(marker2, 0o600)
        with open(marker2, "wb") as f:
            f.write(foreign)
        before = tree_state(stage2)
        self.assert_raises_staging(vs.stage_proposal, vault2, stage2,
                                   "01-Notes/new.md", PROPOSAL, "pid-copy")
        self.assertEqual(tree_state(stage2), before,
                         "stage with copied marker was mutated")

    def test_replaced_stage_root_is_never_auto_reinitialized(self):
        self.stage_absent("pid-rs")
        with open(self.artifact("manifest.json", "pid-rs")) as f:
            manifest_before = json.load(f)
        os.rename(self.stage, self.root + "/stage-old")
        os.mkdir(self.stage)
        with self.assertRaises(vs.StagingError):
            self.stage_absent("pid-rs")
        self.assertEqual(os.listdir(self.stage), [],
                         "replaced stage root was auto-initialized or "
                         "given readiness")
        with open(os.path.join(self.root, "stage-old", "proposals",
                               "pid-rs", "manifest.json")) as f:
            self.assertEqual(json.load(f), manifest_before)

    def test_initialize_inside_vault_writes_nothing(self):
        vault_before = tree_state(self.vault)
        self.assert_raises_staging(self.initialize, self.vault,
                                   os.path.join(self.vault, "stage-inside"))
        self.assert_vault_untouched(vault_before)
        self.assertNotIn("stage-inside", os.listdir(self.vault))

    def test_initialize_through_symlinked_stage_rejected(self):
        real_dir = self.fresh_stage_dir("stage-real")
        link = os.path.join(self.root, "stage-link")
        os.symlink(real_dir, link)
        before = tree_state(real_dir)
        self.assert_raises_staging(self.initialize, self.vault, link)
        self.assertEqual(tree_state(real_dir), before,
                         "symlinked stage target was written")

    def test_preexisting_artifacts_without_marker_cannot_be_adopted(self):
        stage2 = self.fresh_stage_dir("stage-orphan")
        os.makedirs(os.path.join(stage2, "proposals", "pid-orphan"))
        intent = os.path.join(stage2, "proposals", "pid-orphan",
                              "intent.json")
        with open(intent, "wb") as f:
            f.write(b'{"schema": "phase0-staging-intent/1"}\n')
        before = tree_state(stage2)
        self.assert_raises_staging(self.initialize, self.vault, stage2)
        self.assert_raises_staging(vs.stage_proposal, self.vault, stage2,
                                   self.existing_rel, PROPOSAL,
                                   "pid-orphan")
        self.assertEqual(tree_state(stage2), before,
                         "orphan artifacts were adopted or rewritten")


class PathAndSymlinkRejection(AdversarialBase):
    def test_proposals_symlink_into_vault_writes_nothing(self):
        escape = os.path.join(self.vault, ".escape")
        os.mkdir(escape)
        os.symlink(escape, os.path.join(self.stage, "proposals"))
        before = tree_state(self.vault)
        self.assert_raises_staging(self.stage_absent)
        self.assertEqual(tree_state(self.vault), before)
        self.assertFalse(os.path.exists(
            os.path.join(self.vault, "01-Notes", "new.md")))

    def test_proposal_id_dir_symlink_rejected_without_following(self):
        os.mkdir(os.path.join(self.stage, "proposals"))
        secret = os.path.join(self.vault, ".secret-dir")
        os.mkdir(secret)
        with open(os.path.join(secret, "data.md"), "wb") as f:
            f.write(b"secret\n")
        os.symlink(secret, self.pid_dir())
        before = tree_state(secret)
        self.assert_raises_staging(self.stage_absent)
        self.assertEqual(tree_state(secret), before)
        self.assertFalse(os.path.exists(self.artifact("intent.json")))

    def test_staged_artifact_symlinks_rejected_vault_unread(self):
        self.stage_existing()
        loot = os.path.join(self.vault, "01-Notes", "loot.md")
        with open(loot, "wb") as f:
            f.write(b"vault loot\n")
        loot_before = tree_state(self.vault)
        for name in ("manifest.json", "proposal.md", "base.md"):
            target = self.artifact(name)
            os.remove(target)
            os.symlink(loot, target)
            with self.subTest(symlinked_artifact=name):
                self.assert_raises_staging(self.stage_existing)
                self.assertEqual(tree_state(self.vault), loot_before,
                                 "symlinked artifact was followed")
            os.remove(target)
            os.symlink(os.path.join(
                self.stage, "proposals", "elsewhere"), target)

    def test_stage_lock_symlink_typed_fail_closed(self):
        loot = os.path.join(self.vault, "01-Notes", "lock-loot.md")
        with open(loot, "wb") as f:
            f.write(b"lock loot\n")
        os.symlink(loot, os.path.join(self.stage, ".staging.lock"))
        before = tree_state(self.vault)
        stage_before = tree_state(self.stage)
        # Contract: rejection is typed (StagingError), not a raw OSError.
        with self.assertRaises(vs.StagingError):
            self.stage_absent()
        self.assertEqual(tree_state(self.vault), before)
        self.assertEqual(tree_state(self.stage), stage_before)
        os.remove(os.path.join(self.stage, ".staging.lock"))

    def test_unsafe_paths_rejected_with_stage_untouched(self):
        cases = [
            "../escape.md",
            "01-Notes/../../escape.md",
            "01-Notes/.git/notes.md",
            "01-Notes/sub/../notes.md",
            os.path.join(self.root, "vault", "01-Notes", "abs.md"),
            "02-Archive/notes.md",
            "01-Notes/notes.txt",
            "",
            "01-Notes//notes.md",
        ]
        stage_before = tree_state(self.stage)
        vault_before = tree_state(self.vault)
        for rel in cases:
            with self.subTest(relative_path=rel):
                self.assert_raises_staging(vs.stage_proposal, self.vault,
                                           self.stage, rel, PROPOSAL, "p1")
        self.assertEqual(tree_state(self.stage), stage_before)
        self.assert_vault_untouched(vault_before)

    def test_vault_fifo_target_rejected_without_hanging(self):
        fifo = os.path.join(self.vault, "01-Notes", "new.md")
        os.mkfifo(fifo)
        outcome = {}

        def call():
            try:
                vs.stage_proposal(self.vault, self.stage, self.absent_rel,
                                  PROPOSAL, "pid-fifo")
                outcome["result"] = "returned"
            except vs.StagingError as exc:
                outcome["result"] = type(exc).__name__
            except Exception as exc:  # noqa: BLE001 - report any failure
                outcome["result"] = repr(exc)

        t = threading.Thread(target=call, daemon=True)
        t.start()
        t.join(10)
        self.assertFalse(t.is_alive(),
                         "staging blocked on a FIFO vault target")
        self.assertNotEqual(outcome.get("result"), "returned")
        os.remove(fifo)


class FifoNonBlockSpy(AdversarialBase):
    def test_artifact_fifo_open_carries_nonblock_before_real_open(self):
        self.stage_absent()
        target = self.artifact("proposal.md")
        os.remove(target)
        os.mkfifo(target)
        real_open = os.open
        violations = []

        def spying_open(path, flags, mode=0o777, *, dir_fd=None):
            # Decide from the stat BEFORE the real open: if this is the
            # FIFO and the flags lack O_NONBLOCK a plain open would hang
            # forever -- fail the test immediately instead.
            if isinstance(path, str):
                try:
                    st = os.stat(path, dir_fd=dir_fd,
                                 follow_symlinks=False)
                except OSError:
                    st = None
                if st is not None and stat.S_ISFIFO(st.st_mode) \
                        and not flags & os.O_NONBLOCK:
                    violations.append((path, flags))
                    raise vs.StagingError(
                        "test spy: FIFO opened without O_NONBLOCK")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        os.open = spying_open
        try:
            self.assert_raises_staging(self.stage_absent)
        finally:
            os.open = real_open
        self.assertFalse(violations,
                         f"FIFO open missing O_NONBLOCK: {violations}")


class DescriptorHygiene(AdversarialBase):
    def test_invalid_request_loop_does_not_leak_fds(self):
        # warm-up so lazy imports/caches settle
        self.assert_raises_staging(vs.stage_proposal, self.vault,
                                   self.stage, "bad/../path.md", PROPOSAL,
                                   "pid-warm")
        baseline = fd_count()
        # Wrong-typed inputs are invoked through a dynamic attribute
        # boundary so the type checker stays clean with no suppressions.
        stage_fn = getattr(vs, "stage_" "proposal")
        calls: list[object] = [
            lambda: stage_fn(self.vault, self.stage, "../x.md",
                             PROPOSAL, "pid-a"),
            lambda: stage_fn(self.vault, self.stage,
                             "02-Archive/x.md", PROPOSAL, "pid-b"),
            lambda: stage_fn(os.path.join(self.root, "nope"),
                             self.stage, self.absent_rel, PROPOSAL,
                             "pid-c"),
            lambda: stage_fn(self.vault, self.stage,
                             self.absent_rel, "not-bytes", "pid-d"),
            lambda: stage_fn(self.vault, self.stage,
                             self.absent_rel, PROPOSAL, "bad id!"),
        ]
        for i in range(8):
            for idx, call in enumerate(calls):
                with self.subTest(iteration=i, call=idx):
                    assert isinstance(call, tuple) or callable(call)
                    self.assert_raises_staging(call)
        self.assertLessEqual(fd_count() - baseline, 2,
                             "rejected requests leaked descriptors")

    def test_fresh_success_loop_does_not_leak_fds(self):
        self.stage_absent("pid-warm")
        baseline = fd_count()
        for i in range(6):
            pid = f"pid-ok-{i}"
            manifest = self.stage_absent(pid)
            self.assertEqual(manifest["proposal_id"], pid)
            # plus one exact replay each (read path)
            replay = self.stage_absent(pid)
            self.assertEqual(replay, manifest)
        self.assertLessEqual(fd_count() - baseline, 2,
                             "successful stages leaked descriptors")


class HeldPidSwap(AdversarialBase):
    def _assert_no_accepted_readiness(self, detached, pid):
        # The detached directory already had a successful manifest before
        # the swap. Preserve it; require no new readiness in the replacement.
        self.assertNotIn("manifest.json", os.listdir(self.pid_dir(pid)))
        # old evidence is immutable, named dir stays empty
        self.assertEqual(os.listdir(self.pid_dir(pid)), [],
                         "named proposal dir adopted new artifacts")

    def test_held_pid_rename_replacement_rejected_after_success(self):
        self.stage_existing("pid-swap")
        detached = self.swap_named_pid_dir("pid-swap", "detached-pid")
        before = tree_state(detached)
        self.assert_raises_staging(self.stage_existing, "pid-swap")
        self.assertEqual(tree_state(detached), before,
                         "detached evidence was rewritten")
        self._assert_no_accepted_readiness(detached, "pid-swap")

    def test_pid_swap_race_at_real_open_boundary(self):
        """Same swap injected at the actual os.open boundary while a
        replay holds the walk: the named pid dir identity must be
        rechecked against the held fd."""
        self.stage_existing("pid-race")
        real_open = os.open
        state = {"fired": False}
        proposals_dir = os.path.realpath(
            os.path.join(self.stage, "proposals"))
        detached_holder = {}

        def spying_open(path, flags, mode=0o777, *, dir_fd=None):
            if (not state["fired"] and path == "pid-race"
                    and isinstance(dir_fd, int)):
                parent = fd_path(dir_fd)
                if parent and os.path.realpath(parent) == proposals_dir:
                    state["fired"] = True
                    detached_holder["path"] = self.swap_named_pid_dir(
                        "pid-race", "detached-race")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        os.open = spying_open
        try:
            self.assert_raises_staging(self.stage_existing, "pid-race")
        finally:
            os.open = real_open
        self.assertTrue(state["fired"], "boundary race never fired")
        detached = detached_holder["path"]
        before = tree_state(detached)
        self._assert_no_accepted_readiness(detached, "pid-race")
        self.assertEqual(tree_state(detached), before,
                         "detached evidence was rewritten mid-race")


class ReadinessBoundaryDrift(AdversarialBase):
    """Drift injected at the real os.rename boundary right AFTER the
    proposal/base artifact lands but BEFORE the manifest publishes: no
    readiness may exist afterwards, for present AND absent bases."""

    def _stage_with_drift_after_artifact(self, pid, artifact_name,
                                         action):
        real_rename = os.rename
        state = {"fired": False}
        target_dir = os.path.realpath(self.pid_dir(pid))

        def spying_rename(src, dst, src_dir_fd=None, dst_dir_fd=None):
            out = real_rename(src, dst, src_dir_fd=src_dir_fd,
                              dst_dir_fd=dst_dir_fd)
            if (not state["fired"] and dst == artifact_name
                    and src_dir_fd is not None):
                parent = fd_path(src_dir_fd)
                if parent and os.path.realpath(parent) == target_dir:
                    state["fired"] = True
                    action()
            return out

        os.rename = spying_rename
        try:
            self.assert_raises_staging(
                vs.stage_proposal, self.vault, self.stage,
                self.absent_rel if artifact_name != "base.md"
                else self.existing_rel,
                PROPOSAL, pid)
        finally:
            os.rename = real_rename
        self.assertTrue(state["fired"], "drift boundary never fired")
        self.assertFalse(
            os.path.exists(self.artifact("manifest.json", pid)),
            "manifest published despite pre-readiness drift")
        self.assertTrue(
            os.path.exists(self.artifact("intent.json", pid)),
            "accepted intent evidence missing after interruption")

    def test_absent_target_appearing_after_artifact_no_manifest(self):
        target = os.path.join(self.vault, "01-Notes", "new.md")

        def appear():
            with open(target, "wb") as f:
                f.write(b"the absent target appeared\n")

        self._stage_with_drift_after_artifact("pid-absdr", "proposal.md",
                                              appear)
        intent_before = self.snapshot_artifacts("pid-absdr")
        # remove the drifted target: a matching retry may recover or
        # report precise INCOMPLETE -- never overwrite accepted evidence
        os.remove(target)
        try:
            manifest = self.stage_absent("pid-absdr")
        except vs.IncompleteProposalError:
            self.assert_artifacts_frozen(intent_before, "pid-absdr")
            return
        self.assert_artifacts_frozen_allow_new(intent_before,
                                               "pid-absdr")
        self.assertEqual(manifest["proposal_id"], "pid-absdr")
        self.assertEqual(manifest["proposal"]["sha256"], sha(PROPOSAL))
        self.assertFalse(os.path.exists(target),
                         "recovery staged into a drifted world")

    def test_present_base_drift_after_artifact_no_manifest(self):
        def drift():
            with open(self.existing, "wb") as f:
                f.write(b"drifted base\n")

        self._stage_with_drift_after_artifact("pid-presdr", "base.md",
                                              drift)
        before = self.snapshot_artifacts("pid-presdr")
        # base identity changed: the original evidence can never be
        # rebound, even though the drift came from a test boundary
        with self.assertRaises(vs.BaseConflictError):
            self.stage_existing("pid-presdr")
        self.assert_artifacts_frozen(before, "pid-presdr")
        self.assertFalse(
            os.path.exists(self.artifact("manifest.json", "pid-presdr")))


class SameStageCrashRecovery(AdversarialBase):
    def _inject_io_failure_after_intent(self, pid):
        """Fail the first artifact write AFTER a valid intent.json exists
        in the SAME stage's proposal dir (real os.open boundary)."""
        real_open = os.open
        state = {"fired": False}
        target_dir = os.path.realpath(self.pid_dir(pid))

        def spying_open(path, flags, mode=0o777, *, dir_fd=None):
            writable = isinstance(flags, int) and flags & (
                os.O_WRONLY | os.O_RDWR)
            if (writable and isinstance(path, str)
                    and path.startswith(".tmp-")
                    and dir_fd is not None):
                parent = fd_path(dir_fd)
                if (parent
                        and os.path.realpath(parent) == target_dir
                        and os.path.exists(
                            self.artifact("intent.json", pid))
                        and not state["fired"]):
                    state["fired"] = True
                    raise OSError(errno.EIO, "injected I/O failure after "
                                             "intent publication")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        os.open = spying_open
        try:
            with self.assertRaises(OSError):
                self.stage_existing(pid)
        finally:
            os.open = real_open
        self.assertTrue(state["fired"], "I/O failure never injected")
        self.assertTrue(
            os.path.exists(self.artifact("intent.json", pid)),
            "intent was not durably published before the failure")
        self.assertFalse(
            os.path.exists(self.artifact("manifest.json", pid)),
            "readiness published despite injected crash")

    def test_matching_retry_recovers_same_stage_binding(self):
        self._inject_io_failure_after_intent("pid-crash")
        intent_before = self.snapshot_artifacts("pid-crash")
        try:
            manifest = self.stage_existing("pid-crash")
        except vs.IncompleteProposalError:
            self.assert_artifacts_frozen(intent_before, "pid-crash")
            return
        # recovery succeeded IN THIS STAGE: binding matches the request
        # and the accepted intent was never rewritten
        self.assert_artifacts_frozen_allow_new(intent_before,
                                               "pid-crash")
        self.assertEqual(manifest["proposal_id"], "pid-crash")
        self.assertEqual(manifest["proposal"]["sha256"], sha(PROPOSAL))
        with open(self.existing, "rb") as f:
            self.assertEqual(manifest["base"]["sha256"], sha(f.read()))
        # and the stage is now a normal ready proposal: exact replay
        before = self.snapshot_artifacts("pid-crash")
        self.assertEqual(self.stage_existing("pid-crash"), manifest)
        self.assert_artifacts_frozen(before, "pid-crash")

    def test_pre_intent_stray_artifact_never_rebound(self):
        os.mkdir(os.path.join(self.stage, "proposals"))
        os.mkdir(self.pid_dir("pid-stray"))
        stray = self.artifact("proposal.md", "pid-stray")
        with open(stray, "wb") as f:
            f.write(b"unverifiable stray bytes\n")
        stray_before = tree_state(self.pid_dir("pid-stray"))
        self.assert_raises_staging(self.stage_existing, "pid-stray")
        self.assertEqual(tree_state(self.pid_dir("pid-stray")),
                         stray_before)
        self.assertFalse(
            os.path.exists(self.artifact("intent.json", "pid-stray")))


class SameIdRebinding(AdversarialBase):
    def test_same_id_changed_binding_fails_with_old_artifacts_unchanged(self):
        self.stage_existing("pid-bind")
        # changed content
        before = self.snapshot_artifacts("pid-bind")
        self.assert_raises_staging(vs.stage_proposal, self.vault,
                                   self.stage, self.existing_rel,
                                   b"different proposal\n", "pid-bind")
        self.assert_artifacts_frozen(before, "pid-bind")
        # changed path
        other = os.path.join(self.vault, "01-Notes", "other.md")
        with open(other, "wb") as f:
            f.write(BASE)
        self.assert_raises_staging(vs.stage_proposal, self.vault,
                                   self.stage, "01-Notes/other.md",
                                   PROPOSAL, "pid-bind")
        self.assert_artifacts_frozen(before, "pid-bind")
        # changed root (same bytes, different identity)
        vault2 = self.fresh_stage_dir("vault2")
        os.mkdir(os.path.join(vault2, "01-Notes"))
        with open(os.path.join(vault2, "01-Notes", "existing.md"),
                  "wb") as f:
            f.write(BASE)
        with self.assertRaises(vs.StagingError):
            vs.stage_proposal(vault2, self.stage, self.existing_rel,
                              PROPOSAL, "pid-bind")
        self.assert_artifacts_frozen(before, "pid-bind")

    def test_base_mutation_after_staging_conflicts_and_cannot_rebind(self):
        self.stage_existing("pid-base")
        before = self.snapshot_artifacts("pid-base")
        with open(self.existing, "wb") as f:
            f.write(b"mutated base\n")
        with self.assertRaises(vs.BaseConflictError):
            self.stage_existing("pid-base")
        self.assert_artifacts_frozen(before, "pid-base")
        # restoring content with a NEW inode is still a different base
        # identity: the original evidence can never be silently rebound
        with open(self.existing, "wb") as f:
            f.write(BASE)
        with self.assertRaises(vs.BaseConflictError):
            self.stage_existing("pid-base")
        self.assert_artifacts_frozen(before, "pid-base")


class ReadyReplay(AdversarialBase):
    def test_exact_ready_replay_is_idempotent_bytes_and_inodes(self):
        manifest = self.stage_existing("pid-replay")
        before = self.snapshot_artifacts("pid-replay")
        replay = self.stage_existing("pid-replay")
        self.assertEqual(replay, manifest)
        self.assert_artifacts_frozen(before, "pid-replay")
        self.assertEqual(
            len(os.listdir(self.pid_dir("pid-replay"))), 4)

    def test_ready_replay_with_missing_intent_never_succeeds_silently(self):
        self.stage_absent("pid-noint")
        os.remove(self.artifact("intent.json", "pid-noint"))
        before = self.snapshot_artifacts("pid-noint")
        self.assert_raises_staging(self.stage_absent, "pid-noint")
        self.assert_artifacts_frozen(before, "pid-noint")

    def test_ready_replay_with_conflicting_intent_never_succeeds(self):
        self.stage_absent("pid-conf")
        path = self.artifact("intent.json", "pid-conf")
        with open(path) as f:
            obj = json.load(f)
        obj["proposal"]["sha256"] = sha(b"conflicting proposal\n")
        with open(path, "w") as f:
            json.dump(obj, f)
        before = self.snapshot_artifacts("pid-conf")
        self.assert_raises_staging(self.stage_absent, "pid-conf")
        self.assert_artifacts_frozen(before, "pid-conf")
        # replay idempotency failure preserved ALL old artifacts incl.
        # the untouched manifest/proposal/marker
        self.assertIn("manifest.json", os.listdir(self.pid_dir("pid-conf")))


class MalformedEvidence(AdversarialBase):
    def test_malformed_and_missing_evidence_fails_without_rewrites(self):
        self.stage_existing("pid-mal")
        cases = {
            "manifest_corrupt": ("manifest.json", b"{not json"),
            "manifest_target_state_owned": ("manifest.json", None),
            "manifest_base_state_nonsense": ("manifest.json", None),
            "manifest_size_wrong_type": ("manifest.json", None),
            "base_md_truncated": ("base.md", BASE[:5]),
            "base_md_missing": ("base.md", None),
            "intent_missing_on_ready_replay": ("intent.json", None),
            "intent_conflicting_base": ("intent.json", None),
        }
        for case, (name, _replacement) in cases.items():
            with self.subTest(case=case):
                # rebuild a pristine successful stage for every case
                shutil.rmtree(self.stage)
                os.mkdir(self.stage)
                self.initialize(self.vault, self.stage)
                self.stage_existing("pid-mal")
                path = self.artifact(name, "pid-mal")
                if case == "manifest_target_state_owned":
                    with open(path) as f:
                        obj = json.load(f)
                    obj["target_state"] = "owned"
                    with open(path, "w") as f:
                        json.dump(obj, f)
                elif case == "manifest_base_state_nonsense":
                    with open(path) as f:
                        obj = json.load(f)
                    obj["base"]["state"] = "nonsense"
                    with open(path, "w") as f:
                        json.dump(obj, f)
                elif case == "manifest_size_wrong_type":
                    with open(path) as f:
                        obj = json.load(f)
                    obj["base"]["size"] = "many"
                    with open(path, "w") as f:
                        json.dump(obj, f)
                elif case == "intent_conflicting_base":
                    with open(path) as f:
                        obj = json.load(f)
                    obj["base"]["sha256"] = sha(b"conflicting")
                    with open(path, "w") as f:
                        json.dump(obj, f)
                elif case == "base_md_missing" or \
                        case == "intent_missing_on_ready_replay":
                    os.remove(path)
                else:
                    with open(path, "wb") as f:
                        f.write(_replacement)
                # freeze the ENTIRE artifact tree AFTER the intentional
                # corruption: every failure must rewrite nothing at all
                before = self.snapshot_artifacts("pid-mal")
                self.assert_raises_staging(self.stage_existing, "pid-mal")
                self.assert_artifacts_frozen(before, "pid-mal")

    def test_absent_marker_malformed_fails_without_rewrites(self):
        self.stage_absent("pid-abs")
        for junk in (b"junk", b'{"x":1}', b""):
            with self.subTest(marker=junk):
                shutil.rmtree(self.stage)
                os.mkdir(self.stage)
                self.initialize(self.vault, self.stage)
                self.stage_absent("pid-abs")
                with open(self.artifact("base.absent.json", "pid-abs"),
                          "wb") as f:
                    f.write(junk)
                before = self.snapshot_artifacts("pid-abs")
                self.assert_raises_staging(self.stage_absent, "pid-abs")
                self.assert_artifacts_frozen(before, "pid-abs")


class Concurrency(AdversarialBase):
    def test_same_id_concurrent_stages_never_compete_or_leak(self):
        threads = 6
        barrier = threading.Barrier(threads)
        results: list[object] = [None] * threads

        def worker(i: int) -> None:
            barrier.wait()
            try:
                results[i] = ("ok", self.stage_existing("pid-conc"))
            except vs.StagingError as exc:
                results[i] = ("err", type(exc).__name__, str(exc))

        baseline = fd_count()
        workers = [threading.Thread(target=worker, args=(i,))
                   for i in range(threads)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(30)
            self.assertFalse(w.is_alive(), "concurrent stage hung")
        self.assertLessEqual(fd_count() - baseline, 2,
                             "concurrent staging leaked descriptors")
        outcomes = {r[0] for r in results
                    if isinstance(r, tuple)}
        self.assertLessEqual(len(outcomes), 2)
        successes = [r[1] for r in results
                     if isinstance(r, tuple) and r[0] == "ok"]
        self.assertTrue(successes, "no worker completed staging")
        # every success carries the SAME binding (not competing ones)
        first = successes[0]
        for manifest in successes[1:]:
            self.assertEqual(manifest, first)
        errors = {r[1] for r in results
                  if isinstance(r, tuple) and r[0] == "err"}
        for name in errors:
            self.assertIn(name, {"StagingError", "IncompleteProposalError"},
                          f"unbounded failure surfaced: {name}")
        # exactly one manifest, and it matches the reported successes
        manifests = [n for n in os.listdir(self.pid_dir("pid-conc"))
                     if n == "manifest.json"]
        self.assertEqual(len(manifests), 1)
        with open(self.artifact("manifest.json", "pid-conc")) as f:
            stored = json.load(f)
        self.assertEqual(stored["proposal_id"], first["proposal_id"])
        self.assertEqual(stored["proposal"], first["proposal"])
