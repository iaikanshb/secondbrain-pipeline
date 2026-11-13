# New Chat Starter — Second Brain Pipeline V2

**Created:** 2026-10-20. Attach this file, `UPGRADE_PLAN.md`, `HANDOFF_STATE.md`, `BENCHMARK_REPORT_LATEST.md`, and (if useful) `LOCAL_VLM_DETAILED_REPORT.md` in a new ChatGPT chat. Prefer the latest files from this continuity kit over older same-name attachments.

## First user message to paste in the new chat

I'm continuing my long-horizon SecondBrainPipelineV2 project from a previous ChatGPT conversation and retiring my old Pi/HERDR coding agent. Read the attached **UPGRADE_PLAN.md (living v0.2.3)** as the authoritative future plan, **HANDOFF_STATE.md** as the old agent's reported repo state, and **BENCHMARK_REPORT_LATEST.md** plus the earlier detailed report as benchmark evidence. Preserve established requirements and decisions; do not redesign from scratch or start implementation until I direct you.

Please first: (1) reconcile these documents and identify any conflicts or unverified statements; (2) summarize what is implemented, what has only been benchmarked, and which decisions remain provisional; (3) identify the smallest safe next task for a completely new coding agent and give me a self-contained prompt for it. Prioritize read-only repo/merge status inspection and the pending Gemma source-fidelity audit. Do **not** treat 27/27 schema-valid pages as 27/27 independently accurate, do **not** auto-run old backfill or merge branches, do **not** use new cloud ingestion calls, and do **not** write to the live vault. Update the single existing living plan as decisions become verified, not a competing final plan.

## Quick context for continuity

- **Core goal:** convert full university course lecture PDFs and related textbook sections into comprehensive, connected, source-grounded Obsidian learning notes, original questions, figures, maps and safe incremental updates. Every physical lecture page must have explicit accounting; prerequisite-based learning order may differ from lecture order.
- **Authoritative requirement files in repository:** `AGENTS.md`, `LEARNING_CONTRACT.md`, current living `UPGRADE_PLAN.md`; inspect these from the actual checkout. Avoid frameworks, graph DB, unnecessary embedding service, a native exam-prep interface and unsanctioned dependencies.
- **External study agent:** a Pi/Codex-style agent can query the vault by lecture range (e.g. quiz lectures 4–9) using stable source metadata and a simple retrieval CLI. No new native quiz UI needed.
- **Progress:** six-page cloud T1 and T2 prototypes succeeded; T3 source-first checking untested. Gemma 4 12B Q4 single-page is a promising local visual worker (~11.7 seconds/page on 21 held-out, ~10.63 GiB peak in earlier sample), 27/27 requests reportedly schema accepted. Content fidelity was only spot-checked on 2 pages; 21-page detailed H0 review remains open. Qwen held-out manually stopped after GPU slowdown; no need to repeat solely for symmetry. The successful cloud T1 took 37.8s for six pages but uses subscription tokens; reported token breakdowns disagree across later summaries and need source reconciliation.
- **Defect:** multimodal model's generated `source_pdf` and `source_page` can be wrong, must be replaced/injected from trusted client-side PDF manifest. Preserve original math, diagrams, question parts and page images.
- **Reported git state on 2026-10-20:** `backfill` @ `7f27fbc`, tracked files clean, benchmark folder untracked; `MERGE_PLAN.md` draft has unresolved legacy Phase 0 full run / spot checks. `backfill.service` reportedly inactive. Verify; don't merge/migrate automatically.
- **Next gates:** safe read-only reconciliation → H0 detailed content review (no model requests) → approve/pilot local routing if quality adequate → H1 local evidence to cloud authoring (requires user authorization) → H2 source-first audit (requires authorization) → staged V2 Phase 0–6 engineering and isolated two-lecture/course/cross-course rollout.
- **Never:** expose `.env` or `gemini-keys.txt`; mutate live vault or system-wide driver/runtime in benchmark work; destroy untracked benchmark data; promise guaranteed semantic accuracy; overwrite protected notes; silently rotate/fallback providers.

## Which file wins if documents conflict?

1. New direct user decisions and latest verified evidence.
2. `LEARNING_CONTRACT.md` for educational requirements; `AGENTS.md` for repository rules.
3. `UPGRADE_PLAN.md` v0.2.3 for future architecture and phase gates.
4. `HANDOFF_STATE.md` for reported (not yet independently verified) Git/repo/runtime state.
5. Source PDFs + exact raw model responses for content-quality judgments.
6. Older `REPORT.md`, superseded `UPGRADE_PLAN*`, `MERGE_PLAN.md` draft for history/legacy steps. Don't silently supersede required merge hygiene, but don't treat the draft as license to perform destructive actions.

After each substantive milestone, update the **same** upgrade plan's status dashboard, evidence ledger, change log and next action. Offer an updated Markdown file and avoid generating contradictory plans.
