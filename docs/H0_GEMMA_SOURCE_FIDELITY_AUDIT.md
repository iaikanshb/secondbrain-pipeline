# H0 — Gemma 4 12B Q4_K_M Source-Fidelity Audit (offline, no inference)

**Date:** 2026-10-20 · **Branch:** `v2` · **Method:** item-level comparison of existing cached Gemma outputs against source evidence. Zero model calls, zero vault writes.
**Current review status:** H0 research audit completed with documented exceptions (§§7–14). All 27 pages have primary source-derived audit coverage; source/context unknowns remain explicit. Sections 1–6 preserve historical worker grades and are not the primary acceptance verdict. Gemma remains a conditional research candidate; unrestricted local-first or production use is not approved.
**Auditor basis per page:** (a) my direct visual inspection of the render, (b) the pre-inference independent expectation ledger (`benchmark/local_vlm_compare/heldout/manifest.json`, written from direct page inspection before any inference), (c) deterministic token/value checks against native PDF text layers, (d) arithmetic recomputation. Basis is recorded per page below.

## 1. Provenance verification (all verified before auditing)

- Tuning PDFs: 3/3 sha256 match `benchmark/selection_manifest.json` (EML_Lecture4_GC, CMM_L5, Quiz 1 2024, from `~/Documents/second-brain/02-Resources/`).
- Held-out PDFs: 11/11 located in the vault `02-Resources/` (sha256 recorded in §5; the held-out manifest itself records no PDF hashes — gap noted).
- Input renders: 21/21 held-out render sha256 match the run's recorded `input_render_sha256` (`runs/20261020_015714_heldout_results.json`). Tuning renders exist but were never hash-recorded (gap noted).
- Gemma-claimed `source_pdf`/`source_page` ignored throughout. `source_pdf` is "..."; page values 7 and 21 match the printed footers of BDA_L5 physical p19 and CMM_1992 physical p3. They are not invented numbers, but they do not identify the trusted physical pages. See §11.

## 2. Per-page results — 27 pages: 19 PASS / 6 PARTIAL / 2 FAIL / 0 NOT CHECKED

Basis codes: **V** = auditor viewed render · **L** = pre-inference independent ledger · **D** = deterministic native-text/arithmetic check.

### Tuning six (single-page runs `20261020_004552_gemma_single__*`)

| Page | Result | Basis | Evidence |
|---|---|---|---|
| EML_L4 p21 (ridge def) | PASS | V+D | Objective, FOC `-2X'(y−Xβ̂_R)+2λβ̂_R=0`, closed form verbatim-correct; math recomputed. |
| EML_L4 p22 (ridge bias) | PASS | D | Full derivation chain; `Bias(β̂_R|X)=−λ(X'X+λI)⁻¹β` correct; correlated-regressor caveats captured. |
| CMM_L5 p11 (length–tension) | PASS | V | Axes 0–18 lbs, three curves, Control Zone, Physiological range, Tissue max, "Human forearm flexors" all captured. Noncritical: x-range given as "0–0.9" (tick labels start 0.1; source has "09" typo at 0.9). |
| CMM_L5 p22 (size principle) | PASS | V+L | Recruitment order small→large MN, recruited vs non-recruited circles, force axis. |
| Quiz1 p1 | PASS | D | Q.1 false-statement rationale; Q.2 all four socket-order subparts + supplied answer "C" (correct). |
| Quiz1 p2 (BDP) | PASS | D | Source says **1Kb = 1000 bits** (lowercase b, not kilobytes); T=240 ms; BDP=2.4 Mbits recomputed correct; marks [2+3]. |

### Held-out 21 (`20261020_015714_heldout_results.json`)

| Page | Result | Basis | Evidence |
|---|---|---|---|
| CN_L11 p6 (rdt interfaces) | PASS | L+D | All four API functions, packet=Header+data, both implementations, unreliable channel. Noncritical: bidirectional data flow implied by arrows, not stated. |
| CN_L11 p8 (rdt1.0) | PASS | L+D | Perfectly reliable channel, no bit errors/loss, both FSM states and transitions (make_pkt/udt_send; extract/deliver_data). |
| CN_L11 p10 (rdt2.0) | PARTIAL | L | ACK/NAK/checksum/stop-and-wait captured; **retransmit-on-NAK trigger rule not explicit** (retransmission appears only as a bare concept). Noncritical-to-moderate. |
| CN_L12 p8 (pipelining) | PARTIAL | L | Pipelining definition and stop-and-wait US-map figure captured; **"rdt3.0" topic label absent**; sequence numbers/buffering appear only as bare concepts. Moderate. |
| EML_L5-7 p18 (KKT) | PASS | V+D | S vector def, `λ ≥ 2‖S‖∞`, boxed implication, Step-1 narrative — all verbatim-equivalent. |
| EML_L5-7 p25 (Stata refs) | PASS | L | All 11 Stata commands and all four literature references captured (in `observed_vs_inferred.observed`). |
| EML_L5-7 p26 (class quiz) | PASS | L+D | Task, both reference links, histogram comparison, SE question, "open book/notes/internet", 30-min limit — all present. |
| EML_L8-9 p2 (adaLASSO) | PASS | L | Weight formula `w_j=1/|β̃_j|^ν`, ν>0, consistent-β̃/OLS, p<N vs p>N limitation. |
| EML_L8-9 p17 (section title) | PASS | L | Title + three focus areas. |
| CMM_L7 p5 (reflex arc) | PASS | L | Receptors→sensory→relay→motor→muscle; brain pathway as parallel route. |
| CMM_L7 p8 (homunculus) | **PARTIAL (critical omission)** | V | Sculpture, exaggerated features, hands described — but the **educational meaning (body-part size = cortical sensory representation; exaggerated lips/tongue) omitted**; amazon URL caption omitted (noncritical). Silent omission that schema validation accepts. |
| CMM_L7 p17 (motor cortex) | PARTIAL | L | Brain highlight, topographic map, amplitude/speed captured; Motor Map body-part list coarsened (generic face/arm/hand… vs source lips/jaw/tongue…toes/fingers); **motor-vs-sensory cortex distinction missing**. Moderate. |
| CMM_L7 p24 (SMA paper) | PARTIAL | L | Both panels + SMA-in-both captured; **paper title/authors missing**; "motor cortex strongly active in performance" differential not explicit. Moderate. |
| CMM_1992 p3 (Goodale & Milner) | **FAIL** | V | Three critical findings: (1) figure relationship **swaps stream labels** ("dorsal (what)…ventral (where)" — source: dorsal=spatial/where, ventral=object/what; the page's point is what-vs-how); (2) **invented circular definitions** of Prehension/Apprehension presented as source definitions; (3) omitted Balint's-syndrome grip-aperture example, occipitotemporal visual-agnosia detail, and double-dissociation logic. Densest page (journal scan, zero native text). |
| BDA_L5 p19 (tiled CUDA) | **FAIL** | V+D | **`A[row*M + aCol]` transcribed; source (native text layer, deterministically confirmed) reads `A[row*K + aCol]`** — wrong indexing stride, silently wrong code. All other items correct (TILE 16, col/row, t-loop, B stride `bRow*N`, K=30/TILE=16 example, syncthreads note). |
| CN_QUIZ_SOL p3 | PASS | D | 800,000 bits, 0.8 s = 800 ms boxed, Q3 N=5 objects — recomputed. |
| CN_QUIZ_SOL p4 | PASS | D | 2 RTTs/object, total 10, full RTT-breakdown table with row values 1/1 and totals 5/5. |
| EVS_L2 p13 (forest area) | PASS | D | 765,210 km², 23.28%, 416,516/223,309/125,385 — all exact. |
| EVS_L2 p21 (parks) | PASS | L | Kanha 650/250/300 km², Kaziranga details/1905/1974/430 km², Keibul Lamjao 40 km² floating; 11 km² mangrove ambiguity honestly flagged rather than fabricated. |
| CN_MIDSEM p2 | PARTIAL | L+D | Q.3 [2]+answer, Q.4 (a)/(b)(i)/(b)(ii) traversal sequences exact, Q.5 givens/marks, honest "cut off at bottom of page". Defect: an **inferred load-time formula placed in `equations[]`** — model inference presented in a source-evidence field. |
| BDA_QUIZ1 p2 | PASS | D | Q6=13, Q7=11, Q8=2, Q9=9, Q10=7 all match key; matrix dims, 4 KB row/col, 1,000 partitions, both versions captured. |

## 3. Cross-page findings

1. **Critical error rate: 2 hard errors / 27 pages (7.4%)**, both *silent* (schema-valid): one code/equation transcription error (BDA p19), one figure-interpretation + definition-fabrication cluster (CMM_1992 p3). Neither would be caught by structural validation; both were caught by independent source comparison.
2. **Error locus is predictable:** the failures sit exactly where deterministic checks are weakest — dense scanned prose (CMM_1992, zero native text) and verbatim code/equation transcription (BDA p19, *despite* a 957-char native text layer that a deterministic diff would have flagged).
3. **Silent visual-meaning omission** (CMM_L7 p8) is a distinct class: objects described, pedagogical interpretation dropped. Would degrade downstream note authoring without any validation signal.
4. Mathematics is a strength: every derivation and numeric answer on all 27 pages is correct except the single BDA stride token.
5. Original-task fidelity is strong: numbering, subparts, marks, givens and supplied solutions preserved on all 7 exercise pages; one honest truncation flag (CN_MIDSEM Q5b); one inference leak into `equations[]` (CN_MIDSEM).
6. Provenance: model page/PDF claims remain untrustworthy (wrong or `"..."` on 6+ pages) — manifest injection stays mandatory.
7. Verification-cost observation: 16/21 held-out pages were graded from the pre-inference ledger + deterministic checks rather than fresh visual inspection; the 5 auditor-viewed pages were the flagged/high-risk ones. Residual risk that further visual review would regrade additional pages cannot be excluded but the ledger itself was source-inspected.

## 4. Resolved benchmark inconsistencies

1. **Cloud T1 token conflict — RESOLVED.** `benchmark/new_pipeline_outputs/usage_ledger.json` contains **two** T1 entries with identical inputs (27,664 prompt): 21:48:24 → 4,096 out / 31,760 tok / 83.0 s (HTTP ok, but cache entry `a3a77c86…` has `text: ""` — truncated/empty analysis, i.e. the failed config), and 22:07:44 → 1,905 out / 29,569 tok / 37.8 s (the successful T1). The report's numbers are correct; the ledger's `ok:true` on attempt 1 reflects HTTP success, not analysis success. Both records preserved. (The earlier report's "6 attempts / 98,592 tokens" accounting remains consistent.)
2. **Unclassified 28th checklist entry — UNRESOLVED, evidence missing.** The six-page quality matrix (`quality_matrix.csv`) and its generator (`evaluate_quality.py`) were never preserved; the detailed report records "28 checks/model, gemma 27 PASS / 0 FAIL" without enumerating entry 28. It cannot be identified from surviving artifacts. Mitigation: this audit independently re-verifies all educationally significant six-page items (ridge math, figure axes/curves, quiz subparts/givens/answers, BDP), so no known check is now unverified — but the original entry's identity stays unknown. Do not fabricate it.

## 5. Held-out source PDF sha256 (recorded here; not present in the held-out manifest)

| PDF | sha256 (first 16) | Bytes |
|---|---|---|
| BDA_L5.pdf | 5af77a530f3efc3b | 1,549,729 |
| BDA_QUIZ1.pdf | 33a62aa529c25b0c | 305,916 |
| CMM_L7.pdf | 3361d1c12d07db4f | 6,710,304 |
| CMM_goodalemilner_1992.pdf | cc03a3a72e7c5203 | 1,518,630 |
| CN_L11-RDT-bit error.pdf | f53955a675caef96 | 2,833,318 |
| CN_L12- RDT-loss, GBN.pdf | d6fd60f7c1aa03b8 | 1,441,335 |
| CN_MIDSEM.pdf | 993ee4979d4b0f11 | 210,044 |
| CN_SEC_A__QUIZ_1_SOLUTION.pdf | 819f2aaf02e3b901 | 227,434 |
| EML_Lectures5-7.pdf | 3786831e905dfb39 | 1,653,731 |
| EML_Lectures8-9.pdf | 0efc572709389ce1 | 2,127,832 |
| EVS_L2.pdf | ed6d2fc0892f2f1c | 10,563,820 |

## 6. H0 verdict

**Conditional PASS.** Gemma 4 12B Q4_K_M single-page is sufficiently source-faithful to proceed to H1 as the **provisional local visual-inventory worker only**, subject to these binding conditions (carried into `UPGRADE_PLAN.md`):

1. Manifest-injected source identity (already policy) — never model-claimed provenance.
2. Deterministic equation/code cross-check against the native text layer wherever one exists (would have caught the BDA p19 error); mismatches block auto-accept.
3. Image-only dense-prose pages (journal-style scans) are an **escalation class**: require cloud visual arbitration or original-crop review for that page type.
4. Figure interpretations are treated as proposals, not verified facts, until H2's source-first assessment.
5. Gemma is NOT the production default; H1 (authoring parity) and H2 (source-first assessment) remain unrun gates.

**Not declared complete without caveat:** 16/21 held-out pages rest on the pre-inference ledger plus deterministic checks rather than fresh auditor viewing; residual regrade risk on those pages is acknowledged.

## 7. Primary-orchestrator review (20 October 2026)

**Accepted evidence, qualified milestone; the page grades above remain the original auditor's classifications.** `backfill/review_h0.py` independently checks all six tuning request identities/PDF hashes, all 21 held-out input-render hashes, ordered held-out manifest assignments, source PDF availability, and both T1 cache contents. It reads the live sources without writing them. A full-hash machine-readable result is retained at `~/.local/state/secondbrain-development/h0-review.json`.

The reviewer directly viewed EML p21, CMM_1992 p3 and CMM_L7 p8, inspected the corresponding complete cached outputs, and checked BDA p19 against native source text. The stride error, reversed visual-stream labels, unsupported definition and dense-scan omissions are confirmed. The homunculus page shows the distorted sculpture but does not itself state the cortical interpretation: that interpretation is a source-context teaching requirement, not missing verbatim slide prose. Authors must distinguish retrieved explanation from observed artwork.

Corrections and limits:

- The raw 21-page Gemma `wall_s` values sum to **258.6 s**, mean **12.314 s/page**. This is recorded per-request wall time, not independently measured whole-process elapsed time. Preserve the earlier ~11.7 s/page as reported, not reconciled throughput.
- The CUDA output also does **not** reproduce every code statement: `__syncthreads()` and the explicit K=30 example are not fully transcribed. The original “all other items correct” phrase overstates completeness. The critical stride finding remains valid.
- T1 conflict is resolved by the two distinct cache keys. This does not establish billing or coding-plan entitlement for the ingestion endpoint.
- The missing 28th historical checklist item remains unknown. The later architecture-decision report is useful evidence but contains incorrect extrapolations: 29,569 / 6 × 800 is about **3.94 million**, not 396k tokens; its “48 accepted pages (27 tuning + 21 held-out)” is not the 6+21 Gemma set reviewed here. These statements are rejected as planning inputs; original artifacts are preserved.
- The existing report has per-page grades and narrative findings, while the held-out CSV uses keyword checks that can accept reversed relationships. A complete, auditable **per-item** PASS/PARTIAL/FAIL/NOT CHECKED matrix with evidence locations and explicit unverified items is still required before claiming the full requested H0 review accepted. No new pipeline inference is needed to produce it.

**Next safe operation:** supplement the offline item matrix and review source-context gaps; only then proceed to the bounded H1 pilot. Gemma remains a conditional research candidate, never an approved production default.

## 8. Direct six-page primary review (20 October 2026)

The primary orchestrator directly viewed all six tuning renders, read all six complete normalized cached outputs, and checked the source PDF/render hashes against the previously verified manifest record. This review found additional defects missed by the original page-level PASS summary. That summary remains historical auditor output; it is not the primary reviewer's acceptance grade.

- **Quiz page 2, Q3(a): corrupted link bandwidth.** The source explicitly gives **R–D = 100 Mbps, 1 msec**. Cached `/normalized/pages/0/original_tasks/0/subparts/0/givens` and `/normalized/pages/0/observed_vs_inferred/observed/1` both say **10 Mbps**. The printed 10 Mbps throughput answer still happens to match because S–R is the bottleneck. A correct answer does not validate corrupted givens.
- **Quiz page 2, Q3(a): corrupted unit.** Source **1Kb (1000 bits)** becomes **1kB (1000 bits)** in the same givens field. The retained numerical bit count does not excuse changing bits to bytes in the unit label.
- **Quiz page 1: incomplete original questions.** Q1's exact additional-communication-features claim and no-marks-without-correct-justification constraint are omitted from the task record. Q4 retains scenarios and solutions but drops the Requirement column's four entries, including fair performance across connections and channel efficiency.
- **CMM page 11: source/context boundary.** The graph contains labels and curves, but no printed cross-bridge/titin/connective-tissue definitions. Those appear in `definitions[]` without an explicit inferred designation. Useful physiological explanations need separate source/context attribution.

Targeted inspection of the already successful cloud T1 cache (`benchmark/new_pipeline_outputs/cache/31c61ecce561ac9b363e3bbd2ab83c49.json`) confirms it preserves **R–D=100Mbps** and **1Kb (1000 bit)** for Q3(a). This is a specific comparison against original evidence, not acceptance of the full cloud baseline. H1 must assess original givens and units, not only whether the final numeric answer agrees.

The newly created item matrix is a supplement, not a reconstruction of the missing historical 28th checklist entry. H0 stays open until its complete source-derived item evidence and remaining held-out pages are reviewed. No new pipeline inference or vault writes were used. Full targeted primary observations and hashes are retained locally in `~/.local/state/secondbrain-development/h0-tuning-primary-review.json`.

**Six-page supplement accepted after primary repair:** `docs/H0_TUNING_ITEM_AUDIT.json` records 75 source checks: **56 PASS / 11 PARTIAL / 8 FAIL / 0 NOT CHECKED**. Seven failed checks concern original question/given content; one is the cosmetic THE END footer. These are check counts, not page grades or an accuracy estimate. The original worker's 52-row artifact was preserved and rejected as complete because Q1/Q4 omissions were incorrectly PASS and options/table cells were grouped. The primary reviewer split those items and corrected the grades. All six PDF/render/cache identities, JSON pointers, unique item IDs and computed counters were verified. The remaining 21 held-out pages still need their per-item supplement; full H0 is not accepted yet.

## 9. First held-out chunk: direct source review (20 October 2026)

The primary reviewer directly viewed CN_L11 p6/p8/p10, CN_L12 p8 and EML_Lectures5-7 p18/p25/p26, read each complete cached page object, and rechecked PDF/render hashes against the trusted review record. The model's claimed page identifiers were ignored.

Corrections to the original summary above:

- **CN_L11 p10:** the full cached `/gemma/pages/2/page/observed_vs_inferred/observed/6` explicitly says the sender retransmits on receipt of NAK. The earlier missing-trigger claim is unsupported when that field is included.
- **CN_L12 p8:** `/gemma/pages/3/page/observed_vs_inferred/observed` contains the rdt3.0 title, increased sequence-number range and sender/receiver buffering statements. These are explicit source statements, not merely bare concepts. Their earlier omission-based PARTIAL grade needs correction.
- **EML p26:** the source has three reference URLs (two dsregress references and one poregress reference), all preserved in the full cached observed array. The source uses unnumbered bullets; the output's task numbering `1` is invented.

Additional content requiring item-level qualification: CN_L11 p6's figure prose assigns `rdt_rcv()` to the receiver implementation as caller, while the source depicts an incoming channel-to-RDT callback and the cached definition elsewhere correctly gives the packet-arrival trigger. Its explicit bidirectional-communication caption is also not reproduced. EML p18's noise/random-fluctuation explanation is incomplete despite correct recorded equations. EML p25 preserves all eleven Stata command names and three method labels, but flattens the command list without explicit method-to-command membership. Presence of all names does not independently verify those relationships.

These observations are source-fidelity review, not a proof of the lecture's mathematical conventions or production acceptance. Per-item artifact acceptance and counts are recorded after final worker review.

**First seven held-out pages accepted after primary repair:** `docs/H0_HELDOUT_ITEMS_01.json` contains **81 checks: 72 PASS / 7 PARTIAL / 2 FAIL / 0 NOT CHECKED**. The failed checks concern the omitted bidirectional caption and invented quiz numbering. The initial 59-row worker delivery is retained locally and rejected as complete: its NAK pointer resolved to the wrong statement, render-match flags contradicted actual matching hashes, and several independent checks were grouped. The primary corrected those fields, split FSM events/actions, equations, commands, method memberships and URLs, and qualified observation/inference boundaries. All seven PDF/render/cache identities, 79 non-null pointers, unique IDs and counts passed offline consistency checks; the corrected NAK trigger and all three individual URL values were also checked semantically against their pointers. All source rows were independently reviewed against the seven directly viewed renders and complete cached page objects. This accepts **13/27 pages across the two supplements**; the remaining **14 held-out pages** still require their item-level review before full H0 acceptance.

## 10. Second held-out chunk: direct source review (20 October 2026)

The primary reviewer directly viewed EML_Lectures8-9 p2/p17 and CMM_L7 p5/p8/p17/p24, read all six complete cached page objects and verified the original PDF/render identities. A higher-resolution render of the original CMM p17 motor-map region was also inspected; it contains 22 individually readable body/function labels plus distinct motor/sensory-cortex labels.

- The adaptive-LASSO source formula, positive exponent, OLS `p < N` context and `p > N` limitation are preserved. The additional model inference about uniqueness/consistency is not independently established by the printed dimensional condition alone.
- The sparse asymptotic-outline page's title and three focus areas are preserved without invented extra observed topics.
- The reflex arc preserves the three-neuron sequence and the brain-arrow label, but the separate brain branch is not explicitly connected in the cached relationship prose.
- **Homunculus correction:** its complete Amazon caption URL is present in cached `observed[2]`; the earlier URL-omission claim is false. Large hands are described, but the prominent lips/tongue and other distortions are reduced to generic “exaggerated features.” Cortical-representation meaning remains a contextual teaching requirement, not missing verbatim slide prose.
- The motor-map inventory uses generic face/arm/hand/trunk/leg/foot terms in place of many individually printed labels; the sensory-cortex label and figure-credit URL are absent. Preserve those losses separately from the correctly recorded slide bullets and red motor-cortex highlight.
- **SMA correction:** the complete paper title and all four authors are present in cached `observed[0..1]`; the earlier attribution-omission claim is false. Both conditions and the shared SMA region are recorded, but the additional stippled region in the performance panel is not explicitly contrasted. Identifying that region as motor cortex uses anatomical context; the panel does not print that name.

These are independent observations against source evidence. Final per-item counts and acceptance follow the completed worker review; the original auditor's grades remain historical rather than primary acceptance.

**Six-page chunk accepted after primary repair:** `docs/H0_HELDOUT_ITEMS_02.json` records **78 checks: 46 PASS / 9 PARTIAL / 21 FAIL / 2 NOT CHECKED**. Nineteen failed checks are specific motor-map labels absent from the whole cache; the other two are its sensory-cortex label and credit URL. Face, Hand and Trunk are explicitly preserved and are not counted missing. The two NOT CHECKED entries are contextual verification work (homunculus meaning and the stronger inferred OLS necessity claim), not unread source regions; they remain pending for H1/H2 educational review. Primary repairs also qualified the separate brain branch, split weight/visual features and map labels, and corrected the OLS-role pointer. All six source identities, 57 non-null pointers and counts passed consistency checks; targeted semantic searches confirmed URL/author preservation and the missing labels. The original 49-row delivery is retained locally and rejected as complete before repair. Scope: accepted source audit evidence now covers **19/27 pages**, with held-out indices 13–20 still pending. These check counts are not a page-level accuracy estimate.

## 11. High-risk paper and CUDA pair: direct source review (20 October 2026)

The primary reviewer directly viewed both original page renders, read their complete cached outputs, inspected three enlarged regions of the original scanned paper and read the complete native CUDA text. Full source/render/cache hashes were checked against the trusted physical-page manifest. No new pipeline inference or source writes were used.

- **Paper clinical evidence:** generic mentions of parietal damage do not preserve the contrasting occipitotemporal visual-agnosia and posterior-parietal optic-ataxia findings, the Balint patient’s block-size/grip-aperture and adjustment observations, or the stylus-maze versus locomotor-maze and preserved-memory results. These independently meaningful source statements require separate audit rows.
- **Paper figure:** dorsal→posterior parietal PG and ventral→inferotemporal TE destinations are visible. The cache reverses the functional what/where assignments. The caption explicitly discusses crosstalk and a possible third rostral-STS branch; generic overlap is incomplete. Specific labels must be checked individually; capitalization differences such as MSTp/MSTP are not equivalent to substituting PGn for PGa.
- **Definitions:** the paper does not print dictionary definitions. Prehension as grasping is compatible derived explanation; defining apprehension as reaching/grasping collapses the section’s contrast without source support. Do not invent a replacement source quote.
- **CUDA:** `A[row*M + aCol]` corrupts the printed `A[row*K + aCol]`. The full snippet also contains declarations, indexing, the K loop, tile-load indices, both guarded zero loads and `__syncthreads()` before the compute placeholder. A generic code/reuse description does not preserve those statements or the all-threads loading condition. The source is a partial kernel snippet, not a complete kernel to be filled in by the auditor.
- **Numeric example correction:** cached figure objects explicitly preserve `t=0, k=0..15` and `t=16, k=16..29 + padded zeros`. The explicit K=30 parameter is missing; the entire example is not missing.
- **Page identity correction:** model values 21 and 7 correspond to the actual printed footers. They still cannot replace trusted physical identities 3 and 19.

**Pair accepted as reviewed audit evidence after primary repair:** `docs/H0_HELDOUT_ITEMS_03.json` records **104 checks: 37 PASS / 16 PARTIAL / 50 FAIL / 1 NOT CHECKED**. The original 35-row delivery was preserved and rejected as complete. The primary split clinical findings, 24 diagram node labels and CUDA statements; corrected MSTp/MSTP, definition-format and tentative-conclusion claims; and resolved 57 pointers with fresh byte-hash checks. Thirty-one targeted semantic checks passed. The remaining NOT CHECKED row concerns individual small projection arrows and tiny m/d annotations beyond the reviewed caption pathways, and remains explicit H0 follow-up. Check counts reflect this granularity, not an accuracy percentage. Audit coverage is now 21/27 pages; indices 15–20 remain. Full H0 and a pilot decision remain open.

## 12. Final six held-out source pages: primary review (20 October 2026)

The primary directly viewed all six original renders, read the full cached page objects and native PDF text, and rechecked actual source/render/cache hashes. Scope: CN_SEC_A__QUIZ_1_SOLUTION p3/p4, EVS_L2 p13/p21, CN_MIDSEM p2 and BDA_QUIZ1 p2 (trusted held-out indices 15–20).

- The transmission-delay conversions and 800 ms result are preserved. Q3’s HTML-plus-four-images, non-persistent HTTP, DNS/transmission exclusions and N=5 are recorded. On the next page, all five RTT table rows, both numeric columns and totals are retained with correct associations. Q4’s three embedded objects and additional-RTT request occur only in a model inference, rather than the original-task givens; its proposed 3-RTT answer is not printed on that source page.
- The forest slide’s five figures and category bindings are preserved. Its Reserved Forests unit is truncated to “sq.” in the source, so completing it to sq. km is contextual normalization, not a verbatim unit. The park slide’s values and Hallon/Banjar pairing are retained; the final 11 km² mangrove claim is recorded with its ambiguous association. This is fidelity to the supplied page, not verification of current geographic facts.
- CN_MIDSEM preserves the three ordered DNS solution paths and the page’s principal numeric givens. Q3’s explicit at-least-TWO/justification instruction is missing. Q4’s correct parent mark total is repeated as subpart (a)’s marks; that is not faithful subpart marking. Q5’s individual one-mark prerequisite annotations and explicit step-1 dependency require separate checks. Its standalone cached loading-time equation is not printed on the page and must not become source evidence. Q5(b) genuinely continues off the page.
- BDA preserves each printed Q6–Q10 exponent (13, 11, 2, 9, 7), the MB/KB distinction, designs, matrix dimensions, 4 KB row/column sizes, shuffle-only exclusions, 1,000 partitions, 50 million keys and 100×100 blocking. These independent givens, answers and their associations require individual rows.

**Final six-page supplement accepted after primary repair:** `docs/H0_HELDOUT_ITEMS_04.json` records **156 checks: 137 PASS / 12 PARTIAL / 7 FAIL / 0 NOT CHECKED**. The original 75-row delivery was preserved and rejected as complete because it overgraded Q3 constraints and Q4 givens, quoted the truncated forest unit as complete, missed subpart mark duplication, and grouped independent items. Primary repairs split table cells, source conditions/facts and original-task content. The seven failures are two dropped RTT-scope qualifications, Q3’s TWO requirement, Q4’s response-format guide, two individual prerequisite mark annotations and the unprinted timing formula. All six source identities, 150 pointers and counters passed consistency verification; 18 targeted semantic checks passed. These counts depend on granularity and are not accuracy rates. Audit coverage is now **27/27 pages**, with source failures explicit; the fine graph-detail row from chunk03 and full H0/pilot review remain open. No new pipeline inference or vault writes were used.

## 13. Fine wiring disposition (20 October 2026)

`docs/H0_PAPER_WIRING_AUDIT.json` refines the coarse NOT CHECKED scope in immutable chunk03 row `cc03a3a72e7c-p3-63`. The primary inspected the original figure/caption and three additional zooms derived from the already verified image. Zooming adds no source information. The original 23-row worker delivery was preserved and rejected as complete: it overclaimed PO/VIP direction, treated the dotted V3A→PO path as solid, misassigned a V4/TE line to TF, and overstated stacked-node/fan endpoints.

The repaired supplement has **29 checks: 22 FAIL / 7 NOT CHECKED**. Nineteen confidently traced directed edges and three tiny printed annotations are absent from the cached fine-wiring description. Seven scopes remain unverified: unprinted m/d meanings, remaining dotted families, DP origin, upper-network origins into PO, MT/MTp-to-MSTp assignment, detailed STS-fan pairing and TEO upward paths. These are explicit source/context limits, not invented adjacency. Original-image access and unfinished status remain mandatory. The supplement does not rewrite accepted chunk03 or assert a complete network reconstruction; caption-level checks are not counted again.

Actual PDF/render/cache/crop/zoom hashes, scope linkage, IDs/counters and complete cached leaf-string searches passed. The five accepted base matrices remain byte-identical.

## 14. H0 decision and H1 entry conditions (20 October 2026)

**H0 is complete as an independent audit with documented exceptions. Conditional GO for bounded H1 research; no approval for an unrestricted local-first route or production adoption.** Every physical page in the six tuning plus 21 held-out set has been directly reviewed against its complete cached output. The five base matrices contain **494 checks: 348 PASS / 55 PARTIAL / 88 FAIL / 3 NOT CHECKED**, with 408 resolved pointers and 48 freshly hashed evidence files. The separate wiring supplement above refines one broad unfinished scope; do not add its overlapping checks to create an accuracy percentage. The other two base NOT CHECKED rows concern unprinted homunculus teaching context and a stronger OLS inference, both carried into H1/H2.

Critical defects include changed original quiz givens/units, a CUDA row-stride error, reversed visual-stream roles, dense clinical omissions and missing original-question constraints. Thus structural acceptance cannot authorize notes or auto-certify a local inventory. The result remains useful as a research inventory only under the established source-first policy:

1. Trusted client manifests assign PDF revision, physical page and render identity. Model page labels remain debug data.
2. Compare native-source equations, code, numerals, units, question givens/subparts/marks and solution status deterministically where possible. A mismatch blocks acceptance or triggers source review; no claim is made that these checks detect every semantic omission.
3. Dense scans, complex labelled diagrams, source ambiguity, unmatched question structure and unverified visual relationships require original-image/crop review or capable cloud escalation under a reserved cap. Unreadable details remain unfinished; do not guess or silently use text-only fallback.
4. Authors must keep source observations, supplied solutions and generated explanations/practice distinct. Supply original images for the known high-risk material. Any corrected local inventory is a separately attributed repair; never overwrite raw caches or claim parity for the uncorrected output.
5. H1 must compare a small matched scope against existing cloud-baseline artifacts, assess teaching depth and exact source fidelity, and record all escalations/repairs and actual cloud attempts/tokens. The first next operation is offline provider/client, entitlement and budget preflight; no ingestion starts without a valid reservation, caching and bounded retry policy. User authorization covers reasonable bounded ingestion, not assumed coding-plan API entitlement or measured V1 cost parity.
6. H2 still independently compares finished notes/problems against original full pages, including content missed by inventories. All Phase 0–6 and manual promotion gates remain binding.

The historical 28th checklist entry cannot be reconstructed from available evidence; it is recorded as unavailable rather than fabricated. T1’s apparent usage conflict resolves to two separate cached attempts: 31,760 tokens / 83 s produced empty text, while 29,569 tokens / 37.8 s produced 6,330 characters. Those are cached reported usage, not independent billing or endpoint-entitlement proof. Held-out recorded page times sum to 258.6 s, mean 12.314 s; the older 11.7 s report is not silently substituted. Qwen remains stopped. No new pipeline inference was used for H0.

This decision completes the research audit, not remediation of every cached defect or educational verification of every unknown. It preserves the existing architecture and advances only to bounded H1 preparation.
