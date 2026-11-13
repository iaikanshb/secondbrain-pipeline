# Architecture & Design Rationale

> **Status:** describes the **existing V1 pipeline as it runs today** — not the
> target V2 system. The V2 target design lives in `UPGRADE_PLAN.md` (v0.2.3);
> this document has not been updated to V2 and must not be read as the
> implementation contract for it.

This document records **how the pipeline works, and why it converged to this
state** — the decisions, the evidence behind them, and the things we
deliberately did *not* build. The README covers usage; this covers reasoning.
For the original mid-run engineering log, see `backfill/OCR_HANDOFF.md`
(machine-local, gitignored) and `docs/archive/MERGE_PLAN.md` (superseded draft).

## Component map

| File | Role |
|---|---|
| `backfill/backfill.py` | Batch driver: chronology-ordered ingest of every PDF in `02-Resources/`, OCR ladder, per-doc vault commits, checkpointing |
| `glm_ocr.py` | Local OCR via Ollama `glm-ocr`; coverage measurement, cleanup, repeat-guard, split/retry logic |
| `ground_ocr.py` | Cloud R3 vision OCR (z.ai GLM) for escalated pages; textbook page re-OCR for grounded filing |
| `ocr.py` | Shared OCR plumbing (call sites adapted to `OcrResult`) |
| `providers.py` | **The only file that names a provider.** Role → provider + fallback chains |
| `gemini_client.py`, `zai_client.py` | Provider clients; Gemini key rotation via `gemini_keys.txt` |
| `filing.py` | Note filing; grounded expansion cites textbook pages and re-OCRs them (vision) to verify |
| `extract.py` | Question/practice extraction from lecture decks and assignment PDFs |
| `dedupe.py` | Title-exact merge with aliases; semantic dedupe intentionally off (see Non-goals) |
| `flashcards.py` | Anki TSV generation, including questions recovered from solved exercises |
| `moc.py` | Per-lecture and per-course maps |
| `classify.py`, `courses.py` | Course routing; course list lives in `courses.txt` (gitignored, per-machine) |
| `rebuild.py`, `textbook_index.py` | Re-grounding of `llm-expanded` notes once a textbook is indexed |
| `audit.py`, `coverage.py`, `search.py`, `embeddings.py`, `anki_sync.py` | Post-run tools; embeddings/search are optional |
| `bin/secondbrain-ingest` | Legacy timer wrapper around `backfill.py`; no-ops when nothing is unprocessed |
| `backfill/test_ocr_reliability.py` | 13 mocked-model regression tests (pytest; dev-only dep, not in requirements.txt) |

## The OCR verification ladder — and the evidence behind each decision

The ladder exists because a single transcription pass cannot tell you what it
failed to capture. Each rule below was adopted after observing a concrete
failure, not by design a priori.

1. **R0 pre-filters (no model).** Pixel-verified blank pages are skipped;
   title-divider and image-only pages are certified by inspection. This came
   from the vault run: several slide pages are genuinely image-only, and
   re-OCRing blank pixels produced spurious "empty page" flags. (See vault
   commit `8cfb2f9`: repeated mirrored ACK labels on a CN slide diagram
   tripped the loop detector — a false positive, cleared by pixel
   verification.)

2. **R1 local OCR (Ollama `glm-ocr`).** Every page, ~5s/page, free.

3. **Coverage is the only completeness test; `done_reason` is ignored.**
   Observed: glm-ocr's 4096-token context fills with the page image itself, so
   `done_reason="length"` fires even on a verbatim-complete 2,770-char page.
   Treating `length` as truncation caused spurious aborts. Coverage =
   count-aware (multiset) token recall against the PDF's own text layer, with
   a unicode-fold normalizer. Sparse references (<40 tokens) yield coverage
   `None` = *unverified*, never silently accepted.

4. **`COV_ACCEPT = 0.60`, not 0.75.** The original calibration used 0.75;
   on slide-sized text that flagged 6/30 pages, most false positives.
   0.60 matched human judgment on the calibration set. (History in the
   `glm_ocr.py` comment and `OCR_HANDOFF.md`.)

5. **dpi 200 default.** At dpi 250 the rendered image consumed so much of the
   4096-token context that output truncated even on near-empty pages. Post-fix
   live spot-checks: p244 recall 0.65 (style-mismatch false negative — fails
   safe), p121 recall 0.98, p116 recall 0.81. Pages that previously aborted
   now pass.

6. **R3 escalation (z.ai GLM vision).** Pages that are empty, degraded, or
   below 0.60 coverage are re-transcribed in the cloud. Both transcripts are
   kept; higher verified coverage wins. On text-layer-free pages, two
   independent transcriptions overlapping near-fully *is* the completeness
   evidence.

7. **Arbitration (Gemini).** Disagreement below threshold escalates to Gemini —
   a different model family than both GLM transcribers, so the arbiter shares
   no correlated blind spots. Its transcript is adopted as verified. Only pages
   where every provider fails keep an honest `review:` flag.

8. **Reason taxonomy.** `repair:` = provenance-only (loop-cut with verified
   repeated block, split applied, fence-line removal — cosmetic); `review:` =
   unresolved condition (low coverage, empty, piece failed, unverified).
   `_assessment_flags` promotes only `review:` reasons, so repairs don't flood
   the flag list. `degraded = review: OR substantive repair (split/loop-cut)`
   — and it is `degraded`, not review flags, that drives arbitration.

9. **Split accountability.** Splits happen only on a verified repeat-guard
   (identified from the response body), max depth 2 (quarters). Auth/model
   errors are re-raised; connection errors get bounded retries then
   `OcrUnavailable` — no recursion against a downed server. Failed pieces
   become `review: split piece N produced no text`.

10. **Calibration (30 stratified pages, glm-5.3-flash as R3):** per-stratum
    recall — prose 0.94–0.99; EML math 0.66–0.96; CN slides 0.76–0.95.
    Flag rate 3/30 @0.70 threshold, 6/30 @0.80. 29/30 escalated pre-dpi-fix
    (inflated by the truncation bug, now fixed). Median 30s/page.
    Extrapolated corpus: ~700–900 OCR'd pages, ~15–35 flagged pages, clustered
    in math-heavy decks.

## Reliability engineering

- **Cache v2** (`backfill/transcripts/`): envelope `{version, page_count,
  model, dpi, source{name,size,mtime}}` + per-page assessments (text,
  coverage, reasons, source). Identity or page-count mismatch → retranscribe.
  Legacy v1 string caches migrate, marked unverified. Atomic writes
  (tmp + `os.replace`). This is what makes re-runs cheap and resume safe.
- **Checkpointing**: `backfill/done.json` records per-doc completion; a killed
  run picks up where it stopped. `done.json`, transcripts, and `errors.log`
  are gitignored machine-local state.
- **Per-doc vault commits**: every document lands as its own commit in the
  vault repo, so any questionable output is individually revertible.
- **Tests**: `backfill/test_ocr_reliability.py` — 13 mocked tests covering the
  repeat-guard/split/recover path, degraded derivation, assessment flags, and
  cache migration. 13/13 passing. Run:
  `PYTHONPATH=. SECONDBRAIN_VAULT=/tmp/nothing .venv/bin/python -m pytest backfill/test_ocr_reliability.py -q`
- **VRAM discipline**: every Ollama request carries `keep_alive="1h"`; the
  model loads once via `warmup()` at run start and is explicitly unloaded in
  `ingest.py`'s `try/finally` — one load per run, VRAM released after.
- **Failure transparency**: quota exhaustion on any provider fails over its
  chain and logs to `backfill/errors.log`; nothing silently degrades.

## Operations

- **Automated**: `~/.config/systemd/user/backfill.service` runs
  `backfill.py` against `SECONDBRAIN_VAULT`; no-ops instantly when
  `done.json` shows nothing unprocessed.
- **Manual**: same command; caches make re-runs cheap.
- **Post-run**: `bin/flag_audit.py` (verify every loop-flagged page) and
  `bin/repair_disagreements.py` (arbitrate disagreement pages in caches);
  both update caches and print docs to requeue.
- **Rollback story**: vault docs — per-doc git commits; code — ff-only merges
  keep `master@{n}` clean; provider migration — `pre-zai-migration` tag;
  backfill removal — `pre-backfill-removal` tag; run state — machine-local,
  deletable.

## Known gaps and deliberate limitations

- **Ingest path is not guarded by the test suite.** The 13 tests cover the
  backfill-era OCR/assessment/cache code; `ingest.py`'s call sites were
  verified by LSP pass and one /tmp smoke, but nothing automated runs them.
- **TCOM**: course exists, no textbook indexed yet — every TCOM note is
  general-knowledge and flagged until a textbook lands in `00-Inbox-Sources`.
- **Review-flag backlog**: sustained use produces a trickle of `review:` pages
  and `[!note] Expanded from general knowledge` markers that need a triage
  habit after each ingest.
- **The `backfill/` driver and its state are gitignored** (treated as
  machine-local run artifacts per the merge plan). `OCR_HANDOFF.md` is the
  engineering log; this file is the durable record of its conclusions.
- `backfill/OCR_HANDOFF.md` predates the final threshold change (it says
  `COV_ACCEPT = 0.75`; the code settled at 0.60 — see §4 above).

## Explicit non-goals

- **Semantic dedupe / embeddings are off by default.** The local embedder was
  removed; dedupe is title-exact. Opting in (`EMBEDDING_PROVIDER=gemini`)
  reuses key rotation but eats filing quota. Revisit if title-only dedupe
  produces false-negative duplicates.
- **No cross-machine generality.** Single-machine personal tool: local paths,
  one GPU, per-machine `courses.txt`.
- **No silent degradation anywhere**: every unresolved condition becomes a
  visible flag with the exact pages listed.
