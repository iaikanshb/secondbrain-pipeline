"""slice_route.py — the blank-page pixel check for one source page.

A page with no visible content gets no model call; whole_course records
it as blank. Pure read-only: renders via pymupdf, counts ink.
"""
from __future__ import annotations

from typing import Any, Dict


def is_blank_page(spec: Dict[str, Any], page: int,
                  dpi: int = 72, max_ink: float = 0.015) -> bool:
    """True when the rendered page carries no visible content.

    A page verified blank by pixels is recorded with that reason and gets
    NO model call: a slide deck's build-up frames are empty on purpose,
    and asking a model to teach an empty page invents content.
    """
    import pymupdf
    with pymupdf.open(spec["file"]) as doc:
        if not 1 <= page <= doc.page_count:
            return True
        text = doc[page - 1].get_text("text")
        text = text if isinstance(text, str) else ""
        pixmap = doc[page - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    if len(text.strip()) >= 3:
        return False          # it has words: it is not blank
    samples = pixmap.samples
    if not samples:
        return True
    ink = sum(1 for value in samples if value < 245)
    # an empty slide frame is about 0.9% of the pixels; any real content
    # (a title, a figure, a table) is well above that
    return (ink / len(samples)) < max_ink
