# Teaching Policy V3 — theory-first concept notes & ADHD study system

Supersedes the per-slide note format of `TEACHING_POLICY_V2.md` (kept as
history). The unit of teaching is the **CONCEPT** from the course's theory
spine, not the slide page; slides are evidence. Concept notes (`01-Notes/`)
are full-coverage primary teaching guides (~1,200–1,600 words each), paired
with surrounding active-recall, assessment, and exam-eve layers so no separate
flashcard app is needed.

## The spine

`build_spine.py` clusters every cached per-page analysis record into an
adaptive set of examinable concepts (`syllabus-manifest.json`, schema
`secondbrain-syllabus/1`). Units follow the subject's conceptual structure —
gathering lecture pages and related tutorial/problem slides into the concept
they teach. `coverage_audit.py` fails the build unless every non-blank taught
page is assigned.

## The note (`author_concepts.py` + `backfill/upgrade_vault_ux.py`)

Assembled with deterministic YAML frontmatter (`title`, `type: note`, `course`,
`tags`, `concept_id`, `prerequisites`, `decks`, `created`, `status`, plus
non-destructive review tracking `mastery: 0`, `last_reviewed: null`,
`next_review: null` and honest `status: partial` + `unverified_pages: N`
whenever any source page has not yet passed final image verification).

Model body shape (non-spoiler progressive disclosure for ADHD focus):

- `> [!abstract]` — 2–3 sentences at line 1: core idea and why it matters.
- `> [!info] Connections` — structural prerequisites & follow-ons from the spine.
- `> [!question] Recall check (try to answer before reading)` — visible
  question with ONLY the answer hidden inside nested `> > [!success]- Answer`.
- `## Core mechanism` — dense, self-contained theory with derivations,
  formulas, and textbook grounding; subheadings only where content demands
  them. No per-slide breakdown or word-count filler.
- `> [!danger]` — exam traps supported by the material (never invented).
- `> [!example]` — non-spoiler worked drills (visible Problem statement,
  collapsed `> > [!tip]- Solution`). Real professor exam/quiz/tutorial
  problems (`[EXAM: ...]`, `[QUIZ: ...]`, `[TUTORIAL: ...]`, injected by
  `backfill/ingest_practice.py` with idempotency markers) appear ahead of
  `(constructed)` drills.
- `## Related notes` — verified conceptual links placed cleanly **before**
  `## Sources`.
- `## Sources` — deduplicated clickable `[[Deck.pdf#page=N|Deck p.N]]` links,
  textbook citation, and collapsed `> [!info]- Coverage -- N unique pages`
  seal at the bottom (never cluttering the top of the note).

Fidelity rules carry over unchanged: claims beyond the pages/textbook are
`(inferred)`; textbook passages cited inline with page; nothing invented.
Bare currency `$` outside math is escaped only on odd-`$` lines so MathJax
never breaks while inline `$...$` equations stay untouched.

## Verification (many-to-one, page-image grounded)

USER DECISION 2026-11-06: in the concept lane, an omission is MATERIAL only
when conceptual (a mechanism, definition, relationship, assumption, or result
the page teaches). Literal transcription of bullets, labels, section headers,
and diagram question text is not required. Contradictions and unsupported
claims still fail the page outright.

Every taught page is judged per-page against its own image
(`assess_prose_notes.py` / `slice_assess.py`, routed to
`opencode-go/deepseek-v4.1-flash` `thinking=low` with `gemini-4-hydrogen`
fallback). `verify_authored_contract.py` enforces structural invariants
deterministically.

## Multi-layer ADHD study flow (zero separate flashcard app)

1. **`00-Study-Dashboard.md`** (`backfill/upgrade_vault_ux.py`): unified
   multi-course hub showing verified/partial counts, study hours, and direct
   links to every course's MOC, Study Plan, Cheat Sheet, Mixed Drills, and
   Exam Bank.
2. **`05-MOCs/<COURSE> Course MOC.md`** (`backfill/moc_metadata.py`): Mermaid
   prerequisite DAG + topological reading order (via `study_plan.order_concepts`)
   + accurate deck MOCs.
3. **`05-MOCs/<COURSE> Study Plan.md`** (`backfill/upgrade_vault_ux.py`):
   concepts grouped into focused 25–45 min ADHD sessions in DAG order. Every
   session after Session 1 opens with a **3-min inline Spaced Warmup** (2
   non-spoiler recall questions drawn from recent and older sessions) before
   opening new notes.
4. **`04-Practice/<COURSE> Mixed Drills.md`** (`backfill/upgrade_vault_ux.py`):
   deterministically shuffled interleaved drills across the whole course with
   topic hints stripped so exam-mode problem selection is practiced directly.
5. **`04-Practice/<COURSE> Exam Bank.md`** (`backfill/ingest_practice.py`):
   every real professor question extracted from `exams`, `quizzes`,
   `tutorials`, `tutorial_solutions`, and `assignments` (PDFs + photos) in
   `docs/COURSES_V2.json`, plus rescued inbuilt lecture exercises from cached
   page records — mapped to concept notes with clickable PDF page links and
   collapsed solutions.
6. **`05-MOCs/<COURSE> Cheat Sheet.md`** (`backfill/build_cheat_sheets.py`):
   1-call-per-course exam-eve quick reference (Master Comparison Tables,
   Formula & Threshold Quick-Reference, Top Exam Traps & Decision Rules, and
   validated Concept Quick-Links — deliberately a companion summary, never a
   replacement for `01-Notes/`).
7. **`05-MOCs/Concept Index.md`** (`concept_linking.py --stage v3`): clean
   cross-course and within-course technical themes with analogies banned
   (see `docs/LINKING_POLICY_V2.md`).
