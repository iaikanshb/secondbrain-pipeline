"""Read-only verification of H0 artifacts. No provider calls or vault writes.

Run with .venv-bench/bin/python backfill/review_h0.py > /tmp/h0-review.json
This verifies provenance and specific findings, not exhaustive semantic fidelity.
"""
import hashlib
import json
from pathlib import Path

import pymupdf


ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "benchmark"
VAULT_SOURCES = Path.home() / "Documents/second-brain/02-Resources"


def read(path):
    return json.loads(path.read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def review():
    manifest = read(BENCH / "selection_manifest.json")["pages"]
    tuning = []
    for entry in manifest:
        source = BENCH / "sources" / entry["pdf"]
        assert digest(source) == entry["pdf_sha256"], source
        run = read(BENCH / "local_vlm_compare/runs" /
                   ("20261020_004552_gemma_single__gemma__single_" +
                    f"{source.stem.replace(' ', '_')}_p{entry['page']}.json"))
        assert run["request"]["pages"] == [f"{source.name}#p{entry['page']}"]
        assert run["parsed_ok"]
        tuning.append({"pdf": source.name, "physical_page": entry["page"],
                       "pdf_sha256": digest(source),
                       "render_sha256": digest(BENCH / entry["render"])})

    runs = BENCH / "local_vlm_compare/runs"
    held = read(runs / "20261020_015714_heldout_results.json")["gemma"]
    pageset = read(runs / "20261020_015714_heldout_pageset.json")["pageset"]
    expectation = read(BENCH / "local_vlm_compare/heldout/manifest.json")["pages"]
    assert len(held["pages"]) == len(pageset) == len(expectation) == 21
    assert pageset == [[p["pdf"], p["page"]] for p in expectation]
    records = []
    blobs = {}
    for (pdf, physical), output in zip(pageset, held["pages"]):
        assert output["pdf"] == pdf and output["ok"]
        render_name = f"{Path(pdf).stem}_p{physical}.png"
        assert digest(BENCH / "renders" / render_name) == \
            held["provenance"]["input_render_sha256"][render_name]
        matches = list(VAULT_SOURCES.rglob(pdf))
        assert len(matches) == 1, (pdf, matches)
        with pymupdf.open(matches[0]) as document:
            assert 1 <= physical <= len(document)
            native = document[physical - 1].get_text()
        records.append({"pdf": pdf, "physical_page": physical,
                        "pdf_sha256": digest(matches[0]),
                        "render_sha256": digest(BENCH / "renders" / render_name),
                        "native_chars": len(native)})
        blobs[(pdf, physical)] = (native, json.dumps(output["page"]))

    native, produced = blobs[("BDA_L5.pdf", 19)]
    assert "A[row*K + aCol]" in native
    assert "A[row*M + aCol]" in produced
    _, produced = blobs[("CMM_goodalemilner_1992.pdf", 3)]
    assert "dorsal stream (what)" in produced
    assert "ventral stream (where)" in produced
    assert "Apprehension" in produced

    ledger = read(BENCH / "new_pipeline_outputs/usage_ledger.json")["pipeline_cloud"]
    t1 = [item for item in ledger if item["task"] == "t1_visual_analysis"]
    assert len(t1) == 2
    t1_evidence = []
    for item in t1:
        cache = BENCH / "new_pipeline_outputs/cache" / f"{item['cache_key']}.json"
        text = read(cache)["text"]
        assert item["total_tokens"] == item["prompt_tokens"] + item["completion_tokens"]
        t1_evidence.append({"total_tokens": item["total_tokens"],
                            "latency_s": item["latency_s"], "text_chars": len(text),
                            "cache_sha256": digest(cache)})
    assert [item["text_chars"] > 0 for item in t1_evidence] == [False, True]
    times = [page["wall_s"] for page in held["pages"]]
    return {"tuning": tuning, "heldout": records, "t1_attempts": t1_evidence,
            "heldout_recorded_wall_s": round(sum(times), 3),
            "heldout_recorded_mean_s": round(sum(times) / len(times), 3),
            "heldout_timing_scope": "sum of recorded page wall_s; not full process elapsed",
            "review_scope": "identity integrity and targeted raw findings; not a fresh 27-page visual audit"}


if __name__ == "__main__":
    print(json.dumps(review(), indent=2))
