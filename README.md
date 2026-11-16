# Second Brain Pipeline (V2)

Turns lecture PDFs into a **teaching-grade Obsidian vault**: notes that
explain mechanisms (not slide summaries), verified against the source
pages, grounded in your course textbooks, and cross-linked by
model-judged concept links.

```
PDF deck ──► page analysis ──► teaching notes ──► SUPPORTED gate
                     │                │                │
                     │                ▼                ▼
                     │         repair rounds    contract gate
                     │                                │
                     ▼                                ▼
              textbook index  ──────────────►  publish + concept links
                                                     │
                                                     ▼
                                     bridge notes + concept index + MOCs
```

## What the pipeline guarantees

- **Page truth**: every note is judged against the original page *image*
  by the assessor; a note publishes only when all its pages are
  `SUPPORTED`. Repairs are capped and re-assessed.
- **Teaching policy v3** ([docs/TEACHING_POLICY_V3.md](docs/TEACHING_POLICY_V3.md)):
  theory-first concept notes — the unit of teaching is the concept from the
  course's theory spine, not the slide page, and every taught page is
  coverage-audited into exactly one concept. Slides are evidence. The
  per-slide policy v2
  ([docs/TEACHING_POLICY_V2.md](docs/TEACHING_POLICY_V2.md)) is kept as
  history and still drives the per-page lane.
- **Contract gate** ([verify_authored_contract.py](verify_authored_contract.py)):
  required sections, named sources, no template placeholders — all
  deterministic, no model calls.
- **Zero dangling links** at publish, enforced by audit.
- **Linking policy v2** ([docs/LINKING_POLICY_V2.md](docs/LINKING_POLICY_V2.md)):
  note-to-note links are proposed by the model with written reasons and
  must survive an independent audit judgment. No string matching, no
  similarity heuristics. Every decision (including rejections) is in the
  vault's `linking/` registry.
- **Model discipline**: one entry point, one model. `config.py`'s
  `CLOUD AI` block is the only place the endpoint, model, key files,
  timeouts and retry/breaker policy are set; every client and lane reads
  `AI_MODEL` from there and nothing else pins a model. The lane runs on
  the free Gemini API keys, rotated on 429/503. There is no paid lane and
  no spend cap: nothing to opt into. When the free quota is dry the work
  stays undone and retryable.

## Setup

```bash
git clone https://github.com/iaikanshb/secondbrain-pipeline.git
cd secondbrain-pipeline
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env          # point GEMINI_KEYS_FILE at your key file
# free Gemini API keys, one per line:
echo "AIza..." > <your-keys-file>
```

Vault defaults (overridable via env):

| Env | Default | Purpose |
|---|---|---|
| `SECONDBRAIN_VAULT` | `~/Documents/second-brain-v2` | the output vault |
| `SECONDBRAIN_V2_RESOURCES` | `$VAULT/02-Resources` | drop PDFs here |
| `COURSE_AREA` | `~/.local/state/.../whole-course` | per-course work area |

Register the course in [docs/COURSES_V2.json](docs/COURSES_V2.json)
(decks, textbook, readings, practice), then:

```bash
bin/secondbrain-build CMM        # analysis → notes → gates → publish → links
```

Two lanes share the gates and the vault:

```bash
# V3, the current lane: concepts from the theory spine
backfill/build_course_concepts.py --course CMM
backfill/finish_publish.py CMM      # publish what a stalled run left behind
backfill/finish_course.py CMM       # figures, polish, MOCs, connections

# V2, the per-page lane: one note per slide page; also builds the page-truth
# caches the concept lane seeds from
bin/secondbrain-build CMM
```

The concept lane seeds page-truth caches from the v2 area at zero model
cost, clusters every page into 25-45 concepts, fails the build unless every
taught page is assigned, and then reuses the per-page SUPPORTED gate, capped
repairs, publish, enrichment and concept linking.

Resumable by construction: reruns make **zero** model calls for work
already done (`done.json`, `prose-authored.json`, the linking registry).
Textbooks are indexed for retrieval grounding — never page-authored.

## Layout

| Path | Purpose |
|---|---|
| `whole_course.py` | page analysis over deck manifests |
| `author_prose_notes.py` / `repair_prose_notes.py` | teaching-note authoring + capped repairs |
| `assess_prose_notes.py` / `slice_assess.py` | the SUPPORTED gate (page-image assessor) |
| `backfill/build_course_v2.py` | the driver: stage → gates → publish per course |
| `concept_linking.py` | model-judged linking (map/canon/join/judge/audit/inject) |
| `backfill/build_course_concepts.py` | V3 driver: seed → spine → audit → author → gates → publish |
| `build_spine.py` / `coverage_audit.py` | theory spine per course; every page assigned exactly once |
| `author_concepts.py` | one theory-first note per concept |
| `backfill/finish_course.py` / `finish_publish.py` | vault-side finishing passes |
| `textbook_index.py` | textbook retrieval index |
| `verify_authored_contract.py` | deterministic contract gate |
| `vault_staging.py` / `protected_route.py` | staged, journaled vault writes |
| `docs/` | course catalog + policies (a real run writes its pass record there) |
