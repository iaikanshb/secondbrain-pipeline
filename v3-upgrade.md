# V3 upgrade — from concept notes to a slide-faithful, exam-aware study guide

**Status:** in progress · **Applies to:** the V3 concept lane
(`build_spine.py`, `author_concepts.py`, `backfill/build_course_concepts.py`,
`coverage_audit.py`, `study_plan.py`, finishing passes) · **Reference output:**
the CN study guide artifact built by hand on 2026-11-16 (all 24 CN decks,
565 slides, audited).

## 0. Where V3 is today

V3 produced the current CN vault (`~/Notes`, moved from
`~/Documents/second-brain-v2` on 2026-11-16). Evidence: every note carries
`concept_id`/`prerequisites`/`decks` frontmatter, the `> [!info] Coverage
-- N pages` seal and the abstract → recall → core mechanism → traps →
drill body that `author_concepts.CONCEPT_PROMPT` specifies. The
Connections callouts come from `connections.py`, figure embeds from
`integrate_figures.py`, and the "N of M pages still being reviewed" banner
from `mark_review.py` / `finish_publish.py`.

The concept lane was briefly deleted by the lean-tree release (`09e8687`)
and re-shipped the same day (`6880638`, corrected `ab143fe`): the working
tree carries it again and the offline suite is green.

### Step 0 — restore (DONE, 2026-11-16)

- Restored at `6880638`/`ab143fe`; `72c5cf0` is an ancestor of HEAD.
- Suite green: 719 tests OK (now 734 with P0-2's audit tests).
- Step -1 blockers, fixed: the shared git object store had lost HEAD's
  tree (`git fetch origin` + `git read-tree HEAD` repaired it); the vault
  moved to `~/Notes`, so `.env` now sets `SECONDBRAIN_VAULT` and
  `SECONDBRAIN_V2_RESOURCES`; this worktree has its own `.venv`.
- Work happens on `experimental` (master is release-only and carries no
  tests; the original "branch from master" instruction was wrong).

### PENDING prerequisite before order-of-work step 2

The CN source files the catalog fix needs do not exist on this machine
yet — obtain from the course portal into `~/Notes/02-Resources`:
`L19_Routing.pptx`, `L22_LinkLayer_Intro.pptx`, `L23_Aloha_CSMA-CD.pptx`,
`L21` (the byte-identical L20 copy), Quiz 2/3 photos. Until they land,
P0-1/P0-2 acceptance tests run on fixtures only (they do).

## 1. What the audit found, and which V3 decision caused it

| Problem in the CN notes | Root cause in V3 |
|---|---|
| L19 Routing (Dijkstra, Bellman-Ford), L22, L23 have no notes | `docs/COURSES_V2.json` CN list stops at L20; the pipeline reads PDFs only and those decks exist only as `.pptx`; nothing compares the catalog with the source folder |
| Tutorials 6/7 got lecture-style MOCs; CN practice files deleted | Tutorials catalogued as `decks`; `polish_cn.py` step 3 deleted practice files |
| Explanations thinner than the slides | `_page_evidence` truncates each page to 1,200 chars and 3 figures × 400 chars; the concept author never sees page images; 25–45 units of "200–600 words" for ~600 pages |
| Slide content silently absent | `CONCEPT_BAR`: only *conceptual* omissions are material; `coverage_audit.py` proves a page is *assigned*, not *taught* |
| Drills unfinished or wrong (e.g. `0.0024` for `0.024`, AIMD drill with no cwnd answer, CIDR drill with no solution) | Drill is free text; contract gate checks only `[!abstract]`, `## Sources`, ≥80 words; no arithmetic is re-computed |
| Notes contradict each other (Reno `ssthresh+3` vs `≈ssthresh`) | Each concept authored in isolation; no course-wide convention or fact check |
| Notes published with unverified pages ("9 of 13 still being reviewed") | `finish_publish.py` / `mark_review.py` publish failing notes; the banner says "everything above is verified" while unverified content sits below it |
| No exam priorities | Practice files only feed drills (`DRILL_MARKERS`); no assessment-to-topic map |
| No slide-by-slide study path | Policy V3: "no per-slide breakdown"; Coverage seal lists pages but the body cannot be followed against the PDF |
| Mechanisms jump between steps | Prompt asks for "dense theory"; no required execution/intermediate-state structure for algorithms and protocols |

## 2. Upgrades

Priorities: **P0** blocks correctness or coverage; **P1** is the study-guide
depth; **P2** is exam intelligence; **P3** is output polish. Each item lists
files and an acceptance test.

### P0-1. Ingest `.pptx` decks faithfully
- New `ingest_pptx.py`: convert with `soffice --headless --convert-to pdf`;
  read slide order and hidden flags from `ppt/presentation.xml`
  (`sldIdLst`, `show="0"`); record a `slide_map` (pptx slide number ↔ PDF
  page) in the course manifest so citations use the **slide number the
  student sees**, and hidden slides are marked, not lost (CN L19 Routing
  slide 26 is hidden, shifting every later PDF page by one).
- `whole_course.build_manifest` accepts `.pptx` entries via this module.
- **Test:** a fixture deck with a hidden slide yields the right mapping and
  every slide id appears exactly once.

### P0-2. Catalog completeness and roles
- **DONE 2026-11-16.** Catalog keys split (`decks`, `tutorials`,
  `tutorial_solutions`, `quizzes`, `exams`, `assignments`, `readings`,
  `textbook`, plus per-course `aliases` and a global `_excluded` map);
  photos (`.jpg/.jpeg/.png`) are allowed only for quizzes/exams.
- New gate `catalog_audit.py` (wired into `whole_course.build_manifest`,
  so both lanes fail loudly): every file in the resources root is
  catalogued, an alias, or excluded with a reason; no double claims;
  byte-identical copies must be declared (SHA-256) or the build fails.
- CN entry fixed as far as the present files allow: Tutorial 6/7 moved
  out of `decks`; practice split into tutorials/quizzes/exams/assignments.
  `L19_Routing`, `L22`, `L23` still WAIT on the source files (see §0).
- **Test:** `tests/test_catalog_audit.py` (15 tests: unclaimed file fails
  by name, excluded-with-reason passes, alias drift fails, double claim
  fails, photo-in-decks rejected, retired `practice` key rejected).

### P0-3. Stop publishing unverified content
- Delete the publish-anyway path in `finish_publish.py` / `mark_review.py`.
  A concept with a non-SUPPORTED page stays staged; the course MOC shows it
  as "not yet published" with the failing pages listed.
- If a partial publish is ever wanted, it must be explicit
  (`--allow-partial`) and the unverified paragraphs must be fenced inside a
  `> [!warning] Unverified` callout — never above them with "everything
  above is verified".
- **Test:** a concept with one REJECTED page is not written to the vault.

### P0-4. Coverage means *taught*, not *assigned* (lands with P1-1)
- Extend `coverage_audit.py` with a second check driven by the lecture
  layer (P1-1): every slide id has a slide card, alone or inside a declared
  run (`"s": "15-25"`), and the card's original-content block is non-empty.
- Re-sequenced from the original P0 wave: the check needs the lecture
  layer to exist, so it ships with P1-1, not before it.
- **Test:** a slide assigned to a concept but missing from the lecture
  layer fails coverage.

### P0-5. Re-compute every number
- New `verify_numbers.py` (no model): extract worked calculations from
  notes (`a = b op c` chains, `min{…}`, `mod`, powers, unit conversions)
  and re-evaluate them in a restricted Python evaluator; mismatches fail
  the contract gate with the line quoted.
- Algorithm drills (Dijkstra tables, DV rounds, cwnd traces, checksum,
  CIDR blocks, RSA) are re-run by small reference implementations
  (`ref_algos/`) and compared cell by cell. The hand-built CN guide used
  exactly this and caught a real bug (∞ copied as `null`, i.e. 0).
- **Test:** the known CN slips (`3·0.008 = 0.0024`) are flagged.

### P0-6. Course convention register
- New stage `conventions.py` (one model call per course, then human-
  reviewable JSON `conventions.json`): every definition that differs
  between slides, tutorials and textbook. CN examples: Reno after 3 dup
  ACKs (`ssthresh+3` on L15 s1 vs `cwnd=ssthresh` in Tutorial 6 Fig. 1);
  GBN ACK meaning (L12 s10 "up to and including n" vs Tutorial 4 "next
  expected"); DevRTT using new vs old EstimatedRTT; the L9 s17 ASCII typo.
- Authoring prompts receive the register; notes must state the convention
  they use and cite the register entry. A consistency pass rejects two
  notes that state the same fact differently.
- **Test:** two concepts stating different Reno rules fail the pass.

### P1-1. Add a slide-anchored **lecture layer** (keep concept notes as the revision layer)
- New `author_lectures.py`: one note per deck, one card per slide (or per
  declared run of build-up slides), in deck order, each card with:
  - **A · Original content** — **laid down by the pipeline from the
    native text layer (pptx XML / PDF text), never model-authored**;
    fidelity of A is checked by exact text diff against the source
    (model-free, catches every omission — stricter than any judge);
  - **B · Explanation** — beginner-first, every term defined at first use;
  - **C · Visual** — a Mermaid sequence/flow diagram or table when the
    slide describes a process (see P3-1);
  - **D · Step-by-step** — numbered execution with intermediate states;
  - **E · Exam relevance** — from the assessment map (P2-1), tagged
    observed / predicted / speculation;
  - **Takeaway** — one or two sentences;
  - **Background** blocks for anything not on the slide, visibly labelled.
- Inputs per call: the **page image** (as V2's `AUTHOR_SOURCE_PROMPT`
  already does), the full native text, neighbouring slides' text, the
  convention register, and the concept the slide belongs to (from the
  spine) so connections are explicit.
- The concept note links each paragraph back to its slide cards; the
  lecture note links forward to the concept note.
- **Test:** every slide id of every deck appears on exactly one card.

### P1-1v. Verify the lecture layer (hybrid, replaces ~565 per-slide judge calls)
- **A:** exact-diff against the native text layer — 0 calls, catches
  every omission (block A must BE the slide's text).
- **B–E + takeaway:** ONE judge call per run against that run's images —
  every claim must be supported by the slide, a cited textbook passage,
  or a conventions entry; contradicted/unsupported claims fail the card.
- Arithmetic inside D is re-computed by `verify_numbers`/`ref_algos`
  (P0-5), not by the judge.
- This keeps the V2 bar's OUTCOME (nothing unsupported ships) where it
  was load-bearing and makes the omission check exact where the V2 bar
  was approximate. Quota valve if the lane runs dry: judge in chunks of
  runs (accepted trade-off, documented in the run record).

### P1-2. Feed the concept author full evidence
- `_page_evidence`: drop the 1,200/400-char truncation; pass page images
  for figure-bearing pages (batched under the token budget), all figure
  observations, and the lecture-layer cards of the concept's slides.
- Keep V3's abstract / recall / traps / drill shape, but raise the length
  guidance to "as long as the mechanism needs" and remove "dense beats
  long" for algorithm concepts.

### P1-3. Required structure for algorithms and protocols
- The spine marks units as `kind: algorithm | protocol | concept |
  calculation`. For `algorithm`/`protocol` units the contract gate
  requires, in order: problem → input → initial state → decision rules →
  step-by-step execution with intermediate states → output → why correct
  → limitations, plus a worked trace table.
- For `calculation` units, every formula is followed by one fully worked
  instance with all intermediate arithmetic.
- **Test:** an algorithm note without an intermediate-state table fails.

### P1-4. Strict omission checking, split by what each layer owes
- Concept notes keep `CONCEPT_BAR` (conceptual omissions only — the
  `concept_bar` flag in `slice_assess` already exists).
- Lecture cards use the hybrid of P1-1v: exact-diff for block A
  (strictest possible), per-run claim judgment for B–E.

### P1-5. Beginner-foundations check
- A model-free glossary pass: collect technical terms (bold/`b.t` spans,
  capitalised acronyms) and require a definition at or before first use in
  course order; missing ones are listed for repair.

### P2-1. Assessment map and evidence-based priorities
- New stage `assessment_map.py`: for each tutorial/quiz/exam question
  (including photos, via the vision model), record lecture + slide range,
  topic, format (numerical, trace, derivation, comparison, explanation),
  and conventions used. Output `assessment-map.json`.
- Priorities are **computed**: HIGH = observed in ≥1 assessment;
  MEDIUM = taught, no assessment evidence; LOWER = descriptive/history.
  Notes and the course MOC show the tag with the evidence line.
- **Test:** CN Quiz 3 Q6 maps to L19 Routing s13–28 and yields HIGH for
  Dijkstra.

### P2-2. Separate learning from practice
- Flag `--no-solved-practice` (default on for courses whose student asks
  for it): drills move out of concept notes into a separate
  `practice/` vault section; tutorial/quiz questions are never solved
  inside learning notes. Constructed examples stay, labelled.
- Replaces `polish_cn.py` step 3 (which deleted practice files).

### P3-1. Visuals that represent the mechanism
- Emit Mermaid `sequenceDiagram` for message exchanges (handshakes, rdt,
  GBN/SR, DNS, DHCP, NAT, authentication) and tables for algorithm
  states; Obsidian renders both natively.
- A visual check: every arrow/state in a generated sequence diagram must
  correspond to a numbered step in block D (string-matched message
  labels), so diagram and text cannot disagree.

### P3-2. Optional HTML companion from the same data
- Write the lecture layer to `course-guide/<course>/data/<deck>.json`
  (schema used by the hand-built CN guide: `items: [{s, t, a, b, c, d, e,
  k, bg}]`) so one build produces both the vault and an interactive guide
  with steppers (Dijkstra, DV, cwnd, checksum, LPM, RSA, delay, ALOHA).

### P3-3. Study plan and maps
- `study_plan.py`: order by spine DAG **within** lecture order, show
  per-lecture slide counts and HIGH topics first in each day.
- MOCs: per-unit map plus dependency map plus coverage matrix
  (lecture · slide range · topics · tutorial refs · quiz refs · status).

## 3. Gates after the upgrade (all must pass to publish)

1. `catalog_audit` — every source file catalogued or excluded.
2. `coverage_audit` — every slide assigned to a concept **and** on a
   lecture-layer card.
3. SUPPORTED — every page, strict bar for lecture cards, conceptual bar
   for concept notes; no partial publish.
4. `verify_numbers` + `ref_algos` — all arithmetic and traces recompute.
5. Convention/consistency pass — no contradictory facts across notes.
6. Contract — per layer: lecture card blocks A–E + takeaway; concept
   abstract/recall/mechanism/traps (+ algorithm structure where `kind`
   requires); no unlabelled beyond-slide claims; no solved assessment
   questions when `--no-solved-practice`.
7. Zero dangling links (unchanged).

## 4. Cost on the free Gemini lane — redesigned after the 10x scare

The original proposal was ~1,100–1,300 calls for CN (~15x V3's ~70).
That number assumed a model judges every slide twice (author + strict
per-slide audit). The redesign changes WHO verifies what, not how much
verification happens:

- Block A is pipeline-written from the native text layer and verified by
  exact diff — 0 calls, strictly stronger than a model judge.
- Arithmetic and algorithm traces re-compute deterministically
  (`verify_numbers`, `ref_algos`) — 0 calls.
- What still needs a model: authoring a card's B–E, judging those B–E
  claims against the run's images, conventions, assessment map,
  re-authored concept notes.

| Stage | CN calls (approx.) | Notes |
|---|---|---|
| P0 wave (catalog, audit, numbers, conventions, no-partial-publish) | ~2 | conventions is 1 call/course |
| Assessment map (P2-1, ~12 files, batched per file) | ~12 | runs FIRST; computes priorities |
| Page analysis for NEW decks (L19/L22/L23 ≈ 135 pp) | ~135 | was missing from the original table |
| Lecture layer authoring (per run) | ~430 | 565 slides → ~430 runs |
| Lecture verification (per run, P1-1v) | ~430 | was ~565 per-slide |
| Concept notes re-authored with full evidence | ~35 | once conventions + cards exist |
| Repairs (capped) | 10–20% of the above | |

**Full course ≈ 1,150 — the redesign does not cut the total; it buys a
stricter omission gate for the same money.** The real levers:

1. **Tiering is the default, not the fallback.** The assessment map
   costs ~12 calls and computes HIGH/MEDIUM/LOWER per slide range.
   Build the lecture layer HIGH decks (and observed slide ranges) first;
   the concept layer already covers every page at revision depth. A
   HIGH-first pass is roughly **550–650 calls**; extend as quota allows.
2. **Quota is time, not money.** This is the free lane with key
   rotation, breaker and ledger; a dry day pauses work (every stage
   resumes from its done file) and wastes nothing.
3. **P0 correctness lands model-free** — numbers re-checked, no
   unverified publishes, conventions pinned — before a single lecture
   card is authored, so the existing vault stops being wrong this week
   regardless of how long the lecture layer takes.

## 5. Order of work

1. ~~Step 0 (restore + green tests)~~ — DONE.
2. ~~P0-2 catalog + audit~~ — DONE (source-file acquisition still pending,
   §0). P0-1 (pptx ingest) next; then rebuild CN coverage — L19 Routing,
   L22, L23 enter the vault once their files arrive.
3. P0-3, P0-5, P0-6 (no partial publish, numbers, conventions).
4. P1-1 + P1-1v + P0-4 (lecture layer, hybrid verification, taught-
   coverage gate), P1-3, P1-2, P1-5. **Update `docs/TEACHING_POLICY_V3.md`**
   when P1-1 lands: the policy currently says the unit of teaching is the
   concept, not the slide page — the lecture layer makes the deck a
   first-class artifact alongside concept notes.
5. P2-1, P2-2 (assessment map first — it feeds the tiering).
6. P3-1, P3-3, then P3-2 if the HTML companion is wanted.
