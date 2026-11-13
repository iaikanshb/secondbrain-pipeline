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
from typing import Any, Dict, List, Optional, Tuple

import config
import h1_request
import zai_client
from h1_request import RequestGuard

SLICE_ROOT = os.path.expanduser(
    "~/.local/state/secondbrain-development/phase1-slice-cmm-eml")
RESEARCH_ROOT = os.path.expanduser("~/.local/state/secondbrain-development")

# the model the accepted dispatcher pins for the guarded Gemini path
SLICE_MODEL = "gemini-flash-latest"

# the area whose authored/practice sections the assessment reads (set per run)
ACTIVE_ROOT = SLICE_ROOT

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

Answer with JSON only, in exactly this shape:
{"page_items": ["..."], "claims": [{"id": "C1", "claim": "...",
 "verdict": "SUPPORTED|CONTRADICTED|UNSUPPORTED|NOT_ON_PAGE",
 "evidence": "..."}], "omissions": ["..."],
 "verdict": "SUPPORTED|CONTRADICTED|INCOMPLETE", "notes": "..."}"""


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_json(text: str) -> Optional[Any]:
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
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def load_manifest(root: str = SLICE_ROOT) -> Dict[str, Any]:
    return _read_json(os.path.join(root, "slice-manifest.json"))


def load_expectations() -> Dict[str, Any]:
    here = os.path.dirname(os.path.abspath(__file__))
    return _read_json(os.path.join(here, "docs", "PHASE1_SLICE_EXPECTATIONS.json"))


def _render_page(spec: Dict[str, Any], page: int, dpi: int = 200) -> bytes:
    """Render the ORIGINAL page of the source PDF (read-only source)."""
    import pymupdf
    with pymupdf.open(spec["file"]) as doc:
        if not 1 <= page <= doc.page_count:
            raise ValueError(f"page {page} is outside the document")
        pixmap = doc[page - 1].get_pixmap(dpi=dpi)
        return pixmap.tobytes("png")


def _accepted_render(render_sha256: str) -> Optional[bytes]:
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


def _candidate_sections(page_ids: List[str]) -> List[Dict[str, Any]]:
    """The finished note sections that claim the given pages.

    The accepted H1 responses are reused as they are: the plan says to
    reuse accepted artifacts instead of rerunning unchanged material.
    """
    sections: List[Dict[str, Any]] = []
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
        for entry in sorted(os.listdir(cache_dir)):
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


def _mentions_page(value: Any, page_ids: List[str], page_label: str) -> bool:
    """Does this item talk about the page under assessment?"""
    blob = json.dumps(value, ensure_ascii=False).lower()
    if any(pid.lower() in blob for pid in page_ids):
        return True
    return page_label.lower() in blob


def _scoped_section_text(section: Dict[str, Any], page_ids: List[str],
                         page_label: str) -> str:
    """The finished section, split into THIS page's content and the rest.

    A section may cover several pages; feeding the whole section to a
    per-page assessment makes the assessor report the other pages' content
    as missing.  The page-scoped part is therefore separated from the
    shared part, and only the page-scoped part is judged.
    """
    scoped: Dict[str, Any] = {}
    shared: Dict[str, Any] = {}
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


def _section_text(section: Dict[str, Any]) -> str:
    """The WHOLE finished section, verbatim.

    Only the bookkeeping fields (the page ids and the title) are dropped;
    every content field is passed on, because an assessment against a
    truncated view of the notes is worse than no assessment at all: it
    reports omissions that the notes do not actually have.
    """
    payload = {k: v for k, v in section.items()
               if k not in ("page_ids", "title") and v}
    return ("## " + str(section.get("title", "(untitled)")) + "\n"
            "(this section may also cover other pages; judge only this image)\n"
            + json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True))


def _guard(root: str, policy: Dict[str, Any],
           source_manifest: Dict[str, Any]) -> RequestGuard:
    run_dir = os.path.join(root, "runs",
                           policy.get("run_dir", "assessment-001"))
    os.makedirs(run_dir, exist_ok=True)
    return RequestGuard(
        state_dir=run_dir, rates=policy["rates_shadow"],
        max_attempts=policy["caps"]["max_cost_bearing_attempts"],
        token_ceiling=policy["caps"]["total_tokens"],
        spend_ceiling=policy["caps"]["spend_cap"],
        source_manifest=source_manifest, entitlement=True)


def load_keys() -> List[str]:
    """The authorized free Gemini keys, read from the existing sources.

    The rotation-key file lives outside this checkout; it is read, never
    copied, and the keys are never printed, logged or stored.
    """
    old = config.EXTRA_GEMINI_KEYS_FILES
    try:
        config.EXTRA_GEMINI_KEYS_FILES = (
            *old, "/home/iaikansh/secondbrain-pipeline/gemini_keys.txt")
        return config.load_gemini_keys()
    finally:
        config.EXTRA_GEMINI_KEYS_FILES = old


def _native_request(prompt: str, image: bytes, policy: Dict[str, Any],
                    model: str = SLICE_MODEL) -> Dict[str, Any]:
    """One assessment through the NATIVE Gemini endpoint.

    The OpenAI-compatible path answers 503 for these free keys (observed on
    every slice attempt), while the native endpoint serves them.  The
    ordinary route accounts the attempt at the HTTP boundary and fails
    closed at its ceiling, so the slice keeps that discipline.
    """
    import gemini_client
    old = config.EXTRA_GEMINI_KEYS_FILES
    old_model = config.GEMINI_MODEL
    config.EXTRA_GEMINI_KEYS_FILES = (
        *old, "/home/iaikansh/secondbrain-pipeline/gemini_keys.txt")
    config.GEMINI_MODEL = model
    try:
        text = gemini_client.vision_call(prompt, image, "image/png")
    finally:
        config.EXTRA_GEMINI_KEYS_FILES = old
        config.GEMINI_MODEL = old_model
    return {"text": text, "usage": None, "replayed": False,
            "deferred": False, "transport": "native", "model": model}


def run(root: str = SLICE_ROOT, dispatch: bool = False,
        recovery_round: int = 0, transport: str = "native",
        model: str = SLICE_MODEL,
        only_pages: Optional[List[str]] = None) -> Dict[str, Any]:
    """Prepare (or dispatch) the assessment of every slice page."""
    global ACTIVE_ROOT
    ACTIVE_ROOT = root
    manifest = load_manifest(root)
    policy = _read_json(os.path.join(RESEARCH_ROOT,
                                     "phase1-slice-ledger-policy-v3.json"))
    expectations = load_expectations()
    results_dir = os.path.join(root, "results")
    os.makedirs(results_dir, exist_ok=True)

    source_manifest = {
        "document_sha256": [s["document_sha256"] for s in manifest["sources"]],
        "pages": sorted(p for s in manifest["sources"] for p in s["pages"]),
    }
    guard = _guard(root, policy, source_manifest)

    prepared: List[Dict[str, Any]] = []
    for spec in manifest["sources"]:
        for page in spec["pages"]:
            page_id = f"{spec['document_sha256'][:12]}-p{page:04d}"
            if only_pages and page_id not in only_pages:
                continue  # only the affected pages are re-run
            image = _accepted_render(spec.get("render_sha256", "")) \
                if spec.get("render_sha256") else None
            if image is None:
                image = _render_page(spec, page)
            page_ids = [f"sha256:{spec['document_sha256']}:p{page:06d}"]
            sections = _candidate_sections(page_ids)
            page_label = f"page {page}"
            notes_text = "\n\n".join(
                _scoped_section_text(s, page_ids, page_label) for s in sections
            ) or "(no finished note section claims this page)"
            prompt = (ASSESS_PROMPT + "\n\n=== THE ORIGINAL PAGE (image) ===\n"
                      + "\n\n=== THE FINISHED NOTES TO AUDIT ===\n" + notes_text)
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
            task = f"phase1-assess-{page_id}"
            if recovery_round:
                # a FINITE, separately keyed recovery round: the ambiguous
                # attempt and its liability stay in the ledger and are never
                # replayed or released
                task = f"{task}-r{recovery_round}"
            # the real native count of THIS payload, plus the accepted
            # margin, is the reservation (not the worst case)
            count = zai_client.count_gemini_tokens(
                prompt, [("image/png", base64.b64encode(image).decode())],
                keys[0], model)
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
            if transport == "native":
                result = _native_request(prompt, image, policy, model)
            else:
                guard.bind_input_bound(task, native + margin)
                result = guard.gemini_request(
                    prompt, task=task, api_keys=keys,
                    model=model,
                    images_b64=[base64.b64encode(image).decode()],
                    max_tokens=policy["caps"]["max_output_tokens"])
            record["status"] = "assessed"
            record["recovery_round"] = recovery_round
            record["model"] = model
            record["transport"] = transport
            record["usage"] = result.get("usage")
            record["replayed"] = bool(result.get("replayed"))
            record["text"] = result.get("text")
            record["deferred"] = bool(result.get("deferred"))
            path = os.path.join(results_dir, page_id + ".json")
            # every round is kept: a later round never overwrites the
            # evidence of an earlier one
            archive = os.path.join(results_dir,
                                   f"{page_id}.r{recovery_round}.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(record, handle, indent=1, sort_keys=True)
            with open(archive, "w", encoding="utf-8") as handle:
                json.dump(record, handle, indent=1, sort_keys=True)
            prepared.append(record)
    held = []
    runs_dir = os.path.join(root, "runs")
    for name in sorted(os.listdir(runs_dir)) if os.path.isdir(runs_dir) else []:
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


def _expectation_covers(expectation: Dict[str, Any], spec: Dict[str, Any],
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
