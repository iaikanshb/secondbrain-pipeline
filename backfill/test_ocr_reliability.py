"""Reliability tests for the OCR verify/ladder (glm_ocr) and the backfill
assessment/cache path. All model responses are mocked; nothing here touches
Ollama, the real vault, or ingestion. Run: .venv/bin/python -m pytest
backfill/test_ocr_reliability.py -q  (from repo root, PYTHONPATH=.)"""

import json
import os
import sys

import pytest  # type: ignore[import-untyped]
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import glm_ocr  # noqa: E402

# pytest is a venv dev dep, deliberately not in requirements.txt. The noqa
# on the local import marks it path-dependent (sys.path injected above).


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


def install(monkeypatch, handler):
    """Replace glm_ocr._ocr_once with handler(png)->str; HTTP errors can be
    raised via raise glm_ocr_http(body)."""
    def fake_once(png):
        return handler(png)
    monkeypatch.setattr(glm_ocr, "_ocr_once", fake_once)


def glm_ocr_http(body="prediction aborted, token repeat limit reached"):
    err = requests.exceptions.HTTPError("500")
    err.response = FakeResp(body)  # type: ignore[assignment] -- test fixture
    return err


TL = LONG_REF  # text layer reference with plenty of tokens


# ---- 1. complete output ending with "length" is retained, no split --------

def test_length_done_reason_does_not_split_or_discard(monkeypatch):
    calls = []
    complete = LONG_REF  # verbatim == full coverage
    def handler(png):
        calls.append(png)
        return complete
    install(monkeypatch, handler)
    page = FakePage(lambda clip: b"unused")
    res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
    assert res.text == complete.strip()
    assert len(calls) == 1, "must not split a complete result"
    assert not res.degraded


# ---- 2. a legitimate repeated heading does not delete unique content ------

def test_repeated_heading_keeps_later_unique_content(monkeypatch):
    heading = "Chapter 3: Estimation Theory Background"
    body = (f"{heading}\nFirst unique paragraph about variance estimation here.\n"
            f"{heading}\nLater unique content that must survive cleanup.\n")
    install(monkeypatch, lambda png: body)
    res = glm_ocr.cleanup(body)
    text, reasons, raw = res
    assert "Later unique content" in text, "single repeated line must not cut"
    assert raw is not None or not reasons  # no destructive cleanup claimed


# ---- 3. unmatched outer fences preserve enclosed text ----------------------

def test_orphan_fence_keeps_enclosed_text(monkeypatch):
    body = "```\nTranscribed content that matters and must be kept intact.\n"
    text, reasons, raw = glm_ocr.cleanup(body)
    assert "Transcribed content that matters" in text
    assert raw is not None


# ---- 3b. the 8cfb2f9 mirrored-label case -----------------------------------
# Commit 8cfb2f9 recorded repeated mirrored ACK labels on a CN slide
# diagram: a repeated BLOCK that is legitimate content.  The cleanup used
# to cut everything after it, silently deleting the unique content that
# followed.  Only a pure repetition (a real generation degeneration) may
# be cut.

MIRRORED_A = "ACK mirrored label on the diagram edge of the slide"
MIRRORED_B = "another mirrored label pair repeated by the figure layout"


def test_mirrored_label_block_keeps_the_unique_suffix(monkeypatch):
    unique = "A unique conclusion line that must survive the cleanup."
    body = "\n".join([MIRRORED_A, MIRRORED_B, MIRRORED_A, MIRRORED_B,
                      unique, ""])
    text, reasons, raw = glm_ocr.cleanup(body)
    assert unique in text, "the unique suffix must not be deleted"
    assert raw is not None, "a non-destructive cleanup keeps the raw output"
    assert any("unique suffix" in reason for reason in reasons)


def test_pure_repetition_loop_is_still_cut(monkeypatch):
    head = "Unique opening paragraph of the transcribed page. " * 5
    body = "\n".join([head, MIRRORED_A, MIRRORED_B, MIRRORED_A, MIRRORED_B,
                      ""])
    text, reasons, raw = glm_ocr.cleanup(body)
    assert raw is not None
    assert any("loop-cut applied" in reason for reason in reasons)
    assert text.count(MIRRORED_A) == 1


# ---- 4. low-coverage output >200 chars reaches actual review flags --------

def test_low_coverage_reaches_review_flags(monkeypatch):
    short = LONG_REF[:int(len(LONG_REF) * 0.5)]  # drops the back half
    install(monkeypatch, lambda png: short)
    page = FakePage(lambda clip: b"unused")
    res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
    assert res.coverage is not None and res.coverage < glm_ocr.COV_ACCEPT
    assert res.degraded
    import backfill
    flags = backfill._assessment_flags(  # type: ignore[attr-defined] -- stale pyright index
        {"text": res.text, "source": "local", "coverage": res.coverage,
         "reasons": res.reasons}, 7)
    assert any("low coverage" in f and "page 7" in f for f in flags)


# ---- 5. sparse-reference flash output replaces an empty local result ------

def test_flash_replaces_empty_local_when_no_reference(monkeypatch):
    install(monkeypatch, lambda png: (_ for _ in ()).throw(glm_ocr_http()))
    monkeypatch.setattr(glm_ocr, "_ocr_attempt",
                        lambda png: (_ for _ in ()).throw(glm_ocr_http()))
    # backfill-level: local empty & unverified -> flash (mocked) supplies text
    import backfill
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
    monkeypatch.setattr(glm_ocr, "ocr_pdf_page",
                        lambda page, dpi=200, text_layer=None: glm_ocr.OcrResult(
                            text="", degraded=True, unverified=True,
                            reasons=["review: repeat-guard abort unresolved"]))
    monkeypatch.setattr("providers.vision",
                        lambda role, prompt, png: LONG_REF)
    monkeypatch.setattr(backfill, "_arbitrate_disagreement",
                        lambda png, a, b: "")  # arbiter off: testing the flash path
    a = backfill._page_transcript(docpage, 0)  # type: ignore[attr-defined]
    assert a["text"].strip() == LONG_REF.strip() and a["source"] == "flash"
    assert a["unverified"] is True  # sparse reference: explicitly unverified


# ---- 5b. dual-model agreement verifies image-only pages --------------------

def test_dual_model_agreement_verifies_when_no_text_layer(monkeypatch):
    """No text layer + local and flash agreeing near-fully -> verified via
    agreement instead of flagged unverified; disagreement stays flagged."""
    import backfill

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
    monkeypatch.setattr(glm_ocr, "ocr_pdf_page",
                        lambda page, dpi=200, text_layer=None: glm_ocr.OcrResult(
                            text=LONG_REF, unverified=True, coverage=None))
    monkeypatch.setattr("providers.vision",
                        lambda role, prompt, png: LONG_REF)
    a = backfill._page_transcript(FakeDocPage(), 0)  # type: ignore[attr-defined]
    assert a["unverified"] is False
    assert any("dual-model agreement" in r for r in a["reasons"])
    assert not any(r.startswith("review:") for r in a["reasons"])

    # flash disagrees (different content) -> stays unverified with review
    # flag (arbiter unavailable: we are testing the flag path, not Gemini)
    monkeypatch.setattr("providers.vision",
                        lambda role, prompt, png: LONG_REF[:len(LONG_REF) // 3])
    monkeypatch.setattr(backfill, "_arbitrate_disagreement",
                        lambda png, a, b: "")
    b = backfill._page_transcript(FakeDocPage(), 0)  # type: ignore[attr-defined]
    assert b["unverified"] is True
    assert any("models disagree" in r for r in b["reasons"])


# ---- 6. no-reference output remains explicitly unverified ------------------

def test_no_reference_stays_unverified(monkeypatch):
    install(monkeypatch, lambda png: LONG_REF)
    page = FakePage(lambda clip: b"unused")
    res = glm_ocr.ocr_pdf_page(page, text_layer="Title")  # sparse
    assert res.coverage is None and res.unverified
    import backfill
    flags = backfill._assessment_flags(  # type: ignore[attr-defined] -- stale pyright index
        {"text": res.text, "source": "local", "coverage": None,
         "reasons": res.reasons}, 3)
    assert any("unverified" in f for f in flags)
    assert not any("low coverage" in f for f in flags)


# ---- 7. repeat-guard failure splits within the depth limit -----------------

def test_repeat_guard_splits_and_recovers(monkeypatch):
    good = LONG_REF
    q = len(good) // 4
    pieces = {b"q1": good[:q], b"q2": good[q:2*q], b"q3": good[2*q:3*q], b"q4": good[3*q:]}
    def handler(png):
        # whole page and halves abort; quarters return their quarter
        if png == b"full" or png in (b"top", b"bot"):
            raise glm_ocr_http()
        return pieces[png]
    install(monkeypatch, handler)
    page = FakePage(lambda clip: {None: b"full", (0, 0, 1000, 1000): b"top",
                                  (0, 1000, 1000, 2000): b"bot",
                                  (0, 0, 1000, 500): b"q1",
                                  (0, 500, 1000, 1000): b"q2",
                                  (0, 1000, 1000, 1500): b"q3",
                                  (0, 1500, 1000, 2000): b"q4"}[clip])
    res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
    # seam tax: quarter boundaries cut mid-word, so recall < 1.0 but high
    stitched = glm_ocr.coverage_recall(res.text, good)
    assert stitched is not None and stitched >= 0.95
    assert res.degraded  # split is provenance: lower-confidence, not silent
    assert any("split piece" in r or "repeat-guard" in r for r in res.reasons)


# ---- 8. missing quarters retain review reasons -----------------------------

def test_failed_quarter_is_recorded_not_omitted(monkeypatch):
    q = len(LONG_REF) // 4
    pieces = {b"q1": LONG_REF[:q], b"q2": LONG_REF[q:2*q],
              b"q3": LONG_REF[2*q:3*q], b"q4": LONG_REF[3*q:]}
    def handler(png):
        if png == b"q3":
            raise glm_ocr_http()
        if png in (b"full", b"top", b"bot"):
            raise glm_ocr_http()
        return pieces[png]
    install(monkeypatch, handler)
    page = FakePage(lambda clip: {None: b"full", (0, 0, 1000, 1000): b"top",
                                  (0, 1000, 1000, 2000): b"bot",
                                  (0, 0, 1000, 500): b"q1",
                                  (0, 500, 1000, 1000): b"q2",
                                  (0, 1000, 1000, 1500): b"q3",
                                  (0, 1500, 1000, 2000): b"q4"}[clip])
    res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
    assert any("piece" in r and "no text" in r for r in res.reasons)


# ---- 9. auth failures surface; connection failures do not recurse ----------

def test_auth_error_surfaces(monkeypatch):
    def handler(png):
        raise glm_ocr_http('{"error":"unauthorized"}')
    install(monkeypatch, handler)
    page = FakePage(lambda clip: b"x")
    with pytest.raises(glm_ocr.HTTPError):
        glm_ocr.ocr_pdf_page(page)


def test_connection_failure_no_recursive_split(monkeypatch):
    calls = []
    def failing(png):
        calls.append(png)
        import requests
        raise requests.exceptions.ConnectionError("down")
    monkeypatch.setattr(glm_ocr, "_ocr_once", failing)
    page = FakePage(lambda clip: b"x")
    res = glm_ocr.ocr_pdf_page(page, text_layer=TL)
    assert len(calls) == glm_ocr._CONN_RETRIES, "bounded retry, no split"
    assert res.text == "" and res.degraded
    assert any("unavailable" in r for r in res.reasons)


# ---- 10/11/12: backfill cache correctness ----------------------------------

@pytest.fixture
def cache_env(tmp_path, monkeypatch):
    import backfill
    monkeypatch.setattr(backfill, "TRANSCRIPTS", str(tmp_path))
    return backfill, tmp_path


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


def _seed_cache(backfill, tmp_path, page_count, pages, source_path=None):
    import os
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


def test_partial_cache_resumes_remaining_pages(cache_env, monkeypatch):
    backfill, tmp_path = cache_env
    three = [{"text": "page text one with several words here", "source": "local",
              "coverage": 0.9, "unverified": False,
              "reasons": ["review: low coverage 60% (local)"], "raw": None}] * 3
    dummy = tmp_path / "f.pdf"
    dummy.write_bytes(b"%PDF-fake\n")
    _seed_cache(backfill, tmp_path, page_count=5, pages=three,
                source_path=dummy)
    called = []
    monkeypatch.setattr(backfill, "_page_transcript",
                        lambda doc, i: (called.append(i),
                                        {"text": f"new page {i}", "source": "local",
                                         "coverage": 0.9, "unverified": False,
                                         "reasons": [], "raw": None})[1])
    import pymupdf as _pm
    monkeypatch.setattr(_pm, "open", lambda p: FakeDoc(5))
    pages, review = backfill._full_transcript(str(dummy))
    assert called == [3, 4], "only missing pages transcribed"
    assert len(pages) == 5
    # cached review reasons survived the resume
    assert any("low coverage" in f for f in review), \
        "cached review reasons must survive resume"


def test_legacy_string_cache_marked_unverified(cache_env, monkeypatch):
    backfill, tmp_path = cache_env
    dummy = tmp_path / "f.pdf"
    dummy.write_bytes(b"%PDF-fake\n")
    p = tmp_path / "f.pdf.pages.json"
    p.write_text(json.dumps(["old page one text", "old page two text"]))
    monkeypatch.setattr(backfill, "_page_transcript",
                        lambda doc, i: {"text": "fresh", "source": "local",
                                        "coverage": 0.9, "unverified": False,
                                        "reasons": [], "raw": None})
    import pymupdf as _pm
    monkeypatch.setattr(_pm, "open", lambda p: FakeDoc(2))
    pages, review = backfill._full_transcript(str(dummy))
    assert pages == ["old page one text", "old page two text"]
    assert any("legacy cache" in f for f in review), \
        "legacy entries must stay unverified"


def test_identity_mismatch_invalidates_cache(cache_env, monkeypatch):
    backfill, tmp_path = cache_env
    dummy = tmp_path / "f.pdf"
    dummy.write_bytes(b"%PDF-fake\n")
    _seed_cache(backfill, tmp_path, page_count=2, pages=[
        {"text": "stale", "source": "local", "coverage": 0.9,
         "unverified": False, "reasons": [], "raw": None}] * 2,
        source_path=dummy)
    # mutate the recorded identity so the cache is stale
    cache = json.loads((tmp_path / "f.pdf.pages.json").read_text())
    cache["source"]["size"] = 12345
    (tmp_path / "f.pdf.pages.json").write_text(json.dumps(cache))
    called = []
    monkeypatch.setattr(backfill, "_page_transcript",
                        lambda doc, i: (called.append(i),
                                        {"text": "fresh", "source": "local",
                                         "coverage": 0.9, "unverified": False,
                                         "reasons": [], "raw": None})[1])
    import pymupdf as _pm
    monkeypatch.setattr(_pm, "open", lambda p: FakeDoc(2))
    pages, review = backfill._full_transcript(str(dummy))
    assert called == [0, 1], "stale cache must not be reused"
    assert all(p == "fresh" for p in pages)
