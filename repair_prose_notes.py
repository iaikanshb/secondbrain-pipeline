#!/usr/bin/env python3
"""repair_prose_notes.py - re-author the notes the assessment does not support.

The source-first assessment is the arbiter.  Every note it does not support
is re-authored from its analysis record WITH the missing items named, and
the repaired note is staged as a NEW proposal (the staged evidence is never
overwritten).  The repaired proposal then replaces the original in the
sections the assessor reads, and only the affected pages are re-assessed.

Nothing is published and the live vault is never written.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

import author_prose_notes as apn
import merge_topic_proposals as mtp

AREA = apn.AREA


def _unsupported(area: str) -> List[Dict[str, Any]]:
    """The notes that need a repair: the semantic assessment's failures AND
    the deterministic gates' findings (a figure the note does not describe,
    a source artefact it does not account for)."""
    out: List[Dict[str, Any]] = []
    path = os.path.join(area, "prose-assessment.json")
    try:
        record = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    def _as_list(value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value]
        return [str(value)]
    for page, value in sorted(record.items()):
        if value.get("verdict") != "SUPPORTED":
            out.append({"page_id": page, "verdict": value.get("verdict"),
                        "omissions": _as_list(value.get("omissions"))
                        + _as_list(value.get("contradicted")),
                        "source": "the source-first assessment"})
    # the deterministic gates speak about a PROPOSAL, not about a page: map
    # the proposal back to the pages its analysis record claims
    proposals: Dict[str, List[str]] = {}
    root = os.path.join(area, "stage", "proposals")
    for name in sorted(os.listdir(root)):
        if not name.endswith("-prose"):
            continue
        try:
            _fm, body = mtp.split_document(
                open(os.path.join(root, name[:-len("-prose")], "proposal.md"),
                     encoding="utf-8").read())
            payload = json.loads(body.strip())
        except (OSError, ValueError, IndexError):
            continue
        pages = []
        for page_id in payload.get("page_ids") or []:
            parts = str(page_id).split(":")
            if len(parts) == 3:
                pages.append(f"{parts[1][:12]}-p{int(parts[2][1:]):04d}")
        proposals[name] = pages
    for gate, file_name in (("the figure gate", "authored-figures.json"),
                            ("the destination gate",
                             "authored-destinations.json")):
        try:
            data = json.load(open(os.path.join(area, file_name),
                                  encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for note in data.get("detail") or []:
            if not note.get("problems"):
                continue
            for page in proposals.get(note["proposal_id"], []):
                out.append({"page_id": page, "verdict": "NOT SUPPORTED",
                            "omissions": list(note["problems"]),
                            "source": gate})
    return out


def _proposal_pages(area: str, proposal_id: str) -> List[str]:
    path = os.path.join(area, "stage", "proposals", proposal_id,
                        "proposal.md")
    if not os.path.exists(path):
        return []
    try:
        _fm, body = mtp.split_document(open(path, encoding="utf-8").read())
        payload = json.loads(body.strip())
    except (ValueError, IndexError):
        return []
    return payload.get("page_ids") or []


def _figure_inventory(payload: Dict[str, Any]) -> str:
    """The figures of the page with the exact words the note must quote."""
    lines: List[str] = []
    for index, figure in enumerate(payload.get("figure_observations") or [], 1):
        if isinstance(figure, str):
            lines.append(f"- figure {index}: {figure}")
            continue
        parts = [f"figure {index}"]
        for key in ("axes", "curves_or_objects", "regions", "labels"):
            value = figure.get(key)
            if not value:
                continue
            if isinstance(value, dict):
                for sub, items in value.items():
                    if items:
                        parts.append(f"{sub}: {items}")
            elif isinstance(value, (list, tuple)):
                flat = []
                for item in value:
                    if isinstance(item, dict):
                        flat.append(str(item.get("text") or item.get("label")
                                        or item))
                    else:
                        flat.append(str(item))
                if flat:
                    parts.append(f"{key}: {flat}")
            else:
                parts.append(f"{key}: {value}")
        lines.append("- " + "; ".join(parts))
    return "\n".join(lines) if lines else "(the page carries no figure)"


def _source_pages(area: str) -> Dict[str, tuple]:
    """page id -> (source file, physical page) of the course."""
    try:
        manifest = json.load(open(os.path.join(area, "course-manifest.json"),
                                  encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: Dict[str, tuple] = {}
    for source in manifest.get("sources", []):
        for page in source["pages"]:
            out["sha256:%s:p%06d" % (source["document_sha256"], page)] = (
                source["file"], page)
    return out


def _literal_text(area: str, payload: Dict[str, Any]) -> str:
    """The page's OWN text, verbatim: its titles, bullets and labels.

    The analysis record is a structured SUMMARY and does not carry them, so
    a note re-authored from the record alone DROPS content the earlier note
    had.  The literal text of the source page is what the note must keep.
    """
    pages = _source_pages(area)
    chunks: List[str] = []
    for page_id in payload.get("page_ids") or []:
        found = pages.get(page_id)
        if not found:
            continue
        path, number = found
        import slice_author
        text = slice_author._native_text(path, number)
        if text:
            chunks.append("--- %s (physical page %d) ---\n%s" % (
                os.path.basename(path), number, text[:6000]))
    return "\n\n".join(chunks)


def repair_one(area: str, proposal_id: str, omissions: List[str]) -> str:
    """Re-author one note WITH the missing items and stage it as a new proposal."""
    import vault
    # the analysis RECORD of the note (the '-prose' proposal is the prose
    # itself; its base holds the record the note is composed from)
    base = proposal_id[:-len("-prose")] if proposal_id.endswith("-prose") \
        else proposal_id
    record_path = os.path.join(area, "stage", "proposals", base,
                               "proposal.md")
    _fm, body = mtp.split_document(open(record_path, encoding="utf-8").read())
    payload = json.loads(body.strip())
    prompt = apn.PROSE_PROMPT.format(
        analysis=apn._analysis_text(payload))
    prompt += ("\n\nA PREVIOUS DRAFT OF THIS NOTE WAS ASSESSED AGAINST THE\n"
               "ORIGINAL PAGE AND THE ASSESSOR FOUND THESE ITEMS MISSING:\n"
               + "\n".join(f"- {item}" for item in omissions)
               + "\n\nTHE PAGE'S OWN TEXT, VERBATIM (its titles, bullets "
                 "and labels - the note MUST carry every one of them; do not "
                 "drop or summarise a single one):\n"
               + (_literal_text(area, payload) or "(the page has no extractable text)")
               + "\n\nTHE FIGURES OF THE PAGE, WITH THE EXACT WORDS TO USE:\n"
               + _figure_inventory(payload)
               + "\n\nWrite the note again, and INCLUDE every missing item "
                 "above, in the right section, from the analysis record AND "
                 "the page's own text above. "
                 "QUOTE every axis, label, curve and object of a figure "
                 "EXACTLY as the record writes it (the words, not a "
                 "paraphrase): a label that is not named verbatim counts as "
                 "missing.")
    prose = apn._call(prompt)
    prose = (prose or "").strip()
    if len(prose) < 120:
        return ""
    # a fresh id per attempt: a staged proposal id is immutable, so a
    # re-run must not try to replay different content under the same id
    base_id = proposal_id
    index = 1
    while os.path.exists(os.path.join(area, "stage", "proposals",
                                      f"{base_id}-r{index}")):
        index += 1
    new_id = f"{base_id}-r{index}"
    vault.stage_markdown(
        "note",
        title=payload.get("title"),
        course="CMM",
        tags=["whole-course"],
        source=payload.get("source_name") or "",
        created="2026-01-01",
        status="clean",
        body=prose,
        stage_root=os.path.join(area, "stage"),
        proposal_id=new_id)
    return new_id


def run(area: str = AREA) -> Dict[str, Any]:
    # the stage root is bound to the ISOLATED course vault: the writers must
    # point at it, never at the live vault
    import config
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    config.VAULT = os.path.join(area, "vault")
    config.NOTES = os.path.join(area, "vault", "01-Notes")
    config.PRACTICE = os.path.join(area, "vault", "04-Practice")
    config.MOCS = os.path.join(area, "vault", "05-MOCs")
    try:
        return _run(area)
    finally:
        for name, value in old.items():
            setattr(config, name, value)


def _run(area: str) -> Dict[str, Any]:
    unsupported = _unsupported(area)
    verdicts: Dict[str, Any] = {}
    try:
        verdicts = json.load(open(os.path.join(area, "prose-assessment.json"),
                                  encoding="utf-8"))
    except (OSError, ValueError):
        verdicts = {}
    record_path = os.path.join(area, "prose-repairs.json")
    try:
        record = json.load(open(record_path, encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    repaired: List[Dict[str, Any]] = []
    # group the pages by the note that carries them: a merged note covers
    # several pages and is ONE artefact, so it is re-authored once with the
    # items of all its pages (re-authoring it once per page spends a call per
    # page and leaves several replacements of the same note in the stage)
    groups: Dict[str, Dict[str, Any]] = {}
    skipped: List[str] = []
    for item in unsupported:
        page = item["page_id"]
        # a page is skipped only when it is actually SUPPORTED now: a page
        # that was repaired once and still fails must be repaired again
        # (each attempt stages a FRESH proposal id, so the evidence of every
        # attempt is kept).  The record holds one dict per page, and a
        # deterministic gate finding stands whatever the assessment says.
        current = verdicts.get(page)
        if isinstance(current, dict):
            current = current.get("verdict")
        if current == "SUPPORTED" and \
                item["source"] == "the source-first assessment":
            skipped.append(page)
            continue
        # the prose proposal whose analysis record claims this page
        target = None
        for name in sorted(os.listdir(os.path.join(area, "stage", "proposals"))):
            if not name.endswith("-prose"):
                continue
            digest, number = page.rsplit("-p", 1)
            for full in _proposal_pages(area, name[:-len("-prose")]):
                if full.split(":")[1][:12] == digest and \
                        int(full.split(":")[2].lstrip("p")) == int(number):
                    target = name
                    break
            if target:
                break
        if not target:
            skipped.append(page)
            continue
        group = groups.setdefault(target, {"pages": [], "items": []})
        if page not in group["pages"]:
            group["pages"].append(page)
        for text in item["omissions"]:
            if text not in group["items"]:
                group["items"].append(text)
    notes_repaired = 0
    for target, group in sorted(groups.items()):
        new_id = repair_one(area, target, group["items"])
        if new_id:
            notes_repaired += 1
        for page in group["pages"]:
            if not new_id:
                record[page] = {"status": "repair_failed",
                                "proposal_id": target}
                continue
            record[page] = {"status": "repaired", "proposal_id": target,
                            "repaired_proposal_id": new_id}
            repaired.append({"page_id": page, "proposal_id": target,
                             "repaired_proposal_id": new_id})
        # written per note so a crash keeps the notes already repaired
        with open(record_path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1, sort_keys=True)
    return {"unsupported": len(unsupported), "repaired": len(repaired),
            "notes_repaired": notes_repaired, "skipped": skipped,
            "detail": repaired, "record": record_path}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
