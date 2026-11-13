"""Phase0 metadata-preservation tests (op-metadata-preserve-9950).

Real temporary-file tests for vault.py preservation repair: unknown
frontmatter keys, aliases, nested metadata (incl. opaque existing sources
records) and existing creation dates survive the same-title note/practice
merge and the overwrite-MOC regeneration; malformed/unclosed/nonmapping
existing metadata and read failures fail LOUDLY as vault.MetadataError
BEFORE any model/reconcile call or write, with original bytes preserved.

All fixtures live under a fresh temporary tree patched into config; the
model and reconcile barriers are counting mocks; HTTP is denied.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import courses as courses_mod
import gemini_client
import vault


class MetadataPreserveTest(unittest.TestCase):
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
        self.merge = Mock(return_value="merged body")
        self.reconcile = Mock(return_value="RECONCILED")
        patcher = patch.object(gemini_client, "text_call", self.merge)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(courses_mod, "reconcile", self.reconcile)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(
            gemini_client.requests.sessions.Session, "request",
            side_effect=AssertionError("HTTP denied at Session.request"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_existing(self, rel: str, frontmatter: str | None,
                       body: str) -> Path:
        path = self.tree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if frontmatter:
            path.write_text(f"---\n{frontmatter}---\n\n{body}\n")
        else:
            path.write_text(f"{body}\n")
        return path

    EXISTING_FM = (
        "title: Deep Learning\n"
        "type: note\n"
        "course: OLD\n"
        "tags: [t1]\n"
        "source: L1.pdf\n"
        "created: '2019-05-05'\n"
        "status: review\n"
        "aliases: [DL, DeepLearn]\n"
        "custom_keep_me: precious\n"
        "nested:\n"
        "  obsidian:\n"
        "    ui: graph\n"
        "  mymeta: [a, b]\n"
        "sources:\n"
        "  - {id: src-1, opaque: true}\n")

    def test_note_merge_preserves_nested_unknown_aliases_date(self):
        existing = self.write_existing("vault/01-Notes/Deep Learning.md",
                                       self.EXISTING_FM, "old body")
        path = vault.write_note("Deep Learning", "ignored", ["t2"], "L2.pdf",
                                "2024-01-01", "clean", "new body")
        self.assertEqual(path, str(existing))
        self.assertEqual(self.merge.call_count, 1)
        fm, body = vault._read_markdown(str(existing))
        self.assertEqual(body.strip(), "merged body")
        self.assertEqual(fm["aliases"], ["DL", "DeepLearn"])
        self.assertEqual(fm["custom_keep_me"], "precious")
        self.assertEqual(fm["nested"], {"obsidian": {"ui": "graph"},
                                        "mymeta": ["a", "b"]})
        self.assertEqual(fm["sources"], [{"id": "src-1", "opaque": True}])
        self.assertEqual(fm["created"], "2019-05-05")  # earlier date kept
        # managed fields keep legacy semantics
        self.assertEqual(fm["tags"], ["t1", "t2"])
        self.assertEqual(fm["status"], "review")

    def test_practice_merge_preserves_metadata(self):
        existing = self.write_existing("vault/04-Practice/Drills.md",
                                       self.EXISTING_FM.replace(
                                           "type: note", "type: practice"),
                                       "old drills")
        path = vault.write_practice("Drills", "ignored", [], "L9.pdf",
                                    "2025-01-01", "clean", "new drills")
        self.assertEqual(path, str(existing))
        self.assertEqual(self.merge.call_count, 1)
        fm, body = vault._read_markdown(str(existing))
        self.assertEqual(body.strip(), "merged body")
        self.assertEqual(fm["aliases"], ["DL", "DeepLearn"])
        self.assertEqual(fm["nested"]["mymeta"], ["a", "b"])
        self.assertEqual(fm["created"], "2019-05-05")

    def test_moc_overwrite_preserves_metadata_and_date(self):
        existing = self.write_existing(
            "vault/05-MOCs/Course X.md",
            "title: Course X\ntype: course\ncourse: c1\ntags: [a]\n"
            "source: s1\ncreated: '2020-02-02'\nstatus: clean\n"
            "aliases: [CX]\npersonal: {keep: me}\n", "old roll-up")
        path = vault.write_moc("Course X", "c2", ["b"], "s2", "2024-01-01",
                               "course", "new roll-up", overwrite=True)
        self.assertEqual(path, str(existing))
        self.assertEqual(self.merge.call_count, 0,
                         "overwrite path never model-merges")
        text = existing.read_text()
        self.assertIn("new roll-up", text)
        self.assertNotIn("old roll-up", text)  # body regenerated as before
        fm, _ = vault._read_markdown(str(existing))
        self.assertEqual(fm["aliases"], ["CX"])
        self.assertEqual(fm["personal"], {"keep": "me"})
        self.assertEqual(fm["created"], "2020-02-02")
        self.assertEqual(fm["status"], "clean")

    def test_plain_body_existing_merges_without_frontmatter(self):
        existing = self.write_existing("vault/01-Notes/Plain.md", None,
                                       "plain old body")
        vault.write_note("Plain", "c", [], "s", "2024-01-01", "clean",
                         "new body")
        fm, body = vault._read_markdown(str(existing))
        self.assertEqual(body.strip(), "merged body")
        self.assertEqual(self.merge.call_count, 1)
        self.assertEqual(fm["created"], "2024-01-01")  # fresh, none existed

    def _assert_fails_before_model(self, rel: str, content: str):
        existing = self.write_existing(rel, None, "")
        existing.write_text(content)
        original = existing.read_bytes()
        self.merge.reset_mock()
        self.reconcile.reset_mock()
        with self.assertRaises(vault.MetadataError):
            vault.write_note(Path(existing).stem, "c", [], "s",
                             "2024-01-01", "clean", "new body")
        self.assertEqual(self.merge.call_count, 0,
                         "model must not be called on malformed metadata")
        self.assertEqual(self.reconcile.call_count, 0,
                         "reconcile must not run on malformed metadata")
        self.assertEqual(existing.read_bytes(), original,
                         "original bytes must be preserved on failure")

    def test_malformed_yaml_fails_loudly_before_model(self):
        self._assert_fails_before_model(
            "vault/01-Notes/Broken.md",
            "---\ntitle: Broken\ncreated: [unclosed\n---\n\nbody\n")

    def test_nonmapping_frontmatter_fails_loudly_before_model(self):
        self._assert_fails_before_model(
            "vault/01-Notes/ListFm.md",
            "---\n- just\n- a list\n---\n\nbody\n")

    def test_unclosed_frontmatter_fails_loudly_before_model(self):
        self._assert_fails_before_model(
            "vault/01-Notes/Unclosed.md",
            "---\ntitle: Unclosed\nno closing delimiter here\n")

    def test_read_io_failure_fails_loudly_before_write(self):
        # existing "file" is a directory: open() raises OSError -> wrapped
        target = self.tree / "vault" / "01-Notes" / "DirMd.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.mkdir()
        self.merge.reset_mock()
        with self.assertRaises(vault.MetadataError):
            vault.write_note("DirMd", "c", [], "s", "2024-01-01", "clean",
                             "new body")
        self.assertEqual(self.merge.call_count, 0)
        self.assertFalse((target.parent / "DirMd.md").is_file(),
                         "must not clobber the blocked path")

    def test_moc_overwrite_malformed_metadata_fails_before_write(self):
        existing = self.write_existing("vault/05-MOCs/Bad MOC.md", None, "")
        existing.write_text("---\ntitle: Bad MOC\nbroken: [\n")
        original = existing.read_bytes()
        with self.assertRaises(vault.MetadataError):
            vault.write_moc("Bad MOC", "c", [], "s", "2024-01-01", "course",
                            "new body", overwrite=True)
        self.assertEqual(self.merge.call_count, 0)
        self.assertEqual(existing.read_bytes(), original,
                         "regeneration must not clobber malformed metadata")

    def test_falsey_nonmapping_frontmatter_fails_before_model(self):
        """Repro gap: YAML false/0/[]/""/null coerced via `or {}` used to
        run the model merge and overwrite bytes. Each must now fail loudly,
        call nothing, and leave the file byte-identical."""
        for raw in ("false", "0", "[]", "''", "null"):
            with self.subTest(raw=raw):
                path = self.write_existing("vault/01-Notes/Fm.md", None, "")
                path.write_text(f"---\n{raw}\n---\n\nold body\n")
                original = path.read_bytes()
                self.merge.reset_mock()
                self.reconcile.reset_mock()
                with self.assertRaises(vault.MetadataError):
                    vault.write_note("Fm", "c", [], "s", "2024-01-01",
                                     "clean", "new body")
                self.assertEqual(self.merge.call_count, 0)
                self.assertEqual(self.reconcile.call_count, 0)
                self.assertEqual(path.read_bytes(), original)

    def test_blank_frontmatter_is_empty_mapping_not_error(self):
        path = self.write_existing("vault/01-Notes/Blank.md", None, "")
        path.write_text("---\n# only a comment\n---\n\nold body\n")
        vault.write_note("Blank", "c", [], "s", "2024-01-01", "clean",
                         "new body")
        self.assertEqual(self.merge.call_count, 1)
        fm, body = vault._read_markdown(str(path))
        self.assertEqual(body.strip(), "merged body")
        self.assertEqual(fm["created"], "2024-01-01")

    def test_substring_closing_delimiter_is_not_frontmatter_end(self):
        """Repro gap: '---not-a-delimiter' was accepted as the closing
        marker, the model ran, and bytes changed. Now: unclosed -> loud."""
        path = self.write_existing("vault/01-Notes/BadEnd.md", None, "")
        path.write_text("---\ntitle: BadEnd\n---not-a-delimiter\nbody\n")
        original = path.read_bytes()
        self.merge.reset_mock()
        with self.assertRaises(vault.MetadataError):
            vault.write_note("BadEnd", "c", [], "s", "2024-01-01", "clean",
                             "new body")
        self.assertEqual(self.merge.call_count, 0)
        self.assertEqual(path.read_bytes(), original)

    def test_leading_nonmarker_line_is_plain_body(self):
        path = self.write_existing("vault/01-Notes/NotFm.md", None, "")
        path.write_text("---not-a-delimiter\nplain body\n")
        vault.write_note("NotFm", "c", [], "s", "2024-01-01", "clean",
                         "new body")
        fm, body = vault._read_markdown(str(path))
        self.assertEqual(body.strip(), "merged body")
        self.assertEqual(self.merge.call_count, 1)

    def test_source_shapes_at_read_boundary(self):
        """op-source-compat-071b: explicit exact-label arrays are VALID
        source metadata; unsupported scalar shapes fail before the model;
        comma-bearing scalars are ambiguous (dedicated tests in
        test_vault_source_compat.py)."""
        path = self.write_existing("vault/01-Notes/Arr.md", None, "")
        path.write_text("---\ntitle: Arr\nsource:\n  - one.pdf\n"
                        "  - 'two, parts.pdf'\n---\n\nold\n")
        vault.write_note("Arr", "c", ["t"], "new.pdf", "2024-01-01",
                         "clean", "new body")
        self.assertEqual(self.merge.call_count, 1)
        fm, _ = vault._read_markdown(str(path))
        self.assertEqual(fm["source"],
                         sorted({"one.pdf", "two, parts.pdf", "new.pdf"}))
        for raw in ("source: 3", "source: {a: b}", "source: [[x]]"):
            with self.subTest(raw=raw):
                bad = self.write_existing("vault/01-Notes/Bad.md", None, "")
                bad.write_text(f"---\ntitle: Bad\n{raw}\n---\n\nold\n")
                original = bad.read_bytes()
                self.merge.reset_mock()
                with self.assertRaises(vault.MetadataError):
                    vault.write_note("Bad", "c", ["t"], "s", "2024-01-01",
                                     "clean", "new body")
                self.assertEqual(self.merge.call_count, 0)
                self.assertEqual(bad.read_bytes(), original)

    def test_null_and_nonstring_tags_fail_before_model(self):
        for raw in ("tags:", "tags: [1, 2]"):
            with self.subTest(raw=raw):
                path = self.write_existing("vault/01-Notes/Tg.md", None, "")
                path.write_text(f"---\ntitle: Tg\n{raw}\n---\n\nold\n")
                original = path.read_bytes()
                self.merge.reset_mock()
                with self.assertRaises(vault.MetadataError):
                    vault.write_note("Tg", "c", ["t"], "s", "2024-01-01",
                                     "clean", "new body")
                self.assertEqual(self.merge.call_count, 0)
                self.assertEqual(path.read_bytes(), original)

    def test_duplicate_keys_fail_loudly(self):
        path = self.write_existing("vault/01-Notes/Dup.md", None, "")
        path.write_text("---\ntitle: Dup\ntags: [a]\ntags: [b]\n---\n\n"
                        "old\n")
        original = path.read_bytes()
        self.merge.reset_mock()
        with self.assertRaises(vault.MetadataError):
            vault.write_note("Dup", "c", ["t"], "s", "2024-01-01", "clean",
                             "new body")
        self.assertEqual(self.merge.call_count, 0)
        self.assertEqual(path.read_bytes(), original)

    def test_yaml_date_created_preserved_through_merge(self):
        path = self.write_existing("vault/01-Notes/Dated.md", None, "")
        path.write_text("---\ntitle: Dated\ncreated: 2019-05-05\n---\n\n"
                        "old\n")
        vault.write_note("Dated", "c", ["t"], "s", "2024-01-01", "clean",
                         "new body")
        fm, _ = vault._read_markdown(str(path))
        import datetime
        self.assertEqual(fm["created"], datetime.date(2019, 5, 5))
        self.assertEqual(self.merge.call_count, 1)

    def test_moc_overwrite_falsey_frontmatter_fails_before_write(self):
        path = self.write_existing("vault/05-MOCs/Fm MOC.md", None, "")
        path.write_text("---\n[]\n---\n\nold roll-up\n")
        original = path.read_bytes()
        self.merge.reset_mock()
        with self.assertRaises(vault.MetadataError):
            vault.write_moc("Fm MOC", "c", [], "s", "2024-01-01", "course",
                            "new body", overwrite=True)
        self.assertEqual(self.merge.call_count, 0)
        self.assertEqual(path.read_bytes(), original)

    def test_error_messages_do_not_dump_metadata_values(self):
        secret = "secret_value_XYZ"
        path = self.write_existing("vault/01-Notes/S.md", None, "")
        path.write_text(f"---\ntags: [{secret}]\nother: [broken\n---\n")
        with self.assertRaises(vault.MetadataError) as ctx:
            vault.write_note("S", "c", [], "s", "2024-01-01", "clean", "x")
        self.assertNotIn(secret, str(ctx.exception))

    def test_missing_file_new_write_still_works(self):
        path = Path(vault.write_note("Fresh Note", "c1", ["x"], "s",
                                     "2024-06-06", "clean", "brand new"))
        self.assertTrue(path.is_file())
        fm, body = vault._read_markdown(str(path))
        self.assertEqual(body.strip(), "brand new")
        self.assertEqual(fm["created"], "2024-06-06")
        self.assertEqual(self.merge.call_count, 0, "new file: no merge")

    def test_distinct_yaml_key_types_are_preserved(self):
        path = self.write_existing("vault/01-Notes/Typed.md", None, "")
        path.write_text('---\ncustom: {"1": one, 1: two}\n---\nold\n')
        vault.write_note("Typed", "c", [], "s", "2024-01-01", "clean", "new")
        fm, _ = vault._read_markdown(str(path))
        self.assertEqual(fm["custom"], {"1": "one", 1: "two"})

    def test_recursive_alias_is_read_without_recursion_failure(self):
        path = self.write_existing("vault/01-Notes/Alias.md", None, "")
        path.write_text("---\ncustom: &a {child: *a}\n---\nbody\n")
        fm, body = vault._read_markdown(str(path))
        self.assertIs(fm["custom"]["child"], fm["custom"])
        self.assertEqual(body, "body\n")

    def test_marker_trailing_spaces_preserve_frontmatter(self):
        path = self.write_existing("vault/01-Notes/Spaced.md", None, "")
        path.write_text("--- \naliases: [keep]\n--- \nbody\n")
        vault.write_note("Spaced", "c", [], "s", "2024-01-01", "clean", "new")
        fm, _ = vault._read_markdown(str(path))
        self.assertEqual(fm["aliases"], ["keep"])

    def test_yaml_error_trace_omits_fixture_values(self):
        import traceback
        path = self.write_existing("vault/01-Notes/Trace.md", None, "")
        path.write_text("---\nprivate: [SENTINEL_FIXTURE\n---\nbody")
        with self.assertRaises(vault.MetadataError) as ctx:
            vault._read_markdown(str(path))
        self.assertNotIn("SENTINEL_FIXTURE",
                         "".join(traceback.format_exception(ctx.exception)))


if __name__ == "__main__":
    unittest.main()
