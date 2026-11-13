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
- **Teaching policy v2** ([docs/TEACHING_POLICY_V2.md](docs/TEACHING_POLICY_V2.md)):
  notes answer *why*, figures teach how to read them, worked examples
  are concrete, textbook passages are cited inline
  (`MMDS.pdf p.212`).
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
| `textbook_index.py` | textbook retrieval index |
| `verify_authored_contract.py` | deterministic contract gate |
| `vault_staging.py` / `protected_route.py` | staged, journaled vault writes |
| `docs/` | policies, course catalog, pass records, readiness report |

## Tests

```bash
REQUEST_LEDGER_PATH=$(mktemp) PYTHONPATH=. .venv/bin/python -m unittest \
    discover -s tests -t tests
```

715 offline tests; provider-touching code is injected/mocked so the
suite needs no keys. The ledger override keeps the suite off the real
`logs/request_ledger.jsonl`: the tests record attempts, so two runs
inside one hour would trip the failed-attempt ceiling on the second. The slower backfill driver tests live in
`tests/backfill/` and are run explicitly:

```bash
PYTHONPATH=. .venv/bin/python -m unittest tests.backfill.test_build_course_v2
```
