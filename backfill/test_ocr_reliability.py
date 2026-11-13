"""Reliability tests for the OCR verify/ladder (glm_ocr) and the backfill
assessment/cache path. All model responses are mocked; nothing here touches
Ollama, the real vault, or ingestion. Run from the repo root:
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest backfill.test_ocr_reliability -v"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

import backfill.backfill as backfill
import glm_ocr

# ---- fixtures / fakes ------------------------------------------------------

class FakePixmap:
    def __init__(self, png):
        self.png = png
        self.height = 2000  # past any floor

    def tobytes(self, _fmt):
        return self.png


class FakePage:
    """Page whose pixmap yields a png encoding the clip rect, so tests can
    key mock responses off which piece is being OCR'd."""

    def __init__(self, png_by_clip, text_layer=""):
        self.png_by_clip = png_by_clip  # callable(clip)->png
        self.rect = Rect(0, 0, 1000, 2000)
        self._tl = text_layer

    def get_pixmap(self, dpi=200, clip=None):
        key = (clip.x0, clip.y0, clip.x1, clip.y1) if clip else None
        return FakePixmap(self.png_by_clip(key))


class Rect:
    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1

    def __iter__(self):
        return iter((self.x0, self.y0, self.x1, self.y1))


LONG_REF = ("We study the expected variance of the estimator across the "
            "leaves of the regression tree with probability weights on the "
            "estimation sample and the training sample properties. ") * 6


class FakeResp:
    def __init__(self, body, code=500):
        self.text = body
        self.status_code = code


def install(handler):
    """Replace glm_ocr._ocr_once with handler(png)->str; HTTP errors can be
    raised via raise glm_ocr_http(body).  Returns a context manager."""
    def fake_once(png):
        return handler(png)
    return patch.object(glm_ocr, "_ocr_once", fake_once)


def glm_ocr_http(body="prediction aborted, token repeat limit reached"):
    # reached through glm_ocr: the exact module object glm_ocr's transport
    # layer raises from, without a second top-level third-party import
    err = glm_ocr.requests.exceptions.HTTPError("500")
    err.response = FakeResp(body)  # type: ignore[assignment] -- test fixture
    return err


TL = LONG_REF  # text layer reference with plenty of tokens


class OcrReliabilityTests(unittest.TestCase):
    def _cache_env(self):
        """The cache fixture: a temp TRANSCRIPTS dir for the backfill
        assessment/cache path (returns backfill module and the Path)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        patcher = patch.object(backfill, "TRANSCRIPTS", str(tmp_path))
        patcher.start()
        self.addCleanup(patcher.stop)
        return backfill, tmp_path

    # -- 1. complete output ending with "length" is retained, no split ----

    def test_length_done_reason_does_not_split_or_discard(self):
        calls = []
        complete = LONG_REF  # verbatim == full coverage

        def handler(png):
            calls.append(png)
            return complete

        with install(handler):
            page = FakePage(lambda clip: b"unused")
            res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
        self.assertEqual(res.text, complete.strip())
        self.assertEqual(len(calls), 1, "must not split a complete result")
        self.assertFalse(res.degraded)

    # -- 2. a legitimate repeated heading does not delete unique content --

    def test_repeated_heading_keeps_later_unique_content(self):
        heading = "Chapter 3: Estimation Theory Background"
        body = (f"{heading}\nFirst unique paragraph about variance estimation here.\n"
                f"{heading}\nLater unique content that must survive cleanup.\n")
        with install(lambda png: body):
            res = glm_ocr.cleanup(body)
        text, reasons, raw = res
        self.assertIn("Later unique content", text,
                      "single repeated line must not cut")
        self.assertTrue(raw is not None or not reasons)  # no destructive cleanup claimed

    # -- 3. unmatched outer fences preserve enclosed text ------------------

    def test_orphan_fence_keeps_enclosed_text(self):
        body = "```\nTranscribed content that matters and must be kept intact.\n"
        text, reasons, raw = glm_ocr.cleanup(body)
        self.assertIn("Transcribed content that matters", text)
        self.assertIsNotNone(raw)

    # -- 3b. the 8cfb2f9 mirrored-label case ---------------------------------
    # Commit 8cfb2f9 recorded repeated mirrored ACK labels on a CN slide
    # diagram: a repeated BLOCK that is legitimate content.  The cleanup used
    # to cut everything after it, silently deleting the unique content that
    # followed.  Only a pure repetition (a real generation degeneration) may
    # be cut.

    def test_mirrored_label_block_keeps_the_unique_suffix(self):
        MIRRORED_A = "ACK mirrored label on the diagram edge of the slide"
        MIRRORED_B = "another mirrored label pair repeated by the figure layout"
        unique = "A unique conclusion line that must survive the cleanup."
        body = "\n".join([MIRRORED_A, MIRRORED_B, MIRRORED_A, MIRRORED_B,
                          unique, ""])
        text, reasons, raw = glm_ocr.cleanup(body)
        self.assertIn(unique, text, "the unique suffix must not be deleted")
        self.assertIsNotNone(raw, "a non-destructive cleanup keeps the raw output")
        self.assertTrue(any("unique suffix" in reason for reason in reasons))

    def test_pure_repetition_loop_is_still_cut(self):
        MIRRORED_A = "ACK mirrored label on the diagram edge of the slide"
        MIRRORED_B = "another mirrored label pair repeated by the figure layout"
        head = "Unique opening paragraph of the transcribed page. " * 5
        body = "\n".join([head, MIRRORED_A, MIRRORED_B, MIRRORED_A, MIRRORED_B,
                          ""])
        text, reasons, raw = glm_ocr.cleanup(body)
        self.assertIsNotNone(raw)
        self.assertTrue(any("loop-cut applied" in reason for reason in reasons))
        self.assertEqual(text.count(MIRRORED_A), 1)

    # -- 4. low-coverage output >200 chars reaches actual review flags ------

    def test_low_coverage_reaches_review_flags(self):
        short = LONG_REF[:int(len(LONG_REF) * 0.5)]  # drops the back half
        with install(lambda png: short):
            page = FakePage(lambda clip: b"unused")
            res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
        self.assertTrue(res.coverage is not None
                        and res.coverage < glm_ocr.COV_ACCEPT)
        self.assertTrue(res.degraded)
        flags = backfill._assessment_flags(  # type: ignore[attr-defined] -- stale pyright index
            {"text": res.text, "source": "local", "coverage": res.coverage,
             "reasons": res.reasons}, 7)
        self.assertTrue(any("low coverage" in f and "page 7" in f for f in flags))

    # -- 5. sparse-reference flash output replaces an empty local result ----

    def test_flash_replaces_empty_local_when_no_reference(self):
        class FakeDocPage:
            rect = Rect(0, 0, 1000, 2000)
            name = "t.pdf"

            def __getitem__(self, i):
                return self

            def get_pixmap(self, dpi=200, clip=None):
                return FakePixmap(b"png")

            def get_text(self):
                # sparse reference: >10 words (past the title-page rule),
                # <40 tokens so coverage_recall correctly returns None
                return " ".join(f"word{i}" for i in range(15))

        docpage = FakeDocPage()
        with install(lambda png: (_ for _ in ()).throw(glm_ocr_http())), \
             patch.object(glm_ocr, "_ocr_attempt",
                          lambda png: (_ for _ in ()).throw(glm_ocr_http())), \
             patch.object(glm_ocr, "ocr_pdf_page",
                          lambda page, dpi=200, text_layer=None: glm_ocr.OcrResult(
                              text="", degraded=True, unverified=True,
                              reasons=["review: repeat-guard abort unresolved"])), \
             patch("providers.vision", lambda role, prompt, png: LONG_REF), \
             patch.object(backfill, "_arbitrate_disagreement",
                          lambda png, a, b: ""):  # arbiter off: testing the flash path
            a = backfill._page_transcript(docpage, 0)  # type: ignore[attr-defined]
        self.assertEqual(a["text"].strip(), LONG_REF.strip())
        self.assertEqual(a["source"], "flash")
        self.assertTrue(a["unverified"])  # sparse reference: explicitly unverified

    # -- 5b. dual-model agreement verifies image-only pages ------------------

    def test_dual_model_agreement_verifies_when_no_text_layer(self):
        """No text layer + local and flash agreeing near-fully -> verified via
        agreement instead of flagged unverified; disagreement stays flagged."""

        class FakeDocPage:
            rect = Rect(0, 0, 1000, 2000)
            name = "t.pdf"

            def __getitem__(self, i):
                return self

            def get_pixmap(self, dpi=200, clip=None):
                return FakePixmap(b"png")

            def get_text(self):
                return ""  # no text layer at all

        # local transcribes LONG_REF; flash returns a near-identical transcript
        with patch.object(glm_ocr, "ocr_pdf_page",
                          lambda page, dpi=200, text_layer=None: glm_ocr.OcrResult(
                              text=LONG_REF, unverified=True, coverage=None)), \
             patch("providers.vision", lambda role, prompt, png: LONG_REF):
            a = backfill._page_transcript(FakeDocPage(), 0)  # type: ignore[attr-defined]
        self.assertFalse(a["unverified"])
        self.assertTrue(any("dual-model agreement" in r for r in a["reasons"]))
        self.assertFalse(any(r.startswith("review:") for r in a["reasons"]))

        # flash disagrees (different content) -> stays unverified with review
        # flag (arbiter unavailable: we are testing the flag path, not Gemini)
        with patch.object(glm_ocr, "ocr_pdf_page",
                          lambda page, dpi=200, text_layer=None: glm_ocr.OcrResult(
                              text=LONG_REF, unverified=True, coverage=None)), \
             patch("providers.vision",
                   lambda role, prompt, png: LONG_REF[:len(LONG_REF) // 3]), \
             patch.object(backfill, "_arbitrate_disagreement",
                          lambda png, a, b: ""):
            b = backfill._page_transcript(FakeDocPage(), 0)  # type: ignore[attr-defined]
        self.assertTrue(b["unverified"])
        self.assertTrue(any("models disagree" in r for r in b["reasons"]))

    # -- 6. no-reference output remains explicitly unverified ----------------

    def test_no_reference_stays_unverified(self):
        with install(lambda png: LONG_REF):
            page = FakePage(lambda clip: b"unused")
            res = glm_ocr.ocr_pdf_page(page, text_layer="Title")  # sparse
        self.assertIsNone(res.coverage)
        self.assertTrue(res.unverified)
        flags = backfill._assessment_flags(  # type: ignore[attr-defined] -- stale pyright index
            {"text": res.text, "source": "local", "coverage": None,
             "reasons": res.reasons}, 3)
        self.assertTrue(any("unverified" in f for f in flags))
        self.assertFalse(any("low coverage" in f for f in flags))

    # -- 7. repeat-guard failure splits within the depth limit -----------------

    def test_repeat_guard_splits_and_recovers(self):
        good = LONG_REF
        q = len(good) // 4
        pieces = {b"q1": good[:q], b"q2": good[q:2 * q],
                  b"q3": good[2 * q:3 * q], b"q4": good[3 * q:]}

        def handler(png):
            # whole page and halves abort; quarters return their quarter
            if png == b"full" or png in (b"top", b"bot"):
                raise glm_ocr_http()
            return pieces[png]

        with install(handler):
            page = FakePage(lambda clip: {None: b"full",
                                          (0, 0, 1000, 1000): b"top",
                                          (0, 1000, 1000, 2000): b"bot",
                                          (0, 0, 1000, 500): b"q1",
                                          (0, 500, 1000, 1000): b"q2",
                                          (0, 1000, 1000, 1500): b"q3",
                                          (0, 1500, 1000, 2000): b"q4"}[clip])
            res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
        # seam tax: quarter boundaries cut mid-word, so recall < 1.0 but high
        stitched = glm_ocr.coverage_recall(res.text, good)
        self.assertTrue(stitched is not None and stitched >= 0.95)
        self.assertTrue(res.degraded)  # split is provenance: lower confidence, not silent
        self.assertTrue(any("split piece" in r or "repeat-guard" in r
                            for r in res.reasons))

    # -- 8. missing quarters retain review reasons -----------------------------

    def test_failed_quarter_is_recorded_not_omitted(self):
        q = len(LONG_REF) // 4
        pieces = {b"q1": LONG_REF[:q], b"q2": LONG_REF[q:2 * q],
                  b"q3": LONG_REF[2 * q:3 * q], b"q4": LONG_REF[3 * q:]}

        def handler(png):
            if png == b"q3":
                raise glm_ocr_http()
            if png in (b"full", b"top", b"bot"):
                raise glm_ocr_http()
            return pieces[png]

        with install(handler):
            page = FakePage(lambda clip: {None: b"full",
                                          (0, 0, 1000, 1000): b"top",
                                          (0, 1000, 1000, 2000): b"bot",
                                          (0, 0, 1000, 500): b"q1",
                                          (0, 500, 1000, 1000): b"q2",
                                          (0, 1000, 1000, 1500): b"q3",
                                          (0, 1500, 1000, 2000): b"q4"}[clip])
            res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
        self.assertTrue(any("piece" in r and "no text" in r for r in res.reasons))

    # -- 9. auth failures surface; connection failures do not recurse ----------

    def test_auth_error_surfaces(self):
        def handler(png):
            raise glm_ocr_http('{"error":"unauthorized"}')

        with install(handler):
            page = FakePage(lambda clip: b"x")
            with self.assertRaises(glm_ocr.HTTPError):
                glm_ocr.ocr_pdf_page(page)

    def test_connection_failure_no_recursive_split(self):
        calls = []

        def failing(png):
            calls.append(png)
            raise glm_ocr.requests.exceptions.ConnectionError("down")

        with patch.object(glm_ocr, "_ocr_once", failing):
            page = FakePage(lambda clip: b"x")
            res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
        self.assertEqual(len(calls), glm_ocr._CONN_RETRIES,
                         "bounded retry, no split")
        self.assertEqual(res.text, "")
        self.assertTrue(res.degraded)
        self.assertTrue(any("unavailable" in r for r in res.reasons))

    # -- 10/11/12: backfill cache correctness ----------------------------------

    def _seed_cache(self, backfill, tmp_path, page_count, pages,
                    source_path=None):
        src = {"name": "f.pdf"}
        if source_path is not None:
            st = os.stat(source_path)
            src = {"name": os.path.basename(source_path),
                   "size": st.st_size, "mtime": int(st.st_mtime)}
        cache = {"version": 2, "page_count": page_count, "model": glm_ocr.MODEL,
                 "dpi": 200, "source": src, "assessments": pages}
        p = tmp_path / "f.pdf.pages.json"
        p.write_text(json.dumps(cache))
        return p

    def test_partial_cache_resumes_remaining_pages(self):
        backfill_module, tmp_path = self._cache_env()
        three = [{"text": "page text one with several words here",
                  "source": "local", "coverage": 0.9, "unverified": False,
                  "reasons": ["review: low coverage 60% (local)"],
                  "raw": None}] * 3
        dummy = tmp_path / "f.pdf"
        dummy.write_bytes(b"%PDF-fake\n")
        self._seed_cache(backfill_module, tmp_path, page_count=5, pages=three,
                         source_path=dummy)
        called = []

        def fake_transcript(doc, i):
            called.append(i)
            return {"text": f"new page {i}", "source": "local",
                    "coverage": 0.9, "unverified": False, "reasons": [],
                    "raw": None}

        with patch.object(backfill_module, "_page_transcript",
                          fake_transcript), \
             patch.object(pymupdf, "open", lambda p: FakeDoc(5)):
            pages, review = backfill._full_transcript(str(dummy))  # type: ignore[attr-defined]
        self.assertEqual(called, [3, 4], "only missing pages transcribed")
        self.assertEqual(len(pages), 5)
        # cached review reasons survived the resume
        self.assertTrue(any("low coverage" in f for f in review),
                        "cached review reasons must survive resume")

    def test_legacy_string_cache_marked_unverified(self):
        backfill_module, tmp_path = self._cache_env()
        dummy = tmp_path / "f.pdf"
        dummy.write_bytes(b"%PDF-fake\n")
        p = tmp_path / "f.pdf.pages.json"
        p.write_text(json.dumps(["old page one text", "old page two text"]))

        def fake_transcript(doc, i):
            return {"text": "fresh", "source": "local", "coverage": 0.9,
                    "unverified": False, "reasons": [], "raw": None}

        with patch.object(backfill_module, "_page_transcript",
                          fake_transcript), \
             patch.object(pymupdf, "open", lambda p: FakeDoc(2)):
            pages, review = backfill._full_transcript(str(dummy))  # type: ignore[attr-defined]
        self.assertEqual(pages, ["old page one text", "old page two text"])
        self.assertTrue(any("legacy cache" in f for f in review),
                        "legacy entries must stay unverified")

    def test_identity_mismatch_invalidates_cache(self):
        backfill_module, tmp_path = self._cache_env()
        dummy = tmp_path / "f.pdf"
        dummy.write_bytes(b"%PDF-fake\n")
        self._seed_cache(backfill_module, tmp_path, page_count=2, pages=[
            {"text": "stale", "source": "local", "coverage": 0.9,
             "unverified": False, "reasons": [], "raw": None}] * 2,
            source_path=dummy)
        # mutate the recorded identity so the cache is stale
        cache = json.loads((tmp_path / "f.pdf.pages.json").read_text())
        cache["source"]["size"] = 12345
        (tmp_path / "f.pdf.pages.json").write_text(json.dumps(cache))
        called = []

        def fake_transcript(doc, i):
            called.append(i)
            return {"text": "fresh", "source": "local", "coverage": 0.9,
                    "unverified": False, "reasons": [], "raw": None}

        with patch.object(backfill_module, "_page_transcript",
                          fake_transcript), \
             patch.object(pymupdf, "open", lambda p: FakeDoc(2)):
            pages, review = backfill._full_transcript(str(dummy))  # type: ignore[attr-defined]
        self.assertEqual(called, [0, 1], "stale cache must not be reused")
        self.assertTrue(all(p == "fresh" for p in pages))


class FakeDoc:
    def __init__(self, page_count):
        self.page_count = page_count
        self.name = "f.pdf"

    def __getitem__(self, i):
        class P:
            rect = Rect(0, 0, 1000, 2000)
            name = "f.pdf"

            def get_pixmap(self, dpi=200, clip=None):
                return FakePixmap(b"png")

            def get_text(self):
                return LONG_REF
        return P()


if __name__ == "__main__":
    unittest.main()
