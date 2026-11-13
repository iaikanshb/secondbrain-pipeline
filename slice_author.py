#!/usr/bin/env python3
"""slice_author.py — the authoring entry point for the two-lecture slice.

The slice's assessment is done; the missing half is the AUTHORING: 59 of the
63 pages have no finished note to audit.  This module authors one connected
concept note per page and stages it through the accepted **protected route**
into an isolated vault, so nothing is ever written to the live vault.

The method is the accepted H1 method, kept honest:

  * the **original page image** is the ultimate source of truth and travels
    with the request;
  * the page's own **native text** (the source's own words) is supplied;
  * the client-side local inventory is supplied **when it exists** (the six
    accepted tuning pages) and is explicitly marked untrusted; the images
    win wherever they disagree;
  * the output uses the accepted H1 note schema, so the assessment, the
    comparison and the stage all speak the same language;
  * every request is accounted at the HTTP boundary by the ordinary route's
    request ledger, and the slice's own ledger holds the reservation.

The authored notes are staged with ``protected_route.stage_document`` into an
initialized, outside-vault stage root: a protected proposal, never a live
write, never a promotion, never an ownership grant.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config  # noqa: E402
import protected_route  # noqa: E402
import slice_assess  # noqa: E402
import vault_staging as vs  # noqa: E402

AUTHOR_MODEL = "gemini-flash-lite-latest"

AUTHOR_PROMPT = """You are authoring a connected concept note for EXACTLY ONE lecture
page. The ORIGINAL PAGE IMAGE accompanies this prompt and is the ULTIMATE
SOURCE OF TRUTH.

PAGE: {page_label} of {document}

CLIENT-PROVIDED PAGE INVENTORY (a prior machine extraction; UNTRUSTED and
known incomplete, and ABSENT for most pages). Where the inventory and the
image disagree, THE IMAGE WINS. Do not invent page ids, sources or symbols.

INVENTORY:
{inventory}

THE PAGE'S OWN TEXT LAYER (the source's words; may be empty for a slide):
{native_text}

Write ONE note that teaches this page:
  * a central question the page actually raises;
  * the prerequisites the reader needs (only what the page implies);
  * an explanation of what the page shows, with every symbol, number, axis
    label, curve, condition and question it contains, quoted or referred to
    precisely -- do NOT add content the page does not contain;
  * the figure observations (axes, units, ranges, curves, regions, labels)
    when the page has a figure;
  * the symbols the page defines, marked 'observed' or 'inferred';
  * the relationships the page supports, each marked 'observed' or
    'inferred', and any teaching interpretation marked 'inferred';
  * the assumptions the page makes explicit.

Answer with JSON only, in exactly this shape:
{{"notes": [{{"page_ids": ["{page_id}"], "title": "...", "central_question":
"...", "prerequisites": ["..."], "explanation": [{{"text": "..."}}],
"figure_observations": [{{"page_id": "{page_id}", "axes": [], "curves_or_objects":
[], "regions": [], "labels": []}}], "symbols": [{{"symbol": "...", "occurrence":
"observed|inferred", "meaning": "...", "meaning_source": "observed|inferred"}}],
"relationships": [{{"claim": "...", "evidence": "observed|inferred"}}],
"teaching_interpretation": [{{"claim": "...", "evidence": "inferred"}}],
"assumptions": ["..."]}}]}}"""


def _inventory_for(page_id: str) -> Optional[Dict[str, Any]]:
    """The accepted local inventory for a page, when one exists."""
    bench = os.path.join(HERE, "benchmark", "local_vlm_compare", "runs")
    if not os.path.isdir(bench):
        return None
    for name in sorted(os.listdir(bench)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(bench, name), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        blob = json.dumps(data)
        if page_id in blob and "page_id" in blob:
            return data
    return None


def _native_text(path: str, page: int) -> str:
    import pymupdf
    with pymupdf.open(path) as doc:
        if not 1 <= page <= doc.page_count:
            return ""
        text = doc[page - 1].get_text()
        return text if isinstance(text, str) else ""


def _call_gemini(prompt: str, image: bytes) -> str:
    """One authoring call through the ordinary route (accounted, fail-closed)."""
    import gemini_client
    old = config.EXTRA_GEMINI_KEYS_FILES
    old_model = config.GEMINI_MODEL
    config.EXTRA_GEMINI_KEYS_FILES = (
        *old, "/home/iaikansh/secondbrain-pipeline/gemini_keys.txt")
    config.GEMINI_MODEL = AUTHOR_MODEL
    try:
        return gemini_client.vision_call(prompt, image, "image/png")
    finally:
        config.EXTRA_GEMINI_KEYS_FILES = old
        config.GEMINI_MODEL = old_model


COMPACT_PROMPT = """You are authoring a SHORT concept note for ONE lecture page.
The ORIGINAL PAGE IMAGE is the source of truth.

PAGE: {page_label} of {document}
THE PAGE'S OWN TEXT (may be empty):
{native_text}

Write at most 250 words. Cover only what the page contains.
Answer with JSON only:
{{"notes": [{{"page_ids": ["{page_id}"], "title": "...",
"central_question": "...", "prerequisites": ["..."],
"explanation": [{{"text": "..."}}],
"figure_observations": [], "symbols": [], "relationships": [],
"teaching_interpretation": [], "assumptions": []}}]}}"""


def author_page(spec: Dict[str, Any], page: int,
                compact: bool = False) -> Optional[Dict[str, Any]]:
    """Author one page's note and return its section (or None)."""
    page_id = f"sha256:{spec['document_sha256']}:p{page:06d}"
    image = slice_assess._render_page(spec, page)
    inventory = _inventory_for(page_id)
    fields = dict(page_label=f"physical page {page}",
                  document=os.path.basename(spec["file"]),
                  inventory=json.dumps(inventory, indent=1) if inventory else "(none)",
                  native_text=_native_text(spec["file"], page)[:4000] or "(empty)",
                  page_id=page_id)
    text = _call_gemini((COMPACT_PROMPT if compact else AUTHOR_PROMPT).format(**fields),
                        image)
    data = slice_assess._extract_json(text)
    if isinstance(data, dict) and (data.get("notes") or []):
        return data["notes"][0]
    if compact:
        return None
    # the response was not parseable (truncated or empty): a SHORT retry
    # with a compact schema, and a salvage from the raw text if that fails
    text = _call_gemini(COMPACT_PROMPT.format(**fields), image)
    data = slice_assess._extract_json(text)
    if isinstance(data, dict) and (data.get("notes") or []):
        return data["notes"][0]
    if text and len(text.strip()) > 40:
        # honest salvage: the model's own words become the note body, and
        # the assessment judges it like any other note
        return {"page_ids": [page_id],
                "title": f"Source page {page} ({os.path.basename(spec['file'])})",
                "central_question": "",
                "prerequisites": [],
                "explanation": [{"text": text.strip()}],
                "figure_observations": [], "symbols": [], "relationships": [],
                "teaching_interpretation": [], "assumptions": [],
                "salvaged_from": "an unparseable authoring response"}
    return None


def stage_pages(root: str, stage_root: str, vault_root: str,
                sections: List[Dict[str, Any]],
                namespace: str = "slice") -> Dict[str, Any]:
    """Stage the authored sections as protected proposals (no live write)."""
    manifests = []
    for index, section in enumerate(sections):
        title = section.get("title") or f"Page note {index}"
        body = json.dumps(section, ensure_ascii=False, indent=1)
        candidate = {"title": title, "course": "CMM-EML-SLICE", "tags": ["slice"],
                     "source": "", "created": "2026-01-01", "status": "clean",
                     "body": body}
        manifest = protected_route.stage_document(
            source_name=section.get("source_name", "slice.pdf"),
            stage_root=stage_root,
            proposal_namespace=f"{namespace}-{index:03d}",
            notes=[candidate], vault_root=vault_root)
        manifests.append(manifest)
    return {"staged": len(manifests), "manifests": manifests}


def run(root: str = slice_assess.SLICE_ROOT, dispatch: bool = False,
        limit: Optional[int] = None,
        only_pages: Optional[List[str]] = None) -> Dict[str, Any]:
    manifest = slice_assess.load_manifest(root)
    # MERGE with what is already recorded: a run that re-authors some pages
    # must never drop the others (an earlier version did exactly that)
    authored: List[Dict[str, Any]] = []
    out = os.path.join(root, "authored.json")
    try:
        with open(out, encoding="utf-8") as handle:
            authored = list(json.load(handle))
    except (OSError, ValueError):
        authored = []
    sections_out = os.path.join(root, "authored-sections.json")
    sections: List[Dict[str, Any]] = []
    done = 0
    for spec in manifest["sources"]:
        for page in spec["pages"]:
            if limit is not None and done >= limit:
                break
            page_id = f"sha256:{spec['document_sha256']}:p{page:06d}"
            if only_pages and page_id not in only_pages:
                continue
            authored = [x for x in authored
                        if not (x.get("document") == os.path.basename(spec["file"])
                                and x.get("page") == page)]
            if not dispatch:
                authored.append({"document": os.path.basename(spec["file"]),
                                 "page": page, "status": "planned"})
                done += 1
                continue
            section = author_page(spec, page)
            done += 1
            if section is None:
                authored.append({"document": os.path.basename(spec["file"]),
                                 "page": page, "status": "no_output"})
            else:
                section["source_name"] = os.path.basename(spec["file"])
                authored.append({"document": os.path.basename(spec["file"]),
                                 "page": page, "status": "authored",
                                 "title": section.get("title")})
                sections.append(section)
            # written after EVERY page: an interrupted run keeps its work
            with open(out, "w", encoding="utf-8") as handle:
                json.dump(authored, handle, indent=1, sort_keys=True)
            with open(sections_out, "w", encoding="utf-8") as handle:
                json.dump(sections, handle, indent=1, sort_keys=True)
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(authored, handle, indent=1, sort_keys=True)
    with open(sections_out, "w", encoding="utf-8") as handle:
        json.dump(sections, handle, indent=1, sort_keys=True)
    return {"authored": authored, "count": len(authored)}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=slice_assess.SLICE_ROOT)
    parser.add_argument("--dispatch", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--only", action="append", default=None)
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.dispatch, args.limit, args.only), indent=1,
                     default=str))
