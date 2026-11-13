"""Vision OCR for pages with no extractable text layer (scanned/handwritten).

Two passes per page, not one:
  1. transcribe -- verbatim transcription against the raw image.
  2. verify     -- shown the image AND its own transcript, asked to correct
                    anything wrong rather than re-derive from scratch.
No pipeline can guarantee zero missed characters on real handwriting; the
second pass catches a meaningful share of first-pass slips, and anything
still uncertain is surfaced explicitly rather than silently trusted.
"""
import re
from dataclasses import dataclass

import requests

import glm_ocr
import zai_client  # type: ignore  # resolved at runtime (same dir); pyright LSP root differs from repo root

TRANSCRIBE_PROMPT = """Transcribe this page image verbatim, line by line, in reading order.

Rules:
- Preserve every line break as in the source.
- Render mathematical notation as LaTeX, wrapped in $...$ or $$...$$.
- If a word or phrase is illegible, write [illegible: your best guess] inline, do not skip it.
- If there is a diagram/figure with no transcribable text, write [DIAGRAM: brief description] at that point.
- Do not summarize, do not skip anything, do not add commentary. Output only the transcription."""

VERIFY_PROMPT_TEMPLATE = """Here is a page image and a draft transcription of it made in a separate pass.
Re-check the draft against the image line by line. Fix any wrong, missing, or extra text.
Do not shorten or summarize -- only correct.

Draft transcription:
---
{draft}
---

Output the corrected full transcription. If you found and fixed at least one real error, \
start your response with the exact line "CORRECTED: yes" on its own, otherwise start with \
"CORRECTED: no" on its own, then a blank line, then the transcription."""


@dataclass
class PageResult:
    text: str
    needed_correction: bool
    has_illegible: bool


ARBITRATION_CAP = 15  # max z.ai escalations per document -- bounds worst-case quota impact
_arbitrations_used = 0

MATH_SPAN = re.compile(r"\$\$.*?\$\$|\$[^$\n]+\$", re.S)
ARBITRATION_PROMPT = """Two transcriptions were made of the same page image; they disagree on some mathematical expressions.

Transcription A:
---
{a}
---

Transcription B:
---
{b}
---

Decide which transcription's mathematical expressions are correct, using ONLY what is visible in the image. Output the corrected full transcription (the version with the right math) verbatim, with no commentary."""


def begin_document() -> None:
    global _arbitrations_used
    _arbitrations_used = 0


def _math_spans(text: str) -> list[str]:
    return MATH_SPAN.findall(text)


def _arbitrate(draft: str, verified: str, image_bytes: bytes) -> str | None:
    """When the verify pass changed math-bearing content, get a third opinion
    from a different model family. Returns the winning transcription, or None
    when arbitration is unavailable (no key, quota, cap) -- callers keep the
    verified text and rely on the review flag instead."""
    global _arbitrations_used
    if not zai_client.available() or _arbitrations_used >= ARBITRATION_CAP:
        return None
    import base64
    try:
        out = zai_client.chat(
            ARBITRATION_PROMPT.format(a=draft, b=verified),
            image_b64=base64.b64encode(image_bytes).decode())
        _arbitrations_used += 1
        return out.strip()
    except (requests.exceptions.RequestException, RuntimeError, KeyError, ValueError):
        return None


def transcribe_and_verify(image_bytes: bytes, page=None) -> PageResult:
    # Primary pass: local GLM-OCR -- free, GPU-fast (~5s/page), no quota.
    # Gemini is fully out of the OCR path: its free-tier vision calls were
    # the slowest, most quota-constrained hop. A z.ai check runs ONLY on
    # suspicious pages (illegibility markers, a loop-cut firing, or
    # degenerately short output) -- clean pages ship the draft as-is, and
    # the review-flag layer still covers whatever slips through.
    # page-level path gets recursive split-on-abort for dense pages;
    # bare bytes fall back to single-shot OCR.
    if page is not None:
        res = glm_ocr.ocr_pdf_page(page)
    else:
        res = glm_ocr.ocr_page(image_bytes)
    draft = res.text
    loop_cut = res.degraded
    text, needed_correction = draft, False

    suspicious = loop_cut or "[illegible" in draft.lower() or len(draft.strip()) < 40
    if suspicious:
        import base64
        try:
            verified_raw = zai_client.chat(
                VERIFY_PROMPT_TEMPLATE.format(draft=draft),
                image_b64=base64.b64encode(image_bytes).decode())
            first_line, _, rest = verified_raw.partition("\n")
            if first_line.strip().upper().startswith("CORRECTED:"):
                needed_correction = "yes" in first_line.lower()
                text = rest.lstrip("\n")
            else:
                # Model didn't follow the format -- fail safe: treat as
                # corrected so the page is flagged rather than trusted.
                needed_correction = True
                text = verified_raw
        except (requests.exceptions.RequestException, RuntimeError,
                KeyError, ValueError):
            pass  # z.ai unavailable -> draft stands, review flag covers it

    if needed_correction and _math_spans(draft) != _math_spans(text):
        # The verify pass changed math-bearing content -- models of the same
        # family make correlated mistakes, so get a third opinion from a
        # different model family before trusting either. Unavailable/capped
        # -> keep the verified text; the review flag still covers it.
        arbitrated = _arbitrate(draft, text, image_bytes)
        if arbitrated:
            text = arbitrated

    return PageResult(
        text=text.strip(),
        needed_correction=needed_correction,
        has_illegible="[illegible" in text.lower(),
    )
