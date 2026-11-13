# Second Brain Pipeline

Turns dropped-in lecture PDFs into a cross-linked, exam-ready Obsidian
vault: topic notes, per-lecture study maps, practice/question extraction,
and Anki flashcards — generated automatically, with a verification ladder
that keeps every note honest about what the OCR actually captured.

## The OCR verification ladder

The interesting part of this project is not that it calls models — it's
the policy for deciding *which transcript to trust*:

1. **R0 pre-filters** (no model): pixel-verified blank pages are skipped;
   title-divider pages and image-only slides are certified by inspection
   (a caption is all the text there is).
2. **R1 local OCR**: every page runs through GLM-OCR on the local GPU
   (free, ~5s/page) with coverage measured against the PDF's own text
   layer where one exists.
3. **R3 escalation**: pages that are empty, degraded, or below 60%
   coverage are re-transcribed by z.ai GLM-5.3-flash (vision).
4. **Agreement**: on pages with no text layer, two independent
   transcriptions overlapping near-fully *is* the completeness evidence;
   disagreement below the threshold escalates instead of guessing.
5. **Arbitration**: the disagreement tie-breaker goes to Gemini — a
   different model family from both GLM transcribers, so the arbiter
   shares no correlated blind spots. Its transcript is adopted as
   verified; only pages where every provider fails keep an honest review
   flag.

Everything a human might want to double-check surfaces as a per-note
`status: review-needed` flag listing *exactly* the pages that note draws
from — never a blanket "somewhere in this 39-page deck something was
uncertain".

## Providers: one-file toggle

All model calls route through **`providers.py`**. Switching any layer is
editing one string:

```python
ROLES = {
    "r3":        "zai",     # R3 vision escalation
    "arbiter":   "gemini",  # rare disagreement arbitration
    "creation":  "gemini",  # filing / flashcards / MOCs / classification
    "grounding": "zai",     # textbook page re-OCR for grounded expansion
}
```

Valid values: `"zai"`, `"gemini"`, `"ollama-cloud"`. Each role also has a
fallback chain (`FALLBACKS`, same file). No other file names a provider.

## Local setup

Requires Python 3.10+, a local Ollama with a `glm-ocr` vision model
(the free R1 tier), and an Obsidian vault (default
`~/Documents/second-brain`).

```bash
./setup.sh
cp .env.example .env        # add GEMINI_API_KEY and ZAI_API_KEY
cp courses.txt.example courses.txt
```

Credentials: `ZAI_API_KEY` / `GEMINI_API_KEY` from `.env` (auto-loaded);
additional Gemini rotation keys from `gemini_keys.txt` (one per line).
Key files, `.env`, and `courses.txt` are gitignored. Set
`SECONDBRAIN_VAULT` to override the vault location.

## Usage

### Backfill (many documents, chronological)

```bash
# put PDFs in 02-Resources/, then:
PYTHONPATH=. .venv/bin/python backfill/backfill.py
```

Processes everything oldest-first (chronology recovered from file
history), checkpointing page transcripts to `backfill/transcripts/` and
per-doc completion to `backfill/done.json` — a killed run picks up where
it stopped. Each doc is committed to the vault separately, so any
questionable output is individually revertible.

### Single new document

Drop a PDF in `02-Resources/` and run the same command; only unprocessed
docs are touched. Existing transcript caches make re-runs cheap.

### Post-run tools

```bash
PYTHONPATH=. .venv/bin/python bin/flag_audit.py            # z.ai/Gemini-verify every loop-flagged page
PYTHONPATH=. .venv/bin/python bin/repair_disagreements.py  # arbitrate disagreement pages in caches
```

Both update the cached assessments and print the docs to requeue
(remove from `backfill/done.json`, re-run backfill — caches make it fast).

### Vault layout

```
01-Notes/       topic notes (the durable, linkable layer)
02-Resources/   archived original PDFs
04-Practice/    problem sets, isolated questions, embedded exercises
05-MOCs/        per-lecture study maps + per-course roll-ups
06-Flashcards/  Anki-importable TSV, one file per course
```

## Methodology

The note model is a deliberate three-layer design:

**Layer 1 — topic notes (`01-Notes/`).** Each note is one coherent
subtopic — a concept with its explanation and worked examples, roughly
textbook-subsection-sized. Cross-linked and tagged against the *entire*
vault regardless of course; `dedupe.py` only merges genuine restatement
of the same explanation, never two courses' distinct treatments of a
related idea.

**Layer 2 — Maps of Content (`05-MOCs/`).** Short curated walkthroughs
per lecture, plus a roll-up per course, so "study this lecture" is one
document to open while the notes stay the reusable cross-linkable layer.

**Layer 3 — retrieval practice (`06-Flashcards/`).** Every lecture
generates Anki-importable cards, including questions recovered from
inside solved exercises and context-less fragments (reconstructed and
labeled, never dropped) — testing yourself beats re-reading.

**Practice extraction (`04-Practice/`).** Assignment/exam PDFs are kept
intact; questions embedded inside lecture decks (including already-solved
ones and pointers to homework) are extracted into per-lecture practice
notes with `[topic]` context prefixes.

## Optional extras

- **Semantic search / stronger dedupe**: any OpenAI-compatible embeddings
  endpoint (`embeddings.py`); everything works without it.
- **Anki sync**: `anki_sync.py` pushes `06-Flashcards/*.tsv` into a local
  Anki deck.
- **Integrity audit**: `audit.py` checks for broken `[[links]]` and orphans.
- **Re-grounding**: `rebuild.py` re-grounds notes marked
  `status: llm-expanded` once a matching course textbook is indexed.

## Model and rate limits

With the default topology, a full-lecture pass costs: R1 local calls
(free), one z.ai vision call per escalated page, one Gemini arbitration
per contested page (capped at `max(page_count, 15)` per document), and
Gemini text calls for filing/flashcards/MOCs. Quota exhaustion on any
provider fails over down its chain and is logged to
`backfill/errors.log` — nothing silently degrades.

## Design rationale

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the pipeline works and why it
converged to this state: the OCR verification ladder's evidence base, tuning
history, calibration numbers, reliability engineering, rollback story, and
deliberate non-goals.

## Status

Stable for single-machine personal use. The one-time 36-document backfill
that validated the ladder is complete; new content flows through the same
entry point.
