"""Offline tests for prepare-only promotion backups: readiness, immutability, failure paths."""

import json

import os

import tempfile

import threading

import unittest

from pathlib import Path

from unittest.mock import Mock, patch

import vault_staging as vs

import json

import os

import subprocess

import tempfile

import threading

import unittest

from pathlib import Path

from unittest.mock import Mock, patch

import vault_staging as vs

import os

import tempfile

import unittest

from unittest.mock import patch

from pathlib import Path

import vault_staging as vs


# ---- merged from test_vault_promotion_preparation.py ----
TARGET_BYTES = b"# Note\n\nraw bytes stay raw\n"


PROPOSED_BYTES = b"---\ntitle: N\n---\n\nnew body\n"


def _seed(stage: Path, vault: Path, pid: str = "pid-1",
          target: str = "01-Notes/N.md", existing: bool = True):
    """A fresh vault+stage pair with ONE already READY staged proposal."""
    if existing:
        path = vault / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(TARGET_BYTES)
    return vs.stage_proposal(str(vault), str(stage), target, PROPOSED_BYTES,
                             pid)


class PreparePromotionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault = self.tree / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))

        # hard deniers: the preparation must make NONE of these calls
        self.deniers = {}
        import gemini_client
        import vault
        import vault_ownership
        targets = [
            ("ownership scan", vault_ownership, "scan_vault"),
            ("legacy writer", vault, "write_note"),
            ("legacy moc writer", vault, "write_moc"),
            ("git", vault, "git_commit"),
            ("gemini text_call", gemini_client, "text_call"),
            ("gemini json_call", gemini_client, "json_call"),
        ]
        for name, module, attr in targets:
            mock_obj = Mock(side_effect=AssertionError(name + " called"))
            self.deniers[name] = mock_obj
            patcher = patch.object(module, attr, mock_obj)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _assert_deniers_untouched(self):
        for name, mock_obj in self.deniers.items():
            self.assertIsNone(mock_obj.call_args, name)

    def _snapshot_tree(self, root: Path):
        out = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                stat = path.stat()
                out[str(path.relative_to(root))] = (path.read_bytes(),
                                                    stat.st_mtime_ns)
        return out

    # ---------- the backup itself ----------------------------------------

    def test_present_target_backup_is_exact_and_mutates_nothing(self):
        _seed(self.stage, self.vault)
        target = self.vault / "01-Notes" / "N.md"
        target_stat = target.stat()
        staged_before = self._snapshot_tree(self.stage / "proposals")

        manifest = vs.prepare_promotion(str(self.vault), str(self.stage),
                                        "pid-1")

        self.assertEqual(manifest["state"], "prepared-backup")
        self.assertEqual(manifest["relative_path"], "01-Notes/N.md")
        self.assertEqual(manifest["proposal_id"], "pid-1")
        self.assertEqual(manifest["base"]["state"], "present")
        self.assertEqual(manifest["backup"]["state"], "present")
        self.assertEqual(manifest["backup"]["sha256"],
                         vs._sha(TARGET_BYTES))
        self.assertEqual(manifest["backup"]["size"], len(TARGET_BYTES))
        # the source proposal's intent/manifest identities are bound
        self.assertEqual(len(manifest["source"]["intent_sha256"]), 64)
        self.assertEqual(len(manifest["source"]["manifest_sha256"]), 64)
        # no ownership or promotion authority is granted
        self.assertNotIn("owned", manifest)
        self.assertNotIn("promoted", manifest)
        self.assertIn("no promotion", manifest["note"])

        # the exact raw bytes are captured, outside the vault
        backup = self.stage / "preparations" / "pid-1" / "backup.md"
        self.assertEqual(backup.read_bytes(), TARGET_BYTES)
        # the target is untouched: bytes and mtime unchanged
        self.assertEqual(target.read_bytes(), TARGET_BYTES)
        self.assertEqual(target.stat().st_mtime_ns, target_stat.st_mtime_ns)
        # the existing staging artifacts are untouched
        self.assertEqual(self._snapshot_tree(self.stage / "proposals"),
                         staged_before)
        self._assert_deniers_untouched()

    def test_absent_target_records_an_explicit_absence(self):
        _seed(self.stage, self.vault, existing=False)
        manifest = vs.prepare_promotion(str(self.vault), str(self.stage),
                                        "pid-1")
        self.assertEqual(manifest["base"]["state"], "absent")
        self.assertEqual(manifest["backup"], {"state": "absent"})
        marker = self.stage / "preparations" / "pid-1" / "backup.absent.json"
        self.assertEqual(marker.read_bytes(), b"{}\n")
        self.assertFalse((self.vault / "01-Notes" / "N.md").exists())
        self._assert_deniers_untouched()

    def test_exact_replay_returns_the_same_record_and_rewrites_nothing(self):
        _seed(self.stage, self.vault)
        first = vs.prepare_promotion(str(self.vault), str(self.stage),
                                     "pid-1")
        before = self._snapshot_tree(self.stage / "preparations")
        second = vs.prepare_promotion(str(self.vault), str(self.stage),
                                      "pid-1")
        self.assertEqual(first, second)
        self.assertEqual(self._snapshot_tree(self.stage / "preparations"),
                         before)
        names = sorted(p.name for p in
                       (self.stage / "preparations" / "pid-1").iterdir())
        self.assertEqual(names, ["backup.md", "intent.json", "manifest.json"])

    # ---------- fail-closed boundaries ------------------------------------

    def test_target_drift_fails_closed_without_any_record(self):
        _seed(self.stage, self.vault)
        (self.vault / "01-Notes" / "N.md").write_bytes(b"changed\n")
        with self.assertRaises(vs.BaseConflictError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.stage / "preparations").exists())

    def test_missing_or_corrupt_proposal_fails_closed(self):
        _seed(self.stage, self.vault)
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-x")
        pid_dir = self.stage / "proposals" / "pid-1"
        (pid_dir / "manifest.json").write_bytes(b"{corrupt")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        (pid_dir / "manifest.json").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        (pid_dir / "intent.json").unlink()
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.stage / "preparations").exists())
        self._assert_deniers_untouched()

    def test_uninitialized_or_replaced_stage_root_fails_closed(self):
        _seed(self.stage, self.vault)
        fresh = self.tree / "stage-fresh"
        fresh.mkdir()
        with self.assertRaises(vs.StagingError):
            vs.prepare_promotion(str(self.vault), str(fresh), "pid-1")
        self.assertEqual(list(fresh.iterdir()), [])

    def test_stage_root_inside_the_vault_is_refused(self):
        _seed(self.stage, self.vault)
        inside = self.vault / "stage-inside"
        inside.mkdir()
        with self.assertRaises(vs.UnsafePathError):
            vs.prepare_promotion(str(self.vault), str(inside), "pid-1")

    def test_symlinked_target_is_refused_without_following(self):
        _seed(self.stage, self.vault)
        target = self.vault / "01-Notes" / "N.md"
        outside = self.tree / "outside.md"
        outside.write_bytes(b"secret\n")
        target.unlink()
        target.symlink_to(outside)
        with self.assertRaises(vs.UnsafePathError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.stage / "preparations").exists())

    def test_interrupted_preparation_may_finish_only_after_verification(self):
        _seed(self.stage, self.vault)
        real_write = vs._atomic_write_in
        state = {"failed": False}

        def failing_write(dir_fd, name, data):
            if name == "backup.md" and not state["failed"]:
                state["failed"] = True
                raise OSError("simulated interruption")
            return real_write(dir_fd, name, data)

        with patch.object(vs, "_atomic_write_in", failing_write):
            with self.assertRaises(OSError):
                vs.prepare_promotion(str(self.vault), str(self.stage),
                                     "pid-1")
        prep_dir = self.stage / "preparations" / "pid-1"
        self.assertTrue((prep_dir / "intent.json").exists())
        self.assertFalse((prep_dir / "manifest.json").exists())

        # a matching interrupted intent finishes after the full verification
        manifest = vs.prepare_promotion(str(self.vault), str(self.stage),
                                        "pid-1")
        self.assertEqual(manifest["state"], "prepared-backup")
        self.assertEqual((prep_dir / "backup.md").read_bytes(), TARGET_BYTES)
        self.assertTrue((prep_dir / "manifest.json").exists())

        # a CORRUPTED intent keeps the evidence and fails closed
        (prep_dir / "intent.json").write_bytes(b"{corrupt")
        with self.assertRaises(vs.IncompleteProposalError):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        self.assertTrue((prep_dir / "intent.json").exists())
        self.assertTrue((prep_dir / "manifest.json").exists())

    # ---------- concurrency and descriptor hygiene -----------------------

    def test_concurrent_same_id_preparations_converge(self):
        _seed(self.stage, self.vault)
        results = []
        errors = []
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait()
            try:
                results.append(vs.prepare_promotion(str(self.vault),
                                                    str(self.stage), "pid-1"))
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
        names = sorted(p.name for p in
                       (self.stage / "preparations" / "pid-1").iterdir())
        self.assertEqual(names, ["backup.md", "intent.json", "manifest.json"])

    def test_no_descriptor_leak_across_preparations(self):
        _seed(self.stage, self.vault)
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            vs.prepare_promotion(str(self.vault), str(self.stage), "pid-1")
        after = len(os.listdir("/proc/self/fd"))
        self.assertLessEqual(after - before, 1)



# ---- merged from test_vault_promotion_preparation_adversarial.py ----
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



# ---- merged from test_vault_promotion_preparation_independent.py ----
class PreparationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name);self.vault=root/'vault';self.stage=root/'stage'
        (self.vault/'01-Notes').mkdir(parents=True);self.stage.mkdir()
        (self.vault/'01-Notes/N.md').write_bytes(b'original\r\n')
        vs.initialize_stage(str(self.vault),str(self.stage))
        vs.stage_proposal(str(self.vault),str(self.stage),'01-Notes/N.md',b'candidate','one')
    def prepare(self):return vs.prepare_promotion(str(self.vault),str(self.stage),'one')
    def test_missing_backup_of_published_preparation_fails_without_repair(self):
        self.prepare();directory=self.stage/'preparations/one';backup=directory/'backup.md';backup.unlink()
        before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in directory.iterdir()}
        with self.assertRaises(vs.IncompleteProposalError):self.prepare()
        self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in directory.iterdir()})
        self.assertFalse(backup.exists())
    def test_existing_empty_preparation_failures_do_not_leak_descriptors(self):
        (self.stage/'preparations/one').mkdir(parents=True)
        before=len(os.listdir('/proc/self/fd'))
        for _ in range(5):
            with self.assertRaises(vs.IncompleteProposalError):self.prepare()
        self.assertLessEqual(len(os.listdir('/proc/self/fd'))-before,1)

    def _source_changes_after_backup(self, filename):
        write=vs._atomic_write_in
        def corrupt(fd,name,data):
            write(fd,name,data)
            if name=='backup.md':
                target=(self.stage/'.stage-root-marker.json' if filename=='marker' else self.stage/'proposals/one'/filename)
                if filename=='marker':target.unlink()  # initialized marker is read-only
                target.write_bytes(b'{corrupt')
        with patch.object(vs,'_atomic_write_in',side_effect=corrupt):
            with self.assertRaises(vs.StagingError):self.prepare()
        self.assertFalse((self.stage/'preparations/one/manifest.json').exists())
    def test_source_intent_changed_after_backup_blocks_readiness(self):
        self._source_changes_after_backup('intent.json')
    def test_source_manifest_changed_after_backup_blocks_readiness(self):
        self._source_changes_after_backup('manifest.json')
    def test_initialized_marker_changed_after_backup_blocks_readiness(self):
        self._source_changes_after_backup('marker')
