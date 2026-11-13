# Second Brain Pipeline V2 — Living Upgrade Plan

**Version:** 0.2.3 (fresh-agent and new-chat transition, 20 October 2026)  
**Implementation status:** PROPOSED — benchmark prototypes exist; the new production ingestion/authoring/assessment path is **not implemented**.  
**Canonical intent:** maintain *one* authoritative, reviewable Markdown plan for the long-horizon upgrade. Each new benchmark, decision, implemented patch, blocker or migration milestone should update this file's status and decision log rather than creating a competing final plan.

**Lineage:** This document incorporates the explicitly superseding **"Upgrade plan (final): reliable, connected, visual learning from course PDFs" (19 October 2026)**, retaining its educational requirements, source-first assessment contract, budget ceilings, vault safety and Phase 0–6 rollout. It supersedes the prior `UPGRADE_PLAN.md`, `UPGRADE_PLAN_COST_CAPPED.md`, and `UPGRADE_PLAN_REVISED.md` as planning authorities. Its **local-VLM execution policy is a candidate** pending gates, not a measured guarantee or silent production change.

**Repository and vault paths need confirmation in Phase 0.** The original final plan referenced `/home/iaikansh/secondbrain-pipeline` at baseline `f34039544faf36ca04f8e467deb0d078b3fa11b2` and the live vault `/home/iaikansh/Documents/second-brain`; newer benchmark logs use `/home/iaikansh/Work/SecondBrainPipelineV2/`. Do **not** assume these are the same checkout or that the original baseline is still current. Inspect `pwd`, `git status`, `AGENTS.md`, `LEARNING_CONTRACT.md` and the actual live-vault location before applying patches. This file is a planning artifact, not an instruction to modify either tree immediately.

`LEARNING_CONTRACT.md` remains the normative learning contract. Preserve the confirmed defects/regressions from `AGENT_HANDOFF.md` and `VISUAL_STUDY_SYSTEM.md`. The visual pilot and local/cloud benchmark reports are evidence, not production implementation.

## Living status dashboard (update on every significant milestone)

| Track | State as of 20 Oct 2026 | Next evidence required |
|---|---|---|
| Educational goals, vault safety, staged rollout | **Agreed requirements** | Reconcile actual repo contract and patch ownership rules in Phase 0 |
| Six-page cloud visual T1 | **Measured successful prototype** | Do not generalize six pages to all courses or all provider tiers |
| Cloud teaching/authoring T2 | **Small prototype measured** | Compare outputs from accepted local visual evidence (H1) |
| Local VLM six-page comparison | **Measured; Gemma provisional** | Held-out source-fidelity and routing test |
| Held-out 21-page local test | **Gemma completed 21/21 structural passes; Qwen stopped early; only 2 of 27 total pages are explicitly source spot-checked in newest recap** | Independent source-fidelity rubric on the remaining pages; do not equate structural acceptance with content correctness |
| Full source-first assessment T3 | **Not measured** | H2 real cost and defect-detection study |
| Final local/cloud routing | **Gemma-only local-first pilot proposed; cloud escalation policy unvalidated** | Close H0 fidelity audit; then H1 hybrid authoring and H2 source-first assessment |
| Phase 0–6 implementation and live-vault migration | **Not claimed** | Stage gates below, including one entire course before default switch |

### Evidence ledger — distinguish measured, reported, estimated

- **Cloud T1 (six selected pages):** accepted GLM-5.3-Flash visual analysis was **37.8 s / 29,569 tokens** in its successful configuration. Earlier incompatible reasoning/output settings produced failed attempts and large token overhead. This is not a complete provider cost forecast and does not establish full-course correctness.
- **Cloud T2 (same six-page prototype):** **4,674 tokens**, four notes and seven practice items from the recorded successful authoring task. The source-first T3 stage **has not been run**. Keep provider usage versus subscription allowance explicit; coding-plan access does not automatically establish Python-ingestion entitlement.
- **Local six-page verified comparison:** `gemma4-12b-it-q4_K_M` under standalone llama.cpp Vulkan/RADV, **single-page mode**, 6/6 accepted, **82.8 s** cumulative inference, **10.63 GiB** peak VRAM, 27 recorded PASS / 0 FAIL with **one of 28 checklist entries not classified in the summary**. `qwen3-vl-8b-instruct-q8_0` produced a valid six-page batch, **135.6 s**, **14.95 GiB** peak, 26 PASS / 1 FAIL; its quiz extraction omitted a **1 Kb packet-size given**. These totals are not matched-batch throughput tests. Earlier cross-model duplicate data was a stale-server/port-contamination error and was discarded.
- **Held-out follow-up (new 20 Oct benchmark report, `BENCHMARK_REPORT(3).md`):** Gemma completed **21/21 additional single-page requests**; report describes **27/27 pages accepted across six tuning and 21 held-out pages**, at ~**11.7 s/page** on the held-out log and zero cloud inference. Interpret *accepted* as reported structural/schema acceptance plus summarized visual/math observations **unless** a separately reviewed 21-page independent source-fidelity matrix is presented. Do not equate 27/27 responses with 27 exhaustively checked pages or zero critical semantic omissions. Qwen held-out inference was **manually stopped due to unacceptable effective speed and near-16 GiB VRAM pressure**; do not label its uncompleted pages accuracy failures. Report suggests ~85 s/page effective under that run, but the underlying Qwen held-out timing breakdown and causal memory attribution have not been independently verified. Earlier Qwen clean six-page time was 22.6 s/page. No more Qwen work is required for the pilot unless Gemma has a concrete critical failure or an explicit optimization decision is made.
- **New source spot-check (20 Oct, `BENCHMARK_REPORT(4).md`):** Agent reports direct PDF-render comparisons for **EML p21** (four equations reproduced correctly) and **Quiz 1 p1** (question numbering and printed answers/marks agreed; no fabricated content on that page). These are **two spot-checks**, not a full 27-page content audit. The report flags **model-generated `source_pdf` and `source_page` as unreliable**: Gemma abstained in single-page mode and gave erroneous guesses in batched mode. **Mandatory integration rule:** assign and validate `source_pdf`, document revision, physical page number and input image identity exclusively from trusted client-side manifest entries. Store claimed model-origin fields separately as untrusted/debug data or omit them; never allow model text to overwrite source provenance. A source-identity disagreement is a test failure, not a reason to guess.
- **Cloud measurement reconciliation required:** new report lists about **29.8k input / 4.4k output cloud tokens per six pages**, whereas the earlier successful T1 artifact was **27,664 input + 1,905 output = 29,569 total**. Verify which tasks/attempts each includes before using the new figures in billing forecasts. The earlier failed-configuration overhead of ~64k tokens includes multiple attempts, not a single T1 failure.
- **Cost hypothesis, not claim:** replacing the six-page cloud T1 with good local visual evidence might avoid some cloud image-input tokens. A previous **~3.9 million tokens / 800 pages** projection was a six-page extrapolation, **not measured savings**. The cloud T1 was faster per page on the initial sample; local vision has no paid inference tokens but does consume GPU time, power and operational capacity.

**Local artifact references (verify checkout before use):** `benchmark/local_vlm_compare/REPORT.md`, `runs/`, `quality_matrix.csv`, `benchmark/local_vlm_compare/BENCHMARK_REPORT.md` (latest recap, if present), `benchmark/usage_comparison.json`, and the 21-page held-out source-rubric artifacts if produced. Retain original PDFs/renders and run provenance. This plan does not substitute for those artifacts.

### Change log

| Date | Change | Status |
|---|---|---|
| 2026-10-19 | Final cloud-first, cost-capped, source-first learning plan becomes authoritative | Historical baseline |
| 2026-10-20 | Verified six-page local comparison supports Gemma 4 single-page as a *provisional* worker; discarded contaminated benchmark records | Measured, not production adoption |
| 2026-10-20 | Added conditional local-first execution *candidate*, H0/H1/H2 decision gates and agent-ready vault contract; retained protected rollout and mandatory page-scoped assessment | Planning update |
| 2026-10-20 | Kept quiz preparation/tutoring in an **external vault-aware agent**, not a native pipeline feature | Design decision |
| 2026-10-20 | Held-out report: Gemma 21 additional structural passes (~11.7 s/page reported); Qwen manually stopped for very poor effective latency and VRAM pressure. Advance a **Gemma-only local-first pilot**, but require independent semantic audit and H1/H2 before deployment | Measured/agent-reported; provisional adoption |
| 2026-10-20 | New report verified only 2 source pages against renders; discovered Gemma cannot be trusted for source PDF/page identity. Enforce deterministic client-side provenance and keep H0 content audit open. | Source spot-check; integration contract updated |
| 2026-10-20 | New repo handoff reported `backfill` at `7f27fbc`, untracked benchmark data, draft legacy merge with uncertain Phase 0 completion, and inactive backfill service. Added read-only merge-state reconciliation to fresh-agent onboarding without changing the H0/H1/H2 gates or locking a model. | Reported, must verify |

**Update protocol:** At the end of each agent milestone, update *this* dashboard, change log, decisions, blockers, evidence links and next-action section. Mark `measured`, `inferred`, `estimated`, `planned`, `implemented`, and `validated` distinctly; never silently promote a hypothesis to fact. Commit a plan change with the actual code milestone after checking the repository. Never rewrite or discard the prior evidence ledger just because newer results conflict; explain the supersession.

## 0. Design stance

1. **Reliability over ambition.** Every phase ends with a working system. The legacy route stays runnable until one whole course has passed on the new route.
2. **Quality-first, with a conditional local-first visual candidate.** Gemma 4 single-page visual inventory is *provisionally favored* for routine analysis. Promote it to the default only after H0 held-out source-fidelity checks and H1/H2 hybrid learning-quality/cost gates. Cloud multimodal visual analysis remains a capability-matched fallback for high-risk items and when local inference is unavailable **within the user's configured quota/cap**. Never silently downgrade to text-only or skip pages; if no capable route is available, preserve work and mark it retryable/incomplete. Planning and cohesive teaching remain cloud tasks unless independently validated otherwise.
3. **Cost is controlled by ceilings, not parity.** Hard caps fail closed. Matching the old pipeline's spend is one way to choose the cap, not a release gate.
4. **A small v1.** Complete one course end to end and promote safely before expanding across courses. Anki, reader polish, embeddings and advanced UI remain deferred. A **single** local VLM worker may enter v1 *only after* its acceptance gates; no two-model routing maze, local agent framework or model-shopping is a prerequisite.
5. **Honest states.** A course is `staged`, `usable` or `study-ready`, and each state says exactly what was and was not checked. No unqualified "100% coverage".

## 1. The result

Upload lecture PDFs and supporting textbooks. Receive a connected knowledge base that explains the course coherently, preserves its visual evidence, accounts for every lecture page and identified teaching item, and provides separate problems and useful study routes.

Required coverage follows every lecture. Teaching order follows understanding and prerequisites. Textbooks supply targeted depth; unrelated chapters do not become compulsory modules.

The learner can:

1. Open a course map and see its central questions, major mechanisms and a recommended route.
2. Read a concept note without having to discover undefined words, decode notation or reconstruct omitted reasoning.
3. See the actual diagram, plot, table or derivation beside its explanation, and reach the original page.
4. Move between connected concepts across lectures and courses, with a sentence explaining each connection.
5. Attempt original problems and clearly labeled generated practice, reveal answers, and return to the concepts needed.
6. See what each lecture contributed and which explanations are still unfinished, without reading operational logs.

Keep the global concept library, ordinary Markdown, wikilinks, aliases, narrated MOCs, separate practice and the optional search. Retain course-specific assumptions, notation and examples when concepts overlap.

## 2. Decisions needed before Phase 1

| # | Decision | Recommended default |
|---|---|---|
| D1 | Spend policy: per-run and per-course caps, or free-tier-only. If your provider billing consoles show what the old pipeline cost, you may set the cap equal to it. | Free tiers only until Phase 1 measures real cost per page; then set a small explicit cap |
| D2 | First course to migrate | The course containing the known hard cases (the CMM visual and EML math slice) |
| D3 | Track `backfill/*.py` in git (ignore only its state) | Yes. See Phase 0 |
| D4 | Where stable concept IDs live for protected notes | Manifest mapping first; frontmatter `id` only on pipeline-authored notes |
| D5 | Anki, reader polish, embeddings and advanced UI | Out of v1; local VLM is now a **gated v1 candidate** |
| D6 | Cloud transmission of lecture and textbook content to the configured providers | Confirm this is acceptable (it is already true of the current filing path) |
| D7 | Default visual execution | **Provisional:** Gemma 4 12B Q4_K_M, one rendered page per request, neighbor text for context; H0/H1/H2 must approve |
| D8 | Cloud fallback/assessment routing | Preserve full-page assessment; final local-vs-cloud distribution waits for H2. No model-only self-certification |
| D9 | Study workflows | External Pi/Codex/other vault-aware agent; source-index and stable provenance support scoped queries. **No native exam/tutoring UI** |
| D10 | Repository and live vault identity | Verify actual checkout/paths, current commit and state before any implementation; benchmark path and earlier plan path differ |

## 3. Route and role policy

**Candidate, not yet approved production configuration:**

| Role | Where it runs | Required behavior |
|---|---|---|
| Deterministic source processing | Local PyMuPDF, SHA-256, native text/layout, SQLite, validators and rendering | Complete physical-page/asset inventory, reliable IDs, zero inference |
| Routine visual source analysis | **Gemma 4 12B Q4_K_M, single page** via llama.cpp Vulkan/RADV on RX 9070 — **pending H0/H1/H2** | Source-item JSON including math, figures and original question details; no multi-page JSON assumption; explicit failure if output incomplete |
| Visual escalation and no-GPU fallback | Capable **cloud multimodal** route, configured and quota-checked | High-risk source defects, unreadable figures, conflicting evidence, unavailable local GPU. Full image capability and explicit budget reservation required |
| Course-level planning and connected teaching authoring | Cloud, selected/pinned per course revision | Coherent units, textbooks and references, original images/crops for high-risk claims; preserve exact source provenance |
| Source-first assessor | **Policy under H2 test**; cloud-capable default remains the baseline | Original sources compared to finished notes/problems; every lecture page assessed before `study-ready`; record model family and independence; selective cloud coverage only if H2 demonstrates an equally defensible audit policy |
| OCR (`glm-ocr`) | Local optional utility | Targeted scans, scanned textbooks and extraction defects only; never proof of visual completeness |

Rules:

- No silent downgrade from vision to OCR/native-text-only input. No bypass for image-rich pages behind dense placeholder text. Preserve every page's evidence and explicit assessed/unassessed state.
- **The local result is an inventory, not a complete pedagogical explanation.** Cloud authors receive original pages/crops when figure, equation or ambiguity requires checking the actual evidence. Neighboring context, source page IDs, handwritten annotations and unresolved findings pass along explicitly.
- Derive the source PDF identity, revision hash, physical page number and render hash exclusively from the client-side page manifest. Treat model-produced `source_pdf`/`source_page` as untrusted, because Gemma has been observed abstaining or guessing incorrectly. Verify ordering and store the manifest identity in the final normalized output; never accept generated source IDs as authoritative.
- Use deterministic preflight and source-vs-output checks (page IDs, schema, native-text numerals, equations, givens, subparts, suspect figures). These checks catch some omissions but **cannot certify model-created inventories**; independent source-first assessment remains required.
- Reject any cloud fallback that cannot receive the required images and structured output. Pin model IDs, prompt hashes, render settings, quantization/backend/runtime and stage versions per course revision.
- For a missing/busy GPU: release local resources cleanly, retry later, or route to an explicitly approved cloud vision provider *under cap*. Never block or corrupt staging and never run both inference paths needlessly over every page.
- Retain the existing legacy route until one complete course has passed and been promoted. Do not delete or rewrite the old source as part of a benchmark.
- Do not infer the standalone cloud ingestion API is covered by the user's coding-agent subscription without testing/account verification. Count transport attempts at the actual HTTP boundary.

**Revisit this whole role policy only on new H0/H1/H2 evidence, not from another speculative model leaderboard.**

## 4. Cost control

**Ceilings, not parity.** Reducing cloud usage is a goal; *matching previous spend is not a release gate*. The necessary source-fidelity and teaching-quality gates cannot be sacrificed for savings. The local worker avoids paid inference tokens but is not zero-cost in time or energy.

- Hard per-run and per-course caps on paid attempts, tokens and estimated spend. Free-tier use is recorded as zero paid spend but still counted as provider usage. Unknown usage and cost stay unknown.
- Count attempts at the actual HTTP boundary before sending, including retries, key rotation and provider fallback. Existing nested retries must draw from the same ledger.
- Reserve the worst case (estimated input including images, plus maximum output, including retries) before each paid attempt. Fail closed when the reservation does not fit.
- At most two cost-bearing attempts per logical task. Free pre-flight quota rejections (for example 429s during key rotation) are logged and bounded by their own ceiling (the number of keys), not by that cap.
- **Preflight forecast.** Before a course build, compute `pages × measured tokens per page × passes` from Phase 1 measurements. If it does not fit the cap, do not start. Shrink the scope or raise the cap explicitly. Never call a paid endpoint in the hope that the forecast comes in under budget.
- On exhaustion, keep valid cached work, mark remaining items retryable and stage the run as `incomplete`. Do not skip the assessment to save money.
- Replay, rescore and re-export from accepted cache with zero provider contact. An unchanged rerun makes zero model calls and rewrites no study files.
- Unattended (timer) runs are stage-only with a default cap. Promotion is always manual.
- Provider Batch/Flex modes and free vision routes are optional later optimizations (Appendix A), not assumptions.

Request accounting for a first course build (record **local and paid stages separately**):

`L local page analyses + E selective cloud visual escalations + P bounded planning tasks + U cloud authoring batches + M course-map synthesis + A full source-first assessment work + R explicit repair tasks`

`E` may equal all pages if local vision fails the quality gates or hardware is unavailable and an approved cloud-capable fallback is enabled; do not promise it will be small. `A` still covers every page even if an H2-validated mixed assessor performs some checks locally. Also record local wall time, peak VRAM, GPU availability, failures/retries and caching, plus actual cloud transport attempts and reported tokens/cost.

Retrieval, source preservation, link checks, cache checks, rendering and navigation need no generation. Classification uses explicit source roles and filename rules; genuinely ambiguous cases are decided in analysis. Concept links, task mapping and authored checks are returned with authoring. Lecture-map descriptions are part of the course-map response. Measure tokens and cost as well as request counts, because an image batch can cost more than several small text calls.

## 5. Records and state

```mermaid
flowchart TD
    A[Lecture and reference PDFs] --> B[Preserve, hash, inventory, render: local, deterministic]
    B --> C[Visual inventory: conditional local Gemma candidate, or cloud visual fallback]
    C --> D[Course teaching plan: cloud]
    B --> E[Index reference text and chapters: local]
    D --> E
    E --> F[Author units, practice, links: cloud, with source images where needed]
    F --> G[Concept notes, problems, guided maps]
    G --> H[Deterministic checks, then full-page source-first assessment: cloud baseline, H2 pending]
    H --> I[Stage, diff, promote a recoverable revision]
    I --> J[Obsidian and the existing Markdown reader]
```

Use the current flat Python layout, installed PyMuPDF/PyYAML/requests, existing provider clients and SQLite facilities. Add only small source-record and lesson-record helpers. No agent framework, graph database, new application stack or mandatory embedding service.

**Two state locations, split by what they are.**

- **Vault-side (`<vault>/.secondbrain/`, backed up with the vault):** the owned-output manifest, promotion journal and issue records. These describe the vault's meaning. If a vault rollback is not paired with a matching manifest, every reverted file looks user-edited.
- **Machine-local (existing gitignored state area):** model response caches, internal records, temporary renders and run ledgers. Expensive to regenerate, but safe to lose.
- **Portable reading assets:** the original PDFs and every image or crop embedded in an accepted note live at stable relative paths inside the vault, so Obsidian and the mobile or remote reader work on a copied vault without the processing machine's absolute paths.

Reuse existing raw caches through a compatibility reader. Cache v2 identity (name, size, mtime) is not content identity: if name, size and mtime match, compute SHA-256 and adopt the cache under that hash, marking it unverified until a stage re-validates it. Cache hashes by (size, mtime) so the timer's no-op stays instant.

| Record | Necessary information |
|---|---|
| Source revision | Stable document identity, SHA-256 revision, role, course membership, filename/path, physical page count, source order, optional printed labels |
| Page | Source revision + 1-based physical page, native text/layout, rendered asset identity, optional crop bounds, actual model-input references |
| Teaching item | Stable local identity, source page/region, kind, description, destination unit or problem, state, evidence |
| Knowledge unit | Stable identity/path, central question, scope, definitions/notation, prerequisites, related existing concepts, source items, reference passages |
| Relationship | From/to identities, type, short reason, evidence or explicit inference |
| Issue | Stable identity, affected items/units, concrete problem, open/resolved state, resolution evidence |
| Run manifest | Owned outputs and last published hashes, stage/cache versions, dependency fingerprints, request/prompt/image hashes, route and model, attempts and usage, readiness, promotion state |

These can share a few JSON documents. They are not a workflow engine. Markdown stays the editable study material.

Physical PDF pages are the canonical reference; printed page numbers are labels. Source identity is by bytes, not filename: a rename of identical bytes triggers no new analysis, and a changed PDF is a new revision. After a revision that inserts or removes pages, reconcile with explicit old-to-new item mappings; never assume an unchanged physical page number means unchanged content. Concept identities survive title changes. Splitting or merging units leaves redirects or aliases so existing wikilinks and hand-edited backlinks do not break.

## 6. Phases and gates

Develop in an isolated vault. Deliver each phase as a reviewable patch with its acceptance evidence. Each phase leaves the old route working.

### Phase 0: Reconcile, protect, and measure (no model-route changes)

1. **Reconcile with the repo.** Read `AGENTS.md`, `LEARNING_CONTRACT.md` and the pilot report. Confirm what `extract.py` actually does (ARCHITECTURE.md says question extraction; this plan assumes text/layout extraction). Confirm the real roles of `vault.py`, `practice.py`, `exercises.py`, `ingest.py` and `tools/`, which ARCHITECTURE.md's component map omits. Record discrepancies and update ARCHITECTURE.md as a deliverable.
2. **Track the code.** `backfill/*.py` is currently gitignored along with its state, yet most work lands there and reviewable patches are required. Track the code and ignore only state (`done.json`, `transcripts/`, `errors.log`, `OCR_HANDOFF.md`), or move orchestration into a tracked root module. Extend pyright coverage to the changed backfill files.
3. **Characterize before refactoring.** Add golden-master tests of the current ingest path (ARCHITECTURE.md says it is unguarded). Keep the 13 existing OCR reliability tests green.
4. **Protect existing work.**
   - Baseline inventory and hashes of protected notes, personal files and metadata.
   - **Bootstrap ownership from vault git history.** A note is pipeline-owned and unedited only if its content equals its last pipeline-authored version and no later non-pipeline commit touched it. Everything else, and anything unidentifiable, is protected. Report the counts before any write. If pipeline commits cannot be identified, all legacy notes stay protected and the report says so.
   - Stop unconditional model merges. A file changed since its last pipeline version is preserved, and a proposed diff is staged. The simplest rule protects the whole edited file.
   - Preserve unknown frontmatter, aliases, dates and structured sources. Replace comma-based filename splitting with a compatibility reader that reports ambiguous legacy cases.
   - Staged writes, owned-output manifest and a small promotion journal. Verified pre-promotion backup of every affected file, including untracked ones. Atomic writes. Conflict re-check immediately before promotion. A crash must be resumable or recoverable. Rollback by a `pre-visual-<course>` tag plus the journal, matching the existing tag convention.
   - Commits use explicit pathspecs so unrelated staged changes are never swept in. Disable destructive wipe as a migration strategy.
5. **Fix known defects that remain on live paths, time-boxed:** provider prompt forwarding; unique-suffix deletion in OCR cleanup (add the `8cfb2f9` mirrored-label case as a fixture); recovered-output omission; sticky review states. Do not polish ladder code that is being demoted beyond what the scan path, baseline fairness and stale-flag reconciliation need.
6. **Spend ledger** as described in section 4, at the HTTP boundary.
7. **One-time baseline, kept light.** Read provider billing consoles and `errors.log` for what the old pipeline cost. Run the old path on the 30-page stratified set from recorded responses where possible, labeling simulated figures. Use only post-dpi-fix runs, because the earlier 29/30 escalation figure was inflated by a since-fixed bug. If cost is unavailable, record it as unknown.

**Gate:** simulated crash recovery, metadata preservation, edited and protected files, comma-containing filenames and unrelated staged Git changes pass. Failed requests consume budgets. Golden-master and existing tests pass. An ownership report exists. No live vault writes and no Anki changes during tests.

### Phase 1: Source-understanding and provider feasibility decision gate (small, decisive)

**Sequence clarification:** H0/H1/H2 are **pre-implementation research experiments** currently underway; they can be completed before the first production code patch. **Phase 0 remains the first implementation phase**, protecting the vault and establishing the integrated spend ledger. **Phase 1** then reconciles these pre-implementation results with the actual configured clients, regression suite and isolated two-lecture slice. Reuse accepted experimental artifacts instead of rerunning them without cause.

The old Phase 1 was cloud-first; its strict provider-capability checks **still apply**. The six-page cloud/local prototypes supply early data, not an approved 30-page comparison. Use the 30-page stratified set (prose, EML math, diagram-heavy teaching and original problems) and the two-lecture slice for the final route validation, reusing accepted artifacts and avoiding new calls on unchanged material.

**H0 — close the completed/partially terminated held-out test using existing artifacts (zero new cloud inference).** The newest recap independently spot-checked only EML p21 and Quiz 1 p1; those findings do not validate the other 25 outputs. Gemma completed 21 additional single-page responses; Qwen was intentionally stopped because its effective latency was not worthwhile on this GPU. **Do not rerun Qwen to finish a symmetric leaderboard** unless Gemma has a concrete failure that warrants comparison. Audit Gemma against the original 21-page PDFs and the independently prepared expectation ledger; document each math/visual/problem critical omission, hallucinated claim, and schema failure. Confirm exact end-to-end wall time and distinguish the reported ~11.7 s/page from inference/measurement approximations. Reconcile the unclassified 28th check from the initial six-page report. Treat 27/27 accepted outputs as a structural result until independent item-level source checks are provided. Record a **provisional Gemma-only pilot decision**, not full production sign-off. If Gemma misses critical content, design targeted cloud vision/crops or a narrowly justified alternate local test rather than hiding omissions.

**H1 — hybrid authoring parity pilot (maximum one authorized new cloud transport attempt).** Supply *accepted local* visual analysis for the existing six-page teaching set to the cloud T2 author, together with the relevant original source pages/crops when necessary and retrieved references. Reuse the cached full-cloud T1/T2 comparison; independently compare continuity, prerequisites, mathematical steps, labels, original problems/givens/solutions, source links and note usability. Log actual usage. A cheap but thinner teaching result is not an acceptable substitute. If parity fails, repair the source-to-author interface or use more targeted cloud visual analysis.

**H2 — source-first assessment experiment (maximum one authorized new cloud transport attempt initially).** Run an evaluation of hybrid authored work **against original page images and finished notes/problems**, not only its local VLM inventory. Measure actual tokens/latency/findings and whether previously known missing-given, sign or diagram errors are detected. Define whether any local checks can replace paid assessment segments while still assessing *every* physical page and preserving honest unassessed states. If evidence is weak or calls fail, retain the cloud full-source-first baseline rather than quietly relaxing Phase 5.

**H1/H2 authorization boundary:** Prepare exact prompts, page/crop inputs, output caps, provider entitlement and spend reservations, then **request explicit permission before sending any new ingestion cloud call**. Tool-assisted coding via Pi/HERDR is separate from ingestion transport accounting.

Run any remaining cloud transport feasibility probes only if H1/H2 cannot establish the real provider's required capability. Do not automatically send another exhaustive cloud 30-page batch on top of valid cached prototypes.

Test, with real calls:

- Ordered multi-page input of 4, 8 and 12 images, plus native text, a nontrivial original prompt and a strict page/item-ID JSON response.
- Image order and page-ID fidelity (a deterministic swap check: each returned page's quoted numbers should overlap that page's native text more than any other page in the batch).
- Completeness without trusting `finish_reason`. Validate that the JSON is complete, every expected ID is present and numeric/equation tokens from native text are represented. (The old `done_reason="length"` finding applies in both directions.)
- Legibility at overview resolution versus crops on a dense equation and a multi-axis figure. Do not carry over the old 200-dpi OCR setting.
- Request byte limits, maximum output, usage reporting, refusal and error handling, latency.
- Measured tokens and cost per page at each render setting.

**Output:** a decision record naming the validated local/default/fallback/assessor policy, actual model/runtime/quantization, batching strategy, render/crop rules, critical error findings, measured accepted-page latency, measured *cloud* usage per role, first-course spend forecast and explicitly chosen caps. Separate `approved`, `provisional` and `not measured` fields.

**Reliability fallback.** The initial Gemma configuration uses **one page image per request plus neighboring pages' native text**, because its multi-page JSON was malformed at temperature zero. Qwen's valid earlier six-page batch remains useful evidence, but its expensive held-out run was stopped; Qwen optimization is explicitly deferred. If local fails source-fidelity gates or is unavailable, use an approved cloud vision path under an explicit budget; if that cannot run, stage as incomplete/retryable. Batching is an optimization, not a correctness requirement.

**Gate:** H0 held-out fidelity, H1 accepted teaching parity, H2 full-source assessment feasibility, compatible provider capabilities, reproducible request accounting and a viable cost/latency plan all pass for the two-lecture slice. If a gap remains, document the fallback and do **not** silently mark a course `study-ready`.

### Phase 2: Sources, assets and visual analysis (two-lecture slice)

Touches `extract.py`, source staging in `vault.py`, `backfill/backfill.py`, `providers.py` and the configured client.

- Archive original bytes and create a record for every physical page, including blank, administrative and repeated pages. Deduplicating an identical page image never removes its source identity.
- Native text and layout are extracted cheaply and kept alongside the visual. A page verified blank by pixels is recorded with that reason and no model call. Every other page, including sparse and image-only ones, receives visual analysis. Never classify a page as title, photo or complete merely because OCR returned little text.
- Cache page renders for predictable inline reading. Derive focused crops for small equations, multi-axis figures and assignment figures, with bounds validation and a full-page fallback. A crop is supplementary, never the only copy of a figure. Derived-image cache keys include source revision, page, crop geometry and render settings.
- Extend the client boundary to accept ordered images with page IDs and structured output where supported, keeping the legacy one-image interface. This is an explicit dependency, not an assumed capability.
- Analyze each page with the validated route and its supported request shape. For provisional Gemma, use **one page image per local request**, native text and neighboring text/context, plus a stable continuation pointer. Merge separate page outputs deterministically. Do not force 6–12 images per call merely to reduce request counts; use bounded contextual cloud batches only if a provider has passed the specific fidelity gate. A derivation or question spanning pages must have explicit source-linked continuation.
- Record concepts, definitions, notation, conditions, equations, figure relationships, examples, original questions and subparts, supplied solutions, references and logistics. Distinguish visual observation from inferred explanation. Never promote a low-confidence guess to a fact.
- **Validate every response before accepting it:** schema, ID set equality, order, truncation and numeric-token recall against native text. Reject apparently successful but truncated, malformed, ID-mismatched or incomplete responses. Resume only the missing work. Where native text and the visual disagree on a formula or number, preserve both and target a high-resolution crop or source-first repair.
- Every page gets an assignment. Every identified item gets a destination or a specific unfinished state.
- `glm-ocr` runs only for scans and identified extraction defects. It is lazy-loaded and optional; its absence does not authorize lost source content. Record local-VLM failure/unavailability separately and use an approved cloud visual fallback or stage incomplete under the hard cap.

**Gate:** page counts, hashes, assets, crop bounds and physical-page links validate, and accepted visuals and PDFs are reachable from a portable copy of the vault. Mixed text/vector diagrams, a scan, a sparse equation and the EML placeholder-text/visible-figure case survive. Real-provider analysis returns usable page IDs. Interrupt and resume works.

**Stop point:** the system now has a trustworthy source index and analysis cache even if nothing later is built.

### Phase 3: Plan, retrieve, author, practice (two-lecture slice)

Touches `textbook_index.py`, `filing.py`, `dedupe.py`, `practice.py`, `exercises.py`, `ground_ocr.py` and a new authoring entry point.

**Plan.** One cloud course plan built from the source-item ledger, not summaries alone: central questions, knowledge units, prerequisites, lecture contributions and links to existing concepts. Large courses use bounded topic-level aggregation and reconcile final assignments back to every page and item, so a low-frequency theorem or original problem cannot vanish into a summary. Distinguish `requires`, `helps explain`, `contrasts with`, `special case of`, `applies` and `tested by`. Check hard-prerequisite cycles; conceptual links may be cyclic. Keep treatments separate when assumptions or notation differ.

**Retrieve.** Improve the existing SQLite retrieval with chapter structure, concept terms and neighboring pages, and return coherent passages. Calibrate on fixtures; no universal BM25 cutoff. Track physical pages separately from indexed text pages, and never claim a cover-only index searches a whole book. There is no automatic citation-time OCR. Instead, check for free that each cited passage ID exists and its key terms appear in it. Existing protected note sections serve as authoritative local context.

**Gaps.** Analysis emits gap candidates; the plan call turns them into per-unit reference queries. If that proves insufficient for a unit, that unit alone uses two-phase authoring within the repair allowance.

**Author.** Coherent units combining lectures where useful, from the plan, source images or crops where visual reasoning matters, relevant existing concepts and retrieved passages. Each task receives its neighbors' notation and prerequisite contract and returns a short summary for map synthesis. Per unit, as the material needs:

- A central question and intuitive explanation.
- Definitions and symbols at the point of need, with local reminders of essential prerequisites.
- Mechanism, assumptions, derivation steps and explicit transitions.
- Original figures with an explanation of axes, arrows, labels and sequence; source artwork preserved.
- A worked example where appropriate, then a prediction, application or misconception check.
- Formal depth, source detail and answers in expandable sections, without hiding necessary reasoning.
- Source-item destinations and connections, each with a reason.

This is an editorial contract, not a template. One formula or keyword does not become its own note.

**One provenance vocabulary**, used in notes, issues and migration: `lecture`, `textbook`, `derived`, `added` (general knowledge, labeled optional), `proposed correction`, `transcription/reconstruction`. Conflicting sources are retained and explained. Unsupported essential context stays a visible gap. Existing "Expanded from general knowledge" callouts map to `added`.

**Math and visual claims.** For critical content, keep a compact claim-to-evidence map (equation, assumption, value or figure claim → source page and crop or passage → note section). Recalculate simple substitutions, units and stated results deterministically. Flag unsupported source additions rather than repairing them from model memory.

**Identity.** Reuse known IDs and exact aliases first, retrieve bounded lexical candidates (aliases and FTS over headings and definitions; no embedding dependency), and decide ambiguous cases during authoring. No LLM call per duplicate candidate. Ambiguous merges become staged proposals, and protected canonical notes survive. This replaces the title-exact-only dedupe; update the non-goals section of ARCHITECTURE.md to say so.

**Practice.** Preserve original wording, numbering, subparts, figures, givens, units and supplied solutions with page references. Where reliable transcription is unavailable, the original region is canonical and any text is labeled transcription or reconstruction. Keep original tasks, supplied solutions, worked examples and authored questions visibly distinct. Do not generate missing assignment answers by default; generated answers are labeled. Link each question or subpart to the concepts it exercises. Include bounded authored practice, covering application and diagram interpretation as well as recall.

**Gate:** the CMM visual and EML math slice yields connected concept notes, original-source practice and understandable reasoning. Every rubric item has a destination or an explicit unfinished state. Numbers, signs, assumptions and source-versus-added content survive comparison with the originals. One relationship is navigable across lectures and one to an existing-vault concept.

### Phase 4: Maps, source index and reading experience

Touches `moc.py` and Markdown export in `vault.py`.

- Author the course MOC once per affected course revision from the plan plus completed unit summaries, definitions and relationships, then cache it. Show a small entry map of central questions, a recommended route with reasons, prerequisites, practice and a revision route. Avoid an all-node graph.
- Keep lecture MOCs as narrated source-order routes built from the same catalog, with no redundant calls.
- Provide a **source index** where every page and item leads to its explanation, problem, reference entry or explicit gap. Keep detailed diagnostics there, out of the study flow. Source links on figures and problems stay unobtrusive; original and authored content are clearly differentiated.
- **Agent-ready provenance (required, not an exam UI):** encode stable course ID, lecture identifier/ordinal, PDF source revision, 1-based physical page, teaching-item IDs, note paths/anchors, original question/solution IDs and prerequisite links in the existing records/Markdown metadata. Retain the distinction between a quiz's selected lectures and earlier required prerequisites. A globally shared concept note must not falsely imply that *all* of its content belongs to those lectures.
- Supply a small **read-only scoped retrieval command/contract** (or documented SQLite query), e.g. `course=<id>, lectures=4..9`, returning source items, note sections, figures, original questions and prerequisites with provenance. Prefer reusing existing search/index code over building a new service or plugin. Any external Pi/Codex study agent can use this to prepare a quiz or tutor interactively; it should store ephemeral study sessions separately, never overwrite canonical notes without an explicit edit/promotion workflow.
- A brief `STUDY_AGENT.md` or `AGENTS.md` section may document allowed retrieval, citation and write boundaries for external agents. **Do not add native quiz-prep UI, tutoring dashboards or study-session orchestration** to the ingestion pipeline.
- The default reading view shows the question, a concise explanation, the original visual, a next step and a small practice interaction. Derivations and answers are expandable.
- Resolve identities to real paths and anchors in code. Validate wikilinks, heading links, PDF page links, math syntax and images in the actual target renderer. Obsidian is the first full client; the existing browser reader must keep working on the same files.

**Gate:** course, concept, lecture and practice routes work. Figures and math are legible on phone and desktop. Answers reveal correctly. A copied vault keeps working links. A newly imported relevant lecture appears in the map and index without duplicating concepts. Native Obsidian is tested, not inferred from browser output. A read-only scoped lecture-range retrieval produces correct source items and prerequisites without leaking unrelated lecture material or changing canonical files.

**Stop point:** one course is usable for studying.

### Phase 5: Assessment and repair

Touches `coverage.py`, `audit.py`, the vault audit and math tools, and a small fixed evaluation set. Reuse `tools/vault_audit.py` and `tools/check_vault_math.py`.

Separate the evidence:

| Evidence | Requirement |
|---|---|
| Source preservation | Every PDF and page intact and reachable; no missing assets |
| Page assignment | Every physical page has a destination or an explicit nonteaching or gap entry |
| Visual input accounting | Every lecture page was supplied at usable resolution; authors received relevant originals |
| Item accounting | Every inventoried definition, condition, figure relationship, equation, example and task has a destination or state |
| Explanation assessment | Source-first rubric for definitions, reasoning, prerequisites, visual interpretation and application |
| Correctness | Deterministic math and data checks and source comparisons pass; discrepancies stay explicit |

The first four are mechanical. An inventory produced by a model can miss items, so compare originals to outputs, not only outputs to the model's own inventory. As a model-free check, reuse the existing token-recall code on numbers, equations and defined terms from native text against the analysis output, with the threshold calibrated on the 30-page set rather than copied from the old 0.60.

**Severity.** *Critical:* missing lecture or problem content, wrong sign, value, unit or equation, misleading figure interpretation, a lost question subpart, a broken source asset, a destructive vault edit, or a claim represented as checked when it was not. *Noncritical:* optional context, wording polish, a low-priority link.

**Assessment.** Run a source-first assessment across **every lecture page**, supplying the original pages plus relevant finished note/problem sections and needed context. The 19 October baseline is consolidated **cloud** assessment. H2 may validate a mix of local mechanical/visual checks plus targeted cloud assessment **only if** blind spots and independent source coverage are adequately measured; until then do not replace the baseline. The assessor looks for items the inventory missed as well as inadequate destinations. Record the exact page/section scope, findings, provider/model family and whether the assessment is independent; a generic pass or model confidence is never enough. Cache and rerun only affected pages after changes. Same-model review is not an independent correctness guarantee.

**Independent expectation set.** A small hand-specified set of correct symbols, source facts, problem subparts and interpretive requirements, written outside the generation output. The regression set below is its core, and where a second family is configured, run it there.

**Regression set** (from actual failures): ridge objective scaling and stationarity; correlated-predictor LASSO reasoning; unit conversion; graph panels with different axes; physical versus printed page confusion; muscle overlap versus productive force; image-only content behind placeholder text; dropped problem subparts; cross-course concepts that must stay distinct.

**Repair.** One repair pass per failed unit, using the finding and original context, within an explicit repair allowance. Keep successful outputs cached and revalidate repaired content and its dependents. No recursive re-filing of page fragments, no fake recovery sources, no permanent panel of judges. A disputed high-risk finding is preserved and stopped for a human or a specifically budgeted second-family check, never settled by a model vote.

**Issue state** describes concrete problems. Sparse content, missing independent verification or model disagreement alone does not produce blanket review warnings, and an answered API request never clears a real issue. Detected gaps, unmeasured areas and human verification stay distinct. Existing `review:` flags migrate to issues.

**Course states.**

- `staged`: built, not promoted.
- `usable`: all mechanical gates pass and routes work, but some pages are unassessed or non-critical issues are open. The unassessed pages and the exact local/cloud assessment coverage are listed.
- `study-ready`: every lecture page has been source-first assessed by the **approved** policy, all fixed release-critical cases pass, no known critical defect; never infer exhaustive correctness solely from inventory matching or model self-review.

If the budget runs out mid-assessment, the course stays `usable` with the exact unassessed pages listed. Report source accounting separately from the scope and results of semantic assessment.

**Gate:** every lecture page of the first course has been assessed, release-critical cases pass, no known critical defect is hidden, and remaining gaps have precise destinations.

### Phase 6: Updates, then course-by-course rollout

Touches `backfill/backfill.py`, `rebuild.py`, incremental dependency manifests, migration docs and the CLI.

- Keep the noninteractive entry point and existing flags. Add explicit course/source selection, isolated output, stage-only, replay, budget and promotion controls. Proposed flags are not working commands until implemented, so document exact commands once they exist.
- Replace filename-only `done.json` decisions with source revisions, stage versions, dependency fingerprints and output state. Keep separate stage keys so an export tweak never triggers new analysis. Cache keys include model ID, prompt hash and render settings.
- Exactly one production path may claim a source revision as finished. An old `done.json` entry must not suppress an unbuilt visual course. The service must not auto-promote.
- Rerunning identical inputs with intact outputs makes zero model calls and rewrites no study files. Missing generated outputs are restored from accepted cache, and edited outputs become proposed diffs.
- A new lecture reuses relevant concepts and replans only the affected course areas. A changed reference invalidates only dependent explanations. A change to a shared concept marks affected courses for bounded review, never a full-vault rewrite.
- Distinguish semantic duplicates, renamed sources and genuinely changed revisions. Retired sources keep history, and removal is a proposed retirement that checks remaining provenance.
- Promote in small course revisions with a diff, preserved originals, an issue report and exact rollback instructions. Optional Git and Anki effects stay separate from content staging.

Rollout gates:

1. Repeat the two-lecture slice through the real provider, cache and export path. The pilot is a fixture, not evidence.
2. Complete one whole course (source order, teaching order, all questions, consistent notation and prerequisites) and promote it. **Only now does the new route become the default and the legacy ladder leave the default path.** The ladder's code stays until gate 4 completes.
3. Add a connected second course. Test a real cross-course relationship, a shared-concept update and a related-but-distinct treatment.
4. Stage the remaining courses and practice sources. Reconcile protected notes and stale warnings.
5. Promote the reconciled revisions. Run the whole-vault link, source and ownership audit and write the final readiness report, listing unresolved items.

**Gate:** cache, resume, update and rollback cases pass. Unchanged reruns make zero requests and give stable study bytes. Protected material is intact. A staged build with unresolved critical items is reported as staged or incomplete, never finished.

## 7. Code ownership map

| Files | Responsibility after upgrade |
|---|---|
| `backfill/backfill.py` (tracked per D3) | Compatible orchestration, roles, staged runs, incremental completion, budgets; the old ladder leaves the default path only at rollout gate 2 |
| `extract.py`, `glm_ocr.py` | Cheap text/layout extraction and optional bounded local OCR; preserve raw evidence and every page (confirm `extract.py`'s real role in Phase 0) |
| `providers.py`, `gemini_client.py`, `zai_client.py` | Route selection and pinning, ordered multimodal inputs, prompt fidelity, capability checks, structured results, shared transport accounting |
| `textbook_index.py`, `ground_ocr.py` | Revision-aware retrieval, coherent passages, scanned-book coverage records, targeted page OCR, citation existence checks |
| `filing.py`, `dedupe.py` | Plan-driven authoring, stable concept identities, reasoned links, conservative lexical reconciliation |
| `practice.py`, `exercises.py` | Original visual tasks and solutions, numbering and subparts, concept links, no duplicate extraction |
| `moc.py` | Guided course synthesis and deterministic navigation rendering |
| `coverage.py`, `audit.py` | Mechanical accounting, source-first assessment, severity, repair records |
| `vault.py` | Protected writes, ownership, staging, atomic promotion, rollback, metadata compatibility |
| `rebuild.py`, `bin/*`, README, AGENTS, ARCHITECTURE | Same contracts for repair and rebuild tools; remove obsolete trust claims; document the real route |
| `search.py`, existing SQLite/manifest helpers, `STUDY_AGENT.md` or `AGENTS.md` | Read-only lecture-range provenance query and external-agent usage guidance; no native quiz application |
| `flashcards.py`, `anki_sync.py`, `embeddings.py` | Unchanged in v1 (Appendix A) |

Extend the existing flat modules, adding only the few helpers needed to keep analysis and records out of an oversized driver. Do not copy the pilot into a parallel pipeline or keep two competing implementations indefinitely.

## 8. Validation and delivery

Use network-blocked regression checks plus recorded provider responses for ordinary tests. Run pyright including the changed backfill scripts. Add no dependency without following the repository's approval rule (pytest is already a dev-only dependency).

Required cases:

- **Source and pages:** image-only and vector pages; sparse equations; a scan with no text layer; a blank page; page IDs or images swapped inside a batch; dense diagrams legible only at higher resolution; physical versus printed page numbers; different revisions with shifted pages; rename and changed-byte PDFs.
- **Model behavior:** changed digits and signs; legitimate repeated text with a unique suffix; truncated output; a finish response with an expected item missing; JSON/LaTeX escape damage; missing image capability; a cloud route that refuses or silently ignores images; missing reference support; split derivations and questions.
- **Cost and failure:** transport outage; budget exhausted before essential checking; failed requests consuming budget; request-size limits (20 MB-class inline limits or provider-specific ones); no-remote-output simulation; local OCR backend absent.
- **Vault and state:** edited or verified notes; a user edit colliding with a staged promotion; unrelated Git staging; assets broken after copying the vault to a second device; an old checkpoint wrongly marking an unbuilt course complete; late recovered content in maps; resolved flags; course-to-course relationships.
- **Lifecycle:** cold build, unchanged rerun, partial resume, single-lecture addition, reference update, crash between file promotions, rollback.

These are reproducible fixtures, not new always-on agents.

Deliver:

1. Patches per phase with a short rationale mapped to this plan.
2. Exact isolated-run, resume, replay, promotion and rollback commands.
3. The H0/H1/H2 and Phase 1 decision record, with provenance, accepted-page quality/latency and measured role-level cloud usage.
4. Source, page and item records, concept notes, maps and practice for the slice, then a whole course, then cross-course examples, with route and visual-evidence manifests.
5. Source-first assessment results with audited scope, actual failures and targeted retest evidence.
6. Measured spend and usage (paid cloud, free-tier calls, latency, unknowns marked) for the old route on the 30-page set and the new route on the same set, compared on accepted units, defects and source fidelity. This is informational. Promotion is blocked by the absolute cap and the quality gates, not by parity.
7. A reconciled full-vault staged diff, a protected-file and metadata preservation report, then the promoted vault and final audit when that rollout is executed.

The final promise is inspectable source preservation, explicit teaching coverage and a usable connected study system. Absolute semantic correctness cannot be guaranteed from PDFs alone, especially when lecture speech is missing. That limitation must not become an excuse for silent omissions: preserve the evidence, account for identified material, and surface the precise unfinished explanation.

## Appendix A: Deferred and optional (off by default, each needs its own measured gate)

- **Additional local-model shopping or optimization** (larger 27B models, alternative quantizations, Gemma MTP draft decoding, ROCm versus Vulkan retuning, speculative execution, two-model cascades). The measured Gemma 4/Qwen3-VL pilot has already moved *one* local VLM worker into the conditional Phase 1 candidate. Do not turn optimization into a prerequisite, add models without an observed failure class, or mistake 6-page speed for full-course reliability. A selected local model is **never its own sole, unverified correctness authority**.
- **Provider Batch/Flex modes** for offline builds (advertised discounts of roughly half). Benchmark reliability and latency, track completion and charges, and prevent duplicate pending jobs. Rate cards and free routes change, so re-check them before relying on them.
- **Free external vision routes** as an optional worker. Quality, quotas, privacy and future pricing are not assumed.
- **Embeddings** for candidate retrieval, only if lexical candidates produce false-negative duplicates. They consume quota.
- **Anki**: stable-ID card updates from accepted final content. First check how `flashcards.py` derives IDs today, and build a legacy-key map so new IDs do not duplicate existing cards or orphan scheduling history.
- **Reader and mental-map polish**, rendered from the same relationship records without a graph database.

## Latest repository handoff: 20 October 2026 (verify before action)

**Authority:** `HANDOFF_STATE.md` is the latest agent's *reported* repository state and is a starting point for inspection, not proof the working tree is unchanged. Preserve this distinction when starting a new conversation/agent.

- Repo reportedly on branch `backfill`, commit `7f27fbc` ("FutureV2 Decisions"), with a clean tracked tree and **untracked `benchmark/`**. Never treat untracked as disposable: it contains benchmark provenance, input renders, cache, reports and model outputs. Verify `pwd`, remote, worktrees, `git status`, `git log`, and paths first. Two paths have appeared in prior work (`/home/iaikansh/secondbrain-pipeline` and `/home/iaikansh/Work/SecondBrainPipelineV2`); resolve symlinks/checkout identities rather than assuming they match.
- Live vault is reported as `~/Documents/second-brain`. Treat it as **read-only** during onboarding and experiments. The `backfill.service` reportedly is inactive/disabled; verify before doing any migration or automatic ingestion.
- Legacy `MERGE_PLAN.md` describes a draft fast-forward `backfill` → `master` after a full legacy backfill run and spot checks. **Whether its Phase 0 gate completed is unknown.** The missing `done.json` / transcripts do not prove it failed or succeeded. Inspect `MERGE_PLAN.md`, `backfill/doc_created.json`, vault contents and history; provide a read-only state report and propose the smallest safe merge-reconciliation action. **Do not automatically run a large legacy backfill, delete one-off scripts, force Git operations, merge branches, start services, or alter the live vault solely because the handoff lists these steps.** Obtain approval for consequential merge/legacy ingestion decisions if needed.
- The repository's `LEARNING_CONTRACT.md` defines learning requirements, `AGENTS.md` constrains coding changes, and the current living upgrade plan defines the target V2 system. Read all three. `ARCHITECTURE.md` describes existing behavior, and `MERGE_PLAN.md` is a *draft* legacy-transition plan. `7f27fbc` reportedly records "FutureV2 Decisions"; inspect the actual diff rather than guessing what it locks.
- Legacy state reportedly uses R0 local pixel checks → R1 `glm-ocr` → cloud escalation → Gemini arbitration, with cache v2 and 13 backfill tests; `ingest.py` lacks equivalent tests. The new V2 implementation is **not production deployed**. Retire the old ladder from the *future default* only after compatibility and protection gates.
- H0 source-fidelity review remains open: the agent reports 27 Gemma single-page **structurally accepted** pages (6 tuning +21 held-out); only 2 pages were explicitly post-hoc compared to source renders. Check original pages against full outputs item by item, including mathematics, diagrams and question givens. The model's claimed `source_pdf` and `source_page` are known untrustworthy: inject identifiers from the trusted PDF manifest.
- Qwen held-out was deliberately stopped for poor effective throughput and near-capacity VRAM; do not restart only for symmetry. Gemma single-page on llama.cpp Vulkan/RADV is the **pilot candidate**, not an approved production model. H1 hybrid note authoring and H2 independent source-first assessment have **not run** and require explicit authorization for new cloud ingestion.
- The study experience should be **agent-ready**, not a native quiz-preparation feature: scope query by course/lecture/page, predictable stable source IDs, meaningful concept backlinks, and external-vault-agent instructions. The core pipeline owns the knowledge base; optional tutoring/exam workflows run through an agent inside the vault.

**New-agent first milestone:** read-only repository/git/legacy-merge assessment, then produce a ground-truth-based Gemma content review using cached artifacts (no new inference). Report discrepancies, unknowns and exact next step. Keep the V2 Stage 0 safety gates and its required staged migration intact; do not conflate an unfinished legacy master merge with permission to alter production.

## 9. Long-horizon next-action queue (update continuously)

This section is the single source of truth for *what to do next*. Do not leave multiple contradictory “final plan” or “next” files.

1. **NOW — first verify the reported repo/branch/worktree/legacy merge state read-only, then close H0 without more model inference:** audit Gemma's accepted 21 held-out outputs against the original PDFs and independent teaching-item expectations (beyond the two documented spot-checks). Publish per-item PASS/PARTIAL/FAIL/NOT CHECKED, list any critical omissions, distinguish structural acceptance from source fidelity, verify exact wall-time, resolve initial 28th check and reconcile report/provenance discrepancies. Preserve Qwen's completed batches but document why the remaining run was intentionally stopped. Do not restart Qwen solely for benchmark symmetry.
2. **NEXT — approve Gemma-only pilot route conditionally:** specify the precise red flags and deterministic checks that trigger source crop/cloud escalation; note that a local model cannot certify its own complete source coverage. Stop if semantic omissions are severe. No broad model shopping or context/quantization optimization as a prerequisite.
3. **THEN — H1 (requires authorization for cloud ingestion):** one small local-evidence-to-cloud-authoring test with cached baseline comparison and original-page access; measure accepted notes, mathematics, visual explanations, question fidelity and cloud usage.
4. **THEN — H2 (requires authorization):** one source-first original-PDF-vs-authored-note assessment test; measure actual cost and defect detection before selecting the full-page audit policy.
5. **ONLY AFTER H0/H1/H2 — freeze a provisional implementation policy**, perform **Phase 0** repository reconciliation, owned-file protection and the budget meter, and then use **Phase 1** to verify that routing through real clients reproduces the accepted experimental evidence. Phase 2 introduces the isolated two-lecture slice. Stage-only; leave the legacy route and live vault unmodified until the later rollout gate.
6. **After the slice passes —** finish one whole course, manual promotion, incremental lecture addition, second-course link test, protected migration and final audit, in the original Phase 0–6 order.

### Agent handoff / continuity contract

For every new session or coding agent:

- Read this file **and** current `AGENTS.md`, `LEARNING_CONTRACT.md`, latest benchmark `REPORT.md`, issue ledger and relevant stage manifests.
- Before work, report `current commit`, `branch`, clean/dirty state, `active executor(s)`, latest verified milestone, approved model/route, budget and next numbered action. **Never assume the benchmark checkout equals the original repository path.**
- Execute only the smallest next gate. Preserve acceptance artifacts, strict source provenance and a recoverable staged state. Never edit production/live-vault notes in a benchmarking task.
- After work, update the dashboard, evidence ledger, decisions, blockers, one next action, and change log **in this same file**, using measured data and exact artifact paths. Flag changed policy as `proposed` until the test passes and the user approves adoption.
- Do not silently create a second `FINAL_UPGRADE_PLAN.md`, add new model candidates, run unsolicited cloud ingestion, install frameworks or create a native exam-prep product.

### Open blockers / missing evidence

- Gemma held-out **structural completion** reported on 21 additional pages, but only EML p21 and Quiz 1 p1 are documented as visually compared to source renders. Independent item-level source-fidelity on the remaining pages, critical-omission audit and exact timing/provenance reconciliation have not been supplied. Model-inferred source PDF/page identity is known unreliable and must be replaced with manifest-injected provenance. Qwen held-out was intentionally stopped; no matched full held-out ranking exists, and none is required for the Gemma-first pilot.
- H1 teacher-quality comparison and H2 full source-first assessment **not yet measured**.
- New recap cloud token breakdown conflicts with the earlier measured successful T1: reconcile actual provider usage artifacts before forecasting.
- Python-ingestion endpoint/quota entitlement for the user's Z.ai plan needs confirmation before billing assumptions.
- Repo checkout, project paths, current branch, actual ownership and referenced `LEARNING_CONTRACT.md` require Phase 0 reconciliation.
- Actual existing-vault note ownership, incremental cache invariants and complete rollout remain unverified until implementation gates pass.
