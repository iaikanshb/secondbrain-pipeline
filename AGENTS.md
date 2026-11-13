# AGENTS.md — secondbrain-pipeline (V2)

Guidance for AI coding agents working in this repo. Be a lazy senior dev:
smallest change that fully works, stdlib before new deps, don't refactor
what isn't broken.

## What this is

The V2 teaching pipeline: lecture PDFs (in the fresh vault's
`02-Resources/`, catalog in `docs/COURSES_V2.json`) become a verified,
cross-linked Obsidian vault at `~/Documents/second-brain-v2`. The
pre-V2 vault (`~/Documents/second-brain`) is a **read-only archive** —
never written by anything. The legacy backfill pipeline was removed
(2026-10-30); V2 is the only pipeline.

## Environment

- Python 3.10+, venv at `.venv` (run scripts as `.venv/bin/python x.py`).
- Deps in `requirements.txt` — flat scripts, no packaging, no new
  dependencies without asking.
- Secrets in `.env` (auto-loaded by `config.py`) and the Gemini key file
  (path from `.env`); never commit, never print values.
- Offline test suite (`tests/`):
  `REQUEST_LEDGER_PATH=$(mktemp) PYTHONPATH=. .venv/bin/python -m unittest
  discover -s tests -t tests`. Provider-touching code is injected/mocked, so
  it needs no keys. The ledger override matters: the suite records real
  attempts, and against the shared `logs/request_ledger.jsonl` a couple of
  runs inside one hour hit the failed-attempt ceiling and the later run fails
  closed. The slow backfill driver tests live in `tests/backfill/` and are run
  explicitly, not by that command. Run the related modules for any change you
  make.

## Architecture conventions

- Flat module layout, one script per concern. Follow it; no packages or
  frameworks.
- The lane, in order: `whole_course.py` (page analysis) →
  `author_prose_notes.py` (teaching notes, policy
  `docs/TEACHING_POLICY_V2.md`) → `assess_prose_notes.py`/`slice_assess.py`
  (SUPPORTED gate against page images) → `repair_prose_notes.py` (capped)
  → `backfill/build_course_v2.py` (gates + publish; `bin/secondbrain-build
  <COURSE>` wraps it) → `concept_linking.py` (model-judged links, policy
  `docs/LINKING_POLICY_V2.md`; registry lives in the vault's `linking/`).
- All model calls go through the existing clients
  (`gemini_client.py`/`providers.py`/`zai_client.py`) with their retry/
  rotation logic — never call APIs raw from a new script. The lane is
  configured in exactly one place: the `CLOUD AI` block in `config.py`
  (endpoint, model, key files, cooldown/ledger paths, timeouts, breaker).
  Modules import `config.AI_MODEL`; never pin a model tag of their own,
  and never add an alias/fallback tag. The rotation is the whole lane: a
  dry quota leaves work undone and retryable rather than paying for it.
- Vault writes go through `vault_staging.py`/`protected_route.py` (staged,
  journaled) or `vault.py` helpers — never raw file writes.
- Fail loudly: a missing backend or bad page leaves work undone and
  retryable, never silently skipped. Resumable state files
  (`done.json`, `prose-authored.json`, `prose-repairs.json`, the linking
  registry) are append-only truth: never delete or rewrite them; reruns
  must make zero model calls for already-done work.
- No string-matching or similarity heuristics may decide note links
  (`inject_wikilinks` was removed for exactly that); links are model
  judged + audited, full stop.

## Operational rules

- One-off scripts live in `backfill/` and may be deleted when done.
- Cache expensive model outputs to disk; scope one-off scripts to the
  minimum pages/items that answer the question.
- Agent-session supervision (`secondbrain-development.service` +
  `dev_supervisor.py`) is machine-local personal infra — untracked by
  git, not part of the pipeline.
