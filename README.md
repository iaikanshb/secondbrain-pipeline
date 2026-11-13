# Second Brain Pipeline

Turns dropped-in lecture PDFs (`~/Documents/second-brain/02-Resources/`,
courses: BDA, CN, EML, TCOM, EVS, CMM) into a cross-linked Obsidian vault:
topic notes, per-lecture study maps, practice/question extraction, and Anki
flashcards — with a verification ladder that keeps every note honest about
what the OCR actually captured.

## Status (2026-10-24)

- V1 remains the legacy route; its backfill service stays disabled/inactive.
- V2 is partially implemented: source inventory, protected staging/publication helpers and a 171-page CMM course draft exist. The 23 October audit reopened safety and assessment acceptance; the upgrade is not production ready.
- H0 is complete with exceptions. H1 automatic teaching parity was not established; both bounded H2 assessor tests missed known defects. Preserve these negative results.
- Phase 0 fixes landed: journal replay is idempotent and protected metadata updates serialize (`4622d9b`), failed exercise extraction stays loud and retryable (`fc63d4c`), coverage recovery that still leaves pages uncovered blocks commit (`1a53bfa`), and the protected route now stages lecture-embedded exercises (`4d924dc`) instead of silently dropping them. Phase 0 safety acceptance remains open; current concept-note candidates remain unaccepted, and original drafts still lack embedded source figures. The user has authorized later autonomous promotion after verified improvement and the existing gates pass. Status detail stays in the [canonical plan](UPGRADE_PLAN.md) — do not duplicate it here.
- The 85% Codex handoff executed at 88% (23 Oct 20:45 UTC): the saved Pi GLM-5.3 high-thinking session is now primary under the same single supervisor service (`secondbrain-development.service`, active/enabled), with bounded Pi workers continuing. See [current audit](docs/ORCHESTRATOR_RETURN_AUDIT.md) and [canonical plan](UPGRADE_PLAN.md) for evidence and the next authorized work. No merge or push is authorized by an archived plan.

## Layout

| Path | Purpose |
|---|---|
| `UPGRADE_PLAN.md` | **Authoritative living V2 plan.** Update this file for milestones — never create FINAL/REVISED variants. |
| `AGENTS.md` | Coding-agent rules for this repo. |
| `dev_supervisor.py` | Deterministic development supervision; subcommands: `init`, `status`, `pause`, `resume`, `start`, `stop`, `tick`, `run`, `quota`, `checkpoint`, `enqueue`, `codex-uuid`, `free-limit-resume`, `primary-session`, `delegate`, `worker-review`. |
| `ARCHITECTURE.md` | Existing V1 behavior and design rationale (legacy, not the V2 target). |
| `docs/archive/` | Historical docs: superseded merge plan, old handoff, continuity-kit originals. Labeled; not active instructions. |
| `benchmark/` | Untracked benchmark evidence (renders, raw model outputs, manifests, reports). **Preserve; gitignored.** |
| `backfill/` | One-shot backfill driver + machine-local run state (gitignored state files); tracked fixture-only test suites: `test_backfill_protected_route.py`, `test_backfill_write_durability.py`, `test_backfill_recovered_output.py`. |

## Environment

- Python 3.10+, venv at `.venv` (run as `.venv/bin/python <script>.py`);
  benchmark venv `.venv-bench`.
- Deps in `requirements.txt`; flat scripts, no packaging; no new deps
  without asking.
- Secrets: `.env` and `gemini-keys.txt` — never commit or print.
- Live vault: `~/Documents/second-brain` — treat as read-only during
  V2 work; writes go through `vault.py` helpers with staging/promotion.

## Starting point for new agents

1. Read `AGENTS.md`, then `UPGRADE_PLAN.md` (dashboard, evidence ledger,
   next-action queue at the bottom of the file).
2. Follow the current next-action queue and runtime handoff; review already assigned workers before launching anything else. H0 must not be repeated merely because an older handoff requests it.
