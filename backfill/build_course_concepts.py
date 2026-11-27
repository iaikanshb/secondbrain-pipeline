#!/usr/bin/env python3
"""build_course_concepts.py — run ONE catalogued course through the V3
theory-first lane (docs/TEACHING_POLICY_V3.md).

    seed (page-truth caches from the v2 area -- zero model calls)
 -> spine (build_spine: one structuring call)
 -> coverage audit (deterministic; every taught page assigned)
 -> author (author_concepts: one note per concept)
 -> assess + repair + gates + publish  (REUSED from build_course_v2:
    the per-page SUPPORTED gate, capped repairs, skip-unchanged publish,
    enrichment + concept linking)
 -> supersede the course's per-slide notes the spine replaced
 -> study plan (00-Daily-Study-Plan.md)

The concept lane runs in its OWN area (default ~/.local/state/
secondbrain-development/v2-concepts-<course>) so the assessment lane sees
only concept proposals.  The v2 area is read-only seed material.

    usage: build_course_concepts.py --course CN [--no-supersede ...]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)  # build_course_v2 lives flat beside this driver

import author_concepts
import build_spine
import coverage_audit
import study_plan
from build_course_v2 import (  # noqa: E402 -- the reused lane
    FRESH_VAULT_ENV, _modules, _winners, ensure_slice_manifest,
    gate_contract, gate_dangling_links, gate_supported_pages,
    publish_winners, repair_stage, seed_area, sync_seed_area,
    default_area as v2_area, reconcile_prose_orphans,
    backfill_relative_paths)

STATE = os.path.expanduser("~/.local/state/secondbrain-development")
FRONTMATTER_COURSE = re.compile(r"^course:\s*(\S+)", re.M)


def concept_area(course: str) -> str:
    return os.environ.get("SECONDBRAIN_CONCEPTS_AREA") or os.path.join(
        STATE, f"v2-concepts-{course}")


def supersede_old_notes(fresh_vault: str, course: str,
                        keep: set[str], area: str) -> list[str]:
    """Delete the course's notes the concept spine replaced (frontmatter
    course match, basename not among the concept notes).  Journaled in
    <area>/superseded.json; the vault's git history is the backup."""
    notes_dir = os.path.join(fresh_vault, "01-Notes")
    removed: list[str] = []
    for name in sorted(os.listdir(notes_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(notes_dir, name)
        try:
            with open(path, encoding="utf-8") as handle:
                head = handle.read(600)
        except OSError:
            continue
        match = FRONTMATTER_COURSE.search(head[:400])
        if match is None or match.group(1) != course:
            continue
        if name[:-3] in keep:
            continue
        os.remove(path)
        removed.append(name)
    if removed:
        journal = os.path.join(area, "superseded.json")
        record = {"superseded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                 time.gmtime()),
                  "course": course, "notes": removed}
        with open(journal, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1)
    return removed


COVERAGE_PAIR = re.compile(r"([^:\n>]+?\.pdf) p\.(\d+)")


def supersede_covered_notes(fresh_vault: str, course: str, area: str,
                            published: set[str]) -> list[str]:
    """Delete the per-slide notes whose pages are ALL taught by a concept
    note that actually published.

    Blanket supersession after a partially successful publish would delete
    the notes of the concepts that were excluded for unverified pages
    (recoverable only from git).  Coverage is decided from the vault's own
    Coverage seal: every `deck p.N` the note claims must belong to a
    published concept, otherwise the note stays.
    """
    syllabus = json.load(open(os.path.join(area, "syllabus-manifest.json"),
                              encoding="utf-8"))
    manifest = json.load(open(os.path.join(area, "course-manifest.json"),
                              encoding="utf-8"))
    deck_of = {s["document_sha256"]: os.path.basename(str(s["file"]))
               for s in manifest.get("sources") or []}
    by_title = {c.get("note_basename") or c["canonical_title"]:
                c["concept_id"] for c in syllabus.get("concepts") or []}
    covered: set[tuple[str, int]] = set()
    for concept in syllabus.get("concepts") or []:
        title = concept.get("note_basename") or concept["canonical_title"]
        if title not in published:
            continue
        for page_id in concept.get("assigned_slide_ids") or []:
            match = re.match(r"sha256:([0-9a-f]{64}):p(\d+)", page_id)
            if match and match.group(1) in deck_of:
                covered.add((deck_of[match.group(1)], int(match.group(2))))
    if not covered:
        return []
    notes_dir = os.path.join(fresh_vault, "01-Notes")
    removed: list[str] = []
    for name in sorted(os.listdir(notes_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(notes_dir, name)
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            continue
        head = text[:400]
        if "concept_id:" in text[:800]:
            continue  # a concept note is not superseded by another
        match = FRONTMATTER_COURSE.search(head)
        if match is None or match.group(1) != course:
            continue
        pairs = {(deck.strip(), int(number))
                 for deck, number in COVERAGE_PAIR.findall(text)}
        if not pairs or not pairs <= covered:
            continue
        os.remove(path)
        removed.append(name)
    if removed:
        journal = os.path.join(area, "superseded.json")
        record = {"superseded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                 time.gmtime()),
                  "course": course, "notes": removed,
                  "rule": "every page taught by a published concept"}
        with open(journal, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=1)
    return removed


def run_course(course: str = "CN", area: str | None = None,
               seed_from: str | None = None, supersede: bool = True,
               publish: bool = True, repair_rounds: int = 2,
               callers: dict | None = None, allow_incomplete: bool = False
               ) -> dict[str, Any]:
    area = os.path.expanduser(area or concept_area(course))
    seed_from = os.path.expanduser(seed_from or v2_area(course))
    # injectable provider touchpoints (tests run fully offline)
    def _default_assess(*, area):
        # DIRECT lane: the RequestGuard's native transport froze the run
        # when the free lane died (2026-11-06).  Dispatch through the
        # ordinary client (free key rotation + 503 breaker, request-ledger
        # fail-closed), then RECORD verdicts from the receipts without a
        # second dispatch (only=[sentinel] empties the guard batch; the
        # receipts are the evidence).
        import direct_assess
        # dispatch AND record in one process (identity stability)
        return direct_assess.dispatch(area)

    defaults = {
        "spine": lambda: build_spine.run(area),
        "extend_spine": lambda new_ids: build_spine.extend(area, new_ids),
        "author": lambda: author_concepts.run(area),
        # keyword form: repair_stage re-assesses with callers["assess"](area=...)
        "assess": _default_assess,
        "repair": author_concepts.repair_one,
        "publish": lambda fresh_vault_, area_, winners_: publish_winners(
            fresh_vault_, area_, winners_, course),
    }
    if callers:
        defaults.update(callers)
    callers = defaults
    summary: dict[str, Any] = {
        "schema": "secondbrain.concept-driver/1", "course": course,
        "area": area, "stages": {}}

    # ---- seed + spine + coverage
    syllabus_path = os.path.join(area, "syllabus-manifest.json")
    if not os.path.exists(syllabus_path):
        seed_area(seed_from, area)
        # seed_area copies the page-truth caches but not the manifest (the
        # v2 lane rebuilds it; this lane reads the seeded course as-is)
        manifest_src = os.path.join(seed_from, "course-manifest.json")
        manifest_dst = os.path.join(area, "course-manifest.json")
        if not os.path.exists(manifest_dst) and os.path.exists(manifest_src):
            import shutil
            shutil.copyfile(manifest_src, manifest_dst)
    elif (os.path.isdir(seed_from)
          and os.path.exists(os.path.join(seed_from, "course-manifest.json"))
          and os.path.exists(os.path.join(area, "course-manifest.json"))):
        # Incremental course update: if seed_from gained new decks/pages
        # (strict superset), sync only the new page-truth caches and extend
        # the spine over the unassigned new pages without touching existing
        # concepts or burning quota on unchanged pages.
        def _manifest_ids(path: str) -> set[str]:
            m = json.load(open(path, encoding="utf-8"))
            return {f"sha256:{s['document_sha256']}:p{p:06d}"
                    for s in m.get("sources") or []
                    for p in s.get("pages") or []}
        src_ids = _manifest_ids(os.path.join(seed_from, "course-manifest.json"))
        dst_ids = _manifest_ids(os.path.join(area, "course-manifest.json"))
        if src_ids > dst_ids:
            sync_info = sync_seed_area(seed_from, area)
            syl_cur = json.load(open(syllabus_path, encoding="utf-8"))
            assigned = {p for c in syl_cur.get("concepts") or []
                        for p in c.get("assigned_slide_ids") or []}
            done_path = os.path.join(area, "done.json")
            done_cur = (json.load(open(done_path, encoding="utf-8"))
                        if os.path.exists(done_path) else {})
            blank = {p for p, v in done_cur.items()
                     if isinstance(v, dict) and v.get("status") == "blank"}
            new_non_blank = sorted(src_ids - assigned - blank)
            if new_non_blank:
                callers["extend_spine"](new_non_blank)
            summary["stages"]["incremental_sync"] = {
                **sync_info, "new_pages": len(new_non_blank)}
    syllabus = callers["spine"]()
    summary["stages"]["spine"] = {"concepts": len(syllabus["concepts"])}
    coverage = coverage_audit.audit(area)
    summary["stages"]["coverage"] = coverage
    if not coverage["ok"]:
        summary["refused"] = ("coverage audit failed: "
                              f"{len(coverage['unassigned'])} unassigned, "
                              f"{len(coverage['unknown_ids'])} unknown")
        return summary

    # ---- author (resumable), then the reused v2 lane against this area
    authored = callers["author"]()
    summary["stages"]["author"] = authored
    mods = _modules(area)
    summary["stages"]["prose_orphans_adopted"] = reconcile_prose_orphans(area)
    summary["stages"]["relative_paths_backfilled"] = backfill_relative_paths(
        area, mods["apn"])
    summary["stages"]["slice_manifest_written"] = ensure_slice_manifest(area)

    summary["stages"]["assess"] = callers["assess"](area=area)
    summary["stages"]["repair"] = repair_stage(
        area, mods, callers, rounds=repair_rounds)

    # ---- gates (reused)
    winners, conflicts = _winners(area, mods)
    if not winners:
        summary["refused"] = "no authored concept notes to gate"
        return summary
    supported = gate_supported_pages(area)
    links = gate_dangling_links(area, winners,
                                os.environ.get(FRESH_VAULT_ENV))
    contract = gate_contract(area, winners, mods)
    summary["gates"] = {"supported_pages": supported,
                        "dangling_links": links, "contract": contract,
                        "repair_conflicts": conflicts,
                        "ok": supported["ok"] and links["ok"]
                        and contract["ok"]}
    if not summary["gates"]["ok"] and allow_incomplete:
        # publish only notes whose every page is SUPPORTED; record the
        # excluded ones with their failing pages (the v2 semantics)
        failing = {f["page_id"] for f in supported["failing"]}
        from build_course_v2 import _note_pages as note_pages_of
        pages_of = note_pages_of(area, mods)
        cid_of = {v.get("proposal_id"): cid for cid, v in
                  json.load(open(os.path.join(area, "prose-authored.json"))
                             ).items() if isinstance(v, dict)}
        excluded = []
        complete = {}
        for rel, pid in winners.items():
            base = pid[:-len("-prose")] if pid.endswith("-prose") else pid
            base = re.sub(r"-r\d+$", "", base)
            bad = sorted(pages_of.get(base, set()) & failing)
            if bad:
                excluded.append({"target": rel, "proposal_id": pid,
                                 "pages": bad})
            else:
                complete[rel] = pid
        summary["excluded_incomplete"] = excluded
        winners = complete
        summary["gates"]["ok"] = bool(winners) and links["ok"] \
            and gate_contract(area, winners, mods)["ok"]
    if not summary["gates"]["ok"]:
        summary["refused"] = ("gates failed: "
                              f"{len(supported['failing'])} unsupported, "
                              f"{len(links['dangling'])} dangling, "
                              f"{len(contract['failing'])} contract")
        return summary

    # ---- publish (skip-unchanged, enrichment + concept linking inside)
    fresh_vault = os.environ.get(FRESH_VAULT_ENV)
    if publish:
        started = time.time()
        results = callers["publish"](fresh_vault, area, winners)
        # "<enrichment>"/"enriched" is a stage marker publish records in
        # the same list, not a refusal (counting it as one made every
        # course exit 1 and blocked supersession -- CMM, 2026-11-11)
        ok_kinds = ("published", "skipped_unchanged", "enriched")
        published = [r for r in results if r.get("result") == "published"]
        refused = [r for r in results
                   if r.get("result") not in ok_kinds]
        summary["publish"] = {"published": len(published),
                              "refused": len(refused), "results": results,
                              "seconds": round(time.time() - started, 1)}
    else:
        summary["publish"] = "skipped (--no-publish)"

    # ---- supersede + study plan.  Supersede ONLY after a fully
    # successful publish: with --no-publish or any refusal the old notes
    # must survive (their replacements are not in the vault).
    pub = summary.get("publish")
    publish_succeeded = (isinstance(pub, dict)
                         and pub.get("refused") == 0
                         and (pub.get("published") or 0)
                         + (pub.get("skipped_unchanged") or 0) > 0)
    if supersede and fresh_vault and publish_succeeded:
        keep = {os.path.basename(rel)[:-3] for rel in winners}
        # A note excluded for unverified pages has no replacement in the
        # vault, so only supersede the per-slide notes whose pages are ALL
        # taught by a concept note that published (blanket supersession
        # would drop that coverage; recoverable only from vault git).
        if summary.get("excluded_incomplete"):
            summary["supersede_rule"] = "covered-only"
            removed = supersede_covered_notes(fresh_vault, course, area,
                                              keep)
        else:
            removed = supersede_old_notes(fresh_vault, course, keep, area)
        summary["superseded"] = len(removed)
        if removed:
            # publish wrote the MOCs BEFORE the deletes: regenerate the
            # deterministic ones so no MOC lists a superseded note (both
            # are model-free)
            import concept_linking
            import link_enrichment
            os.makedirs(os.path.join(fresh_vault, "linking"),
                        exist_ok=True)
            summary["stages"]["mocs_rebuilt"] = {
                "concepts": concept_linking.write_concept_mocs(fresh_vault),
                "decks": link_enrichment.synthesize_mocs(fresh_vault)}

    # linking policy v2: the FULL model-judged lane.  `only` scopes the map
    # to this course's notes; judge/inject stay vault-wide (their candidate
    # hash makes them incremental, zero calls when nothing changed), so an
    # older note can link to what this course just published and vice
    # versa.  Opt out with SECONDBRAIN_CONCEPT_LINKS=0.
    if publish and fresh_vault and os.environ.get(
            "SECONDBRAIN_CONCEPT_LINKS", "1") != "0":
        try:
            import concept_linking
            basenames = [os.path.basename(rel)[:-3] for rel in winners]
            summary["stages"]["linking"] = concept_linking.run(
                fresh_vault, only=basenames)
        except Exception as exc:  # noqa: BLE001 -- additive, recorded
            summary["stages"]["linking"] = {"error": str(exc)[:140]}

    # Restore/refresh unified `> [!info] Connections` spine callout across
    # repaired and newly published notes (absorbing any `## Related notes`).
    if publish and fresh_vault:
        try:
            import connections
            summary["stages"]["connections"] = connections.apply(
                area, fresh_vault)
        except Exception as exc:  # noqa: BLE001 -- additive, recorded
            summary["stages"]["connections"] = {"error": str(exc)[:140]}

    # MOC metadata + the course hub: the MOC layer carries properties so a
    # `course:` filter navigates it (the user's primary navigation), and
    # the hub replaces the study plan as the course entry point
    if fresh_vault:
        try:
            import subprocess
            summary["stages"]["mocs"] = json.loads(subprocess.run(
                [sys.executable, os.path.join(HERE, "moc_metadata.py"),
                 fresh_vault, area], capture_output=True, text=True,
                check=True).stdout or "{}")
        except Exception as exc:  # noqa: BLE001 -- metadata is additive
            summary["stages"]["mocs"] = {"error": str(exc)[:140]}

    # figures: a separate reasoning call per concept selects the
    # load-bearing diagrams, then integrate_figures places each one at the
    # passage that explains it (one surface, no appendix callouts)
    if fresh_vault:
        try:
            import direct_assess
            import integrate_figures
            summary["stages"]["figures"] = {
                "curation": direct_assess.curate_figures(area)}
            integrate_figures.main([area, fresh_vault, "--workers", "4"])
        except Exception as exc:  # noqa: BLE001 -- figures are additive
            summary["stages"]["figures"] = {"error": str(exc)[:140]}
    try:
        plan = study_plan.generate(area, fresh_vault)
    except ValueError as exc:  # a bad syllabus must not lose the run record
        plan = {"error": f"study plan failed: {exc}"}
    summary["stages"]["study_plan"] = plan

    with open(os.path.join(area, "concept-driver.json"), "w",
              encoding="utf-8") as handle:
        json.dump(summary, handle, indent=1, default=str)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course", default="CN")
    parser.add_argument("--area", default=None)
    parser.add_argument("--seed-from", default=None)
    parser.add_argument("--no-supersede", action="store_true")
    parser.add_argument("--no-publish", action="store_true")
    parser.add_argument("--repair-rounds", type=int, default=2)
    parser.add_argument("--allow-incomplete", action="store_true",
                        help="publish complete notes, exclude + record "
                             "notes whose pages are not all SUPPORTED")
    args = parser.parse_args(argv)
    summary = run_course(args.course, area=args.area,
                         seed_from=args.seed_from,
                         supersede=not args.no_supersede,
                         publish=not args.no_publish,
                         repair_rounds=args.repair_rounds,
                         allow_incomplete=args.allow_incomplete)
    print(json.dumps(summary, indent=1, default=str))
    if summary.get("refused"):
        return 1
    pub = summary.get("publish")
    return 0 if not isinstance(pub, dict) or pub.get("refused") == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
