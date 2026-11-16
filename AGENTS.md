# AGENTS.md — secondbrain-pipeline (V2)

Guidance for AI coding agents working in this repo. Be a lazy senior dev:
smallest change that fully works, stdlib before new deps, don't refactor
what isn't broken.

## What this is

The V2 teaching pipeline: lecture PDFs (in the fresh vault's
`02-Resources/`, catalog in `docs/COURSES_V2.json`) become a verified,
cross-linked Obsidian vault at `~/Notes` (moved 2026-11-16 from
`~/Documents/second-brain-v2`; `.env` carries
`SECONDBRAIN_VAULT`/`SECONDBRAIN_V2_RESOURCES` overrides). The
pre-V2 vault (`~/Documents/second-brain`) is a **read-only archive** —
never written by anything. The legacy backfill pipeline was removed
(2026-10-30); V2 is the only pipeline.

## Branches: release vs development

`master` is the release checkpoint: a lean build anyone can clone and use.
It carries the pipeline modules, `bin/`, `requirements.txt`, `setup.sh`,
`README.md`, `LICENSE`, `.env.example`, `courses.txt.example`,
`docs/COURSES_V2.json` and the two policy docs. It carries **no** tests,
no `AGENTS.md`, no pass records/readiness report, no one-off scripts.

`experimental` is the development branch — everything above plus
`tests/`, `AGENTS.md`, the pass records, the readiness/expectations
records, `backfill/repair_round.sh`, the `v3-upgrade.md` plan. It is
pushed to the same private
remote so a second machine can pick it up (`git switch experimental`
after a clone; `git pull --ff-only` on the other machine); `master` stays
the only branch a clone inherits code from by default. The worktrees are
`~/Work/SecondBrainPipelineV2` on `master`
and `~/Work/SecondBrainPipelineV2-exp` on `experimental`.

Publish by hand, from a clean `master` checkout, after the suite is green
on `experimental`:

```bash
git switch master
git status --short                   # clean, or stop
git checkout experimental -- .       # take the development tree
git diff --diff-filter=D --name-only HEAD experimental | xargs -r git rm -q --
git rm -rf -q --ignore-unmatch tests AGENTS.md \
    docs/COURSE_PASS_*.json docs/PHASE1_SLICE_EXPECTATIONS.json \
    docs/VAULT_READINESS_V2.json docs/report-appendices \
    backfill/repair_round.sh backfill/doc_created.json v3-upgrade.md
git status --short                   # runtime changes only — review it
git commit -m "release: <what changed>"
git push origin master
git switch experimental
git merge -s ours master             # keep ancestry; tree unchanged
```

`git checkout experimental -- .` does not delete files, so the
`diff --diff-filter=D | git rm` line removes whatever `experimental`
deleted (a retired module, say). `-f` is needed because the checkout above stages those files. Both
removal steps are idempotent: what `master` already lacks is dropped again
with no diff.

The final `merge -s ours` records the release commit in `experimental`'s
history without touching its tree, so `git log` and `git merge` stay sane.
Use `-s ours` (whole-tree), never `-X ours`: only the former leaves the
development tree exactly as it was.

Then check the tree came out lean and otherwise identical:

```bash
git ls-tree -r --name-only HEAD | grep -E '^(tests/|AGENTS\.md|v3-upgrade\.md)'   # empty
git diff experimental HEAD -- . ':(exclude)tests' ':(exclude)AGENTS.md' \
    ':(exclude)docs/COURSE_PASS_*' ':(exclude)docs/PHASE1_SLICE_EXPECTATIONS.json' \
    ':(exclude)docs/VAULT_READINESS_V2.json' ':(exclude)docs/report-appendices' \
    ':(exclude)backfill/repair_round.sh' ':(exclude)backfill/doc_created.json' \
    ':(exclude)v3-upgrade.md'  # empty
```

## Environment

- Python 3.10+, venv at `.venv` (run scripts as `.venv/bin/python x.py`).
- Deps in `requirements.txt` — flat scripts, no packaging, no new
  dependencies without asking.
- Secrets in `.env` (auto-loaded by `config.py`) and the Gemini key file
  (path from `.env`); never commit, never print values.
- Offline test suite (`tests/`, present on `experimental` only):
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
- `catalog_audit.py` (wired into `whole_course.build_manifest`, so both
  lanes hit it) fails a build when any file in the resources root is
  uncatalogued, double-claimed, or an undeclared byte-identical copy.
  Catalog schema (`docs/COURSES_V2.json`): per course `decks`,
  `tutorials`, `tutorial_solutions`, `quizzes`, `exams`, `assignments`,
  `readings`, `textbook`, `aliases`; global `_excluded` map with reasons.
  Photos are legal only under quizzes/exams. The upgrade plan lives in
  `v3-upgrade.md` (experimental only).
- Two lanes, one set of gates. The CURRENT lane is V3 (theory-first),
  policy `docs/TEACHING_POLICY_V3.md`: `backfill/build_course_concepts.py`
  seeds page-truth caches from the v2 area (zero model calls) →
  `build_spine.py` clusters every page into 25-45 concepts →
  `coverage_audit.py` (deterministic, fails the build on an unassigned
  page) → `author_concepts.py` authors one note per concept → the per-page
  SUPPORTED gate, capped repairs, publish, enrichment and concept linking
  are REUSED from `backfill/build_course_v2.py` → `study_plan.py` writes
  the daily study plan. Finishing passes: `backfill/finish_publish.py
  <COURSE>` (publish what a stalled run left) and `backfill/finish_course.py
  <COURSE>` (`direct_assess` figure curation, `integrate_figures`,
  `polish_cn`, `moc_metadata`, `connections`).
- The V2 per-page lane is still live and is what feeds V3: `whole_course.py`
  (page analysis) → `author_prose_notes.py` (policy
  `docs/TEACHING_POLICY_V2.md`, superseded but kept as history) →
  `assess_prose_notes.py`/`slice_assess.py` (SUPPORTED gate against page
  images) → `repair_prose_notes.py` (capped) → `backfill/build_course_v2.py`
  (gates + publish; `bin/secondbrain-build <COURSE>` wraps it) →
  `concept_linking.py` (model-judged links, policy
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

- One-off scripts live in `backfill/` and may be deleted when done — but
  `build_course_concepts`, `finish_course`, `finish_publish`, `direct_assess`,
  `integrate_figures`, `moc_metadata`, `polish_cn`, `mark_review`,
  `apply_dag_spine`, `study_plan_all` and `reconcile_stale_receipts` are the
  V3 lane's own scripts, not one-offs: check before deleting them. The
  pre-V2 OCR backfill (`backfill/backfill.py`, `backfill/OCR_HANDOFF.md`) is
  what was removed.
- Cache expensive model outputs to disk; scope one-off scripts to the
  minimum pages/items that answer the question.
- Agent-session supervision (`secondbrain-development.service` +
  `dev_supervisor.py`) is machine-local personal infra — untracked by
  git, not part of the pipeline.
