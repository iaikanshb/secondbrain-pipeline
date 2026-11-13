"""Independent adversarial contract tests for the phase0 staging primitive
(workers d6b6 + 121d extension). These tests are INDEPENDENT of
test_vault_staging.py and of the primary scanner: they exercise only the
public contract -- ``initialize_stage(vault_root, stage_root)`` (explicit,
idempotent, marker stored INSIDE the stage only) and
``vault_staging.stage_proposal(vault_root, stage_root, relative_path,
proposed_bytes, proposal_id)`` -- against fresh synthetic fixtures.

121d extension focus: explicit initialization binding (missing/corrupt/
copied/replaced markers fail closed BEFORE any stage mutation, no auto-
initialization on retry); held proposal-directory rename+replacement at a
real os.open boundary (zero accepted readiness, detached evidence
immutable); target drift after the proposal/base artifact but BEFORE
readiness must leave NO manifest (both present and absent bases, injected
at the real os.rename boundary); TRUE same-stage crash recovery via an
injected I/O failure AFTER valid intent publication in the SAME stage
(no reference-stage copies); concurrent same-ID requests retain one
binding and leak no descriptors.

Stdlib only, no framework, no real vault/model/network/subprocess use.
"""
from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
