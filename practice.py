"""Files exam papers / exercise sheets -- kept intact as one document with
original question numbering, not atomized into separate concept notes.
Individual questions get linked to whatever concept notes they test. No
answers are generated (deliberate: you practice against these yourself).

Two routes share ONE preparation step (prepare_candidate): file_practice
writes the prepared document to the live vault and returns the real live
path; stage_practice stages the same prepared/cached document as a Phase0
proposal outside the vault and returns the staging manifest.  The staged
route never models, never ingests and never writes the live vault.
"""
import datetime
import os
from collections.abc import Sequence

import config
import gemini_client
import vault
import vault_staging as vs

PRACTICE_PROMPT_TEMPLATE = """This is a problem set / exam paper / exercise sheet from "{source_name}". \
File it into a Zettelkasten-style vault where connectivity comes from tags and [[wikilinks]]. Keep the \
whole paper as ONE document with its original question structure and numbering preserved verbatim -- \
do NOT split it into separate notes per question.

Existing concept notes in the vault (title -- tags), for linking each question to what it tests. \
Do NOT invent links to titles not in this list, and don't force a link where there's no real match:
{existing_notes}

Courses already known in this vault: {known_courses}. For the "course" field below, reuse one of \
these exactly (matching existing naming matters more than precision) if it genuinely matches, \
rather than inventing a new spelling/variant of a course that already exists.

Source material:
---
{transcript}
---

Respond with a single JSON object:
{{
  "title": "short descriptive title for this paper/sheet",
  "course": "best-guess course/subject code from context, or empty string if unclear",
  "tags": ["lowercase-kebab-case", "concept", "tags", "covered", "in", "this", "paper"],
  "body": "markdown body: the content verbatim with original numbering, a short *(tests: \
[[Concept Note]], [[Other Concept]])* line added wherever a genuine match exists in the list above \
-- at the FINEST granularity the source actually has: after each sub-question (1(a), 1(b), ...) if \
the source has sub-parts, not just after the parent question; after each topic/section/deliverable \
if this is a project brief with no numbered questions at all. Omit the line entirely for any \
question, sub-question, or section with no clear match -- don't force one. NO answers, NO solutions."
}}

This is JSON: every literal backslash inside "body" (LaTeX commands like \\text, \\begin{{cases}}) \
MUST be written doubled (\\\\text, \\\\begin{{cases}}) so it parses as valid JSON.

Output only the JSON object, nothing else."""


def prepare_candidate(transcript: str, source_name: str,
                      review_flags: Sequence[int | str]) -> dict:
    """Prepare one document with existing clients for writing or caller-managed caching."""
    existing = vault.existing_notes()
    existing_desc = "\n".join(
        f"- {n['title']} -- {', '.join(n['tags']) if n['tags'] else '(no tags)'}"
        for n in existing
    ) or "(vault is empty so far)"

    known_courses = ", ".join(vault.known_courses()) or "(none yet)"
    prompt = PRACTICE_PROMPT_TEMPLATE.format(
        existing_notes=existing_desc,
        known_courses=known_courses,
        source_name=source_name,
        transcript=transcript,
    )
    proposed = gemini_client.json_call(prompt)

    status = "review-needed" if review_flags else "clean"
    today = datetime.date.today().isoformat()

    valid_titles = {n["title"] for n in existing}
    body = vault.defuse_invalid_links(proposed["body"], valid_titles)
    if review_flags:
        flag_note = (
            f"> [!review] OCR verification flagged page(s) "
            f"{', '.join(map(str, review_flags))} of `{source_name}` as uncertain "
            f"(illegible handwriting or a correction was needed). Check against the "
            f"source in 02-Resources/ before trusting this fully.\n\n"
        )
        body = flag_note + body

    return {
        "title": proposed["title"],
        "course": proposed.get("course", ""),
        "tags": proposed.get("tags", []),
        # trusted client filename label, carried verbatim (never split,
        # never a page id)
        "source": source_name,
        "created": today,
        "status": status,
        "body": body,
    }


def file_practice(transcript: str, source_name: str, review_flags: Sequence[int | str]) -> str:
    """Keep the legacy real-path return and writer behavior."""
    candidate = prepare_candidate(transcript, source_name, review_flags)
    return vault.write_practice(
        title=candidate["title"],
        course=candidate["course"],
        tags=candidate["tags"],
        source=candidate["source"],
        created=candidate["created"],
        status=candidate["status"],
        body=candidate["body"],
    )


def stage_practice(candidate: dict, *, source_name: str, stage_root: str,
                   proposal_id: str) -> dict:
    """Stage one cached record with a trusted client filename; no inference or promotion."""
    if not isinstance(source_name, str):
        raise TypeError("source_name must be a str (trusted client filename "
                        "label)")
    if source_name:
        # exact shared source-label semantics: an empty label means no
        # label at all, a nonempty whitespace-only label is invalid, and a
        # comma-bearing filename label stays ONE literal label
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
        os.path.join(config.PRACTICE, sanitized_title + ".md"), config.VAULT))
    course = candidate.get("course", "")
    if not isinstance(course, str):
        raise TypeError("candidate: course must be a str")
    tags = candidate.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise TypeError("candidate: tags must be a list of str")
    created = candidate.get("created")
    if not isinstance(created, str):
        raise TypeError("candidate: created must be a str")
    status = candidate.get("status")
    if not isinstance(status, str):
        raise TypeError("candidate: status must be a str")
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
        "practice",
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
    )
