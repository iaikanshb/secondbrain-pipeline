#!/usr/bin/env python3
"""author_prose_notes.py - Phase 3 AUTHORING: compose a prose note from an
analysis record (the canonical Author contract).

The staged analysis records are the Phase 2 deliverable (the source index);
this module turns each of them into the Phase 3 authored note: real prose
with one central question, an intuitive explanation, definitions and symbols
at the point of need, mechanism/assumptions/derivation, the original figures
with their axes and labels, a worked example, the one provenance vocabulary,
the source-item destinations with a reason, and the source links.

Each authored note is STAGED as a protected proposal in the isolated course
area.  Nothing is published, the live vault is never written, and no note is
created for a blank, title-page or decorative-only page (those pages have no
analysis record and are therefore never candidates here).
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional

import config
import merge_topic_proposals as mtp

AREA = mtp.AREA
STAGE = os.path.join(AREA, "stage")
VAULT = os.path.join(AREA, "vault")
MODEL = os.environ.get("PROSE_MODEL", "gemini-flash-lite-latest")

PROSE_PROMPT = """You are AUTHORING one teaching note from a verified analysis of a
lecture page.  The analysis below is the source of truth: it was read off the
ORIGINAL page.  Do NOT invent anything that is not in it.

ANALYSIS OF THE PAGE(S):
{analysis}

Write the note as MARKDOWN PROSE (no JSON, no frontmatter), in this order and
with these headings:

## Central question
One sentence: the single question this note answers.

## Explanation
Plain prose that teaches (120-260 words).  Introduce every definition and
symbol exactly where it is needed, never as a glossary.  State the mechanism,
the assumptions it rests on and how the result follows.

## Figures
For every figure the analysis records: what it shows, its axes with their
ranges, its curves/objects and every label it carries.  If the analysis
records no figure, write "This page carries no figure."

## Worked example
One concrete example with numbers or steps, worked through.

## Where each source item went
One line per source item of the page (figure, table, formula, example),
naming the section above it went to and why.

## Sources
The source document(s) and page(s) this note was built from, as links.

Rules: no headings beyond those above; no JSON; no meta commentary; use only
what the analysis records; if the analysis records a figure label, keep the
label exactly as it is written."""


def _analysis_text(payload: Dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in payload.items()
                       if k not in ("merged_from",)}, indent=1, ensure_ascii=False)


def _call(prompt: str, image: Optional[bytes] = None) -> str:
    """One authoring call through the native Gemini endpoint.

    The free keys live in the extra key file and the native endpoint serves
    them (the OpenAI-compatible path answers 503 for these keys), so the
    call mirrors the accepted native route.
    """
    import gemini_client
    old = config.EXTRA_GEMINI_KEYS_FILES
    old_model = config.GEMINI_MODEL
    config.EXTRA_GEMINI_KEYS_FILES = (
        *old, "/home/iaikansh/secondbrain-pipeline/gemini_keys.txt")
    config.GEMINI_MODEL = MODEL
    if not getattr(config, "GEMINI_API_KEY", ""):
        # the free keys live in the extra key file: load them through the
        # client's own reader (the secret is never printed)
        keys = config.load_gemini_keys()
        if keys:
            config.GEMINI_API_KEY = keys[0]
    try:
        if image:
            return gemini_client.vision_call(prompt, image, "image/png")
        return gemini_client.text_call(prompt)
    finally:
        config.EXTRA_GEMINI_KEYS_FILES = old
        config.GEMINI_MODEL = old_model


def candidates(area: str = AREA) -> List[Dict[str, Any]]:
    """The concept targets: the analysis records (the JSON proposals)."""
    out = []
    for proposal in mtp.candidate_proposals(area):
        payload = proposal["payload"]
        if payload.get("non_note_proposal"):
            continue
        body = mtp.split_document(
            open(os.path.join(AREA, "stage", "proposals", proposal["id"],
                              "proposal.md"), encoding="utf-8").read())[1]
        if not body.strip().startswith("{"):
            continue
        out.append({"id": proposal["id"], "payload": payload,
                    "relative_path": proposal["manifest"]["relative_path"]})
    return out


def author_one(candidate: Dict[str, Any]) -> Optional[str]:
    text = _call(PROSE_PROMPT.format(
        analysis=_analysis_text(candidate["payload"])))
    text = (text or "").strip()
    if len(text) < 120:
        return None
    return text


def run(area: str = AREA, limit: int = 4, only: Optional[List[str]] = None,
        stage: bool = True) -> Dict[str, Any]:
    import vault
    targets = candidates(area)
    if only:
        targets = [t for t in targets if t["id"] in only
                   or t["relative_path"] in only]
    done_path = os.path.join(area, "prose-authored.json")
    done: Dict[str, Any] = {}
    if os.path.exists(done_path):
        done = json.load(open(done_path, encoding="utf-8"))
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    config.VAULT = VAULT
    config.NOTES = os.path.join(VAULT, "01-Notes")
    config.PRACTICE = os.path.join(VAULT, "04-Practice")
    config.MOCS = os.path.join(VAULT, "05-MOCs")
    written: List[Dict[str, Any]] = []
    try:
        for candidate in targets:
            if candidate["id"] in done:
                continue
            if len(written) >= limit:
                break
            prose = author_one(candidate)
            if not prose:
                done[candidate["id"]] = {"status": "author_failed"}
                continue
            payload = candidate["payload"]
            proposal_id = candidate["id"] + "-prose"
            if stage:
                vault.stage_markdown(
                    "note",
                    title=payload.get("title"),
                    course="CMM",
                    tags=["whole-course"],
                    source=[payload["source_name"]] if payload.get("source_name")
                    else [],
                    created="2026-01-01",
                    status="clean",
                    body=prose,
                    stage_root=os.path.join(area, "stage"),
                    proposal_id=proposal_id)
            written.append({"proposal_id": proposal_id,
                            "relative_path": candidate["relative_path"],
                            "words": len(prose.split())})
            done[candidate["id"]] = {"status": "authored",
                                     "proposal_id": proposal_id,
                                     "words": len(prose.split())}
            with open(done_path, "w", encoding="utf-8") as handle:
                json.dump(done, handle, indent=1, sort_keys=True)
    finally:
        for name, value in old.items():
            setattr(config, name, value)
    return {"candidates": len(targets), "written": len(written),
            "written_detail": written,
            "authored_total": sum(1 for v in done.values()
                                  if v.get("status") == "authored"),
            "failed": sum(1 for v in done.values()
                          if v.get("status") == "author_failed")}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    parser.add_argument("--limit", type=int, default=4)
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args()
    print(json.dumps(run(args.area, args.limit, args.only), indent=1))
