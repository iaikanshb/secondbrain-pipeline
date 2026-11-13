# Second Brain Pipeline

Turns dropped-in lecture PDFs (`~/Documents/second-brain/02-Resources/`,
courses: BDA, CN, EML, TCOM, EVS, CMM) into a cross-linked Obsidian vault:
topic notes, per-lecture study maps, practice/question extraction, and Anki
flashcards — with a verification ladder that keeps every note honest about
what the OCR actually captured.

## Status (2026-10-20)

- **V1 pipeline (this code): operating.** OCR verification ladder
  (R0 pixel filters → R1 local GLM-OCR → coverage check → R3 cloud
  escalation → Gemini arbitration), filing, notes, MOCs, flashcards.
- **V2 upgrade (`UPGRADE_PLAN.md` v0.2.11): NOT implemented.** Deterministic
  source preservation + contextual multimodal analysis → teaching plan →
  authored notes → guided maps → source-first assessment → per-course
  rebuild. Benchmark prototypes exist under `benchmark/` (untracked
  evidence); they are prototypes, not production code.
- **Research gates open:** H0 source-fidelity report delivered, primary review
  requires an auditable per-item supplement, H1 hybrid authoring and H2
  source-first assessment have not run. Model-claimed PDF/page identity is
  untrusted; provenance must come from client manifests.
- **Legacy merge pending:** the draft `docs/archive/MERGE_PLAN.md`
  (`backfill` → `master`) is gated on Phase 0, which is unproved.
- **Development supervision:** a standard-library quota monitor reuses the
  Omarchy usage records and saved HERDR conversations. Controls, verified
  recovery scenarios and limitations: [operational record](docs/DEVELOPMENT_SUPERVISOR.md).

## Layout

| Path | Purpose |
|---|---|
| `UPGRADE_PLAN.md` | **Authoritative living V2 plan (v0.2.11).** Update this file for milestones — never create FINAL/REVISED variants. |
| `AGENTS.md` | Coding-agent rules for this repo. |
| `dev_supervisor.py` | Deterministic development supervision; `status`, `quota`, `start`, `pause`, `stop`. |
| `ARCHITECTURE.md` | Existing V1 behavior and design rationale (legacy, not the V2 target). |
| `docs/archive/` | Historical docs: superseded merge plan, old handoff, continuity-kit originals. Labeled; not active instructions. |
| `benchmark/` | Untracked benchmark evidence (renders, raw model outputs, manifests, reports). **Preserve; gitignored.** |
| `backfill/` | One-shot backfill driver + machine-local run state (gitignored state files). |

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
2. Next queued task: the **offline H0 per-item evidence supplement** —
   item-level comparison of cached Gemma outputs
   (`benchmark/local_vlm_compare/runs/`) against preserved renders
   (`benchmark/renders/`) and original PDFs. No new inference.
