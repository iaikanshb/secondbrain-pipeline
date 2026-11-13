# OCR HANDOFF — post-compaction context (2026-09-19)

## What this is
Full-spec reliability patch for the OCR verify/ladder, per external review of
`183e9f4`. Branch: `backfill`. Owner this session: pi pane (secondbrain-pipeline).
The home pane owns nothing here and stays off glm_ocr/ocr/ground_ocr/backfill/
filing/ingest/extract until we report done.

## Final architecture decisions and WHY
1. **Coverage is the only completeness test.** glm-ocr's 4096-token context
   fills with the page image itself → `done_reason="length"` fires even on
   complete output (observed 2,770-char verbatim-complete page with `length`).
   done_reason is captured as `_reason` and IGNORED. Coverage = count-aware
   (multiset) token recall vs text layer, unicode-fold normalizer (`_fold`).
   `COV_ACCEPT = 0.75`; coverage None = unverified (sparse ref <40 tokens) —
   never replaced by length.
2. **dpi 200 default** — at 250 the image eats so much context output
   truncates near-empty.
3. **Reason taxonomy**: `repair:` = provenance (loop-cut w/ verified repeated
   block, split applied, fence-line removal — cosmetic, does not degrade);
   `review:` = unresolved condition (low coverage, empty, piece failed,
   ocr unavailable, unverified). `degraded = review: OR substantive repair:
   (split/loop-cut, NOT fence)` — degraded drives arbitration, not review flags.
4. **Split accountability**: split ONLY on verified repeat-guard (identified
   from response body "token repeat limit"); max depth 2 (quarters);
   never on auth/model errors (re-raised) or conn errors (bounded retry
   `_CONN_RETRIES=2` then `OcrUnavailable` — no recursion on downed server);
   failed pieces recorded as `review: split piece N produced no text`.
5. **Backfill ladder** (`_page_transcript`): local (R1/R2) → flash (R3) when
   local empty/unresolved/low-coverage → keep higher verified coverage;
   both-None → length tiebreak only, recorded unverified. R4 = review flags
   from `_assessment_flags` (below-threshold enters flags regardless of
   length; unverified labelled as such).
6. **Cache v2** (`_full_transcript`): envelope {version:2, page_count, model,
   dpi, source{name,size,mtime}} + assessments (text+coverage+reasons+source).
   Identity mismatch or page-count mismatch → retranscribe. Legacy v1 string
   lists → migrated, marked unverified. Atomic writes (tmp+os.replace).

## 30-page calibration numbers (pre-this-patch, glm-5.3-flash as R3)
Per-stratum recall: prose 0.94-0.99; eml-math 0.66-0.96; cn-slides 0.76-0.95.
Flag rate: 3/30 @0.70, 3/30 @0.75, 6/30 @0.80. Escalations 29/30 (pre-dpi-fix,
inflated by the context-truncation bug now fixed). Median 30s/page.
Estimated corpus: ~35 lecture/practice PDFs, ~700-900 OCR'd pages; guess 15-35
flagged pages, ~10-15 docs, flags cluster in math decks.

## Live spot-checks (post-fix): p244 2770ch rec 0.65 (style-mismatch FN, safe
direction), p121 4398ch rec 0.98, p116 3885ch rec 0.81 — old aborts now pass.

## File-by-file ownership / state
- `glm_ocr.py` — REWRITTEN (OcrResult dataclass, conservative cleanup w/
  `_repeat_block_start`, `_repeat_guard_aborted`, `OcrUnavailable`,
  `_ocr_attempt` retry, `_ocr_clip`/`_ocr_split` rewritten, `OcrResult.raw`
  kept when cleanup fired). CLEAN per pyright/ast-grep.
- `ocr.py` L104-110, `ground_ocr.py` L82-88 — call sites adapted to OcrResult
  attrs. Full LSP: confirmed clean.
- `backfill/backfill.py` — `_page_transcript`→assessment dict, `_assessment_flags`,
  `_cache_v2`/`_cache_current`/`_save_cache`, `_full_transcript` v2+legacy.
  Full LSP: confirmed clean.
- `backfill/test_ocr_reliability.py` — 13 mocked tests. 12 PASS, 1 FAIL
  (test_repeat_guard_splits_and_recovers): two fixes just applied but NOT yet
  re-run — (a) `_finalize` degraded derivation rewrite, (b) test now checks
  `stitched >= 0.95` + `degraded True` + repair reason present. RERUN FIRST.

## Commands
- Tests: `cd ~/secondbrain-pipeline && PYTHONPATH=. SECONDBRAIN_VAULT=/tmp/nothing .venv/bin/python -m pytest backfill/test_ocr_reliability.py -q --tb=short`
- Pytest installed in .venv (dev-only; NOT in requirements.txt).
- Calibration rerun: see git history of this file... script was inline heredoc;
  regenerate from session log if needed (30 stratified pages: EML
  [244,116,250,115,237,267,74,243,121,118], CN_L6/L7/Assignment first 4 each,
  CMM_Book 40..400 step 40).

## Todos (remaining)
1. [DONE 2026-09-19] pytest: 13/13 pass.
2. [DONE] LSP pass on all three files: 0 diagnostics.
3. [DONE] Commit d690319 (includes the two final fixes; tree clean).
4. [DONE] Reported to user. Live smoke pending — coordinate with codex first.
5. Pending: pane's lecture-path smoke → full backfill run → post-run migration
   (R3→z.ai, filing→Gemini, sweep ollama-cloud code) per AGENTS.md.

(Original list)
4. Report diff+tests+limitations to user; do NOT run ingestion/backfill/wipe
   against the real vault; live smoke only after coordinating with the
   glmocr-vs-ovisocr2 tester (codex) — their test finished earlier today.
5. Then: pane's lecture-path smoke → full backfill run → post-run migration
   (R3→z.ai, filing→Gemini, sweep ollama-cloud code) per AGENTS.md.

## Gotchas
- Pyright stale cross-file index gave false "not iterable"/"unknown attr"
  errors on ocr.py/ground_ocr.py/backfill attrs — full LSP probes confirmed
  clean; don't chase them.
- `_assessment_flags` only promotes `review:` reasons (repairs must not flood).
- pytest fixtures: `backfill.pymupdf` doesn't exist (function-local import) —
  patch global `pymupdf.open`.
- LONG_REF ends with a space; cleanup strips — compare against `.strip()`.
