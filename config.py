import hashlib
import json
import os

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv() -> None:
    """Auto-loads .env if present, without overriding anything already set
    in the real environment."""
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
    os.environ.get("SECONDBRAIN_VAULT", "~/Documents/second-brain-v2")
)
INBOX_LECTURES = os.path.join(VAULT, "00-Inbox-Lectures")
INBOX_SOURCES = os.path.join(VAULT, "00-Inbox-Sources")
NOTES = os.path.join(VAULT, "01-Notes")
RESOURCES = os.path.join(VAULT, "02-Resources")
ATTACHMENTS = os.path.join(VAULT, "03-Attachments")
PRACTICE = os.path.join(VAULT, "04-Practice")
MOCS = os.path.join(VAULT, "05-MOCs")

TEXTBOOK_DB = os.path.join(VAULT, ".textbook_index.db")
TEXTBOOK_MANIFEST = os.path.join(VAULT, ".textbook_manifest.json")
LEGACY_TEXTBOOK_DB = os.path.join(PROJECT_ROOT, "textbook_index.db")

MAX_FILE_FAILURES = 3
FAILURE_STATE_FILE = os.path.join(PROJECT_ROOT, "ingest_failures.json")


# ==========================================================================
# CLOUD AI — THE ONE PLACE models, providers, keys, and quotas are configured.
#
# Allowed models (strictly 2):
#   1. gemini-4-hydrogen          (free rotating keys -> optional paid credit key + Batch 50% off)
#   2. opencode-go/deepseek-v4.1-flash (1017; vision + fast text; low/high/max only)
#
# All z.ai / glm dependencies are retired.
# ==========================================================================

# Header-auth Gemini endpoints (key sent via x-goog-api-key header, NEVER in URL).
AI_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent"
)
AI_COUNT_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:countTokens"
)
AI_BATCH_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:batchGenerateContent"
)
AI_FILES_UPLOAD_ENDPOINT = (
    "https://generativelanguage.googleapis.com/upload/v1beta/files"
)
AI_BASE_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta"

# OpenCode Go OpenAI-compatible endpoint (strictly deepseek-v4.1-flash).
OPENCODE_GO_ENDPOINT = "https://opencode.ai/inference/go/openai/v1/chat/completions"
OPENCODE_GO_MODEL = "deepseek-v4.1-flash"
OPENCODE_GO_AUTH_FILE = os.path.expanduser("~/.pi/agent/auth.json")

# Pinned Gemini model (strictly gemini-4-hydrogen; no 3.8-flash).
AI_MODEL = "gemini-4-hydrogen"
AI_MODEL_FALLBACKS: list[str] = []

# Free rotating AI Studio keys (one per line, '#' comments allowed; gitignored).
AI_KEY_FILES = (
    os.path.join(PROJECT_ROOT, "gemini-keys.txt"),
    os.path.join(PROJECT_ROOT, "gemini_keys.txt"),
)

# Ledger, cooldowns, timeouts, and smart overnight free-key quota scheduling.
AI_COOLDOWN_FILE = os.path.join(PROJECT_ROOT, "key_cooldowns.json")
AI_LEDGER_FILE = os.environ.get(
    "REQUEST_LEDGER_PATH",
    os.path.join(PROJECT_ROOT, "logs", "request_ledger.jsonl"),
)
AI_TIMEOUT_S = 120
AI_ATTEMPT_HEADROOM = 3       # attempts = len(keys) + this
AI_BREAKER_THRESHOLD = 4      # consecutive 503s before a model lane opens
AI_BREAKER_BASE_S = 120.0
AI_BREAKER_CAP_S = 900.0
AI_RETRY_BASE_S = 5.0         # 429 without RetryInfo: base * (attempt + 1)

# Smart free-key RPM pacing (overnight-friendly: wait out short RPM cooldowns
# up to AI_FREE_WAIT_MAX_S rather than burning paid credits on a 30s blip).
AI_FREE_WAIT_MAX_S = 180.0
AI_FREE_MIN_GAP_S = 3.0       # gentle per-key spacing to avoid burst 429s
AI_GLOBAL_MIN_GAP_S = 0.75    # global IP spacing + jitter to prevent flagging
AI_BATCH_THRESHOLD = 40       # auto-batch threshold when paid batch is enabled

# Paid credit key budget ceilings (also overridable in logs/request_budget.json).
# Hard-capped at Rs. 800/month (~$8.50 at ~Rs. 94/USD) with $0.50/day
# spillover pacing so monthly Google AI Pro credits last the full cycle.
AI_PAID_DEFAULT_ENABLED = False
AI_PAID_DAILY_BUDGET_USD = 0.50
AI_PAID_MONTHLY_BUDGET_USD = 8.50
AI_PAID_MONTHLY_BUDGET_INR = 800.0
AI_INR_PER_USD = 94.0

# Role-based routing table (the single place every stage resolves its lane).
ROLE_CONFIG: dict[str, dict] = {
    "vision_extract": {
        "chain": ("opencode_go", "gemini"),
        "gemini_model": AI_MODEL,
        "gemini_thinking": "LOW",
        "opencode_thinking": "low",
        "max_tokens": 16384,
        "gemini_max_tokens": 8192,
        "temperature": 0.1,
        "json_mode": True,
    },
    "vision_assess": {
        "chain": ("opencode_go", "gemini"),
        "gemini_model": AI_MODEL,
        "gemini_thinking": "MEDIUM",
        "opencode_thinking": "low",
        "max_tokens": 16384,
        "gemini_max_tokens": 8192,
        "temperature": 0.1,
        "json_mode": True,
    },
    "author_heavy": {
        "chain": ("gemini", "opencode_go"),
        "gemini_model": AI_MODEL,
        "gemini_thinking": "MEDIUM",
        "opencode_thinking": "max",
        "max_tokens": 24576,
        "gemini_max_tokens": 16384,
        "temperature": 0.2,
        "json_mode": False,
    },
    "plan_deep": {
        "chain": ("gemini", "opencode_go"),
        "gemini_model": AI_MODEL,
        "gemini_thinking": "HIGH",
        "opencode_thinking": "max",
        "max_tokens": 24576,
        "gemini_max_tokens": 16384,
        "temperature": 0.2,
        "json_mode": False,
    },
    "text_fast": {
        "chain": ("opencode_go", "gemini"),
        "gemini_model": AI_MODEL,
        "gemini_thinking": "LOW",
        "opencode_thinking": "high",
        "max_tokens": 16384,
        "gemini_max_tokens": 8192,
        "temperature": 0.1,
        "json_mode": True,
    },
}

# Compatibility aliases for existing call sites.
AI_PROVIDER_CHAIN = {
    "creation": ROLE_CONFIG["author_heavy"]["chain"],
    **{k: v["chain"] for k, v in ROLE_CONFIG.items()},
}
GEMINI_MODEL = AI_MODEL
GEMINI_MODEL_FALLBACKS = AI_MODEL_FALLBACKS
GEMINI_URL = AI_ENDPOINT
GEMINI_API_KEY = ""

TEXT_LAYER_MIN_CHARS = 20
EXTRA_GEMINI_KEYS_FILES = AI_KEY_FILES


def key_fingerprint(key: str) -> str:
    """Full 64-hex SHA-256 fingerprint of a trimmed key (never the key itself)."""
    return hashlib.sha256((key or "").strip().encode("utf-8")).hexdigest()


def key_label(key: str, tier: str = "free") -> str:
    """Redacted, log-safe key label: ``<tier>:...<last6>(<sha256[:10]>)``."""
    k = (key or "").strip()
    return f"{tier}:...{k[-6:]}({key_fingerprint(k)[:10]})"


def _budget_policy_path(budget_path: str | None = None) -> str:
    return (budget_path or os.environ.get("REQUEST_BUDGET_PATH")
            or os.path.join(PROJECT_ROOT, "logs", "request_budget.json"))


def _read_budget(budget_path: str | None = None) -> dict:
    try:
        with open(_budget_policy_path(budget_path), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _valid_sha256(value: object) -> str:
    text = str(value or "").strip().lower()
    if len(text) == 64 and all(ch in "0123456789abcdef" for ch in text):
        return text
    return ""


def known_paid_key_hashes(budget_path: str | None = None) -> set[str]:
    """SHA-256 hashes of every key that must never be used on the free lane."""
    hashes: set[str] = set()
    env_paid = os.environ.get("GEMINI_PAID_API_KEY", "").strip()
    if env_paid:
        hashes.add(key_fingerprint(env_paid))
    pinned = _valid_sha256(_read_budget(budget_path).get("paid_key_sha256"))
    if pinned:
        hashes.add(pinned)
    return hashes


def is_paid_key(key: str, budget_path: str | None = None) -> bool:
    """True when the key matches the env paid key or the budget-file pin."""
    if not (key or "").strip():
        return False
    return key_fingerprint(key) in known_paid_key_hashes(budget_path)


def _read_free_pool_keys() -> list[str]:
    """Raw free-pool keys from GEMINI_API_KEY + the first rotation file."""
    keys = []
    primary_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if primary_key:
        keys.append(primary_key)

    for keys_file in EXTRA_GEMINI_KEYS_FILES:
        if not os.path.exists(keys_file):
            continue
        try:
            with open(keys_file, encoding="utf-8") as f:
                keys += [line.strip() for line in f
                         if line.strip() and not line.startswith("#")]
        except OSError as exc:
            raise RuntimeError(
                "cannot read the Gemini rotation-key file "
                f"{os.path.basename(keys_file)}: {type(exc).__name__}"
            ) from exc
        break
    return [k for k in dict.fromkeys(keys) if k]


def load_gemini_keys() -> list[str]:
    """Load FREE rotating Gemini API keys (never includes GEMINI_PAID_API_KEY).

    Fails closed when any free-pool key hashes to a known paid key: silently
    dropping it would leave the paid credential reachable from the free lane."""
    keys = _read_free_pool_keys()
    paid_hashes = known_paid_key_hashes()
    if any(key_fingerprint(k) in paid_hashes for k in keys):
        raise RuntimeError(
            "Key tier collision: paid Gemini API key found in free key pool")
    if not keys:
        raise RuntimeError(
            "No free Gemini API key configured. Set GEMINI_API_KEY or add "
            "gemini-keys.txt (legacy: gemini_keys.txt)."
        )
    return keys


def classify_configured_keys(budget_path: str | None = None) -> dict:
    """Strictly redacted free/paid key status for audits (never raw keys)."""
    data = _read_budget(budget_path)
    paid_key = os.environ.get("GEMINI_PAID_API_KEY", "").strip()
    paid_sha = key_fingerprint(paid_key) if paid_key else ""
    pin = _valid_sha256(data.get("paid_key_sha256"))
    pin_label = str(data.get("paid_key_label") or "").strip()
    known = known_paid_key_hashes(budget_path)

    free_keys = _read_free_pool_keys()
    free_entries: list[dict] = []
    overlap: list[dict] = []
    for index, key in enumerate(free_keys):
        fingerprint = key_fingerprint(key)
        label = key_label(key)
        free_entries.append({"index": index, "label": label,
                             "sha256_12": fingerprint[:12]})
        if fingerprint in known:
            overlap.append({"index": index, "label": label,
                            "sha256_12": fingerprint[:12]})

    import request_ledger  # local import: request_ledger imports config
    limits = request_ledger.load_limits(_budget_policy_path(budget_path))
    allowed, reason = request_ledger.paid_allowed(limits=limits)

    return {
        "free_count": len(free_keys),
        "free_keys": free_entries,
        "paid_configured": bool(paid_key or pin),
        "paid_label": key_label(paid_key, "paid") if paid_key else pin_label,
        "paid_sha256_12": (paid_sha or pin)[:12],
        "pinned_paid_sha256_12": pin[:12],
        "paid_matches_pin": bool(paid_sha and pin and paid_sha == pin),
        "overlap": overlap,
        "paid_allowed": bool(allowed),
        "paid_reason": reason,
    }


def load_gemini_paid_key() -> str | None:
    """Return the optional paid credit key from GEMINI_PAID_API_KEY, or None."""
    key = os.environ.get("GEMINI_PAID_API_KEY", "").strip()
    return key or None


def load_opencode_go_key() -> str | None:
    """Return OpenCode Go key from OPENCODE_GO_API_KEY or read-only Pi auth.json."""
    key = os.environ.get("OPENCODE_GO_API_KEY", "").strip()
    if key:
        return key
    if os.path.exists(OPENCODE_GO_AUTH_FILE):
        try:
            with open(OPENCODE_GO_AUTH_FILE, encoding="utf-8") as handle:
                data = json.load(handle)
            entry = data.get("opencode-go")
            if isinstance(entry, dict):
                k = str(entry.get("key") or "").strip()
                if k:
                    return k
        except (OSError, ValueError):
            pass
    return None


def audit_keys() -> dict:
    """Redacted free/paid key + budget report (printed by --audit-keys)."""
    import request_ledger  # local import: request_ledger imports config

    report = classify_configured_keys()
    spend = request_ledger.paid_spend()
    report["paid_spend"] = spend
    limits = request_ledger.load_limits()
    month_inr = round(float(spend["month_usd"]) * AI_INR_PER_USD, 2)
    # explicit None check: a 0.0 INR ceiling is a real ceiling, not "unset"
    inr_limit = limits.get("max_paid_inr_month")
    cap_inr = (float(AI_PAID_MONTHLY_BUDGET_INR) if inr_limit is None
               else float(inr_limit))
    report["paid_spend_inr"] = {
        "day_inr": round(float(spend["day_usd"]) * AI_INR_PER_USD, 2),
        "month_inr": month_inr,
        "cap_inr": cap_inr,
        "remaining_inr": round(max(0.0, cap_inr - month_inr), 2),
    }
    report["budget"] = {
        field: limits.get(field) for field in (
            "paid_enabled", "paid_not_before",
            "max_paid_usd_day", "max_paid_usd_month",
            "max_paid_inr_month", "paid_status_note")
    }
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SecondBrain config audit")
    parser.add_argument("--audit-keys", action="store_true",
                        help="print redacted free/paid key status and budgets")
    args = parser.parse_args()
    if args.audit_keys:
        print(json.dumps(audit_keys(), indent=2, sort_keys=True))
    else:
        parser.print_help()
