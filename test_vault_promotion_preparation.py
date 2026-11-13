"""Offline tests for the prepare-only promotion backup (vault_staging.

prepare_promotion): synthetic temporary roots only, no live or frozen
vault, no model/Git/legacy-writer/ownership-scan call, no endpoint and no
install.  The target and the existing staged artifacts are never mutated:
the function only publishes a verified backup/preparation journal record.
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import vault_staging as vs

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
        import embeddings
        import flashcards
        import gemini_client
        import vault
        import vault_ownership
        targets = [
            ("ownership scan", vault_ownership, "scan_vault"),
            ("legacy writer", vault, "write_note"),
            ("legacy moc writer", vault, "write_moc"),
            ("git", vault, "git_commit"),
            ("embedding", embeddings, "reindex_note"),
            ("cards", flashcards, "append_flashcards"),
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


if __name__ == "__main__":
    unittest.main()
