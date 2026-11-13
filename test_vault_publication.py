"""Offline tests for the fixture-only publication of a NEW target.

Synthetic temporary roots only: no live or frozen vault, no model/endpoint
call, no Git, no legacy writer, no ownership scan, no install and no
default route.  Publication is atomic and no-overwrite: an existing
target is never overwritten, unlinked or replaced, and the canonical
staged proposal is never linked.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import vault_staging as vs

PROPOSED = b"---\ntitle: N\ntype: note\n---\n\npublished body\n"
TARGET_REL = "01-Notes/N.md"


class PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree = Path(tmp.name)
        self.vault = self.tree / "vault"
        (self.vault / "01-Notes").mkdir(parents=True)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        vs.initialize_stage(str(self.vault), str(self.stage))

        # hard deniers: publication must make NONE of these calls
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

    def _stage_and_prepare(self, pid="pid-1"):
        vs.stage_proposal(str(self.vault), str(self.stage), TARGET_REL,
                          PROPOSED, pid)
        vs.prepare_promotion(str(self.vault), str(self.stage), pid)

    def _assert_deniers_untouched(self):
        for name, mock_obj in self.deniers.items():
            self.assertIsNone(mock_obj.call_args, name)

    def _snapshot(self, root: Path):
        out = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                stat = path.stat()
                out[str(path.relative_to(root))] = (path.read_bytes(),
                                                    stat.st_mtime_ns)
        return out

    # ---------- the publication itself -----------------------------------

    def test_publishes_the_new_target_with_the_exact_bytes(self):
        self._stage_and_prepare()
        source_before = self._snapshot(self.stage / "proposals")
        prep_before = self._snapshot(self.stage / "preparations")

        receipt = vs.publish_new(str(self.vault), str(self.stage), "pid-1")

        self.assertEqual(receipt["state"], "published")
        self.assertEqual(receipt["relative_path"], TARGET_REL)
        self.assertEqual(receipt["base"], {"state": "absent"})
        self.assertEqual(receipt["target"]["sha256"], vs._sha(PROPOSED))
        self.assertEqual(receipt["target"]["size"], len(PROPOSED))
        self.assertIn("no ownership granted", receipt["note"])

        target = self.vault / TARGET_REL
        self.assertTrue(target.exists())
        self.assertEqual(target.read_bytes(), PROPOSED)

        # the publication records are outside the vault
        pub = self.stage / "publications" / "pid-1"
        self.assertEqual(sorted(p.name for p in pub.iterdir()),
                         ["intent.json", "manifest.json", "payload.md"])
        # the private payload is a DISTINCT copy, not the staged proposal
        self.assertEqual((pub / "payload.md").read_bytes(), PROPOSED)
        self.assertNotEqual((pub / "payload.md").stat().st_ino,
                            (self.stage / "proposals" / "pid-1"
                             / "proposal.md").stat().st_ino)

        # the staged source and the preparation records are unchanged
        self.assertEqual(self._snapshot(self.stage / "proposals"),
                         source_before)
        self.assertEqual(self._snapshot(self.stage / "preparations"),
                         prep_before)
        self._assert_deniers_untouched()

    def test_existing_identical_file_is_protected(self):
        self._stage_and_prepare()
        target = self.vault / TARGET_REL
        target.write_bytes(PROPOSED)
        before = target.stat()
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(target.read_bytes(), PROPOSED)
        self.assertEqual(target.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertFalse((self.stage / "publications").exists())

    def test_target_appearing_before_the_link_is_preserved(self):
        self._stage_and_prepare()
        real_link = os.link

        def racing_link(src, dst, *, src_dir_fd=None, dst_dir_fd=None,
                        follow_symlinks=True):
            fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                         0o600, dir_fd=dst_dir_fd)
            try:
                os.write(fd, b"foreign\n")
            finally:
                os.close(fd)
            return real_link(src, dst, src_dir_fd=src_dir_fd,
                             dst_dir_fd=dst_dir_fd,
                             follow_symlinks=follow_symlinks)

        with patch.object(vs.os, "link", racing_link):
            with self.assertRaises(vs.StagingError):
                vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        target = self.vault / TARGET_REL
        self.assertEqual(target.read_bytes(), b"foreign\n")

    # ---------- replay and recovery ---------------------------------------

    def test_cached_replay_returns_the_same_receipt_without_rewrites(self):
        self._stage_and_prepare()
        first = vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        pub = self.stage / "publications" / "pid-1"
        before = self._snapshot(pub)
        inode = (self.vault / TARGET_REL).stat().st_ino

        second = vs.publish_new(str(self.vault), str(self.stage), "pid-1")

        self.assertEqual(first, second)
        self.assertEqual(self._snapshot(pub), before)
        self.assertEqual((self.vault / TARGET_REL).stat().st_ino, inode)
        self._assert_deniers_untouched()

    def test_distinct_same_content_file_is_not_adopted(self):
        self._stage_and_prepare()
        vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        target = self.vault / TARGET_REL
        target.unlink()
        target.write_bytes(PROPOSED)
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(target.read_bytes(), PROPOSED)

    def test_crash_after_the_intent_completes_the_publication(self):
        self._stage_and_prepare()
        with patch.object(vs.os, "link",
                          Mock(side_effect=OSError("simulated crash"))):
            with self.assertRaises(vs.StagingError):
                vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        pub = self.stage / "publications" / "pid-1"
        self.assertTrue((pub / "intent.json").exists())
        self.assertTrue((pub / "payload.md").exists())
        self.assertFalse((pub / "manifest.json").exists())
        self.assertFalse((self.vault / TARGET_REL).exists())

        receipt = vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(receipt["state"], "published")
        self.assertEqual((self.vault / TARGET_REL).read_bytes(), PROPOSED)

    def test_crash_after_the_link_completes_the_receipt(self):
        self._stage_and_prepare()
        real_write = vs._atomic_write_in
        state = {"failed": False}

        def failing_write(dir_fd, name, data):
            if name == "manifest.json" and not state["failed"]:
                state["failed"] = True
                raise OSError("simulated crash")
            return real_write(dir_fd, name, data)

        with patch.object(vs, "_atomic_write_in", failing_write):
            with self.assertRaises(OSError):
                vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        target = self.vault / TARGET_REL
        self.assertTrue(target.exists())
        self.assertEqual(target.read_bytes(), PROPOSED)
        self.assertFalse((self.stage / "publications" / "pid-1"
                          / "manifest.json").exists())

        receipt = vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertEqual(receipt["state"], "published")
        self.assertEqual(receipt["target"]["sha256"], vs._sha(PROPOSED))

    # ---------- fail-closed records and paths ----------------------------

    def test_missing_or_corrupt_records_fail_closed(self):
        self._stage_and_prepare()
        (self.stage / "proposals" / "pid-1" / "proposal.md").write_bytes(
            b"corrupted\n")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.vault / TARGET_REL).exists())

    def test_corrupt_preparation_record_fails_closed(self):
        self._stage_and_prepare()
        (self.stage / "preparations" / "pid-1" / "manifest.json").write_bytes(
            b"{corrupt")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.vault / TARGET_REL).exists())

    def test_corrupt_published_manifest_fails_closed(self):
        self._stage_and_prepare()
        vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        (self.stage / "publications" / "pid-1"
         / "manifest.json").write_bytes(b"{corrupt")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_present_base_proposal_is_always_refused(self):
        # a proposal whose base is PRESENT is a protected legacy target
        (self.vault / TARGET_REL).write_bytes(b"---\ntitle: N\n---\n\nold\n")
        vs.stage_proposal(str(self.vault), str(self.stage), TARGET_REL,
                          PROPOSED, "pid-2")
        vs.prepare_promotion(str(self.vault), str(self.stage), "pid-2")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-2")

    def test_symlinked_ancestor_is_refused(self):
        self._stage_and_prepare()
        notes = self.vault / "01-Notes"
        outside = self.tree / "outside-notes"
        outside.mkdir()
        notes.rename(outside)
        notes.symlink_to(outside)
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_missing_target_directory_is_refused(self):
        self._stage_and_prepare()
        (self.vault / "01-Notes").rmdir()
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_stage_root_inside_the_vault_is_refused(self):
        self._stage_and_prepare()
        inside = self.vault / "stage-inside"
        inside.mkdir()
        with self.assertRaises(vs.UnsafePathError):
            vs.publish_new(str(self.vault), str(inside), "pid-1")

    def test_descriptor_hygiene_across_repeated_publications(self):
        self._stage_and_prepare()
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertLessEqual(len(os.listdir("/proc/self/fd")) - before, 1)


    # ---------- binding, schema and identity regressions ------------------

    def _tamper(self, path, mutate):
        doc = json.loads(path.read_text())
        mutate(doc)
        path.write_text(json.dumps(doc, indent=1) + "\n")

    def test_publication_intent_with_a_wrong_schema_is_refused(self):
        self._stage_and_prepare()
        vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        path = self.stage / "publications" / "pid-1" / "intent.json"
        doc = json.loads(path.read_text())
        doc["schema"] = "phase0-publication-intent/999"
        path.write_text(json.dumps(doc, indent=1) + "\n")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_publication_intent_with_a_wrong_state_is_refused(self):
        self._stage_and_prepare()
        vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        path = self.stage / "publications" / "pid-1" / "intent.json"
        doc = json.loads(path.read_text())
        doc["state"] = "published"
        path.write_text(json.dumps(doc, indent=1) + "\n")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_publication_payload_that_does_not_bind_the_proposal_is_refused(
            self):
        self._stage_and_prepare()
        vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        path = self.stage / "publications" / "pid-1" / "intent.json"
        doc = json.loads(path.read_text())
        doc["payload"]["sha256"] = "0" * 64
        path.write_text(json.dumps(doc, indent=1) + "\n")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_corrupt_payload_bytes_are_refused(self):
        self._stage_and_prepare()
        real_write = vs._atomic_write_in

        def write_and_corrupt(dir_fd, name, data):
            real_write(dir_fd, name, data)
            if name == "payload.md":
                (self.stage / "publications" / "pid-1"
                 / "payload.md").write_bytes(b"corrupted\n")

        with patch.object(vs, "_atomic_write_in", write_and_corrupt):
            with self.assertRaises(vs.StagingError):
                vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.vault / TARGET_REL).exists())

    def test_preparation_intent_with_a_wrong_schema_is_refused(self):
        self._stage_and_prepare()
        path = self.stage / "preparations" / "pid-1" / "intent.json"
        doc = json.loads(path.read_text())
        doc["schema"] = "phase0-preparation-intent/999"
        path.write_text(json.dumps(doc, indent=1) + "\n")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.vault / TARGET_REL).exists())

    def test_replaced_stage_root_is_refused(self):
        self._stage_and_prepare()
        self.stage.rename(self.tree / "stage-old")
        self.stage.mkdir()
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_replaced_publications_directory_is_refused(self):
        self._stage_and_prepare()
        real_write = vs._atomic_write_in

        def write_and_swap(dir_fd, name, data):
            real_write(dir_fd, name, data)
            if name == "intent.json" and b"phase0-publication-intent/1" in data:
                os.rename(self.stage / "publications",
                          self.stage / "publications-moved")
                (self.stage / "publications").mkdir()

        with patch.object(vs, "_atomic_write_in", write_and_swap):
            with self.assertRaises(vs.StagingError):
                vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertFalse((self.vault / TARGET_REL).exists())

    def test_receipt_target_identity_mismatch_is_refused(self):
        self._stage_and_prepare()
        vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        receipt = self.stage / "publications" / "pid-1" / "manifest.json"
        doc = json.loads(receipt.read_text())
        doc["target"]["identity"][2] = doc["target"]["identity"][2] + 1
        receipt.write_text(json.dumps(doc, indent=1) + "\n")
        with self.assertRaises(vs.StagingError):
            vs.publish_new(str(self.vault), str(self.stage), "pid-1")

    def test_failing_publication_calls_leak_no_descriptors(self):
        self._stage_and_prepare()
        # a permanently failing condition: the preparation record is corrupt
        (self.stage / "preparations" / "pid-1"
         / "manifest.json").write_bytes(b"{corrupt")
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            with self.assertRaises(vs.StagingError):
                vs.publish_new(str(self.vault), str(self.stage), "pid-1")
        self.assertLessEqual(len(os.listdir("/proc/self/fd")) - before, 1)


if __name__ == "__main__":
    unittest.main()
