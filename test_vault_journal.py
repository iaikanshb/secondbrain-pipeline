"""Offline tests: the vault-side owned-output manifest and promotion journal.

Temporary vault only: no live-vault, no frozen-checkout, no network, no
Git operation outside a disposable repository, no install.

The records live INSIDE the vault so they are backed up with it: they
describe the vault's meaning.  A rollback that is not paired with the
manifest would leave the reverted file looking user-edited.
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import vault_journal
import vault_staging as vs


class VaultJournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        self.stage = root / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))
        self.target = self.vault / "01-Notes" / "N.md"
        self.target.write_bytes(b"original body\n")
        vs.stage_proposal(str(self.vault), str(self.stage), "01-Notes/N.md",
                          b"candidate body\n", "one")
        vs.prepare_promotion(str(self.vault), str(self.stage), "one")

    def _promote(self):
        return vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                                   approved=True)

    # -- the manifest --------------------------------------------------

    def test_a_promotion_claims_the_output_in_the_vault(self):
        self._promote()
        manifest = vault_journal.read_manifest(str(self.vault))
        entry = manifest["outputs"]["01-Notes/N.md"]
        self.assertEqual(entry["status"], "owned")
        self.assertEqual(entry["proposal_id"], "one")
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)),
                         ["01-Notes/N.md"])

    def test_the_manifest_and_the_journal_live_inside_the_vault(self):
        self._promote()
        base = self.vault / ".secondbrain"
        self.assertTrue((base / "owned-outputs.json").exists())
        self.assertTrue((base / "promotions" / "one.json").exists())
        # the journal record is immutable and carries the bindings
        record = json.loads((base / "promotions" / "one.json").read_text())
        self.assertEqual(record["published_sha256"],
                         vs._sha(b"candidate body\n"))
        self.assertEqual(record["replaced_sha256"], vs._sha(b"original body\n"))
        self.assertTrue(record["approved"])

    def test_a_rollback_releases_the_manifest_claim(self):
        self._promote()
        vs.rollback_existing(str(self.vault), str(self.stage), "one")
        manifest = vault_journal.read_manifest(str(self.vault))
        entry = manifest["outputs"]["01-Notes/N.md"]
        self.assertEqual(entry["status"], "rolled-back")
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])
        self.assertTrue((self.vault / ".secondbrain" / "rollbacks" /
                         "one.json").exists())

    def test_the_manifest_is_rewritten_atomically(self):
        self._promote()
        manifest_path = vault_journal.manifest_path(str(self.vault))
        before = Path(manifest_path).read_bytes()
        vs.rollback_existing(str(self.vault), str(self.stage), "one")
        after = Path(manifest_path).read_bytes()
        self.assertNotEqual(before, after)
        # no temporary file is left behind
        leftovers = [p.name for p in Path(manifest_path).parent.iterdir()
                     if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_a_journal_record_is_never_rewritten(self):
        self._promote()
        path = self.vault / ".secondbrain" / "promotions" / "one.json"
        original = path.read_bytes()
        # a second promotion of the same proposal verifies the record
        vs.publish_existing(str(self.vault), str(self.stage), "one", [],
                            approved=True)
        self.assertEqual(path.read_bytes(), original)

    def test_an_empty_vault_has_no_manifest(self):
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])
        self.assertEqual(vault_journal.read_manifest(str(self.vault))["outputs"],
                         {})

    def test_a_malformed_manifest_is_ignored_not_trusted(self):
        base = self.vault / ".secondbrain"
        base.mkdir(parents=True, exist_ok=True)
        (base / "owned-outputs.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])


class _Clock:
    """A controlled journal clock: steps without sleeping."""

    def __init__(self):
        self.now = "2026-11-01T00:00:00Z"

    def __call__(self) -> str:
        return self.now


class ReplayAndBoundaryTests(unittest.TestCase):
    """Replay across clocks, conflict fail-closed, and path boundaries.

    Fresh temporary fixtures only: no network, no live vault, no Git.
    The journal clock is injected (no sleeps), so a replay can be stepped
    past the timestamp's 1-second resolution deterministically.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        self.base = self.vault / ".secondbrain"
        self.outside = root / "outside"
        self.outside.mkdir()
        self.clock = _Clock()
        patcher = mock.patch.object(vault_journal, "_now_iso", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _promote(self, pid="one", sha="a" * 64, at=None):
        return vault_journal.record_promotion(
            str(self.vault), proposal_id=pid, relative_path="01-Notes/N.md",
            new_sha256=sha, old_sha256="b" * 64, backup_sha256="c" * 64,
            approved=True, at=at)

    def _rollback(self, pid="one", at=None):
        return vault_journal.record_rollback(
            str(self.vault), proposal_id=pid, relative_path="01-Notes/N.md",
            restored_sha256="b" * 64, replaced_sha256="a" * 64, at=at)

    @staticmethod
    def _fingerprint(path):
        st = os.stat(path)
        return (Path(path).read_bytes(), st.st_mtime_ns)

    def _record_path(self, pid="one"):
        return self.base / "promotions" / (pid + ".json")

    # -- replay across clocks -------------------------------------------

    def test_a_promotion_replay_across_a_clock_step_is_a_noop(self):
        self.clock.now = "2026-11-01T00:00:00Z"
        record = self._promote()
        self.clock.now = "2026-11-01T00:00:07Z"  # past 1-second resolution
        manifest_fp = self._fingerprint(
            vault_journal.manifest_path(str(self.vault)))
        record_fp = self._fingerprint(self._record_path())
        replay = self._promote()
        self.assertEqual(replay["at"], record["at"])
        self.assertEqual(self._fingerprint(self._record_path()), record_fp)
        self.assertEqual(self._fingerprint(
            vault_journal.manifest_path(str(self.vault))), manifest_fp)

    def test_an_explicit_altered_timestamp_never_rewrites_evidence(self):
        self.clock.now = "2026-11-01T00:00:00Z"
        record = self._promote()
        before = self._fingerprint(self._record_path())
        replay = self._promote(at="2030-01-01T00:00:00Z")
        self.assertEqual(replay["at"], record["at"])  # original stands
        self.assertEqual(self._fingerprint(self._record_path()), before)

    def test_a_staged_publication_replays_across_a_clock_step(self):
        target = self.vault / "01-Notes" / "N.md"
        target.write_bytes(b"original body\n")
        stage = self.vault.parent / "stage"
        stage.mkdir()
        vs.initialize_stage(str(self.vault), str(stage))
        vs.stage_proposal(str(self.vault), str(stage), "01-Notes/N.md",
                          b"candidate body\n", "one")
        vs.prepare_promotion(str(self.vault), str(stage), "one")
        self.clock.now = "2026-11-01T00:00:00Z"
        vs.publish_existing(str(self.vault), str(stage), "one", [],
                            approved=True)
        self.clock.now = "2026-11-01T00:00:07Z"
        manifest_fp = self._fingerprint(
            vault_journal.manifest_path(str(self.vault)))
        record_fp = self._fingerprint(self._record_path())
        vs.publish_existing(str(self.vault), str(stage), "one", [],
                            approved=True)
        self.assertEqual(self._fingerprint(self._record_path()), record_fp)
        self.assertEqual(self._fingerprint(
            vault_journal.manifest_path(str(self.vault))), manifest_fp)
        self.assertEqual(target.read_bytes(), b"candidate body\n")

    def test_a_rollback_replay_across_a_clock_step_is_a_noop(self):
        self._promote()
        self.clock.now = "2026-11-01T00:00:03Z"
        record = self._rollback()
        self.clock.now = "2026-11-01T00:00:09Z"
        manifest_fp = self._fingerprint(
            vault_journal.manifest_path(str(self.vault)))
        record_fp = self._fingerprint(
            self.base / "rollbacks" / "one.json")
        replay = self._rollback()
        self.assertEqual(replay["at"], record["at"])
        self.assertEqual(self._fingerprint(
            self.base / "rollbacks" / "one.json"), record_fp)
        self.assertEqual(self._fingerprint(
            vault_journal.manifest_path(str(self.vault))), manifest_fp)
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])

    # -- conflicts and interrupted transactions --------------------------

    def test_a_conflicting_payload_fails_closed(self):
        self._promote(sha="a" * 64)
        before = (self._fingerprint(self._record_path()),
                  self._fingerprint(
                      vault_journal.manifest_path(str(self.vault))))
        with self.assertRaisesRegex(RuntimeError, "evidence preserved"):
            self._promote(sha="d" * 64)
        self.assertEqual(
            (self._fingerprint(self._record_path()),
             self._fingerprint(
                 vault_journal.manifest_path(str(self.vault)))), before)

    def test_an_interrupted_journal_is_completed_with_the_original_stamp(self):
        self.clock.now = "2026-11-01T00:00:00Z"
        self._promote()
        record_before = self._fingerprint(self._record_path())
        # simulate the crash BETWEEN the journal record and the manifest
        # write: a valid manifest that predates the promotion
        manifest = vault_journal.manifest_path(str(self.vault))
        Path(manifest).write_text(json.dumps(
            {"schema": vault_journal.MANIFEST_SCHEMA,
             "updated_at": "2026-10-31T23:59:59Z", "outputs": {}},
            indent=1, sort_keys=True) + "\n", encoding="utf-8")
        self.clock.now = "2026-11-01T00:00:11Z"
        self._promote()
        entry = vault_journal.read_manifest(
            str(self.vault))["outputs"]["01-Notes/N.md"]
        self.assertEqual(entry["status"], "owned")
        self.assertEqual(entry["at"], "2026-11-01T00:00:00Z")  # original
        self.assertEqual(self._fingerprint(self._record_path()),
                         record_before)

    def test_a_later_rollback_is_not_resurrected_by_a_promotion_replay(self):
        self.clock.now = "2026-11-01T00:00:00Z"
        self._promote()
        self.clock.now = "2026-11-01T00:00:03Z"
        self._rollback()
        self.clock.now = "2026-11-01T00:00:09Z"
        manifest_fp = self._fingerprint(
            vault_journal.manifest_path(str(self.vault)))
        self._promote()  # replay of the OLDER promotion
        manifest = vault_journal.read_manifest(str(self.vault))
        entry = manifest["outputs"]["01-Notes/N.md"]
        self.assertEqual(entry["status"], "rolled-back")
        self.assertEqual(vault_journal.owned_outputs(str(self.vault)), [])
        self.assertEqual(self._fingerprint(
            vault_journal.manifest_path(str(self.vault))), manifest_fp)

    def test_a_rollback_replay_does_not_clobber_a_later_publication(self):
        self.clock.now = "2026-11-01T00:00:00Z"
        self._promote("one")
        self.clock.now = "2026-11-01T00:00:03Z"
        self._rollback("one")
        self.clock.now = "2026-11-01T00:00:07Z"
        self._promote("two", sha="e" * 64)  # a later, different publication
        manifest_fp = self._fingerprint(
            vault_journal.manifest_path(str(self.vault)))
        with self.assertRaisesRegex(RuntimeError, "failing closed"):
            self._rollback("one")  # replay of the OLDER rollback
        self.assertEqual(self._fingerprint(
            vault_journal.manifest_path(str(self.vault))), manifest_fp)
        entry = vault_journal.read_manifest(
            str(self.vault))["outputs"]["01-Notes/N.md"]
        self.assertEqual(entry["proposal_id"], "two")
        self.assertEqual(entry["status"], "owned")

    # -- filesystem boundaries -------------------------------------------

    def test_a_malformed_manifest_write_fails_closed(self):
        self._promote()
        manifest = vault_journal.manifest_path(str(self.vault))
        corrupt = b"{not json"
        Path(manifest).write_bytes(corrupt)
        with self.assertRaisesRegex(RuntimeError, "malformed"):
            self._promote("two", sha="e" * 64)
        self.assertEqual(Path(manifest).read_bytes(), corrupt)

    def test_a_proposal_id_cannot_traverse_paths(self):
        for bad in ("../escape", "a/b", "..", "."):
            with self.assertRaises(ValueError):
                self._promote(pid=bad)
        self.assertFalse(
            (self.base / "escape.json").exists())
        self.assertEqual(list(self.base.glob("**/*.json")), [])

    def test_a_symlinked_journal_record_is_refused(self):
        outside_file = self.outside / "victim.json"
        outside_file.write_bytes(b"")
        (self.base / "promotions").mkdir(parents=True)
        os.symlink(outside_file, self._record_path())
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            self._promote()
        self.assertEqual(outside_file.read_bytes(), b"")
        self.assertTrue(self._record_path().is_symlink())

    def test_record_creation_leaves_no_temporary_files(self):
        self._promote()
        self._rollback()
        leftovers = [str(p) for p in self.base.glob("**/*")
                     if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        record = json.loads(self._record_path().read_text())
        self.assertEqual(record["proposal_id"], "one")


class JournalBoundaryConcurrencyTests(unittest.TestCase):
    """Persistent fd-boundary and real-concurrency tests (fresh temp only).

    Threads and forked processes race the REAL record_promotion code path
    -- no mocks on the lock, the manifest read or the transaction.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()

    def _promote(self, pid="p1", path="01-Notes/a.md"):
        return vault_journal.record_promotion(
            str(self.vault), proposal_id=pid, relative_path=path,
            new_sha256="a" * 64, old_sha256="b" * 64, backup_sha256="b" * 64,
            approved=True)

    def test_a_symlinked_metadata_root_is_refused_without_escape(self):
        (self.vault / ".secondbrain").symlink_to(self.outside,
                                                 target_is_directory=True)
        with self.assertRaises(RuntimeError):
            self._promote()
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_a_symlinked_promotions_subdir_is_refused_without_escape(self):
        (self.vault / ".secondbrain").mkdir()
        (self.vault / ".secondbrain" / "promotions").symlink_to(
            self.outside, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            self._promote()
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_record_creation_cleans_up_on_a_lost_creation_race(self):
        records = self.root / "records"
        records.mkdir()
        existing = records / "event.json"
        existing.write_bytes(b"original")
        self.assertFalse(vault_journal._create_record(
            str(existing), b"candidate"))
        self.assertEqual([p.name for p in records.iterdir()],
                         ["event.json"])

    def test_ten_threads_racing_promotions_keep_every_manifest_entry(self):
        start = threading.Barrier(10)
        errors = []

        def worker(index):
            try:
                start.wait(timeout=5)
                self._promote(f"p{index}", f"01-Notes/{index}.md")
            except Exception as exc:  # surfaced below
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(errors, [])
        manifest = vault_journal.read_manifest(str(self.vault))
        self.assertEqual(len(manifest["outputs"]), 10)
        self.assertEqual(len(vault_journal.owned_outputs(str(self.vault))), 10)

    def test_threads_racing_one_proposal_keep_one_record_and_no_temporaries(self):
        start = threading.Barrier(4)
        errors = []

        def worker(_):
            try:
                start.wait(timeout=5)
                self._promote("solo")
            except Exception as exc:  # surfaced below
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertEqual(len(vault_journal.read_manifest(
            str(self.vault))["outputs"]), 1)
        records = self.vault / ".secondbrain" / "promotions"
        self.assertEqual([p.name for p in records.iterdir()], ["solo.json"])

    @unittest.skipUnless(hasattr(os, "fork"), "requires os.fork")
    def test_two_processes_do_not_lose_a_manifest_entry(self):
        children = []
        for index in range(2):
            pid = os.fork()
            if pid == 0:
                code = 1
                try:
                    self._promote(f"child{index}",
                                  f"01-Notes/child{index}.md")
                    code = 0
                except BaseException:
                    code = 1
                finally:
                    os._exit(code)
            children.append(pid)
        for pid in children:
            _, status = os.waitpid(pid, 0)
            self.assertEqual(status, 0)
        manifest = vault_journal.read_manifest(str(self.vault))
        self.assertEqual(len(manifest["outputs"]), 2)
        self.assertTrue((self.vault / ".secondbrain" / "promotions" /
                         "child0.json").exists())
        self.assertTrue((self.vault / ".secondbrain" / "promotions" /
                         "child1.json").exists())


if __name__ == "__main__":
    unittest.main()


class RootBindingTests(unittest.TestCase):
    def promote(self, root, pid='p1', path='01-Notes/a.md'):
        return vault_journal.record_promotion(str(root),proposal_id=pid,relative_path=path,new_sha256='a'*64,old_sha256='b'*64,backup_sha256='b'*64,approved=True)

    def test_symlink_vault_root_is_refused_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            real=Path(tmp)/'real'; real.mkdir(); alias=Path(tmp)/'vault'; alias.symlink_to(real,target_is_directory=True)
            try: self.promote(alias)
            except (OSError,RuntimeError,ValueError): pass
            self.assertEqual(list(real.iterdir()),[],'vault root symlink was followed for writes')

    def test_vault_root_swap_cannot_mix_new_manifest_with_old_inode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'vault'; root.mkdir(); self.promote(root)
            original=vault_journal._read_manifest_for_write; before=(root/'.secondbrain/owned-outputs.json').read_bytes()
            moved=Path(tmp)/'moved'
            def swap(path):
                root.rename(moved); (root/'.secondbrain').mkdir(parents=True)
                (root/'.secondbrain/owned-outputs.json').write_text(json.dumps({'schema':vault_journal.MANIFEST_SCHEMA,'outputs':{}}))
                return original(path)
            with mock.patch.object(vault_journal,'_read_manifest_for_write',side_effect=swap):
                try: self.promote(root,'p2','01-Notes/b.md')
                except (OSError,RuntimeError,ValueError): pass
            self.assertEqual((moved/'.secondbrain/owned-outputs.json').read_bytes(),before,'old manifest overwritten using replacement-root data')
