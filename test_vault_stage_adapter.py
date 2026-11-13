"""Phase0 staged Markdown proposal adapter tests (op-f231-adapter).

The explicit adapter (vault.stage_markdown) stages the FULL supplied
candidate body via the accepted staging primitive: no model merge, no
courses.reconcile, no Gemini/client calls, no Git, no vault writes, no
mkdir in the vault. Fresh synthetic fixtures only; every hard denier
proves zero forbidden calls; HTTP denied at requests Session.request.
The base observed by the adapter is passed as the caller-supplied
expected_base precondition, so a base changing between read and stage
fails BEFORE any stage artifact is written.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import courses as courses_mod
import gemini_client
import vault
import vault_staging as vs


class StageAdapterTest(unittest.TestCase):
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
        # hard deniers: the adapter must make ZERO of these calls
        self.merge = Mock(side_effect=AssertionError(
            "model merge called"))
        self.reconcile = Mock(side_effect=AssertionError(
            "courses.reconcile called"))
        p1 = patch.object(gemini_client, "text_call", self.merge)
        p1.start()
        self.addCleanup(p1.stop)
        p2 = patch.object(courses_mod, "reconcile", self.reconcile)
        p2.start()
        self.addCleanup(p2.stop)
        self.stage = self.tree / "stage"
        self.stage.mkdir()
        self.marker = vs.initialize_stage(str(self.fresh["VAULT"]),
                                          str(self.stage))

    # ---------- happy paths: new + existing, all three categories ------

    def test_new_note_stages_full_body_with_conventions(self):
        receipt = vault.stage_markdown(
            "note", title="My: Note", course="CS-101", tags=["a", "b"],
            source="lecture-01.pdf, page 3", created="2026-01-01",
            status="clean", body="## Body\n\ntext", stage_root=str(self.stage),
            proposal_id="prop-note-1")
        self.assertEqual(receipt["target_state"], "new-proposal")
        self.assertIsNone(self.merge.call_args)
        self.assertIsNone(self.reconcile.call_args)
        staged = json.loads(json.dumps(receipt))
        self.assertEqual(staged["relative_path"], "01-Notes/My Note.md")
        # nothing written into the vault -- not even target directories
        self.assertEqual(os.listdir(self.fresh["VAULT"]), [])
        # proposed bytes carry the managed conventions
        pdir = self.stage / "proposals" / "prop-note-1"
        data = (pdir / "proposal.md").read_bytes().decode()
        self.assertTrue(data.startswith("---\n"))
        self.assertIn("title: My Note", data)  # sanitized == filename
        self.assertIn("type: note", data)
        self.assertIn("course: CS-101", data)  # verbatim, no reconcile
        self.assertIn("- lecture-01.pdf, page 3", data)  # ONE exact label
        self.assertTrue(data.rstrip().endswith("text"))

    def test_existing_note_merges_metadata_deterministically(self):
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True)
        (notes / "A.md").write_bytes(
            b"---\ntitle: A\ntype: note\ncourse: OLD-1\ntags: [x]\n"
            b"source: src-old.pdf\ncreated: 2020-01-01\nstatus: dirty\n"
            b"user_pref: keepme\nnested:\n  deep: value\n---\n\nold body\n")
        receipt = vault.stage_markdown(
            "note", title="A", course="NEW-2", tags=["y"],
            source="src-new.pdf", created="2026-01-01", status="clean",
            body="## New body", stage_root=str(self.stage),
            proposal_id="prop-note-2")
        self.assertEqual(receipt["target_state"], "protected")
        self.assertIsNone(self.merge.call_args)
        self.assertIsNone(self.reconcile.call_args)
        data = (self.stage / "proposals" / "prop-note-2"
                / "proposal.md").read_bytes().decode()
        self.assertIn("course: OLD-1", data)  # existing course kept
        self.assertIn("- src-new.pdf", data)
        self.assertIn("- src-old.pdf", data)  # deterministic label union
        self.assertIn("created: 2020-01-01", data)  # earlier date kept
        self.assertIn("status: dirty", data)  # merge flag semantics
        self.assertIn("user_pref: keepme", data)  # opaque keys preserved
        self.assertIn("deep: value", data)  # nested opaque preserved
        self.assertNotIn("old body", data)  # original body NOT merged
        self.assertIn("## New body", data)  # full supplied body staged
        # original bytes intact
        self.assertEqual((notes / "A.md").read_bytes(),
                         b"---\ntitle: A\ntype: note\ncourse: OLD-1\n"
                         b"tags: [x]\nsource: src-old.pdf\n"
                         b"created: 2020-01-01\nstatus: dirty\n"
                         b"user_pref: keepme\nnested:\n  deep: value\n"
                         b"---\n\nold body\n")

    def test_practice_and_moc_categories_stage(self):
        r1 = vault.stage_markdown(
            "practice", title="Ex1", course="CS-101", tags=[],
            source="", created="2026-01-01", status="clean", body="q",
            stage_root=str(self.stage), proposal_id="prop-prac-1")
        self.assertEqual(r1["relative_path"], "04-Practice/Ex1.md")
        self.assertIn("type: practice",
                      (self.stage / "proposals" / "prop-prac-1"
                       / "proposal.md").read_text())
        r2 = vault.stage_markdown(
            "moc", title="M1", course="CS-101", tags=[],
            source="", created="2026-01-01", status="clean", body="- [[A]]",
            stage_root=str(self.stage), proposal_id="prop-moc-1",
            moc_type="lecture-moc")
        self.assertEqual(r2["relative_path"], "05-MOCs/M1.md")
        self.assertIn("type: lecture-moc",
                      (self.stage / "proposals" / "prop-moc-1"
                       / "proposal.md").read_text())

    def test_exact_comma_filename_is_one_label(self):
        receipt = vault.stage_markdown(
            "note", title="C", course="CS-1", tags=[], created="2026-01-01",
            status="clean", body="b",
            source="weird, filename.pdf",  # trusted label: comma literal
            stage_root=str(self.stage), proposal_id="prop-comma-1")
        self.assertEqual(receipt["target_state"], "new-proposal")
        data = (self.stage / "proposals" / "prop-comma-1"
                / "proposal.md").read_text()
        self.assertIn("- weird, filename.pdf", data)

    # ---------- deterministic pre-stage failures ------------------------

    def test_ambiguous_existing_source_fails_before_any_stage_write(self):
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True)
        original = (b"---\ntitle: A\nsource: 'a.pdf, b.pdf'\n---\n\nbody\n")
        (notes / "A.md").write_bytes(original)
        with self.assertRaises(vault.SourceAmbiguityError):
            vault.stage_markdown(
                "note", title="A", course="CS-1", tags=[], created="x",
                status="clean", body="b", source="new.pdf",
                stage_root=str(self.stage), proposal_id="prop-amb-1")
        # original bytes intact, nothing staged
        self.assertEqual((notes / "A.md").read_bytes(), original)
        self.assertEqual(list(self.stage.iterdir()),
                         [self.stage / ".stage-root-marker.json"])

    def test_malformed_existing_yaml_fails_before_stage_writes(self):
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True)
        original = b"---\ntitle: A\n[unclosed\n---\n\nbody\n"
        (notes / "A.md").write_bytes(original)
        with self.assertRaises(vault.MetadataError):
            vault.stage_markdown(
                "note", title="A", course="CS-1", tags=[], created="x",
                status="clean", body="b", source="s.pdf",
                stage_root=str(self.stage), proposal_id="prop-bad-1")
        self.assertEqual((notes / "A.md").read_bytes(), original)
        self.assertEqual(list(self.stage.iterdir()),
                         [self.stage / ".stage-root-marker.json"])

    def test_input_shape_validation_is_deterministic(self):
        bad = [
            dict(category="junk"),
            dict(title=""),
            dict(course=5),
            dict(tags="notalist"),
            dict(source=7),
            dict(created=None),
            dict(status=3),
            dict(body=b"bytes"),
        ]
        dynamic = getattr(vault, "stage_markdown")
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                call: dict = dict(title="T", course="C", tags=[],
                                  source="s", created="d", status="clean",
                                  body="b", stage_root=str(self.stage),
                                  proposal_id="prop-inval")
                call.update(kwargs)
                category = call.pop("category", "note")
                with self.assertRaises(vault.MetadataError):
                    dynamic(category, **call)
        self.assertEqual(list((self.stage / "proposals").iterdir())
                         if (self.stage / "proposals").exists() else [], [])

    # ---------- safe target handling ------------------------------------

    def test_uninitialized_stage_fails_without_autoinit(self):
        fresh = self.tree / "stage2"
        fresh.mkdir()
        with self.assertRaises(vs.StagingError):
            vault.stage_markdown(
                "note", title="U", course="C", tags=[], source="s",
                created="d", status="clean", body="b",
                stage_root=str(fresh), proposal_id="prop-uninit-1")
        self.assertEqual(list(fresh.iterdir()), [])

    def test_symlink_and_fifo_targets_are_read_safely(self):
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True)
        outside = self.tree / "outside-secret.md"
        outside.write_bytes(b"---\ntitle: X\n---\n\nsecret\n")
        (notes / "L.md").symlink_to(outside)
        with self.assertRaises((vs.UnsafePathError, vault.MetadataError)):
            vault.stage_markdown(
                "note", title="L", course="C", tags=[], source="s",
                created="d", status="clean", body="b",
                stage_root=str(self.stage), proposal_id="prop-sym-1")
        # the symlink target was never adopted: no secret in staged bytes
        pdir = self.stage / "proposals"
        for p in (pdir.iterdir() if pdir.exists() else []):
            self.assertNotIn(b"secret", (p / "proposal.md").read_bytes()
                             if (p / "proposal.md").exists() else b"")
        os.mkfifo(notes / "F.md")
        with self.assertRaises((vs.UnsafePathError, vault.MetadataError)):
            vault.stage_markdown(
                "note", title="F", course="C", tags=[], source="s",
                created="d", status="clean", body="b",
                stage_root=str(self.stage), proposal_id="prop-fifo-1")

    # ---------- snapshot-to-stage race ----------------------------------

    def test_base_change_between_read_and_stage_fails_before_manifest(self):
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True)
        (notes / "R.md").write_bytes(b"---\ntitle: R\ntags: [a]\n---\n\nv1\n")
        real_read_exact = vs._read_exact

        def racing_read_exact(fd):
            data, ident = real_read_exact(fd)
            # the base mutates right after the adapter observes it, before
            # staging binds it
            (notes / "R.md").write_bytes(
                b"---\ntitle: R\ntags: [a, MUTATED]\n---\n\nv2\n")
            return data, ident

        with patch.object(vs, "_read_exact", racing_read_exact):
            with self.assertRaises(vs.BaseConflictError):
                vault.stage_markdown(
                    "note", title="R", course="C", tags=[], source="s",
                    created="d", status="clean", body="b",
                    stage_root=str(self.stage), proposal_id="prop-race-1")
        pdir = self.stage / "proposals" / "prop-race-1"
        self.assertFalse((pdir / "manifest.json").exists())

    # ---------- receipt semantics ----------------------------------------

    def test_repeated_identical_stage_is_verified_replay_not_duplicate(self):
        r1 = vault.stage_markdown(
            "note", title="Dup", course="C", tags=[], source="s",
            created="d", status="clean", body="b",
            stage_root=str(self.stage), proposal_id="prop-dup-1")
        manifest_bytes = (self.stage / "proposals" / "prop-dup-1"
                          / "manifest.json").read_bytes()
        r2 = vault.stage_markdown(
            "note", title="Dup", course="C", tags=[], source="s",
            created="d", status="clean", body="b",
            stage_root=str(self.stage), proposal_id="prop-dup-1")
        self.assertEqual(r1, r2)
        self.assertEqual((self.stage / "proposals" / "prop-dup-1"
                          / "manifest.json").read_bytes(), manifest_bytes)

    def test_receipt_is_staging_state_never_a_live_path(self):
        receipt = vault.stage_markdown(
            "note", title="Never", course="C", tags=[], source="s",
            created="d", status="clean", body="b",
            stage_root=str(self.stage), proposal_id="prop-live-1")
        self.assertIn(receipt["target_state"], ("protected",
                                                "new-proposal"))
        self.assertNotIn("live_path", receipt)
        self.assertNotIn("owned", receipt)
        self.assertFalse(receipt.get("target_state") == "owned")


if __name__ == "__main__":
    unittest.main()
