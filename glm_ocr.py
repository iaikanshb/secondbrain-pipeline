"""Local GLM-OCR backend (Ollama) -- primary page transcriber.

VRAM discipline: every request carries keep_alive="1h". The model loads
into VRAM on the first page of an ingest run and is unloaded explicitly at
ingest end (unload(), in ingest.py's try/finally).

Verification policy (post-calibration, 2026-09-19):

* Completeness is judged by count-aware coverage recall against the page's
  text layer -- never by done_reason. glm-ocr's 4096-token context fills
  with the page image itself, so done_reason="length" fires even on
  complete transcriptions; it is captured and ignored.
* Cleanup (_cut_loop, fence repair) is conservative: a single repeated
  line is NOT evidence of a generation loop. Content is trimmed only when
  a whole trailing block verifiably repeats; when cleanup fires, the raw
  output is retained on the result for audit.
* Splitting (top/bottom halves, quarters max) happens ONLY on the
  known image-dependent repeat-guard failure (identified from the actual
  server response) -- never on auth/model/invalid-request errors (those
  surface), and never on connection problems (bounded same-input retry,
  then the caller falls back; a downed server must not recurse).
* Coverage does not measure formula correctness: missing equations or
  corrupted source text can escape it. Low coverage / unverified pages
  must reach the review list downstream.
"""
import contextlib
from dataclasses import dataclass, field

import requests
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import HTTPError
from requests.exceptions import Timeout as RequestsTimeout

OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL = "glm-ocr"
PROMPT = "Text Recognition:"
# Run-lifetime: the model loads on ingest start (warmup()) and unloads at
# ingest end (unload(), in ingest.py's try/finally). The long keep_alive
# keeps it warm across every document in one run; the final unload is what
# releases VRAM -- never rely on the idle timeout to do that promptly.
KEEP_ALIVE = "1h"
NUM_PREDICT = 1500
TIMEOUT = 560
_CONN_RETRIES = 2  # bounded same-input retries for transport errors


class OcrUnavailable(Exception):
    """Ollama unreachable or persistently failing at transport level.
    Callers must NOT recurse/split on this; fall back or leave retryable."""


@dataclass
class OcrResult:
    """Per-page OCR assessment. `reasons` entries starting with 'repair:'
    are provenance (routine, do not alarm); anything else is an unresolved
    review condition. `raw` is retained only when cleanup modified the
    output, so destructive cleanup stays auditable."""
    text: str = ""
    degraded: bool = False
    coverage: float | None = None
    reasons: list[str] = field(default_factory=list)
    unverified: bool = False  # coverage is None: completeness not assessed
    raw: str | None = None


def warmup() -> None:
    """Load the model into VRAM ahead of the first page (call once at
    ingest start). num_predict=1: a load probe, not a generation."""
    r = requests.post(OLLAMA_URL, json={
        "model": MODEL, "prompt": " ", "keep_alive": KEEP_ALIVE,
        "options": {"num_predict": 1}}, timeout=120)
    r.raise_for_status()


def unload() -> None:
    """Best-effort immediate unload -- call at the end of an ingest run so
    VRAM is free even if the last page was loaded with a keep_alive."""
    # Best-effort by contract: any transport failure here must not fail an
    # otherwise-successful ingest run.
    with contextlib.suppress(requests.exceptions.RequestException):
        requests.post(OLLAMA_URL, json={
            "model": MODEL, "keep_alive": 0}, timeout=10)


# ---- cleanup: conservative, auditable ------------------------------------

def _repeat_block_start(lines: list[str], min_line_len: int) -> "tuple[int, list[str]] | None":
    """(index, block) where a trailing repeated BLOCK begins, or None.

    A single repeated line is not evidence of a loop (tables, running
    heads and template lines legitimately repeat). Trim only when the
    lines from the candidate index to the first repeat re-occur verbatim
    after that point -- i.e. the tail is a repeated block, the classic
    whole-page-re-run degeneration this model actually produces."""
    seen: dict[str, int] = {}
    n = len(lines)
    for i, line in enumerate(lines):
        key = line.strip()
        if len(key) < min_line_len:
            continue
        j = seen.get(key)
        if j is not None:
            block_len = i - j
            if i + block_len <= n and lines[j:i] == lines[i:i + block_len]:
                return i, list(lines[j:i])  # verified: the block repeats fully after itself
        if key not in seen:
            seen[key] = i
    return None


def _tail_is_pure_repetition(lines: list[str], start: int,
                             block: list[str]) -> bool:
    """True when EVERYTHING after ``start`` is a repetition of ``block``.

    A generation degeneration repeats the same block to the very end.  A
    page that merely CONTAINS a repeated block -- mirrored diagram labels,
    a repeated header plus its own unique content -- still has unique
    content after it.  Cutting that suffix would silently delete real
    content, so the cleanup keeps everything instead.
    """
    if not block:
        return False
    tail = list(lines[start:])
    while tail and not tail[-1].strip():
        tail.pop()  # trailing blank lines are not content
    if not tail or len(tail) % len(block) != 0:
        return False
    for offset in range(0, len(tail), len(block)):
        if tail[offset:offset + len(block)] != block:
            return False
    return True


def _strip_orphan_fence(text: str) -> tuple[str, bool]:
    """If an unmatched Markdown fence survives (cut mid-block), remove only
    the dangling fence line itself -- never the enclosed transcription."""
    if text.count("```") % 2 == 0:
        return text, False
    lines = text.split("\n")
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip().startswith("```"):
            del lines[i]
            break
    return "\n".join(lines).strip(), True


def cleanup(raw: str) -> tuple[str, list[str], str | None]:
    """Conservative cleanup of raw OCR output.

    Returns (text, reasons, raw_kept). Content is trimmed only on verified
    repeated-block evidence; ambiguous cases keep the (possibly duplicated)
    content and record a review reason. raw_kept is set whenever cleanup
    modified anything, for audit."""
    reasons: list[str] = []
    kept_raw: str | None = None
    lines = raw.split("\n")
    repeat = _repeat_block_start(lines, min_line_len=15)
    if repeat is not None:
        i, block = repeat
        if not _tail_is_pure_repetition(lines, i, block):
            # A repeated block with UNIQUE content after it is not a
            # degeneration (the 8cfb2f9 mirrored-label case): keep
            # everything and say so instead of deleting the unique suffix.
            text = raw.strip()
            kept_raw = raw
            reasons.append(
                "review: repeated block with a unique suffix, full raw "
                "content kept")
        else:
            text = "\n".join(lines[:i]).strip()
            kept_raw = raw
            if len(text) >= 200:
                reasons.append("repair: loop-cut applied (verified repeated block)")
            else:  # the cut would leave very little -- suspicious, keep it all
                text = raw.strip()
                reasons.append(
                    "review: possible generation loop, full raw content kept")
    else:
        text = raw.strip()
    text, fenced = _strip_orphan_fence(text)
    if fenced:
        # a stray fence line is markup noise, not content; enclosed text
        # between surviving fences is untouched
        reasons.append("repair: removed unmatched fence line")
        kept_raw = kept_raw if kept_raw is not None else raw
    if not reasons:
        return text, reasons, None
    return text, reasons, kept_raw


# ---- transport ------------------------------------------------------------

def _repeat_guard_aborted(err: HTTPError) -> bool:
    """True only for the known image-dependent repeat-guard failure."""
    resp = getattr(err, "response", None)
    body = (resp.text or "") if resp is not None else ""
    low = body.lower()
    return "token repeat limit" in low or ("repeat" in low and "abort" in low)


def _ocr_once(image_bytes: bytes) -> str:
    """Single OCR attempt; returns raw text. Raises HTTPError with the
    server response attached (see _repeat_guard_aborted) for HTTP errors,
    OcrUnavailable for persistent transport failure."""
    import base64
    r = requests.post(OLLAMA_URL, json={
        "model": MODEL,
        "prompt": PROMPT,
        "images": [base64.b64encode(image_bytes).decode()],
        "keep_alive": KEEP_ALIVE,
        "stream": False,
        "options": {"num_predict": NUM_PREDICT},
    }, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()["response"]


def _ocr_attempt(image_bytes: bytes) -> str:
    """_ocr_once with a bounded same-input retry for transport errors.
    Persistent unavailability raises OcrUnavailable (callers must not
    recurse/split on it)."""
    last: Exception | None = None
    for _ in range(_CONN_RETRIES):
        try:
            return _ocr_once(image_bytes)
        except (RequestsConnectionError, RequestsTimeout) as e:
            last = e
    raise OcrUnavailable(f"transport failed after {_CONN_RETRIES} attempts: {last}")


# ---- verification: measured, not shape-guessed ---------------------------

COV_ACCEPT = 0.60   # min token recall vs the text layer to accept a page
                    # (user-set: 0.75 flagged too much on slide-sized text)
MAX_DEPTH = 2       # split depth cap (quarters); deeper = flag, don't shred


def _fold(text: str) -> str:
    """Fold non-ASCII (greek, math alphanumerics) to ascii words so the OCR
    output's LaTeX and the text layer's glyphs (Sigma, script-S) tokenize
    identically."""
    import unicodedata
    out = []
    for ch in text:
        if ch.isascii():
            out.append(ch)
            continue
        with contextlib.suppress(ValueError):
            name = unicodedata.name(ch)
            out.append(f" {name.split()[-1].lower()} ")
    return "".join(out)


def coverage_recall(text: str, text_layer: str) -> float | None:
    """Count-aware token recall of the OCR output against the text layer:
    min(ref_count, ocr_count) summed over token types, over total ref
    tokens. Counts (not sets) matter -- a transcript that drops the last
    third of a page must fail even when vocabulary repeats. None when the
    text layer is too sparse to be a reference (titles, dividers).
    NOTE: coverage measures content presence, not formula correctness --
    missing equations or corrupted source text can escape it."""
    import re
    from collections import Counter
    ref = Counter(re.findall(r"[a-z]{2,}", _fold(text_layer.lower())))
    if sum(ref.values()) < 40:  # need a real reference (~200+ chars)
        return None
    have = Counter(re.findall(r"[a-z]{2,}", _fold(text.lower())))
    return sum(min(c, have[t]) for t, c in ref.items()) / sum(ref.values())


def token_overlap(a: str, b: str) -> float:
    """Set-overlap coefficient |shared| / min(|a|,|b|) over alpha tokens.
    Dual-model agreement for SHORT texts (slides) where coverage_recall's
    40-token reference floor returns None and count-based recall is noise.
    Order-insensitive and count-free by design: two transcriptions of the
    same short slide share nearly all their word types; uncorrelated
    failures (loops, hallucinated descriptions) share near none."""
    import re
    ta = set(re.findall(r"[a-z]{2,}", _fold(a.lower())))
    tb = set(re.findall(r"[a-z]{2,}", _fold(b.lower())))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


# ---- the ladder ------------------------------------------------------------

def ocr_pdf_page(page, dpi: int = 200, final: bool = False,
                 text_layer: str | None = None) -> OcrResult:
    """OCR a pymupdf page: complete page first, split to halves then
    quarters (MAX_DEPTH) only on the verified repeat-guard failure.
    dpi 200 default: at 250 the page image consumes so much of the model's
    4096 context that output truncates near-empty.

    done_reason is deliberately ignored: 'length' fires on complete output
    (context fills with image tokens); coverage is the completeness test.
    Splitting never discards a recovered attempt: pieces stitch, and a
    piece that fails at max depth is recorded as a review reason, never
    silently omitted.

    Returns OcrResult; final=True unloads the model immediately."""
    reasons: list[str] = []
    raws: list[str] = []
    try:
        text = _ocr_clip(page, None, dpi, 0, reasons, raws)
        result = OcrResult(text=text, reasons=reasons)
    except OcrUnavailable as e:
        result = OcrResult(
            text="", degraded=True, unverified=text_layer is not None,
            reasons=[f"review: ocr unavailable, page retryable ({e})"])
    _finalize(result, text_layer, raws)
    if final:
        unload()
    return result


def _finalize(result: OcrResult, text_layer: str | None, raws: list[str]) -> None:
    """Attach raw (when cleanup kept any), coverage, and derive the final
    degraded/review state. Review reasons are unresolved conditions;
    'repair:' reasons are provenance. degraded = review conditions OR
    substantive repairs (loop-cut, split) -- those pages are lower
    confidence and belong in arbitration -- while cosmetic repairs (fence
    line removal) do not degrade."""
    if raws:
        result.raw = "\n\n=== raw attempt ===\n\n".join(raws)
    if text_layer is not None:
        result.coverage = coverage_recall(result.text, text_layer)
        if result.coverage is None:
            result.unverified = True
            result.reasons.append(
                "review: completeness unverified (sparse/no text layer)")
        elif result.coverage < COV_ACCEPT:
            result.reasons.append(
                f"review: low coverage {result.coverage:.0%} vs text layer")
    result.degraded = (
        any(r.startswith("review:") for r in result.reasons)
        or any(r.startswith("repair:") and "fence" not in r
               for r in result.reasons))


def _ocr_clip(page, clip, dpi: int, depth: int,
              reasons: list[str], raws: list[str]) -> str:
    import pymupdf

    pix = page.get_pixmap(dpi=dpi, clip=clip)
    try:
        raw = _ocr_attempt(pix.tobytes("png"))
    except HTTPError as err:
        if not _repeat_guard_aborted(err):
            raise  # auth / model missing / invalid request: surface
        text = ""  # verified repeat-guard abort: the one splittable failure
    else:
        text, creasons, kept = cleanup(raw)
        if kept is not None:
            raws.append(kept)
        reasons.extend(creasons)
        return text
    # Split -- only reached on the verified repeat-guard failure.
    if depth >= MAX_DEPTH:
        label = "full page" if depth == 0 else f"piece at depth {depth}"
        reasons.append(f"review: repeat-guard abort unresolved ({label})")
        return text
    reasons.append("repair: split applied (verified repeat-guard abort)")
    rect = clip if clip is not None else page.rect
    mid = (rect.y0 + rect.y1) / 2
    top_rect = pymupdf.Rect(rect.x0, rect.y0, rect.x1, mid)
    bot_rect = pymupdf.Rect(rect.x0, mid, rect.x1, rect.y1)
    out = []
    for k, part in enumerate((top_rect, bot_rect), 1):
        t = _ocr_clip(page, part, dpi, depth + 1, reasons, raws)
        if t:
            out.append(t)
        else:
            reasons.append(
                f"review: split piece {k} (depth {depth + 1}) produced no text")
    return "\n\n".join(out)


def ocr_page(image_bytes: bytes, final: bool = False) -> OcrResult:
    """Bytes-path twin of ocr_pdf_page for pre-rendered images: same
    triggers, same conservatism, same result shape."""
    reasons: list[str] = []
    try:
        raw = _ocr_attempt(image_bytes)
    except OcrUnavailable as e:
        result = OcrResult(text="", degraded=True, unverified=True,
                           reasons=[f"review: ocr unavailable, page retryable ({e})"])
    except HTTPError as err:
        _require_repeat_guard(err)
        reasons.append("review: repeat-guard abort on whole image")
        top, bot = _split_png_vertical(image_bytes)
        parts = []
        for k, half in enumerate((top, bot), 1):
            r = ocr_page(half)
            reasons.extend(r.reasons)
            if r.text:
                parts.append(r.text)
            else:
                reasons.append(f"review: split piece {k} produced no text")
        result = OcrResult(text="\n\n".join(parts), reasons=reasons)
    else:
        text, creasons, kept = cleanup(raw)
        reasons.extend(creasons)
        result = OcrResult(text=text, reasons=reasons, raw=kept)
    result.degraded = any(r.startswith("review:") for r in result.reasons)
    if final:
        unload()
    return result


def _require_repeat_guard(err: HTTPError) -> None:
    """Re-raise unless the HTTP error is the known splittable failure."""
    if not _repeat_guard_aborted(err):
        raise err


def _split_png_vertical(png: bytes) -> tuple[bytes, bytes]:
    """Cut a PNG page into top/bottom halves (PNG, lossless, no re-encode
    quality loss). Pixmap can't construct directly from bytes in this
    pymupdf version, so round-trip through a temp file."""
    import os
    import tempfile

    import pymupdf
    fd, tmp = tempfile.mkstemp(suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(png)
        pix = pymupdf.Pixmap(tmp)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    w, h = pix.width, pix.height
    top = pymupdf.Pixmap(pix, pymupdf.IRect(0, 0, w, h // 2))
    bot = pymupdf.Pixmap(pix, pymupdf.IRect(0, h // 2, w, h))
    return top.tobytes("png"), bot.tobytes("png")
