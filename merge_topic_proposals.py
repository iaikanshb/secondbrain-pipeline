#!/usr/bin/env python3
"""merge_topic_proposals.py - merge the competing per-page proposals of one
topic into ONE proposal per target path (isolated course area only).

The course authors one note per PAGE.  Several pages often teach the same
topic, so several staged proposals carry the SAME target path (34 such
groups in the CMM course).  Published as they stand, the last publish would
silently replace the others and the other pages' teaching content would be
lost.

This module merges the competing proposals of one target into a single new
proposal:

  * every per-page block is KEPT and carries its page label,
  * the prerequisites/symbols/relationships/assumptions are concatenated
    (exact duplicates removed, the first occurrence keeps its place),
  * the provenance of every component (proposal id, source document, page
    ids, central question) is recorded in the merged payload.

It never writes the live vault, never promotes and never deletes a staged
proposal: the component proposals stay in the stage as evidence and the
merged proposal carries a NEW proposal id.  The merges are recorded in
``merges.json`` so the promotion preview can skip the components.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
from typing import Any, Dict, List, Tuple

import config
import vault

AREA = os.environ.get(
    "COURSE_AREA",
    "/home/iaikansh/.local/state/secondbrain-development/whole-course")
STAGE = os.path.join(AREA, "stage")
ISOLATED_VAULT = os.path.join(AREA, "vault")
COURSE = "CMM"

LIST_FIELDS = ("figure_observations", "symbols", "relationships",
               "teaching_interpretation")


def _read(path: str) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _item_texts(value: Any, description: bool = True) -> list[str]:
    """The label/description texts of one field's items.

    With description=False, an item's 'description' is narration about the
    object, not a label the note must name, and is skipped.  The analysis
    records are model output, so an item may also be a stringified list, a
    nested list, or a dict whose only key names the object ('axis: time (ms)').
    """
    items = value if isinstance(value, (list, tuple)) else [value]
    keys = (("label", "text", "label_text") if not description else
            ("label", "text", "label_text", "description"))
    texts: list[str] = []
    for item in items:
        if isinstance(item, str):
            text = item.strip()
            if not text:
                continue
            if text[0] in "[{" and text[-1] in "]}":
                try:
                    nested = ast.literal_eval(text)
                except (ValueError, SyntaxError):
                    nested = None
                if isinstance(nested, (list, tuple, dict)):
                    texts.extend(_item_texts(nested, description))
                    continue
            texts.append(text)
        elif isinstance(item, (list, tuple)):
            texts.extend(_item_texts(item, description))
        elif isinstance(item, dict):
            found = [item[key] for key in keys
                     if isinstance(item.get(key), str) and item[key].strip()]
            if found:
                texts.extend(found)
            else:
                # an object described by its own key ('axis', 'curve', ...)
                texts.extend(text.strip() for text in item.values()
                             if isinstance(text, str) and text.strip())
    return texts


def _is_deck_marker(text: str) -> bool:
    """A slide's own number ('L6', 'Lecture 7') is not a figure label."""
    return re.fullmatch(r"(?i)(?:l|lecture)\s*\d+", text.strip()) is not None


def _label_is_only_a_deck_marker(text: str) -> bool:
    """The vision model often describes a slide number in a sentence."""
    quoted = re.findall(r"['\"]([^'\"]{1,40})['\"]", text)
    if quoted:
        return all(_is_deck_marker(part) for part in quoted)
    return _is_deck_marker(text)


def _label_items(value: Any) -> list[str]:
    """The label texts that describe something other than the deck number.

    An item whose own short label ('L7') is the deck number says nothing
    about a figure, whatever its description adds.
    """
    items = value if isinstance(value, (list, tuple)) else [value]
    texts: list[str] = []
    for item in items:
        if isinstance(item, dict):
            short = [item[key] for key in ("label", "text", "label_text")
                     if isinstance(item.get(key), str) and item[key].strip()]
            if short and all(_is_deck_marker(part) for part in short):
                continue
        texts.extend(_item_texts(item))
    return texts


def figure_carries_content(observation: Any) -> bool:
    """True only when the observation carries figure content.

    An entry with just a page_id and empty lists describes a page with no
    figure at all; so does a page whose only 'label' is the deck number.
    """
    if isinstance(observation, str):
        return bool(observation.strip())
    if not isinstance(observation, dict):
        return False
    if any(_item_texts(observation.get(field))
           for field in ("axes", "curves_or_objects", "regions")):
        return True
    return any(not _label_is_only_a_deck_marker(text)
               for text in _label_items(observation.get("labels")))


def figure_label_texts(observation: Any) -> list[str]:
    """The quotable label texts of a figure observation."""
    if isinstance(observation, str):
        return [observation] if observation.strip() else []
    if not isinstance(observation, dict):
        return []
    texts: list[str] = []
    for field in ("labels", "curves_or_objects", "regions"):
        texts.extend(_item_texts(observation.get(field),
                                 description=field == "labels"))
    return [text for text in texts if not _is_deck_marker(text)]


def figure_label_named(section_text: str, label: str) -> bool:
    """Does the note's Figures section name this label?

    A short label must appear as written.  A caption-like label (the vision
    model sometimes writes a sentence instead of a label) is named when most
    of its words appear: quoting the whole sentence verbatim is not a
    reasonable contract.
    """
    text = section_text.lower()
    if label.lower() in text:
        return True
    words = [word for word in re.findall(r"[a-z0-9]+", label.lower())
             if len(word) > 3]
    if len(words) < 3:
        return False
    return sum(1 for word in words if word in text) / len(words) >= 0.6


def split_document(text: str) -> Tuple[str, str]:
    """Split a staged proposal into its frontmatter and its body.

    The body may itself contain '---', so the frontmatter ends at the next
    LINE that is exactly '---' (never at the first '---' inside the body).
    """
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                return "\n".join(lines[1:index]), "\n".join(lines[index + 1:])
    return "", text


def _proposals() -> List[Dict[str, Any]]:
    """The staged proposals of the course area."""
    root = os.path.join(STAGE, "proposals")
    out = []
    for name in sorted(os.listdir(root)):
        manifest_path = os.path.join(root, name, "manifest.json")
        body_path = os.path.join(root, name, "proposal.md")
        if not (os.path.exists(manifest_path) and os.path.exists(body_path)):
            continue
        manifest = _read(manifest_path)
        with open(body_path, encoding="utf-8") as handle:
            text = handle.read()
        _frontmatter, body = split_document(text)
        try:
            payload = json.loads(body.strip())
        except ValueError:
            # not a note payload (a study map): it is a proposal, but it is
            # never merged with a note and never carries page ids
            payload = {"title": manifest.get("title"), "page_ids": [],
                       "source_name": manifest.get("source"),
                       "non_note_proposal": True}
        out.append({"id": name, "manifest": manifest, "payload": payload})
    return out

def superseded_proposal_ids(area: str = AREA) -> set:
    """The proposals that a REPAIR replaced (evidence, not candidates).

    A repair record names the page and the NEW proposal that carries the
    repaired content.  The LAST proposal recorded for a page is the
    candidate; the original proposal of that page and every intermediate
    repair are superseded and stay in the stage as evidence.
    """
    records: List[Dict[str, Any]] = []
    for name in ("repairs.json", "repairs-2.json", "repairs-3.json"):
        try:
            records.extend(json.load(open(os.path.join(area, name),
                                          encoding="utf-8")))
        except (OSError, ValueError):
            continue
    superseded: set = set()
    latest: Dict[str, str] = {}
    for record in records:
        if record.get("status") != "repaired":
            continue
        page = record.get("page_id")
        proposal_id = record.get("proposal_id")
        if not isinstance(page, str) or not isinstance(proposal_id, str):
            continue
        if page in latest:
            superseded.add(latest[page])
        latest[page] = proposal_id
        superseded.add(_original_proposal_id(page))
    return superseded


def _original_proposal_id(page_id: str) -> str:
    """'3e1a854b076d-p0026' -> the proposal id the course authored for it."""
    try:
        digest, page = page_id.rsplit("-p", 1)
        return f"{COURSE}-{digest[:8]}-{int(page):03d}-000"
    except (ValueError, TypeError):
        return page_id


def blank_page_ids(area: str = AREA) -> set:
    """The page ids recorded as carrying no teachable content."""
    try:
        manifest = json.load(open(os.path.join(area, "course-manifest.json"),
                                  encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    by_key: Dict[str, str] = {}
    for source in manifest.get("sources", []):
        name = os.path.basename(source["file"])
        for page in source["pages"]:
            by_key[f"{name} p{page}"] = "sha256:%s:p%06d" % (
                source["document_sha256"], page)
    out: set = set()
    try:
        decisions = json.load(open(os.path.join(area, "page-decisions.json"),
                                   encoding="utf-8"))
    except (OSError, ValueError):
        return out
    for record in decisions.get("blank_pages") or []:
        key = f"{record['document']} p{record['page']}"
        out.add(by_key.get(key, key))
    return out


def void_proposal_ids(proposals: List[Dict[str, Any]],
                      blank_ids: set) -> set:
    """The proposals whose every page is recorded as carrying no content."""
    out: set = set()
    for proposal in proposals:
        pages = proposal["payload"].get("page_ids") or []
        if pages and all(page in blank_ids for page in pages):
            out.add(proposal["id"])
    return out


def candidate_proposals(area: str = AREA) -> List[Dict[str, Any]]:
    """The staged proposals that are promotion candidates: not a blank page,
    not superseded by a repair and not merged away into a topic note."""
    proposals = _proposals()
    void = void_proposal_ids(proposals, blank_page_ids(area))
    superseded = superseded_proposal_ids(area)
    components = component_proposal_ids(merge_records(area))
    return [proposal for proposal in proposals
            if proposal["id"] not in void
            and proposal["id"] not in superseded
            and proposal["id"] not in components]


def merge_records(area: str = AREA) -> Dict[str, Any]:
    """The merges recorded by this module (the components it replaced)."""
    try:
        data = json.load(open(os.path.join(area, "merges.json"),
                              encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("merges") or {}


def component_proposal_ids(merges: Dict[str, Any]) -> set:
    """The component proposals that a merged proposal replaced."""
    out: set = set()
    for record in merges.values():
        out.update(record.get("component_proposal_ids") or [])
    return out


def _page_id(page_id: str) -> str:
    """'sha256:...:p000021' -> 'p000021'."""
    return page_id.rsplit(":", 1)[-1]


def _page_number(page_id: str) -> int:
    try:
        return int(_page_id(page_id).lstrip("p"))
    except ValueError:
        return 0


def _label(payload: Dict[str, Any]) -> str:
    """The human page label of one component, e.g. 'CMM_L5.pdf p021'."""
    source = payload.get("source_name") or ""
    pages = sorted(_page_number(pid) for pid in payload.get("page_ids") or [])
    if not pages:
        return source
    if len(pages) == 1:
        return f"{source} p{pages[0]:03d}"
    return f"{source} p{pages[0]:03d}-{pages[-1]:03d}"


def _dedup(items: List[Any]) -> List[Any]:
    seen = set()
    out = []
    for item in items:
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _merge_payloads(components: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge the payloads of the competing proposals of ONE target."""
    ordered = sorted(components, key=lambda c: (
        c["payload"].get("source_name") or "",
        min([_page_number(p) for p in c["payload"].get("page_ids") or []]
            or [0])))
    merged: Dict[str, Any] = {}
    page_ids: List[str] = []
    for component in ordered:
        page_ids.extend(component["payload"].get("page_ids") or [])
    merged["page_ids"] = sorted(set(page_ids))
    merged["title"] = ordered[0]["payload"].get("title")
    merged["central_question"] = ordered[0]["payload"].get("central_question")
    merged["prerequisites"] = _dedup(
        [item for component in ordered
         for item in (component["payload"].get("prerequisites") or [])])
    explanation = []
    for component in ordered:
        label = _label(component["payload"])
        for item in component["payload"].get("explanation") or []:
            text = item.get("text", "") if isinstance(item, dict) else str(item)
            explanation.append({"text": f"[{label}] {text}"})
    merged["explanation"] = explanation
    for field in LIST_FIELDS:
        merged[field] = _dedup(
            [item for component in ordered
             for item in (component["payload"].get(field) or [])])
    merged["assumptions"] = _dedup(
        [item for component in ordered
         for item in (component["payload"].get("assumptions") or [])])
    merged["source_name"] = ordered[0]["payload"].get("source_name")
    merged["merged_from"] = [
        {"proposal_id": component["id"],
         "source_name": component["payload"].get("source_name"),
         "page_ids": component["payload"].get("page_ids") or [],
         "central_question": component["payload"].get("central_question")}
        for component in ordered]
    return merged


def _proposal_id(relative_path: str) -> str:
    digest = hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:8]
    return f"{COURSE}-merge-{digest}-000"


def run(area: str = AREA, stage_root: str = STAGE,
        vault_root: str = ISOLATED_VAULT) -> Dict[str, Any]:
    """Merge every target path that carries more than one live proposal."""
    proposals = _proposals()
    void = void_proposal_ids(proposals, blank_page_ids(area))
    superseded = superseded_proposal_ids(area)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for proposal in proposals:
        if proposal["id"] in void or proposal["id"] in superseded:
            continue          # a blank page or a replaced repair: evidence
        groups.setdefault(proposal["manifest"]["relative_path"], []).append(
            proposal)
    merges: Dict[str, Any] = {}
    staged = []
    for relative, components in sorted(groups.items()):
        if len(components) < 2:
            continue
        merged_payload = _merge_payloads(components)
        sources = sorted({c["payload"].get("source_name") for c in components
                          if c["payload"].get("source_name")})
        tags = sorted({tag for c in components
                       for tag in (c["manifest"].get("tags") or [])})
        proposal_id = _proposal_id(relative)
        old = {name: getattr(config, name)
               for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
        config.VAULT = vault_root
        config.NOTES = os.path.join(vault_root, "01-Notes")
        config.PRACTICE = os.path.join(vault_root, "04-Practice")
        config.MOCS = os.path.join(vault_root, "05-MOCs")
        try:
            receipt = vault.stage_markdown(
                "note",
                title=merged_payload["title"],
                course=COURSE,
                tags=tags or ["whole-course"],
                source=sources,
                created="2026-01-01",
                status="clean",
                body=json.dumps(merged_payload, ensure_ascii=False, indent=1),
                stage_root=stage_root,
                proposal_id=proposal_id)
        finally:
            for name, value in old.items():
                setattr(config, name, value)
        expected = os.path.join("01-Notes",
                                vault.sanitize_title(
                                    merged_payload["title"]) + ".md")
        if receipt.get("relative_path") != expected:
            raise RuntimeError(
                f"{relative}: the merged proposal landed on "
                f"{receipt.get('relative_path')}, expected {expected}")
        merges[relative] = {
            "merged_proposal_id": proposal_id,
            "component_proposal_ids": sorted(c["id"] for c in components),
            "sources": sources,
            "pages": sorted({_label(c["payload"]) for c in components}),
            "relative_path": relative,
        }
        staged.append({"relative_path": relative,
                       "proposal_id": proposal_id,
                       "components": len(components)})
    out_path = os.path.join(area, "merges.json")
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump({"schema": "secondbrain-merges/1", "merges": merges},
                  handle, indent=1, sort_keys=True)
    return {"merged_paths": len(merges), "staged": staged,
            "merges": out_path, "void": sorted(void),
            "superseded": sorted(superseded)}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    parser.add_argument("--stage-root", default=None)
    parser.add_argument("--vault-root", default=None)
    args = parser.parse_args()
    result = run(args.area,
                 args.stage_root or os.path.join(args.area, "stage"),
                 args.vault_root or os.path.join(args.area, "vault"))
    print(json.dumps({"merged_paths": result["merged_paths"],
                      "merges": result["merges"]}, indent=1))
