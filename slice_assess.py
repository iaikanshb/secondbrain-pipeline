#!/usr/bin/env python3
"""slice_assess.py — the Phase 1 slice's full-page source-first assessment.

For every page of the slice this supplies the **original page image** and the
finished note/problem sections that claim that page, and asks the cloud
model to check the notes against the page **item by item**.

The discipline (the plan's Phase 1/Phase 5 requirements):

  * **prepare-only by default**: nothing is sent until ``--dispatch``;
  * the request goes through the accepted ``RequestGuard`` with the slice's
    **own new ledger** — the research ledger is untouched and its unknown
    liabilities stay held;
  * the guard owns the key rotation, the worst-case reservation, the
    caching and the zero-send replay; an ambiguous outcome stays held and is
    never retried blindly;
  * a **global PASS verdict is not accepted**: the prompt requires an
    item-level enumeration of the page, a verdict for every claim and a list
    of omissions.  The H2 assessors were rejected for exactly this failure
    mode (0/5 known FAIL and 0/9 PARTIAL detected behind a global PASS);
  * keys are never printed, logged or stored;
  * everything is written into the **isolated slice area** — never into the
    live vault, the frozen checkout or the repository.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import tempfile
from typing import Any

import config
import zai_client
from h1_request import GuardDenied, ReconcileRequired, RequestGuard

SLICE_ROOT = os.path.expanduser(
    "~/.local/state/secondbrain-development/phase1-slice-cmm-eml")
RESEARCH_ROOT = os.path.expanduser("~/.local/state/secondbrain-development")

# the model the accepted dispatcher pins for the guarded Gemini path
SLICE_MODEL = "gemini-flash-latest"

# the area whose authored/practice sections the assessment reads (set per run)
ACTIVE_ROOT = SLICE_ROOT

# USER DECISION 2026-11-06: in the CONCEPT lane (area has a syllabus
# manifest), an omission is material only when it is CONCEPTUAL -- a
# mechanism, definition, relationship, or result the page teaches.  A
# concept note covering many pages is not a slide transcript: literal
# bullets, labels, section headers and diagram question text are NOT
# material omissions.  Contradictions and unsupported claims still fail.
CONCEPT_BAR = """

=== VERIFICATION BAR (concept notes) ===
The notes under audit are CONCEPT notes covering many pages, not
per-slide transcripts.  Judge this page against them as follows:
- An omission is MATERIAL only when the page teaches a mechanism,
  definition, relationship, assumption, or result that the note's
  treatment of the concept genuinely lacks or gets wrong.
- Literal transcription is NOT required: bullets, sub-bullets, section
  headers, figure labels, and diagram question text may be paraphrased or
  absorbed into the concept's treatment without being omissions.
- A CONTRADICTED or UNSUPPORTED claim still fails the page outright.
"""

ASSESS_PROMPT = """You are auditing study notes against the ORIGINAL page image.

TASK, for THIS page only:
1. LIST what the page actually contains, in physical order: every formula,
   symbol, number, axis label, curve, zone, diagram element, definition,
   condition, question and subpart. Quote symbols and numbers EXACTLY.
2. LIST every claim the notes make about this page, one per line, marked
   [C1], [C2], ... (a claim is any statement the notes attribute to this
   page).
3. For EVERY claim, judge it against the page image and give the evidence:
   SUPPORTED, CONTRADICTED, UNSUPPORTED or NOT_ON_PAGE, quoting the exact
   symbol, number, axis or region you relied on.
4. LIST every item the page contains that the notes OMIT (a missing
   definition, formula, condition, subpart, axis, label, curve or
   instruction) -- one per line, with where it is on the page.
5. A global verdict is only SUPPORTED when NO claim is contradicted or
   unsupported AND nothing material is omitted. Never answer with a
   general summary in place of the lists.
6. SCOPE: the notes may cover MORE pages than this image. A claim whose
   evidence is on ANOTHER page is not an omission of THIS page and must
   NOT make the verdict INCOMPLETE. Judge only what THIS page contains.
   Judge the verdict on THIS page alone: a claim about another page is
   neither an omission nor a contradiction here.
7. TEXTBOOK-PASSAGE EXEMPTION: a claim the note attributes to a cited
   textbook passage -- written in the pattern "(<Book>.pdf p.N)" -- is NOT
   judged against the page image and must NOT fail this page's verdict;
   judge such a claim only for being attributed to a real indexed book of
   the course.  A worked example marked "(constructed)" on its first line
   is judged for internal correctness only.  Every OTHER claim stays
   judged exactly as strictly as above against this page image.

Answer with JSON only, in exactly this shape:
{"page_items": ["..."], "claims": [{"id": "C1", "claim": "...",
 "verdict": "SUPPORTED|CONTRADICTED|UNSUPPORTED|NOT_ON_PAGE",
 "evidence": "..."}], "omissions": ["..."],
 "verdict": "SUPPORTED|CONTRADICTED|INCOMPLETE", "notes": "..."}"""


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_json(text: str) -> Any | None:
    """The first complete JSON object in a fenced or raw response."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _end = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        return value
    return None


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except OSError as exc:
        raise ValueError(f"unreadable json: {path}: {exc}") from exc


def load_manifest(root: str = SLICE_ROOT) -> dict[str, Any]:
    return _read_json(os.path.join(root, "slice-manifest.json"))


def load_expectations() -> dict[str, Any]:
    here = os.path.dirname(os.path.abspath(__file__))
    return _read_json(os.path.join(here, "docs", "PHASE1_SLICE_EXPECTATIONS.json"))


def _render_page(spec: dict[str, Any], page: int, dpi: int = 200) -> bytes:
    """Render the ORIGINAL page of the source PDF (read-only source)."""
    import pymupdf
    with pymupdf.open(spec["file"]) as doc:
        if not 1 <= page <= doc.page_count:
            raise ValueError(f"page {page} is outside the document")
        pixmap = doc[page - 1].get_pixmap(dpi=dpi)
        return pixmap.tobytes("png")


def _accepted_render(render_sha256: str) -> bytes | None:
    """The accepted render for that page, when the benchmark cache has it."""
    bench = os.path.join(os.path.dirname(os.path.abspath(__file__)), "benchmark",
                         "renders")
    for root, _dirs, files in os.walk(bench):
        for name in files:
            path = os.path.join(root, name)
            try:
                with open(path, "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            if _sha_bytes(data) == render_sha256:
                return data
    return None


def _file_sha(path: str) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ValueError(f"trusted source unreadable: {path}: {exc}") \
            from exc
    return digest.hexdigest()


def _resolve_source(path: str) -> str:
    """The manifest's absolute path, or the same file in the current vault.

    Course manifests were written when the sources lived in the pre-V2
    archive; when that tree moved, every cached manifest kept the dead
    absolute path and the assessment lane failed closed on it (BDA,
    2026-11-11).  The fallback stays content-addressed -- the caller still
    compares the digest -- so a different file can never be substituted.
    """
    if os.path.exists(path):
        return path
    vault = os.environ.get("SECONDBRAIN_VAULT") or os.path.expanduser(
        "~/Documents/second-brain-v2")
    candidate = os.path.join(vault, "02-Resources", os.path.basename(path))
    return candidate if os.path.exists(candidate) else path


def source_page_image(spec: dict[str, Any], page: int) -> bytes:
    """The TRUSTED page image for one physical page.

    Order matters: the ACTUAL PDF bytes are verified against the trusted
    manifest digest, the page must be an int DECLARED in the manifest, and
    the ACTUAL document page_count must cover it -- all BEFORE any cached
    render or API use.  Only then may explicit page-specific accepted
    evidence (spec["page_renders"], hash-verified) be reused; otherwise
    THIS physical page is rendered.  Fails closed on mismatch (zero API).
    """
    path = spec.get("file")
    if not path or not spec.get("document_sha256"):
        raise ValueError("source spec lacks file/document_sha256")
    path = _resolve_source(path)
    if _file_sha(path) != spec["document_sha256"]:
        raise ValueError(
            f"source PDF bytes do not match the trusted digest: {path}")
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise ValueError(f"page must be a positive int, got {page!r}")
    pages = spec.get("pages")
    if pages is not None and page not in pages:
        raise ValueError(f"page {page} is not declared in the trusted "
                         "manifest")
    try:
        import pymupdf
        with pymupdf.open(path) as doc:
            page_count: int | None = doc.page_count
    except Exception as exc:  # unreadable source cannot authorize cached evidence
        raise ValueError("cannot validate physical PDF page range") from exc
    if page_count is not None and not 1 <= page <= page_count:
        raise ValueError(f"page {page} is outside the actual document "
                         f"({page_count} pages)")
    trusted = spec.get("page_renders") or {}
    accepted = trusted.get(str(page), trusted.get(page))
    if accepted:
        image = _accepted_render(accepted)
        if image is not None and _sha_bytes(image) == accepted:
            return image
    return _render_page(spec, page)


def _attempt_ordinal(name: str) -> int:
    """Consumer-compatible attempt ordinal (assessment._attempt_number
    rule): ``.rN.json`` is attempt N, a bare ``<page>.json`` is 0."""
    import re
    found = re.search(r"\.r(\d+)\.json$", name)
    return int(found.group(1)) if found else 0


def _persist_receipt(results_dir: str, page_id: str,
                     record: dict) -> None:
    """Durable, crash-safe receipts: EVERY existing different raw/archive
    is preserved; new attempts take the next MONOTONIC ``.rN.json``
    ordinal (no-clobber O_EXCL, fsync); the live ``<page>.json`` pointer
    is updated atomically LAST (legacy raw preserved before any pointer
    update).  An unchanged replay (full semantic equality, ignoring only
    the volatile replayed flag) writes nothing at all; a malformed or
    tampered existing receipt is never mistaken for the same attempt.
    Recovery-round metadata is never used as the attempt ordinal.
    """
    live = os.path.join(results_dir, page_id + ".json")

    def _semantic(path: str):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None  # missing/malformed is never 'the same attempt'

    def _same(path: str) -> bool:
        old = _semantic(path)
        if not isinstance(old, dict) or not isinstance(record, dict):
            return False
        a, b = dict(old), dict(record)
        a.pop("replayed", None)
        b.pop("replayed", None)
        return a == b

    def _archived_names():
        try:
            return [n for n in os.listdir(results_dir)
                    if n.startswith(page_id + ".r") and n.endswith(".json")]
        except OSError:
            return []  # unreadable dir: no known ordinals, no-clobber holds

    def _no_clobber_blob(blob: bytes) -> None:
        n = max((_attempt_ordinal(name) for name in _archived_names()),
                default=-1) + 1
        while True:
            path = os.path.join(results_dir, f"{page_id}.r{n}.json")
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                n += 1
                continue
            with os.fdopen(fd, "wb") as fh:
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            return

    if _same(live):
        return  # unchanged replay: no rewrite at all

    if os.path.exists(live):
        try:
            with open(live, "rb") as fh:
                old_bytes = fh.read()
        except OSError as exc:
            # unreadable current raw cannot be preserved -> refuse loudly
            # rather than risk destroying evidence with a pointer update
            raise RuntimeError(f"cannot preserve live receipt {live}: "
                               f"{exc}") from exc
        # preserve the current raw before ANY pointer update, unless the
        # exact bytes are already preserved in an existing archive
        already = False
        for name in _archived_names():
            try:
                with open(os.path.join(results_dir, name), "rb") as fh:
                    if fh.read() == old_bytes:
                        already = True
                        break
            except OSError:
                continue  # unreadable archive is not proof of preservation
        if not already:
            _no_clobber_blob(old_bytes)
    blob = json.dumps(record, indent=1, sort_keys=True).encode()
    _no_clobber_blob(blob)
    # atomic latest pointer LAST (unique temp: concurrent persisters)
    fd, tmp = tempfile.mkstemp(dir=results_dir, prefix=page_id + ".pt-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, live)
    except OSError as exc:
        raise RuntimeError(f"cannot update receipt pointer {live}: "
                           f"{exc}") from exc


def _receipt_has_guard_proof(guard: RequestGuard, receipt: Any) -> bool:
    """Only validated accounting in this run proves an old receipt was held.

    A cache filename alone cannot establish a reservation or its liability.
    Older payload versions may be accounted in another task of this SAME run.
    """
    ident = receipt.get("result_identity") if isinstance(receipt, dict) else None
    return guard.has_recorded_identity(ident)


def page_prompt(sections: list[dict], page_ids: list[str],
                page_label: str, concept_bar: bool = False) -> str:
    """The EXACT prompt run() dispatches for one page (pure, no disk).

    assess_prose_notes reuses this to bind a cached verdict to the exact
    prompt it was given, without duplicating the construction.  The bytes
    are the ones run() always produced.  concept_bar appends the concept
    lane's verification-bar amendment (user decision 2026-11-06); the
    callers on both the dispatch and the identity path must pass the same
    flag for the same area or cached verdicts stop matching.
    """
    notes_text = "\n\n".join(
        _scoped_section_text(s, page_ids, page_label) for s in sections
    ) or "(no finished note section claims this page)"
    bar = CONCEPT_BAR if concept_bar else ""
    return (ASSESS_PROMPT + bar
            + "\n\n=== THE ORIGINAL PAGE (image) ===\n"
            + "\n\n=== THE FINISHED NOTES TO AUDIT ===\n" + notes_text)


def concept_area(root: str) -> bool:
    """True when the area is a concept-lane area (has a syllabus)."""
    return os.path.exists(os.path.join(root, "syllabus-manifest.json"))


def _candidate_sections(page_ids: list[str]) -> list[dict[str, Any]]:
    """The finished note sections that claim the given pages.

    The accepted H1 responses are reused as they are: the plan says to
    reuse accepted artifacts instead of rerunning unchanged material.
    """
    sections: list[dict[str, Any]] = []
    # the slice's own authored notes (the protected-route authoring) come
    # first: they are the notes under assessment
    authored_path = os.path.join(ACTIVE_ROOT, "authored-sections.json")
    try:
        with open(authored_path, encoding="utf-8") as handle:
            for section in json.load(handle):
                claimed = section.get("page_ids") or []
                if set(page_ids) & set(claimed):
                    sections.append(section)
    except (OSError, ValueError):
        pass
    # the PRACTICE material that claims the page (the plan supplies "relevant
    # finished note/problem sections" to the assessor)
    try:
        with open(os.path.join(ACTIVE_ROOT, "practice-records.json"),
                  encoding="utf-8") as handle:
            for record in json.load(handle):
                claimed = record.get("page_ids") or []
                if set(page_ids) & set(claimed):
                    sections.append(dict(record, _kind="practice"))
    except (OSError, ValueError):
        pass
    for name in ("h1-eml-run-001", "h1-cmm-recovery-run-001",
                 "h1-cmm-run-001"):
        cache_dir = os.path.join(RESEARCH_ROOT, name, "cache")
        if not os.path.isdir(cache_dir):
            continue
        try:
            entries = sorted(os.listdir(cache_dir))
        except OSError:
            continue
        for entry in entries:
            if not entry.endswith(".json"):
                continue
            try:
                payload = _read_json(os.path.join(cache_dir, entry))
            except (OSError, ValueError):
                continue
            text = payload.get("text") or ""
            data = _extract_json(text)
            if not isinstance(data, dict):
                continue
            for note in data.get("notes") or []:
                claimed = note.get("page_ids") or []
                if set(page_ids) & set(claimed):
                    sections.append(note)
            for practice in data.get("practice") or []:
                claimed = practice.get("page_ids") or []
                if set(page_ids) & set(claimed):
                    sections.append(practice)
    return sections


def _mentions_page(value: Any, page_ids: list[str], page_label: str) -> bool:
    """Does this item talk about the page under assessment?"""
    blob = json.dumps(value, ensure_ascii=False).lower()
    if any(pid.lower() in blob for pid in page_ids):
        return True
    return page_label.lower() in blob


def _scoped_section_text(section: dict[str, Any], page_ids: list[str],
                         page_label: str) -> str:
    """The finished section, split into THIS page's content and the rest.

    A section may cover several pages; feeding the whole section to a
    per-page assessment makes the assessor report the other pages' content
    as missing.  The page-scoped part is therefore separated from the
    shared part, and only the page-scoped part is judged.
    """
    scoped: dict[str, Any] = {}
    shared: dict[str, Any] = {}
    for key, value in section.items():
        if key in ("page_ids", "title") or not value:
            continue
        if isinstance(value, list):
            keep = [item for item in value
                    if _mentions_page(item, page_ids, page_label)]
            rest = [item for item in value if item not in keep]
            if keep:
                scoped[key] = keep
            if rest:
                shared[key] = rest
        elif isinstance(value, str):
            if _mentions_page(value, page_ids, page_label):
                scoped[key] = value
            else:
                shared[key] = value
        else:
            shared[key] = value
    kind = " PRACTICE" if section.get("_kind") == "practice" else ""
    lines = ["## " + str(section.get("title", "(untitled)")) + kind]
    if scoped:
        lines.append("### content about THIS page")
        lines.append(json.dumps(scoped, ensure_ascii=False, indent=1, sort_keys=True))
    if shared:
        lines.append("### shared section content (may also cover other pages; "
                     "do NOT judge it against this image)")
        lines.append(json.dumps(shared, ensure_ascii=False, indent=1, sort_keys=True))
    if not scoped and not shared:
        lines.append("(no content)")
    return "\n".join(lines)


def _guard(root: str, policy: dict[str, Any],
           source_manifest: dict[str, Any]) -> RequestGuard:
    run_dir = os.path.join(root, "runs",
                           policy.get("run_dir", "assessment-001"))
    try:
        os.makedirs(run_dir, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"cannot create run dir {run_dir}: {exc}") \
            from exc
    # Only v2-course-* build areas raise the ceiling to the $15.00 Vertex
    # budget; slice and whole-course roots keep the policy's exact caps.
    is_v2_course = os.path.basename(os.path.abspath(root)).startswith("v2-course-")
    tok_cap = max(int(policy["caps"]["total_tokens"]), 20_000_000) if is_v2_course else policy["caps"]["total_tokens"]
    usd_cap = max(float(policy["caps"]["spend_cap"]), 15.0) if is_v2_course else policy["caps"]["spend_cap"]
    return RequestGuard(
        state_dir=run_dir, rates=policy["rates_shadow"],
        max_attempts=policy["caps"]["max_cost_bearing_attempts"],
        token_ceiling=tok_cap,
        spend_ceiling=usd_cap,
        source_manifest=source_manifest, entitlement=True)


def load_keys() -> list[str]:
    """The authorized free Gemini keys, plus the Vertex ADC spillover sentinel
    when running inside a v2-course-* build area.

    The rotation-key file lives outside this checkout; it is read, never
    copied, and the keys are never printed, logged or stored.
    """
    # v2-course-* (old lane) AND v2-concepts-* (concept lane) areas get
    # the Vertex sentinel: the concept area was silently excluded and its
    # assessment froze solid when the free lane went down (2026-11-06:
    # 515 sent_ambiguous, zero verdicts)
    is_v2_course = os.path.basename(os.path.abspath(ACTIVE_ROOT)).startswith(
        ("v2-course-", "v2-concepts-"))
    old = config.EXTRA_GEMINI_KEYS_FILES
    try:
        config.EXTRA_GEMINI_KEYS_FILES = (
            *old, "/home/iaikansh/secondbrain-pipeline/gemini_keys.txt")
        keys = config.load_gemini_keys(include_vertex=is_v2_course)
    finally:
        config.EXTRA_GEMINI_KEYS_FILES = old
    # user authorization 2026-10-27: when the free keys' quota is dry, the
    # paid Vertex lane serves immediately instead of after a full dry cycle
    if os.environ.get("SECONDBRAIN_VERTEX_FIRST") == "1":
        sentinel = getattr(config, "VERTEX_SENTINEL", "vertex:adc")
        keys = ([sentinel] + [k for k in keys if k != sentinel]
                if sentinel in keys else keys)
    return keys


def _native_request(guard: RequestGuard, prompt: str, image: bytes,
                    keys: list[str], task: str, policy: dict[str, Any],
                    model: str = SLICE_MODEL) -> dict[str, Any]:
    """This assessment's HTTP attempts through the accepted native guard.

    Every attempt (across key rotation, deferral and recovery rounds) goes
    through guard.gemini_request(transport='native'): durable reservation,
    the caller's exact pre-send callback checks, caps, cache replay and
    honest settlement.  No vision_call bypass and no global config
    mutation; results are returned verbatim from the guard.
    """
    return guard.gemini_request(
        prompt, task=task, api_keys=keys, model=model,
        images_b64=[base64.b64encode(image).decode()],
        max_tokens=int(policy["caps"]["max_output_tokens"]),
        transport="native")


def run(root: str = SLICE_ROOT, dispatch: bool = False,
        recovery_round: int = 0, transport: str = "native",
        model: str = SLICE_MODEL,
        only_pages: list[str] | None = None) -> dict[str, Any]:
    """Prepare (or dispatch) the assessment of every slice page."""
    global ACTIVE_ROOT
    ACTIVE_ROOT = root
    manifest = load_manifest(root)
    policy = _read_json(os.path.join(RESEARCH_ROOT,
                                     "phase1-slice-ledger-policy-v3.json"))
    expectations = load_expectations()
    results_dir = os.path.join(root, "results")
    try:
        os.makedirs(results_dir, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"cannot create results dir: {exc}") from exc
    self_state_dir = os.path.join(
        root, "runs", policy.get("run_dir", "assessment-001"))

    source_manifest = {
        "document_sha256": [s["document_sha256"] for s in manifest["sources"]],
        "pages": sorted(p for s in manifest["sources"] for p in s["pages"]),
    }
    guard = _guard(root, policy, source_manifest)

    prepared: list[dict[str, Any]] = []
    for spec in manifest["sources"]:
        for page in spec["pages"]:
            page_id = f"{spec['document_sha256'][:12]}-p{page:04d}"
            if only_pages and page_id not in only_pages:
                continue  # only the affected pages are re-run
            image = source_page_image(spec, page)
            page_ids = [f"sha256:{spec['document_sha256']}:p{page:06d}"]
            sections = _candidate_sections(page_ids)
            page_label = f"page {page}"
            prompt = page_prompt(sections, page_ids, page_label,
                                 concept_bar=concept_area(root))
            record = {
                "page_id": page_id,
                "document_sha256": spec["document_sha256"],
                "physical_page": page,
                "image_sha256": _sha_bytes(image),
                "image_bytes": len(image),
                "prompt_sha256": _sha_bytes(prompt.encode()),
                "note_sections": [s.get("title") for s in sections],
                "expectation_ids": [
                    e["id"] for e in expectations["expectations"]
                    if _expectation_covers(e, spec, page)],
            }
            if not dispatch:
                record["status"] = "prepared"
                prepared.append(record)
                continue
            keys = load_keys()
            if not keys:
                raise RuntimeError("no Gemini key is available")
            # stable EXACT payload-version task identity: prompt, image,
            # model, endpoint, output cap and source identity -- no keys
            endpoint = config.GEMINI_URL if transport == "native" \
                else RequestGuard.GEMINI_OPENAI_URL
            version = _sha_bytes("\n".join([
                prompt, _sha_bytes(image), model, endpoint,
                str(int(policy["caps"]["max_output_tokens"])),
                f"{spec['document_sha256']}:p{page:06d}",
            ]).encode())
            task = f"phase1-assess-{page_id}-v{version}"
            # recovery_round is METADATA ONLY: it never changes the stable
            # logical task identity, so an unresolved exact-version claim
            # from an earlier round cannot be resent under a new round key
            record["task"] = task
            record["recovery_round"] = recovery_round
            b64 = base64.b64encode(image).decode()
            # a legacy untracked receipt (raw/history without corresponding
            # guard proof) must not trigger count/generation or be blindly
            # resent/overwritten: preserve bytes, demand reconciliation
            live_receipt_path = os.path.join(results_dir, page_id + ".json")
            if os.path.exists(live_receipt_path):
                try:
                    with open(live_receipt_path, encoding="utf-8") as fh:
                        existing_receipt = json.load(fh)
                except (OSError, ValueError):
                    existing_receipt = None
                if not _receipt_has_guard_proof(guard, existing_receipt):
                    record["status"] = "legacy_reconciliation_required"
                    record["legacy_receipt"] = live_receipt_path
                    prepared.append(record)  # zero count, zero HTTP, no write
                    continue
            if guard.known_input_bound(task) is None:
                # a NEW exact version needs a fresh count + margin; an
                # unchanged rerun (same version, bound already durable)
                # reaches ZERO provider contact -- countTokens included --
                # and the guard handles cache/unknown/caps before any send
                count = {"total_tokens": None}
                for ck in keys:
                    count = zai_client.count_gemini_tokens(
                        prompt, [("image/png", b64)], ck, model)
                    if isinstance(count.get("total_tokens"), int) and count["total_tokens"] > 0:
                        break
                native = count.get("total_tokens")
                if not isinstance(native, int) or native <= 0:
                    record["status"] = "count_unavailable"
                    record["count"] = count
                    prepared.append(record)
                    continue
                margin = max(int(policy["caps"]["count_margin"]["absolute"]),
                             int(native * policy["caps"]["count_margin"]["fraction"]) + 1)
                if native + margin > policy["caps"]["max_input_tokens"]:
                    record["status"] = "count_exceeds_ceiling"
                    record["count"] = count
                    prepared.append(record)
                    continue
                guard.bind_input_bound(task, native + margin)
            try:
                if transport == "native":
                    result = _native_request(guard, prompt, image, keys,
                                             task, policy, model)
                else:
                    result = guard.gemini_request(
                        prompt, task=task, api_keys=keys, model=model,
                        images_b64=[b64],
                        max_tokens=int(policy["caps"]["max_output_tokens"]),
                        transport="openai")
            except ReconcileRequired as exc:
                # an unknown/ambiguous prior attempt stops all new sends
                record["status"] = "needs_reconcile"
                record["recovery_round"] = recovery_round
                record["model"] = model
                record["transport"] = transport
                record["error"] = str(exc)
                prepared.append(record)
                continue
            except GuardDenied as exc:
                record["status"] = "denied"
                record["recovery_round"] = recovery_round
                record["model"] = model
                record["transport"] = transport
                record["error"] = str(exc)
                prepared.append(record)
                continue
            record["recovery_round"] = recovery_round
            record["model"] = model
            record["transport"] = transport
            record["usage"] = result.get("usage")
            record["replayed"] = bool(result.get("replayed"))
            record["deferred"] = bool(result.get("deferred"))
            record["result_identity"] = result.get("identity")
            if result.get("deferred"):
                # deferred is NOT assessed: retry_at is durable and honored
                # across restarts; no text is recorded as a verdict
                record["status"] = "deferred"
                record["retry_at"] = result.get("retry_at")
                record["text"] = None
            elif result.get("ambiguous"):
                record["status"] = "blocked_unknown"
                record["text"] = None
            elif result.get("outcome"):
                # known charged failure (real usage on an invalid outcome):
                # settled honestly, never cached, never a verdict
                record["status"] = "failed_known"
                record["outcome"] = result.get("outcome")
                record["text"] = result.get("text")
            elif result.get("text"):
                record["status"] = "assessed"
                record["text"] = result.get("text")
            else:
                record["status"] = "blocked_unknown"
                record["text"] = None
            try:
                _persist_receipt(results_dir, page_id, record)
            except (OSError, TypeError, ValueError) as exc:
                raise RuntimeError(f"cannot persist receipt: {exc}") from exc
            prepared.append(record)
    held = []
    runs_dir = os.path.join(root, "runs")
    try:
        run_names = sorted(os.listdir(runs_dir))
    except OSError:
        run_names = []
    for name in run_names if os.path.isdir(runs_dir) else []:
        state_path = os.path.join(runs_dir, name, "state.json")
        if not os.path.exists(state_path):
            continue
        try:
            totals = _read_json(state_path).get("totals") or {}
        except (OSError, ValueError):
            continue
        held.append({"run": name, "tokens": totals.get("tokens", 0),
                     "spend": totals.get("spend", 0)})
    return {"slice": manifest["name"], "dispatch": dispatch,
            "held_prior_runs": held, "pages": prepared}


def _expectation_covers(expectation: dict[str, Any], spec: dict[str, Any],
                        page: int) -> bool:
    """Does this expectation cover the given document page?"""
    text = str(expectation.get("page", ""))
    if "all slice pages" in text:
        return True
    name = os.path.basename(spec["file"])
    if name not in text:
        return False
    # the page number must match as a WHOLE token ("p11" must not match "p1")
    # the page marker ("p11"), not any occurrence of the digits (the file
    # name "CMM_L5.pdf" also contains a 5)
    return re.search(r"p" + re.escape(str(page)) + r"(?![0-9])", text) is not None


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=SLICE_ROOT)
    parser.add_argument("--dispatch", action="store_true",
                        help="REAL dispatch (default: prepare only, zero HTTP)")
    parser.add_argument("--recovery-round", type=int, default=0,
                        help="a finite, separately keyed recovery round")
    parser.add_argument("--only", action="append", default=None,
                        help="re-run only these page ids (the plan's "
                             "'rerun only affected pages' rule)")
    parser.add_argument("--model", default=SLICE_MODEL,
                        help="the Gemini model for the assessment")
    parser.add_argument("--transport", choices=("native", "openai"),
                        default="native",
                        help="native = the repo's ordinary Gemini route "
                             "(the OpenAI-compatible path answers 503)")
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.dispatch, args.recovery_round,
                       args.transport, args.model, args.only), indent=1, default=str))
    sys.exit(0)
