#!/usr/bin/env python3
"""assess_prose_notes.py - source-first assessment of the AUTHORED notes.

The assessor (slice_assess) reads the notes it audits from
``authored-sections.json``.  This module rebuilds that file from the
AUTHORED PROSE notes (the '-prose' proposals), keeping the analysis records
as the read-only source index (the previous file is kept beside it as
evidence), and then runs the accepted assessment over a batch of pages.

Every cached verdict is bound to an identity: the canonical prompt over the
CURRENT scoped note content, the proposal that supplied the body, and the
trusted source page identity.  A verdict whose identity no longer matches
is stale and is re-run; raw responses are reused only when their recorded
prompt/source metadata matches exactly.  Nothing here contacts a provider
beyond the batch dispatch itself, and a no-op rerun makes zero calls.

Nothing is published and the live vault is never written.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any

import config
import merge_topic_proposals as mtp
import slice_assess

AREA = mtp.AREA
STAGE = os.path.join(AREA, "stage")

# the only verdicts a cached assessment may carry: anything else (unknown,
# null, or our own UNASSESSED marker) is not an assessment and is re-run
ACCEPTED_VERDICTS = ("SUPPORTED", "CONTRADICTED", "INCOMPLETE")

# the metadata a stored raw response must carry, and carry EXACTLY, before
# it may be reused as evidence about the current notes.  ALL of these are
# mandatory on both sides: an identity that cannot bind the image (or a
# record missing any field) cannot be validated and is never accepted.
IDENTITY_FIELDS = ("prompt_sha256", "document_sha256", "physical_page",
                   "image_sha256")


def _repair_map(area: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    """The original proposal id -> its ONE replacement id, and conflicts.

    prose-repairs.json is keyed by PAGE; one merged note covers several
    pages, and successive rounds have produced different replacement ids
    for different pages of the same original note.  A note has exactly one
    replacement body: where its pages disagree, the identity conflicts and
    the note is refused rather than silently taking the last dict entry.
    """
    try:
        with open(os.path.join(area, "prose-repairs.json"),
                  encoding="utf-8") as handle:
            entries = json.load(handle) or {}
    except (OSError, ValueError):
        return {}, {}
    mapping: dict[str, str] = {}
    conflicts: dict[str, list[str]] = {}
    for value in entries.values():
        if not isinstance(value, dict) or value.get("status") != "repaired":
            continue
        original = value.get("proposal_id")
        replacement = value.get("repaired_proposal_id")
        if not original or not replacement:
            continue
        if mapping.get(original, replacement) != replacement:
            known = conflicts.setdefault(original, [])
            if replacement not in known:
                known.append(replacement)
        else:
            mapping.setdefault(original, replacement)
    return mapping, conflicts


def build_sections(area: str = AREA, use_repair: bool = True
                   ) -> tuple[list[dict[str, Any]], list[dict[str, str]],
                              dict[str, dict[str, str]]]:
    """The authored prose notes as the sections the assessor audits.

    Returns the sections, the notes REFUSED this run, and which proposal
    supplied each page's body.  With use_repair, an original proposal is
    replaced by its ONE repaired body (the original record still supplies
    the trusted page ids); a missing repair payload, or a conflicting
    replacement identity, refuses the note instead of assessing something
    the record does not name.  use_repair=False is the baseline: the
    ORIGINAL body is always loaded, whatever the repair record says.
    """
    sections_path = os.path.join(area, "authored-sections.json")
    keep_path = os.path.join(area, "authored-sections.analysis-records.json")
    if os.path.exists(sections_path) and not os.path.exists(keep_path):
        shutil.copyfile(sections_path, keep_path)
    sections: list[dict[str, Any]] = []
    refused: list[dict[str, str]] = []
    bodies: dict[str, dict[str, str]] = {}
    root = os.path.join(area, "stage", "proposals")
    repaired, conflicts = _repair_map(area)
    for name in sorted(os.listdir(root)):
        if not name.endswith("-prose"):
            continue
        if use_repair and name in conflicts:
            refused.append({"proposal": name,
                            "reason": f"conflicting repair identities: "
                                      f"{', '.join(sorted(conflicts[name]))}"})
            continue
        replacement = repaired.get(name) if use_repair else None
        body_id = replacement or name
        body_path = os.path.join(root, body_id, "proposal.md")
        if not os.path.exists(body_path):
            refused.append({"proposal": name,
                            "reason": f"the repair payload {body_id} is "
                                      f"missing"})
            continue
        with open(body_path, encoding="utf-8") as handle:
            _fm, body = mtp.split_document(handle.read())
        with open(os.path.join(root, name, "manifest.json"),
                  encoding="utf-8") as handle:
            manifest = json.load(handle)
        payload: dict[str, Any] = {}
        record_path = os.path.join(root, name[:-len("-prose")],
                                   "proposal.md")
        if os.path.exists(record_path):
            try:
                with open(record_path, encoding="utf-8") as handle:
                    _fm2, record_body = mtp.split_document(handle.read())
                payload = json.loads(record_body.strip())
            except (ValueError, IndexError):
                payload = {}
        sections.append({
            "page_ids": payload.get("page_ids") or [],
            "title": manifest.get("relative_path", "").split("/")[-1][:-3],
            "text": body.strip(),
        })
        for page_id in payload.get("page_ids") or []:
            bodies[str(page_id)] = {"proposal": name, "body_id": body_id}
    payload_json = json.dumps(sections, indent=1, sort_keys=True)
    current: str | None = None
    if os.path.exists(sections_path):
        with open(sections_path, encoding="utf-8") as handle:
            current = handle.read()
    if current != payload_json:
        # only rewrite when the content changes: the file is dispatch input
        # and the evidence of what the assessments audited.  ATOMIC
        # (tmp+rename): parallel assessment workers read it concurrently
        # and a truncated mid-write read fed them "(no notes claim this
        # page)" prompts -- 241 garbage INCOMPLETE verdicts (2026-11-07).
        tmp_path = sections_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(payload_json)
        os.replace(tmp_path, sections_path)
    return sections, refused, bodies


def pages_of(sections: list[dict[str, Any]]) -> list[str]:
    out = []
    for section in sections:
        for page_id in section.get("page_ids") or []:
            parts = str(page_id).split(":")
            if len(parts) == 3 and parts[2].startswith("p"):
                out.append(f"{parts[1][:12]}-p{int(parts[2][1:]):04d}")
    return sorted(set(out))


def _verified_pdf_digest(spec: dict[str, Any],
                         cache: dict[str, str] | None = None) -> str | None:
    """The spec's digest, but only after the ACTUAL file bytes hash to it.

    The manifest's digest label is not trusted on its own: the source file
    on disk is hashed and compared.  None means the source could not be
    verified, so no image identity may be derived from it.
    """
    path = spec.get("file")
    if not path or not spec.get("document_sha256"):
        return None
    memo = {} if cache is None else cache
    if path not in memo:
        memo[path] = _file_sha(path)
    if memo[path] != spec["document_sha256"]:
        return None
    return spec["document_sha256"]


def _trusted_image(area: str, specs: dict[str, dict[str, Any]],
                   digest: str, page: int,
                   pdf_digests: dict[str, str] | None = None) -> str | None:
    """The expected page image fingerprint from the TRUSTED manifest.

    The spec must carry this exact document digest AND its file must
    really hash to that digest, and must list the page; the image is the
    deterministic render (or its accepted cached copy) — not a field any
    model wrote.  None means the trusted expected identity is unavailable
    and the assessment stays explicitly unassessed rather than cached.
    """
    spec = specs.get(digest)
    if spec is None or page not in (spec.get("pages") or []):
        return None
    if _verified_pdf_digest(spec, pdf_digests) is None:
        return None
    try:
        # shared trusted source-image helper: digest-verified PDF, physical
        # page range, per-page accepted evidence only -- identity agrees
        # with what slice_assess.run dispatches
        return slice_assess._sha_bytes(
            slice_assess.source_page_image(spec, page))
    except Exception:  # noqa: BLE001 -- unverified, never silently bound
        return None


def _identities(area: str, sections: list[dict[str, Any]],
                bodies: dict[str, dict[str, str]]
                ) -> dict[str, dict[str, Any]]:
    """Bind every page to the exact current assessment identity.

    A cached verdict may only be reused when THIS identity still matches:
    the canonical prompt over the CURRENT scoped input (which carries the
    note text, so a changed note changes the identity), the proposal that
    supplied the body, the trusted source page identity from the full
    page id, and the expected page image fingerprint derived offline from
    the trusted manifest.  The prompt is built by the shared pure builder
    over the same selection the dispatch uses — byte for byte, without
    duplicating it.  No provider is contacted.
    """
    slice_assess.ACTIVE_ROOT = area
    try:
        manifest = slice_assess.load_manifest(area)
        specs = {s.get("document_sha256"): s
                 for s in manifest.get("sources") or []}
    except (OSError, ValueError):
        specs = {}
    claims: dict[str, list[str]] = {}
    for section in sections:
        for pid in section.get("page_ids") or []:
            claims.setdefault(str(pid), []).append(section["text"])
    identities: dict[str, dict[str, Any]] = {}
    renders: dict[tuple[str, int], str | None] = {}
    pdf_digests: dict[str, str] = {}
    for pid in sorted(claims):
        parts = pid.split(":")
        if len(parts) != 3 or not parts[2].startswith("p"):
            continue
        page = int(parts[2][1:])
        selection = slice_assess._candidate_sections([pid])
        prompt = slice_assess.page_prompt(
            selection, [pid], f"page {page}",
            concept_bar=slice_assess.concept_area(area))
        body = bodies.get(pid) or {}
        key = (parts[1], page)
        if key not in renders:
            renders[key] = _trusted_image(area, specs, parts[1], page, pdf_digests)
        identity: dict[str, Any] = {
            "prompt_sha256": slice_assess._sha_bytes(prompt.encode("utf-8")),
            "document_sha256": parts[1],
            "physical_page": page,
            "note_proposals": sorted({body.get("proposal", "")} - {""}),
            "note_bodies": sorted({body.get("body_id", "")} - {""}),
        }
        if renders[key] is not None:
            identity["image_sha256"] = renders[key]
        identities[f"{parts[1][:12]}-p{page:04d}"] = identity
    return identities


def _entry(summary: dict[str, Any],
           identity: dict[str, Any]) -> dict[str, Any]:
    """What the record keeps: the summary, the identity it is bound to,
    and the honest scope markers.  The assessor is the same model family
    as the author, so the verdict is recorded as NOT independent and
    provisional; image_verified says whether the identity could bind the
    expected page image at all (a verdict without that binding is not a
    verified one, whatever its string says)."""
    return dict(summary, identity=identity, independent=False,
                provisional=True,
                image_verified="image_sha256" in identity)


def _summary(parsed: dict[str, Any]) -> dict[str, Any]:
    """What the assessment said, with its reasons kept.

    The claim detail is why a verdict is not SUPPORTED: without it a
    CONTRADICTED page reaches the repair with nothing named, and the
    contradiction cannot be reported to the reader either.
    """
    contradicted: list[str] = []
    for claim in parsed.get("claims") or []:
        if not isinstance(claim, dict):
            continue
        verdict = str(claim.get("verdict") or "").upper()
        if verdict not in ("CONTRADICTED", "UNSUPPORTED", "NOT_ON_PAGE"):
            continue
        contradicted.append(
            f"{verdict}: {str(claim.get('claim') or '').strip()} "
            f"(the page shows: {str(claim.get('evidence') or '').strip()})")
    omissions: list[str] = []
    for item in parsed.get("omissions") or []:
        text = str(item).strip()
        if text:
            omissions.append(text)
    return {"verdict": parsed.get("verdict"), "omissions": omissions,
            "contradicted": contradicted,
            "notes": str(parsed.get("notes") or "").strip()}


def _read_result(path: str) -> dict[str, Any] | None:
    """One result file summarised, or None when it cannot be read as one.

    A truncated or empty response is NOT an assessment: recording it would
    pin the page to a verdict it never got and hide the failure, so the
    page is left out of the record and assessed again.  A verdict outside
    the accepted schema is not an assessment either.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    parsed = slice_assess._extract_json(data.get("text") or "")
    if (not isinstance(parsed, dict)
            or parsed.get("verdict") not in ACCEPTED_VERDICTS):
        return None
    return _summary(parsed)


def _raw_record(path: str, identity: dict[str, Any]) -> dict | None:
    """The stored dispatch record, ONLY when its identity matches fully.

    Every payload field — prompt, document, physical page AND the image
    fingerprint — must be present in the identity and present and equal in
    the record.  A caller cannot omit the image to skip validation: an
    identity without a bound image validates nothing and no record is
    accepted on it.  A record missing any field, or differing in any of
    them, is never trusted — however new it is.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for field in IDENTITY_FIELDS:
        if field not in identity:
            return None     # fail closed: nothing is validated partially
        if field not in data or data[field] != identity[field]:
            return None
    return data


def _attempt_number(name: str) -> int:
    """The attempt's place in the numbered chronology: ``.rN`` is attempt
    N, a bare ``<page>.json`` is attempt 0."""
    found = re.search(r"\.r(\d+)\.json$", name)
    return int(found.group(1)) if found else 0


def _newest_result(area: str, page_id: str) -> str | None:
    """The LATEST attempt of one page by its NUMBERED suffix — never by
    mtime: touching or copying an older file cannot reorder attempts."""
    results = os.path.join(area, "results")
    if not os.path.isdir(results):
        return None
    try:
        found = [name for name in os.listdir(results)
                 if name.split(".r")[0].replace(".json", "") == page_id]
    except OSError:
        return None
    if not found:
        return None
    return os.path.join(results, max(found, key=_attempt_number))


def _assessed(area: str, identities: dict[str, dict[str, Any]],
              skip: set[str] | None = None
              ) -> tuple[dict[str, Any], list[str]]:
    """The pages covered by the LATEST identity-matching raw response.

    The persisted prose-assessment.json is a DERIVED cache, never the
    authority: a page's verdict is re-derived from the latest numbered
    attempt whose recorded payload matches the current identity exactly
    (prompt, source, page and the trusted image fingerprint).  The latest
    matching attempt that is malformed leaves the page unassessed — an
    earlier PASS is never inherited, and a page without any matching raw
    has no coverage at all.  Pages in ``skip`` (an explicit refresh) are
    not filled from older evidence while the refresh is in flight: a
    refresh that produces nothing leaves the page unassessed, with the
    old raw evidence kept on disk.
    """
    record: dict[str, Any] = {}
    unassessed: list[str] = []
    results = os.path.join(area, "results")
    names: list[str] = []
    if os.path.isdir(results):
        try:
            names = os.listdir(results)
        except OSError:
            names = []
    for page, ident in identities.items():
        if skip and page in skip:
            continue
        attempts = []
        for name in names:
            if name.split(".r")[0].replace(".json", "") != page:
                continue
            path = os.path.join(results, name)
            if _raw_record(path, ident) is None:
                continue      # metadata absent/mismatched: not evidence
            attempts.append((_attempt_number(name), path))
        if not attempts:
            continue          # no current-identity raw: no coverage
        # the LATEST matching attempt by its numbered chronology — if it
        # is unreadable there is NO fallback to an older PASS: the page
        # stays unassessed and the evidence is kept on disk
        _number, path = max(attempts)
        summary = _read_result(path)
        if summary is None:
            if page not in unassessed:
                unassessed.append(page)
            continue
        record[page] = _entry(summary, ident)
    return record, sorted(unassessed)


def _file_sha(path: str) -> str:
    """The content fingerprint of a stored result (immutable identity of
    what is on disk — unlike mtime, a touch cannot change it)."""
    import hashlib
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def run(area: str = AREA, limit: int = 20,
        only: list[str] | None = None,
        use_repair: bool = True,
        refresh: bool = False) -> dict[str, Any]:
    sections, refused, bodies = build_sections(area, use_repair)
    pages = pages_of(sections)
    identities = _identities(area, sections, bodies)
    # a refresh re-assesses pages the record already carries (their note
    # was re-authored): the old verdict is dropped now and only a READABLE,
    # identity-matched response of THIS run replaces it, so a failed send
    # leaves the page unassessed instead of re-marking the old verdict
    refreshed: list[str] = []
    if refresh:
        for page in only or []:
            if page in identities and page not in refreshed:
                refreshed.append(page)
    record, unassessed = _assessed(area, identities, skip=set(refreshed))
    for page in refreshed:
        record.pop(page, None)
    # the record is the coverage of the notes the sections carry: a page no
    # note carries any more (a refused note, or an earlier phase's entry)
    # is not coverage and is dropped, not counted
    wanted = set(pages)
    out_of_scope = sorted(page for page in record if page not in wanted)
    for page in out_of_scope:
        record.pop(page)
    with open(os.path.join(area, "prose-assessment.json"), "w",
              encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    batch = [page for page in pages if page not in record
             and all(field in identities.get(page, {})
                     for field in IDENTITY_FIELDS)]
    if only:
        batch = [page for page in batch if page in set(only)]
    batch = batch[:limit]
    # a refresh may only accept a response PROVEN newly produced by THIS
    # dispatch: the content fingerprints of the matching stored results are
    # taken before the dispatch, and afterwards a stored response whose
    # bytes are unchanged is the OLD evidence, however fresh its mtime —
    # the old files are never deleted either way
    before: dict[str, str] = {}
    if refreshed:
        results_dir = os.path.join(area, "results")
        if os.path.isdir(results_dir):
            try:
                present = os.listdir(results_dir)
            except OSError:
                present = []
            for name in present:
                if name.split(".r")[0].replace(".json", "") in refreshed:
                    before[name] = _file_sha(os.path.join(results_dir, name))
    if not batch:
        # a no-op rerun makes zero HTTP calls
        result: dict[str, Any] = {}
    else:
        result = slice_assess.run(root=area, dispatch=True,
                                  recovery_round=20, transport="native",
                                  model=config.AI_MODEL,
                                  only_pages=batch)
    verdicts: dict[str, Any] = {}
    for page_id in batch:
        path = _newest_result(area, page_id)
        summary = _read_result(path) if path else None
        if path is None or summary is None:
            if page_id not in unassessed:
                unassessed.append(page_id)
            continue
        if _raw_record(path, identities[page_id]) is None:
            # metadata absent or mismatched: this response is not evidence
            # about the current notes
            if page_id not in unassessed:
                unassessed.append(page_id)
            continue
        fresh = True
        if page_id in refreshed:
            name = os.path.basename(path)
            # unchanged bytes after the dispatch = the old response, not a
            # new one (a touched future mtime proves nothing)
            fresh = before.get(name) != _file_sha(path)
        if not fresh:
            # nothing newly produced for THIS run: the page stays
            # unassessed and the raw evidence is kept on disk
            if page_id not in unassessed:
                unassessed.append(page_id)
            continue
        verdicts[page_id] = _entry(summary, identities[page_id])
    for page_id, value in verdicts.items():
        record[page_id] = value
    with open(os.path.join(area, "prose-assessment.json"), "w",
              encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, sort_keys=True)
    unsupported = sorted(page for page, value in record.items()
                         if value.get("verdict") != "SUPPORTED")
    return {"sections": len(sections), "pages_in_scope": len(pages),
            "assessed_total": len(record), "this_batch": len(verdicts),
            "unsupported": unsupported, "verdicts": verdicts,
            "unassessed": sorted(wanted - set(record)),
            "refreshed": sorted(refreshed), "refused": refused,
            "out_of_scope": out_of_scope,
            "dispatch": result.get("dispatched") if isinstance(result, dict)
            else None}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default=AREA)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--use-pre-repair", action="store_true",
                        help="audit the PRE-repair notes (the restore)")
    parser.add_argument("--refresh", action="store_true",
                        help="re-assess the --only pages even when the "
                             "record already carries them")
    args = parser.parse_args()
    print(json.dumps(run(args.area, args.limit, args.only,
                         not args.use_pre_repair, args.refresh),
                     indent=1)[:4000])
