"""Union + semantic-dedup merge for competing vault-note proposals.

When two stage proposals target the same note (e.g. CMM_L3 and CMM_L4 both
proposing "The Sequencing and Timing Problem"), merge them into ONE normal
proposal document instead of filing duplicates.

Policy (UPGRADE_PLAN.md v0.2.115, user decision):
- union with semantic dedup; the semantic merge callable is INJECTABLE
  (offline default: no-op -> fallback mode; real model calls must go through
  the existing counted clients, never raw from here);
- NO-SILENT-LOSS: only near-duplicate lines (identical after whitespace
  normalization) or lines the injected merge function explicitly merges may
  be removed; every contributing lecture stays cited in `sources`;
- output is a normal proposal document (frontmatter + body) for the staging
  path -- never a direct vault write;
- low-confidence fallback: merge_fn returning None / raising / returning a
  non-string falls back to `## From <doc>` sections so nothing is dropped.

Deterministic: same inputs -> byte-identical output. Offline: stdlib only.

Run tests (from repo root):
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest test_proposal_merge -v
"""

import re

__all__ = ["merge_competing", "semantic_dedup"]

_SOURCE_KEY_RE = re.compile(r"^source:\s*$")
_SOURCE_ITEM_RE = re.compile(r"^\s*-\s+(.+?)\s*$")


def _norm(line: str) -> str:
    """Whitespace-normalized form of a line for duplicate comparison."""
    return " ".join(line.split())


def _split_frontmatter(text: str) -> tuple[list[str], str]:
    """Split a markdown document into frontmatter lines and body text.

    Frontmatter is a leading `---` line through the next `---` line. If the
    close delimiter is missing, the whole text is treated as body (no
    frontmatter).
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return [], text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], "\n".join(lines[i + 1:])
    return [], text


def _frontmatter_sources(front_lines: list[str]) -> list[str]:
    """Extract the `source:` list items from frontmatter lines."""
    sources: list[str] = []
    in_source = False
    for line in front_lines:
        if _SOURCE_KEY_RE.match(line):
            in_source = True
            continue
        if in_source:
            item = _SOURCE_ITEM_RE.match(line)
            if item:
                sources.append(item.group(1))
            else:
                in_source = False
    return sources


def _rebuild_frontmatter(front_lines: list[str], sources: list[str]) -> str:
    """Rebuild frontmatter with the `source:` list replaced by `sources`.

    Other frontmatter lines are kept verbatim. If there is no frontmatter
    and no sources, return ""; if there is no frontmatter but there are
    sources, synthesize a minimal frontmatter block.
    """
    items = [f"- {s}" for s in sources]
    if not front_lines:
        if not items:
            return ""
        return "---\nsource:\n" + "\n".join(items) + "\n---\n"
    out: list[str] = []
    replaced = False
    in_source = False
    for line in front_lines:
        if _SOURCE_KEY_RE.match(line):
            in_source = True
            replaced = True
            out.append("source:")
            out.extend(items)
            continue
        if in_source and _SOURCE_ITEM_RE.match(line):
            continue  # drop old source items; union replaces them
        in_source = False
        out.append(line)
    if not replaced:
        out.append("source:")
        out.extend(items)
    return "---\n" + "\n".join(out) + "\n---\n"


def _collect_additions(
    base_norm_lines: set[str], seen: set[str], body: str
) -> list[str]:
    """Return body lines absent from the base (and earlier proposals).

    Comparison is on whitespace-normalized lines; the first raw occurrence
    wins. Blank lines are kept only as paragraph separators (never treated
    as content, never duplicated).
    """
    additions: list[str] = []
    for raw in body.splitlines():
        norm = _norm(raw)
        if not norm:
            if additions and additions[-1] != "":
                additions.append("")
            continue
        if norm in base_norm_lines or norm in seen:
            continue
        seen.add(norm)
        additions.append(raw.rstrip())
    while additions and additions[-1] == "":
        additions.pop()
    return additions


def semantic_dedup(sections: list[dict], merge_fn=None) -> dict | None:
    """Fold per-proposal addition sections through an injectable merge_fn.

    sections: list of {"source_doc": str, "lines": list[str]}.
    merge_fn(a: str, b: str) -> str: merges two addition blocks; must be
    offline-injected by the caller (tests use fakes; production must pass a
    callable backed by the existing counted model clients).

    Returns {"mode": "semantic", "lines": [...]} on success, or None when
    merge_fn is None, raises, or returns anything that is not a str -- the
    caller then uses fallback mode (NO-SILENT-LOSS).
    """
    if merge_fn is None:
        return None
    if not sections:
        return {"mode": "semantic", "lines": []}
    acc_lines = list(sections[0]["lines"])
    for section in sections[1:]:
        try:
            merged = merge_fn("\n".join(acc_lines), "\n".join(section["lines"]))
        except Exception:
            return None
        if not isinstance(merged, str):
            return None
        acc_lines = merged.splitlines()
    return {"mode": "semantic", "lines": acc_lines}


def merge_competing(
    base_text: str, proposals: list[dict], merge_fn=None
) -> dict:
    """Merge >=2 competing proposals for one note into a single proposal.

    base_text: shared base document (frontmatter + body), or "" if none.
    proposals: list of {"source_doc": str, "text": str,
    "frontmatter_sources": list[str]} with len >= 2 (fail loud otherwise).
    merge_fn: optional injectable semantic merge callable; None/raising/
    malformed -> fallback mode.

    Returns {"text": merged_markdown, "mode": "semantic"|"fallback",
    "sources": sorted(set(union of proposal + base sources))}. The text is a
    normal proposal document (frontmatter with the unioned `source:` list +
    merged body) suitable for the staging path -- never a vault write.
    """
    if not isinstance(base_text, str):
        raise ValueError("base_text must be a string")
    if not isinstance(proposals, (list, tuple)):
        raise ValueError("proposals must be a list of dicts")
    if len(proposals) < 2:
        raise ValueError(
            f"merge_competing needs at least 2 competing proposals, "
            f"got {len(proposals)}"
        )
    for i, prop in enumerate(proposals):
        if not isinstance(prop, dict):
            raise ValueError(f"proposal #{i} is not a dict")
        missing = {
            "source_doc",
            "text",
            "frontmatter_sources",
        } - set(prop)
        if missing:
            raise ValueError(
                f"proposal #{i} is missing required keys: {sorted(missing)}"
            )
        if not isinstance(prop["source_doc"], str) or not prop["source_doc"]:
            raise ValueError(f"proposal #{i} has an empty source_doc")
        if not isinstance(prop["text"], str):
            raise ValueError(f"proposal #{i} text must be a string")
        if not isinstance(prop["frontmatter_sources"], list):
            raise ValueError(
                f"proposal #{i} frontmatter_sources must be a list"
            )

    base_front, base_body = _split_frontmatter(base_text)
    base_sources = _frontmatter_sources(base_front)
    base_norm_lines = {
        _norm(line) for line in base_body.splitlines() if line.strip()
    }

    seen: set[str] = set()
    sections: list[dict] = []
    for prop in proposals:
        _front, body = _split_frontmatter(prop["text"])
        sections.append(
            {
                "source_doc": prop["source_doc"],
                "lines": _collect_additions(base_norm_lines, seen, body),
            }
        )

    sources = sorted(
        {s for p in proposals for s in p["frontmatter_sources"]}
        | set(base_sources)
    )

    semantic = semantic_dedup(sections, merge_fn)
    if semantic is not None:
        mode = "semantic"
        merged = "\n".join(semantic["lines"]).strip("\n")
    else:
        mode = "fallback"
        parts = []
        for section in sections:
            if section["lines"]:
                block = "\n".join(section["lines"]).strip("\n")
                parts.append(f"## From {section['source_doc']}\n\n{block}")
        merged = "\n\n".join(parts)

    body = base_body.rstrip("\n")
    if merged:
        body = f"{body}\n\n{merged}\n" if body else f"{merged}\n"
    elif body:
        body = f"{body}\n"

    return {
        "text": _rebuild_frontmatter(base_front, sources) + body,
        "mode": mode,
        "sources": sources,
    }
