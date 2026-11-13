import os

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv() -> None:
    """Auto-loads .env if present, without overriding anything already set
    in the real environment -- explicit `set -a; source .env; set +a` (as
    documented in the README) still works exactly as before and takes
    precedence. This exists so interactive one-off scripts (e.g. search.py)
    don't need manual sourcing every session; the systemd timer loads the
    same file via its own EnvironmentFile= directive instead."""
    env_path = os.path.join(PROJECT_ROOT, ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key and key not in os.environ:
                os.environ[key] = value.strip()


_load_dotenv()

VAULT = os.path.expanduser(
    os.environ.get("SECONDBRAIN_VAULT", "~/Documents/second-brain")
)
# Two drop zones, not one -- which folder a file lands in decides how it's
# processed, not a page-count guess. A long lecture deck is still a lecture,
# even well past a naive page-count heuristic; a short research paper is
# still a grounding source. Explicit beats inferred.
INBOX_LECTURES = os.path.join(VAULT, "00-Inbox-Lectures")
INBOX_SOURCES = os.path.join(VAULT, "00-Inbox-Sources")
NOTES = os.path.join(VAULT, "01-Notes")
RESOURCES = os.path.join(VAULT, "02-Resources")
ATTACHMENTS = os.path.join(VAULT, "03-Attachments")
PRACTICE = os.path.join(VAULT, "04-Practice")
# One MOC per source lecture (narrated links to the topic notes it produced)
# plus one rolled-up MOC per course -- the actual "read this to study" entry
# points, additive on top of the atomic/topic note layer, not a replacement.
MOCS = os.path.join(VAULT, "05-MOCs")
# Anki-importable front\tback TSV, one file per course, appended to per
# lecture -- retrieval practice piggybacks on Anki's own scheduler instead
# of this project reimplementing spaced repetition.
FLASHCARDS = os.path.join(VAULT, "06-Flashcards")

# Textbook grounding index (textbook_index.py). Two files with very
# different durability contracts:
#
#   TEXTBOOK_DB -- the SQLite FTS5 index itself. A local cache: rides along
#   on the vault sync (same reasoning as EMBEDDINGS_DB below) but is
#   gitignored -- rebuilding it from the archived sources in 02-Resources/
#   is pure local extraction, so there's nothing worth committing.
#
#   TEXTBOOK_MANIFEST -- the small, git-COMMITTED record of every source
#   that has ever been indexed ({filename: {course, pages}}). This is what
#   makes the cache recoverable: the DB can vanish (repo regeneration, a
#   lost file -- both confirmed live) without anything in git noticing,
#   and an empty DB used to silently degrade every filing decision to
#   "no source for this course". Now textbook_index.self_heal() rebuilds
#   anything missing from the manifest, and backfill.py runs
#   index_textbook() as part of every filing pass.
TEXTBOOK_DB = os.path.join(VAULT, ".textbook_index.db")
TEXTBOOK_MANIFEST = os.path.join(VAULT, ".textbook_manifest.json")
# Pre-2026-09-01 location (project root, gitignored): migrated into the
# vault on first self_heal() after this change.
LEGACY_TEXTBOOK_DB = os.path.join(PROJECT_ROOT, "textbook_index.db")

# Legacy of the removed ingest timer: a file that failed MAX_FILE_FAILURES
# times in a row was held out of the retry queue instead of being retried
# every tick forever. backfill.py now handles failures by checkpointing to
# backfill/done.json + errors.log and moving on, so this is kept only for
# backward compatibility of the state file.
MAX_FILE_FAILURES = 3
FAILURE_STATE_FILE = os.path.join(PROJECT_ROOT, "ingest_failures.json")

# Optional semantic layer (search.py, dedupe.py's second candidate pass).
# Two provider modes, both opt-in -- with neither configured, every
# embeddings.py function is a no-op and the vault behaves exactly as it
# did before this existed:
#
#   openai_compatible (default once EMBEDDING_URL is set) -- any endpoint
#   that answers POST <url> {"input": "..."} the way /v1/embeddings does:
#   a local llama.cpp/Ollama server, a cloud provider, anything.
#
#   gemini (EMBEDDING_PROVIDER=gemini) -- no local server or separate
#   account needed: reuses the exact same GEMINI_API_KEY / key-rotation
#   already required for the rest of the pipeline, via gemini_client's
#   embed_call(). The zero-extra-setup option for anyone without a local
#   embedding server. Deliberately NOT the default even when a Gemini key
#   is already configured (which is everyone) -- opting into it must be
#   explicit, since it adds real load to the same free-tier quota the
#   filing pipeline depends on.
EMBEDDING_PROVIDER = os.environ.get("EMBEDDING_PROVIDER", "openai_compatible").strip().lower()
EMBEDDING_URL = os.environ.get("EMBEDDING_URL", "")
EMBEDDING_API_KEY = os.environ.get("EMBEDDING_API_KEY", "")
# Lives inside the vault itself (VAULT, not PROJECT_ROOT) so it rides
# along on the same sync as everything else -- built only on whichever
# machine runs ingest.py, read from any machine that has the vault.
EMBEDDINGS_DB = os.path.join(VAULT, ".embeddings.db")

# USER DECISION (22 October 2026): use gemini-flash-latest for EVERY key.
# No other model tag is used in this lane -- not gemini-flash-lite-latest,
# not the 3.x tags. Quota is tracked per (key, model): on 22 October the
# flash-lite bucket was exhausted across all six rotation keys (ledger:
# six distinct key_ids, 429 each), while gemini-flash-latest answered 429
# on the one key tried before the ledger's own attempt ceiling stopped the
# rotation -- so the tag is live and its bucket is a SEPARATE one. Keeping
# one tag means every key is tried against the same bucket, and the
# rotation is not diluted across tags whose buckets are already dry.
GEMINI_MODEL = "gemini-3.8-flash"

# Set at runtime by the authoring lane when the free keys live in the
# rotation file instead of the environment. Declared here so the
# assignment is a known module attribute.
GEMINI_API_KEY = ""

# Strict model pinning: ONLY gemini-3.8-flash is permitted across both
# AI Studio rotation keys and Vertex AI ADC spillover. No 3.5, no 3.7.
GEMINI_MODEL_FALLBACKS: list[str] = []

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent?key={key}"
)

# A page's extracted text layer shorter than this is treated as "no real
# text layer" (scanned/handwritten) rather than "typed page with little
# text" -- short enough not to misclassify a sparse typed page (e.g. a
# title page), long enough that OCR garbage/noise doesn't pass for text.
TEXT_LAYER_MIN_CHARS = 20


# Extra Gemini API keys (separate Google Cloud projects) for rate-limit
# rotation, one per line. Kept as a local, gitignored file dedicated to
# this project rather than shared with anything else. Optional: fine for
# this to not exist.
EXTRA_GEMINI_KEYS_FILES = (
    os.path.join(PROJECT_ROOT, "gemini-keys.txt"),
    os.path.join(PROJECT_ROOT, "gemini_keys.txt"),
)

# Vertex AI ADC OAuth spillover configuration (money-saving free-first,
# sticky-key, zero-thinking, $15.00 hard spend cap).
VERTEX_ADC_PATH = os.path.expanduser(
    os.environ.get(
        "VERTEX_ADC_PATH",
        "~/.config/gcloud/application_default_credentials.json",
    )
)
VERTEX_PROJECT = os.environ.get(
    "VERTEX_PROJECT", "project-5eec3106-c490-4fa0-98f"
)
VERTEX_LOCATION = os.environ.get("VERTEX_LOCATION", "global")
VERTEX_SENTINEL = "vertex:adc"
VERTEX_MODEL_MAP: dict[str, str] = {
    "gemini-flash-latest": "gemini-3.8-flash",
    "gemini-3.8-flash": "gemini-3.8-flash",
    "gemini-flash-lite-latest": "gemini-3.8-flash",
}
VERTEX_SPEND_CAP_USD = float(os.environ.get("VERTEX_SPEND_CAP_USD", "15.0"))


def has_vertex_adc() -> bool:
    """True when a valid Google Cloud ADC file exists on disk."""
    if os.environ.get("SECONDBRAIN_DISABLE_VERTEX", "").strip() == "1":
        return False
    return os.path.isfile(VERTEX_ADC_PATH)


def load_gemini_keys(include_vertex: bool = False) -> list[str]:
    """Load the primary key from the environment, plus the first available
    local rotation-key file. When include_vertex=True and ADC credentials
    exist, appends VERTEX_SENTINEL at the end so free keys are tried first."""
    keys = []
    primary_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if primary_key:
        keys.append(primary_key)

    for keys_file in EXTRA_GEMINI_KEYS_FILES:
        if not os.path.exists(keys_file):
            continue
        with open(keys_file) as f:
            keys += [line.strip() for line in f if line.strip() and not line.startswith("#")]
        break

    # The paid Vertex ADC lane is opt-in per run: SECONDBRAIN_ALLOW_VERTEX=1
    # (or SECONDBRAIN_VERTEX_FIRST=1 during the 2026-10 build). With neither
    # set, the pipeline runs on the free AI Studio keys alone -- by design,
    # per the user's standing rule that the completed vault must sustain
    # itself without paid calls.
    vertex_allowed = os.environ.get(
        "SECONDBRAIN_ALLOW_VERTEX",
        os.environ.get("SECONDBRAIN_VERTEX_FIRST", "0")) == "1"
    if include_vertex and vertex_allowed and has_vertex_adc():
        keys.append(VERTEX_SENTINEL)

    keys = list(dict.fromkeys(keys))
    if not keys:
        raise RuntimeError(
            "No Gemini API key configured. Set GEMINI_API_KEY or add "
            "gemini-keys.txt (legacy: gemini_keys.txt)."
        )
    return keys
