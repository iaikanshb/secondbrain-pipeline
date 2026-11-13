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
    try:
        with open(env_path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError as exc:
        raise RuntimeError(
            f"cannot read .env: {type(exc).__name__}") from exc
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip()


_load_dotenv()

VAULT = os.path.expanduser(
    # V2 default vault (teaching policy v2 build). The pre-V2 vault at
    # ~/Documents/second-brain is a read-only archive, never written.
    os.environ.get("SECONDBRAIN_VAULT", "~/Documents/second-brain-v2")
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

# Textbook grounding index (textbook_index.py). Two files with very
# different durability contracts:
#
#   TEXTBOOK_DB -- the SQLite FTS5 index itself. A local cache: rides along
#   on the vault sync but is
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


# ==========================================================================
# CLOUD AI — THE ONE PLACE the model lane is configured.
#
# Every model call in this pipeline (page analysis, note authoring, the
# SUPPORTED gate, repair, spine structuring, concept linking) resolves its
# endpoint, model, keys, timeouts and failure policy from this block.  No
# other module may pin a model of its own: changing what the vault is built
# with is one edit here.  USER DECISION (2026-11-11): one model, free
# Google AI Studio keys, rotated; there is no paid lane.
# ==========================================================================

# WHERE: the AI Studio generateContent surface. {model} and {key} are the
# only substitutions; the same template serves every rotated key.
AI_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent?key={key}"
)
AI_COUNT_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:countTokens"
)

# WHAT: the single pinned model for every generated artifact.
AI_MODEL = "gemini-4-hydrogen"

# Strict pinning: no alias tags, no fallback models.
AI_MODEL_FALLBACKS: list[str] = []

# WHICH KEYS: the primary key comes from GEMINI_API_KEY in the environment;
# the first existing file here adds the rotation keys (one per line, '#'#
# comments allowed). Local and gitignored -- never committed.
AI_KEY_FILES = (
    os.path.join(PROJECT_ROOT, "gemini-keys.txt"),
    os.path.join(PROJECT_ROOT, "gemini_keys.txt"),
)

# HOW: bounded retries, per (key, model) cooldowns, and the 503 breaker.
AI_COOLDOWN_FILE = os.path.join(PROJECT_ROOT, "key_cooldowns.json")
AI_LEDGER_FILE = os.environ.get(
    "REQUEST_LEDGER_PATH",
    os.path.join(PROJECT_ROOT, "logs", "request_ledger.jsonl"))
AI_TIMEOUT_S = 90
AI_ATTEMPT_HEADROOM = 3      # attempts = len(keys) + this
AI_BREAKER_THRESHOLD = 4     # consecutive 503s before a tag counts as down
AI_BREAKER_BASE_S = 120.0
AI_BREAKER_CAP_S = 900.0
AI_RETRY_BASE_S = 5.0        # 429 without RetryInfo: base * (attempt + 1)

# The creation/text failover chain (providers.py) and the second provider's
# model. z.ai is only ever reached through that chain.
AI_PROVIDER_CHAIN = {"creation": ("gemini", "zai")}
AI_TEXT_MODEL = "glm-5.3-flash"

# Compatibility aliases: the names every existing call site already uses.
# They ARE the block above -- never edit them, edit AI_* instead.
GEMINI_MODEL = AI_MODEL
GEMINI_MODEL_FALLBACKS = AI_MODEL_FALLBACKS
GEMINI_URL = AI_ENDPOINT

# Set at runtime by the authoring lane when the keys live in the rotation
# file instead of the environment. Declared so the assignment is a known
# module attribute.
GEMINI_API_KEY = ""

# A page's extracted text layer shorter than this is treated as "no real
# text layer" (scanned/handwritten) rather than "typed page with little
# text" -- short enough not to misclassify a sparse typed page (e.g. a
# title page), long enough that OCR garbage/noise doesn't pass for text.
TEXT_LAYER_MIN_CHARS = 20


# Extra Gemini API keys (separate Google Cloud projects) for rate-limit
# rotation, one per line. Kept as a local, gitignored file dedicated to
# this project rather than shared with anything else. Optional: fine for
# this to not exist.
# Rotation keys are configured once, in AI_KEY_FILES above.
EXTRA_GEMINI_KEYS_FILES = AI_KEY_FILES

def load_gemini_keys() -> list[str]:
    """Load the primary key from the environment, plus the first available
    local rotation-key file. Free AI Studio keys only -- there is no paid
    lane to append, and nothing to opt into."""
    keys = []
    primary_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if primary_key:
        keys.append(primary_key)

    for keys_file in EXTRA_GEMINI_KEYS_FILES:
        if not os.path.exists(keys_file):
            continue
        try:
            with open(keys_file) as f:
                keys += [line.strip() for line in f
                         if line.strip() and not line.startswith("#")]
        except OSError as exc:
            raise RuntimeError(
                "cannot read the Gemini rotation-key file "
                f"{os.path.basename(keys_file)}: {type(exc).__name__}"
            ) from exc
        break

    keys = list(dict.fromkeys(keys))
    if not keys:
        raise RuntimeError(
            "No Gemini API key configured. Set GEMINI_API_KEY or add "
            "gemini-keys.txt (legacy: gemini_keys.txt)."
        )
    return keys
