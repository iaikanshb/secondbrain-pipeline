#!/usr/bin/env python3
"""repair_prose_notes.py - re-author the notes the assessment does not support.

The source-first assessment is the arbiter.  Every note it does not support
is re-authored from its analysis record WITH the missing items named, and
the repaired note is staged as a NEW proposal (the staged evidence is never
overwritten).  The repaired proposal then replaces the original in the
sections the assessor reads, and only the affected pages are re-assessed.

Nothing is published and the live vault is never written.
"""
from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import os
import sys
from contextlib import contextmanager
from typing import Any, Dict, List

import author_prose_notes as apn
import merge_topic_proposals as mtp

AREA = apn.AREA

# the durable LOGICAL repair allowance: at most this many repair_one
# invocations per UNCHANGED original candidate, across all reruns and
# restarts.  Pinned into the checkpoint on its first creation; never
# silently reset or raised afterwards.
DEFAULT_MAX_LOGICAL_REPAIRS = 2
ALLOWANCE_SCHEMA = "repair-allowance/1"


def _candidate_version(area: str, proposal_id: str) -> str | None:
    """The exact version of the candidate being repaired, or None when
    the candidate or its source-index bytes are missing: absence is NOT a
    dispatchable new version, it is explicitly blocked evidence.

    The key hashes the ORIGINAL analysis record and the staged prose body
    bytes together with their proposal identities - never the omissions,
    the assessor's wording, the prompt or any timestamp, so a re-worded
    finding can never reset the allowance, while a genuinely re-authored
    candidate is a distinct version with its own explicit record.
    """
    digest = hashlib.sha256()
    for rel in (proposal_id[:-len("-prose")], proposal_id):
        path = os.path.join(area, "stage", "proposals", rel, "proposal.md")
        try:
            with open(path, "rb") as handle:
                content = handle.read()
        except OSError:
            return None
        digest.update(rel.encode("utf-8"))
        digest.update(content)
    return digest.hexdigest()


class Allowance:
    """The durable per-unit logical repair allowance.

    This is DOMAIN recovery control, not a provider-usage tracker: it
    decides whether this run may re-author a candidate at all.  The
    checkpoint is a separate small file (repair-allowance.json) so the
    page-keyed prose-repairs.json schema stays untouched.

    EVERY operation serialises under the same exclusive flock, including
    first-time initialisation, so a concurrent reader can never write a
    stale empty checkpoint over a durable claim.  The lock file also
    carries the establishment marker: once a checkpoint exists, a later
    MISSING file fails closed instead of silently reinitialising. The
    marker is stable: checkpoint commits do not require a second matching
    checksum write that could strand completed work after a crash.
    All state is deep-validated on every load; any malformed history,
    schema drift or edited pinned policy refuses every claim with zero
    model calls and no rewrites.
    """

    ATTEMPT_STATES = ("claimed", "succeeded", "unknown")

    def __init__(self, area: str):
        self.area = area
        self.path = os.path.join(area, "repair-allowance.json")
        self.lock_path = self.path + ".lock"
        self.corrupt = False
        self.corrupt_reason = ""
        self._mine: dict[tuple[str, str], str] = {}

    @contextmanager
    def _locked(self):
        with open(self.lock_path, "a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield lock
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _read_marker(self) -> dict | None:
        try:
            with open(self.lock_path, "r+", encoding="utf-8") as lock:
                lock.seek(0)
                raw = lock.read().strip()
        except OSError as exc:
            raise RuntimeError("establishment marker unreadable") from exc
        if not raw:
            return None
        try:
            marker = json.loads(raw)
        except ValueError as exc:
            raise RuntimeError("malformed establishment marker") from exc
        if not isinstance(marker, dict) or marker.get("established") is not True:
            raise RuntimeError("malformed establishment marker")
        return marker

    def _write_marker(self, _digest: str = "") -> None:
        """Establishment is durable and written once, not per state update."""
        if self._read_marker() is not None:
            return
        with open(self.lock_path, "r+", encoding="utf-8") as lock:
            lock.seek(0)
            lock.write(json.dumps({"established": True}))
            lock.flush()
            os.fsync(lock.fileno())

    def _save(self, state: dict) -> None:
        """Atomic checkpoint replace; the stable marker detects lost state.

        Only ever called while holding the flock.
        """
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=1, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.path)
        dir_fd = os.open(os.path.dirname(self.path) or ".", os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        self._write_marker()

    def _schema_problem(self, state: Any) -> str:
        """A reason string when the checkpoint is not exactly the accepted
        durable shape, or "" when it is.  Deep: policy, units, versions,
        histories, attempt states and id/result invariants."""
        if not isinstance(state, dict) or state.get("schema") != ALLOWANCE_SCHEMA:
            return "malformed checkpoint: schema mismatch"
        policy = state.get("policy")
        if not isinstance(policy, dict):
            return "malformed checkpoint: policy"
        cap = policy.get("max_logical_repairs_per_version")
        if type(cap) is not int or cap != DEFAULT_MAX_LOGICAL_REPAIRS:
            return (f"pinned policy changed (cap {cap!r} != "
                    f"{DEFAULT_MAX_LOGICAL_REPAIRS}): fail closed")
        units = state.get("units")
        if not isinstance(units, dict):
            return "malformed checkpoint: units"
        for unit_id, unit in units.items():
            if not isinstance(unit_id, str) or not isinstance(unit, dict):
                return "malformed checkpoint: unit shape"
            versions = unit.get("versions")
            if not isinstance(versions, dict) or not versions:
                return "malformed checkpoint: versions"
            for version, history in versions.items():
                # version keys are opaque content hashes; only the shape
                # is checked here
                if not version or not isinstance(version, str) \
                        or not isinstance(history, list) or not history:
                    return "malformed checkpoint: version history"
                for index, attempt in enumerate(history):
                    if not isinstance(attempt, dict):
                        return "malformed checkpoint: attempt"
                    name = attempt.get("state")
                    if index < len(history) - 1 and name != "succeeded":
                        return "malformed history: unresolved earlier attempt"
                    if name not in self.ATTEMPT_STATES:
                        return f"malformed history: attempt state {name!r}"
                    if not isinstance(attempt.get("id"), str) or not attempt["id"]:
                        return "malformed history: attempt identity"
                    if name == "claimed":
                        if attempt.get("repair_id") or attempt.get("settled_at"):
                            return "malformed history: unsettled claim has a result"
                    elif name == "succeeded":
                        if not attempt.get("repair_id"):
                            return "malformed history: success without result"
                        if not attempt.get("settled_at"):
                            return "malformed history: unsettled success"
                    elif not attempt.get("error"):
                        return "malformed history: unknown without error"
        return ""

    def _read_state(self) -> tuple[dict | None, str]:
        """The checkpoint under lock, or (None, reason) to fail closed.

        A MISSING file is first-time initialisation only when the marker
        does not record an established checkpoint; otherwise it is lost
        state and fails closed.
        """
        try:
            with open(self.path, "rb") as handle:
                raw = handle.read()
        except OSError:
            raw = None
        try:
            marker = self._read_marker()
        except RuntimeError as exc:
            return None, str(exc) + ": fail closed"
        if raw is None:
            if marker is not None:
                return None, "established checkpoint is missing: fail closed"
            return None, ""
        try:
            state = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None, "malformed checkpoint: fail closed"
        problem = self._schema_problem(state)
        if problem:
            return None, problem + ": fail closed"
        return state, ""

    def _fresh_state(self) -> dict:
        return {"schema": ALLOWANCE_SCHEMA,
                "policy": {"max_logical_repairs_per_version":
                           DEFAULT_MAX_LOGICAL_REPAIRS},
                "units": {}}

    def policy_max(self, state: dict) -> int:
        # the policy comes from the validated checkpoint: pinned on
        # creation, and any drift was already refused in _read_state
        return int(state["policy"]["max_logical_repairs_per_version"])

    def claim(self, proposal_id: str, version: str,
              findings: str = "") -> tuple[bool, str, str]:
        """Durably claim one logical repair, or refuse with a reason.

        Returns (allowed, reason, attempt_id); only the returned attempt
        id may settle this claim in this process.
        """
        import uuid
        attempt_id = uuid.uuid4().hex
        with self._locked():
            state, problem = self._read_state()
            if problem:
                self.corrupt, self.corrupt_reason = True, problem
                return False, problem, attempt_id
            if state is None:
                state = self._fresh_state()
                self._save(state)
            unit = state["units"].setdefault(
                proposal_id, {"proposal_id": proposal_id,
                              "versions": {}})
            history = unit["versions"].setdefault(version, [])
            if (history and findings
                    and history[-1]["state"] == "succeeded"
                    and history[-1].get("findings") == findings):
                return False, ("already repaired for these exact findings: "
                               "not duplicated"), attempt_id
            if history and history[-1]["state"] in ("claimed", "unknown"):
                return False, (f"unresolved {history[-1]['state']} claim "
                               f"blocks automatic replay"), attempt_id
            if len(history) >= self.policy_max(state):
                return False, (f"allowance exhausted: {len(history)} of "
                               f"{self.policy_max(state)} logical repairs "
                               f"used for this version"), attempt_id
            history.append({"state": "claimed", "findings": findings,
                            "id": attempt_id,
                            "at": datetime.datetime.now(
                                datetime.timezone.utc).isoformat()})
            self._save(state)
            self._mine[(proposal_id, version)] = attempt_id
            return True, "claimed", attempt_id

    def settle(self, proposal_id: str, version: str, state_name: str,
               repair_id: str = "", error: str = "") -> None:
        """Settle THIS process's own claimed attempt, and nothing else.

        Unseen or conflicting settlements are rejected rather than
        fabricated into history; only the two real outcome states are
        accepted.
        """
        if state_name not in ("succeeded", "unknown"):
            raise ValueError(f"not a settleable outcome: {state_name!r}")
        if state_name == "succeeded" and not repair_id:
            raise ValueError("success requires a repair identity")
        if state_name == "unknown" and not error:
            raise ValueError("unknown outcome requires a reason")
        attempt_id = self._mine.get((proposal_id, version))
        if attempt_id is None:
            raise ValueError("settlement refused: no claimed attempt of "
                             "this run to settle")
        with self._locked():
            state, problem = self._read_state()
            if problem or state is None:
                raise RuntimeError(f"settlement refused: {problem or 'missing state'}")
            unit = state["units"].get(proposal_id) or {}
            history = (unit.get("versions", {}).get(version) or [])
            entry = next((a for a in reversed(history)
                          if a.get("id") == attempt_id), None)
            if entry is None or entry.get("state") != "claimed":
                raise ValueError("settlement refused: the claimed attempt "
                                 "is missing or already settled")
            entry["state"] = state_name
            entry["settled_at"] = datetime.datetime.now(
                datetime.timezone.utc).isoformat()
            if repair_id:
                entry["repair_id"] = repair_id
            if error:
                entry["error"] = error
            self._save(state)
            self._mine.pop((proposal_id, version), None)

    def has_unit(self, proposal_id: str) -> bool:
        with self._locked():
            state, problem = self._read_state()
            if problem:
                self.corrupt, self.corrupt_reason = True, problem
                return False
            if state is None:
                state = self._fresh_state()
                self._save(state)
            return proposal_id in state.get("units", {})

    def attempts_for(self, proposal_id: str, version: str) -> list:
        with self._locked():
            state, problem = self._read_state()
            if problem or state is None:
                return []
            unit = state.get("units", {}).get(proposal_id) or {}
            return (unit.get("versions", {}).get(version) or [])[:]

    def last_success(self, proposal_id: str, version: str) -> dict | None:
        """This version's latest succeeded attempt, or None - the durable
        evidence for zero-model mapping recovery.  An unresolved claim
        stops the walk: its liability comes first."""
        for attempt in reversed(self.attempts_for(proposal_id, version)):
            if attempt["state"] == "succeeded":
                return attempt
            if attempt["state"] in ("claimed", "unknown"):
                return None
        return None


def _legacy_attempts_exist(area: str, proposal_id: str) -> bool:
    """Is there pre-checkpoint repair evidence for this proposal?

    Historical prose-repairs entries and staged -rN attempts are real
    past invocations whose exact count cannot be reconciled offline, so a
    unit with such evidence must not start from a fresh zero count.
    """
    record_path = os.path.join(area, "prose-repairs.json")
    try:
        with open(record_path, encoding="utf-8") as handle:
            record = json.load(handle) or {}
    except (OSError, ValueError):
        record = {}
    for value in record.values():
        if isinstance(value, dict) and value.get("proposal_id") == proposal_id:
            return True
    root = os.path.join(area, "stage", "proposals")
    try:
        return any(name.startswith(proposal_id + "-r")
                   for name in os.listdir(root))
    except OSError:
        return False


def _unsupported(area: str) -> List[Dict[str, Any]]:
    """The notes that need a repair: the semantic assessment's failures AND
    the deterministic gates' findings (a figure the note does not describe,
    a source artefact it does not account for)."""
    out: List[Dict[str, Any]] = []
    path = os.path.join(area, "prose-assessment.json")
    try:
        record = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    def _as_list(value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value]
        return [str(value)]
    for page, value in sorted(record.items()):
        if value.get("verdict") != "SUPPORTED":
            out.append({"page_id": page, "verdict": value.get("verdict"),
                        "omissions": _as_list(value.get("omissions"))
                        + _as_list(value.get("contradicted")),
                        "source": "the source-first assessment"})
    # the deterministic gates speak about a PROPOSAL, not about a page: map
    # the proposal back to the pages its analysis record claims
    proposals: Dict[str, List[str]] = {}
    root = os.path.join(area, "stage", "proposals")
    for name in sorted(os.listdir(root)):
        if not name.endswith("-prose"):
            continue
        try:
            _fm, body = mtp.split_document(
                open(os.path.join(root, name[:-len("-prose")], "proposal.md"),
                     encoding="utf-8").read())
            payload = json.loads(body.strip())
        except (OSError, ValueError, IndexError):
            continue
        pages = []
        for page_id in payload.get("page_ids") or []:
            parts = str(page_id).split(":")
            if len(parts) == 3:
                pages.append(f"{parts[1][:12]}-p{int(parts[2][1:]):04d}")
        proposals[name] = pages
    for gate, file_name in (("the figure gate", "authored-figures.json"),
                            ("the destination gate",
                             "authored-destinations.json")):
        try:
            data = json.load(open(os.path.join(area, file_name),
                                  encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for note in data.get("detail") or []:
            if not note.get("problems"):
                continue
            for page in proposals.get(note["proposal_id"], []):
                out.append({"page_id": page, "verdict": "NOT SUPPORTED",
                            "omissions": list(note["problems"]),
                            "source": gate})
    return out


def _proposal_pages(area: str, proposal_id: str) -> List[str]:
    path = os.path.join(area, "stage", "proposals", proposal_id,
                        "proposal.md")
    if not os.path.exists(path):
        return []
    try:
        _fm, body = mtp.split_document(open(path, encoding="utf-8").read())
        payload = json.loads(body.strip())
    except (ValueError, IndexError):
        return []
    return payload.get("page_ids") or []


def _figure_inventory(payload: Dict[str, Any]) -> str:
    """The figures of the page with the exact words the note must quote."""
    lines: List[str] = []
    for index, figure in enumerate(payload.get("figure_observations") or [], 1):
        if isinstance(figure, str):
            lines.append(f"- figure {index}: {figure}")
            continue
        parts = [f"figure {index}"]
        for key in ("axes", "curves_or_objects", "regions", "labels"):
            value = figure.get(key)
            if not value:
                continue
            if isinstance(value, dict):
                for sub, items in value.items():
                    if items:
                        parts.append(f"{sub}: {items}")
            elif isinstance(value, (list, tuple)):
                flat = []
                for item in value:
                    if isinstance(item, dict):
                        flat.append(str(item.get("text") or item.get("label")
                                        or item))
                    else:
                        flat.append(str(item))
                if flat:
                    parts.append(f"{key}: {flat}")
            else:
                parts.append(f"{key}: {value}")
        lines.append("- " + "; ".join(parts))
    return "\n".join(lines) if lines else "(the page carries no figure)"


def _source_pages(area: str) -> Dict[str, tuple]:
    """page id -> (source file, physical page) of the course."""
    try:
        manifest = json.load(open(os.path.join(area, "course-manifest.json"),
                                  encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: Dict[str, tuple] = {}
    for source in manifest.get("sources", []):
        for page in source["pages"]:
            out["sha256:%s:p%06d" % (source["document_sha256"], page)] = (
                source["file"], page)
    return out


def _literal_text(area: str, payload: Dict[str, Any]) -> str:
    """The page's OWN text, verbatim: its titles, bullets and labels.

    The analysis record is a structured SUMMARY and does not carry them, so
    a note re-authored from the record alone DROPS content the earlier note
    had.  The literal text of the source page is what the note must keep.
    """
    pages = _source_pages(area)
    chunks: List[str] = []
    for page_id in payload.get("page_ids") or []:
        found = pages.get(page_id)
        if not found:
            continue
        path, number = found
        import slice_author
        text = slice_author._native_text(path, number)
        if text:
            chunks.append("--- %s (physical page %d) ---\n%s" % (
                os.path.basename(path), number, text[:6000]))
    return "\n\n".join(chunks)


def repair_one(area: str, proposal_id: str, omissions: List[str]) -> str:
    """Re-author one note WITH the missing items and stage it as a new proposal."""
    import vault
    # the analysis RECORD of the note (the '-prose' proposal is the prose
    # itself; its base holds the record the note is composed from)
    base = proposal_id[:-len("-prose")] if proposal_id.endswith("-prose") \
        else proposal_id
    record_path = os.path.join(area, "stage", "proposals", base,
                               "proposal.md")
    _fm, body = mtp.split_document(open(record_path, encoding="utf-8").read())
    payload = json.loads(body.strip())
    prompt = apn.PROSE_PROMPT.format(
        analysis=apn._analysis_text(payload))
    prompt += ("\n\nA PREVIOUS DRAFT OF THIS NOTE WAS ASSESSED AGAINST THE\n"
               "ORIGINAL PAGE AND THE ASSESSOR FOUND THESE ITEMS MISSING:\n"
               + "\n".join(f"- {item}" for item in omissions)
               + "\n\nTHE PAGE'S OWN TEXT, VERBATIM (its titles, bullets "
                 "and labels - the note MUST carry every one of them; do not "
                 "drop or summarise a single one):\n"
               + (_literal_text(area, payload) or "(the page has no extractable text)")
               + "\n\nTHE FIGURES OF THE PAGE, WITH THE EXACT WORDS TO USE:\n"
               + _figure_inventory(payload)
               + "\n\nWrite the note again, and INCLUDE every missing item "
                 "above, in the right section, from the analysis record AND "
                 "the page's own text above. "
                 "QUOTE every axis, label, curve and object of a figure "
                 "EXACTLY as the record writes it (the words, not a "
                 "paraphrase): a label that is not named verbatim counts as "
                 "missing.")
    prose = apn._call(prompt)
    prose = (prose or "").strip()
    if len(prose) < 120:
        return ""
    # a fresh id per attempt: a staged proposal id is immutable, so a
    # re-run must not try to replay different content under the same id
    base_id = proposal_id
    index = 1
    while os.path.exists(os.path.join(area, "stage", "proposals",
                                      f"{base_id}-r{index}")):
        index += 1
    new_id = f"{base_id}-r{index}"
    course_name = apn._course_for(payload, area)
    vault.stage_markdown(
        "note",
        title=payload.get("title"),
        course=course_name,
        tags=["whole-course"],
        source=payload.get("source_name") or "",
        created="2026-01-01",
        status="clean",
        body=prose,
        stage_root=os.path.join(area, "stage"),
        proposal_id=new_id)
    return new_id


def run(area: str = AREA) -> Dict[str, Any]:
    # the stage root is bound to the ISOLATED course vault: the writers must
    # point at it, never at the live vault
    import config
    old = {name: getattr(config, name)
           for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
    config.VAULT = os.path.join(area, "vault")
    config.NOTES = os.path.join(area, "vault", "01-Notes")
    config.PRACTICE = os.path.join(area, "vault", "04-Practice")
    config.MOCS = os.path.join(area, "vault", "05-MOCs")
    try:
        return _run(area)
    finally:
        for name, value in old.items():
            setattr(config, name, value)


def _run(area: str) -> Dict[str, Any]:
    unsupported = _unsupported(area)
    verdicts: Dict[str, Any] = {}
    try:
        verdicts = json.load(open(os.path.join(area, "prose-assessment.json"),
                                  encoding="utf-8"))
    except (OSError, ValueError):
        verdicts = {}
    record_path = os.path.join(area, "prose-repairs.json")
    record_malformed = ""
    record: dict = {}
    if os.path.exists(record_path):
        try:
            with open(record_path, encoding="utf-8") as handle:
                record = json.load(handle)
            if not isinstance(record, dict):
                record_malformed = "legacy record is not an object"
        except (OSError, ValueError):
            record_malformed = "legacy record is malformed"
    repaired: List[Dict[str, Any]] = []
    # group the pages by the note that carries them: a merged note covers
    # several pages and is ONE artefact, so it is re-authored once with the
    # items of all its pages (re-authoring it once per page spends a call per
    # page and leaves several replacements of the same note in the stage)
    groups: Dict[str, Dict[str, Any]] = {}
    skipped: List[str] = []
    for item in unsupported:
        page = item["page_id"]
        # a page is skipped only when it is actually SUPPORTED now: a page
        # that was repaired once and still fails must be repaired again
        # (each attempt stages a FRESH proposal id, so the evidence of every
        # attempt is kept).  The record holds one dict per page, and a
        # deterministic gate finding stands whatever the assessment says.
        current = verdicts.get(page)
        if isinstance(current, dict):
            current = current.get("verdict")
        if current == "SUPPORTED" and \
                item["source"] == "the source-first assessment":
            skipped.append(page)
            continue
        # the prose proposal whose analysis record claims this page
        target = None
        for name in sorted(os.listdir(os.path.join(area, "stage", "proposals"))):
            if not name.endswith("-prose"):
                continue
            digest, number = page.rsplit("-p", 1)
            for full in _proposal_pages(area, name[:-len("-prose")]):
                if full.split(":")[1][:12] == digest and \
                        int(full.split(":")[2].lstrip("p")) == int(number):
                    target = name
                    break
            if target:
                break
        if not target:
            skipped.append(page)
            continue
        group = groups.setdefault(target, {"pages": [], "items": []})
        if page not in group["pages"]:
            group["pages"].append(page)
        for text in item["omissions"]:
            if text not in group["items"]:
                group["items"].append(text)
    notes_repaired = 0
    blocked: list[dict[str, Any]] = []
    mapping_restored: List[Dict[str, Any]] = []
    gate = Allowance(area)

    def _merge_pages(pages: List[str], entry: Dict[str, Any]) -> str:
        """Merge ONLY this unit's pages into the FRESHEST record, under
        the same flock as the checkpoint, atomically: concurrent runs for
        other units never lose each other's mapping, and a malformed
        record blocks instead of being clobbered into a fresh one."""
        with gate._locked():
            fresh: dict = {}
            bad = ""
            if os.path.exists(record_path):
                try:
                    with open(record_path, encoding="utf-8") as handle:
                        fresh = json.load(handle)
                    if not isinstance(fresh, dict):
                        bad = "legacy record is not an object"
                except (OSError, ValueError):
                    bad = "legacy record is malformed"
            if bad:
                return bad
            for page in pages:
                fresh[page] = dict(entry)
            temp = record_path + ".tmp"
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(fresh, handle, indent=1, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, record_path)
        return ""

    if record_malformed:
        # a malformed legacy record is NOT an empty fresh start
        for target, group in sorted(groups.items()):
            blocked.append({"proposal_id": target,
                            "reason": record_malformed + ": fail closed",
                            "pages": list(group["pages"])})
        return {"unsupported": len(unsupported), "repaired": 0,
                "notes_repaired": 0, "skipped": skipped, "blocked": blocked,
                "mapping_restored": mapping_restored, "detail": [],
                "record": record_path}

    for target, group in sorted(groups.items()):
        version = _candidate_version(area, target)
        if version is None:
            blocked.append({"proposal_id": target, "version": None,
                            "reason": "candidate/source bytes missing: "
                                      "not a dispatchable version",
                            "pages": list(group["pages"])})
            continue
        # legacy evidence (pre-checkpoint prose-repairs entries or staged
        # -rN attempts) is a real past count we cannot reconcile offline:
        # the unit is blocked and reported, never silently given a fresh
        # zero count or auto-adopted
        if not gate.has_unit(target):
            if gate.corrupt:
                blocked.append({"proposal_id": target, "version": version,
                                "reason": gate.corrupt_reason,
                                "pages": list(group["pages"])})
                continue
            if _legacy_attempts_exist(area, target):
                blocked.append({"proposal_id": target, "version": version,
                                "reason": "legacy_attempts_unreconciled",
                                "pages": list(group["pages"])})
                continue
        findings_fp = hashlib.sha256(json.dumps(
            sorted(group["items"])).encode("utf-8")).hexdigest()
        # crash-after-success recovery: the durable history already holds
        # a settled success for THIS exact request - restore its mapping
        # with ZERO model calls when the artefact is really there, and
        # demand explicit reconciliation when it is not.  A DIFFERENT
        # fresh failure is not this request and may consume allowance.
        success = gate.last_success(target, version)
        settled_id = (str(success.get("repair_id") or "")
                      if success and success.get("findings") == findings_fp
                      else None)
        if settled_id:
            artefact = os.path.join(area, "stage", "proposals", settled_id,
                                    "proposal.md")
            if os.path.exists(artefact):
                bad = _merge_pages(group["pages"], {
                    "status": "repaired", "proposal_id": target,
                    "repaired_proposal_id": settled_id})
                if bad:
                    blocked.append({"proposal_id": target,
                                    "version": version, "reason": bad,
                                    "pages": list(group["pages"])})
                    continue
                for page in group["pages"]:
                    repaired.append({"page_id": page, "proposal_id": target,
                                     "repaired_proposal_id": settled_id})
                mapping_restored.append({"proposal_id": target,
                                         "repaired_proposal_id": settled_id,
                                         "pages": list(group["pages"])})
                continue
            blocked.append({"proposal_id": target, "version": version,
                            "reason": "mapping reconciliation required: "
                                      "succeeded repair artifact missing",
                            "pages": list(group["pages"])})
            continue
        allowed, reason, _attempt = gate.claim(target, version,
                                               findings=findings_fp)
        if not allowed:
            blocked.append({"proposal_id": target, "version": version,
                            "reason": reason, "pages": list(group["pages"])})
            continue
        try:
            new_id = repair_one(area, target, group["items"])
        except Exception as exc:  # noqa: BLE001 -- the outcome is unknown
            gate.settle(target, version, "unknown",
                        error=type(exc).__name__)
            blocked.append({"proposal_id": target, "version": version,
                            "reason": f"repair invocation failed: "
                                      f"{type(exc).__name__}",
                            "pages": list(group["pages"])})
            bad = _merge_pages(group["pages"], {
                "status": "repair_failed", "proposal_id": target})
            if bad:
                blocked.append({"proposal_id": target, "version": version,
                                "reason": bad, "pages": list(group["pages"])})
            continue
        if new_id:
            gate.settle(target, version, "succeeded", repair_id=new_id)
            notes_repaired += 1
        else:
            # an empty return is NOT verified non-generation evidence: the
            # claim stays unknown and blocks automatic replay
            gate.settle(target, version, "unknown", error="empty result")
            blocked.append({"proposal_id": target, "version": version,
                            "reason": "repair returned empty: held as unknown",
                            "pages": list(group["pages"])})
        entry = {"status": "repair_failed", "proposal_id": target}
        if new_id:
            entry = {"status": "repaired", "proposal_id": target,
                     "repaired_proposal_id": new_id}
        bad = _merge_pages(group["pages"], entry)
        if bad:
            blocked.append({"proposal_id": target, "version": version,
                            "reason": bad, "pages": list(group["pages"])})
            continue
        if new_id:
            for page in group["pages"]:
                repaired.append({"page_id": page, "proposal_id": target,
                                 "repaired_proposal_id": new_id})
    return {"unsupported": len(unsupported), "repaired": len(repaired),
            "notes_repaired": notes_repaired, "skipped": skipped,
            "blocked": blocked, "mapping_restored": mapping_restored,
            "detail": repaired, "record": record_path}


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
