# Architecture and current implementation

This describes the V1 code at `ef25125` in
`/home/iaikansh/Work/SecondBrainPipelineV2`, reconciled on 21 October 2026.
`UPGRADE_PLAN.md` is the authoritative V2 target and execution policy. The
production V2 route is not implemented. H0 permits a provisional visual
inventory pilot with exceptions; H1 automatic teaching parity is unestablished;
both H2 assessors falsely accepted known defects. Research helpers and their
passing transport tests are not a production quality gate.

The frozen legacy checkout and live vault are separate locations. This review
used static source inspection and read-only service queries. It did not run
legacy ingestion, model requests, count requests or vault writes. The installed
`backfill.service` is **inactive and disabled**, verified with
`systemctl --user show backfill.service -p ActiveState -p UnitFileState`.
This is an installed-state observation, not proof that all dependencies work.

## Components and actual responsibilities

| Component | Current behavior and source entry points |
|---|---|
| `backfill/backfill.py` | Actual batch entry point: `main`, `_run`, `_doc_order`, `_process_doc`. Reads archived PDFs, runs the page ladder, classifies, files, performs coverage recovery, creates maps/cards and commits touched paths. `bin/secondbrain-ingest` forwards arguments to this driver. |
| `extract.py` | `extract_pdf` reads native PDF text layers with Office/math-corruption heuristics in `_text_layer_suspect`. By default suspect or sparse pages become empty entries and increment `pages_skipped`. It does **not** dispatch OCR or extract questions; setting `skip_ocr=False` does not implement an OCR branch. |
| `glm_ocr.py` | Local Ollama `glm-ocr` transcription, coverage/token comparison, cleanup, bounded connection retries and split recovery. `OcrResult` retains reasons and modified raw text. `warmup`/`unload` are called by the batch driver. |
| `ground_ocr.py` | `_ocr_chat` and `clean_page_text` provide targeted rendered textbook-page transcription, with provider routing for the default cloud path. |
| `providers.py` | `ROLES`, `FALLBACKS`, `vision`, `text`, `arbitrate` dispatch legacy roles. Defaults in this checkout are R3 and grounding=`ollama-cloud`, creation and arbiter=`gemini`; creation/arbiter have Z.ai fallbacks. These are configured defaults, not verified endpoint availability. Other modules also name providers and models. |
| `gemini_client.py`, `zai_client.py` | Existing transports. Gemini has key/model rotation, persisted cooldowns, text/vision/JSON/embedding helpers. Z.ai client also exposes opt-in guarded detailed transport and Gemini native token counting used by research. Legacy calls do not automatically share the research guard. |
| `classify.py`, `courses.py` | Document classification and course identity normalization. |
| `filing.py` | `file_transcript` proposes concept notes, expands from indexed references or marks general expansion, resolves duplicate titles and links, adds review flags and calls `vault.write_note`. Model-supplied page lists are used for flag scoping, not trusted V2 provenance. |
| `dedupe.py` | Lexical title/tag candidates and optional embedding candidates; `check_duplicate` uses a model, and `resolve_title` can redirect to an existing title. It is not only exact-title matching. |
| `practice.py` | `file_practice` files a whole original paper/sheet, requesting original numbering and links. Its prompt forbids answers/solutions; this is a V1 behavior, not the V2 contract to preserve supplied solutions. |
| `exercises.py` | `extract_embedded_exercises` requests questions/worked examples from a lecture transcript, including contextual reconstructions. It returns text for the separate practice filing path; it is not PDF extraction. |
| `coverage.py` | Model-based comparison of transcript and note bodies, with recovery text selection. This does not independently assess every original page. |
| `vault.py` | Link/title helpers, direct note/practice/map writes, source copying/deduplication and Git commits. Existing same-title writes invoke a model merge. These helpers are not a protected staging/promotion system. |
| `moc.py`, `flashcards.py` | Lecture/course navigation and generated Anki TSV rows. Course maps overwrite their target; TSV rows append. Anki integration is separate in `anki_sync.py`. |
| `textbook_index.py`, `rebuild.py` | SQLite textbook indexing/search, manifest maintenance and re-grounding tools. These can write state or notes; they are not automatically read-only inspection commands. |
| `audit.py`, `search.py`, `embeddings.py`, `reindex_embeddings.py` | Audit/search/index helpers; embedding availability is optional. Their existence does not imply V2 provenance-aware lecture-range retrieval. |
| `bin/*.py`, `bin/overnight_finish.sh` | Repair/map/audit and legacy orchestration tools with their own write paths. They need the same future ownership and protection contracts. |
| `h1_request.py`, `backfill/h2_cmm_dispatch.py` | Opt-in isolated research request guard and fixed experiment dispatcher. Preserve cached results/receipts/unknown liabilities; no further calls in the closed pilot. These are not integrated production ingestion accounting. |
| `dev_supervisor.py`, `ops/secondbrain-development.service` | Deterministic development scheduling, HERDR session ownership, quota waits and recovery. Separate from the ingestion pipeline and its spending ledger. See `docs/DEVELOPMENT_SUPERVISOR.md`. |

`ocr.py`, `ingest.py` and `tools/` are absent in this checkout. Earlier references
to them are historical assumptions, not modules to recreate merely to match docs.
`LEARNING_CONTRACT.md` remains unavailable; the consolidated educational
requirements in the canonical plan bind development. No authentic replacement
was fabricated and no new history search was performed.

## V1 execution and evidence limits

`main` optionally dispatches the destructive `--wipe` path. Otherwise it warms
local OCR, calls `_run`, and unloads in `finally`. `_run` reindexes sources,
orders documents, skips basename entries already present in `done.json`, and
processes remaining documents independently. Exceptions are logged and the batch
continues. Missing results are not a successful V2 completion state.

The page ladder in `_page_transcript` uses local pixel checks, local GLM-OCR,
coverage/degeneration checks, selective R3 transcription, and disagreement
arbitration. Native text-layer coverage is a heuristic, not a mathematical or
visual correctness proof. `done_reason=length` alone does not establish a
failure. Sparse/image-only pages can lack a usable coverage reference. Agreement
between models or an arbiter response cannot establish independent correctness;
the H2 false-acceptance results reinforce this limit.

`glm_ocr.cleanup` retains raw text when cleanup changes it, but
`_repeat_block_start` finds a repeated block and cleanup truncates from that
point onward. A unique suffix after a repeated block can therefore still be
lost. The mirrored-label regression required by Phase 0 remains to be tested.

Cache v2 in `_cache_v2`/`_cache_current` records file metadata, page count, OCR
configuration and per-page assessments. `_save_cache` uses replacement through
a temporary file. This is not SHA-256 source revision identity or a durable
multi-file promotion journal. Basename-based completion can also become stale
after source replacement. Cached structural acceptance is not source fidelity.

For lectures, `_process_doc` files initial notes, asks for missing transcript
coverage, and files recovered notes. Recovered paths join `touched`, but the
original `written` and `note_bodies` lists still feed lecture maps and cards.
Embedded-exercise extraction failures are caught; the document can still be
committed and marked done. Review flags can persist through `_merge_status`.
Consequently the old blanket claim that nothing silently degrades is unsupported.

## Write and recovery gaps to close in Phase 0

- `vault._write_markdown` merges any existing same-title file without an ownership
  check, reconstructs a fixed frontmatter dictionary, splits legacy sources on
  commas, and writes directly. User edits, unknown metadata and comma-containing
  filenames require explicit preservation.
- `write_moc(overwrite=True)` writes directly and bypasses the merge path.
  Flashcards append directly. There is no common isolated staging, verified
  backup, edit-conflict recheck, atomic multi-file promotion or matching rollback
  journal for these outputs.
- `stage_resource` compares extracted PDF text, falling back to byte hashing on
  errors. Distinct image-only PDFs can share empty extracted text. This is not
  the trusted byte identity required by V2.
- `git_commit` stages explicit paths but commits the entire existing index.
  Unrelated previously staged files can be included. Explicit staging alone does
  not satisfy the planned commit isolation rule.
- `backfill.wipe` deletes tracked files in generated layers, including edited
  tracked content. Being tracked does not establish pipeline ownership or a safe
  migration strategy. This review did not execute it.
- `_vision_ollama_cloud` accepts a prompt argument but calls `_ocr_chat` without
  forwarding it; `_ocr_chat` uses its own transcription prompt. This remains a
  concrete provider-interface defect for the planned time-boxed repair.

The working legacy route must be retained while these gaps are characterized and
fixed in isolation. This document does not authorize running it on the live vault.

## Tracking, checks and remaining work

`backfill/*.py`, its OCR reliability test and the H2 dispatcher are tracked.
`.gitignore` excludes transcripts, `done.json`, errors, secrets and `benchmark/`;
benchmark evidence is valuable and must be preserved. Historical claims that all
backfill code is ignored are stale. `backfill/OCR_HANDOFF.md` and
`backfill/doc_created.json` are tracked evidence; do not delete them as cleanup.

`backfill/test_ocr_reliability.py` currently contains **14** top-level test
functions, rather than the documented 13. It covers mocked OCR, assessment and
cache cases, not the complete filing/write/commit path. Root guard, client and
supervisor checks also exist; AGENTS.md's claim of no test suite is stale.
`pyrightconfig.json` includes root `*.py`, without explicit changed-backfill
coverage. The advertised `.venv` is absent locally. No tests or type checks were
rerun for this documentation-only change; existing source hashes were checked.
The next bounded task must establish an offline, network-blocked baseline before
behavior changes, using installed tools without installing dependencies.

`README.md` still reports an older plan version and pre-H0/H1/H2 status. Refresh
it and the stale environment/testing guidance separately. Phase 0 still requires
characterization, protected ownership bootstrap, metadata compatibility, isolated
staging/recovery/rollback, known-defect repairs and integrated HTTP accounting.
No Phase 0 acceptance gate, model-route switch or production rollout is passed by
this reconciliation. See `docs/PHASE0_RECONCILIATION.json` for review evidence.
