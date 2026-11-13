"""Phase0 shared source-field compatibility tests (op-source-compat-071b).

Real temporary files only. The one shared reader (vault.read_source_labels)
and its consumers (vault write/merge serialization, rebuild._parse_source_fm
filtering, backfill._doc_order created-map, bin/regen_mocs grouping) accept
legacy single-source strings and explicit exact-label arrays; ambiguous
comma-bearing scalars are REPORTED with zero model/reconcile/write and
original bytes intact. HTTP denied at requests Session.request.
"""
import contextlib
import io
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import courses as courses_mod
import gemini_client
import vault


def _load(name: str, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REPO = Path(__file__).resolve().parent


class SourceCompatTest(unittest.TestCase):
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
        p1 = patch.object(gemini_client, "text_call", self.merge)
        p1.start()
        self.addCleanup(p1.stop)
        p2 = patch.object(courses_mod, "reconcile", self.reconcile)
        p2.start()
        self.addCleanup(p2.stop)
        import requests
        p3 = patch.object(requests.sessions.Session, "request",
                          side_effect=AssertionError("HTTP denied"))
        p3.start()
        self.addCleanup(p3.stop)

    # ---------- shared reader semantics ----------

    def test_reader_accepts_empty_singleton_and_arrays(self):
        self.assertEqual(vault.read_source_labels(None), [])
        self.assertEqual(vault.read_source_labels(""), [])
        self.assertEqual(vault.read_source_labels("  "), [])
        self.assertEqual(vault.read_source_labels("L1.pdf"), ["L1.pdf"])
        self.assertEqual(vault.read_source_labels(["L1.pdf", "L2.pdf"]),
                         ["L1.pdf", "L2.pdf"])
        # commas inside an array item are literal: ONE exact label
        self.assertEqual(vault.read_source_labels(["L1, v2.pdf"]),
                         ["L1, v2.pdf"])
        with self.assertRaises(vault.SourceAmbiguityError):
            vault.read_source_labels("L1, v2.pdf")
        for bad in (3, {"a": 1}, [["x"]], [None], True):
            with self.subTest(bad=bad):
                with self.assertRaises(vault.MetadataError):
                    vault.read_source_labels(bad)

    # ---------- writer serialization + exact roundtrip ----------

    def test_new_comma_filename_is_one_label_and_roundtrips(self):
        path = Path(vault.write_note("Commas", "c1", [], "L1, v2.pdf",
                                     "2024-01-01", "clean", "body"))
        fm, _ = vault._read_markdown(str(path))
        self.assertEqual(fm["source"], ["L1, v2.pdf"],
                         "trusted client filename keeps its comma whole")
        self.assertEqual(vault.read_source_labels(fm["source"]),
                         ["L1, v2.pdf"])
        self.assertEqual(self.merge.call_count, 0)

    def test_merge_of_two_known_sources_keeps_exact_labels(self):
        note = self.tree / "vault" / "01-Notes" / "M.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text("---\ntitle: M\ntype: note\ncourse: c\ntags: [t]\n"
                        "source:\n  - 'L1, v2.pdf'\n  - L0.pdf\n"
                        "created: '2020-01-01'\nstatus: review\n"
                        "aliases: [MAlias]\n---\n\nold body\n")
        vault.write_note("M", "ignored", ["t2"], "L3.pdf", "2024-01-01",
                         "clean", "new body")
        fm, _ = vault._read_markdown(str(note))
        self.assertEqual(fm["source"],
                         ["L0.pdf", "L1, v2.pdf", "L3.pdf"])
        self.assertEqual(fm["aliases"], ["MAlias"])
        self.assertEqual(fm["created"], "2020-01-01")
        self.assertEqual(self.merge.call_count, 1)

    # ---------- consumers reuse the reader ----------

    def test_rebuild_parse_source_fm_uses_shared_reader(self):
        rebuild = _load("rebuild_mod", REPO / "rebuild.py")
        self.assertEqual(rebuild._parse_source_fm("L1.pdf"), ["L1.pdf"])
        self.assertEqual(rebuild._parse_source_fm(["a, b.pdf", "c.pdf"]),
                         ["a, b.pdf", "c.pdf"])
        with self.assertRaises(vault.SourceAmbiguityError):
            rebuild._parse_source_fm("a, b")  # CLI comma filters unaffected

    def test_doc_order_reports_ambiguity_without_phantom_fragments(self):
        import importlib
        backfill = importlib.import_module("backfill")
        if getattr(backfill, "__file__", None) is None:
            # From the repo root (or after any dotted backfill.test_* import)
            # the name resolves to the namespace package directory whose
            # __file__ is None: load the actual driver module by file so the
            # consumer contract is still tested against the real module
            # (same approach as test_backfill_wipe_disabled).
            backfill = _load("backfill_driver_compat_test",
                             REPO / "backfill" / "backfill.py")
        module_file = backfill.__file__
        self.assertIsNotNone(module_file)
        assert module_file is not None  # type narrow for Path()
        self.assertEqual(Path(module_file).resolve(),
                         REPO / "backfill" / "backfill.py")
        for attr, name in (("ERRORS", "errors.log"), ("DONE", "done.json"),
                           ("TRANSCRIPTS", "transcripts")):
            patcher = patch.object(backfill, attr, str(self.tree / name))
            patcher.start()
            self.addCleanup(patcher.stop)
        errors_before = self.read_errors(backfill)
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True, exist_ok=True)
        (notes / "Ambig.md").write_text(
            "---\ntitle: Ambig\nsource: 'Wrong.pdf, Real.pdf'\ncreated: '1900-01-01'\n"
            "---\nbody\n")
        (notes / "Clean.md").write_text(
            "---\ntitle: Clean\nsource: L9.pdf\ncreated: '2019-01-01'\n"
            "---\nbody\n")
        import pymupdf
        res_dir = Path(self.fresh["RESOURCES"])
        os.makedirs(res_dir, exist_ok=True)
        (notes / "Array.md").write_text(
            "---\ntitle: Array\nsource: ['Comma, exact.pdf']\n"
            "created: '2001-01-01'\n---\nbody\n")
        for filename in ("L9.pdf", "Wrong.pdf", "Real.pdf", "Comma, exact.pdf"):
            doc = pymupdf.open()
            doc.new_page().insert_text((72, 72), "real resource")
            doc.save(str(res_dir / filename))
            doc.close()
        order = backfill._doc_order()
        dates = {Path(path).name: date for path, date in order}
        self.assertEqual(dates["L9.pdf"], "2019-01-01")
        self.assertEqual(dates["Comma, exact.pdf"], "2001-01-01")
        self.assertNotEqual(dates["Wrong.pdf"], "1900-01-01")
        self.assertNotEqual(dates["Real.pdf"], "1900-01-01")
        errors_after = self.read_errors(backfill)
        self.assertIn("Ambig", errors_after[len(errors_before):],
                      "ambiguity must be explicitly reported")
        self.assertNotIn("Wrong.pdf, Real.pdf", errors_after, "raw value never dumped")

    def read_errors(self, backfill):
        try:
            with open(backfill.ERRORS, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def test_regen_mocs_source_reading_reports_ambiguity(self):
        regen = _load("regen_fixture", REPO / "bin" / "regen_mocs.py")
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True, exist_ok=True)
        fixtures = {
            "Ambiguous.md": "source: 'A.pdf, B.pdf'",
            "Exact.md": "source: ['Comma, source.pdf', Clean.pdf]",
            "Legacy.md": "source: Single.pdf",
        }
        for name, source in fixtures.items():
            (notes / name).write_text(f"---\ncourse: C1\n{source}\n---\nbody\n")
        originals = {p: p.read_bytes() for p in notes.iterdir()}
        build = Mock(return_value=None)
        output = io.StringIO()
        with patch.object(regen.moc, "build_lecture_moc", build), contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as exit_ctx:
                regen.main()
        self.assertEqual(exit_ctx.exception.code, 0)
        groups = {call.args[0]: call.args[2] for call in build.call_args_list}
        self.assertEqual(groups, {"Comma, source.pdf": ["Exact"],
                                  "Clean.pdf": ["Exact"], "Single.pdf": ["Legacy"]})
        self.assertIn("Ambiguous.md", output.getvalue())
        self.assertIn("ambiguous", output.getvalue())
        self.assertEqual(originals, {p: p.read_bytes() for p in originals})
        self.merge.assert_not_called()

    def test_rebuild_ambiguous_source_reports_before_model_or_write(self):
        rebuild = _load("rebuild_ambiguous_fixture", REPO / "rebuild.py")
        notes = Path(self.fresh["NOTES"])
        notes.mkdir(parents=True, exist_ok=True)
        path = notes / "Ambiguous.md"
        path.write_text("---\ntitle: Ambiguous\ncourse: C1\nstatus: llm-expanded\n"
                        "source: 'A.pdf, B.pdf'\ntags: []\n---\nbody\n")
        original = path.read_bytes()
        output = io.StringIO()
        with patch.object(rebuild.textbook_index, "has_book_for") as book, \
                patch.object(rebuild, "_rewrite_note") as write, \
                patch.object(vault, "git_commit") as commit, contextlib.redirect_stdout(output):
            self.assertEqual(rebuild.rebuild(), [])
        book.assert_not_called()
        write.assert_not_called()
        commit.assert_not_called()
        self.merge.assert_not_called()
        self.reconcile.assert_not_called()
        self.assertIn("unfinished", output.getvalue())
        self.assertIn("Ambiguous.md", output.getvalue())
        self.assertEqual(path.read_bytes(), original)

    def test_exact_whitespace_labels_and_invalid_blank_array(self):
        self.assertEqual(vault.read_source_labels(" A.pdf "), [" A.pdf "])
        self.assertEqual(vault.read_source_labels([" A, B.pdf "]), [" A, B.pdf "])
        for blank in ([""], [" "]):
            with self.subTest(blank=blank):
                with self.assertRaises(vault.MetadataError):
                    vault.read_source_labels(blank)

    # ---------- ambiguous legacy notes are protected ----------

    def test_ambiguous_scalar_note_zero_actions_bytes_intact(self):
        note = self.tree / "vault" / "01-Notes" / "Amb.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text("---\ntitle: Amb\nsource: 'L1, v2.pdf'\n"
                        "created: '2020-01-01'\n---\n\nold body\n")
        original = note.read_bytes()
        self.merge.reset_mock()
        self.reconcile.reset_mock()
        with self.assertRaises(vault.SourceAmbiguityError):
            vault.write_note("Amb", "c", ["t"], "L9.pdf", "2024-01-01",
                             "clean", "new body")
        self.assertEqual(self.merge.call_count, 0)
        self.assertEqual(self.reconcile.call_count, 0)
        self.assertEqual(note.read_bytes(), original)

    def test_practice_and_moc_paths_serialize_arrays(self):
        ppath = Path(vault.write_practice("Drill", "c", [], "P, set 1.pdf",
                                          "2024-01-01", "clean", "body"))
        fm, _ = vault._read_markdown(str(ppath))
        self.assertEqual(fm["source"], ["P, set 1.pdf"])
        mpath = Path(vault.write_moc("Lec MOC", "c", [], "L1.pdf",
                                     "2024-01-01", "lecture", "roll-up",
                                     overwrite=True))
        fm, _ = vault._read_markdown(str(mpath))
        self.assertEqual(fm["source"], ["L1.pdf"])


if __name__ == "__main__":
    unittest.main()
