# Local VLM Benchmark — gemma4-12b vs qwen3-vl-8b vs cloud

**Date:** 2026-10-20
**Question:** Can local VLMs replace the cloud-first visual path for lecture-PDF structured extraction?
**Setup:** llama.cpp (Vulkan, RDNA4), ctx 32768, temp 0, thinking disabled. 6 tuning pages + 21 held-out pages (math derivations, diagrams, exercises with solutions). All inputs SHA-pinned in `runs/`.

## Results

| Path | Quality | Time / page | Cloud tokens |
|---|---|---|---|
| **gemma4-12b Q4_K_M, single-page** | schema-valid, verbatim equations, figure structure; **27/27 pages accepted** | **11.7 s** | 0 |
| qwen3-vl-8b Q8_0, 6-page batch | best single-output quality (validated on tuning set) | 22.6 s clean; ~85 s effective on this GPU (VRAM ceiling at 15.65 GiB) | 0 |
| Cloud z.ai GLM, 6-page visual analysis | validation PASS | 6.3 s | 29.8k in / 4.4k out per 6 pages |
| Legacy local glm-ocr (Ollama) | text only, no structure | 3.3 s | 0 |
| Legacy cloud escalation | varies | ~30 s | unlogged |

Constraints discovered: gemma cannot produce valid multi-page batch JSON (deterministic, temp 0) — use single-page requests and merge client-side. qwen batching needs a VRAM fix (`--cache-type-k/v q8_0` or lower quant) to hit its clean-run speed.

## Recommendation

**Hybrid, local-first:** gemma4-12b single-page as the default extraction tier (zero cloud tokens, 11.7 s/page), arbitrating suspicious pages to the cloud visual path — same arbitration design the legacy pipeline already uses.
- Pure cloud-first: not recommended — per-page token cost plus demonstrated retry fragility (~64k tokens burned on one failed attempt).
- qwen: best quality per request; retest after the VRAM fix before discarding.
- Evidence sufficient for a pilot hybrid; not yet for full migration (27 pages, one GPU).

## Content spot-check (post-hoc, against source renders)

Two pages verified by direct comparison with the PDF renders:
- **EML p21 (math):** all 4 extracted equations verbatim-correct.
- **Quiz 1 p1 (exercise):** question numbering correct (Q.3, on the next page, correctly absent), answers/marks match the printed solution table verbatim. No fabricated content.
- **Known weakness — page identity:** models cannot reliably report `source_pdf`/`source_page`. gemma abstains (`"..."`) in single-page mode and **guesses wrong** in batch mode. Integration must inject true page identity client-side, never trust the model's.

## Projected 800-page workload

| Configuration | Hours |
|---|---|
| Legacy local OCR (3.3 s/page) | 0.7 |
| Cloud-first visual (6.3 s/page) | 1.4 |
| **gemma local single-page (11.7 s/page)** | **2.6** |
| qwen batch, if VRAM fixed (assumed) | 5.0 |
| qwen batch, as observed | 15.0 |

*Assumptions: linear scaling from 27 measured pages; cloud cost = subscription credits (fiat per-call unknown); qwen recovery post-fix unverified.*

## Artifacts

- `runs/` — per-run results + provenance (model/mmproj/render SHA-256s); tuning-run qwen six-page result and gemma single-page results are the quality evidence
- `usage_comparison.json` — same numbers, machine-readable, with the projection and recommendation
- `heldout/` — held-out pageset manifest, renders, source inventory
- `bench_runner.py`, `heldout_run.py` — rerunnable benchmark code
