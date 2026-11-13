# Repo State & Progress Handoff — secondbrain-pipeline (V2)

**Written:** 2026-10-20 · **Branch:** `backfill` @ `7f27fbc` ("FutureV2 Decisions") · Working tree clean except untracked `benchmark/`
**Purpose:** complete orientation for a planning model deciding what a fresh implementation agent should start on.

## 1. What this repo is

Personal single-machine pipeline that turns course PDFs (`~/Documents/second-brain/02-Resources/`, courses: BDA, CN, EML, TCOM, EVS, CMM) into an Obsidian vault: OCR → filing → concept notes → MOCs → flashcards/Anki → practice. Python 3.10+, flat scripts, no packaging. Live vault: `~/Documents/second-brain` (its git history and personal edits must survive any migration). Automated ingestion via `~/.config/systemd/user/backfill.service` (currently **inactive/disabled**).

Key architectural facts (details in `ARCHITECTURE.md`, all evidence-backed — read it):
- **OCR verification ladder:** R0 pixel filters → R1 local Ollama `glm-ocr` (~5 s/page) → coverage vs PDF text layer (`COV_ACCEPT=0.60`) → R3 cloud escalation (z.ai GLM vision) → Gemini arbitration. `degraded` drives arbitration; `review:` = unresolved.
- **Cache v2** (`backfill/transcripts/`, machine-local) makes reruns cheap/resumable; 13/13 pytest suite covers backfill-era code but **nothing guards `ingest.py`** (known gap).
- **Non-goals:** semantic dedupe/embeddings off (title-exact only), no cross-machine generality, no silent degradation.

## 2. Git / merge state

- Only branch checked out: `backfill` (origin has `master` too; no local `master`). ff-merge of `backfill`→`master` is the plan of record in `MERGE_PLAN.md`.
- `MERGE_PLAN.md` (DRAFT): Phase 0 gate = full backfill run against real vault + 3-doc spot-check + review-flag triage preview → Phase 1 pre-merge cleanup (delete `spotcheck.py`, `OCR_HANDOFF.md`; update AGENTS.md) → Phase 2 ff-only merge → Phase 3 separate-cycle provider swap (tag `pre-zai-migration`) → Phase 4 sustained-operation checklist.
- **Unknown/likely pending:** whether the Phase 0 full run completed and was spot-checked. Run state files (`done.json`, `transcripts/`) are absent — either consumed, cleaned, or the run never happened. **A new agent must establish this first** (ask the user; check vault `01-Notes` density and `doc_created.json`).
- Backfill dir currently holds run leftovers the merge plan says to delete in Phase 1: `spotcheck.py`, `OCR_HANDOFF.md` (keep `doc_created.json` until Phase 4 decides).

## 3. The upgrade plan (the actual forward work)

`UPGRADE_PLAN.md` (2026-10-19) = **current implementation plan**, supersedes `AGENT_HANDOFF.md`/`VISUAL_STUDY_SYSTEM.md` conflicts; `LEARNING_CONTRACT.md` defines requirements. Goal: replace per-page OCR-then-file with **deterministic source preservation + contextual multimodal analysis** → source inventory → course teaching plan → connected authored notes with prerequisites/visuals → guided maps → separate original vs generated practice → teaching-quality evaluation → per-course vault rebuild. Old OCR ladder retired from the default route (helpers remain).

Six stages, each with explicit gates (read §4 of the plan before planning):
- **Stage 0 — safety:** protected-file inventory/hashes, staged writes + owned-output manifest + promotion journal, stop unconditional model merges, fix known defects (provider prompt forwarding, OCR-cleanup suffix deletion, sticky review states, unsafe git-commit scope), HTTP-boundary usage budgeting, reproducible baseline. Gate: simulated crash/metadata/filename/budget tests pass; no live-vault writes.
- **Stage 1** sources+visuals first-class → **Stage 2** understand+teaching plan → **Stage 3** authoring → **Stage 4** study experience → **Stage 5** evaluation/repair → **Stage 6** proven rebuild by course.
- §5: request-budget rules (≤5 logical cloud tasks for pilots; count at HTTP boundary). §6: code ownership map. §7: validation/delivery.

## 4. Benchmark evidence (done 2026-10-20 — informs Stage-0+ model choices)

Full report: `benchmark/local_vlm_compare/BENCHMARK_REPORT.md`; machine-readable: `usage_comparison.json` (both that dir and repo root).

- **Cloud-first visual prototype** (z.ai GLM-5.3-flash, prior phase): 6-page visual analysis works (37.8 s, validation PASS; 29.8k in/4.4k out tokens; cache in `benchmark/new_pipeline_outputs/cache/` enables replay). Prototype code: `benchmark/new_pipeline/`. A first attempt burned 64k tokens on a reasoning-cap failure — budget enforcement at HTTP boundary (Stage 0) is empirically necessary.
- **Local VLM comparison** (llama.cpp Vulkan, 27 pages incl. 21 held-out): **gemma4-12b single-page = recommended local tier** (11.7 s/page, zero cloud tokens, 27/27 schema-valid, equations/answers verbatim-verified against renders). qwen3-vl-8b batches: best per-request quality but VRAM-bound on this GPU (retest with KV quantization before discarding). Cloud remains fastest (6.3 s/page effective).
- **Recommendation recorded:** hybrid local-first (gemma single-page default, cloud arbitration) — matches the existing ladder philosophy.
- **Known integration caveat:** models cannot be trusted for `source_pdf`/`source_page` (abstain or guess wrong) — inject true page identity client-side.
- Post-hoc content spot-checks done on 2 pages (math + exercise): verbatim-accurate. Quality evaluation (old Step 4: full missing-concepts/math-error audit vs source PDFs) was **not** completed.

## 5. Decisions already locked (commit `7f27fbc` "FutureV2 Decisions")

Recorded in git; the benchmark and upgrade plan assume them. Anything not in UPGRADE_PLAN/ARCHITECTURE/MERGE_PLAN that a new agent invents should be treated as un-decided.

## 6. Suggested framing for the next agent (for the planning model to refine)

1. **First resolve the merge-plan state machine:** did Phase 0 (backfill run + spot-checks) complete? If yes → Phase 1 cleanup + Phase 2 ff-merge are mechanical and unblock everything. If no → the run is the first task.
2. **Then start UPGRADE_PLAN Stage 0** — it is deliberately model-independent (safety, staging, budgets) and gates all later stages. Its "reproducible baseline" can reuse the benchmark cache replay.
3. **Model selection is already answered for Stage-0-era prototyping:** hybrid gemma-local/cloud-arbiter per the benchmark; do not re-litigate without new evidence.
4. **Hygiene rules that bind:** AGENTS.md (flat scripts, no new deps without asking, vault writes via `vault.py`, fail loudly, one-off scripts in `backfill/` are disposable), LEARNING_CONTRACT for requirements, per-stage gates as hard stops.

## 7. Environment

- venv `.venv` (pipeline), `.venv-bench` (benchmark, includes llama.cpp client deps); llama.cpp at `~/src/llama.cpp/build-vulkan`; models `~/models/vlm-bench/` (gemma4-12b Q4_K_M, qwen3-vl-8b Q8_0, mmprojs). AMD GPU ~16 GB VRAM (Vulkan/RADV). Secrets: `.env`, `gemini-keys.txt` — never print/commit. Provider creds also in z.ai subscription (per-call credits not exposed).
