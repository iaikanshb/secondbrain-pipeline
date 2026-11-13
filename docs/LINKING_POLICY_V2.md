# Linking Policy V2 (model-judged concept links)

**Status:** active as of 2026-10-29. Replaces the retired string-matcher
(`link_enrichment.inject_wikilinks`, removed after it linked unrelated
notes through common words — 1,788 links stripped, commit in the vault
repo).

## Why

A link in this vault must mean: *following it helps you understand the
concept better.* String matching cannot know that; similarity scores
pre-decide what the model may see and cap quality at the dumbest
component. So every link decision is made by the model, twice.

## Pipeline (`concept_linking.py`)

1. **map** — one pinned gemini-3.8-flash call per note: 3–6 declared
   concepts (name + gloss) and 0–3 analogy keys from other domains.
2. **canon** — batched model merges of concept names into one
   vocabulary ("size principle" ≡ "recruitment order").
3. **join** — mechanical exact-join over canonical keys → candidate
   sets. No similarity, no thresholds; judgment-free by construction.
4. **judge** — one call per note over its candidates: accept only with
   an exact anchor phrase (3–8 words from the note's own prose), a
   one-sentence reason, placement inline/footer, `same_concept` flag.
   Caps: 5 inline + 2 footer per note.
5. **audit** — an independent batched judge sees only the two note
   summaries + proposed link + reason, and must answer **help** for the
   link to survive. Disagreement drops the link.
6. **inject** — mechanical validation (target exists, anchor found
   case-insensitively outside code/links/headings/tail sections, dedupe,
   idempotent). Footer links carry their reason inline.

## Registry (committed with the vault, `linking/`)

- `concepts.json` — every note's declared keys
- `canon.json` — the canonical vocabulary
- `link-decisions.json` — every decision incl. audit verdicts and
  dropped links with reasons (the audit trail)
- `bridges.json` — cross-course bridge notes
- `runs.jsonl` — per-stage call/cost manifests

## Derived artifacts (deterministic, free)

- `05-MOCs/Concept - *.md` — one page per concept taught by ≥4 notes or
  ≥2 courses, grouped by course
- `05-MOCs/Concept Index.md`
- Bridge notes (cap 20): same concept taught by several courses → a
  short note presenting each course's framing, linking both sides.
  Light contract gate (sections, ≥2 resolvable note links, sources
  named); not page-grounded so they skip the SUPPORTED page gate.

## Incremental behavior (future decks)

New notes get stages 1/4; the canon is extended, never rewritten; only
notes sharing ≥1 canonical concept with a new note are re-judged;
unaffected notes make zero calls. Registry hashes make reruns free.

## Model discipline

All calls via `author_prose_notes._call`: pinned gemini-3.8-flash,
free keys → Vertex ADC spillover (fail-closed cap, env-overridable,
currently $30 during this build) → z.ai subscription for text. No
provider rules are bypassed. Once the vault build is complete the
pipeline defaults to free-keys-only (see config notes in the repo).
