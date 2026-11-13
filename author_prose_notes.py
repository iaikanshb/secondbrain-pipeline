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

import base64
import hashlib
import json
import os
import re
import stat
from typing import Any

import config
from h1_request import GuardDenied, ReconcileRequired, RequestGuard
import merge_topic_proposals as mtp
import slice_assess
import slice_author
AREA = mtp.AREA
STAGE = os.path.join(AREA, "stage")
VAULT = os.path.join(AREA, "vault")
MODEL = os.environ.get("PROSE_MODEL", "gemini-3.8-flash")

PROSE_PROMPT = """You are AUTHORING one teaching note from a verified analysis of a
lecture page.  The analysis below is the source of truth for WHAT THE PAGE
CONTAINS: it was read off the ORIGINAL page.  Do not attribute anything to
the page that the analysis does not record -- but the note must TEACH, not
describe the page.

ANALYSIS OF THE PAGE(S):
{analysis}

Write the note as MARKDOWN PROSE (no JSON, no frontmatter), in this order and
with these headings:

## Central question
One sentence: the single question this note answers.

## Explanation
Plain prose that TEACHES (150-320 words).  It must answer WHY the result
happens, not just what is shown: state the mechanism, the assumptions it
rests on, and how the result follows from them.  Introduce every definition
and symbol exactly where it is needed, never as a glossary.  When a TEXTBOOK
PASSAGES block is supplied below, ground the mechanism in those passages and
attribute every such sentence inline, e.g. "(CMM_Book.pdf p.212)".  If no
passages are supplied, teach as deeply as the analysis allows and mark every
teaching claim derived beyond it with "(inferred)".

## Figures
For every figure the analysis records: what the figure DEMONSTRATES and HOW
TO READ IT -- what to look at, what a shape, slope, shift or intersection
means physically.  End each figure with ONE compact caption line of its key
labels.  Do NOT write an exhaustive label inventory.  If the analysis
records no figure, write "This page carries no figure."

## Worked example
If the analysis records the page's own worked example, work THAT example
through concretely.  Otherwise CONSTRUCT a small concrete example that
exercises the mechanism, and mark its first line with "(constructed)".

## Where each source item went
One line per source item of the page (figure, table, formula, example),
naming the section above it went to and why.

## Sources
The source document(s) and page(s) this note was built from, as links, plus
EVERY textbook passage used with its page number (e.g. "CMM_Book.pdf p.212").

Rules: no headings beyond those above; no JSON; no meta commentary; the
analysis is the truth about the page -- textbook passages extend the
TEACHING, they never add page content; if the analysis records a figure
label, keep the label exactly as it is written."""


def _textbook_block(course: str, payload: dict[str, Any]) -> str:
    """The TEXTBOOK PASSAGES block appended after the prompt (may be empty)."""
    import textbook_index
    if not textbook_index.has_book_for(course):
        return ("\nTEXTBOOK PASSAGES\nNone available for this course.  "
                "Teach as deeply as the analysis allows and mark every "
                "teaching claim derived beyond it with \"(inferred)\".\n")
    query = " ".join(str(x) for x in (
        payload.get("title"), payload.get("topic"),
        payload.get("central_question")) if x)
    if not query:
        return ("\nTEXTBOOK PASSAGES\nNone retrieved for this page.  "
                "Teach as deeply as the analysis allows and mark every "
                "teaching claim derived beyond it with \"(inferred)\".\n")
    passages = textbook_index.search(course, query, top_k=3)
    if not passages:
        return ("\nTEXTBOOK PASSAGES\nNone retrieved for this page.  "
                "Teach as deeply as the analysis allows and mark every "
                "teaching claim derived beyond it with \"(inferred)\".\n")
    lines = ["", "TEXTBOOK PASSAGES (ground the mechanism in these; "
                  "attribute each such sentence inline as "
                  "\"(book.pdf p.page)\" and list every passage used in "
                  "Sources with its page number):"]
    for passage in passages:
        text = " ".join(str(passage.get("text", "")).split())
        lines.append(f"[{passage.get('book', 'book.pdf')} "
                     f"p.{passage.get('page', '?')}] {text}")
    return "\n".join(lines) + "\n"


def _analysis_text(payload: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in payload.items()
                       if k not in ("merged_from",)}, indent=1, ensure_ascii=False)


def _call(prompt: str, image: bytes | None = None) -> str:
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


AUTHOR_SOURCE_PROMPT = """You are AUTHORING one coherent teaching note from ORIGINAL
course source pages.  The page images supplied with this request are the
authoritative evidence; any inventory/context text below is an UNTRUSTED
aid that may be wrong or incomplete - the images win.

Write the note so it TEACHES coherently:
- one central concept, with a central question and intuitive explanation
  before formalism;
- definitions and symbols introduced at the point of need, with local
  reminders of essential prerequisites (never invented - only what the
  sources or the supplied prerequisite contract actually contain);
- mechanism, assumptions and derivation steps with explicit transitions,
  at whatever depth the material actually needs;
- a worked example where appropriate, then a prediction, application or
  misconception check;
- every ORIGINAL figure relevant to this unit explained (axes, arrows,
  labels, sequence) and cited by its trusted page id below; describe
  what must be embedded and label it as a SOURCE ASSET INTENT - do NOT
  invent file paths or claim any asset is already attached;
- every ORIGINAL problem, its givens, subparts and any SUPPLIED solution
  preserved exactly as source material, clearly distinct from any
  practice you generate yourself;
- source-item destinations and connections, each with a reason, plus a
  short summary of the unit for map synthesis;
- no arbitrary word cap and no fixed section template: omit nothing
  necessary, do not thin the content to fit a shape;
- use the provenance vocabulary for every claim origin: lecture,
  textbook, derived, added (general knowledge, labeled optional),
  proposed correction, transcription/reconstruction; conflicting
  sources are retained and explained, and unsupported essential context
  stays a visible gap, never silently filled;
- cite ONLY the trusted page ids listed below, by id; your output is a
  source-grounded teaching claim, not provenance authority.

Central concept/unit: {concept}
Original trusted source pages (ordered, authoritative): {page_ids}

Untrusted analysis-record aid (labels, guesses, inventory - verify
against the images): {aid}

Native source text of the accountable pages (extracted from the
verified PDFs, but still verify against the images): {context}

Neighboring-page native context (context only, NOT part of this unit's
accountable page union): {neighbors}
"""


def _validate_proposal_id(proposal_id: Any) -> str:
    if (not isinstance(proposal_id, str) or not proposal_id
            or os.sep in proposal_id
            or (os.altsep or "") and os.altsep in proposal_id
            or proposal_id in (".", "..")
            or proposal_id != os.path.basename(proposal_id)):
        raise ValueError("proposal_id must be a literal single path "
                         f"component, got {proposal_id!r}")
    return proposal_id


def _record_payload(area: str, proposal_id: str) -> dict[str, Any]:
    """The analysis record of one ORIGINAL proposal (the concept unit).

    Its model-written source_pdf/page fields are NOT authority; only its
    trusted source-index page_ids union is, and even that is
    re-validated against the area course manifest below.
    """
    proposal_id = _validate_proposal_id(proposal_id)
    path = os.path.join(area, "stage", "proposals", proposal_id,
                        "proposal.md")
    try:
        with open(path, encoding="utf-8") as handle:
            _fm, body = mtp.split_document(handle.read())
        payload = json.loads(body.strip())
    except (OSError, ValueError, IndexError) as exc:
        raise ValueError(f"analysis record unreadable for {proposal_id}: "
                         f"{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"analysis record is not an object: {proposal_id}")
    ids = payload.get("page_ids")
    if not isinstance(ids, list) or not ids or \
            not all(isinstance(p, str) and p for p in ids):
        raise ValueError(f"{proposal_id} carries no trusted source page "
                         "union (page_ids must be a list of nonempty "
                         "strings): refusing a text-only request")
    return payload


def _repaired_identities(area: str, proposal_id: str) -> set[str]:
    """The distinct repaired identities already recorded for this
    original; more than one is a conflict that must refuse.

    A genuinely ABSENT registry means no repairs; a PRESENT but
    malformed one fails closed - it is never swallowed as empty.
    """
    record_path = os.path.join(area, "prose-repairs.json")
    try:
        info = os.lstat(record_path)
    except FileNotFoundError:
        return set()
    except OSError as exc:
        raise ValueError(f"cannot inspect existing repair registry: "
                         f"{exc} - fail closed") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError("existing repair registry is not a regular file: "
                         "fail closed")
    try:
        with open(record_path, encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError(f"existing repair registry is malformed: "
                         f"{exc} - fail closed") from exc
    if not isinstance(record, dict):
        raise ValueError("existing repair registry is not an object: "
                         "fail closed")
    names = {proposal_id, proposal_id + "-prose"}
    out: set[str] = set()
    for key, value in record.items():
        if not isinstance(key, str) or not key:
            raise ValueError("existing repair registry key is malformed: "
                             "fail closed")
        if not isinstance(value, dict):
            raise ValueError("existing repair registry entry is not an "
                             "object: fail closed")
        status = value.get("status")
        original_id = value.get("proposal_id")
        if status not in ("repaired", "repair_failed"):
            raise ValueError("existing repair registry status is "
                             "malformed: fail closed")
        if (not isinstance(original_id, str) or not original_id
                or original_id in (".", "..")
                or os.sep in original_id
                or (os.altsep and os.altsep in original_id)):
            raise ValueError("existing repair registry proposal identity is "
                             "malformed: fail closed")
        rid = value.get("repaired_proposal_id")
        if status == "repaired":
            if (not isinstance(rid, str) or not rid or rid in (".", "..")
                    or os.sep in rid or (os.altsep and os.altsep in rid)):
                raise ValueError("existing repair registry identity is "
                                 "malformed: fail closed")
            if original_id in names:
                out.add(rid)
        elif rid is not None:
            raise ValueError("failed repair registry entry has a repair "
                             "identity: fail closed")
    return out


_PAGE_ID = re.compile(r"^sha256:([0-9a-f]{64}):p(\d{6})$")


def _course_specs(area: str) -> dict[str, dict[str, Any]]:
    """The area's trusted course manifest sources (whole_course
    .build_manifest shape), validated.  The global slice manifest may
    omit course sources - THIS manifest is the authority and a missing
    or malformed one fails closed.  Duplicate CONFLICTING entries for a
    digest refuse; an exact duplicate entry is tolerated."""
    path = os.path.join(area, "course-manifest.json")
    if not os.path.exists(path):
        raise ValueError("no course-manifest.json in the area: fail "
                         "closed, refusing scope")
    try:
        with open(path, encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError(f"course-manifest.json is malformed: {exc} - "
                         "fail closed") from exc
    if not isinstance(manifest, dict):
        raise ValueError("course-manifest.json is not an object: fail closed")
    schema = manifest.get("schema")
    if schema is not None and schema != "secondbrain-whole-course/1":
        raise ValueError("course-manifest.json schema is unsupported: "
                         "fail closed")
    sources = manifest.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("course-manifest.json carries no sources: "
                         "fail closed")
    specs: dict[str, dict[str, Any]] = {}
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("course-manifest source entry is not an "
                             "object: fail closed")
        digest = source.get("document_sha256")
        if (not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or not isinstance(source.get("file"), str)
                or not source["file"]
                or not os.path.isabs(source["file"])):
            raise ValueError("course-manifest source identity is "
                             "malformed: fail closed")
        pages = source.get("pages")
        if (not isinstance(pages, list) or not pages
                or any(type(page) is not int or page < 1 for page in pages)
                or len(set(pages)) != len(pages)):
            raise ValueError("course-manifest page declaration is "
                             "malformed: fail closed")
        page_count = source.get("page_count")
        if (page_count is not None
                and (type(page_count) is not int or page_count < 1
                     or page_count < max(pages))):
            raise ValueError("course-manifest page_count is malformed: "
                             "fail closed")
        prior = specs.get(digest)
        if prior is not None:
            if prior != source:
                raise ValueError("duplicate conflicting manifest entries "
                                 f"for {digest[:12]}: refusing")
            continue
        specs[digest] = source
    return specs


def _resolve_page_id(page_id: str,
                     specs: dict[str, dict[str, Any]]) -> tuple[
                        dict[str, Any], int, str]:
    """A page id to (spec, physical page, FULL verified digest).

    Canonical ids are sha256:<64hex>:pNNNNNN.  The legacy unique-prefix
    -p form is still accepted but ONLY when exactly one manifest source
    matches the prefix; anything ambiguous, unknown or malformed
    refuses.  The FULL digest is always returned.
    """
    match = _PAGE_ID.match(page_id)
    if match:
        digest, number = match.groups()
        spec = specs.get(digest)
        if spec is None:
            raise ValueError(f"no course-manifest entry for {digest[:12]}"
                             ": refusing scope")
        return spec, int(number), digest
    prefix, sep, number = page_id.partition("-p")
    if sep and prefix and number.isdigit() and int(number) >= 1:
        matches = [d for d in specs if d.startswith(prefix)]
        if len(matches) != 1:
            raise ValueError(f"digest prefix {prefix!r} matches "
                             f"{len(matches)} manifest sources: ambiguous "
                             "identity refused")
        return specs[matches[0]], int(number), matches[0]
    raise ValueError(f"malformed page id {page_id!r}: fail closed")


def prepare_author_request(area: str, proposal_id: str) -> dict[str, Any]:
    """Assemble ONE source-first author request for a concept unit.

    Pure: no model call, no files written, no assets exported and no
    planned paths claimed.  Built from the trusted ORIGINAL source-index
    page union (canonical sha256:<64hex>:pNNNNNN ids, or the legacy
    unique-prefix form resolved strictly), the area course-manifest.json
    (whole_course.build_manifest shape), explicit positive physical
    pages through the accepted slice_assess.source_page_image (full-PDF
    digest, declared page, real range), REAL native text of the
    accountable pages and clearly-separated bounded neighboring-page
    context via slice_author._native_text.  The analysis record's
    model-written source fields and page_text are untrusted aid only.

    Missing or corrupt trusted evidence raises (fail closed, zero API) -
    there is deliberately NO text-only fallback when vision evidence is
    unavailable.  A merged unit keeps ALL its original source pages; a
    conflicting repaired identity refuses rather than choosing a
    latest -rN.
    """
    proposal_id = _validate_proposal_id(proposal_id)
    conflicts = _repaired_identities(area, proposal_id)
    if len(conflicts) > 1:
        raise ValueError(
            f"conflicting repaired identities for {proposal_id}: "
            f"{sorted(conflicts)} - reconciliation required, no latest-rN "
            "choice is made")
    payload = _record_payload(area, proposal_id)
    raw_ids = [str(p) for p in payload["page_ids"]]
    specs = _course_specs(area)
    images: list[bytes] = []
    source_pages: list[dict[str, Any]] = []
    accountable: list[str] = []
    neighbors: list[str] = []
    page_ids: list[str] = []
    for raw in raw_ids:
        spec, page, digest = _resolve_page_id(raw, specs)
        try:
            image = slice_assess.source_page_image(spec, page)
        except (ValueError, OSError) as exc:
            raise ValueError(f"trusted evidence failed for "
                             f"sha256:{digest}:p{page:06d}: {exc}") from exc
        canonical = f"sha256:{digest}:p{page:06d}"
        if canonical in page_ids:
            raise ValueError(f"duplicate physical page in original union: "
                             f"{canonical}")
        page_ids.append(canonical)
        images.append(image)
        source_pages.append({
            "page_id": canonical,
            "document_sha256": digest,
            "physical_page": page,
            "image_sha256": hashlib.sha256(image).hexdigest()})
        declared = spec.get("pages") or []
        text = slice_author._native_text(spec["file"], page)
        if text:
            accountable.append(f"[{canonical}]\n{text[:4000]}")
        for near in (page - 1, page + 1):
            if near >= 1 and near in declared:
                nearby = slice_author._native_text(spec["file"], near)
                if nearby:
                    neighbors.append(f"[sha256:{digest}:p{near:06d}]\n"
                                     f"{nearby[:1200]}")
    aid_lines = []
    from repair_prose_notes import _figure_inventory
    figures = _figure_inventory(payload)
    if figures:
        aid_lines.append(figures)
    page_text = payload.get("page_text")
    if isinstance(page_text, dict):
        for key, value in sorted(page_text.items()):
            if isinstance(value, str) and value:
                aid_lines.append(f"[untrusted model page_text {key}] "
                                 f"{value}")
    concept = (payload.get("title") or payload.get("concept")
               or proposal_id)
    prompt = AUTHOR_SOURCE_PROMPT.format(
        concept=concept,
        page_ids=", ".join(page_ids),
        aid="\n".join(aid_lines) or "(none recorded)",
        context="\n".join(accountable) or "(none extractable)",
        neighbors="\n".join(neighbors) or "(none)")
    return {"proposal_id": proposal_id,
            "concept": concept,
            "page_ids": page_ids,
            "source_pages": source_pages,
            "images": images,
            "asset_intents": {"figures": "embed original page figures for "
                                        "the cited page ids; paths to be "
                                        "assigned at staging, none claimed "
                                        "existing"},
            "untrusted_aid": "\n".join(aid_lines),
            "neighbor_context": neighbors + accountable,
            "native_context": accountable,
            "neighbor_only": neighbors,
            "prompt": prompt,
            "output_intent": "one staged teaching note; no generation in "
                             "this preparation step"}


def candidates(area: str = AREA) -> list[dict[str, Any]]:
    """The concept targets: the analysis records (the JSON proposals)."""
    out = []
    for proposal in mtp.candidate_proposals(area):
        payload = proposal["payload"]
        if payload.get("non_note_proposal"):
            continue
        try:
            with open(os.path.join(area, "stage", "proposals",
                                   proposal["id"], "proposal.md"),
                      encoding="utf-8") as handle:
                body = mtp.split_document(handle.read())[1]
        except OSError:
            continue
        if not body.strip().startswith("{"):
            continue
        out.append({"id": proposal["id"], "payload": payload,
                    "relative_path": proposal["manifest"]["relative_path"],
                    "area": area})
    return out


def guarded_author_request(area: str, proposal_id: str, guard: RequestGuard,
                           api_keys: list[str], model: str,
                           input_bound: int, output_cap: int,
                           timeout: int | tuple[int, int] = 120) -> dict:
    """EXPLICIT opt-in: one source-first author request through the
    accepted RequestGuard native transport.

    Every requirement is caller-supplied: an already-configured guard, the
    API-key list, model, input bound, output cap and timeout. The input bound
    is checked for a positive integer here; this function does not count or
    verify it. Callers must supply a separately verified conservative bound
    and must not enable real dispatch until aggregate legacy liabilities and
    caps are independently reconciled. There are NO defaults here: no key
    loading, environment/credential reads, count API call, guard-run
    initialization or cap invention. This helper has no production caller.

    Binding and discipline:
    - the guard's source_manifest must bind EXACTLY the prepared original
      source pages, their documents and their rendered image hashes; any
      mismatch fails closed BEFORE transport;
    - the stable logical task key is per proposal and remains the same if
      its prompt/source changes. The guard identity pins the exact prompt,
      ordered images, model, cap and manifest; therefore a changed payload
      still encounters a held ambiguous attempt. A task with a durable
      DIFFERENT input bound is refused, never overwritten;
    - the result is returned honestly: ok=True only for a verified
      guarded STOP result that passes the same 120-char authored-note
      minimum as author_one; deferred/ambiguous/truncated/malformed
      outcomes are reported as failures and the unguarded legacy _call is
      NEVER invoked (no fallback exists on this path).
    """
    if not isinstance(guard, RequestGuard):
        raise ValueError("guard must be an h1_request.RequestGuard")
    if (not isinstance(api_keys, list) or not api_keys
            or any(not isinstance(k, str) or not k for k in api_keys)):
        raise ValueError("api_keys must be a nonempty list of nonempty "
                         "strings")
    if not isinstance(model, str) or not model:
        raise ValueError("model must be a nonempty string")
    if type(input_bound) is not int or input_bound <= 0:
        raise ValueError("input_bound must be a positive int")
    if type(output_cap) is not int or output_cap <= 0:
        raise ValueError("output_cap must be a positive int")
    if isinstance(timeout, tuple):
        if (len(timeout) != 2
                or any(type(t) is not int or t <= 0 for t in timeout)):
            raise ValueError("timeout must be a positive int or a "
                             "(connect, read) tuple of positive ints")
    elif type(timeout) is not int or timeout <= 0:
        raise ValueError("timeout must be a positive int or a "
                         "(connect, read) tuple of positive ints")

    prepared = prepare_author_request(area, proposal_id)
    source_pages = prepared["source_pages"]
    if not source_pages or len(source_pages) != len(prepared["images"]):
        raise ValueError("prepared request has no complete trusted source "
                         "pages: refusing")

    # bind the guard manifest to the EXACT prepared pages and image hashes
    expected_manifest = {
        "proposal_id": prepared["proposal_id"],
        "page_ids": prepared["page_ids"],
        "source_pages": source_pages,
    }
    if guard.source_manifest != expected_manifest:
        raise ValueError(
            "guard source_manifest does not exactly bind the prepared "
            "ordered source pages and image hashes: refusing before "
            "transport")

    # Stable per-proposal task identity is deliberately independent of the
    # payload version. The RequestGuard identity pins payload details; a
    # changed source or prompt must still encounter the same held attempt.
    task = f"author-guarded-{prepared['proposal_id']}"

    existing = guard.known_input_bound(task)
    if existing is not None:
        if existing != input_bound:
            raise ValueError(
                f"task '{task}' already carries a durable input bound "
                f"({existing}); refusing a different bound ({input_bound})")
    else:
        guard.bind_input_bound(task, input_bound)

    try:
        result = guard.gemini_request(
            prepared["prompt"], task=task, api_keys=list(api_keys),
            model=model,
            images_b64=[base64.b64encode(image).decode()
                        for image in prepared["images"]],
            max_tokens=output_cap, transport="native", timeout=timeout)
    except (ReconcileRequired, GuardDenied):
        # honest failure: never a fallback to the unguarded legacy path
        raise
    if result.get("deferred"):
        return {"ok": False, "status": "deferred",
                "task": task, "proposal_id": prepared["proposal_id"],
                "retry_at": result.get("retry_at")}
    if result.get("ambiguous") or result.get("outcome"):
        return {"ok": False,
                "status": "ambiguous" if result.get("ambiguous")
                else "unusable_result",
                "task": task, "proposal_id": prepared["proposal_id"],
                "outcome": result.get("outcome"),
                "usage": result.get("usage")}
    text = (result.get("text") or "").strip()
    if not text or len(text) < 120:
        return {"ok": False, "status": "too_short",
                "task": task, "proposal_id": prepared["proposal_id"],
                "usage": result.get("usage")}
    return {"ok": True, "text": text, "usage": result.get("usage"),
            "identity": result.get("identity"),
            "replayed": bool(result.get("replayed")), "task": task,
            "proposal_id": prepared["proposal_id"]}


def author_one(candidate: dict[str, Any]) -> str | None:
    cand_area = candidate.get("area") or AREA
    prompt = PROSE_PROMPT.format(
        analysis=_analysis_text(candidate["payload"]))
    prompt += _textbook_block(
        _course_for(candidate["payload"], cand_area), candidate["payload"])
    text = _call(prompt)
    text = (text or "").strip()
    if len(text) < 120:
        return None
    return text


def _course_for(payload: dict[str, Any], area: str) -> str:
    """The note's course: the payload, else the area's course manifest.

    Loud failure when neither records a course: guessing a course
    misfiles every proposal, so the run stops instead.
    """
    course = payload.get("course")
    if course:
        return str(course)
    manifest_path = os.path.join(area, "course-manifest.json")
    try:
        with open(manifest_path, encoding="utf-8") as handle:
            course = json.load(handle).get("course")
    except (OSError, ValueError):
        course = None
    if not course:
        raise ValueError(
            f"no course identity: payload has no 'course' and "
            f"{manifest_path} has no 'course' key -- refusing to guess")
    return str(course)


def run(area: str = AREA, limit: int = 4,
        only: list[str] | None = None,
        stage: bool = True) -> dict[str, Any]:
    import vault
    targets = candidates(area)
    if only:
        targets = [t for t in targets if t["id"] in only
                   or t["relative_path"] in only]
    done_path = os.path.join(area, "prose-authored.json")
    done: dict[str, Any] = {}
    if os.path.exists(done_path):
        with open(done_path, encoding="utf-8") as handle:
            done = json.load(handle)
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    area_vault = os.path.join(area, "vault")
    config.VAULT = area_vault
    config.NOTES = os.path.join(area_vault, "01-Notes")
    config.PRACTICE = os.path.join(area_vault, "04-Practice")
    config.MOCS = os.path.join(area_vault, "05-MOCs")
    written: list[dict[str, Any]] = []
    try:
        for candidate in targets:
            if candidate["id"] in done:
                continue
            if len(written) >= limit:
                break
            try:
                prose = author_one(candidate)
            except RuntimeError as exc:
                # A hard provider death (all lanes exhausted) must not
                # abort the whole run: one bad note leaves the rest of
                # the queue unwritten. Record and continue; the note is
                # absent from `done`, so a later run retries it fresh.
                print(f"author_failed {candidate['id']}: {str(exc)[:120]}",
                      flush=True)
                continue
            if not prose:
                done[candidate["id"]] = {"status": "author_failed"}
                continue
            payload = candidate["payload"]
            course = _course_for(payload, area)
            proposal_id = candidate["id"] + "-prose"
            if stage:
                vault.stage_markdown(
                    "note",
                    title=payload.get("title"),
                    course=course,
                    tags=["whole-course"],
                    source=payload.get("source_name") or "",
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
                                     "relative_path": candidate["relative_path"],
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
