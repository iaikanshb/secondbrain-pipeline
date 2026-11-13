#!/usr/bin/env python3
"""link_enrichment.py — make published V2 notes a real linked, illustrated
second brain. Four local-only passes over a published vault (NO model calls):

1. Source-link repair: dead hash links (`[CMM_L3.pdf p.000002](sha256:...)`)
   become real Obsidian links that open the source PDF at the page:
   `[[CMM_L3.pdf#page=2|CMM_L3.pdf p.2]]`.
2. Figure embeds: every page a note cites gets its PDF page rendered once to
   `03-Attachments/<deck>-p<N>.png` and embedded under `## Figures`.
3. Wikilink injection: first plain-text mention of another note's title
   becomes a `[[wikilink]]` (self/duplicate/code/headings skipped).
4. MOC synthesis: one Map-of-Content per source deck + a course index in
   05-MOCs/.

Deterministic and idempotent (running twice changes nothing).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

VAULT_SUBDIRS = ("01-Notes", "05-MOCs")

_HASH_LINK = re.compile(
    r"\[([^\]]+)\]\((sha256:[0-9a-f]{64}:p\d{6})\)")
_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.S)
_CODE = re.compile(r"(```.*?```|`[^`]+`|\$\$.*?\$\$|\$[^$\n]+\$)", re.S)
_EXISTING_LINK = re.compile(r"\[\[[^\]]+\]\]|\[[^\]]*\]\([^)]*\)")


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _safe_read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


# --- source-link repair ------------------------------------------------------

def _page_map_from_manifests(vault: str) -> dict[str, tuple[str, int]]:
    """page-hash -> (deck filename, physical page) from the course catalog."""
    out: dict[str, tuple[str, int]] = {}
    catalog_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "docs", "COURSES_V2.json")
    try:
        with open(catalog_path, encoding="utf-8") as fh:
            catalog = json.load(fh)
    except (OSError, ValueError):
        return out
    res = os.path.join(vault, "02-Resources")
    for _course, info in catalog.items():
        for deck in info.get("decks", []):
            path = os.path.join(res, deck)
            if not os.path.exists(path):
                continue
            digest = _sha256_file(path)
            count = 99999
            try:
                import pymupdf
                with pymupdf.open(path) as doc:
                    count = len(doc)
            except Exception as exc:  # noqa: BLE001 — best-effort page count
                print(f"page count failed for {deck}: {exc}")
            for page in range(1, count + 1):
                out[f"sha256:{digest}:p{page:06d}"] = (deck, page)
    return out


def repair_source_links(text: str,
                        page_map: dict[str, tuple[str, int]],
                        vault: str = "") -> tuple[str, int, list[tuple[str, int]]]:
    """Rewrite dead hash links; also return the (deck, page) pairs cited."""
    count = 0
    cited: list[tuple[str, int]] = []

    def _sub(m: re.Match) -> str:
        nonlocal count
        page_id = m.group(2)
        hit = page_map.get(page_id)
        if not hit:
            return m.group(0)
        deck, page = hit
        count += 1
        if (deck, page) not in cited:
            cited.append((deck, page))
        return f"[[{deck}#page={page}|{deck[:-4]} p.{page}]]"

    text = _HASH_LINK.sub(_sub, text)
    # normalize labels of links already rewritten by an earlier run
    def _norm(m: re.Match) -> str:
        deck, page = m.group(1), int(m.group(2))
        if (deck, page) not in cited:
            cited.append((deck, page))
        return f"[[{deck}#page={page}|{deck[:-4]} p.{page}]]"
    text = re.sub(
        r"\[\[(\S+\.pdf)#page=(\d+)\|[^\]]*\]\]", _norm, text)
    # markdown-style links that point at vault PDFs (any label, optional
    # #page anchor, URL-encoded or bare deck names) -> wikilinks
    md_count = 0

    def _md_sub(m: re.Match) -> str:
        nonlocal md_count
        target = m.group(2)
        from urllib.parse import unquote
        target = unquote(target)
        am = re.match(r"(\S+\.pdf)(?:#page=(\d+))?", target)
        if not am:
            return m.group(0)
        deck, page = am.group(1), int(am.group(2) or 0)
        if not os.path.exists(os.path.join(vault, "02-Resources", deck)):
            return m.group(0)
        md_count += 1
        if (deck, page) not in cited and page:
            cited.append((deck, page))
        label = f"{deck[:-4]} p.{page}" if page else deck[:-4]
        anchor = f"#page={page}" if page else ""
        return f"[[{deck}{anchor}|{label}]]"

    text = re.sub(r"\[([^\]]+)\]\(([^)]+\.pdf[^)]*)\)", _md_sub, text)
    count += md_count
    return text, count, cited


# --- source-line normalization ----------------------------------------------

# One flexible Sources-line matcher: bullet, optional bold, deck name
# (spaces/parens allowed) ending in .pdf, then any of the notations the
# model has produced: ": p000024", ", p. 142", "p. 43", "physical page 19",
# 'page "sha256:...:p000012"'.
_SRC_LINE = re.compile(
    r"^(\s*[-*]\s*)(?:\*\*)?(\S[^,;:]*?\.pdf)(?:\*\*)?(?::|,|\s)"
    r"\s*(?:physical page|page)?\s*\"?(?:sha256:[0-9a-f]{64}:)?"
    r"p?[.\s]*(\d{1,6})\b(.*)$"
)

# "- [Deck.pdf](encoded path), physical page 19." (md link + page prose)
_MD_PHYSICAL = re.compile(
    r"^(\s*[-*]\s*)\[([^\]]+\.pdf)\]\((?:[^)(]|\([^)]*\))+\),?\s+"
    r"(?:physical )?page\s+(\d{1,6})\.?\s*(.*)$"
)


def repair_source_lines(text: str, vault: str,
                        cited: list[tuple[str, int]]) -> tuple[str, int]:
    """Normalize every '## Sources' line that names a vault PDF + page into
    a wikilink, whatever notation the model used. Idempotent."""
    m = re.search(r"^## Sources\s*$", text, re.M)
    if not m:
        return text, 0
    head, tail = text[:m.end()], text[m.end():]
    fixed = 0
    out_lines = []
    for line in tail.split("\n"):
        new = line
        if "[[" not in line:
            mp = _MD_PHYSICAL.match(line)
            if mp:
                from urllib.parse import unquote
                deck = os.path.basename(unquote(mp.group(2)))
                page = int(mp.group(3))
                if os.path.exists(os.path.join(vault, "02-Resources", deck)):
                    label = f"{deck[:-4]} p.{page}"
                    new = f"{mp.group(1)}[[{deck}#page={page}|{label}]]"
                    fixed += 1
                    if (deck, page) not in cited:
                        cited.append((deck, page))
                    out_lines.append(new)
                    continue
            lm = _SRC_LINE.match(line)
            if not lm:
                continue
            deck, page = lm.group(2).strip(), int(lm.group(3))
            if not os.path.exists(os.path.join(vault, "02-Resources", deck)):
                continue
            rest = re.sub(r"\s*\(?sha256:[0-9a-f]{64}:p\d+\)?", "", lm.group(4))
            rest = re.sub(r"^\s*[,:;]", "", rest)
            rest = re.sub(r"\s*\b" + re.escape(deck[:-4]) + r"\b\s*p?\.?\s*N?\d*\b", "", rest)
            label = f"{deck[:-4]} p.{page}"
            new = (f"{lm.group(1)}[[{deck}#page={page}|{label}]]"
                   f"{rest.rstrip()}")
            fixed += 1
            if (deck, page) not in cited:
                cited.append((deck, page))
            break
        out_lines.append(new)
    return head + "\n".join(out_lines), fixed


# --- figure embeds -----------------------------------------------------------

def render_page_images(vault: str, cited: list[tuple[str, int]],
                       attachments: str) -> list[str]:
    """Render each cited (deck, page) once to attachments PNG; return embeds."""
    try:
        os.makedirs(attachments, exist_ok=True)
    except OSError as exc:
        print(f"cannot create attachments dir {attachments}: {exc}")
        return []
    embeds: list[str] = []
    for deck, page in cited:
        base = f"{deck[:-4]}-p{page:03d}"
        dest = os.path.join(attachments, base + ".png")
        if not os.path.exists(dest):
            src = os.path.join(vault, "02-Resources", deck)
            if not os.path.exists(src):
                continue
            try:
                import pymupdf
                with pymupdf.open(src) as doc:
                    if not (1 <= page <= len(doc)):
                        continue
                    pix = doc[page - 1].get_pixmap(dpi=140)
                    pix.save(dest)
            except Exception as exc:  # noqa: BLE001 — a missing image must
                # not block the enrichment of the note text
                print(f"render failed {deck} p{page}: {exc}")
                continue
        if os.path.exists(dest):
            embeds.append(f"![[{base}.png]]\n*{deck[:-4]}, page {page}*")
    return embeds


def embed_figures(text: str, embeds: list[str]) -> str:
    """Insert page-image embeds right under the ## Figures heading."""
    if not embeds:
        return text
    block = "\n\n### Source page images\n\n" + "\n\n".join(embeds) + "\n"
    if "### Source page images" in text:
        return text
    m = re.search(r"^## Figures\s*$", text, re.M)
    if not m:
        return text
    pos = text.index("\n", m.end()) + 1 if "\n" in text[m.end():] else len(text)
    return text[:pos] + block + text[pos:]


# --- wikilink injection ------------------------------------------------------

def inject_wikilinks(text: str, titles: dict[str, str],
                     self_title: str | None = None) -> tuple[str, int]:
    """Wrap the first plain-text mention of each other note's title."""
    fm = _FRONTMATTER.match(text)
    head, body = (fm.group(0), text[fm.end():]) if fm else ("", text)
    if self_title is None:
        m = re.search(r'^title:\s*"?(.+?)"?\s*$', head, re.M)
        self_title = m.group(1).strip() if m else ""
    self_key = (self_title or "").lower()
    masks: list[tuple[int, int]] = []
    for pat in (_CODE, _EXISTING_LINK, re.compile(r"^#{1,6} .*$", re.M)):
        for m in pat.finditer(body):
            masks.append((m.start(), m.end()))

    def in_mask(pos: int) -> bool:
        return any(a <= pos < b for a, b in masks)

    edits: list[tuple[int, int, str]] = []
    linked: set[str] = set()
    for title, basename in sorted(titles.items(), key=lambda kv: -len(kv[0])):
        if (title.lower() == self_key or title.lower() in linked
                or len(title) < 4):
            continue
        pattern = re.compile(r"(?<![\[\w])" + re.escape(title) + r"(?![\]\w])",
                             re.I)
        for m in pattern.finditer(body):
            if in_mask(m.start()):
                continue
            edits.append((m.start(), m.end(), f"[[{basename}|{m.group(0)}]]"))
            linked.add(title.lower())
            break
    if not edits:
        return text, 0
    out: list[str] = []
    last = 0
    for start, end, repl in sorted(edits):
        out.append(body[last:start])
        out.append(repl)
        last = end
    out.append(body[last:])
    return head + "".join(out), len(edits)


# --- MOC synthesis -----------------------------------------------------------

def _note_meta(path: str) -> dict[str, Any]:
    meta: dict[str, Any] = {"title": os.path.basename(path)[:-3],
                            "source": "", "path": path}
    head = _safe_read(path)[:2000]
    m = _FRONTMATTER.match(head)
    if not m:
        return meta
    title = re.search(r'^title:\s*"?(.+?)"?\s*$', m.group(0), re.M)
    if title:
        meta["title"] = title.group(1).strip()
    sources = re.findall(r"-\s*(\S+\.pdf)", m.group(0))
    if sources:
        meta["source"] = sources[0]
    return meta


def synthesize_mocs(vault: str) -> int:
    """One MOC per source deck + a course index, in 05-MOCs/."""
    notes_dir = os.path.join(vault, "01-Notes")
    mocs_dir = os.path.join(vault, "05-MOCs")
    try:
        os.makedirs(mocs_dir, exist_ok=True)
        notes = sorted(f for f in os.listdir(notes_dir) if f.endswith(".md"))
    except OSError:
        return 0
    metas = [_note_meta(os.path.join(notes_dir, f)) for f in notes]
    for meta in metas:
        meta["basename"] = os.path.basename(meta["path"])[:-3]
    by_deck: dict[str, list[dict[str, Any]]] = {}
    for meta in metas:
        if meta["source"]:
            by_deck.setdefault(meta["source"], []).append(meta)
    written = 0
    for deck, group in sorted(by_deck.items()):
        moc = f"## {deck[:-4]} — notes\n\n"
        for meta in sorted(group, key=lambda m: m["title"].lower()):
            b = meta["basename"]
            t = meta["title"]
            moc += f"- [[{b}|{t}]]\n" if b != t else f"- [[{b}]]\n"
        dest = os.path.join(mocs_dir, f"{deck[:-4]} MOC.md")
        if _safe_read(dest) != moc:
            try:
                with open(dest, "w", encoding="utf-8") as fh:
                    fh.write(moc)
            except OSError:
                continue
        written += 1
    index = "# Course index\n\n"
    for deck in sorted(by_deck):
        index += f"- [[{deck[:-4]} MOC]]\n"
    dest = os.path.join(mocs_dir, "Course Index.md")
    if _safe_read(dest) != index:
        try:
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(index)
        except OSError:
            return written
    return written + 1


# --- driver ------------------------------------------------------------------

def enrich_vault(vault: str) -> dict[str, int]:
    """All four passes over a published vault. Idempotent."""
    notes_dir = os.path.join(vault, "01-Notes")
    attachments = os.path.join(vault, "03-Attachments")
    try:
        notes = sorted(f for f in os.listdir(notes_dir) if f.endswith(".md"))
    except OSError:
        return {"notes": 0}
    titles = {_note_meta(os.path.join(notes_dir, f))["title"]: f[:-3]
              for f in notes}
    page_map = _page_map_from_manifests(vault)
    stats: dict[str, int] = {"source_links_fixed": 0, "wikilinks_added": 0,
                             "images_embedded": 0, "notes_touched": 0,
                             "mocs_written": 0}
    for fname in notes:
        path = os.path.join(notes_dir, fname)
        original = _safe_read(path)
        if not original:
            continue
        meta = _note_meta(path)
        text, fixed, cited = repair_source_links(original, page_map, vault)
        text, line_fixed = repair_source_lines(text, vault, cited)
        fixed += line_fixed
        embeds = render_page_images(vault, cited, attachments)
        if embeds and "### Source page images" not in text:
            text = embed_figures(text, embeds)
            stats["images_embedded"] += len(embeds)
        text, linked = inject_wikilinks(text, titles, meta["title"])
        if text != original:
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            except OSError:
                continue
            stats["notes_touched"] += 1
        stats["source_links_fixed"] += fixed
        stats["wikilinks_added"] += linked
    stats["mocs_written"] = synthesize_mocs(vault)
    return stats


if __name__ == "__main__":  # manual run: python3 link_enrichment.py <vault>
    import sys
    print(json.dumps(enrich_vault(sys.argv[1]), indent=1))
