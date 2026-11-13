"""Offline tests for the fixture-only rollback of a published NEW output.

Synthetic temporary roots only: no live or frozen vault, no model/endpoint
call, no Git, no legacy writer, no ownership scan, no install and no
default route.  The rollback is reversible: the published output is
CAPTURED (moved, retained) outside the vault, never deleted.
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import vault_staging as vs

PROPOSED = b"---\ntitle: N\ntype: note\n---\n\npublished body\n"
TARGET_REL = "01-Notes/N.md"


class RollbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault = self.tree / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))
        self.target = self.vault / TARGET_REL

    def _publish(self, pid="pid-1"):
        vs.stage_proposal(str(self.vault), str(self.stage), TARGET_REL,
                          PROPOSED, pid)
        vs.prepare_promotion(str(self.vault), str(self.stage), pid)
        return vs.publish_new(str(self.vault), str(self.stage), pid)

    def _snapshot(self, root: Path):
        out = {}
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.name != ".staging.lock":
                stat = path.stat()
                out[str(path.relative_to(root))] = (path.read_bytes(),
                                                    stat.st_mtime_ns)
        return out

    # ---------- the rollback itself ---------------------------------------

    def test_captures_the_published_output_and_keeps_the_bytes(self):
        self._publish()
        source_before = self._snapshot(self.stage / "proposals")
        prep_before = self._snapshot(self.stage / "preparations")
        pub_before = self._snapshot(self.stage / "publications")

        receipt = vs.rollback_new(str(self.vault), str(self.stage), "pid-1")

        self.assertEqual(receipt["state"], "rolled-back")
        self.assertEqual(receipt["relative_path"], TARGET_REL)
        self.assertEqual(receipt["base"], {"state": "absent"})
        self.assertEqual(receipt["capture"]["sha256"], vs._sha(PROPOSED))
        self.assertEqual(receipt["capture"]["size"], len(PROPOSED))
        self.assertIn("no ownership granted", receipt["note"])

        # the original path is gone and the bytes are RETAINED outside
        self.assertFalse(self.target.exists())
        captured = self.stage / "rollbacks" / "pid-1" / "captured.md"
        self.assertEqual(captured.read_bytes(), PROPOSED)
        # the immutable records are unchanged
        self.assertEqual(self._snapshot(self.stage / "proposals"),
                         source_before)
        self.assertEqual(self._snapshot(self.stage / "preparations"),
                         prep_before)
        self.assertEqual(self._snapshot(self.stage / "publications"),
                         pub_before)

    def test_replay_makes_no_move_and_no_rewrite(self):
        self._publish()
        first = vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        rb = self.stage / "rollbacks" / "pid-1"
        before = self._snapshot(rb)
        with patch.object(vs, "_rename_noreplace",
                          Mock(side_effect=AssertionError("second move"))):
            second = vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(first, second)
        self.assertEqual(self._snapshot(rb), before)

    # ---------- crash and replay ------------------------------------------

    def test_crash_before_the_capture_finishes_on_the_next_call(self):
        self._publish()
        with patch.object(vs, "_rename_noreplace",
                          Mock(side_effect=OSError(18, "simulated crash"))):
            with self.assertRaises(vs.StagingError):
                vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        rb = self.stage / "rollbacks" / "pid-1"
        self.assertTrue((rb / "intent.json").exists())
        self.assertFalse((rb / "captured.md").exists())
        self.assertTrue(self.target.exists())

        receipt = vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(receipt["state"], "rolled-back")
        self.assertFalse(self.target.exists())
        self.assertEqual((rb / "captured.md").read_bytes(), PROPOSED)

    def test_crash_after_the_capture_finishes_without_a_second_capture(self):
        self._publish()
        real_rename = vs._rename_noreplace

        def crash_after(old_dirfd, old_name, new_dirfd, new_name):
            real_rename(old_dirfd, old_name, new_dirfd, new_name)
            raise OSError(18, "simulated crash after the capture")

        with patch.object(vs, "_rename_noreplace", crash_after):
            with self.assertRaises(vs.StagingError):
                vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        rb = self.stage / "rollbacks" / "pid-1"
        self.assertTrue((rb / "captured.md").exists())
        self.assertFalse((rb / "manifest.json").exists())
        self.assertFalse(self.target.exists())

        with patch.object(vs, "_rename_noreplace",
                          Mock(side_effect=AssertionError("second move"))):
            receipt = vs.rollback_new(str(self.vault), str(self.stage),
                                      "pid-1")
        self.assertEqual(receipt["state"], "rolled-back")
        self.assertEqual((rb / "captured.md").read_bytes(), PROPOSED)

    # ---------- refusal boundaries ----------------------------------------

    def test_edited_target_is_refused_and_preserved(self):
        self._publish()
        self.target.write_bytes(b"user edit\\n")
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(self.target.read_bytes(), b"user edit\\n")
        self.assertFalse(
            (self.stage / "rollbacks" / "pid-1" / "captured.md").exists())

    def test_same_content_at_a_different_inode_is_refused(self):
        self._publish()
        self.target.unlink()
        self.target.write_bytes(PROPOSED)
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(self.target.read_bytes(), PROPOSED)

    def test_late_replacement_at_the_rename_boundary_is_never_lost(self):
        self._publish()
        real_rename = vs._rename_noreplace

        def swapping_rename(old_dirfd, old_name, new_dirfd, new_name):
            # a user file replaces the target at the exact rename boundary
            os.unlink(old_name, dir_fd=old_dirfd)
            fd = os.open(old_name, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                         0o600, dir_fd=old_dirfd)
            try:
                os.write(fd, PROPOSED)
            finally:
                os.close(fd)
            return real_rename(old_dirfd, old_name, new_dirfd, new_name)

        with patch.object(vs, "_rename_noreplace", swapping_rename):
            with self.assertRaises(vs.StagingError):
                vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        # the file is preserved (restored to the original path) and never
        # silently certified as a successful rollback
        self.assertTrue(self.target.exists())
        self.assertEqual(self.target.read_bytes(), PROPOSED)
        self.assertFalse(
            (self.stage / "rollbacks" / "pid-1" / "manifest.json").exists())

    def test_occupied_capture_is_never_overwritten(self):
        self._publish()
        rb = self.stage / "rollbacks" / "pid-1"
        rb.mkdir(parents=True)
        (rb / "captured.md").write_bytes(b"foreign capture\\n")
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual((rb / "captured.md").read_bytes(),
                         b"foreign capture\\n")
        self.assertTrue(self.target.exists())

    def test_missing_or_corrupt_records_refuse(self):
        self._publish()
        (self.stage / "proposals" / "pid-1" / "proposal.md").write_bytes(
            b"corrupt\\n")
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")

    def test_corrupt_publication_receipt_refuses(self):
        self._publish()
        (self.stage / "publications" / "pid-1"
         / "manifest.json").write_bytes(b"{corrupt")
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertTrue(self.target.exists())

    def test_corrupt_rollback_intent_refuses(self):
        self._publish()
        vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        path = self.stage / "rollbacks" / "pid-1" / "intent.json"
        doc = json.loads(path.read_text())
        doc["target"]["sha256"] = "0" * 64
        path.write_text(json.dumps(doc, indent=1) + "\\n")
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")

    def test_moved_stage_root_or_parent_refuses(self):
        self._publish()
        self.stage.rename(self.tree / "stage-old")
        self.stage.mkdir()
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")

    def test_descriptor_hygiene_across_repeated_rollbacks(self):
        self._publish()
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertLessEqual(len(os.listdir("/proc/self/fd")) - before, 1)


    # ---------- lock, durability and final-gate regressions ---------------

    def test_concurrent_rollbacks_do_not_move_twice(self):
        self._publish()
        results = []
        errors = []
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait()
            try:
                results.append(vs.rollback_new(str(self.vault), str(self.stage),
                                               "pid-1"))
            except Exception as exc:  # pragma: no cover - failure detail
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        capture = self.stage / "rollbacks" / "pid-1" / "captured.md"
        self.assertEqual(capture.read_bytes(), PROPOSED)
        self.assertFalse(self.target.exists())

    def test_capture_and_parent_directories_are_fsynced(self):
        self._publish()
        real_fsync = os.fsync
        synced = []

        def recording_fsync(fd):
            synced.append(fd)
            return real_fsync(fd)

        with patch.object(vs.os, "fsync", recording_fsync):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertGreaterEqual(len(synced), 2)

    def test_tampered_receipt_target_identity_refuses_before_the_capture(self):
        self._publish()
        receipt = self.stage / "publications" / "pid-1" / "manifest.json"
        doc = json.loads(receipt.read_text())
        doc["target"]["identity"][2] += 1
        receipt.write_text(json.dumps(doc))
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        self.assertTrue(self.target.exists())
        self.assertFalse(
            (self.stage / "rollbacks" / "pid-1" / "captured.md").exists())

    def test_completed_replay_uses_the_same_final_gates(self):
        self._publish()
        vs.rollback_new(str(self.vault), str(self.stage), "pid-1")
        # the stage root is replaced after the receipt: the replay must
        # refuse instead of returning a stale record
        self.stage.rename(self.tree / "stage-old")
        self.stage.mkdir()
        with self.assertRaises(vs.StagingError):
            vs.rollback_new(str(self.vault), str(self.stage), "pid-1")


if __name__ == "__main__":
    unittest.main()
