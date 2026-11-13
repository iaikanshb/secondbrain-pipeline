# Teaching Policy V2 — decision record

**Date:** 26 October 2026 · **Status:** adopted (this commit) · **Applies to:** the
prose authoring lane (`author_prose_notes.py`) and its assessment gate
(`slice_assess.py`)

## User authorization

2026-10-25 (pi session, op `full-vault-teaching-v2`): *"generate a fresh new
vault with all the course content with the new teaching policy. i want the
fully automated run to finish with a clean vault built from V2 that i can
actually reliably study from"* — with the GLM-5.3 primary orchestrating
GLM-5.3-flash workers. The fresh vault is `~/Documents/second-brain-v2`; the
old vault is read-only.

## The problem (user's verdict)

Published notes were "observations and paraphrasing about what slide says
what": figure sections were exhaustive label inventories, worked examples
re-narrated the figure, mechanisms were never stated. Root cause was the
authoring contract (PROSE_PROMPT: "use only what the analysis records";
ASSESS_PROMPT graded every claim against the page image only), not the model.

## Policy

1. **Page analysis stays faithful** (`slice_author` contract unchanged —
   the page is the truth about the page).
2. **Depth is added at prose authoring only.** Explanation must answer
   *why* — mechanism, assumptions, how the result follows (150–320 words).
   Figures: what the figure **demonstrates** and **how to read it** (what a
   shape/slope/intersection means), ending with ONE compact caption line;
   the label inventory is dead. Worked example: the page's own example when
   present, else a small **"(constructed)"** example exercising the mechanism.
3. **Textbook grounding:** when the course has an indexed book
   (`textbook_index.has_book_for`), `author_one()` retrieves top passages
   (`textbook_index.search`, top_k=3) and appends a TEXTBOOK PASSAGES block
   to the prompt; notes attribute those sentences inline ("(CMM_Book.pdf
   p.212)") and the Sources section lists every passage with its page.
   No book/no hits → teach as deeply as the analysis allows, derived claims
   marked **"(inferred)"**.
4. **Assessment exemption, strictly bounded** (ASSESS_PROMPT rule 7):
   textbook-attributed claims (pattern `(<Book>.pdf p.N)`) are not judged
   against the page image and cannot fail the page verdict — judged only for
   real indexed-book attribution; "(constructed)" examples are judged for
   internal correctness only. Every other claim stays exactly as strict as
   before.
5. **Course identity is data** — payload → area `course-manifest.json` →
   loud `ValueError` (no CMM default). `whole_course.py` reads
   `docs/COURSES_V2.json` (CMM 9 decks, BDA 7, CN 14, EML 7, EVS 4 —
   textbooks/readings/practice per the op doc; correcting the interim
   evidence note's "CMM 10" miscount) with loud validation and
   `SECONDBRAIN_V2_RESOURCES` env override; deck existence is validated at
   build time.

The `{analysis}` placeholder contract is unchanged, so
`repair_prose_notes.py` keeps working unmodified.

## Evidence

- Worker `d7683996ffefd6a1` (w6:pG, zai glm-5.3-flash) implemented the
  change; prompt `prompts/teaching-policy-v2.md` (sha `78cde8ea…`); review
  `teaching-v2-review-d768.json` (sha `f75b8eae…`): diff scope exactly the
  four modules + tests + catalog, no model calls, no commit by worker.
- Independent verification: `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m
  unittest test_teaching_policy_v2 test_assess_prose_notes
  test_publish_approved_prose test_moc_course_staging
  test_moc_course_staging_independent` → **77/77 OK**.
- pi-lens advisories on the touched files (path-traversal/optional, 17+2)
  match the repo's long-standing trusted-path flat-script style; accepted
  as-is for this milestone.

## What this enables

The fresh whole-vault build (op `full-vault-teaching-v2` section 3):
textbooks indexed retrieval-only, every course authored → staged → assessed
→ repaired → published under this policy, SUPPORTED + contract + 0-dangling
gates per course, per-course commits, final readiness report with 2–3
old-vs-new CMM note diffs.
