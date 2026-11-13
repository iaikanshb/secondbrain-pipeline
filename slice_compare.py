#!/usr/bin/env python3
"""slice_compare.py — the offline comparison of the slice against the source.

Two independent checks per page, both mechanical and model-free:

1. **NOTES COVERAGE** (the plan's own model-free check): the source page's
   native-text key tokens (numbers and content terms) against the finished
   note section that claims the page.  The recall fraction is REPORTED with
   its distribution; this module does not invent a pass threshold (the plan
   requires the threshold to be calibrated on the 30-page set).

2. **ASSESSMENT COMPLETENESS** (the false-PASS check): the same key tokens
   against what the ASSESSMENT enumerated.  An assessment that says
   SUPPORTED while most of the page's tokens never appear in its own
   enumeration did not really look at the page.

Tier 1 (the hand-specified expectations in
docs/PHASE1_SLICE_EXPECTATIONS.json) is checked as well: every listed item
must be present in the assessment's enumeration, otherwise the page is a
false-PASS risk.
"""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import slice_assess  # noqa: E402

STOPWORDS = set("""the a an and or of in on at to for with without from by as is are was were
be been being this that these those it its we our you your they their he she his her
not no than then there here when where which who whom what how why all any both each
few more most other some such only own same so too very can will just should now
page pages lecture lectures figure figures table tables slide slides course""".split())


def _key_tokens(text: str) -> List[str]:
    """The page's key tokens: its numbers and its content terms."""
    numbers = re.findall(r"\d+(?:\.\d+)?", text)
    terms = {t for t in re.findall(r"[A-Za-z][A-Za-z\-]{3,}", text.lower())
             if t not in STOPWORDS}
    return numbers + sorted(terms)


def _normalise(text: str) -> str:
    """Fold the notation variants so a LaTeX form matches its plain form."""
    out = text.lower()
    for symbol, name in (("\u03b1", "alpha"), ("\u03b2", "beta"),
                          ("\u03bb", "lambda"), ("\u03b3", "gamma"),
                          ("\u03b8", "theta"), ("\u03c3", "sigma"),
                          ("\u03c1", "rho"), ("\u03bc", "mu")):
        out = out.replace(symbol, name)
    return out.replace("\\", "").replace("_", "")


def _covered(tokens: List[str], blob: str) -> Tuple[int, List[str]]:
    low = _normalise(blob)
    missing = [t for t in tokens if t.lower() not in low]
    return len(tokens) - len(missing), missing


def _native_text(path: str, page: int) -> str:  # noqa: D401
    import pymupdf
    with pymupdf.open(path) as doc:
        if not 1 <= page <= doc.page_count:
            return ""
        text = doc[page - 1].get_text()
        return text if isinstance(text, str) else ""


def compare(root: str = slice_assess.SLICE_ROOT) -> Dict[str, Any]:
    manifest = slice_assess.load_manifest(root)
    expectations = slice_assess.load_expectations()
    tier1 = {e["id"]: e for e in expectations["expectations"]}
    tier1_by_page: Dict[str, List[Dict[str, Any]]] = {}
    for expectation in tier1.values():
        tier1_by_page.setdefault(str(expectation.get("page", "")), []).append(expectation)

    results_dir = os.path.join(root, "results")
    pages: List[Dict[str, Any]] = []
    for spec in manifest["sources"]:
        for page in spec["pages"]:
            page_id = f"{spec['document_sha256'][:12]}-p{page:04d}"
            path = os.path.join(results_dir, page_id + ".json")
            record: Dict[str, Any] = {"page_id": page_id, "page": page,
                                      "document": os.path.basename(spec["file"])}
            if not os.path.exists(path):
                record["status"] = "not_assessed"
                pages.append(record)
                continue
            data = json.load(open(path, encoding="utf-8"))
            assessment = slice_assess._extract_json(data.get("text") or "") or {}
            record["status"] = "assessed"
            record["round"] = data.get("recovery_round")
            record["model"] = data.get("model")
            record["verdict"] = assessment.get("verdict")
            record["claims"] = len(assessment.get("claims") or [])
            record["omissions"] = len(assessment.get("omissions") or [])

            source_text = _native_text(spec["file"], page)
            tokens = _key_tokens(source_text)
            page_ids = [f"sha256:{spec['document_sha256']}:p{page:06d}"]
            sections = slice_assess._candidate_sections(page_ids)
            notes_blob = "\n".join(slice_assess._section_text(s) for s in sections)
            items_blob = " ".join(str(x) for x in (assessment.get("page_items") or []))
            claims_blob = " ".join(
                f"{c.get('claim','')} {c.get('evidence','')}"
                for c in (assessment.get("claims") or []))
            assessed_blob = items_blob + " " + claims_blob
            covered, missing = _covered(tokens, notes_blob)
            record["notes_coverage"] = round(covered / len(tokens), 4) if tokens else None
            record["notes_missing_sample"] = missing[:12]
            seen, unseen = _covered(tokens, assessed_blob)
            record["assessment_seen"] = round(seen / len(tokens), 4) if tokens else None
            record["assessment_unseen_sample"] = unseen[:12]

            # tier 1: the hand-specified expectation items
            expectation_ids: List[str] = []
            missing_items: List[str] = []
            for expectation in expectations["expectations"]:
                if not slice_assess._expectation_covers(expectation, spec, page):
                    continue
                if "all slice pages" in str(expectation.get("page", "")):
                    # a cross-cutting DISCIPLINE, not a per-page item list:
                    # it cannot be checked as page content
                    expectation_ids.append(expectation["id"])
                    continue
                expectation_ids.append(expectation["id"])
                for item in expectation.get("must_contain", []):
                    # a meaningful needle, not the first word of the item
                    # a distinctive token, at least four characters: the
                    # notation forms are folded first, so "alpha_2" and
                    # "alpha2" (and the Greek letter) all match
                    words = [w for w in re.findall(r"[A-Za-z0-9'\-]{4,}",
                                                   str(item).lower())
                             if w not in STOPWORDS]
                    if not words:
                        continue
                    normalised = _normalise(assessed_blob)
                    if not any(w in normalised for w in words):
                        missing_items.append(f"{expectation['id']}: {item[:60]}")
            record["expectation_ids"] = expectation_ids
            record["expectation_items_missing"] = missing_items
            record["false_pass_risk"] = bool(missing_items)
            pages.append(record)
    return {"slice": manifest["name"], "pages": pages}


if __name__ == "__main__":
    print(json.dumps(compare(), indent=1, default=str))
