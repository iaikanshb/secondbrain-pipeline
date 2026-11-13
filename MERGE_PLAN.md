# Merge Plan: `backfill` → `master` (one-shot catch-up → sustained pipeline)

Status: DRAFT — gate on Phase 0. Owner: user. Agent pane supervises the run.
Baseline: backfill branch @ `5548a65` (course-aware doc ordering) + agent fixes
(warmup/unload `e5f14f8`, cache v2, manifest/course corrections).

---

## Phase 0 — Gate on the run (hard precondition)

No merge until:

1. Full backfill run completes against the real vault
   (`SECONDBRAIN_VAULT=/home/iaikansh/Documents/second-brain`).
2. Spot-check 3 docs minimum:
   - one CN math-heavy deck (check LaTeX, equation OCR, flash R3 escalations)
   - one prose deck (check grounding citations `(see Kurose, p.N)` vs
     general-knowledge fallback flags)
   - one practice/assignment doc (check flashcard generation)
3. Review-flag triage preview: count `review:` pages across the run
   (`grep -c review backfill/errors.log` + vault `[!note]` markers). Know the
   backlog size before merging it into sustained use.

**Blast radius being protected**: ingest's systemd timer
(`secondbrain-ingest.timer`) auto-loads merged `glm_ocr.py`/`ocr.py` call sites
on its next run. A broken merge breaks every future lecture ingest, not just
this one-time backfill.

## Phase 1 — Pre-merge cleanup on `backfill` (during/after the run)

1. Delete run artifacts from the branch: `backfill_run.log`, `spotcheck.py`,
   `spotcheck_out/`, `OCR_HANDOFF.md` (post-compaction scratch). Per AGENTS.md
   backfill artifacts are disposable.
2. Machine-local state stays OUT of git: `done.json`, `transcripts/` —
   gitignore them.
3. **Keep `doc_created.json`** until Phase 4 decides its fate (see below).
4. Update `AGENTS.md` to the new truth:
   - OCR = ladder (glm local → cloud R3), coverage verification, cache v2,
     warmup/unload VRAM discipline (NOT "local-first with zai_client
     arbitration")
   - Course list lives in `courses.txt` (BDA, CN, EML, TCOM, EVS, CMM);
     `.textbook_manifest.json` courses must match it
   - Grounding-time vision OCR of cited textbook pages (filing.py) — cost
     scales with citations, not page count
5. **Ingest-path smoke test (new)**: one small PDF through `ingest.py`
   manually against a /tmp vault, verifying the merged call sites end-to-end.
   The 13/13 pytest suite is backfill-era; nothing currently guards ingest.
6. **AGENTS.md decisions to record (new)**:
   - Review-flag workflow: where flagged pages/general-knowledge notes land
     and how they get triaged (sustained-use backlog, ~15–35 pages corpus-wide
     from backfill + more per future lecture)
   - TCOM: course exists, no textbook yet — every TCOM note will be
     general-knowledge + flagged until a textbook is added to
     `00-Inbox-Sources` and the manifest
   - Embeddings/semantic layer: intentionally disabled (local embedder
     removed). Dedupe = title-exact only; semantic search = dead code. Decide:
     leave off, or opt into `EMBEDDING_PROVIDER=gemini` (reuses existing key
     rotation; eats filing quota).

## Phase 2 — Merge (trivial by design)

```
git checkout master && git merge --ff-only backfill
git push origin master
```

`--ff-only` is the safety: if anything drifted onto master meanwhile, it fails
loudly instead of creating a surprise merge commit.

## Phase 3 — Post-merge provider swap (separate cycle, as its own commit(s))

**Lean: do Phase 3 in a SEPARATE cycle after living with the vault a few days.**
Merging proven reliability work first and migrating providers second means a
z.ai regression can never contaminate the OCR improvements in a bisect.

1. `git tag pre-zai-migration` before starting (instant rollback).
2. R3 `ground_ocr` cloud path → `zai_client` (drop ollama-cloud dependency).
3. Text/JSON routing (gemini_client's ollama-cloud swap on this branch) →
   back to Gemini free tier.
4. Note: filing-time grounding OCR (`clean_page_text`) also moves local→cloud
   here — every future lecture now costs cloud calls for filing, not just
   escalations. Small volume; document it.
5. Delete backfill/ driver + state once confident (one-shot done), but KEEP:
   - `doc_created.json` (chronology record) or fold its content into AGENTS.md
   - a tagged rollback point: `git tag pre-backfill-removal`

## Phase 4 — Sustained-operation checklist (ongoing, easy to skip = will rot)

- [ ] Review-flag triage habit: after each ingest, sweep `review:` pages and
      `[!note] Expanded from general knowledge` markers.
- [ ] TCOM textbook added when course content lands → re-index sources.
- [ ] Revisit embeddings (gemini mode) if title-only dedupe produces
      false-negative duplicates.
- [ ] Watch first timer-driven ingest after merge for the keep_alive=1h /
      unload() interplay (model load added per run; VRAM released after).
- [ ] If a re-backfill is ever needed (new EVS/TCOM corpus, botched docs):
      the driver is gone per Phase 3.5 — rebuild from `pre-backfill-removal`
      tag rather than ad-hoc scripts.

---

## Rollback story at every point

| Layer | Mechanism |
|---|---|
| Vault docs | per-doc git commits — revert any single doc |
| Code | ff-only merge — master's previous state is always `master@{n}` |
| Provider migration | `pre-zai-migration` tag |
| Backfill removal | `pre-backfill-removal` tag |
| One-shot run state | `done.json`/`transcripts/` machine-local, deletable |

## Explicit non-goals

- No changes to the agent pane's supervision during Phase 0.
- No provider swap before the merge soaks (see Phase 3 lean).
- No re-running of half-started backfills: run state (`done.json`,
  `transcripts/`) is reset before any relaunch so docs reprocess cleanly.
