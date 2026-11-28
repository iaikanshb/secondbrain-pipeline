# Second Brain Pipeline (V3)

Turns lecture PDFs, textbooks, and professor exams/tutorials into a
**full-coverage, ADHD-friendly Obsidian knowledge base**: theory-first concept
notes verified against source slide images, grounded in course textbooks,
cross-linked by whole-vault conceptual synthesis, and paired with non-spoiler
inline retrieval checks, real exam banks, and exam-eve cheat sheets.

```
Lecture PDFs ──► page vision (DeepSeek v4.1 Flash) ──► theory spine (Gemini 4 Hydrogen)
                                                               │
Textbooks ─────► retrieval index ──────────────────────────────▼
                                                    concept notes + SUPPORTED gate
                                                               │
Assessments ───► ingest_practice (Exam Bank + note injection) ─┤
                                                               ▼
                       upgrade_vault_ux (0 LLM) + V3 linking + Cheat Sheets
                                                               │
                                                               ▼
             Study Dashboard · Sessionized Study Plans · Mixed Drills · Concept Index
```

## What the pipeline guarantees

- **2-model role-routed stack (`config.py` `CLOUD AI`):**
  1. **`gemini-4-hydrogen`** (`MEDIUM` thinking for routine concept authoring &
     cheat sheets; `HIGH` via `plan_deep` only for theory spines, V3
     whole-vault concept linking, and repair rounds) — reserved for
     high-intelligence synthesis (~4% of calls). Uses header auth
     (`x-goog-api-key`, never in URLs), smart overnight free-key
     rotation/pacing (`config.py`: `AI_FREE_WAIT_MAX_S=180s`,
     `AI_FREE_MIN_GAP_S`, `AI_GLOBAL_MIN_GAP_S` anti-flagging jitter), and an
     optional fail-closed paid credit key / Batch API (50% off) gated by
     SHA-256 fingerprint + `logs/request_budget.json` (disabled by default:
     `paid_enabled: false`, daily `$0.50`, monthly `$8.50` ≤ ₹800 hard cap at
     `AI_INR_PER_USD=94`).
  2. **`opencode-go/deepseek-v4.1-flash`** (`low` for vision, `high`/`max` for
     fast text) — absorbs ~96% of call volume: page vision extraction,
     page-image `SUPPORTED` assessment, figure curation, and assessment PDF
     ingestion. All `z.ai` / `glm-*` and `gemini-3.8-flash` dependencies are
     retired.
- **Page truth:** every concept note is audited per-page against the original
  slide *image*; notes with unverified pages are honestly tagged
  `status: partial` + `unverified_pages`.
- **Teaching policy V3** ([docs/TEACHING_POLICY_V3.md](docs/TEACHING_POLICY_V3.md)):
  theory-first concept notes (~1,200–1,600 words each) with non-spoiler nested
  Recall checks and Drills, collapsed bottom Coverage seals, clickable
  `[[Deck.pdf#page=N]]` sources, mastery frontmatter, sessionized Study Plans
  with inline 2-question Spaced Warmups (no separate flashcard app required),
  interleaved Mixed Drills, real Exam Banks, and Course Cheat Sheets.
  ([docs/TEACHING_POLICY_V2.md](docs/TEACHING_POLICY_V2.md) is kept as history.)
- **Linking policy V3** ([docs/LINKING_POLICY_V2.md](docs/LINKING_POLICY_V2.md)):
  whole-vault synthesis (`concept_linking.py --stage v3`) — 1 call per course
  plus 1 cross-course synthesis call, strict analogy ban (formal technical
  concepts only), automatic zombie-registry pruning, deterministic anchor
  verification, and `## Related notes` placed before `## Sources`.
- **Contract gate & zero dangling links** ([verify_authored_contract.py](verify_authored_contract.py)):
  deterministic structural validation, O(1) HTTP-boundary request ledger
  ([request_ledger.py](request_ledger.py)), and fail-closed free/paid key-tier
  guards (`python3 config.py --audit-keys`).

## Setup

```bash
git clone https://github.com/iaikanshb/secondbrain-pipeline.git
cd secondbrain-pipeline
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env
# Free rotating Gemini API keys (one per line, chmod 600, gitignored):
$EDITOR gemini_keys.txt
# Verify free/paid key isolation & budget lock (redacted, zero network calls):
.venv/bin/python config.py --audit-keys
```

Vault & budget defaults (overridable via `.env` / environment):

| Env / File | Default | Purpose |
|---|---|---|
| `SECONDBRAIN_VAULT` | `~/Documents/second-brain-v2` | Output Obsidian vault |
| `SECONDBRAIN_V2_RESOURCES` | `$VAULT/02-Resources` | Lecture, textbook & assessment PDFs |
| `gemini_keys.txt` | project root (`0600`) | Free rotating Gemini API keys |
| `GEMINI_PAID_API_KEY` | unset (optional, `.env`) | Optional credit key (blocked unless enabled in `logs/request_budget.json`) |
| `OPENCODE_GO_API_KEY` | `~/.pi/agent/auth.json` | OpenCode Go key for `deepseek-v4.1-flash` |
| `logs/request_budget.json` | fail-closed defaults | `paid_enabled`, `paid_not_before`, daily/monthly caps, `paid_key_sha256` pin |

Register courses in [docs/COURSES_V2.json](docs/COURSES_V2.json)
(`decks`, `tutorials`, `tutorial_solutions`, `quizzes`, `exams`, `assignments`,
`readings`, `textbook`),
then run:

```bash
# 1. Core V3 concept lane (per course)
.venv/bin/python backfill/build_course_concepts.py --course CN
.venv/bin/python backfill/finish_publish.py CN
.venv/bin/python backfill/finish_course.py CN

# 2. Methodology & UX upgrades (all courses, resumable & idempotent)
.venv/bin/python backfill/upgrade_vault_ux.py --vault "$SECONDBRAIN_VAULT"
.venv/bin/python backfill/ingest_practice.py --vault "$SECONDBRAIN_VAULT"
.venv/bin/python concept_linking.py --vault "$SECONDBRAIN_VAULT" --stage v3
.venv/bin/python backfill/build_cheat_sheets.py --vault "$SECONDBRAIN_VAULT"
```

Resumable by construction: reruns make **zero** model calls for work already
cached (`done.json`, `prose-authored.json`, `linking/v3-cache/`,
`04-Practice/.cache/`, `05-MOCs/.cache/`). Textbooks are indexed for retrieval
grounding — never page-authored.

## Layout

| Path | Purpose |
|---|---|
| `config.py` / `providers.py` | Single `CLOUD AI` config, 2-model role routing, redacted `--audit-keys` CLI |
| `gemini_client.py` / `gemini_batch.py` | Header-auth Gemini client, smart overnight free-key pacing, gated Batch API |
| `opencode_client.py` | OpenCode Go (`deepseek-v4.1-flash`) vision & fast-text client with cache sessions |
| `request_ledger.py` | O(1) rolling-window request ledger + SHA-256 `guard_key_tier` & paid caps |
| `whole_course.py` / `catalog_audit.py` | Page vision analysis over deck manifests + strict resource catalog audit |
| `build_spine.py` / `coverage_audit.py` | Course theory spine; every taught page assigned to a concept |
| `author_concepts.py` / `repair_prose_notes.py` | Theory-first concept note authoring + capped repairs |
| `assess_prose_notes.py` / `slice_assess.py` | Per-page image `SUPPORTED` verification gate |
| `concept_linking.py` | V3 whole-vault synthesis (`--stage v3`), analogy ban, zombie pruning, Concept MOCs |
| `backfill/upgrade_vault_ux.py` | Deterministic (0-LLM) UX repair, Sources, Dashboard, Study Plans & Mixed Drills |
| `obsidian_hygiene.py` | Deterministic (0-LLM) Obsidian Markdown, MathJax & callout hygiene shared by the UX, practice and cheat-sheet passes |
| `backfill/ingest_practice.py` | Professor exam/quiz/tutorial/assignment PDF & photo ingestion + lecture rescue |
| `backfill/build_cheat_sheets.py` | 1-call-per-course exam-eve comparison tables, formulas & traps |
| `backfill/build_course_concepts.py` | V3 end-to-end course driver (seed → spine → audit → author → gates → publish) |
| `backfill/finish_course.py` / `finish_publish.py` | Vault-side finishing passes (figures, polish, MOCs, connections) |
| `textbook_index.py` / `verify_authored_contract.py` | Textbook retrieval index + deterministic note contract gate |
| `vault_staging.py` / `protected_route.py` | Staged, journaled vault writes |
| `docs/` | Course catalog (`COURSES_V2.json`) + teaching & linking policies |
