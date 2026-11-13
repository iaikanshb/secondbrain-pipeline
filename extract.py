"""Per-page branch: direct text-layer extraction (lossless, free, instant)
vs. vision OCR (only for pages with no real text layer -- scans/handwriting).

Doing this per-page, not per-document, matters: a lecture PDF can mix a
typed cover page with photographed handwritten pages.
"""
import re
from dataclasses import dataclass, field

import pymupdf

import config

# Born-digital Office exports (PowerPoint/Word) ship a real text layer whose
# math is silently corrupted -- dropped Greek glyphs, shredded superscripts,
# scattered fraction layout (confirmed live on EML_Lecture4_GC.pdf: pdftotext
# loses every beta/lambda). 'Has a text layer' != 'text layer is truthful'.
# These heuristics flag such pages so they route through vision OCR, whose
# rendered page is the complete information source.
OFFICE_PRODUCERS = ("PowerPoint", "Word", "Excel", "Microsoft Office")
MATH_CORRUPTION = re.compile(
    r"arg\s*min|arg\s*max"                                   # stacked operators surviving as fragments
    r"|\(\s*[;|]\s*\)"                                       # "(  ;  )" glyph-drop holes
    r"|\s[\u00b2\u00b3\u2070-\u2079]\b"                      # detached superscript chars
    r"|\b\w+\s*'\s*-?\s*1\b"                                 # X ' -1 inverse fragments
)
MATH_GLYPHS = re.compile(r"[\u03b1-\u03c9\u0393-\u03a9\u2211\u222b\u2264\u2265\u2260\u221e]")
BIG_GAP = re.compile(r"\S\s{4,}\S")


def _text_layer_suspect(layer_text: str, office_pdf: bool) -> bool:
    hits = len(MATH_CORRUPTION.findall(layer_text))
    if hits >= 2:
        return True
    if hits >= 1 and len(BIG_GAP.findall(layer_text)) >= 3:
        return True
    # Office math decks can corrupt by pure omission (glyphs vanish leaving
    # clean-looking prose) -- for those, ANY math content is suspect.
    return bool(office_pdf and MATH_GLYPHS.search(layer_text))


@dataclass
class ExtractResult:
    text: str
    page_count: int
    pages: list = field(default_factory=list)  # per-page text, 0-indexed by page-1
    pages_extracted_directly: int = 0
    pages_skipped: int = 0


def get_page_count(path: str) -> int:
    return len(pymupdf.open(path))


def extract_pdf(path: str, skip_ocr: bool = True) -> ExtractResult:
    """Text-layer extraction. Pages below the text-layer threshold are
    skipped (returned as "") -- lecture PDFs that need vision OCR go
    through backfill.py's verification ladder instead, which is the only
    OCR path in the codebase."""
    doc: pymupdf.Document = pymupdf.open(path)
    producer = (doc.metadata or {}).get("producer") or ""
    office_pdf = any(s in producer for s in OFFICE_PRODUCERS)
    parts = []
    result = ExtractResult(text="", page_count=len(doc))

    # Iterating the Document object directly works at runtime, but the
    # installed type stubs don't expose __iter__ on pymupdf.Document --
    # index by page number instead so the loop type-checks.
    for i in range(1, len(doc) + 1):
        page = doc[i - 1]
        layer_text = str(page.get_text("text")).strip()

        if len(layer_text) >= config.TEXT_LAYER_MIN_CHARS and not _text_layer_suspect(layer_text, office_pdf):
            parts.append(f"--- page {i} (text layer) ---\n{layer_text}")
            result.pages.append(layer_text)
            result.pages_extracted_directly += 1
            continue

        if skip_ocr:
            result.pages.append("")
            result.pages_skipped += 1
            continue

    result.text = "\n\n".join(parts)
    return result
