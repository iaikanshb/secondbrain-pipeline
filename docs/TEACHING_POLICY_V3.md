# Teaching Policy V3 — theory-first concept notes

Supersedes the per-slide note format of TEACHING_POLICY_V2.md (kept as
history).  The unit of teaching is the CONCEPT from the course's theory
spine, not the slide page; slides are evidence.

## The spine

`build_spine.py` clusters every cached per-page analysis record into
25-45 (adaptive) examinable concepts (`syllabus-manifest.json`, schema
`secondbrain-syllabus/1`).  Units follow the subject's conceptual
structure — a unit may gather lecture pages AND the tutorial pages that
drill the same idea; continuation micro-slides merge into the unit they
serve.  `coverage_audit.py` fails the build unless every non-blank
taught page is assigned exactly once.

## The note (author_concepts.py)

Assembled: deterministic frontmatter (course, sources, concept_id,
prerequisites), a Coverage Seal (which pages feed the note), the model
body, and a deterministic Sources list.  Page references stay plain text
(`Deck.pdf p.N`) at staging; after publish `link_enrichment` converts
the Sources lines into `[[Deck.pdf#page=N]]` links.  (Page-image embeds
attach only under a `## Figures` heading, which concept notes do not
carry -- the seal itself remains readable text.)

Model body shape (progressive disclosure for focused study):

- `> [!abstract]` — 2-3 sentences: what and why it matters.
- `> [!question]-` — one recall question (collapsed), answer inside.
- `## Core mechanism` — dense theory; sections after it only where the
  content supports them.  No word-count ritual, no per-slide breakdown.
- `> [!danger]` — exam traps the material supports (never invented).
- `> [!example]-` — worked drill (collapsed): a real tutorial/quiz
  problem when the evidence carries one, else `(constructed)`.

Fidelity rules carry over unchanged: claims beyond the pages/textbook
are `(inferred)`; textbook passages cited inline with page; nothing
invented.  Repair is capped (2 rounds) and re-authors the whole note.

## Verification (unchanged machinery, many-to-one)

USER DECISION 2026-11-06: in the concept lane, an omission is MATERIAL
only when conceptual (a mechanism, definition, relationship, assumption
or result the page teaches).  Literal transcription of bullets, labels,
section headers and diagram question text is not required -- a concept
note covering many pages is not a slide transcript.  Contradictions and
unsupported claims still fail the page outright.

Every taught page is still judged per-page against its own image
(`assess_prose_notes`/`slice_assess`): the concept note carrying a page
is dispatched once per assigned page, and the course publishes only
when every taught page is SUPPORTED.  The contract gate
(`verify_authored_contract`) now checks the minimal spine — abstract
callout, Sources section, >=80 words, a .pdf named, no placeholders,
prose not JSON — instead of the retired six-section template.

## Study flow

`study_plan.py` writes `00-Daily-Study-Plan.md`: concepts in DAG order
(prerequisites first, earliest-page tie-break) as a checklist with time
estimates.  Concept links remain model-judged and double-audited
(`concept_linking`, LINKING_POLICY_V2.md); prerequisite edges from the
spine are structural (authored by the spine call), not string-matched.
