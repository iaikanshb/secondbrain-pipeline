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
                        "omissions": _as_list(value.get("omissions")),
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
               + "\n\nWrite the note again, and INCLUDE every missing item "
                 "above, in the right section, from the analysis record only.")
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
        source=[payload["source_name"]] if payload.get("source_name") else [],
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
    record_path = os.path.join(area, "prose-repairs.json")
    try:
        record = json.load(open(record_path, encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    repaired: List[Dict[str, Any]] = []
    for item in unsupported:
        page = item["page_id"]
        if record.get(page, {}).get("status") == "repaired":
            continue          # already repaired: its evidence stands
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
            continue
        new_id = repair_one(area, target, item["omissions"])
        if not new_id:
            record[page] = {"status": "repair_failed", "proposal_id": target}
            continue
        record[page] = {"status": "repaired", "proposal_id": target,
                        "repaired_proposal_id": new_id}
        repaired.append({"page_id": page, "proposal_id": target,
                         "repaired_proposal_id": new_id})
        with open(record_path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1, sort_keys=True)
    return {"unsupported": len(unsupported), "repaired": len(repaired),
            "detail": repaired, "record": record_path}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
