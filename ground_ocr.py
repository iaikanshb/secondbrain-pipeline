"""Grounding-time vision OCR: clean page text at citation time.

The textbook index stores raw text-layer extraction because that's what
FTS5 keyword retrieval needs (prose is clean; retrieval quality is
unharmed by scrambled equations). But when a note is actually grounded
against specific textbook pages, the excerpt flowing into the note should
be the *clean* version -- so those cited pages are re-extracted with
vision OCR at the moment of citation, and pages that never get cited
never cost anything. Cost scales with actual usage, not page count.

Model resolution: GROUNDING_OCR_MODEL env var, defaulting to the local
glm-ocr (free, no quota). Post-backfill, cloud
model via the env var; the standing pipeline uses the local default.

Any failure (missing PDF, Ollama down, degenerate output) returns None
and the caller falls back to the raw text-layer excerpt -- grounding is
never blocked by this layer.
"""
import os

import requests

import config
import glm_ocr

_OLLAMA_CHAT = "http://localhost:11434/api/chat"

# Degenerate-output floor: same spirit as ocr.py's suspicion gate. A real
# textbook page transcribes to hundreds of chars; anything under this is
# a model failure, not a page feature.
_MIN_CHARS = 40

_VISION_PROMPT = ("Transcribe this page verbatim, preserving all mathematical "
                  "notation as LaTeX. Output only the transcription.")


def _strip_fences(text: str) -> str:
    """Cloud models like to wrap transcriptions in ```latex fences; strip a
    single wrapping fence pair if present."""
    t = text.strip()
    if t.startswith("```"):
        first_nl = t.find("\n")
        if first_nl != -1 and t.rstrip().endswith("```"):
            return t[first_nl + 1: t.rstrip().rfind("```")].strip()
    return t


def _ocr_chat(png: bytes, model: str, prompt: "str | None" = None) -> str:
    """Vision via /api/chat -- cloud-hosted Ollama models reject images on
    /api/generate, so any non-local model goes through chat.

    The caller's prompt is FORWARDED: a role may ask for something else
    than a verbatim transcription (an arbitration question, a figure
    description), and silently replacing it with the fixed transcription
    prompt silently changed the meaning of the call.  Without an explicit
    prompt the legacy transcription prompt is used.
    """
    resp = requests.post(_OLLAMA_CHAT, json={
        "model": model,
        "messages": [{"role": "user",
                      "content": prompt if prompt else _VISION_PROMPT,
                      "images": [__import__("base64").b64encode(png).decode()]}],
        "stream": False,
        "options": {"num_ctx": 16384},
    }, timeout=900)
    resp.raise_for_status()
    return _strip_fences(resp.json()["message"]["content"])

_MEMO: dict[tuple[str, int], str | None] = {}


def clean_page_text(book: str, page: int) -> "str | None":
    """Vision-OCR one page of one archived source. Returns None on any
    failure; callers fall back to the indexed text-layer excerpt."""
    key = (book, page)
    if key in _MEMO:
        return _MEMO[key]

    text: str | None = None
    path = os.path.join(config.RESOURCES, book)
    if os.path.exists(path):
        try:
            import pymupdf

            doc = pymupdf.open(path)
            if 1 <= page <= doc.page_count:
                pg = doc[page - 1]
                text_layer = pg.get_text()
                if os.environ.get("GROUNDING_OCR_PROVIDER") == "local":
                    # local glm-ocr, recursive split-on-abort
                    res = glm_ocr.ocr_pdf_page(pg)
                    out = res.text
                else:
                    # default: cloud vision via providers.py toggle
                    # (ROLES["grounding"], default z.ai glm-5.3-flash)
                    import providers
                    out = providers.vision(
                        "grounding", _VISION_PROMPT,
                        pg.get_pixmap(dpi=250).tobytes("png"))
                if out and len(out.strip()) >= _MIN_CHARS:
                    text = out
                    # Early-stop guard: small local OCR models can fall
                    # silent partway through a dense page (EOS quirk --
                    # silence, not repetition, so loop-cut can't catch it).
                    # If the text layer is substantial and the vision pass
                    # captured far less of the page, prefer the text layer:
                    # a longer raw excerpt beats a cleaner partial one.
                    if len(text_layer) >= _MIN_CHARS and len(out) < 0.5 * len(text_layer):
                        text = None
        except Exception:
            text = None

    _MEMO[key] = text
    return text
