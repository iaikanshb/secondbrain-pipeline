# Linking Policy (V3 whole-vault synthesis & V2 legacy compatibility)

**Status:** V3 whole-vault synthesis (`concept_linking.py --stage v3`) is the
active linking lane as of 2026-11-27, superseding the 5-stage per-note V2
pipeline (`map`/`canon`/`judge`/`audit`/`bridges`, retained for legacy test
compatibility). Replaces the retired string-matcher (`inject_wikilinks`).

## Why V3 replaced the 5-stage V2 pipeline

The V2 pipeline required ~280–340 model calls for a 106-note vault, depended on
V2's `## Central question` heading (absent in V3 notes, causing silent blank
summaries), accumulated dead registry rows when notes were superseded, and
promoted vague `kind: "analogy"` metaphors into Concept MOCs.

V3 keeps the core principle — **every link is model-judged with an explicit
technical reason, never string-matched** — while cutting cost ~50× and raising
precision dramatically.

## Active V3 pipeline (`concept_linking.py --stage v3` / `run_v3`)

1. **Prune dead registry entries (`prune_registry`)** — removes basenames from
   `linking/concepts.json` and `linking/link-decisions.json` whose `.md` files
   no longer exist in `01-Notes/`, plus unreferenced keys in `canon.json`.
2. **Build compact V3 note cards (`note_info`)** — reads every live note's
   `> [!abstract]` summary first (falling back to `## Central question` or
   first substantive paragraph), plus `course`, `title`, and `## ` headings.
   Excludes `Bridge - *.md` notes.
3. **Within-course synthesis (1 call per course)** — one `author_heavy`
   (`gemini-4-hydrogen`, `HIGH`) JSON call per course proposes validated
   within-course links (`source`, `target`, `anchor`, `reason`) and canonical
   technical themes (`name`, `gloss`, `notes`), atomically cached at
   `linking/v3-cache/<COURSE>.json`.
4. **Whole-vault cross-course synthesis (1 call)** — one `author_heavy` JSON
   call sees all live note cards grouped by course, atomically cached at
   `linking/v3-cache/CROSS_COURSE.json`.
   - **Hard analogy ban:** surface metaphors or poetic cross-domain analogies
     (e.g., equating motor cortex organization with TCP congestion control) are
     strictly forbidden. Only formal mathematical, algorithmic, statistical, or
     systems-engineering connections are permitted.
5. **Deterministic validation & injection (`stage6_inject`)** — rejects self
   links and non-existent targets, deduplicates `(source, target)`, caps
   outbound links (5/note, prioritizing cross-course and verified anchors),
   checks `_find_anchor_hit()` outside code/headings/callouts/tail sections
   for inline placement, and falls back cleanly to `## Related notes` placed
   **before** `## Sources` (zero hallucinated inline anchors, idempotent).
6. **Concept MOCs & Index (`write_concept_mocs`)** — strictly filters to
   `kind == "concept"` (analogies never produce a MOC), resolves glosses across
   canonical merges, writes `05-MOCs/Concept - <theme>.md` for themes held by
   `>= 2` notes, and writes `05-MOCs/Concept Index.md` split into
   `## Cross-Course Themes` (sorted by course breadth) and
   `## Within-Course Recurring Themes` with populated `courses:` frontmatter.

## Registry (committed with the vault, `linking/`)

- `v3-cache/<COURSE>.json` & `CROSS_COURSE.json` — resumable V3 synthesis cache
- `concepts.json` — live notes' declared technical concepts (`kind: "concept"`)
- `canon.json` — canonical concept vocabulary
- `link-decisions.json` — validated links, anchors, reasons, and applied state
- `bridges.json` — optional cross-course bridge notes
- `runs.jsonl` — append-only per-stage run manifests

## Model discipline

All synthesis calls go through `providers.call("author_heavy", ...)` (`config.py`
`CLOUD AI` block): pinned **`gemini-4-hydrogen`** on the free Gemini key
rotation (smart overnight pacing on 429/503; optional fail-closed paid key
gated by SHA-256 fingerprint + `logs/request_budget.json`), with
`opencode-go/deepseek-v4.1-flash` (`max`) as configured chain fallback.
