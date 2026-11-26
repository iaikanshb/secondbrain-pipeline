#!/usr/bin/env python3
"""build_course_v2.py — run ONE catalogued course through the V2 lane into
the FRESH vault (Teaching Policy V2, docs/TEACHING_POLICY_V2.md).

    page-author (slice_author, resumable via whole_course.run)
 -> prose (author_prose_notes.run, policy v2 + TEXTBOOK PASSAGES)
 -> assess (assess_prose_notes.run over slice_assess, rule-7 exemptions)
 -> repair (repair_prose_notes.repair_one for omissions, capped rounds,
    re-assessed after each round)
 -> gates: every taught page SUPPORTED post-repair, 0 dangling wikilinks
    in the course's staged set, contract gate (verify_authored_contract)
 -> only then PUBLISH into the fresh vault via the reviewed primitives
    (vault_staging.prepare_promotion + publish_new/publish_existing, the
    exact pattern of backfill/publish_whole_course.py)

The OLD vault is READ-ONLY.  All staging happens INSIDE an isolated area
(the whole_course.patch_config pattern); only the final publish writes the
fresh vault, and only after every gate passes.  A failing gate leaves the
course staged, never partially published.

Cache reuse: page analysis is page-truth and policy-independent, so
--seed-from copies a previous area's done.json + authored-sections records
and staged analysis proposals into the fresh area; already-done pages make
ZERO model calls.  PROSE is re-authored under v2 (the contract changed) --
v1 prose is never reused.

Every stage is resumable through its own done file (whole_course done.json,
prose-authored.json, prose-assessment.json, prose-repairs.json).  The
provider touchpoints are injectable: run_course(..., callers={...}) accepts
"author" / "prose" / "assess" / "repair" / "publish" callables so tests run
fully offline.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
CATALOG_PATH = os.path.join(REPO, "docs", "COURSES_V2.json")
FRESH_VAULT_ENV = "SECONDBRAIN_VAULT"
AREA_ENV = "SECONDBRAIN_V2_AREA"
AREA_TEMPLATE = os.path.join(
    os.path.expanduser("~/.local/state/secondbrain-development"),
    "v2-course-{course}")
RECORD_PATH = os.path.join(REPO, "docs", "COURSE_PASS_{course}_V2.json")

# page-truth caches safe to seed from a previous area (policy-independent)
CACHE_FILES = ("done.json", "authored-sections.json",
               "authored-sections.analysis-records.json")
DEFAULT_REPAIR_ROUNDS = 2

WIKILINK = re.compile(r"\[\[([^\]\|#]+)", re.M)


# --------------------------------------------------------------------------
# small fail-loud helpers (every throwing FS call is wrapped and re-raised
# with context: a bad path STOPS the run, it never skips a page silently)
# --------------------------------------------------------------------------

def _makedirs(path: str) -> None:
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"cannot create directory {path}: {exc}") from exc


def _read_bytes(src: str, dst: str) -> None:
    try:
        with open(src, "rb") as a, open(dst, "wb") as b:
            b.write(a.read())
    except OSError as exc:
        raise RuntimeError(f"cannot copy {src} -> {dst}: {exc}") from exc


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError as exc:
        raise RuntimeError(f"cannot read {path}: {exc}") from exc


def _load(path: str, default: Any) -> Any:
    """Read one JSON file; unreadable/missing yields DEFAULT (resume-safe:
    an absent done file simply means 'nothing done yet')."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _dump(path: str, data: Any) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1, sort_keys=True)
    except OSError as exc:
        raise RuntimeError(f"cannot write {path}: {exc}") from exc


def _count(value: Any) -> int:
    """A recorded counter coerced to int; junk counts as 0, never crashes
    the summary of an otherwise finished run."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def default_area(course: str) -> str:
    """The isolated working area: env override, else the per-course default."""
    return os.path.expanduser(
        os.environ.get(AREA_ENV) or AREA_TEMPLATE.format(course=course))


# --------------------------------------------------------------------------
# stage modules (lazy: importing this file never imports the pipeline, and
# the COURSE_AREA env must be set BEFORE the area-bound modules load)
# --------------------------------------------------------------------------

def _modules(area: str) -> dict[str, Any]:
    """Import the stage modules bound to THIS area.

    The prose/assess/repair modules read the COURSE_AREA env at import
    time; where a module was already imported against another area (or the
    env landed too late), its area-derived module globals are re-pointed --
    the same runtime patching pattern as whole_course.patch_config, never
    an edit to an existing module.
    """
    os.environ["COURSE_AREA"] = area
    if REPO not in sys.path:
        sys.path.insert(0, REPO)
    import assess_prose_notes as anp
    import author_prose_notes as apn
    import merge_topic_proposals as mtp
    import repair_prose_notes as rpn
    import vault_staging as vs
    import verify_authored_contract as vac
    import whole_course as wc
    patchable: list[Any] = [mtp, apn, anp, rpn, vac]
    for mod in patchable:
        if getattr(mod, "AREA", area) != area:
            mod.AREA = area
    mtp.STAGE = os.path.join(area, "stage")
    mtp.ISOLATED_VAULT = os.path.join(area, "vault")
    apn.VAULT = os.path.join(area, "vault")
    return {"mtp": mtp, "apn": apn, "anp": anp, "rpn": rpn,
            "vac": vac, "wc": wc, "vs": vs}


# --------------------------------------------------------------------------
# seeding (cache reuse)
# --------------------------------------------------------------------------

def seed_area(src: str, dst: str) -> dict[str, Any]:
    """Copy page-truth caches + staged analysis proposals from a previous
    area.  NEVER overwrites: only missing files/dirs are copied, so the
    cached evidence of an interrupted seed survives intact."""
    src, dst = os.path.expanduser(src), os.path.expanduser(dst)
    if not os.path.isdir(src):
        raise ValueError(f"seed source area {src} does not exist")
    if not os.path.exists(os.path.join(src, "done.json")):
        raise ValueError(f"seed source area {src} has no done.json "
                         "(nothing to reuse)")
    _makedirs(dst)
    # the stage root must be initialized (bound to the NEW area's isolated
    # vault) BEFORE proposal dirs are copied in -- initialize_stage requires
    # an empty root, and the copied proposals must land inside a valid stage
    mods = _modules(dst)
    vault = os.path.join(dst, "vault")
    stage = os.path.join(dst, "stage")
    for sub in ("01-Notes", "04-Practice", "05-MOCs"):
        _makedirs(os.path.join(vault, sub))
    _makedirs(stage)
    if not os.path.exists(os.path.join(stage, ".stage-root-marker.json")):
        mods["vs"].initialize_stage(vault, stage)
    copied: list[str] = []
    for name in CACHE_FILES:
        s, d = os.path.join(src, name), os.path.join(dst, name)
        if os.path.exists(s) and not os.path.exists(d):
            _read_bytes(s, d)
            copied.append(name)
    src_props = os.path.join(src, "stage", "proposals")
    if os.path.isdir(src_props):
        import shutil
        dst_props = os.path.join(stage, "proposals")
        _makedirs(dst_props)
        try:
            names = sorted(os.listdir(src_props))
        except OSError as exc:
            raise RuntimeError(f"cannot list {src_props}: {exc}") from exc
        for name in names:
            # v1 prose proposals are superseded: policy v2 re-authors and
            # re-stages every '-prose' id, and a copied old proposal makes
            # the new staging replay the OLD vault identity (the
            # BaseConflictError incident of 26 Oct).  Page-analysis
            # proposals are page-truth and stay seedable.
            if name.endswith("-prose"):
                continue
            s = os.path.join(src_props, name)
            d = os.path.join(dst_props, name)
            if os.path.isdir(s) and not os.path.exists(d):
                try:
                    shutil.copytree(s, d)
                except OSError as exc:
                    raise RuntimeError(f"cannot copy proposals {s} -> {d}: "
                                       f"{exc}") from exc
                copied.append(f"stage/proposals/{name}")
    return {"source": src, "copied": copied}


def sync_seed_area(src: str, dst: str) -> dict[str, Any]:
    """Incrementally copy new page-truth caches and non-prose proposals from
    `src` into an existing `dst` area (used when new decks are added to a
    course). Preserves all existing entries and concept proposals in `dst`."""
    import shutil
    src, dst = os.path.expanduser(src), os.path.expanduser(dst)
    if not os.path.isdir(src) or not os.path.isdir(dst):
        raise ValueError(f"sync_seed_area requires existing dirs: {src} -> {dst}")
    copied_proposals = 0
    src_props = os.path.join(src, "stage", "proposals")
    dst_props = os.path.join(dst, "stage", "proposals")
    if os.path.isdir(src_props):
        _makedirs(dst_props)
        for name in sorted(os.listdir(src_props)):
            if name.endswith("-prose"):
                continue
            s = os.path.join(src_props, name)
            d = os.path.join(dst_props, name)
            if os.path.isdir(s) and not os.path.exists(d):
                shutil.copytree(s, d)
                copied_proposals += 1
    src_done = _load(os.path.join(src, "done.json"), {}) or {}
    dst_done = _load(os.path.join(dst, "done.json"), {}) or {}
    new_done = 0
    for pid, rec in src_done.items():
        if pid not in dst_done:
            dst_done[pid] = rec
            new_done += 1
    if new_done:
        _dump(os.path.join(dst, "done.json"), dst_done)
    src_secs = _load(os.path.join(src, "authored-sections.json"), []) or []
    dst_secs = _load(os.path.join(dst, "authored-sections.json"), []) or []
    seen_pids = {
        str((s.get("page_ids") or [""])[0])
        for s in dst_secs if isinstance(s, dict) and s.get("page_ids")}
    new_secs = 0
    for sec in src_secs:
        if not isinstance(sec, dict):
            continue
        pid = str((sec.get("page_ids") or [""])[0])
        if pid and pid not in seen_pids:
            dst_secs.append(sec)
            seen_pids.add(pid)
            new_secs += 1
    if new_secs:
        _dump(os.path.join(dst, "authored-sections.json"), dst_secs)
    src_manifest = os.path.join(src, "course-manifest.json")
    dst_manifest = os.path.join(dst, "course-manifest.json")
    if os.path.exists(src_manifest):
        shutil.copyfile(src_manifest, dst_manifest)
    return {"source": src, "copied_proposals": copied_proposals,
            "new_done": new_done, "new_sections": new_secs}


# --------------------------------------------------------------------------
# manifest / page helpers
# --------------------------------------------------------------------------

def short_page_id(full_id: str) -> str:
    """sha256:<sha>:p000001 -> <sha[:12]>-p0001 (the assessment's key form)."""
    parts = full_id.split(":")
    if len(parts) != 3:
        return full_id
    try:
        number = int(parts[2][1:])
    except ValueError:
        return full_id
    return f"{parts[1][:12]}-p{number:04d}"


def _manifest_pages(area: str) -> list[dict[str, Any]]:
    manifest = _load(os.path.join(area, "course-manifest.json"), None)
    if not manifest:
        raise ValueError(f"{area} has no course-manifest.json -- author the "
                         "course first (or seed from an area that has one)")
    out = []
    for spec in manifest["sources"]:
        for page in spec["pages"]:
            full = f"sha256:{spec['document_sha256']}:p{page:06d}"
            out.append({"full": full, "short": short_page_id(full),
                        "sha": spec["document_sha256"], "page": page,
                        "file": spec["file"]})
    return out


def _pending_pages(area: str, pages: list[str] | None = None) -> list[str]:
    done = _load(os.path.join(area, "done.json"), {}) or {}
    wanted = [p["full"] for p in _manifest_pages(area)
              if not pages or p["full"] in set(pages)]
    return [p for p in wanted if p not in done]


# --------------------------------------------------------------------------
# the default (real) callers
# --------------------------------------------------------------------------

def ensure_slice_manifest(area: str) -> bool:
    """Write slice-manifest.json from course-manifest.json when absent.

    assess_prose_notes -> slice_assess reads the SLICE manifest shape
    (sources[] with file/document_sha256/pages); the course area only
    ever wrote course-manifest.json, so every page silently lost its
    trusted image identity and assess dispatched zero calls. The course
    sources already carry the exact slice fields -- write the view once
    (pure file op) and leave an existing slice-manifest.json untouched.
    """
    slice_path = os.path.join(area, "slice-manifest.json")
    course = _load(os.path.join(area, "course-manifest.json"), {}) or {}
    sources = course.get("sources") or []
    if not sources:
        return False
    if os.path.exists(slice_path):
        existing = _load(slice_path, {}) or {}
        if (existing.get("derived_from") != "course-manifest.json"
                or existing.get("sources") == sources):
            return False
    _dump(slice_path, {"schema": "secondbrain-slice-manifest/1",
                       "name": course.get("name") or course.get("course") or "course",
                       "sources": sources,
                       "derived_from": "course-manifest.json"})
    return True


def backfill_relative_paths(area: str, anp: Any) -> int:
    """Patch done entries written before relative_path joined the contract.

    Older runs persisted {status, proposal_id, words}; _winners() and the
    gates need value["relative_path"] for every authored entry. The
    candidate list is the source of truth, so join on it here (pure file
    ops, no provider calls). Returns the number of patched entries.
    """
    done_path = os.path.join(area, "prose-authored.json")
    done = _load(done_path, {}) or {}
    patched = 0
    missing = [cid for cid, v in done.items()
               if isinstance(v, dict) and v.get("status") == "authored"
               and "relative_path" not in v]
    if not missing:
        return 0
    by_id = {c["id"]: c.get("relative_path")
             for c in (anp.candidates(area) or [])}
    for cid in missing:
        rel = by_id.get(cid)
        if rel:
            done[cid]["relative_path"] = rel
            patched += 1
    if patched:
        _dump(done_path, done)
    return patched


def reconcile_prose_orphans(area: str) -> list[str]:
    """Adopt orphaned '-prose' proposals into prose-authored.json.

    A crash between vault.stage_markdown and the prose-authored.json write
    leaves a staged proposal whose id is missing from the done ledger; the
    next run would re-author it and then die on the deterministic
    StagingError('proposed content differs').  The orphan IS a completed
    v2 authoring (assess gates its quality later), so adopt it: cheapest
    honest repair, preserves the spent authoring call.
    """
    done_path = os.path.join(area, "prose-authored.json")
    try:
        with open(done_path, encoding="utf-8") as handle:
            done = json.load(handle)
    except (OSError, ValueError):
        done = {}
    props_dir = os.path.join(area, "stage", "proposals")
    adopted: list[str] = []
    try:
        names = os.listdir(props_dir)
    except OSError:
        return adopted
    for name in names:
        if not name.endswith("-prose"):
            continue
        cid = name[:-len("-prose")]
        if cid in done:
            continue
        if not os.path.isfile(os.path.join(props_dir, name, "proposal.md")):
            continue  # incomplete orphan: not adoptable, next run re-stages
        done[cid] = {"proposal_id": name, "status": "authored",
                     "reconciled": "orphan adopted (crash between staging "
                                   "and done-write)"}
        adopted.append(cid)
    if adopted:
        _dump(done_path, done)
    return adopted


def default_callers(area: str) -> dict[str, Callable[..., Any]]:
    """The real provider touchpoints, injectable one for one in tests."""
    mods = _modules(area)
    wc, apn, anp, rpn = mods["wc"], mods["apn"], mods["anp"], mods["rpn"]

    def author(*, area: str, course: str, limit: int | None,
               pages: list[str] | None) -> dict[str, Any]:
        return wc.run(course=course, area=area, limit=limit, pages=pages)

    def prose(*, area: str) -> dict[str, Any]:
        return apn.run(area=area, limit=10 ** 6)

    def assess(*, area: str) -> dict[str, Any]:
        return anp.run(area=area, limit=10 ** 6)

    def repair(*, area: str, proposal_id: str,
               omissions: list[str]) -> str:
        return rpn.repair_one(area, proposal_id, omissions)

    def publish(*, fresh_vault: str, area: str,
                winners: dict[str, str], course: str) -> list[dict[str, Any]]:
        return publish_winners(fresh_vault, area, winners, course)

    return {"author": author, "prose": prose, "assess": assess,
            "repair": repair, "publish": publish}


# --------------------------------------------------------------------------
# repair stage (capped rounds, resumable via prose-repairs.json)
# --------------------------------------------------------------------------

def _record_repair(area: str, page_id: str, original: str,
                   replacement: str) -> None:
    path = os.path.join(area, "prose-repairs.json")
    data = _load(path, {})
    if not isinstance(data, dict):
        data = {}
    data[page_id] = {"proposal_id": original,
                     "repaired_proposal_id": replacement,
                     "status": "repaired"}
    _dump(path, data)


def _note_pages(area: str, mods: dict[str, Any]) -> dict[str, set]:
    """candidate id -> short page ids it teaches -- but only candidates
    that OWN a staged prose note (`<id>-prose`).  A seeded area can hold
    page-analysis bases with no prose of their own (the concept lane):
    picking one as a repair owner calls repair on a record that has no
    note to re-author, so repairs can never succeed (the 2026-11-04
    review finding)."""
    apn = mods["apn"]
    out: dict[str, set] = {}
    props = os.path.join(area, "stage", "proposals")
    if not os.path.isdir(props):
        return out
    for candidate in apn.candidates(area):
        if not os.path.isdir(os.path.join(props, candidate["id"] + "-prose")):
            continue
        pages = {short_page_id(str(p))
                 for p in candidate["payload"].get("page_ids") or []
                 if str(p).startswith("sha256:")}
        out[candidate["id"]] = pages
    return out


def repair_stage(area: str, mods: dict[str, Any],
                 callers: dict[str, Callable], rounds: int) -> dict[str, Any]:
    """Repair notes with unsupported pages, capped rounds, re-assessing
    after every round (a round with nothing unsupported is a no-op: zero
    provider calls)."""
    rpn = mods["rpn"]
    if not os.path.isdir(os.path.join(area, "stage", "proposals")):
        return {"rounds": [], "repair_calls": 0, "assess_calls": 0}
    note_pages = _note_pages(area, mods)
    record: dict[str, Any] = {"rounds": [], "repair_calls": 0,
                              "assess_calls": 0}
    for index in range(1, rounds + 1):
        unsupported = rpn._unsupported(area)
        if not unsupported:
            break
        # group the pages by the note that carries them: one note is ONE
        # repair (repair_one re-authors the whole note)
        per_note: dict[str, dict[str, Any]] = {}
        for entry in unsupported:
            page_id = entry["page_id"]
            owner = None
            for cid, pages_of in note_pages.items():
                if page_id in pages_of:
                    owner = cid
                    break
            if owner is None:
                continue
            slot = per_note.setdefault(owner, {"pages": [], "omissions": []})
            slot["pages"].append(page_id)
            slot["omissions"].extend(entry.get("omissions") or [])
        round_record: dict[str, Any] = {"round": index, "repaired": [],
                                        "failed": []}
        for pid, slot in sorted(per_note.items()):
            prose_pid = pid if pid.endswith("-prose") else f"{pid}-prose"
            # the policy cap is TOTAL repairs per original (2), not per
            # run: repeated driver passes minted -r3..-r29 and churned
            # identities forever (the 2026-11-04 oscillation).  Repair
            # proposals are named <BASE>-rN (no "-prose"), so the count
            # must match THAT form -- matching <base>-prose-rN silently
            # never matched and the cap never fired (2026-11-11).
            base_id = (prose_pid[:-len("-prose")]
                       if prose_pid.endswith("-prose") else prose_pid)
            existing = [d for d in os.listdir(
                os.path.join(area, "stage", "proposals"))
                if re.fullmatch(re.escape(base_id) + r"-r\d+", d)]
            if len(existing) >= DEFAULT_REPAIR_ROUNDS:
                round_record["failed"].append(
                    {"proposal_id": prose_pid,
                     "error": f"repair cap reached ({len(existing)} "
                              "existing repairs); note stays as-is"})
                continue
            try:
                new_id = callers["repair"](
                    area=area, proposal_id=prose_pid,
                    omissions=sorted(set(slot["omissions"])))
                record["repair_calls"] += 1
            except Exception as exc:  # noqa: BLE001 -- one note must not
                # stop the course; the failure is recorded and publish is
                # refused later if the page stays unsupported
                round_record["failed"].append(
                    {"proposal_id": prose_pid,
                     "error": f"{type(exc).__name__}: {exc}"})
                continue
            if not new_id:
                round_record["failed"].append(
                    {"proposal_id": prose_pid,
                     "error": "empty repair output"})
                continue
            # record for EVERY page of the note, not just the failing
            # subset: repair_one rewrites the whole body, so every page's
            # verdict is now bound to the replacement.  Recording only the
            # subset leaves the rest pointing at an older replacement --
            # a conflict that refuses the whole note (the 2026-11-04 CN
            # stall: 15 of 32 notes refused by divergent per-page maps).
            repaired_pages = note_pages.get(pid)
            if repaired_pages is None:
                repaired_pages = slot["pages"] or []
            for page_id in repaired_pages:
                _record_repair(area, page_id, prose_pid, new_id)
            round_record["repaired"].append(
                {"proposal_id": prose_pid, "replacement": new_id,
                 "pages": slot["pages"]})
        record["rounds"].append(round_record)
        if not round_record["repaired"]:
            break  # nothing changed: a re-assess would re-run identically
        # the repaired bodies are new identities: re-assess them (rule-7
        # exemptions still bound to the current scoped note content)
        callers["assess"](area=area)
        record["assess_calls"] += 1
    return record


# --------------------------------------------------------------------------
# winners, gates
# --------------------------------------------------------------------------

def _winners(area: str, mods: dict[str, Any]
             ) -> tuple[dict[str, str], dict[str, list[str]]]:
    """relative_path -> the proposal id whose body wins (the authored prose,
    replaced by its ONE repair where one exists), plus repair conflicts."""
    anp = mods["anp"]
    prose_done = _load(os.path.join(area, "prose-authored.json"), {}) or {}
    mapping, conflicts = anp._repair_map(area)
    winners: dict[str, str] = {}
    for _cid, value in sorted(prose_done.items()):
        if not isinstance(value, dict) or value.get("status") != "authored":
            continue
        rel, pid = value["relative_path"], value["proposal_id"]
        replacement = mapping.get(pid)
        if replacement and os.path.isdir(
                os.path.join(area, "stage", "proposals", replacement)):
            pid = replacement
        winners[rel] = pid
    return winners, conflicts


def _proposal_body(area: str, proposal_id: str) -> str:
    path = os.path.join(area, "stage", "proposals", proposal_id,
                        "proposal.md")
    return _read_text(path)


def gate_supported_pages(area: str) -> dict[str, Any]:
    """Every TAUGHT page must carry a SUPPORTED verdict post-repair; pages
    recorded blank are not taught (recorded, not a failure)."""
    done = _load(os.path.join(area, "done.json"), {}) or {}
    assessment = _load(os.path.join(area, "prose-assessment.json"),
                       {}) or {}
    failing, blank = [], []
    all_pages = _manifest_pages(area)
    for entry in all_pages:
        if (done.get(entry["full"]) or {}).get("status") == "blank":
            blank.append(entry["short"])
            continue
        verdict = (assessment.get(entry["short"]) or {}).get("verdict")
        if verdict != "SUPPORTED":
            failing.append({"page_id": entry["short"], "verdict": verdict})
    return {"taught": len(all_pages) - len(blank), "blank": blank,
            "failing": failing, "ok": not failing}


def gate_dangling_links(area: str, winners: dict[str, str],
                        fresh_vault: str | None = None) -> dict[str, Any]:
    """0 dangling wikilinks across the course's staged winning bodies; a
    link resolves against the course's own targets and every note that
    already exists in the fresh vault."""
    available = {os.path.splitext(os.path.basename(rel))[0]
                 for rel in winners}
    if fresh_vault:
        try:
            walk = list(os.walk(os.path.expanduser(fresh_vault)))
        except OSError as exc:
            raise RuntimeError(f"cannot walk fresh vault {fresh_vault}: "
                               f"{exc}") from exc
        for _root, _dirs, files in walk:
            for name in files:
                if name.endswith(".md"):
                    available.add(os.path.splitext(name)[0])
    lowered = {name.casefold() for name in available}
    dangling = []
    for rel, pid in sorted(winners.items()):
        for target in WIKILINK.findall(_proposal_body(area, pid)):
            target = target.strip()
            if target and target.casefold() not in lowered:
                dangling.append({"target": rel, "proposal_id": pid,
                                 "link": target})
    return {"checked": len(winners), "dangling": dangling,
            "ok": not dangling}


def gate_contract(area: str, winners: dict[str, str],
                  mods: dict[str, Any]) -> dict[str, Any]:
    """The policy contract gate: verify_authored_contract.check_note on
    every winning body (headings, sources, prose, no placeholders)."""
    failing = []
    for rel, pid in sorted(winners.items()):
        result = mods["vac"].check_note(area, pid)
        if result.get("problems"):
            failing.append({"target": rel, "proposal_id": pid,
                            "problems": result["problems"]})
    return {"checked": len(winners), "failing": failing, "ok": not failing}


# --------------------------------------------------------------------------
# publish (the reviewed primitives, exactly as publish_whole_course.py)
# --------------------------------------------------------------------------

def publish_winners(fresh_vault: str, area: str, winners: dict[str, str],
                    course: str) -> list[dict[str, Any]]:
    return _publish_winners_inner(fresh_vault, area, winners, course)


def _published_bodies(area: str) -> dict[str, set[str]]:
    """relative_path -> sha256 set of every payload this area has EVER
    published (from the publications journals).  A winner whose body sha is
    in this set was already published byte-identically; re-publishing it
    would clobber the live vault's post-publish enrichment (source links,
    page embeds, concept links) with the pre-enrichment staged body -- the
    2026-11-03 incident where a resume stripped concept links from every
    existing CN note."""
    import hashlib
    out: dict[str, set[str]] = {}
    pub_dir = os.path.join(area, "publish-stage", "publications")
    if not os.path.isdir(pub_dir):
        return out
    for pid in os.listdir(pub_dir):
        intent = _load(os.path.join(pub_dir, pid, "intent.json"), None)
        payload = os.path.join(pub_dir, pid, "payload.md")
        if not isinstance(intent, dict) or not os.path.isfile(payload):
            continue
        rel = intent.get("relative_path")
        if not rel:
            continue
        try:
            with open(payload, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
        except OSError:
            continue
        out.setdefault(rel, set()).add(digest)
    return out


def _publish_winners_inner(fresh_vault: str, area: str,
                           winners: dict[str, str],
                           course: str) -> list[dict[str, Any]]:
    """Byte-exact re-stage of each winner into ONE fresh publish stage root
    bound to the CURRENT fresh vault, prepare_promotion (verified backup),
    then publish_new / publish_existing(approved=True).  Any refusal is
    recorded, never forced.  A winner already published byte-identically
    whose target still exists is SKIPPED: the live file carries enrichment
    that a byte-exact republish would destroy."""
    if not fresh_vault:
        raise ValueError(f"publish needs ${FRESH_VAULT_ENV} to point at the "
                         "fresh vault -- refusing to guess a vault root")
    import hashlib
    vs = _modules(area)["vs"]
    fresh_vault = os.path.expanduser(fresh_vault)
    pub_stage = os.path.join(area, "publish-stage")
    _makedirs(pub_stage)
    if not os.path.exists(os.path.join(pub_stage, ".stage-root-marker.json")):
        vs.initialize_stage(fresh_vault, pub_stage)
    already = _published_bodies(area)
    results = []
    for rel in sorted(winners):
        pid = winners[rel]
        entry: dict[str, Any] = {"target": rel, "source_pid": pid}
        try:
            data = _proposal_body(area, pid).encode("utf-8")
            digest = hashlib.sha256(data).hexdigest()
            if (os.path.exists(os.path.join(fresh_vault, rel))
                    and digest in already.get(rel, set())):
                entry["result"] = "skipped_unchanged"
                results.append(entry)
                continue
            # stable per TARGET, not per position in this call: the index
            # form collided when a later run published a subset, and the
            # replay then refused with "relative path binding mismatch"
            new_pid = (f"{course}-v2pub-"
                       f"{hashlib.sha256(rel.encode()).hexdigest()[:10]}-000")
            vs.stage_proposal(fresh_vault, pub_stage, rel, data, new_pid)
            vs.prepare_promotion(fresh_vault, pub_stage, new_pid)
            if os.path.exists(os.path.join(fresh_vault, rel)):
                receipt = vs.publish_existing(fresh_vault, pub_stage,
                                              new_pid, approved=True)
            else:
                _makedirs(os.path.join(fresh_vault, os.path.dirname(rel)))
                receipt = vs.publish_new(fresh_vault, pub_stage, new_pid)
            entry.update(result="published", pid=new_pid,
                         receipt_state=receipt.get("state"))
        except Exception as exc:  # noqa: BLE001 -- a refusal is recorded,
            # never forced (the publish_whole_course.py pattern)
            entry["result"] = f"REFUSED: {type(exc).__name__}: {str(exc)[:160]}"
        results.append(entry)
    # enrichment pass: real PDF page links, page-image embeds, MOCs --
    # idempotent, no model calls; a failure is recorded, never forced
    published = [r for r in results if r.get("result") == "published"]
    if published:
        try:
            import link_enrichment
            stats = link_enrichment.enrich_vault(fresh_vault)
            results.append({"target": "<enrichment>", "result": "enriched",
                            **stats})
        except Exception as exc:  # noqa: BLE001
            results.append({"target": "<enrichment>",
                            "result": f"REFUSED: {type(exc).__name__}: "
                                      f"{str(exc)[:160]}"})
        # linking policy v2: model-judged concept links (registry-backed,
        # incremental). Opt-out with SECONDBRAIN_CONCEPT_LINKS=0.
        if os.environ.get("SECONDBRAIN_CONCEPT_LINKS", "1") != "0":
            try:
                import concept_linking
                winners_notes = list(winners.keys())
                basenames = [os.path.basename(w)[:-3] for w in winners_notes]
                cstats = concept_linking.run(fresh_vault, only=basenames)
                results.append({"target": "<concept-linking>",
                                "result": "linked", **{
                                    k: v for k, v in cstats.items()
                                    if isinstance(v, dict)}})
            except Exception as exc:  # noqa: BLE001
                results.append({"target": "<concept-linking>",
                                "result": f"REFUSED: {type(exc).__name__}: "
                                          f"{str(exc)[:160]}"})
    return results


# --------------------------------------------------------------------------
# the driver
# --------------------------------------------------------------------------

def run_course(course: str = "CMM",
               area: str | None = None,
               limit: int | None = None,
               pages: list[str] | None = None,
               stage_only: bool = False,
               publish_only: bool = False,
               seed_from: str | None = None,
               allow_incomplete: bool = False,
               repair_rounds: int = DEFAULT_REPAIR_ROUNDS,
               catalog_path: str = CATALOG_PATH,
               callers: dict[str, Callable[..., Any]] | None = None,
               record: bool = True) -> dict[str, Any]:
    """One course through the V2 lane.  stage_only stops before the gates;
    publish_only skips straight to gates + publish (staged work must
    already exist).  Failures are recorded per page/note; the course is
    never partially published."""
    area = os.path.expanduser(area or default_area(course))
    _makedirs(area)
    summary: dict[str, Any] = {
        "schema": "secondbrain.course-driver-v2/1", "course": course,
        "area": area,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "stages": {}, "provider_call_attempts": 0}
    injected = callers is not None
    callers = callers if callers is not None else default_callers(area)

    # ---- catalog (loud, build time only)
    catalog = _load(catalog_path, None)
    if not isinstance(catalog, dict) or course not in catalog:
        raise ValueError(f"unknown course {course!r} for catalog "
                         f"{catalog_path} (known: {sorted(catalog or {})})")
    summary["catalog_decks"] = list(catalog[course]["decks"])

    if not publish_only:
        if seed_from:
            summary["stages"]["seed"] = seed_area(seed_from, area)
        mods = _modules(area)
        # the course manifest: built only when absent (a seeded area reuses
        # the manifest its page caches are keyed by)
        if not os.path.exists(os.path.join(area, "course-manifest.json")):
            built = mods["wc"].build_manifest(course, area, catalog_path)
            summary["stages"]["manifest"] = built["course"]
        pending = _pending_pages(area, pages)
        if pending:
            started = time.time()
            result = callers["author"](area=area, course=course,
                                       limit=limit, pages=pages)
            summary["stages"]["author"] = {
                "pending_before": len(pending), "result": result,
                "seconds": round(time.time() - started, 1)}
            summary["provider_call_attempts"] += _count(
                (result or {}).get("processed_now"))
        else:
            summary["stages"]["author"] = {"pending_before": 0,
                                           "result": "nothing to do"}
        mods = _modules(area)
        summary["stages"]["prose_orphans_adopted"] = reconcile_prose_orphans(area)
        summary["stages"]["relative_paths_backfilled"] = backfill_relative_paths(area, mods["apn"])
        summary["stages"]["slice_manifest_written"] = ensure_slice_manifest(area)
        for stage_name in ("prose", "assess"):
            started = time.time()
            result = callers[stage_name](area=area)
            summary["stages"][stage_name] = {
                "result": result, "seconds": round(time.time() - started, 1)}
        prose_written = _count(
            (summary["stages"]["prose"]["result"] or {}).get("written"))
        summary["stages"]["prose_attempts"] = prose_written
        summary["provider_call_attempts"] += prose_written
        summary["stages"]["repair"] = repair_stage(
            area, mods, callers, rounds=repair_rounds)
        summary["provider_call_attempts"] += \
            summary["stages"]["repair"]["repair_calls"] + \
            summary["stages"]["repair"]["assess_calls"]
        if stage_only:
            summary["publish"] = "stage-only: gates and publish not run"
            if record:
                _dump(os.path.join(area, "course-driver.json"), summary)
            return summary

    # ---- gates
    mods = _modules(area)
    winners, conflicts = _winners(area, mods)
    if not winners:
        raise ValueError(f"{area}: no authored prose notes -- nothing to "
                         "gate or publish")
    supported = gate_supported_pages(area)
    links = gate_dangling_links(area, winners,
                                os.environ.get(FRESH_VAULT_ENV))
    contract = gate_contract(area, winners, mods)
    summary["gates"] = {
        "supported_pages": supported, "dangling_links": links,
        "contract": contract, "repair_conflicts": conflicts,
        "ok": supported["ok"] and links["ok"] and contract["ok"]}

    fresh_vault = os.environ.get(FRESH_VAULT_ENV)
    excluded: list[dict[str, Any]] = []
    if not summary["gates"]["ok"]:
        if not allow_incomplete:
            summary["publish"] = (
                "REFUSED: gates failed "
                f"({len(supported['failing'])} unsupported pages, "
                f"{len(links['dangling'])} dangling links, "
                f"{len(contract['failing'])} contract failures); the course "
                "stays staged, nothing published")
            if record:
                _dump(os.path.join(area, "course-driver.json"), summary)
            return summary
        # --allow-incomplete: publish only the notes whose every taught
        # page is SUPPORTED; record exactly what was excluded and why
        failing_pages = {f["page_id"] for f in supported["failing"]}
        note_pages = _note_pages(area, mods)
        prose_done = _load(os.path.join(area, "prose-authored.json"),
                           {}) or {}
        cid_of = {value.get("proposal_id"): cid
                  for cid, value in prose_done.items()
                  if isinstance(value, dict)}
        complete: dict[str, str] = {}
        for rel, pid in winners.items():
            cid = cid_of.get(pid) or cid_of.get(pid.rsplit("-r", 1)[0])
            bad = sorted(note_pages.get(cid or "", set()) & failing_pages)
            if bad:
                excluded.append({"target": rel, "proposal_id": pid,
                                 "reason": "unsupported pages",
                                 "pages": bad})
            else:
                complete[rel] = pid
        winners = complete
    if not winners:
        summary["publish"] = "REFUSED: no complete notes to publish"
        summary["excluded"] = excluded
        if record:
            _dump(os.path.join(area, "course-driver.json"), summary)
        return summary
    started = time.time()
    results = callers["publish"](fresh_vault=fresh_vault, area=area,
                                 winners=winners, course=course)
    published = [r for r in results if r["result"] == "published"]
    skipped = [r for r in results if r["result"] == "skipped_unchanged"]
    refused = [r for r in results
               if r["result"] not in ("published", "skipped_unchanged")]
    summary["publish"] = {"fresh_vault": fresh_vault,
                          "published": len(published),
                          "skipped_unchanged": len(skipped),
                          "refused": len(refused),
                          "results": results,
                          "excluded": excluded,
                          "seconds": round(time.time() - started, 1)}

    if record and not injected:
        # a docs/ pass record asserts a REAL run happened; injected callers
        # (tests) never write it -- the CMM_V2 residue incident of 26 Oct
        record_path = RECORD_PATH.format(course=course)
        _dump(record_path, {
            "schema": "secondbrain.course-pass-v2/1",
            "date": time.strftime("%Y-%m-%d"),
            "course": course,
            "policy": "docs/TEACHING_POLICY_V2.md",
            "area": area,
            "what_passed": {
                "taught_pages": supported["taught"],
                "blank_pages": supported["blank"],
                "unsupported_pages": supported["failing"],
                "notes_published": len(published),
                "notes_refused": len(refused),
                "notes_excluded_incomplete": excluded,
            },
            "gates": {"supported_pages": supported["ok"],
                      "dangling_links": links["ok"],
                      "contract": contract["ok"]},
            "publication": summary["publish"],
            "stages": summary["stages"],
            "provider_call_attempts": summary["provider_call_attempts"],
        })
        summary["record"] = record_path
    _dump(os.path.join(area, "course-driver.json"), summary)
    return summary


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course", default="CMM")
    parser.add_argument("--area", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--pages", nargs="*", default=None,
                        help="page ids (sha256:<sha>:pNNNNNN)")
    parser.add_argument("--seed-from", default=None,
                        help="copy page-truth caches from a previous area")
    parser.add_argument("--repair-rounds", type=int,
                        default=DEFAULT_REPAIR_ROUNDS)
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument("--publish-only", action="store_true")
    parser.add_argument("--allow-incomplete", action="store_true")
    parser.add_argument("--catalog", default=CATALOG_PATH)
    parser.add_argument("--no-record", action="store_true",
                        help="do not write docs/COURSE_PASS_<COURSE>_V2.json")
    args = parser.parse_args(argv)
    summary = run_course(
        course=args.course, area=args.area, limit=args.limit,
        pages=args.pages, stage_only=args.stage_only,
        publish_only=args.publish_only, seed_from=args.seed_from,
        allow_incomplete=args.allow_incomplete,
        repair_rounds=args.repair_rounds, catalog_path=args.catalog,
        record=not args.no_record)
    print(json.dumps(summary, indent=1, default=str))
    publish = summary.get("publish")
    if isinstance(publish, dict):
        return 0 if publish.get("refused") == 0 else 1
    if isinstance(publish, str) and publish.startswith("REFUSED"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
