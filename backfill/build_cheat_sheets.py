#!/usr/bin/env python3
"""Build exam-eve cheat sheets from the live concept notes.

One deterministic digest per course -> one ``author_heavy`` call -> strict
post-processing: strip any fenced markdown wrapper, defuse every wikilink
whose target does not exist under ``01-Notes/``, ensure the four required
sections, and write a clean MOC.

Model touchpoint is injected in tests (``llm_fn(prompt, course)``); the
default lazily imports ``providers``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from typing import Any, Callable

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import obsidian_hygiene  # noqa: E402

COURSES = ("BDA", "CMM", "CN", "EML", "EVS")
SECTIONS = (
    "Master Comparison Tables",
    "Formula & Threshold Quick-Reference",
    "Top Exam Traps & Decision Rules",
    "Concept Quick-Links",
)
_WIKILINK_RE = re.compile(
    r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")


# ---------------------------------------------------------------- utilities
def _atomic_write_text(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    try:
        import yaml
        data = yaml.safe_load(text[3:end])
        fm = data if isinstance(data, dict) else {}
    except Exception:
        fm = {}
    body_start = text.find("\n", end + 4)
    body = text[body_start + 1:] if body_start != -1 else ""
    return fm, body


def _callout_body(text: str, name: str) -> str:
    match = re.search(
        rf"^>\s*\[!{re.escape(name)}\][^\n]*\n((?:>.*(?:\n|$))*)",
        text, re.M | re.I)
    if not match:
        return ""
    return "\n".join(line.lstrip("> ").rstrip()
                     for line in match.group(1).splitlines() if line.strip())


def valid_note_basenames(vault: str) -> set[str]:
    notes_dir = os.path.join(vault, "01-Notes")
    if not os.path.isdir(notes_dir):
        return set()
    return {name[:-3] for name in os.listdir(notes_dir)
            if name.endswith(".md")}


# ------------------------------------------------------------------- digest
def note_digest(path: str, course: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return None
    fm, body = _parse_frontmatter(text)
    if str(fm.get("course") or "").strip() != course:
        return None
    basename = os.path.basename(path)[:-3]
    headings = [h.strip() for h in re.findall(r"^##\s+(.+)$", body, re.M)
                if h.strip().lower() != "sources"]
    formulas = [re.sub(r"\s+", " ", m).strip()
                for m in re.findall(r"\$\$(.+?)\$\$", body, re.S)]
    pitfalls = [line.strip() for line in
                _callout_body(body, "danger").splitlines() if line.strip()]
    return {
        "basename": basename,
        "title": str(fm.get("title") or basename),
        "abstract": re.sub(r"\s+", " ", _callout_body(body, "abstract")).strip(),
        "formulas": formulas,
        "pitfalls": pitfalls,
        "headings": headings,
    }


def course_digest(vault: str, course: str) -> dict:
    notes_dir = os.path.join(vault, "01-Notes")
    notes = []
    if os.path.isdir(notes_dir):
        for name in sorted(os.listdir(notes_dir)):
            if not name.endswith(".md"):
                continue
            digest = note_digest(os.path.join(notes_dir, name), course)
            if digest:
                notes.append(digest)
    return {"course": course, "notes": notes}


CHEAT_PROMPT = """You are writing an exam-eve cheat sheet for {course}.
Use ONLY the verified course digest below.  Do not invent facts or notes.

Produce crisp, scannable Obsidian Markdown with exactly these four H2
sections, in this order:
## Master Comparison Tables
## Formula & Threshold Quick-Reference
## Top Exam Traps & Decision Rules
## Concept Quick-Links

Requirements:
- Comparison tables must contrast the concepts that students confuse.
- Formulas must be display math ($$...$$) with symbol definitions and
  applicability thresholds.
- Traps become decision rules ("if X, use Y; never Z").
- In Concept Quick-Links, link ONLY note basenames that appear in the
  digest, using [[Exact Basename]].  Never invent a link.
- No preamble, no fenced code block, no YAML frontmatter.
- Be dense: this is the last thing a student reads before the exam.

COURSE DIGEST (JSON):
{digest}
"""


def _default_llm(prompt: str, course: str) -> str:
    import providers
    return providers.call("author_heavy", prompt, json_mode=False,
                          course=course, stage="cheat_sheet")


# ------------------------------------------------------------ post-processing
def strip_fenced_wrapper(text: str) -> str:
    stripped = text.strip()
    match = re.match(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", stripped,
                     re.S | re.I)
    return match.group(1).strip() if match else stripped


def defuse_dangling_links(text: str, valid_basenames: set[str]) -> str:
    """Every non-existent [[target]] becomes plain text (alias wins)."""
    def replace(match: re.Match) -> str:
        target = match.group(1).strip()
        alias = match.group(2)
        if target in valid_basenames:
            return match.group(0)
        return alias if alias else target

    return _WIKILINK_RE.sub(replace, text)


def ensure_sections(body: str) -> str:
    lines = body.rstrip().split("\n")
    for section in SECTIONS:
        if not re.search(rf"^##\s+{re.escape(section)}\s*$", body, re.M):
            lines += ["", f"## {section}", "", "_No verified content._"]
    return "\n".join(lines).strip()


def render_cheat_sheet(course: str, body: str,
                       valid_basenames: set[str]) -> str:
    body = strip_fenced_wrapper(body)
    llm_fm, rest = _parse_frontmatter(body)
    if llm_fm:
        body = rest
    body = defuse_dangling_links(body.strip(), valid_basenames)
    body = ensure_sections(body)
    body = obsidian_hygiene.sanitize_obsidian_markdown(body)
    if not re.match(r"^#\s+", body):
        body = f"# {course} Cheat Sheet\n\n{body}"
    return "\n".join([
        "---",
        f"title: {course} Cheat Sheet",
        "type: moc",
        f"course: {course}",
        "tags: [moc, cheat-sheet]",
        "status: clean",
        "---",
        "",
        body,
        "",
    ])


def generate_cheat_sheet(vault: str, course: str, *,
                         llm_fn: Callable[[str, str], str] | None = None,
                         force: bool = False) -> dict:
    vault = os.path.expanduser(vault)
    cache = os.path.join(vault, "05-MOCs", ".cache",
                         f"{course}-cheatsheet.md")
    target = os.path.join(vault, "05-MOCs", f"{course} Cheat Sheet.md")
    if not force and os.path.exists(cache):
        with open(cache, encoding="utf-8") as handle:
            raw = handle.read()
        cached = True
    else:
        digest = course_digest(vault, course)
        prompt = CHEAT_PROMPT.format(
            course=course, digest=json.dumps(digest, indent=1,
                                             ensure_ascii=False))
        caller = llm_fn or _default_llm
        raw = caller(prompt, course)
        if not isinstance(raw, str) or not raw.strip():
            raise RuntimeError(f"{course}: cheat-sheet model returned no text")
        _atomic_write_text(cache, raw)
        cached = False
    valid = valid_note_basenames(vault)
    text = render_cheat_sheet(course, raw, valid)
    _atomic_write_text(target, text)
    return {"course": course, "path": target, "notes": len(valid),
            "cached": cached, "text": text}


def validate_frontmatter(text: str, course: str) -> dict:
    fm, _body = _parse_frontmatter(text)
    expected = {
        "title": f"{course} Cheat Sheet",
        "type": "moc",
        "course": course,
        "tags": ["moc", "cheat-sheet"],
        "status": "clean",
    }
    for key, value in expected.items():
        if fm.get(key) != value:
            raise ValueError(
                f"{course} cheat sheet frontmatter {key!r} is "
                f"{fm.get(key)!r}, expected {value!r}")
    return fm


# ---------------------------------------------------------------------- CLI
def run(vault: str, courses: list[str], *, force: bool = False,
        llm_fn: Callable[[str, str], str] | None = None) -> dict:
    summary = {}
    for course in courses:
        result = generate_cheat_sheet(vault, course, llm_fn=llm_fn,
                                      force=force)
        validate_frontmatter(result["text"], course)
        summary[course] = result
        print(f"  {course}: wrote {result['path']}", flush=True)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", default=os.environ.get(
        "SECONDBRAIN_VAULT", os.path.expanduser("~/Documents/second-brain-v2")))
    parser.add_argument("--courses", nargs="+", default=list(COURSES))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    run(args.vault, args.courses, force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
