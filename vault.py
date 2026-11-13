from typing import NoReturn

import datetime
import os
import re
import subprocess

import yaml

import config
import courses as courses_mod
import vault_staging as vs


def sanitize_title(title: str) -> str:
    """The one place a title gets cleaned for filesystem/link safety --
    every caller that needs to know what a note's real, on-disk title will
    be (before it's actually written) must go through this, not just the
    write path itself, or a same-batch [[link]] built from the raw title
    can validate successfully against a title that never actually exists
    on disk."""
    return re.sub(r'[\\/:*?"<>|]', "", title).strip()


def existing_notes() -> list[dict]:
    """title + tags for every note already in the vault, for cross-linking."""
    notes = []
    if not os.path.isdir(config.NOTES):
        return notes
    try:
        note_files = sorted(os.listdir(config.NOTES))
    except OSError:
        return notes
    for fname in note_files:
        if not fname.endswith(".md"):
            continue
        path = os.path.join(config.NOTES, fname)
        try:
            with open(path, encoding="utf-8") as f:
                content = f.read()
        except OSError:
            continue
        if content.startswith("---"):
            end = content.find("\n---", 3)
            if end != -1:
                try:
                    fm = yaml.safe_load(content[3:end]) or {}
                except yaml.YAMLError:
                    fm = {}
                notes.append({
                    "title": fm.get("title", fname[:-3]),
                    "tags": fm.get("tags", []),
                    "course": fm.get("course", ""),
                })
    return notes


def known_courses() -> list[str]:
    """Already-normalized course codes -- every write path normalizes before
    storing (see _write_markdown), so this reflects real, deduplicated
    course identity, not raw LLM-improvised strings. Always includes the
    canonical list (courses.txt) even before a course has any content yet,
    so the very first document for a new course can still match correctly
    instead of guessing at a fresh label."""
    found = set(courses_mod.canonical()) | {n["course"] for n in existing_notes() if n.get("course")}
    if os.path.isdir(config.PRACTICE):
        try:
            practice_files = os.listdir(config.PRACTICE)
        except OSError:
            practice_files = []
        for fname in practice_files:
            if not fname.endswith(".md"):
                continue
            try:
                with open(os.path.join(config.PRACTICE, fname), encoding="utf-8") as f:
                    content = f.read()
            except OSError:
                continue
            if content.startswith("---"):
                end = content.find("\n---", 3)
                if end != -1:
                    try:
                        fm = yaml.safe_load(content[3:end]) or {}
                        if fm.get("course"):
                            found.add(fm["course"])
                    except yaml.YAMLError:
                        pass
    return sorted(found)


_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")


class MetadataError(ValueError):
    """Existing file metadata is malformed/incompatible -- fail loudly,
    preserving original bytes on disk, before any model/reconcile/write."""


_MANAGED_FM = {"title", "type", "course", "tags", "source", "created",
               "status"}


class SourceAmbiguityError(MetadataError):
    """A legacy comma-bearing scalar source label: the exact split is not
    knowable without guessing, so it is preserved raw and reported instead
    of ever being split via filesystem matches or string heuristics."""


def read_source_labels(source, path: str = "<source>") -> list[str]:
    """ONE shared source-field compatibility reader for all local
    consumers. Accepts: missing/None/empty -> []; a legacy single-source
    string WITHOUT commas -> [it]; an explicit list[str] where each item
    is ONE exact filename label (commas inside an item are literal and
    never split). A comma-bearing scalar string is AMBIGUOUS: its raw
    value is reported via SourceAmbiguityError, never split/guessed.
    Unsupported types fail loudly. Labels are NOT trusted document/page
    identities -- client manifests remain the authority. The separate
    opaque 'sources' metadata key is unaffected by this reader."""
    if source is None or source == "":
        return []
    if isinstance(source, str):
        if "," in source:
            raise SourceAmbiguityError(
                f"{path}: legacy comma-separated source scalar is "
                f"ambiguous; raw value preserved in place, no split "
                f"attempted")
        return [source] if source.strip() else []
    if isinstance(source, list):
        labels = []
        for item in source:
            if not isinstance(item, str):
                raise MetadataError(
                    f"{path}: source array item is {type(item).__name__}, "
                    f"expected str")
            if not item.strip():
                raise MetadataError(f"{path}: source array item is an empty label")
            labels.append(item)
        return labels
    raise MetadataError(
        f"{path}: source is {type(source).__name__}, expected str or "
        f"list of str")


def _preserved_metadata(existing_fm: dict) -> dict:
    """Opaque carry-over of everything outside the explicitly managed set:
    unknown keys, aliases, nested metadata (incl. existing sources records
    as untrusted opaque data) and any other user/personal fields. Managed
    fields follow current legacy semantics; nothing here invents trusted
    provenance or overwrites user data with fresh boilerplate."""
    return {k: v for k, v in existing_fm.items() if k not in _MANAGED_FM}


def remap_links(body: str, title_map: dict) -> str:
    """Rewrite [[Title]] targets that name a note proposed earlier in this
    same filing batch to wherever that note actually landed on disk --
    dedupe.resolve_title() can redirect a proposed note into an existing
    note under a different title (a semantic-duplicate merge), so a
    sibling note's link to the pre-redirect title would otherwise dangle.
    Must run before defuse_invalid_links(), which would otherwise see that
    now-nonexistent proposed title and strip the link as invalid instead of
    repointing it. The original link text is kept as the alias so the
    surrounding prose still reads naturally."""
    def _repl(m: "re.Match") -> str:
        target, alias = m.group(1).strip(), m.group(2)
        real_title = title_map.get(target)
        if real_title and real_title != target:
            return f"[[{real_title}|{alias if alias is not None else target}]]"
        return m.group(0)

    return _WIKILINK_RE.sub(_repl, body)


def defuse_invalid_links(body: str, valid_titles: set) -> str:
    """Replace any [[Title]] whose target isn't in valid_titles with plain
    text (the alias if given, else the target name) -- enforces the 'don't
    invent links' prompt instruction instead of just hoping the model
    follows it. A dead link into a note that doesn't exist is worse than no
    link at all."""
    def _repl(m: "re.Match") -> str:
        target, alias = m.group(1).strip(), m.group(2)
        if target in valid_titles:
            return m.group(0)
        return alias if alias else target

    return _WIKILINK_RE.sub(_repl, body)


def _read_markdown(path: str) -> tuple[dict, str]:
    """Strict existing-file parse: a file with no frontmatter is all body;
    anything that LOOKS like frontmatter but is unclosed, unparseable,
    not a mapping, falsey-nonmapping, or has duplicate keys is a loud
    MetadataError -- callers must fail BEFORE any model/reconcile call or
    write, never stringify or silently drop the metadata (it may hold
    user aliases, dates, nested personal data). Error messages name
    path/field/type/line only -- never metadata values or YAML excerpts.
    Only exact standalone '---' delimiter LINES open/close frontmatter;
    a leading '---not-a-delimiter' line is ordinary body."""
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()
    except OSError as e:
        # read errors must fail loudly BEFORE model/reconcile/write, never
        # silently degrade to "no metadata" (that would clobber user data)
        raise MetadataError(f"{path}: cannot read existing metadata: {e}") \
            from e
    return _parse_markdown_text(path, content)


def _parse_markdown_text(path: str, content: str) -> tuple[dict, str]:
    """ONE strict frontmatter parser over already-safely-read UTF-8 text
    (the only parser; _read_markdown and the staged-proposal adapter both
    feed it, so legacy semantics cannot drift). All accepted rules:
    exact standalone '---' delimiter lines, unclosed/unparseable/non-
    mapping/falsey-nonmapping/duplicate-key failures as loud
    MetadataError naming path/field/type/line only."""
    lines = content.split("\n")
    if not lines or lines[0].rstrip(" \t\r") != "---":
        return {}, content
    close = next((i for i in range(1, len(lines))
                  if lines[i].rstrip(" \t\r") == "---"), None)
    if close is None:
        raise MetadataError(f"{path}: unclosed frontmatter")
    fm_text = "\n".join(lines[1:close])
    body = "\n".join(lines[close + 1:]).lstrip("\n")
    try:
        root = yaml.compose(fm_text) if fm_text.strip() else None
    except yaml.YAMLError as e:
        _raise_malformed(path, e)
    if root is not None:
        _check_dup_keys(path, root)
    if root is None:
        # blank/comment-only frontmatter is an empty mapping; an explicit
        # composed `null` scalar must NOT coerce to {} (handled below)
        return {}, body
    try:
        fm = yaml.safe_load(fm_text)
    except yaml.YAMLError as e:
        _raise_malformed(path, e)
    if not isinstance(fm, dict):
        # explicit falsey non-mappings (false, 0, [], "", null) must fail,
        # never coerce to {}
        raise MetadataError(
            f"{path}: frontmatter is {type(fm).__name__}, expected mapping")
    _validate_consumed_fields(path, fm)
    return fm, body


def _raise_malformed(path: str, e: yaml.YAMLError) -> NoReturn:
    mark = getattr(e, "problem_mark", None)
    line = getattr(mark, "line", None)
    where = f" at line {line + 1}" if line is not None else ""
    raise MetadataError(f"{path}: malformed frontmatter YAML{where}") from None


def _check_dup_keys(path: str, node, visited=None) -> None:
    """Check actual YAML key types once per composed node, including aliases."""
    if visited is None:
        visited = set()
    if id(node) in visited:
        return
    visited.add(id(node))
    if isinstance(node, yaml.MappingNode):
        seen = set()
        loader = yaml.SafeLoader("")
        try:
            for key_node, value_node in node.value:
                try:
                    # Merge directives are resolved by safe_load afterward;
                    # their ordinary YAML override semantics remain intact.
                    key = (key_node.tag, "<<") if key_node.tag == "tag:yaml.org,2002:merge" else loader.construct_object(key_node, deep=True)
                    hash(key)
                except (yaml.YAMLError, TypeError):
                    raise MetadataError(f"{path}: unsupported frontmatter key type") from None
                if key in seen:
                    line = key_node.start_mark.line + 1
                    raise MetadataError(f"{path}: duplicate frontmatter key at line {line}")
                seen.add(key)
                _check_dup_keys(path, value_node, visited)
        finally:
            loader.dispose()
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            _check_dup_keys(path, item, visited)


def _validate_consumed_fields(path: str, fm: dict) -> None:
    """Type-check only the shapes the existing merge/reconcile code actually
    consumes, BEFORE any model call. Explicit nulls are kept where current
    code already tolerates them (status/course via 'or', created pass-
    through); unsupported source shapes and null/non-string tags fail
    loudly instead. No casting, stringifying, or guessing."""
    def fail(field: str, value) -> NoReturn:
        raise MetadataError(
            f"{path}: frontmatter field {field!r} has incompatible type "
            f"{type(value).__name__}")

    if "source" in fm:
        # shared reader: arrays OK, legacy comma scalars AMBIGUOUS (loud,
        # pre-model), unsupported shapes loud
        read_source_labels(fm["source"], path)
    # null tags would crash the set-union post-model: not currently
    # supported, so fail loudly like any other incompatible shape
    if "tags" in fm and (not isinstance(fm["tags"], list)
                         or not all(isinstance(t, str) for t in fm["tags"])):
        fail("tags", fm["tags"])
    for field in ("status", "course"):
        if field in fm and not isinstance(fm[field], (str, type(None))):
            fail(field, fm[field])
    if "created" in fm and not isinstance(
            fm["created"], (str, datetime.date, type(None))):
        fail("created", fm["created"])


_MERGE_PROMPT = """Two versions of a note titled "{title}" need to become one -- they were filed \
separately (different source lectures covering the same course) and must not silently overwrite \
each other.

Existing body:
---
{existing}
---

New content to merge in:
---
{new}
---

Merge into one coherent body: keep everything factually distinct from both, deduplicate anything \
stated twice, resolve into clean prose/structure -- don't just concatenate with a separator. \
Preserve existing [[wikilinks]] and citations from either side. Start with a ## heading.

Output only the merged markdown body, nothing else."""


# Status flags that a fresh write may RESOLVE.  'review-needed' is a
# state, not a historical fact: the newest write is the result of a fresh
# verification pass over the source, so a clean result resolves a stale
# flag instead of keeping it forever.  Every other flag (for example
# 'llm-expanded') stays: it records what happened to the note's content.
_RESOLVABLE_STATUS_FLAGS = {"review-needed"}


def _merge_status(a: str, b: str) -> str:
    """Merge the previous status with the status of the new write."""
    old = {f for f in (a or "clean").split("+") if f and f != "clean"}
    new = {f for f in (b or "clean").split("+") if f and f != "clean"}
    flags = {f for f in old if f not in _RESOLVABLE_STATUS_FLAGS} | new
    return "+".join(sorted(flags)) if flags else "clean"


def _write_markdown(target_dir: str, doc_type: str, title: str, course: str,
                     tags: list[str], source: str, created: str, status: str, body: str) -> str:
    # Obsidian resolves [[links]] against filenames, not the frontmatter
    # title field -- if a title has a character sanitize_title() strips from
    # the filename (e.g. a colon), a link using the raw title text would
    # point at a file that doesn't exist. Sanitize once, use it as both
    # filename and stored title, so the two can never drift apart.
    title = sanitize_title(title)
    path = os.path.join(target_dir, f"{title}.md")
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"cannot create dir {target_dir}: {e}") from e

    existing_fm: dict = {}
    source_labels: list[str] = []
    if os.path.exists(path):
        # A same-title note already exists -- merge instead of the previous
        # behavior (silent overwrite), which destroyed real content live:
        # a second lecture's recovery pass clobbered a hand-reconstructed
        # logistics note because both happened to produce the same title.
        import gemini_client
        existing_fm, existing_body = _read_markdown(path)  # strict, pre-model
        body = gemini_client.text_call(
            _MERGE_PROMPT.format(title=title, existing=existing_body, new=body)
        )
        tags = sorted(set(existing_fm.get("tags", [])) | set(tags))
        # exact-label combination: never splits comma-containing filenames
        existing_labels = read_source_labels(existing_fm.get("source"),
                                             path=path)
        source_labels = sorted(set(existing_labels) | {source}) if source \
            else sorted(set(existing_labels))
        status = _merge_status(existing_fm.get("status", ""), status)
        created = existing_fm.get("created", created)  # keep the earlier date
        course = existing_fm.get("course", course) or course

    fm = {
        "title": title,
        "type": doc_type,
        "course": courses_mod.reconcile(course, body),
        "tags": tags,
        # canonical Phase0 serialization: explicit ARRAY of exact
        # filename-label strings (a client filename containing commas is
        # ONE label; not a trusted document/page identity); the merge path
        # above already produced a deterministic label list
        "source": source_labels if source_labels
        else ([source] if source else []),
        "created": created,
        "status": status,
    }
    fm.update(_preserved_metadata(existing_fm))
    frontmatter = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True)
    content = f"---\n{frontmatter}---\n\n{body.strip()}\n"
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    except OSError:
        raise  # write failures here are real failures -- let ingest's handler clean up
    return path


def write_note(title: str, course: str, tags: list[str], source: str,
                created: str, status: str, body: str) -> str:
    return _write_markdown(config.NOTES, "note", title, course, tags, source, created, status, body)


def write_practice(title: str, course: str, tags: list[str], source: str,
                    created: str, status: str, body: str) -> str:
    return _write_markdown(config.PRACTICE, "practice", title, course, tags, source, created, status, body)


def note_course(path: str) -> str:
    fm, _ = _read_markdown(path)
    return fm.get("course", "") or ""


def write_moc(title: str, course: str, tags: list[str], source: str, created: str,
              moc_type: str, body: str, overwrite: bool = False) -> str:
    """overwrite=True skips the normal same-title merge path -- used for the
    course-level roll-up, which is meant to be fully regenerated each time
    (a deterministic link list, not narrative content worth LLM-merging
    with its own previous version). Lecture MOCs go through the normal
    merge-safe path since a genuine title collision there should behave
    like everything else in the vault."""
    try:
        os.makedirs(config.MOCS, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"cannot create MOC dir {config.MOCS}: {e}") from e
    if overwrite:
        title = sanitize_title(title)
        path = os.path.join(config.MOCS, f"{title}.md")
        preserved: dict = {}
        if os.path.exists(path):
            # strict parse BEFORE the regeneration write: malformed existing
            # metadata must fail loudly, not be clobbered by fresh boilerplate
            existing_fm, _ = _read_markdown(path)
            created = existing_fm.get("created", created)  # keep earlier date
            preserved = _preserved_metadata(existing_fm)
        fm = {
            "title": title,
            "type": moc_type,
            "course": courses_mod.reconcile(course, body) if course else course,
            "tags": tags,
            "source": [source] if source else [],
            "created": created,
            "status": "clean",
        }
        fm.update(preserved)
        frontmatter = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True)
        content = f"---\n{frontmatter}---\n\n{body.strip()}\n"
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        except OSError as e:
            raise RuntimeError(f"cannot write MOC {path}: {e}") from e
        return path
    return _write_markdown(config.MOCS, moc_type, title, course, tags, source, created, "clean", body)


def _sha256(path: str) -> str:
    """SHA-256 of the file's EXACT raw bytes. Unreadable files fail loudly
    -- a swallowed error used to produce an empty digest, i.e. a bogus
    identity that could alias two distinct unreadable sources."""
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _content_hash(path: str) -> str:
    """Canonical Phase0 source identity: SHA-256 of the exact original
    bytes. The earlier extracted-text identity collapsed visually distinct
    text-empty PDFs (and same-visible-text/different-byte re-exports) into
    one -- that hazard is closed here; full atomic staging/journaling for
    concurrent copies remains an explicit open issue, as does re-archiving
    of existing live resources (none are migrated/reprocessed)."""
    return _sha256(path)


def stage_resource(source_path: str) -> tuple[str, bool]:
    """Returns (archived_path, is_new). archived_path may differ from the
    source's own filename. A genuine filename collision (two different
    courses both naming a lecture "L0.pdf", say) destroyed two real
    archived sources live before this existed: stage_resource did a blind
    overwrite, and every note filed from the first "L0.pdf" was left
    pointing at a completely different PDF with no warning. Now: a genuine
    collision gets a disambiguated name instead of overwriting anything.

    is_new is False whenever these EXACT bytes are already archived
    anywhere in 02-Resources/ (byte-identical renamed re-drops reuse the
    existing archive; same-name different-byte sources are preserved under
    a disambiguated name). Unreadable sources/archives fail loudly instead
    of producing a bogus identity."""
    import shutil
    base = os.path.basename(source_path)
    dest = os.path.join(config.RESOURCES, base)
    src_hash = _sha256(source_path)  # loud on unreadable source

    if os.path.exists(dest) and _sha256(dest) == src_hash:
        return dest, False

    if os.path.isdir(config.RESOURCES):
        fnames = os.listdir(config.RESOURCES)  # unreadable archives fail closed
        for fname in fnames:
            existing = os.path.join(config.RESOURCES, fname)
            if existing == dest or not os.path.isfile(existing):
                continue
            if _sha256(existing) == src_hash:
                return existing, False

    if os.path.exists(dest):
        name, ext = os.path.splitext(base)
        n = 2
        while os.path.exists(dest):
            dest = os.path.join(config.RESOURCES, f"{name} ({n}){ext}")
            n += 1

    shutil.copy2(source_path, dest)
    return dest, True


def git_commit(message: str, paths: list[str]) -> None:
    """Commit EXACTLY the requested vault-relative paths and nothing else:
    unrelated pre-staged index entries and untouched worktree files stay
    exactly as they were (verified with literal pathspecs at add and an
    explicit --only path-limited commit; no reset/stash/index rewrite, no
    push, no hooks bypassed). Empty paths is a no-op that touches nothing.
    Requested paths unchanged -> quiet no-op even with unrelated staged
    changes. Outside-vault or otherwise unsafe paths are rejected BEFORE
    any Git invocation. GIT_LITERAL_PATHSPECS=1 makes bracket/comma/
    unicode filenames literal at every command (verified against the
    installed CLI, which supports this env var)."""
    if not paths:
        return
    vault_path = os.path.abspath(config.VAULT)
    vault_root = os.path.realpath(vault_path)
    rel = []
    for p in paths:
        absolute = os.path.abspath(p)
        if os.path.commonpath([absolute, vault_path]) != vault_path:
            raise ValueError(f"path outside vault refused: {p}")
        relative = os.path.relpath(absolute, vault_path)
        if relative == "." or relative.split(os.sep)[0] == ".git":
            raise ValueError(f"unsafe vault path refused: {p}")
        cursor = vault_path
        for part in relative.split(os.sep):
            cursor = os.path.join(cursor, part)
            if os.path.islink(cursor):
                raise ValueError(f"symlink path refused: {p}")
        if not os.path.isfile(absolute):
            raise ValueError(f"not an existing regular file: {p}")
        rel.append(relative)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k != "EDITOR"}
    # Keep explicit caller config isolation (tests) and normal Git identity
    # discovery (production); never inherit index/worktree/object overrides.
    for key in ("GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        if key in os.environ:
            env[key] = os.environ[key]
    env.update(GIT_LITERAL_PATHSPECS="1", GIT_OPTIONAL_LOCKS="0",
               GIT_TERMINAL_PROMPT="0")
    def _git(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *argv], cwd=vault_root, env=env,
                              capture_output=True, text=True, check=False)
    r = _git("add", "--", *rel)
    if r.returncode != 0:
        raise RuntimeError(f"git add failed: {r.stderr.strip()[:200]}")
    r = _git("diff", "--cached", "--quiet", "--", *rel)
    if r.returncode == 0:
        return  # no requested change: do not invoke commit or hooks
    if r.returncode != 1:
        raise RuntimeError(f"git diff failed: {r.stderr.strip()[:200]}")
    r = _git("commit", "--only", "-q", "-m", message, "--", *rel)
    if r.returncode != 0:
        raise RuntimeError(f"git commit failed: {r.stderr.strip()[:200]}")


_STAGING_CATEGORIES = {"note": (lambda: config.NOTES, "note"),
                       "practice": (lambda: config.PRACTICE, "practice"),
                       "moc": (lambda: config.MOCS, None)}


def stage_markdown(category: str, *, title: str, course: str,
                   tags: list, source: str, created: str, status: str,
                   body: str, stage_root: str, proposal_id: str,
                   moc_type: str = "moc") -> dict:
    """Explicit Phase0 staged Markdown proposal adapter (STAGES ONLY --
    never promotes, never writes the live vault, grants no ownership).

    Builds the full supplied candidate document (exact body, NO model
    merge of any existing body) using the same metadata conventions and
    the ONE shared strict parser as the legacy write path, then stages it
    via the accepted staging primitive under an explicitly initialized
    stage root. Returns the staging manifest/receipt (target_state
    protected/new-proposal), never a live path.

    Deterministic boundaries: no courses.reconcile, no Gemini/client
    calls, no Git, no mkdir in the vault. `source` is a TRUSTED client
    filename label stored verbatim as a ONE-element array (commas are
    literal; never split); model identity fields are untrusted and simply
    carried as supplied. Existing-target opaque keys/aliases/nested
    metadata/dates are preserved via the shared helpers; an ambiguous or
    malformed existing source/YAML fails BEFORE any stage artifact is
    written, with the original bytes intact.

    The SAFE base read uses the accepted fd/nofollow staging helpers (no
    ordinary open of the target: symlink/FIFO/non-regular targets are
    refused without following). The exact base observed here is passed as
    the caller-supplied expected_base precondition, so a base that
    changes between this read and staging fails the stage before any
    artifact mutation -- candidate metadata derived from base A can never
    silently bind to base B. initialize_stage is CALLER one-time setup;
    an uninitialized stage root fails, never auto-initializes.
    """
    if not isinstance(category, str) or category not in _STAGING_CATEGORIES:
        raise MetadataError(
            f"category must be one of {sorted(_STAGING_CATEGORIES)}")
    dir_getter, default_type = _STAGING_CATEGORIES[category]
    target_dir = dir_getter()
    doc_type = default_type
    if category == "moc":
        if not isinstance(moc_type, str) or not moc_type.strip():
            raise MetadataError("moc_type must be a non-empty string")
        doc_type = moc_type
    if not isinstance(title, str) or not title.strip():
        raise MetadataError("title must be a non-empty string")
    title = sanitize_title(title)
    if not title:
        raise MetadataError("title sanitizes to an empty filename")
    if not isinstance(course, str):
        raise MetadataError("course must be a string")
    if not isinstance(tags, list) or not all(isinstance(t, str)
                                             for t in tags):
        raise MetadataError("tags must be a list of str")
    if not isinstance(source, (str, list)) or (
            isinstance(source, list)
            and not all(isinstance(item, str) for item in source)):
        raise MetadataError("source must be a string or a list of strings "
                            "(trusted client filename labels)")
    # ONE shared source-field reader semantics for the incoming exact
    # label: an empty string means NO label, a nonempty whitespace-only
    # label is invalid (it would become an invalid source array item), and a
    # comma-bearing filename label stays ONE literal label (never split,
    # never stripped).  Validated BEFORE any read or stage write.
    # A MERGED topic note may be built from several source documents: every
    # item is ONE exact filename label with the same semantics.
    if isinstance(source, str):
        incoming_labels: list[str] = ([] if source == ""
                                      else read_source_labels([source],
                                                             path="<source>"))
    else:
        incoming_labels = read_source_labels(source, path="<source>")
    for field, value in (("created", created), ("status", status),
                         ("body", body)):
        if not isinstance(value, str):
            raise MetadataError(f"{field} must be a string")

    relative = os.path.relpath(os.path.join(target_dir, f"{title}.md"),
                               config.VAULT)
    # BOUNDARY BEFORE ANY TARGET READ: the relative target path is checked
    # by the accepted helper (a category dir outside the vault, a traversal
    # or an excluded category root is refused HERE), BOTH literal roots are
    # opened/validated, and the stage root marker gate must pass before the
    # target is read at all.  No second path parser, no second tracker.
    parts = vs._validate_relative_path(relative)
    v_fd, v_id, s_fd, s_id = vs._validate_roots(config.VAULT, stage_root)
    try:
        # fail-closed marker gate: an uninitialized or wrongly bound stage
        # root never reaches the target read (never auto-initialized)
        vs._require_marker(s_fd, s_id, stage_root, v_id, config.VAULT)
        # SAFE base observation: fd/nofollow snapshot under the bound vault
        # root; symlink/FIFO/non-regular targets are refused without following
        state, before, ident = vs._snapshot_target(v_fd, parts)
    finally:
        os.close(v_fd)
        os.close(s_fd)

    if state == "present":
        assert before is not None and ident is not None
        try:
            text = before.decode("utf-8")
        except UnicodeDecodeError as e:
            raise MetadataError(
                f"{relative}: existing target is not valid UTF-8") from e
        # ONE shared strict parser: ambiguous/malformed existing metadata
        # fails HERE, before any stage artifact exists
        existing_fm, _existing_body = _parse_markdown_text(relative, text)
        preserved = _preserved_metadata(existing_fm)
        tags = sorted(set(existing_fm.get("tags", [])) | set(tags))
        existing_labels = read_source_labels(existing_fm.get("source"),
                                             path=relative)
        source_labels = sorted(set(existing_labels) | set(incoming_labels))
        status = _merge_status(existing_fm.get("status", ""), status)
        created = existing_fm.get("created", created)  # keep earlier date
        course = existing_fm.get("course", course) or course
        expected_base = {"state": "present", "sha256": vs._sha(before),
                         "size": len(before), "identity": list(ident)}
    else:
        preserved = {}
        source_labels = list(incoming_labels)
        expected_base = {"state": "absent"}

    fm = {
        "title": title,
        "type": doc_type,
        "course": course,  # deterministic: supplied/existing value only
        "tags": tags,
        "source": source_labels,
        "created": created,
        "status": status,
    }
    fm.update(preserved)
    frontmatter = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True)
    proposed = f"---\n{frontmatter}---\n\n{body}".encode("utf-8")
    return vs.stage_proposal(config.VAULT, stage_root, relative, proposed,
                             proposal_id, expected_base=expected_base)
