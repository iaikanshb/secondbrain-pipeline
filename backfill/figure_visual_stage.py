#!/usr/bin/env python3
"""figure_visual_stage.py — STAGED visual-first analysis for figure-class pages
of the adopted Phase 1 slice (CMM_L4 + CMM_L3, 46 pages), implementing the
primary's recorded decision docs/PHASE1_PAIRED_ROUTE_DECISION.json (policy 3,
STAGED_NOT_ADOPTED).

Per that decision:
  - scope: figure-class slice pages only (figure/photo/diagram/graph slides
    and sparse-text slides with figures); OCR-first stays for text-dense and
    equation pages;
  - exact labels, numbers and symbols come from the OCR cache / native text
    layer; the visual response contributes structure and relationships;
  - authoring guards are encoded in the request: explicit counts of repeated
    items, approximate markings for between-tick plot readings, and a
    not_on_slide field separating model explanations from slide facts.

Writes only to the state dir (raw responses + figure_stage_v1/ records).
The live vault is never touched; no route becomes default. Reuse-first:
pages with an existing valid Route B response (phase1_paired_v2_raw_*.json
or the phase-1 smoke test) are never re-requested. Requests: one per pair of
still-missing pages, one attempt each, no retry loop; the first failure
stops all further requests. Pair cap FIGURE_PAIR_CAP fails loudly.
"""
import base64
import glob
import json
import os
import sys
import time

sys.path.insert(0, "/home/iaikansh/Work/SecondBrainPipelineV2")
import pymupdf
import gemini_client

RES = os.path.expanduser("~/Documents/second-brain/02-Resources")
TR = "/home/iaikansh/Work/SecondBrainPipelineV2/backfill/transcripts"
EXPECT = "/home/iaikansh/Work/SecondBrainPipelineV2/docs/PHASE1_SLICE_EXPECTATIONS.json"
STATE = "/home/iaikansh/.local/state/secondbrain-development"
OUT = os.path.join(STATE, "figure_stage_v1")
LEDGER = "/home/iaikansh/Work/SecondBrainPipelineV2/logs/request_ledger.jsonl"

SLICE_PDFS = ["CMM_L3.pdf", "CMM_L4.pdf"]
# Figure-class classifier (primary's definition, "sparse-text slides with
# figures"): native text <= SPARSE_TEXT_CHARS and image area >= MIN_IMAGE_AREA.
# Calibrated 2026-10-25 against all 46 slice pages: captures every primary-
# typed figure page (L3 p5/p11/p12/p13/p14); excludes text-dense pages
# (>= 140 chars) per the OCR-first condition. Borderline pages excluded by
# these thresholds are listed in the manifest for the primary to widen.
SPARSE_TEXT_CHARS = 130
MIN_IMAGE_AREA = 0.25
FIGURE_PAIR_CAP = 8

# Route B request shape (render + payload) as judged in phase1_paired_v2,
# plus the three authoring guards from the route decision.
PROMPT = """You are analyzing TWO lecture slide images, shown IN ORDER. Each is accompanied by its native text layer.

Page IDs in order: %s.

Respond with ONLY a JSON array (no prose, no fences), one object per page, in the same order:
[{"page_id": "<exact id>", "content_type": "<slide kind>", "teachable_items": ["<each distinct teachable fact/definition/number, quoting exact numbers, axis values and labels from THAT page>"], "figure_description": "<axes, curves, zones, labels if a figure is present>", "uncertainties": ["<anything illegible or ambiguous>"], "not_on_slide": ["<your explanations or inferences that are NOT printed on the slide — empty list if none>"]}]

Rules: cite numbers exactly as they appear; NEVER mix content between pages; every item must come only from its own page image/text.
When a page shows repeated visual items (circles, arrows, traces, panels, columns), state the exact count with its breakdown (e.g. "seven circles: three filled, four unfilled"); if you cannot count them exactly, say so in uncertainties.
Numbers read between labelled ticks are approximate: mark them "approx." and quote the printed tick/axis labels exactly.
Keep teachable_items to what the slide itself shows or states; put your added explanations in not_on_slide."""


def pid(pdf, pno):
    return f"{pdf}:p{pno}"


def render(pdf, pno):
    # same request-image geometry as the judged phase1_paired_v2 run
    doc = pymupdf.open(os.path.join(RES, pdf)); page = doc[pno - 1]
    zoom = 2339 / page.rect.width
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
    data = pix.tobytes("png"); text = page.get_text(); doc.close()
    return data, text


def page_metrics(pdf, pno):
    doc = pymupdf.open(os.path.join(RES, pdf))
    page = doc[pno - 1]
    ntxt = len(page.get_text().strip())
    infos = page.get_image_info()
    parea = abs(page.rect)
    iarea = sum(abs(pymupdf.Rect(x["bbox"])) for x in infos if x["bbox"])
    doc.close()
    return ntxt, (iarea / parea if parea else 0.0)


def classify(ntxt, img_area):
    return ntxt <= SPARSE_TEXT_CHARS and img_area >= MIN_IMAGE_AREA


def figure_class_pages():
    """Primary-typed figure pages UNION strict-classifier pages, slice only."""
    EX = json.load(open(EXPECT))["expectations"]
    typed = {e["page"] for e in EX if e["type"] == "figure"}
    out, metrics, borderline = [], {}, []
    for pdf in SLICE_PDFS:
        doc = pymupdf.open(os.path.join(RES, pdf))
        n = len(doc)
        doc.close()
        for pno in range(1, n + 1):
            label = f"{pdf} p{pno}"
            ntxt, img_area = page_metrics(pdf, pno)
            metrics[pid(pdf, pno)] = {"native_text_chars": ntxt,
                                      "image_area_ratio": round(img_area, 4)}
            is_typed = label in typed
            if is_typed or classify(ntxt, img_area):
                out.append((pid(pdf, pno), is_typed, ntxt, img_area))
            elif ntxt <= 250 and img_area >= 0.2:
                borderline.append({"page": label, "native_text_chars": ntxt,
                                   "image_area_ratio": round(img_area, 3)})
    return out, metrics, borderline


def ledger_lines():
    try:
        with open(LEDGER) as h:
            return sum(1 for _ in h)
    except FileNotFoundError:
        return 0


def check_ids(parsed, ids):
    if not isinstance(parsed, list):
        return f"response is not a JSON array ({type(parsed).__name__})"
    if len(parsed) != len(ids):
        return f"expected {len(ids)} page objects, got {len(parsed)}"
    got = []
    for i, o in enumerate(parsed):
        if not isinstance(o, dict) or "page_id" not in o:
            return f"object {i} has no page_id"
        got.append(o["page_id"])
    if got != ids:
        return f"page_id mismatch: requested {ids}, got {got}"
    return None


def parse_raw(raw):
    return json.loads(gemini_client._extract_json_block(raw))


def load_existing_responses():
    """Reuse-first: every valid per-page Route B response already on disk."""
    responses = {}
    for n in (1, 2, 3):
        p = os.path.join(STATE, f"phase1_paired_v2_raw_{n}.json")
        if not os.path.exists(p):
            continue
        saved = json.load(open(p))
        try:
            arr = parse_raw(saved["raw"])
        except Exception:
            continue
        if check_ids(arr, saved.get("ids", [])) is None:
            for o in arr:
                responses[o["page_id"]] = {
                    "response": o,
                    "provenance": f"reused: phase1_paired_v2_raw_{n}.json"}
    smoke_p = os.path.join(STATE, "phase1_smoke_test_result.json")
    if os.path.exists(smoke_p):
        arr = json.load(open(smoke_p))["response_array"]
        if check_ids(arr, [o["page_id"] for o in arr]) is None:
            for o in arr:
                responses.setdefault(o["page_id"], {
                    "response": o,
                    "provenance": "reused: phase1_smoke_test_result.json"})
    # this script's own earlier raws, so a rerun after a partial failure
    # never re-pays a pair that already succeeded
    for p in sorted(glob.glob(os.path.join(OUT, "raw_pair_*.json"))):
        saved = json.load(open(p))
        try:
            arr = parse_raw(saved["raw"])
        except Exception:
            continue
        if check_ids(arr, saved.get("ids", [])) is None:
            for o in arr:
                responses.setdefault(o["page_id"], {
                    "response": o,
                    "provenance": f"reused: figure_stage_v1/{os.path.basename(p)}"})
    return responses


def pair_pages(needs):
    """Pair same-PDF pages in order; cross-PDF only for an odd remainder."""
    by_pdf = {}
    for p in needs:
        by_pdf.setdefault(p.split(":")[0], []).append(p)
    pairs, leftover = [], []
    for pdf, ps in by_pdf.items():
        ps.sort(key=lambda x: int(x.rsplit("p", 1)[1]))
        for i in range(0, len(ps) - 1, 2):
            pairs.append((ps[i], ps[i + 1]))
        if len(ps) % 2:
            leftover.append(ps[-1])
    for i in range(0, len(leftover) - 1, 2):
        pairs.append((leftover[i], leftover[i + 1]))
    if len(leftover) % 2:
        raise RuntimeError(f"odd page count cannot be paired: {leftover[-1]}")
    pairs.sort(key=lambda pr: (pr[0].split(":")[0], int(pr[0].rsplit("p", 1)[1])))
    return pairs


def build_payload(pair):
    imgs, texts = [], []
    for p in pair:
        pdf, pno = p.rsplit(":", 1)[0], int(p.rsplit("p", 1)[1])
        data, text = render(pdf, pno)
        imgs.append(("image/png", base64.b64encode(data).decode()))
        texts.append(f'=== NATIVE TEXT for page "{p}" ===\n{text}\n')
    parts = ([{"text": PROMPT % json.dumps(list(pair))},
              {"text": "\n".join(texts)}] +   # exact native strings ride along
             [{"inline_data": {"mime_type": m, "data": d}} for m, d in imgs])
    return {"contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 8192,
                                 "candidateCount": 1}}


def merged_record(p, metrics, ocr, visual, id_check):
    """Strings from OCR/native, structure from the visual response."""
    return {
        "page_id": p,
        "figure_class_metrics": metrics,
        "exact_strings": {
            "native_text_render_note": "native text layer ships in the request payload",
            "ocr_text": ocr.get("text"),
            "ocr_source": ocr.get("source"),
            "ocr_reasons": ocr.get("reasons"),
        },
        "visual_structure": visual,
        "provenance": {"visual": None, "id_check": id_check},
        "authoring_guards": {
            "strings": "take exact labels/numbers/symbols from exact_strings.ocr_text or the native layer",
            "structure": "take relationships/layout from visual_structure",
            "not_on_slide": "visual_structure.not_on_slide items must never enter notes as slide facts",
            "counts": "explicit counts in teachable_items are binding; recount if contradicted",
            "approx": "plot readings marked approx. are approximate",
        },
    }


def main():
    os.makedirs(OUT, exist_ok=True)   # raw_pair_*.json land here during the loop
    fig_pages, metrics, borderline = figure_class_pages()
    existing = load_existing_responses()
    needs = [p for p, *_ in fig_pages if p not in existing]
    pairs = pair_pages(needs)

    print(f"figure-class pages: {len(fig_pages)} "
          f"({sum(1 for p, t, *_ in fig_pages if t)} primary-typed); "
          f"reused: {len(fig_pages) - len(needs)}; to request: {len(needs)} "
          f"in {len(pairs)} pairs", flush=True)
    if len(pairs) > FIGURE_PAIR_CAP:
        raise RuntimeError(f"{len(pairs)} pairs exceeds cap {FIGURE_PAIR_CAP}")
    for pair in pairs:
        print("  pair:", pair, flush=True)
    for b in borderline:
        print("  borderline (excluded):", b, flush=True)

    led_before = ledger_lines()
    responses = {}
    requests_made, failures = 0, []
    for n, pair in enumerate(pairs, 1):
        payload = build_payload(pair)
        raw_path = os.path.join(OUT, f"raw_pair_{n}.json")
        requests_made += 1
        print(f"pair {n} {list(pair)}: requesting ({requests_made}/{len(pairs)}) ...",
              flush=True)
        t0 = time.time()
        try:
            resp = gemini_client._post(payload,
                                       validate=gemini_client._require_text,
                                       role="vision", timeout=120)
            raw = gemini_client._text_of(resp)
            with open(raw_path, "w") as h:   # saved BEFORE parsing
                json.dump({"ids": list(pair),
                           "saved": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                  time.gmtime()),
                           "prompt": "figure_visual_stage v1 (guarded)",
                           "raw": raw}, h, indent=1)
        except Exception as e:
            print(f"pair {n}: REQUEST FAILED {type(e).__name__}: {str(e)[:200]}",
                  flush=True)
            failures.append(f"pair {n} {list(pair)}: {type(e).__name__}: "
                            f"{str(e)[:200]}")
            break
        try:
            parsed = parse_raw(raw)
        except Exception as e:
            print(f"pair {n}: PARSE FAILED (raw kept): {e}", flush=True)
            failures.append(f"pair {n}: parse failed (raw kept)")
            break
        err = check_ids(parsed, list(pair))
        if err:
            print(f"pair {n}: ID MISMATCH (raw kept): {err}", flush=True)
            failures.append(f"pair {n}: {err}")
            break   # same invariant as request/parse failures: stop everything
        for o in parsed:
            responses[o["page_id"]] = {"response": o,
                                       "provenance": "new request (this run)"}
        print(f"pair {n}: OK, IDs verified ({time.time() - t0:.0f}s)", flush=True)
        time.sleep(3)
    led_after = ledger_lines()

    records = {}
    for p, is_typed, ntxt, img_area in fig_pages:
        src = responses.get(p) or existing.get(p)
        ocr = json.load(open(os.path.join(
            TR, p.rsplit(":", 1)[0] + ".pages.json")))["assessments"][
                int(p.rsplit("p", 1)[1]) - 1]
        rec = merged_record(p, metrics[p], ocr,
                            src["response"] if src else None,
                            "ok" if src else "missing")
        rec["provenance"]["visual"] = src["provenance"] if src else None
        rec["figure_class_metrics"]["primary_typed_figure"] = is_typed
        records[p] = rec
    with open(os.path.join(OUT, "figure_stage_records.json"), "w") as h:
        json.dump(records, h, indent=1)

    manifest = {
        "schema": "secondbrain.figure-stage/1",
        "status": "STAGED_NOT_ADOPTED (per docs/PHASE1_PAIRED_ROUTE_DECISION.json)",
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "classifier": {"sparse_text_chars": SPARSE_TEXT_CHARS,
                       "min_image_area": MIN_IMAGE_AREA,
                       "union_primary_typed_figure": True},
        "figure_class_pages": [p for p, *_ in fig_pages],
        "borderline_excluded": borderline,
        "requests": {"planned_pairs": [list(x) for x in pairs],
                     "made": requests_made, "failures": failures},
        "ledger": {"before": led_before, "after": led_after,
                   "delta": led_after - led_before},
        "records": os.path.join(OUT, "figure_stage_records.json"),
    }
    with open(os.path.join(OUT, "manifest.json"), "w") as h:
        json.dump(manifest, h, indent=1)

    missing = [p for p in records if records[p]["provenance"]["visual"] is None]
    print(f"\nSUMMARY: {len(records)} figure-class records; "
          f"{len(records) - len(missing)} with visual response "
          f"({sum(1 for p, *_ in fig_pages if p in existing)} reused); "
          f"requests {requests_made}/{len(pairs)}; "
          f"ledger {led_before} -> {led_after} (+{led_after - led_before})",
          flush=True)
    for f in failures:
        print("  FAILURE:", f, flush=True)
    print("  records:", os.path.join(OUT, "figure_stage_records.json"),
          flush=True)
    sys.exit(0 if not missing and not failures else 1)


if __name__ == "__main__":
    main()
