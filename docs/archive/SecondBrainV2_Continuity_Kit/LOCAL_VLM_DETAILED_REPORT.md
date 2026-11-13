# Local Multimodal Model Comparison — RX 9070 (llama.cpp Vulkan)

Date: 2026-10-20 · Zero cloud inference · Zero production/vault modifications · Benchmark-only.

## 1. Setup (verified, not assumed)

| | gemma4:12b-it-q4_K_M | qwen3-vl:8b-instruct-q8_0 |
|---|---|---|
| Runtime | llama.cpp 0.7.0-dev (0ce8cd1), Vulkan backend, RADV GFX1201 (Mesa 27.0.0-devel) | same |
| Model digest (sha256/16) | `0a270ec9fe6b34f4` | `cb8616bf6ed22898` |
| mmproj digest | `91f086971e56d7a7` | `d406d03ebabefdef` |
| Vision modality | verified via `/props` + actual image inference | verified same |
| GPU residency | 100% offload (`-ngl 99`), peak VRAM 10.63 GiB | 100% offload, peak VRAM 14.95 GiB (15.16 after load) |
| Thinking | `--reasoning-budget 0`, honored (reasoning_content empty, finish=stop) | chat-template kwargs `enable_thinking:false`, honored (verified per response) |
| Speculative decoding | Gemma4 repo ships an MTP draft file — **not used** (llama-server run without it); recorded per Phase 2 | none |

**Harness integrity (root cause of earlier byte-identical records):** both servers previously shared port 8124; a stale server answered the second model's health check, so "qwen" results were actually Gemma's. All 23:47-era records are marked **suspect/discarded**. Fixes: per-instance ports, `/props` model-path identity check (also catches the loading race — props answers before weights load), vision-modality assertion, unique timestamped artifacts with full provenance, atomic writes, and a mocked-response regression test (`test_bench_integrity.py` — 5/5 PASS).

## 2. Execution configuration (recorded difference)

- **Qwen3-VL-8B:** single 6-page request on ctx 32768 (21,205 prompt tokens). Gate and full batch both valid.
- **Gemma4-12B:** 2-page batch JSON **malformed twice, deterministically at temp 0** (truncated second object at the same offset) → fallback config: **single-page requests**. 6/6 accepted. This is a real weakness: Gemma's structured output degrades with multi-image requests.

## 3. Quality vs PDF ground truth (`quality_matrix.csv`, 28 checks/model)

Ground truth = the original renders (visually verified: p11 axes 0.1–0.9 in / 0–18 lbs, three named curves, Control Zone, Tissue max; p22 Size-Principle recruitment diagram), native text layers (Quiz, EML p22), and the cloud GLM-5.3-Flash T1 as baseline-only.

| Model | PASS | FAIL | Critical failures |
|---|---|---|---|
| gemma4-12b | **27** | 0 | none |
| qwen3-vl-8b | 26 | 1 | **Quiz p2: dropped the 1Kb packet-size given** (solution summary asserts only "10 mbps bottleneck") |

Notable: both reproduce the full ridge derivation chain verbatim-correct (p21 objective → normal equations → closed form; p22 `Bias(β̂_R|X) = −λ(X'X+λI)⁻¹β`), both correctly flag `r`/`n` as visible-but-undefined, both read the length–tension figure with axes/units/ranges and describe curve shapes, both preserve Quiz numbering/marks/supplied-solution labels and the BDP = 2.4 Mbits value. Two checker FAILs were proven checker artifacts (case mismatch, LaTeX `\arg \min`) and corrected after manual verification against the models' raw output.

## 4. Performance (load excluded from inference figures)

| Metric | gemma4-12b | qwen3-vl-8b |
|---|---|---|
| Model load | 4.0 s | 6.0 s |
| Peak VRAM | 10.63 GiB | 14.95 GiB |
| Tokens (6 pages) | 9,032 | 23,219 (21,205 prompt — image-heavy) |
| Total inference wall | 82.8 s (6 requests) | 135.6 s (1 request) |
| **Seconds per accepted page** | **13.8** | **22.6** |
| Failed attempts | 2 (batch format) | 0 (after ctx 32768; 16k ctx exceeded at 21k tokens) |

Both run 100% GPU-resident; no CPU offload occurred. Qwen at 14.95/16 GiB leaves little headroom — larger contexts or the 12B model at Q8 would not fit.

## 5. Side-by-side vs cloud GLM-5.3-Flash T1

| Dimension | GLM-5.3-Flash (cloud) | gemma4-12b (local) | qwen3-vl-8b (local) |
|---|---|---|---|
| 6-page analysis JSON | valid, 29,569 tok, 37.8 s | valid per-page, 82.8 s total | valid single batch, 135.6 s |
| Ridge math | correct | correct (verbatim chain) | correct (verbatim chain) |
| Figure interpretation | correct, axis ranges 0.1–0.9 in | correct incl. ranges + curve shapes | correct incl. ranges + curve shapes |
| Quiz task fidelity | Q.3(a)/(b) + marks + BDP 2.4 Mbits | complete | **missing 1Kb given** |
| Structured-output reliability | 1 failure in first config, then clean | fragile in multi-image mode | robust |
| Cost | ~29.6k cloud tokens/6 pages | 0 (electricity) | 0 |

**Cloud calls potentially avoided:** measured — the accepted local runs performed the T1-equivalent analysis for all 6 pages without any cloud request. Projection: at 6 pages per T1-style analysis pass, 800 pages ≈ **133 analysis passes** (assumption: linear, same batch shape); each measured cloud pass cost ~29.6k tokens, so local analysis could displace on the order of **3.9M cloud tokens per 800-page corpus** — an assumption, not a measured saving; image token costs differ per provider and local energy/time costs are unmeasured here.

## 6. Recommendation (Phase 6)

**Option C — Gemma4-12B as the default local visual worker, with a held-out test before final sign-off.** Reasoning:

1. Quality has priority: Gemma scored 27/28-equivalent clean (0 critical failures, including the Quiz subparts/givens Qwen missed) — but it earned it only in single-page mode.
2. Its multi-image JSON fragility is a batching constraint, not a content defect; single-page is 13.8 s/page, still faster than Qwen's batched 22.6 s/page.
3. Qwen is the stronger raw extractor per request (one request, dense output) but dropped a task given — the exact failure class the upgrade plan treats as critical.
4. Per the task's decision rule: both pass with **different error profiles** → a **held-out 12–24-page test** (including the plan's regression cases: image-only slides behind placeholder text, multi-panel graphs with different axes, dropped-subpart traps) should decide the default before any production adoption.

Promising next experiments (not executed, per restrictions): Gemma with structured-output/constrained decoding to fix multi-image JSON; Qwen at Q4_K_M to free context headroom; testing whether Gemma's bundled MTP draft model improves its throughput.

## 7. Reproduction

```
cd ~/src/llama.cpp && git checkout rdna4-bench && cmake -B build-vulkan -DGGML_VULKAN=ON -DGGML_NATIVE=ON -DLLAMA_CURL=ON -DCMAKE_BUILD_TYPE=Release && cmake --build build-vulkan -j16 --target llama-server
python3 test_bench_integrity.py                     # 5/5 PASS, no inference
python3 bench_runner.py                             # gate + 6-page, both models
python3 gemma_single.py                             # gemma fallback config
python3 evaluate_quality.py                         # quality_matrix.csv + outputs
```
Model files: `~/models/vlm-bench/{gemma4-12b,qwen3-vl-8b}/` (digests above). Artifacts: `runs/` (per-request, provenance-stamped), `performance.json`, `quality_matrix.csv`, `gemma_outputs.json`, `qwen_outputs.json`.
