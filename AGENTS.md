# AGENTS.md — secondbrain-pipeline

Guidance for AI coding agents working in this repo. Be a lazy senior dev:
smallest change that fully works, stdlib before new deps, don't refactor
what isn't broken.

## What this is

Turns lecture PDFs archived in `~/Documents/second-brain/02-Resources/` into
an Obsidian vault: topic notes, study maps, Anki flashcards. See README.md
for full architecture and setup.

## Environment

- Python 3.10+, venv at `.venv` (run scripts as `.venv/bin/python x.py`).
- Deps in `requirements.txt` — flat scripts, no packaging, no new
  dependencies without asking.
- Secrets in `.env` (auto-loaded by `config.py`) and `gemini-keys.txt`;
  never commit, never print values. `.env.example` documents the knobs.
- 71 tracked `test_*.py` suites (root + `backfill/`), including fixture-only
  offline tests (`backfill/test_backfill_protected_route.py`,
  `backfill/test_backfill_write_durability.py`,
  `backfill/test_backfill_recovered_output.py`,
  `test_phase0_characterization.py`): verify changes with the related
  offline unittest modules (e.g. `PYTHONDONTWRITEBYTECODE=1
  .venv/bin/python -m unittest <modules>`), and prefer dry-run flags where
  they exist. The live vault stays read-only during V2 work — running
  scripts against real vault data is not a default verification step.
  Pyright is currently unavailable in this environment (config remains in
  `pyrightconfig.json`).

## Architecture conventions

- Flat module layout: one script per concern (`backfill/backfill.py` for
transcription+filing, `dedupe.py`, `filing.py`, ...). Follow it; don't
introduce packages or frameworks.
- Transcription is per page (`backfill/backfill.py::_full_transcript`):
  pymupdf native text layer + pixel checks, local GLM-OCR via Ollama
  (`glm_ocr.py`) transcribing each non-blank page with coverage verified
  against the text layer, results cached as v2 page assessments;
  suspicious/degraded/low-coverage pages escalate to a capped z.ai
  glm-5.3-flash arbitration call (`zai_client.py`). Filing/dedup/
  classification/coverage use Gemini free tier (`gemini_client.py`, with
  key rotation and cooldowns in `key_cooldowns.json`).
- All Gemini/model calls go through the existing clients with their retry/
  rotation logic — never call APIs raw from a new script when a client
  exists here.
- Vault writes go through `vault.py` helpers so links/frontmatter stay
  consistent.
- Fail loudly: a missing backend or bad page should leave the file in the
  inbox for retry, not silently skip. Preserve that property in changes.

## Operational rules

- One-off/backfill scripts live in `backfill/` and may be deleted when
  done; they're not part of the pipeline.
- Cache expensive model outputs to disk when a script may be re-run —
  but scope one-off scripts to the minimum pages/items that answer the
  question (test one, then scale; don't batch the full corpus to "be safe").
- The legacy `backfill.service` unit is disabled and inactive on this
  machine; supervision runs through `secondbrain-development.service`
  (active/enabled) driving `dev_supervisor.py`. The tracked driver
  `backfill/backfill.py` keeps the legacy live route as its default with an
  explicit opt-in `--protected-stage <absolute dir>` staged route that
  writes nothing to the live vault: keep CLI flags backward-compatible and
  don't require a TTY.
