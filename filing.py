"""Turn a verified transcript into atomic notes, cross-linked and tagged
against the *whole* existing note pool -- not scoped to one course, since
the whole point of this vault is connections that cut across courses.

Notes the filing model flags as topic-label-only (a slide that names a
concept without explaining it) get expanded before being written: grounded
against the course's indexed textbook when one exists (matches the actual
notation/treatment taught), falling back to the model's general knowledge
-- clearly flagged as such -- only when no textbook covers that course.
"""
import datetime
import os
import re
from collections.abc import Iterator, Sequence

import config
import dedupe
import embeddings
import gemini_client
import textbook_index
import vault
import vault_staging as vs

FILING_PROMPT_TEMPLATE = """You are filing new source material into an existing Zettelkasten-style \
note vault. The vault has no folders-per-topic and no hub pages -- notes connect purely through \
tags and [[wikilinks]], and a note can and should be tagged/linked across course boundaries \
whenever there's a real conceptual connection (e.g. a probability idea used in both an economics \
and a stats course should link both ways).

Existing notes in the vault (title -- tags), for linking against. Do NOT invent links to titles \
not in this list, and do not force a link/tag where there's no genuine conceptual overlap:
{existing_notes}

Courses already known in this vault: {known_courses}. For the "course" field below, reuse one of \
these exactly (matching existing naming matters more than precision) if it genuinely matches, \
rather than inventing a new spelling/variant of a course that already exists.

Source material to file (from "{source_name}"):
---
{transcript}
---

Split this into topic-sized notes -- each note should cover one coherent subtopic (a concept \
together with its explanation, definitions, and any worked examples/derivations that belong \
with it), not a single isolated fact and not the whole document. Prefer fewer, fuller notes: \
group closely-related sub-points into the same note instead of splitting them out separately \
-- a good note should be complete enough that a student could study exam material from it \
alone, roughly the size of a textbook subsection. Reuse the vault's existing conventions: \
LaTeX math with $...$, concise prose, [[wikilinks]] to genuinely related existing notes from \
the list above.

Course logistics count as content too -- instructor/TA names, office hours, schedule, assessment \
weights, exam format, deadlines, attendance/plagiarism policy. Don't silently drop this just \
because it isn't an academic concept: capture it as one "Course Logistics" note (title format: \
"<course> Course Logistics") rather than atomizing it further -- it's reference material, not \
something that benefits from being split into pieces.

You are producing multiple notes in this one response -- they can and should [[link]] to EACH \
OTHER where genuinely related (e.g. two notes from the same source that reference one another), \
using the exact "title" value another note in this same array will have. Don't miss this just \
because neither note exists as a file yet.

Some source material (lecture slides especially) only names a topic without actually explaining \
it -- a heading, a term, a bullet with no real definition/mechanism/derivation behind it. Flag \
those honestly rather than padding them out yourself.

Respond with a JSON array, each element:
{{
  "title": "short, specific note title",
  "course": "best-guess course/subject code from context, or empty string if unclear",
  "tags": ["lowercase-kebab-case", "concept", "tags"],
  "body": "markdown body, starting with a ## heading, using [[links]] where genuinely relevant. \
If needs_expansion is true, this should be the terse source content as-is -- do not try to expand \
it yourself, that happens in a separate grounded pass.",
  "needs_expansion": true or false,
  "expansion_query": "if needs_expansion is true, a short search phrase (2-6 words) naming the \
concept, for looking it up in the course textbook -- else empty string",
  "pages": [integers: the page numbers from the '--- page N ---' markers whose content this \
note actually draws from]
}}

This is JSON: every literal backslash inside "body" (LaTeX commands like \\text, \\begin{{cases}}, \\frac) \
MUST be written doubled (\\\\text, \\\\begin{{cases}}, \\\\frac) so it parses as valid JSON.

Output only the JSON array, nothing else."""

GROUND_EXPAND_PROMPT = """The following is a terse, label-only note extracted from lecture slides -- \
it names a topic without actually explaining it. Expand it into a real, self-contained explanation, \
grounded in the textbook excerpt(s) below from the same course. Match the textbook's notation and \
treatment. Cite the page(s) you drew from inline, e.g. "(see {book}, p.{page})".

This vault connects notes via [[wikilinks]], not folders. Existing notes (title -- tags), for \
linking against where genuinely relevant -- do NOT invent links to titles not in this list:
{existing_notes}

Terse source content:
---
{terse}
---

Textbook excerpt(s):
---
{excerpt}
---

Output only the expanded markdown body (starting with a ## heading), using [[links]] where \
genuinely relevant. Nothing else."""

FALLBACK_EXPAND_PROMPT = """The following is a terse, label-only note extracted from lecture slides -- \
it names a topic without actually explaining it. No matching textbook passage was found for this \
course, so expand it using your own general knowledge instead. Be accurate and use standard \
terminology for this field.

This vault connects notes via [[wikilinks]], not folders. Existing notes (title -- tags), for \
linking against where genuinely relevant -- do NOT invent links to titles not in this list:
{existing_notes}

Terse source content:
---
{terse}
---

Output only the expanded markdown body (starting with a ## heading), using [[links]] where \
genuinely relevant. Nothing else."""


def _status(review_flagged: bool, llm_expanded: bool) -> str:
    parts = []
    if review_flagged:
        parts.append("review-needed")
    if llm_expanded:
        parts.append("llm-expanded")
    return "+".join(parts) if parts else "clean"


def _expand_if_needed(note: dict, existing_desc: str) -> tuple[str, bool]:
    """Returns (body, llm_expanded_without_textbook)."""
    if not note.get("needs_expansion"):
        return note["body"], False

    course = note.get("course", "")
    query = note.get("expansion_query") or note["title"]
    hits = textbook_index.search(course, query) if textbook_index.has_book_for(course) else []

    if hits:
        # Grounding-time vision OCR: the index stores raw text-layer text
        # (what FTS5 needs), but the excerpt flowing into the note should
        # be the clean version -- so cited pages are re-extracted with
        # vision OCR here, falling back to the raw text layer on any
        # failure. Cost scales with actual citations, not page count.
        import ground_ocr

        excerpt = "\n\n".join(
            f"[p.{h['page']} of {h['book']}]\n"
            + (ground_ocr.clean_page_text(h["book"], h["page"]) or h["text"])[:2000]
            for h in hits
        )
        expanded = gemini_client.text_call(
            GROUND_EXPAND_PROMPT.format(terse=note["body"], excerpt=excerpt, existing_notes=existing_desc,
                                         book=hits[0]["book"], page=hits[0]["page"])
        )
        return expanded, False

    expanded = gemini_client.text_call(
        FALLBACK_EXPAND_PROMPT.format(terse=note["body"], existing_notes=existing_desc)
    )
    flagged_body = (
        "> [!note] Expanded from general knowledge, not sourced from the course textbook "
        "(none indexed for this course) -- verify before exam use.\n\n" + expanded
    )
    return flagged_body, True


def _iter_candidates(transcript: str, source_name: str,
                     review_flags: Sequence[int | str]) -> Iterator[dict]:
    """Shared preparation for the note pipeline: the ONE model pass, the
    expansion pass, title resolution, link remapping, the review flags and
    the run date.

    Returns the fully prepared candidate records: each record is exactly the
    kwargs the note writer needs (title, course, tags, source, created,
    status, body).  The body is FINAL here -- links are already remapped and
    defused and the review flag note is already prepended -- so every
    consumer (legacy live write, staged proposal) works on the same bytes.
    Model call order, expansion order, dedupe pool growth, title
    resolution, flag semantics and date logic are UNCHANGED; this is a pure
    extraction of the existing preparation, not a new pipeline.
    """
    existing = vault.existing_notes()
    existing_desc = "\n".join(
        f"- {n['title']} -- {', '.join(n['tags']) if n['tags'] else '(no tags)'}"
        for n in existing
    ) or "(vault is empty so far)"
    known_courses = ", ".join(vault.known_courses()) or "(none yet)"

    prompt = FILING_PROMPT_TEMPLATE.format(
        existing_notes=existing_desc,
        known_courses=known_courses,
        source_name=source_name,
        transcript=transcript,
    )
    proposed = gemini_client.json_call(prompt)

    today = datetime.date.today().isoformat()
    # Page-level flags stain only notes that actually cite a flagged
    # page. A note without a usable "pages" field stays blanket-flagged
    # (conservative fallback), so an omitted field never hides a flag.
    flagged_pages: set[int] = set()
    for f in review_flags:
        m = re.match(r"page (\d+)", str(f))
        try:
            if m:
                flagged_pages.add(int(m.group(1)))
            elif str(f).isdigit():
                flagged_pages.add(int(str(f)))
        except ValueError:
            continue

    def _page_of(flag: "int | str") -> "int | None":
        try:
            m = re.match(r"page (\d+)", str(flag))
            if m:
                return int(m.group(1))
            return int(str(flag))
        except ValueError:
            return None

    def _note_flags(note: dict) -> "list[int | str]":
        if not note.get("pages"):
            return list(review_flags)  # omitted field = conservative blanket
        try:
            mine = flagged_pages & {int(p) for p in note["pages"]}
        except (TypeError, ValueError):
            return list(review_flags)
        if not mine:
            return []
        return [f for f in review_flags
                if (p := _page_of(f)) is not None and p in mine]

    # Pass 1: expand every note and resolve the title it will *actually*
    # land under -- dedupe.resolve_title() can redirect a proposed note into
    # an existing note (a semantic-duplicate merge), so the on-disk title
    # can differ from what the model proposed. This has to be settled for
    # the whole batch before any sibling link is checked, or a link to a
    # proposed title that got redirected away would look invalid (or, worse,
    # coincidentally match a same-named but wrong target) instead of being
    # repointed at where that content actually ended up.
    #
    # Grows as we go, so a later note in the same batch (or the
    # coverage-recovery call, which re-reads existing_notes() fresh from
    # disk and so already sees everything the initial pass wrote) gets
    # checked against siblings too, not just notes that predate this run.
    dedupe_pool = list(existing)
    resolved = []  # (note, expanded_body, llm_expanded, final_title)
    title_map = {}  # proposed title (sanitized) -> final on-disk title

    for note in proposed:
        body, llm_expanded = _expand_if_needed(note, existing_desc)
        proposed_title = vault.sanitize_title(note["title"])
        final_title = vault.sanitize_title(
            dedupe.resolve_title(note["title"], body, note.get("tags", []), dedupe_pool)
        )
        title_map[proposed_title] = final_title
        resolved.append((note, body, llm_expanded, final_title))
        dedupe_pool.append({"title": final_title, "tags": note.get("tags", []), "course": note.get("course", "")})

    # Valid link targets: existing notes, plus every title this batch will
    # actually produce (not the titles it merely proposed -- see title_map).
    valid_titles = {n["title"] for n in existing} | set(title_map.values())

    for note, body, llm_expanded, title in resolved:
        body = vault.remap_links(body, title_map)
        body = vault.defuse_invalid_links(body, valid_titles)

        my_flags = _note_flags(note)
        review_flagged = bool(my_flags)
        if review_flagged:
            flag_note = (
                f"> [!review] OCR verification flagged page(s) "
                f"{', '.join(str(f) for f in my_flags)} of `{source_name}` as uncertain. "
                f"Check against the source in 02-Resources/ before trusting this note fully.\n\n"
            )
            body = flag_note + body

        yield {
            "title": title,
            "course": note.get("course", ""),
            "tags": note.get("tags", []),
            # trusted client filename label, carried verbatim (never split,
            # never a page id)
            "source": source_name,
            "created": today,
            "status": _status(review_flagged, llm_expanded),
            "body": body,
        }


def prepare_candidates(transcript: str, source_name: str,
                       review_flags: Sequence[int | str]) -> list[dict]:
    """Prepare complete candidate records for caller-managed caching.

    Uses existing model clients; do not call this to replay cached stages.
    The private iterator also preserves legacy per-note failure ordering.
    """
    return list(_iter_candidates(transcript, source_name, review_flags))


def file_transcript(transcript: str, source_name: str, review_flags: Sequence[int | str]) -> list[str]:
    """Legacy live route: prepare the candidates, write every note to the
    live vault and re-index it for embeddings.

    Returns the list of REAL live paths (never receipts, never fake paths):
    the driver re-reads those files for coverage, MOC building and Git.
    """
    candidates = _iter_candidates(transcript, source_name, review_flags)

    written_paths = []
    for candidate in candidates:
        path = vault.write_note(
            title=candidate["title"],
            course=candidate["course"],
            tags=candidate["tags"],
            source=candidate["source"],
            created=candidate["created"],
            status=candidate["status"],
            body=candidate["body"],
        )
        written_paths.append(path)

        # Re-read from disk rather than embed the pre-write `body` -- a
        # dedupe redirect means the file on disk may be an LLM-merged
        # combination of this content and an existing note, not what was
        # just proposed. No-ops entirely if embeddings aren't configured.
        try:
            with open(path, encoding="utf-8") as f:
                embeddings.reindex_note(candidate["title"], f.read())
        except OSError:
            pass  # embedding is best-effort; the note itself is already written

    return written_paths


def stage_transcript(candidates: Sequence[dict], *, source_name: str,
                     stage_root: str, proposal_namespace: str) -> list[dict]:
    """Stage prepared note candidates as Phase0 proposals (STAGES ONLY).

    INPUT IS CACHED/PREPARED DATA, NOT a transcript: this function consumes
    the records produced by :func:`prepare_candidates` (or an equivalent
    cached run) and performs NO modeling, NO ingestion and NO expansion of
    its own.  It makes ZERO model/preparation/embedding/reconcile/legacy
    writer/cloud/Git/done calls -- the only writer it touches is
    vault.stage_markdown, and the only reads are the accepted staging
    helpers' own.

    The trusted client ``source_name`` OVERRIDES any source/provenance
    field carried by a candidate: a cached candidate can never smuggle its
    own provenance into the staged document.  A source label is a client
    FILENAME label -- never a stable page id.

    Returns the list of staging receipts (dicts) from vault.stage_markdown.
    It never promotes, never writes the live vault and grants no ownership.

    Preconditions, all checked BEFORE the first artifact mutation: caller
    input shapes, the exact source-label semantics of the shared reader, the
    proposal namespace and every derived proposal id, and the literal root
    binding plus the stage-root marker gate of the accepted primitive (the
    stage root is never auto-initialized).  A failure AFTER an earlier
    candidate was staged never deletes the already ready proposals: their
    evidence is preserved.
    """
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
    if not isinstance(proposal_namespace, str) or not proposal_namespace:
        raise TypeError("proposal_namespace must be a non-empty str")
    if not isinstance(candidates, (list, tuple)):
        raise TypeError("candidates must be a list/tuple of prepared "
                        "candidate records")

    vs._validate_proposal_id(proposal_namespace)
    prepared = []
    for index, record in enumerate(candidates):
        if not isinstance(record, dict):
            raise TypeError(f"candidate {index}: must be a dict")
        title = record.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"candidate {index}: title must be a non-empty str")
        sanitized_title = vault.sanitize_title(title)
        if not sanitized_title:
            raise ValueError(f"candidate {index}: title sanitizes to empty")
        vs._validate_relative_path(os.path.relpath(
            os.path.join(config.NOTES, sanitized_title + ".md"), config.VAULT))
        course = record.get("course", "")
        if not isinstance(course, str):
            raise TypeError(f"candidate {index}: course must be a str")
        tags = record.get("tags", [])
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise TypeError(f"candidate {index}: tags must be a list of str")
        created = record.get("created")
        if not isinstance(created, str):
            raise TypeError(f"candidate {index}: created must be a str")
        status = record.get("status")
        if not isinstance(status, str):
            raise TypeError(f"candidate {index}: status must be a str")
        body = record.get("body")
        if not isinstance(body, str):
            raise TypeError(f"candidate {index}: body must be a str")
        if not body.strip():
            raise ValueError(f"candidate {index}: body must not be empty")
        # NOTE: any "source"/provenance field of the cached record is
        # deliberately NOT read -- the trusted client source wins.
        prepared.append({
            "title": title,
            "course": course,
            "tags": list(tags),
            "created": created,
            "status": status,
            "body": body,
        })

    # Stable, bounded proposal ids derived ONLY from the caller-provided
    # namespace and the candidate index (no global prefix tracker): the
    # same cached run replays against the same ids.
    proposal_ids = []
    for index in range(len(prepared)):
        proposal_id = f"{proposal_namespace}-{index:03d}"
        vs._validate_proposal_id(proposal_id)  # accepted shape + length gate
        proposal_ids.append(proposal_id)

    # Literal root binding + marker gate BEFORE the first artifact: a
    # misconfigured, uninitialized or wrongly bound stage root fails here,
    # not after the first candidate was published.
    v_fd, v_id, s_fd, s_id = vs._validate_roots(config.VAULT, stage_root)
    try:
        vs._require_marker(s_fd, s_id, stage_root, v_id, config.VAULT)
    finally:
        os.close(v_fd)
        os.close(s_fd)

    if not prepared:
        # explicit empty-batch policy: nothing to stage, nothing written,
        # no artifact created (the root/marker preconditions above still
        # hold, so a broken stage root is still reported).
        return []

    receipts = []
    for index, candidate in enumerate(prepared):
        receipts.append(vault.stage_markdown(
            "note",
            title=candidate["title"],
            course=candidate["course"],
            tags=candidate["tags"],
            # trusted client label overrides any cached candidate identity
            source=source_name,
            created=candidate["created"],
            status=candidate["status"],
            body=candidate["body"],
            stage_root=stage_root,
            proposal_id=proposal_ids[index],
        ))
    return receipts
