"""H2 CMM aggregate-aware dispatcher (op-3e1f revision).

execute(manifest_path, state_root, keys, *, send=False) is the only entry.
send=False (default): validate every pin and each profile's exact prior
set under its own stored policy, then initialize the selected fixed run
with zero attempts. The default original profile retains its old policy.
Zero HTTP. send=True: actual guarded dispatch (flock NONBLOCK held over the
whole send; immutable fsync'd intent before HTTP; full raw response/exception
receipt before guard settlement; never retries unknown/5xx).
"""
from __future__ import annotations

import argparse
import base64
import datetime
import fcntl
import hashlib
import json
import os
import sys
import uuid
from decimal import Decimal, ROUND_CEILING

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from h1_request import GuardError, RequestGuard, identity as h1_identity
import zai_client

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RATES = {"input_per_1k": 0.00075, "output_per_1k": 0.00375}
RATES_VALID_THROUGH = "2026-12-31"
GLOBAL = {"tokens": 98304, "spend": Decimal("0.20")}
COUNT_MARGIN_ABS, COUNT_MARGIN_FRAC = 1024, Decimal("0.25")
TRANSPORT_TIMEOUT = (15, 300)
ENDPOINT = RequestGuard.GEMINI_OPENAI_URL
NON_COST_BEARING = ("quota", "auth")

# EXACTLY TWO fixed, explicit profiles. No dynamic profiles, no runtime
# mutation of module globals: every dispatch resolves one fixed config.
PROFILES = {
    "original": {
        "task": "h2-cmm11-22-sourcefirst-001",
        "run_name": "h2-cmm-run-001",
        "manifest": os.path.join(REPO, "docs", "H2_CMM_REQUEST.json"),
        "caps": {"max_input_tokens": 20480, "max_output_tokens": 4096,
                 "total_tokens": 24576, "max_cost_bearing_attempts": 1,
                 "spend_cap": 0.05},
        "reserve": {"tokens": 24576, "spend": Decimal("0.03072")},
        "prior_names": {"h1-eml-run-001", "h1-cmm-run-001",
                        "h1-cmm-recovery-run-001", "h1-quiz-run-001",
                        "h1-quiz-recovery-run-001"},
        "shape": "h2-cmm-request/1",
    },
    "contrast": {
        "task": "h2-cmm11-22-contrast-001",
        "run_name": "h2-cmm-contrast-run-001",
        "manifest": os.path.join(REPO, "docs",
                                 "H2_CMM_CONTRAST_PREFLIGHT.json"),
        "caps": {"max_input_tokens": 10240, "max_output_tokens": 4096,
                 "total_tokens": 14336, "max_cost_bearing_attempts": 1,
                 "spend_cap": 0.05},
        "reserve": {"tokens": 14336, "spend": Decimal("0.02304")},
        "prior_names": {"h1-eml-run-001", "h1-cmm-run-001",
                        "h1-cmm-recovery-run-001", "h1-quiz-run-001",
                        "h1-quiz-recovery-run-001", "h2-cmm-run-001"},
        "shape": "h2-cmm-contrast-preflight/1",
    },
}


def resolve_profile(profile: str = "original") -> dict:
    """Unknown profile denied BEFORE any state mutation or HTTP."""
    try:
        cfg = PROFILES[profile]
    except (KeyError, TypeError) as exc:
        raise DispatchError(f"unknown profile: {profile!r}; "
                            f"allowed: {sorted(PROFILES)}") from exc
    return cfg


def _normalize_manifest(m: dict, cfg: dict) -> dict:
    """Contrast preflight shape -> the original request/aggregate fields;
    smallest safe normalization, every value still hash-pinned upstream."""
    if m.get("schema") != cfg["shape"]:
        raise DispatchError("manifest schema does not match selected profile")
    if cfg["shape"] == "h2-cmm-request/1":
        return m
    if "request" in m or "aggregate_budget" in m:
        raise DispatchError("contrast manifest contains shadow normalization fields")
    cl = m["client"]
    if m.get("future_experiment", {}).get("distinct_stable_task") != cfg["task"]:
        raise DispatchError("contrast task drift in preflight manifest")
    if cl["max_output_tokens"] != cfg["caps"]["max_output_tokens"]:
        raise DispatchError("contrast max_output_tokens drift")
    pr = m["proposed_reservation"]
    if pr["total_tokens"] != cfg["reserve"]["tokens"] or \
            pr["max_input_tokens"] != cfg["caps"]["max_input_tokens"] or \
            pr["max_output_tokens"] != cfg["caps"]["max_output_tokens"] or \
            pr["max_cost_bearing_attempts"] != cfg["caps"]["max_cost_bearing_attempts"] or \
            Decimal(str(pr["shadow_spend"])) != cfg["reserve"]["spend"]:
        raise DispatchError("contrast reservation caps drift")
    if "request" not in m:
        m["request"] = {
            "task": cfg["task"], "model": cl["model"],
            "endpoint": cl["endpoint"], "temperature": cl["temperature"],
            "reasoning_effort": cl["reasoning_effort"],
            "max_tokens": cl["max_output_tokens"],
            "guard_identity": m["guard_identity"],
            "logical_payload_sha256": m["payload"]["sha256"],
            "logical_payload_utf8_bytes": m["payload"]["bytes"]}
    if "aggregate_budget" not in m:
        six = m["six_ledgers_actual"]["paths_and_sha256"]
        if {os.path.basename(os.path.dirname(e["path"])) for e in six} \
                != cfg["prior_names"]:
            raise DispatchError("contrast prior-run set drift")
        m["aggregate_budget"] = {"validated_prior_runs": six}
    return m


class DispatchError(Exception):
    """Fail-closed dispatcher precondition violation."""


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError as exc:
        raise DispatchError(f"unreadable file {path}: {exc}") from exc


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as exc:
        raise DispatchError(f"unreadable file {path}: {exc}") from exc


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        raise DispatchError(f"unreadable/invalid JSON {path}: {exc}") from exc


def _sha(path: str) -> str:
    h = hashlib.sha256()
    data = _read_bytes(path)
    for i in range(0, len(data), 1 << 20):
        h.update(data[i:i + (1 << 20)])
    return h.hexdigest()


def _repo(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(REPO, path)


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError as exc:
        raise DispatchError(f"cannot open dir {path}: {exc}") from exc
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _immutable_save(directory: str, kind: str, attempt_id: str, obj: dict) -> str:
    """Numbered, create-only, fsync'd receipt (kind + attempt-id correlated);
    never overwritten; caller must have redacted key material."""
    n = 1
    while True:
        path = os.path.join(directory, f"{kind}-{n:04d}.json")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            n += 1
        except OSError as exc:
            raise DispatchError(f"receipt create failed: {exc}") from exc
    record = {"kind": kind, "attempt_id": attempt_id,
              "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              **obj}
    with os.fdopen(fd, "w") as f:
        json.dump(record, f, indent=1, default=str)
        f.flush()
        os.fsync(f.fileno())
    _fsync_dir(directory)
    return _sha(path)


def load_manifest(manifest_path: str, cfg: dict | None = None) -> dict:
    cfg = cfg or PROFILES["original"]
    m = _normalize_manifest(_read_json(manifest_path), cfg)
    if "NATIVE_COUNT_FIT_VERIFIED" not in str(m.get("status", "")):
        raise DispatchError(f"manifest status not dispatchable: {m.get('status')!r}")
    if _sha(_repo(m["prompt"]["path"])) != m["prompt"]["sha256"]:
        raise DispatchError("pinned prompt hash drift")
    if _sha(_repo(m["raw_candidate"]["path"])) != m["raw_candidate"]["sha256"]:
        raise DispatchError("pinned raw candidate hash drift")
    if _sha(_repo(m["source_pdf"]["path"])) != m["source_pdf"]["sha256"]:
        raise DispatchError("pinned PDF hash drift")
    for p in m["pages"]:
        if _sha(_repo(p["render_path"])) != p["render_sha256"]:
            raise DispatchError(f"render hash drift: {p['render_path']}")
    if [p["image_order"] for p in m["pages"]] != [1, 2]:
        raise DispatchError("image order changed")
    if m["client"]["endpoint"] != ENDPOINT:
        raise DispatchError("client endpoint drift")
    tgs = m["trusted_guard_source_manifest"]  # MUST stay unchanged
    if [pp["page_id"] for pp in tgs["pages"]] != [p["page_id"] for p in m["pages"]]:
        raise DispatchError("trusted guard manifest page identity drift")
    ident = h1_identity(
        _read_text(_repo(m["prompt"]["path"])),
        [base64.b64encode(_read_bytes(_repo(p["render_path"]))).decode()
         for p in m["pages"]],
        m["request"]["model"], m["request"]["endpoint"],
        m["request"]["max_tokens"], m["request"]["temperature"], tgs,
        m["request"]["reasoning_effort"])
    if ident != m["request"]["guard_identity"]:
        raise DispatchError("recomputed h1 identity != pinned guard_identity")
    # immutable request constants
    for field, want in (("task", cfg["task"]), ("model", "gemini-3.8-flash"),
                        ("endpoint", ENDPOINT), ("temperature", 0.1),
                        ("reasoning_effort", "low"), ("max_tokens", 4096)):
        if m["request"].get(field) != want:
            raise DispatchError(f"request constant drift: {field}")
    return m


def validate_count_receipt(m: dict, cfg: dict | None = None) -> dict:
    """Exact fields, no defaults: status 200, positive int (bool excluded),
    task/prompt/request identity, ORDERED image SHAs, tc.native consistent."""
    cfg = cfg or PROFILES["original"]
    tc = m["token_count"]
    for field in ("native", "status_code", "receipt_path", "receipt_sha256",
                  "request_identity", "non_generating_calls"):
        if field not in tc:
            raise DispatchError(f"token_count missing required field {field}")
    rp = tc["receipt_path"]
    if not os.path.exists(rp):
        raise DispatchError("count receipt missing")
    if _sha(rp) != tc["receipt_sha256"]:
        raise DispatchError("count receipt hash drift")
    r = _read_json(rp)
    if r.get("status_code") != 200 or tc["status_code"] != 200:
        raise DispatchError("count receipt status_code != 200")
    n = r.get("total_tokens")
    if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
        raise DispatchError("count must be positive int (bool excluded)")
    if n != tc["native"]:
        raise DispatchError("receipt total_tokens != token_count.native")
    ngc = tc["non_generating_calls"]
    if not isinstance(ngc, int) or isinstance(ngc, bool) or ngc <= 0:
        raise DispatchError("non_generating_calls must be positive int")
    if isinstance(tc.get("notes_generation_calls"), int) \
            and tc["notes_generation_calls"] != 0:
        raise DispatchError("notes_generation_calls must be 0 pre-dispatch")
    margin = max(COUNT_MARGIN_ABS, int((Decimal(n) * COUNT_MARGIN_FRAC).to_integral_value(rounding=ROUND_CEILING)))
    if n + margin > cfg["caps"]["max_input_tokens"]:
        raise DispatchError(
            f"count {n} + margin {margin} > {cfg['caps']['max_input_tokens']}: "
            "do NOT dispatch; do NOT truncate raw pages")
    if r.get("task") != m["request"]["task"]:
        raise DispatchError("count receipt task mismatch")
    if r.get("prompt_sha256") != m["prompt"]["sha256"]:
        raise DispatchError("count receipt prompt identity mismatch")
    if r.get("request_identity") != m["request"]["guard_identity"] \
            or tc["request_identity"] != m["request"]["guard_identity"]:
        raise DispatchError("count receipt request identity mismatch")
    if r.get("image_sha256s") != [p["render_sha256"] for p in m["pages"]]:
        raise DispatchError("count receipt ORDERED image SHA mismatch")
    return {"native": n, "margin": margin,
            "receipt_sha256": tc["receipt_sha256"]}


def build_logical_payload(m: dict) -> tuple[bytes, dict]:
    prompt = _read_text(_repo(m["prompt"]["path"]))
    b64s = [base64.b64encode(_read_bytes(_repo(p["render_path"]))).decode()
            for p in m["pages"]]
    content = [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b}"}}
        for b in b64s]
    payload = {"model": m["request"]["model"], "messages": [{"role": "user",
               "content": content}], "temperature": m["request"]["temperature"],
               "max_tokens": m["request"]["max_tokens"],
               "reasoning_effort": m["request"]["reasoning_effort"]}
    wire = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if hashlib.sha256(wire).hexdigest() != m["request"]["logical_payload_sha256"] \
            or len(wire) != m["request"]["logical_payload_utf8_bytes"]:
        raise DispatchError("actual payload != pinned logical_payload_sha256")
    return wire, payload


def _reopen_prior(path: str, pinned_sha: str | None) -> dict:
    """Reopen ONE prior ledger under its OWN stored policy with the actual
    RequestGuard; under g.locked rehash and reload; reject overage latch.
    pinned_sha=None (another profile's live run) skips only the pin."""
    if pinned_sha is not None and _sha(path) != pinned_sha:
        raise DispatchError(f"prior ledger hash drift: {path}")
    st = _read_json(path)
    pol = st.get("policy")
    if not isinstance(pol, dict):
        raise DispatchError(f"prior ledger missing stored policy: {path}")
    run_dir = os.path.dirname(path)
    try:
        g = RequestGuard(state_dir=run_dir, rates=pol["rates"],
                         max_attempts=pol["max_attempts"],
                         token_ceiling=pol["token_ceiling"],
                         spend_ceiling=pol["spend_ceiling"],
                         source_manifest=pol["source_manifest"],
                         entitlement=True)
    except (GuardError, KeyError, TypeError) as exc:
        raise DispatchError(f"prior ledger reopen failed {path}: {exc}") from exc
    with g.locked():
        if pinned_sha is not None and _sha(path) != pinned_sha:  # rehash under the ACTUAL guard lock
            raise DispatchError(f"prior ledger hash changed under lock: {path}")
        st = g._load()  # full schema/consistency validation, fail-closed
        if st.get("overage_latch"):
            raise DispatchError(f"prior ledger overage latch: {path}")
    return st


def _sum_ledgers(m: dict, state_root: str, cfg: dict | None = None) -> tuple[Decimal, Decimal]:
    """Sum ACTUAL validated totals (Decimal) of the EXACT priors pinned in
    the manifest; reject unregistered h1/h2*-run-* dirs. Another profile's
    registered run dir is NOT an 'unregistered' denial, and its real held
    spend is never silently excluded: it is reopened and added to the sum."""
    cfg = cfg or PROFILES["original"]
    prior = m["aggregate_budget"]["validated_prior_runs"]
    basenames = {os.path.basename(os.path.dirname(e["path"])) for e in prior}
    if len(prior) != len(cfg["prior_names"]) or basenames != cfg["prior_names"]:
        raise DispatchError("manifest must pin EXACTLY the profile's "
                            "unique prior runs")
    total_tokens, total_spend = Decimal(0), Decimal(0)
    for entry in prior:
        path = entry["path"]
        if not os.path.exists(path):
            raise DispatchError(f"prior ledger missing: {path}")
        st = _reopen_prior(path, entry["sha256"])
        t = st.get("totals", {})
        total_tokens += Decimal(str(t.get("tokens", 0)))
        total_spend += Decimal(str(t.get("spend", 0)))
    known = basenames | {cfg["run_name"]} | {
        p["run_name"] for p in PROFILES.values()}
    extra_liability = [n for n in known
                       if n not in basenames and n != cfg["run_name"]]
    if os.path.isdir(state_root):
        try:
            names = os.listdir(state_root)
        except OSError as exc:
            raise DispatchError(f"cannot list state root: {exc}") from exc
        for name in names:
            if name.startswith(("h1-", "h2-")) and "-run-" in name \
                    and name not in known \
                    and os.path.isdir(os.path.join(state_root, name)):
                raise DispatchError(f"unregistered run dir: {name}")
        # real spend of another profile's established run counts globally
        for name in extra_liability:
            path = os.path.join(state_root, name, "state.json")
            if os.path.isdir(os.path.dirname(path)):
                if not os.path.isfile(path):
                    raise DispatchError(f"registered run ledger missing: {path}")
                st = _reopen_prior(path, None)
                t = st.get("totals", {})
                total_tokens += Decimal(str(t.get("tokens", 0)))
                total_spend += Decimal(str(t.get("spend", 0)))
    return total_tokens, total_spend


def _check_global(tokens: Decimal, spend: Decimal) -> None:
    if tokens > GLOBAL["tokens"] or spend > GLOBAL["spend"]:
        raise DispatchError(
            f"aggregate over global ceiling: {tokens}/{spend}")


def _all_pins_ok(m: dict, manifest_path: str, count: dict,
                 cfg: dict | None = None) -> None:
    """Re-verify every source/manifest/count pin (used before HTTP too)."""
    if load_manifest(manifest_path, cfg) != m:
        raise DispatchError("manifest changed during dispatch")
    validate_count_receipt(m, cfg)
    if count["receipt_sha256"] != m["token_count"]["receipt_sha256"]:
        raise DispatchError("count pin drift")


def _rate_expiry_ok(m: dict, today: str | None = None) -> None:
    today = today or datetime.date.today().isoformat()
    if today > m["proposed_reservation"]["rates_valid_through"]:
        raise DispatchError("paid rates expired; do not send")
    if m["proposed_reservation"]["rates_valid_through"] != RATES_VALID_THROUGH:
        raise DispatchError("rate expiry policy drift")
    manifest_rates = m["proposed_reservation"]["rates_per_1k"]
    if manifest_rates.get("input") != RATES["input_per_1k"] or \
            manifest_rates.get("output") != RATES["output_per_1k"]:
        raise DispatchError("rate constants drift")


class ReceiptedClient:
    """Thin transport wrapping the REAL zai_client.chat_detailed. In the
    actual pre_send hook the FULL payload arrives: verify sorted-compact
    payload SHA + endpoint + fresh aggregate under guard locks, call the
    guard hook, fsync-save the immutable intent BEFORE requests.post, and
    save the FULL raw structured response/exception receipt BEFORE guard
    settlement. Key strings redacted; only integer slots persisted."""

    DEFAULT_MODEL = "gemini-3.8-flash"

    def __init__(self, m, aggregate_fn, pins_fn, receipt_dir, keys):
        self._m, self._agg, self._pins = m, aggregate_fn, pins_fn
        self._dir, self._keys = receipt_dir, list(keys)
        self.sends = 0

    def _slot(self, api_key: str | None) -> int:
        try:
            return self._keys.index(api_key)
        except ValueError:
            raise DispatchError("unregistered key slot")

    def _redact(self, obj, api_key):
        if isinstance(obj, str):
            for key in self._keys:
                obj = obj.replace(key, "<REDACTED>")
            return obj
        if isinstance(obj, dict):
            return {self._redact(k, api_key): self._redact(v, api_key)
                    for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._redact(v, api_key) for v in obj]
        return obj

    def chat_detailed(self, prompt, timeout=(15, 300), max_tokens=4096,
                      pre_send=None, images=None, image_b64=None,
                      mime_type="image/png", url=None, api_key=None,
                      model=None, allow_redirects=True,
                      reasoning_effort=None, **kw):
        if allow_redirects:
            raise DispatchError("redirects forbidden on H2 path")
        attempt_id = str(uuid.uuid4())
        slot = self._slot(api_key)
        state = {"sent": False, "detail": None}

        def hook(payload, real_url):
            wire = json.dumps(payload, sort_keys=True,
                              separators=(",", ":")).encode("utf-8")
            if hashlib.sha256(wire).hexdigest() != \
                    self._m["request"]["logical_payload_sha256"]:
                raise DispatchError("pre_send payload != pinned logical payload")
            if real_url != ENDPOINT or url != ENDPOINT:
                raise DispatchError("endpoint drift at pre_send")
            self._pins()  # all source/manifest/count pins again
            tokens, spend = self._agg()  # actual 5 + own held, guard locks
            _check_global(tokens, spend)
            if pre_send is not None:
                pre_send(payload, real_url)  # existing guard binding hook
            shape = {k: v for k, v in payload.items() if k != "messages"}
            _immutable_save(self._dir, "intent", attempt_id, {
                "task": self._m["request"]["task"],
                "identity": self._m["request"]["guard_identity"],
                "payload_sha256": hashlib.sha256(wire).hexdigest(),
                "payload_bytes": len(wire), "endpoint": real_url,
                "aggregate_tokens": str(tokens), "aggregate_spend": str(spend),
                "key_slot": slot, "timeout": list(timeout),
                "model": model, "max_tokens": max_tokens,
                "shape": shape})
            state["sent"] = True
            return True

        try:
            resp = zai_client.chat_detailed(
                prompt, timeout=timeout, max_tokens=max_tokens,
                pre_send=hook, images=images, image_b64=image_b64,
                mime_type=mime_type, url=url, api_key=api_key, model=model,
                allow_redirects=False, reasoning_effort=reasoning_effort)
            body = resp.get("json")
            choices = body.get("choices") if isinstance(body, dict) else None
            finish = choices[0].get("finish_reason") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
            state["detail"] = {
                "status_code": resp.get("status_code"), "ok": resp.get("ok"),
                "json_is_dict": isinstance(body, dict),
                "json": body, "text": resp.get("text"),
                "finish_reason": finish,
                "diagnostics": resp.get("diagnostics"),
                "usage": body.get("usage") if isinstance(body, dict) else None,
                "retry_after": resp.get("retry_after")}
            self.sends += 1
        except BaseException as exc:  # record raw failure before settlement
            _immutable_save(self._dir, "response", attempt_id, {
                "task": self._m["request"]["task"], "sent": state["sent"],
                "key_slot": slot, "exception": self._redact(
                    f"{type(exc).__name__}: {exc}", api_key),
                "no_key_material": True})
            raise
        _immutable_save(self._dir, "response", attempt_id, {
            "task": self._m["request"]["task"], "sent": state["sent"],
            "key_slot": slot,
            "detail": self._redact(state["detail"], api_key),
            "no_key_material": True})
        return self._redact(resp, api_key)


def _load_own(g: RequestGuard) -> dict:
    """Read the validated own ledger under the guard's ACTUAL lock."""
    with g.locked():
        return g._load()


def execute(manifest_path: str | None = None,
            state_root: str | None = None,
            keys: list[str] | None = None, *, send: bool = False,
            profile: str = "original") -> dict:
    cfg = resolve_profile(profile)  # unknown profile denied BEFORE mutation
    manifest_path = manifest_path or cfg["manifest"]
    state_root = state_root or os.path.expanduser(
        "~/.local/state/secondbrain-development")
    run_name = cfg["run_name"]
    caps = cfg["caps"]
    runtime = os.path.join(state_root, run_name)
    m = load_manifest(manifest_path, cfg)
    count = validate_count_receipt(m, cfg)
    build_logical_payload(m)
    prior_tokens, prior_spend = _sum_ledgers(m, state_root, cfg)
    _rate_expiry_ok(m)

    # dispatch lock NONBLOCK BEFORE any sidecar/guard/state initialization
    dispatch_lock = os.path.join(state_root, run_name + ".dispatch.lock")
    try:
        lf = open(dispatch_lock, "a+")
    except OSError as exc:
        raise DispatchError(f"cannot open dispatch lock: {exc}") from exc
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lf.close()
        raise DispatchError("another dispatch holds the fixed run lock")
    try:
        os.makedirs(runtime, exist_ok=True)
        sidecar = os.path.join(runtime, "run-inputs.json")
        if not os.path.exists(sidecar):
            fd = os.open(sidecar, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"manifest_sha256": _sha(manifest_path),
                           "count_receipt_sha256": count["receipt_sha256"],
                           "caps": caps, "rates": RATES,
                           "rates_valid_through": RATES_VALID_THROUGH,
                           "prior_tokens": str(prior_tokens),
                           "prior_spend": str(prior_spend)}, f, indent=1)
                f.flush(); os.fsync(f.fileno())
            _fsync_dir(runtime)
        else:
            pin = _read_json(sidecar)
            if pin.get("manifest_sha256") != _sha(manifest_path) or \
                    pin.get("count_receipt_sha256") != count["receipt_sha256"] or \
                    pin.get("caps") != caps or pin.get("rates") != RATES:
                raise DispatchError("run-inputs sidecar pin/policy drift")

        # H2 guard: pinned trusted manifest unchanged
        g = RequestGuard(state_dir=runtime, rates=RATES, entitlement=True,
                         max_attempts=caps["max_cost_bearing_attempts"],
                         token_ceiling=caps["total_tokens"],
                         spend_ceiling=caps["spend_cap"],
                         source_manifest=m["trusted_guard_source_manifest"])
        own = _load_own(g)
        attempts = [a for task_state in own["tasks"].values() for a in task_state["attempts"]
                    if a.get("kind") not in NON_COST_BEARING]
        has_cost_bearing = bool(attempts)

        # aggregate ALWAYS = actual prior liabilities + own actual totals
        own_t = Decimal(str(own.get("totals", {}).get("tokens", 0)))
        own_s = Decimal(str(own.get("totals", {}).get("spend", 0)))
        base_tokens, base_spend = prior_tokens + own_t, prior_spend + own_s
        if not has_cost_bearing:
            base_tokens += cfg["reserve"]["tokens"]
            base_spend += cfg["reserve"]["spend"]  # new reservation, once
        _check_global(base_tokens, base_spend)
        agg = {"prior_tokens": int(prior_tokens),
               "prior_spend": float(prior_spend),
               "tokens": int(base_tokens),
               "spend": float(base_spend),
               "added_new_reservation": not has_cost_bearing,
               "own_cost_bearing_attempts": len(attempts)}

        out = {"runtime": runtime, "aggregate": agg,
               "count": {"native": count["native"],
                         "fit": "VERIFIED_WITH_MARGIN"}}
        if not send:
            return out  # offline prepare: guard initialized, 0 attempts, 0 HTTP

        if keys is None:
            keys = load_keys()  # private; never printed
        task = m["request"]["task"]
        prompt = _read_text(_repo(m["prompt"]["path"]))
        b64s = [base64.b64encode(_read_bytes(_repo(p["render_path"]))).decode()
                for p in m["pages"]]

        def aggregate_fn():
            # fresh actual priors + own held state under guard locks
            pt, ps = _sum_ledgers(m, state_root, cfg)
            o = _load_own(g)
            ot = Decimal(str(o.get("totals", {}).get("tokens", 0)))
            osp = Decimal(str(o.get("totals", {}).get("spend", 0)))
            t, sp = pt + ot, ps + osp
            return t, sp

        def pins_fn():
            _all_pins_ok(m, manifest_path, count, cfg)
            _rate_expiry_ok(m)

        client = ReceiptedClient(m, aggregate_fn, pins_fn, runtime, keys)
        g = RequestGuard(state_dir=runtime, rates=RATES, entitlement=True,
                         max_attempts=caps["max_cost_bearing_attempts"],
                         token_ceiling=caps["total_tokens"],
                         spend_ceiling=caps["spend_cap"],
                         source_manifest=m["trusted_guard_source_manifest"],
                         client=client)  # same pinned policy; transport injected
        try:
            g.bind_input_bound(task, caps["max_input_tokens"])
            result = g.gemini_request(
                prompt, task, keys, m["request"]["model"], b64s,
                caps["max_output_tokens"], m["request"]["reasoning_effort"],
                timeout=TRANSPORT_TIMEOUT)
        except GuardError:
            raise
        # fresh actual aggregate AFTER settlement/replay (not stale projection)
        t, sp = aggregate_fn()
        out["aggregate"] = {"tokens": int(t), "spend": float(sp)}
        out["result"] = result
        return out
    finally:
        fcntl.flock(lf, fcntl.LOCK_UN)
        lf.close()


def load_keys():
    # Authorized read-only key source; never copy keys into this checkout.
    old = config.EXTRA_GEMINI_KEYS_FILES
    try:
        config.EXTRA_GEMINI_KEYS_FILES = (*old, "/home/iaikansh/secondbrain-pipeline/gemini_keys.txt")
        return config.load_gemini_keys()
    finally:
        config.EXTRA_GEMINI_KEYS_FILES = old


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", default=None)
    ap.add_argument("--profile", choices=sorted(PROFILES), default="original")
    ap.add_argument("--dispatch", action="store_true",
                    help="REAL dispatch; loads real keys privately "
                         "(default offline prepare, zero HTTP)")
    args = ap.parse_args(argv)
    keys = load_keys() if args.dispatch else None
    out = execute(args.manifest, keys=keys, send=args.dispatch,
                  profile=args.profile)
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
