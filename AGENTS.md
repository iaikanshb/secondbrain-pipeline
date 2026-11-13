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
- Type-check with pyright (config in `pyrightconfig.json`); no test suite —
  verify changes by running the affected script against real data in the
  vault, and prefer dry-run flags where they exist.

## Architecture conventions

- Flat module layout: one script per concern (`backfill/backfill.py` for
transcription+filing, `dedupe.py`, `filing.py`, ...). Follow it; don't
introduce packages or frameworks.
- OCR is local-first: GLM-OCR via local Ollama is the primary backend
  (`glm_ocr.py`); `zai_client.py` arbitrates only suspicious pages. Filing/
  dedup/classification use Gemini free tier (`gemini_client.py`, with key
  rotation and cooldowns in `key_cooldowns.json`).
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
- The systemd service (`backfill.service`) runs `backfill/backfill.py`
non-interactively: keep CLI flags backward-compatible and don't require
a TTY.
