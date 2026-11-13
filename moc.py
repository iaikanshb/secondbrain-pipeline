"""Structural notes on top of the atomic/topic layer: one per lecture (a
short narrated walkthrough tying together the notes that lecture produced,
in reading order) and one per course (a deterministic roll-up of every
lecture MOC for that course). Purely additive -- these link out to the
existing notes and never hold the content itself, so they carry none of the
duplication/merge risk the notes do, and they're what "study this lecture"
or "review this whole course" actually opens.

Two routes share ONE preparation step (prepare_lecture_candidate):
build_lecture_moc writes the prepared document to the live vault and returns
the real live path; stage_lecture_moc stages the same prepared/cached
document as a Phase0 proposal outside the vault and returns the staging
manifest.  The staged route never models, never reads live notes and never
writes the live vault.
"""
import os
import re
from collections.abc import Sequence

import yaml

import config
import gemini_client
import vault
import vault_staging as vs

WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")

LECTURE_MOC_PROMPT = """You are writing a "map of content" for one lecture in a student's \
study vault -- not new material, just a short guided walkthrough tying together the notes \
already filed from this lecture so a student can read this one document top-to-bottom to \
study the lecture, then follow links for depth.

Notes filed from "{source_name}" (title -- opening line):
{notes_desc}

Write a short connective narrative in a sensible teaching order: introduce each note with \
[[exact title]] and one or two sentences on what it covers and how it connects to the notes \
before/after it. Do not restate the notes' content in depth -- that's what the links are for. \
Start with a ## heading naming the lecture's overall topic.

Output only the markdown body, nothing else."""


def _opening_line(title: str) -> str:
    path = os.path.join(config.NOTES, vault.sanitize_title(title) + ".md")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        content = f.read()
    end = content.find("\n---", 3)
    body = content[end + 4:].lstrip("\n") if end != -1 else content
    lines = [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith("#")]
    return lines[0][:150] if lines else ""


def _validate_opening_projection(opening_lines: dict, note_titles: list[str]) -> None:
    """Require one string opening per requested title, with no extra titles."""
    if not isinstance(opening_lines, dict):
        raise TypeError("opening_lines must be a dict of title -> opening line")
    for title, opening in opening_lines.items():
        if not isinstance(title, str):
            raise TypeError("opening_lines keys must be str")
        if not isinstance(opening, str):
            raise TypeError("opening_lines values must be str")
    requested = set(note_titles)
    provided = set(opening_lines)
    missing = sorted(requested - provided)
    if missing:
        raise ValueError("opening_lines is missing a projection for: "
                         f"{missing}")
    invented = sorted(provided - requested)
    if invented:
        raise ValueError("opening_lines projects titles that were not "
                         f"requested: {invented}")


def prepare_lecture_candidate(source_name: str, course: str,
                              note_titles: list[str], today: str,
                              *, opening_lines: dict | None = None) -> dict | None:
    """Prepare one lecture map; explicit opening lines avoid legacy note reads.

    Preparation uses the existing model client; callers own durable caching.
    """
    note_titles = list(dict.fromkeys(note_titles))  # de-dupe, preserve order
    if opening_lines is not None:
        _validate_opening_projection(opening_lines, note_titles)
    if len(note_titles) < 2:
        return None

    if opening_lines is None:
        notes_desc = "\n".join(f'- "{t}" -- {_opening_line(t)}' for t in note_titles)
    else:
        notes_desc = "\n".join(f'- "{t}" -- {opening_lines[t]}' for t in note_titles)
    narrative = gemini_client.text_call(
        LECTURE_MOC_PROMPT.format(source_name=source_name, notes_desc=notes_desc)
    )
    narrative = vault.defuse_invalid_links(narrative, set(note_titles))

    # Structural completeness check -- this MOC only means anything as a
    # study checklist if it's actually guaranteed to link every note the
    # lecture produced, and prompting alone isn't reliable enough to trust
    # for that (same reasoning as coverage.py's page-vs-notes check on the
    # filing side). No extra LLM call: anything the narrative didn't weave
    # in gets a plain link appended instead of silently going missing.
    linked = set(WIKILINK_RE.findall(narrative))
    missing = [t for t in note_titles if t not in linked]
    if missing:
        narrative += "\n\n### Also from this lecture\n" + "\n".join(f"- [[{t}]]" for t in missing)

    base = os.path.splitext(source_name)[0]
    moc_title = f"{course} - {base} MOC" if course else f"{base} MOC"
    return {
        "title": moc_title,
        "course": course,
        "tags": ["moc", "lecture-moc"],
        # trusted client filename label, carried verbatim (never split,
        # never a page id)
        "source": source_name,
        "created": today,
        "moc_type": "lecture-moc",
        "status": "clean",
        "body": narrative,
    }


def build_lecture_moc(source_name: str, course: str, note_titles: list[str], today: str) -> str | None:
    """note_titles: titles of every note (initial + coverage-recovered)
    filed from this one source, in the order they were written. Skipped
    entirely if filing produced nothing (e.g. every page was pure
    boilerplate) or exactly one note (a walkthrough of one note is noise)."""
    candidate = prepare_lecture_candidate(source_name, course, note_titles,
                                          today)
    if candidate is None:
        return None
    return vault.write_moc(
        title=candidate["title"], course=candidate["course"],
        tags=candidate["tags"], source=candidate["source"],
        created=candidate["created"], moc_type=candidate["moc_type"],
        body=candidate["body"],
    )


def stage_lecture_moc(candidate: dict, *, source_name: str, stage_root: str,
                      proposal_id: str) -> dict:
    """Stage one cached lecture map with a trusted filename; no inference or promotion."""
    return _stage_moc_candidate(
        candidate, source_name=source_name, stage_root=stage_root,
        proposal_id=proposal_id, moc_type="lecture-moc",
        expected_moc_type="lecture-moc")


def _collect_lecture_mocs(course: str) -> list[tuple[str, str]]:
    """Collect legacy lecture pairs in filename order; retain skip/read-error behavior."""
    lecture_mocs = []
    for fname in sorted(os.listdir(config.MOCS)):
        if not fname.endswith(".md"):
            continue
        with open(os.path.join(config.MOCS, fname), encoding="utf-8") as f:
            content = f.read()
        end = content.find("\n---", 3)
        if end == -1:
            continue
        try:
            fm = yaml.safe_load(content[3:end]) or {}
        except yaml.YAMLError:
            continue
        if fm.get("type") == "lecture-moc" and fm.get("course") == course:
            lecture_mocs.append((fm.get("created", ""), fm.get("title", fname[:-3])))
    return lecture_mocs


def _course_moc_candidate(course: str, today: str,
                          lecture_mocs: list[tuple[str, str]]) -> dict:
    """Build the deterministic roll-up from supplied (created, title) pairs."""
    ordered = sorted(lecture_mocs)
    lines = [f"## {course} -- Course Overview", "", "Every lecture processed for this course, in order:", ""]
    lines += [f"- [[{title}]] ({created})" for created, title in ordered]
    return {
        "title": f"{course} Course MOC",
        "course": course,
        "tags": ["moc", "course-moc"],
        # the aggregate roll-up has NO source provenance of its own
        "source": "",
        "created": today,
        "moc_type": "course-moc",
        "status": "clean",
        "body": "\n".join(lines),
    }


def build_course_moc(course: str, today: str) -> str | None:
    """Deterministic (no LLM) roll-up of every lecture MOC for this course,
    sorted by creation date -- regenerated in full each time so it can
    never drift from what actually exists on disk."""
    if not course or not os.path.isdir(config.MOCS):
        return None

    lecture_mocs = _collect_lecture_mocs(course)

    if not lecture_mocs:
        return None

    candidate = _course_moc_candidate(course, today, lecture_mocs)
    return vault.write_moc(
        title=candidate["title"], course=candidate["course"],
        tags=candidate["tags"], source=candidate["source"],
        created=candidate["created"], moc_type=candidate["moc_type"],
        body=candidate["body"], overwrite=True,
    )


def prepare_course_moc(course: str, today: str,
                       lecture_records: Sequence[dict]) -> dict | None:
    """Prepare from explicit title/course/type/created string records, without live scans.

    Validate every supplied record; caller projections grant no source or ownership claims.
    """
    if not isinstance(course, str):
        raise TypeError("course must be a str")
    if not isinstance(today, str):
        raise TypeError("today must be a str")
    if not isinstance(lecture_records, (list, tuple)):
        raise TypeError("lecture_records must be a list/tuple of cached "
                        "lecture-MOC records")
    required = ("title", "course", "type", "created")
    matches: list[tuple[str, str]] = []
    for index, record in enumerate(lecture_records):
        if not isinstance(record, dict):
            raise TypeError(f"lecture record {index}: must be a dict")
        if set(record) != set(required):
            raise ValueError(
                f"lecture record {index}: must carry exactly the keys "
                f"{sorted(required)}")
        for key in required:
            if not isinstance(record[key], str):
                raise TypeError(
                    f"lecture record {index}: {key} must be a str")
        if not record["title"].strip():
            raise ValueError(
                f"lecture record {index}: title must not be empty")
        if record["type"] == "lecture-moc" and record["course"] == course:
            matches.append((record["created"], record["title"]))

    if not course or not matches:
        return None
    return _course_moc_candidate(course, today, matches)


def _stage_moc_candidate(candidate: dict, *, source_name: str, stage_root: str,
                         proposal_id: str, moc_type: str,
                         expected_moc_type: str | None = None) -> dict:
    """Shared cached-map boundary; entrypoints select kind and optional agreement checks."""
    if not isinstance(source_name, str):
        raise TypeError("source_name must be a str (trusted client filename "
                        "label)")
    if source_name:
        # exact shared source-label semantics: an empty label means no
        # label at all (allowed for an aggregate roll-up), a nonempty
        # whitespace-only label is invalid, and a comma-bearing filename
        # label stays ONE literal label
        vault.read_source_labels([source_name], path="<source>")
    if not isinstance(stage_root, str) or not stage_root:
        raise TypeError("stage_root must be a non-empty str")
    if not os.path.isabs(stage_root):
        raise ValueError("stage_root must be an absolute path")
    if not isinstance(proposal_id, str):
        raise TypeError("proposal_id must be a str")
    vs._validate_proposal_id(proposal_id)  # accepted shape + length gate
    if not isinstance(candidate, dict):
        raise TypeError("candidate must be a prepared candidate dict")

    title = candidate.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("candidate: title must be a non-empty str")
    sanitized_title = vault.sanitize_title(title)
    if not sanitized_title:
        raise ValueError("candidate: title sanitizes to empty")
    vs._validate_relative_path(os.path.relpath(
        os.path.join(config.MOCS, sanitized_title + ".md"), config.VAULT))
    course = candidate.get("course", "")
    if not isinstance(course, str):
        raise TypeError("candidate: course must be a str")
    tags = candidate.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise TypeError("candidate: tags must be a list of str")
    created = candidate.get("created")
    if not isinstance(created, str):
        raise TypeError("candidate: created must be a str")
    status = candidate.get("status", "clean")
    if not isinstance(status, str):
        raise TypeError("candidate: status must be a str")
    if expected_moc_type is not None:
        claimed = candidate.get("moc_type", expected_moc_type)
        if claimed != expected_moc_type:
            raise ValueError(
                f"candidate: moc_type must be {expected_moc_type!r}")
    body = candidate.get("body")
    if not isinstance(body, str):
        raise TypeError("candidate: body must be a str")
    if not body.strip():
        raise ValueError("candidate: body must not be empty")
    # NOTE: any "source"/provenance field of the cached record is
    # deliberately NOT read -- the trusted client source wins.

    # Literal root binding + marker gate BEFORE the first artifact: a
    # misconfigured, uninitialized or wrongly bound stage root fails here,
    # not after a proposal was published.
    v_fd, v_id, s_fd, s_id = vs._validate_roots(config.VAULT, stage_root)
    try:
        vs._require_marker(s_fd, s_id, stage_root, v_id, config.VAULT)
    finally:
        os.close(v_fd)
        os.close(s_fd)

    return vault.stage_markdown(
        "moc",
        title=title,
        course=course,
        tags=list(tags),
        # trusted client label overrides any cached candidate identity
        source=source_name,
        created=created,
        status=status,
        body=body,
        stage_root=stage_root,
        proposal_id=proposal_id,
        moc_type=moc_type,
    )


def stage_course_moc(candidate: dict, *, source_name: str, stage_root: str,
                      proposal_id: str) -> dict:
    """Stage a cached aggregate with trusted source (empty allowed), without inference.

    The adapter preserves personal metadata and base bytes. This protected proposal
    differs from legacy overwrite=True and grants no ownership or promotion authority.
    """
    return _stage_moc_candidate(
        candidate, source_name=source_name, stage_root=stage_root,
        proposal_id=proposal_id, moc_type="course-moc")
