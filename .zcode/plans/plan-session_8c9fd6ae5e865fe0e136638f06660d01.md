# Theory-First Concept Notes — execution plan (CN first), with delegation split

Same architecture as approved-in-principle: theory spine (~25–45 concept notes/course) → deterministic coverage audit → ADHD progressive-disclosure authoring → reuse the existing per-page vision verification/repair/publish lanes → supersede per-slide notes → study plan. Delegation per the user's direction: subagents get only spec-complete deterministic units; the main agent (me) owns all design, prompts, integration, and the paid run.

## Division of labor

**Me (main agent):**
- Pre-flight: commit pending work (circuit breaker, publish-clobber fix + tests, catalog update) on repo branch v2; clear stale key-cooldown seeds.
- `build_spine.py` + structuring prompt (reads `authored-sections.json` compact projections → `syllabus-manifest.json`; schema frozen from the directive) — quality-critical.
- `author_concepts.py` (callout template: frontmatter, Coverage Seal with slide links/embeds, `[!abstract]`, `[!question]-`, Core Mechanism, `[!danger]`, `[!example]-` drill) + `docs/TEACHING_POLICY_V3.md`.
- `backfill/build_course_concepts.py` driver wiring spine → coverage → author → assess/repair/gates/publish (reused, incl. skip-unchanged) → supersede old notes → study plan.
- The CN Vertex run, gate verification, sample report.

**Worker subagents (GLM-5.3-Flash, reasoning max, ≤2 concurrent, disjoint file ownership):**
- Worker 1: `coverage_audit.py` + reworked `verify_authored_contract.py` (+ tests) — deterministic checkers built to my written specs.
- Worker 2: study-plan generator module (+ test) — DAG-ordered checklist with time estimates.

**Reviewer subagent:** one independent diff review + suite run before the Vertex spend.

## Reuse (unchanged machinery)
`whole_course` page-analysis cache; `assess_prose_notes`/`slice_assess` per-page verification (works on any candidate with page_ids — no new verification code); `repair_prose_notes` (prompt swap only); staged publish + gates; `link_enrichment` (embeds/links); `concept_linking`; `textbook_index`.

## Order
1. Pre-flight commits + seed cleanup (me).
2. Me: spine + authoring + policy doc, with the frozen schema; workers 1+2 in parallel on their units.
3. Me: driver + integration; full offline suites green.
4. Reviewer pass.
5. CN run on Vertex (~$1–3): gates green → supersede ~492 old CN notes → regenerate study plan/MOCs → report samples.
6. Other courses only after user reviews CN samples.