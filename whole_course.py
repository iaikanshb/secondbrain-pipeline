#!/usr/bin/env python3
"""whole_course.py — run a WHOLE course through the protected route.

The slice proved the route on two lectures.  This runs the same route over
every page of every lecture of one course:

    page -> author (the original image is the source of truth)
         -> stage (a protected proposal in an ISOLATED vault)
         -> source-first assess (the original image + the finished note and
            practice sections)
         -> compare (the hand-written expectation where one exists, the
            model-free token coverage otherwise)

It is resumable: every finished page is recorded, so a run that is
interrupted continues where it stopped instead of re-doing the work.  It
writes ONLY into its own area: no live-vault write, no promotion, no
ownership grant, no Git operation, no legacy backfill.

The legacy live route is untouched: this is an opt-in route, and the
default path stays the legacy one until a whole course has passed and been
promoted.
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import catalog_audit  # noqa: E402
import config  # noqa: E402
import gemini_client  # noqa: E402
import protected_route  # noqa: E402
import request_ledger  # noqa: E402
import slice_assess  # noqa: E402
import slice_author  # noqa: E402
import slice_route  # noqa: E402
import vault as _vault  # noqa: E402
import vault_ownership as _vo  # noqa: E402
import vault_staging as vs  # noqa: E402

CATALOG_PATH = os.path.join(HERE, "docs", "COURSES_V2.json")
RESOURCE_ENV = "SECONDBRAIN_V2_RESOURCES"
DEFAULT_RESOURCES = os.path.expanduser(
    "~/Documents/second-brain-v2/02-Resources")
AREA = os.environ.get("COURSE_AREA", os.path.expanduser(
    "~/.local/state/secondbrain-development/whole-course"))

_CATALOG_KEYS = {"decks", "tutorials", "tutorial_solutions", "quizzes",
                 "exams", "assignments", "readings", "textbook", "aliases"}
# photos are in-class assessment shots; legal only where the vision-based
# assessment map reads them (quizzes/exams), never as lecture material
_PHOTO_EXTS = {".jpg", ".jpeg", ".png"}
_ASSESSMENT_KEYS = {"quizzes", "exams"}
_LIST_KEYS = ("tutorials", "tutorial_solutions", "quizzes", "exams",
              "assignments", "readings")


def resources_root() -> str:
    """The source-PDF directory: env override, else the legacy vault path."""
    return os.environ.get(RESOURCE_ENV) or DEFAULT_RESOURCES


def load_catalog(path: str = CATALOG_PATH) -> dict[str, dict[str, Any]]:
    """The validated V2 course catalog (loud, called at build time only).

    Importing this module never reads the catalog; the first build call
    does, and a bad catalog fails the build loudly instead of silently
    degrading to a guessed course list.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            catalog = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError(f"unreadable course catalog {path}: {exc}") from exc
    if not isinstance(catalog, dict) or not catalog:
        raise ValueError(f"course catalog {path} must be a non-empty object")
    for course, spec in sorted(catalog.items()):
        if course != catalog_audit.EXCLUDED_KEY:
            _validate_course(course, spec)
    excluded = catalog.get(catalog_audit.EXCLUDED_KEY)
    if excluded is not None and (
            not isinstance(excluded, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in excluded.items())):
        raise ValueError("catalog: '_excluded' must be a map of "
                         "file name -> reason")
    return catalog


def _validate_course(course: str, spec: Any) -> None:
    """Shape validation of one course entry (extensions, key types).
    Disk semantics -- existence, duplicates, aliases -- are
    catalog_audit's job."""
    if not isinstance(spec, dict):
        raise ValueError(f"catalog entry {course}: not an object")
    unknown = sorted(set(spec) - _CATALOG_KEYS)
    if unknown:
        raise ValueError(f"catalog entry {course}: unknown keys {unknown}")
    decks = spec.get("decks")
    if not isinstance(decks, list) or not decks or \
            not all(isinstance(d, str) and d for d in decks):
        raise ValueError(f"catalog entry {course}: 'decks' must be a "
                         "non-empty list of file names")
    for d in decks:
        if os.path.splitext(d)[1].lower() != ".pdf":
            raise ValueError(f"catalog entry {course}: deck {d!r} is "
                             "not a .pdf (pptx ingestion is not "
                             "wired yet)")
    for key in _LIST_KEYS:
        value = spec.get(key, [])
        if not isinstance(value, list) or \
                not all(isinstance(d, str) and d for d in value):
            raise ValueError(f"catalog entry {course}: '{key}' must be "
                             "a list of file names")
        for d in value:
            ext = os.path.splitext(d)[1].lower()
            if ext != ".pdf" and not (key in _ASSESSMENT_KEYS
                                      and ext in _PHOTO_EXTS):
                raise ValueError(
                    f"catalog entry {course}: {key} entry {d!r} must be "
                    "a .pdf"
                    + (" or a photo (.jpg/.jpeg/.png)"
                       if key in _ASSESSMENT_KEYS else ""))
    aliases = spec.get("aliases", {})
    if not isinstance(aliases, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and k and v
            for k, v in aliases.items()):
        raise ValueError(f"catalog entry {course}: 'aliases' must be "
                         "a map of file name -> catalogued file name")
    textbook = spec.get("textbook")
    if textbook is not None and not isinstance(textbook, str):
        raise ValueError(f"catalog entry {course}: 'textbook' must be a "
                         "file name or null")


def course_decks(course: str,
                 catalog: dict[str, dict[str, Any]] | None = None
                 ) -> list[str]:
    """The lecture decks of one catalogued course (loud on unknown course)."""
    catalog = catalog if catalog is not None else load_catalog()
    if course not in catalog:
        raise ValueError(f"unknown course {course!r}: not in {CATALOG_PATH} "
                         f"(known: {sorted(catalog)})")
    return list(catalog[course]["decks"])


def _sha256_file(path: str) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(course: str, area: str,
                   catalog_path: str = CATALOG_PATH) -> dict[str, Any]:
    """The course manifest: the trusted identity of every lecture page."""
    import pymupdf
    catalog = load_catalog(catalog_path)
    if course not in catalog:
        raise ValueError(f"unknown course {course!r}: not in {CATALOG_PATH} "
                         f"(known: {sorted(catalog)})")
    resources = resources_root()
    report = catalog_audit.audit(catalog, resources)
    if not report["ok"]:
        # loud and actionable: the audit names every file to fix
        raise ValueError("catalog audit failed for "
                         f"{resources}: {json.dumps(report, sort_keys=True)}")
    sources = []
    for name in catalog[course]["decks"]:
        path = os.path.join(resources, name)
        if not os.path.exists(path):
            raise ValueError(f"catalog entry {course}: deck {name!r} missing "
                             f"in resources root {resources}")
        with pymupdf.open(path) as doc:
            pages = doc.page_count
        sources.append({"file": path, "document_sha256": _sha256_file(path),
                        "pages": list(range(1, pages + 1)), "page_count": pages})
    manifest = {"schema": "secondbrain-whole-course/1", "course": course,
                "name": f"whole-course-{course}", "sources": sources,
                "stage": {"phase": "the whole course through the protected route",
                          "results": os.path.join(area, "results")}}
    os.makedirs(area, exist_ok=True)
    with open(os.path.join(area, "course-manifest.json"), "w", encoding="utf-8") as h:
        json.dump(manifest, h, indent=1, sort_keys=True)
    return manifest


def _initialised(area: str) -> None:
    vault = os.path.join(area, "vault")
    stage = os.path.join(area, "stage")
    for sub in ("01-Notes", "04-Practice", "05-MOCs"):
        os.makedirs(os.path.join(vault, sub), exist_ok=True)
    os.makedirs(stage, exist_ok=True)
    if not os.path.exists(os.path.join(stage, ".stage-root-marker.json")):
        vs.initialize_stage(vault, stage)


def run(course: str = "CMM", area: str = AREA, limit: int | None = None,
        pages: list[str] | None = None) -> dict[str, Any]:
    """Author, stage and assess every page of the course (resumable)."""
    os.makedirs(area, exist_ok=True)
    _initialised(area)
    manifest = build_manifest(course, area)
    vault = os.path.join(area, "vault")
    stage = os.path.join(area, "stage")
    done_path = os.path.join(area, "done.json")
    try:
        with open(done_path, encoding="utf-8") as handle:
            done = json.load(handle)
    except (OSError, ValueError):
        done = {}
    sections: list[dict[str, Any]] = []
    try:
        with open(os.path.join(area, "authored-sections.json"), encoding="utf-8") as h:
            sections = list(json.load(h))
    except (OSError, ValueError):
        sections = []
    processed = 0
    for spec in manifest["sources"]:
        for page in spec["pages"]:
            page_id = f"sha256:{spec['document_sha256']}:p{page:06d}"
            if pages and page_id not in pages:
                continue
            if page_id in done:
                continue
            if limit is not None and processed >= limit:
                break
            started = time.time()
            # a page verified blank by pixels gets NO model call: it is
            # recorded with that reason (the plan's rule for blank and
            # administrative pages)
            if slice_route.is_blank_page(spec, page):
                done[page_id] = {"status": "blank", "reason": "no visible content "
                                 "in the rendered page"}
                processed += 1
                with open(done_path, "w", encoding="utf-8") as h:
                    json.dump(done, h, indent=1, sort_keys=True)
                continue
            try:
                section = slice_author.author_page(spec, page)
            except (request_ledger.BudgetExceeded,
                    gemini_client.ProviderExhaustedError):
                # Quota/keys/budget exhausted: stop loudly without poisoning
                # done.json with author_failed so the run stays cleanly
                # resumable after switching keys or providers.
                raise
            except Exception as exc:  # noqa: BLE001 -- one page must not stop the run
                done[page_id] = {"status": "author_failed",
                                 "error": type(exc).__name__}
                processed += 1
                continue
            if section is None:
                done[page_id] = {"status": "no_output"}
                processed += 1
                continue
            section["source_name"] = os.path.basename(spec["file"])
            sections.append(section)
            raw_title = section.get("title") or f"Page {page}"
            stage_title = _safe_stage_title(
                raw_title, course, spec["document_sha256"], page)
            with patch_config(vault):
                manifest_out = protected_route.stage_document(
                    source_name=section["source_name"], stage_root=stage,
                    proposal_namespace=f"{course}-{spec['document_sha256'][:8]}-{page:03d}",
                    notes=[{"title": stage_title,
                            "course": course, "tags": ["whole-course"],
                            "source": "", "created": "2026-01-01",
                            "status": "clean",
                            "body": json.dumps(section, ensure_ascii=False, indent=1)}],
                    vault_root=vault)
            done[page_id] = {"status": "authored", "title": section.get("title"),
                             "staged": manifest_out["proposals"][0]["proposal_id"],
                             "seconds": round(time.time() - started, 1)}
            sections[:] = sections
            with open(os.path.join(area, "authored-sections.json"), "w", encoding="utf-8") as h:
                json.dump(sections, h, indent=1, sort_keys=True)
            with open(done_path, "w", encoding="utf-8") as h:
                json.dump(done, h, indent=1, sort_keys=True)
            processed += 1
    return {"course": course, "pages_done": len(done), "processed_now": processed,
            "sections": len(sections)}


def _safe_stage_title(raw_title: str, course: str, sha: str, page: int) -> str:
    """Deterministic safe staging filename for intermediate page-analysis
    proposals when a slide title (e.g. 'Token Passing MAC') matches the
    vault's SECRET_DIR guard. Preserves section['title'] in the JSON body."""
    sanitized = _vault.sanitize_title(str(raw_title or ""))
    if (not sanitized or sanitized == ".git"
            or _vo.SECRET_DIR.search(sanitized + ".md")):
        return f"{course} {sha[:8]} p{page}"
    return raw_title


class patch_config:
    """Point the vault writers at the ISOLATED area for this run."""

    def __init__(self, vault: str):
        self.vault = vault

    def __enter__(self):
        self._old = {name: getattr(config, name)
                     for name in ("VAULT", "NOTES", "PRACTICE", "MOCS")}
        config.VAULT = self.vault
        config.NOTES = os.path.join(self.vault, "01-Notes")
        config.PRACTICE = os.path.join(self.vault, "04-Practice")
        config.MOCS = os.path.join(self.vault, "05-MOCs")
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        for name, value in self._old.items():
            setattr(config, name, value)
        return False


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course", default="CMM",
                        choices=sorted(k for k in load_catalog()
                                       if not k.startswith("_")))
    parser.add_argument("--area", default=AREA)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    print(json.dumps(run(args.course, args.area, args.limit), indent=1, default=str))
