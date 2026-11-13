"""Offline tests for backfill/spotcheck.py native-text validation (op-a6fc).

Drives the REAL main() with explicit temporary PDF/OUT/PAGES and MODELS=[]
-- no inference, no network, no real spotcheck batch. The actual requests Session.request boundary is patched with a counting
denier for each test; any call is a hard failure.
Standard unittest only; PYTHONDONTWRITEBYTECODE expected from the runner.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO = Path(__file__).resolve().parent

_denied: list = []


def _deny(*args, **kwargs):  # pragma: no cover - must never run
    _denied.append((args, kwargs))
    raise AssertionError("network/model call attempted")


_spec = importlib.util.spec_from_file_location(
    "spotcheck_under_test", REPO / "backfill" / "spotcheck.py")
assert _spec is not None and _spec.loader is not None
sp: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sp)
assert sp.__file__ and Path(sp.__file__).name == "spotcheck.py"


def make_text_pdf(path: Path, text: str) -> None:
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


class SpotcheckNativeTextTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pdf = self.root / "tiny.pdf"
        self.out = self.root / "out"
        self.text = "Native text layer: alpha beta gamma sum x_i"
        make_text_pdf(self.pdf, self.text)
        _denied.clear()

    def configure(self, models=()):
        sp.PDF = str(self.pdf)
        sp.OUT = str(self.out)
        sp.PAGES = [1]
        sp.MODELS = list(models)
        p = patch.object(sp.requests.sessions.Session, "request", _deny)
        p.start()
        self.addCleanup(p.stop)

    def test_real_main_writes_exact_native_text_and_no_model_calls(self):
        real_get_text = sp.pymupdf.Page.get_text
        calls: list = []

        def recording_get_text(page, *args, **kwargs):
            calls.append((args, kwargs))
            return real_get_text(page, *args, **kwargs)

        self.configure()
        with patch.object(sp.pymupdf.Page, "get_text",
                          recording_get_text):
            sp.main()
        transcript = self.out / "p1_textlayer.txt"
        self.assertTrue(transcript.is_file())
        self.assertEqual(transcript.read_text(), self.text + "\n")
        self.assertEqual(list(self.out.iterdir()), [transcript],
                         "MODELS=[] must produce no model transcripts")
        self.assertEqual(_denied, [], "no network/model call may occur")
        # explicit native text-mode invocation proven at the boundary
        self.assertTrue(calls)
        for args, kwargs in calls:
            mode = args[0] if args else kwargs.get("option")
            self.assertEqual(mode, "text")

    def test_bad_native_return_raises_before_output_or_model_call(self):
        self.configure(models=["fake-model:cloud"])  # a model IS configured
        with patch.object(sp.pymupdf.Page, "get_text",
                          return_value={"text": "not a str"}):
            with self.assertRaises(TypeError):
                sp.main()
        self.assertFalse((self.out / "p1_textlayer.txt").exists(),
                         "no transcript may be written on a non-str return")
        self.assertFalse(list(self.out.glob("p1_*.md")),
                         "no model output before validation failure")
        self.assertEqual(_denied, [],
                         "bad native return must fail before any model call")


if __name__ == "__main__":
    unittest.main()
