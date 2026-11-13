"""Adversarial regressions for the prepare-only promotion backup.

Independent of the happy-path module: each case drives one concrete
boundary (descriptor, root, target, artifact, immutable intent, crash,
replay, concurrency) that the audit of docs/PHASE0_PROMOTION_PREFLIGHT.json
required.  Synthetic temporary roots only: no live or frozen vault, no
model/endpoint/Git call, no install and no promotion or rollback.

These assert OBSERVED behavior of the implementation; they are not a proof
of safety against a hostile same-UID actor.
"""
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import vault_staging as vs

TARGET_BYTES = b"# Note\n\nraw bytes stay raw\n"
PROPOSED_BYTES = b"---\ntitle: N\n---\n\nnew body\n"


class AdversarialPreparationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault = self.tree / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))
        self.target = self.vault / "01-Notes" / "N.md"
        self.target.write_bytes(TARGET_BYTES)
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/N.md",
                          PROPOSED_BYTES, "pid-1")
        # the preparation must never spawn a process
        self.spawn = Mock(side_effect=AssertionError("subprocess called"))
        patcher = patch.object(subprocess, "run", self.spawn)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _prep_dir(self, pid="pid-1"):
        return self.stage / "preparations" / pid

    # ---------- artifact / immutable-intent boundaries --------------------

    def test_orphan_backup_without_an_intent_is_refused(self):
        self._prep_dir().mkdir(parents=True)
        (self._prep_dir() / "backup.md").write_bytes(TARGET_BYTES)
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        # the evidence is retained, nothing published
        self.assertTrue((self._prep_dir() / "backup.md").exists())
        self.assertFalse((self._prep_dir() / "manifest.json").exists())

    def test_empty_existing_preparation_directory_is_refused(self):
        self._prep_dir().mkdir(parents=True)
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(list(self._prep_dir().iterdir()), [])

    def test_tampered_preparation_intent_is_refused(self):
        vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        intent_path = self._prep_dir() / "intent.json"
        stored = json.loads(intent_path.read_text())
        stored["base"]["sha256"] = "0" * 64
        intent_path.write_text(json.dumps(stored, indent=1) + "\n")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertTrue((self._prep_dir() / "manifest.json").exists())

    def test_tampered_published_manifest_is_refused_on_replay(self):
        vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        manifest_path = self._prep_dir() / "manifest.json"
        stored = json.loads(manifest_path.read_text())
        stored["backup"]["sha256"] = "1" * 64
        manifest_path.write_text(json.dumps(stored, indent=1) + "\n")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")

    def test_tampered_source_proposal_is_refused(self):
        pid_dir = self.stage / "proposals" / "pid-1"
        (pid_dir / "proposal.md").write_bytes(b"tampered\n")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.stage / "preparations").exists())

    def test_missing_source_manifest_is_refused(self):
        (self.stage / "proposals" / "pid-1" / "manifest.json").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.stage / "preparations").exists())

    # ---------- target boundaries ----------------------------------------

    def test_target_touched_without_content_change_is_a_conflict(self):
        # same bytes, new mtime: the recorded identity (mtime/ctime) differs
        self.target.write_bytes(TARGET_BYTES)
        with self.assertRaises(vs.BaseConflictError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.stage / "preparations").exists())

    def test_fifo_target_is_refused_without_reading_it(self):
        self.target.unlink()
        os.mkfifo(self.target)
        with self.assertRaises(vs.UnsafePathError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.stage / "preparations").exists())

    def test_symlinked_preparation_directory_is_refused(self):
        outside = self.tree / "outside-prep"
        outside.mkdir()
        (self.stage / "preparations").mkdir()
        (self.stage / "preparations" / "pid-1").symlink_to(outside)
        with self.assertRaises(vs.UnsafePathError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(list(outside.iterdir()), [])

    # ---------- root / marker boundaries ---------------------------------

    def test_replaced_stage_root_is_refused(self):
        self.stage.rename(self.tree / "stage-old")
        self.stage.mkdir()
        with self.assertRaises(vs.StagingError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")

    def test_replaced_vault_root_is_refused(self):
        self.vault.rename(self.tree / "vault-old")
        self.vault.mkdir()
        with self.assertRaises(vs.StagingError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")

    def test_symlinked_stage_lock_is_refused(self):
        lock = self.stage / ".staging.lock"
        lock.unlink(missing_ok=True)
        lock.symlink_to(self.tree / "elsewhere")
        with self.assertRaises(vs.UnsafePathError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")

    # ---------- crash / replay / concurrency ------------------------------

    def test_crash_before_the_intent_leaves_an_unverifiable_directory(self):
        real_write = vs._atomic_write_in
        state = {"failed": False}

        def failing_write(dir_fd, name, data):
            if name == "intent.json" and not state["failed"]:
                state["failed"] = True
                raise OSError("simulated interruption")
            return real_write(dir_fd, name, data)

        with patch.object(vs, "_atomic_write_in", failing_write):
            with self.assertRaises(OSError):
                vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        # the directory exists but carries no intent: unverifiable, and the
        # evidence is retained instead of being silently re-bound
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self._prep_dir() / "manifest.json").exists())

    def test_crash_after_the_backup_finishes_on_the_next_call(self):
        real_write = vs._atomic_write_in
        state = {"failed": False}

        def failing_write(dir_fd, name, data):
            if name == "manifest.json" and not state["failed"]:
                state["failed"] = True
                raise OSError("simulated interruption")
            return real_write(dir_fd, name, data)

        with patch.object(vs, "_atomic_write_in", failing_write):
            with self.assertRaises(OSError):
                vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertTrue((self._prep_dir() / "intent.json").exists())
        self.assertTrue((self._prep_dir() / "backup.md").exists())
        self.assertFalse((self._prep_dir() / "manifest.json").exists())

        manifest = vs.prepare_promotion(str(self.vault), str(self.stage),
                                        "pid-1")
        self.assertEqual(manifest["state"], "prepared-backup")
        self.assertEqual((self._prep_dir() / "backup.md").read_bytes(),
                         TARGET_BYTES)

    def test_replay_after_the_target_moved_is_a_conflict_not_a_replay(self):
        vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.target.write_bytes(b"moved\n")
        with self.assertRaises(vs.BaseConflictError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")

    def test_concurrent_distinct_proposals_do_not_cross_contaminate(self):
        (self.vault / "01-Notes" / "M.md").write_bytes(b"# M\n")
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/M.md",
                          PROPOSED_BYTES, "pid-2")
        results = {}
        errors = []
        barrier = threading.Barrier(2)

        def worker(pid):
            barrier.wait()
            try:
                results[pid] = vs.prepare_promotion(str(self.vault),
                                                    str(self.stage), pid)
            except Exception as exc:  # pragma: no cover - failure detail
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(pid,))
                   for pid in ("pid-1", "pid-2")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(results["pid-1"]["relative_path"], "01-Notes/N.md")
        self.assertEqual(results["pid-2"]["relative_path"], "01-Notes/M.md")
        self.assertEqual((self._prep_dir("pid-1") / "backup.md").read_bytes(),
                         TARGET_BYTES)
        self.assertEqual((self._prep_dir("pid-2") / "backup.md").read_bytes(),
                         b"# M\n")

    def test_no_process_is_spawned_and_the_target_is_never_written(self):
        stat_before = self.target.stat()
        vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertIsNone(self.spawn.call_args)
        self.assertEqual(self.target.read_bytes(), TARGET_BYTES)
        self.assertEqual(self.target.stat().st_mtime_ns,
                         stat_before.st_mtime_ns)


    # ---------- published evidence is never repaired ----------------------

    def test_missing_published_backup_fails_closed_without_repair(self):
        vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        prep = self._prep_dir()
        manifest_before = (prep / "manifest.json").read_bytes()
        (prep / "backup.md").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        # the missing artifact is NOT recreated and the published evidence
        # is retained as it was
        self.assertFalse((prep / "backup.md").exists())
        self.assertEqual((prep / "manifest.json").read_bytes(),
                         manifest_before)

    def test_missing_published_absence_marker_fails_closed(self):
        self.target.unlink()
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/N.md",
                          PROPOSED_BYTES, "pid-3")
        vs.prepare_promotion(str(self.vault), str(self.stage), "pid-3")
        prep = self._prep_dir("pid-3")
        (prep / "backup.absent.json").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-3")
        self.assertFalse((prep / "backup.absent.json").exists())

    def test_corrupted_source_after_the_backup_blocks_publication(self):
        real_write = vs._atomic_write_in
        state = {"failed": False}

        def failing_write(dir_fd, name, data):
            if name == "manifest.json" and not state["failed"]:
                state["failed"] = True
                raise OSError("simulated interruption")
            return real_write(dir_fd, name, data)

        with patch.object(vs, "_atomic_write_in", failing_write):
            with self.assertRaises(OSError):
                vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        prep = self._prep_dir()
        self.assertTrue((prep / "backup.md").exists())
        self.assertFalse((prep / "manifest.json").exists())

        # the source proposal is corrupted after the backup was taken: the
        # readiness must fail closed instead of publishing
        (self.stage / "proposals" / "pid-1" / "proposal.md").write_bytes(
            b"corrupted\n")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((prep / "manifest.json").exists())

    def test_replaced_preparations_parent_is_refused_before_publication(self):
        real_write = vs._atomic_write_in
        state = {"swapped": False}

        def swapping_write(dir_fd, name, data):
            result = real_write(dir_fd, name, data)
            if name == "intent.json" and not state["swapped"]:
                state["swapped"] = True
                moved = self.stage / "preparations-moved"
                os.rename(self.stage / "preparations", moved)
                (self.stage / "preparations").mkdir()
            return result

        with patch.object(vs, "_atomic_write_in", swapping_write):
            with self.assertRaises(vs.StagingError):
                vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        # nothing was published in the replaced directory
        self.assertFalse(
            (self.stage / "preparations" / "pid-1" / "manifest.json").exists())

    def test_failing_calls_on_an_empty_preparation_leak_no_descriptors(self):
        self._prep_dir().mkdir(parents=True)
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            with self.assertRaises(vs.IncompleteProposalError):
                vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertLessEqual(len(os.listdir("/proc/self/fd")) - before, 1)


if __name__ == "__main__":
    unittest.main()
