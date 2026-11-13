# Phase 3 authoring commission - the 121 concept targets

The user's decision (docs/PROMOTION_APPROVAL.json, `promotion_decision`) is
that the 121 staged records are the Phase 2 deliverable - the source index
and the analysis cache - and **not** Phase 3 authored notes.  They stay in
the stage as the authoritative, read-only source index outside `01-Notes`.
They are replaced, as promotion candidates, by **prose notes** authored from
them.

## The contract (UPGRADE_PLAN.md section 6, the canonical Author contract)

Each note is composed from the analysis record of its own page(s) and must
carry, in this order:

1. **One central question** - the single question the note answers.
2. **An intuitive explanation** - plain prose that teaches, not a dump.
3. **Definitions and symbols at the point of need** - introduced where they
   are used, never as a glossary appendix.
4. **Mechanism, assumptions and derivation** - how the thing works, what it
   assumes, and how the result follows.
5. **Original figures with their axes and labels** - described from the
   render, with the axes, the curves and every label the figure carries.
6. **A worked example** - one concrete instance with the numbers or steps.
7. **The one provenance vocabulary** - the same words the vault already
   uses for sources, figures and symbols.
8. **Source-item destinations with a reason** - where each source item
   ended up (note, figure, example) and why.
9. **Source links** - the document and the page the note was built from.

## The rules

- **No note for a blank, title-page or decorative-only page.**  Their
  destination stays recorded in the page decisions (`page-decisions.json`).
- **Curated legacy metadata survives an overlap.**  When a re-authored
  topic overlaps an existing legacy note, that note's curated tags, aliases,
  dates and provenance keys are preserved, not dropped.
- **One topic, one note.**  The 28 merged topic notes stay merged: the
  per-page analysis records of one topic feed one note, with each page
  block attributed.
- **Source-first assessment is the arbiter.**  Every authored note is
  assessed against the independent expectation set
  (`docs/PHASE1_SLICE_EXPECTATIONS.json` plus the per-page expectations
  written from the original renders), and a note that is not supported is
  repaired before it becomes a candidate.
- **Nothing is published.**  The authored notes are staged as proposals; the
  new promotion-ready diff goes to the user for a **separate** approval.

## The pipeline

1. Author the prose note for each of the 121 concept targets from its
   analysis record (the merged topic notes take the union of their pages).
2. Stage each authored note as a protected proposal (the accepted staging
   primitive; the analysis records stay untouched as the source index).
3. Assess every authored note source-first against the expectation set and
   repair what fails.
4. Re-run `promotion_preview.py` and `audit_promotion_set.py`: the preview
   must show one proposal per target path with **0 competing paths**, and
   the audit must report **0 problems** (a target that exists without a
   live-staged copy is a problem).
5. Present the new promotion-ready diff, journal plan and rollback plan for
   a separate, explicit approval.  Publish nothing before that approval.

## Where it stands

- The analysis records: staged, authoritative, read-only (`121` records).
- The study maps: **published** (7).
- The practice files: **published** (7).
- The legacy maps for lectures 2-8: **retired**, with verified backups.
- The concept notes: **not authored yet** - this commission is the work.

## First batch (measured)

`author_prose_notes.py` implements the contract: it builds the prompt from the
analysis record, calls the native Gemini endpoint with the free keys (loaded
through the client's own reader, never printed) and stages the prose note as a
protected proposal in the isolated course area.  The first batch authored 3
notes (193, 323 and 472 words) with 0 failures; the run is resumable through
`prose-authored.json`, so the next session continues with `--limit N`.

