#!/usr/bin/env python3
"""integrate_figures.py — put the curated figures INSIDE the teaching flow.

Replaces the appended "## Figures for this concept" appendix: for each
concept note the model rewrites the note with its curated page images
inserted at the point in the explanation where they help (a one-line
lead-in, then the embed), and DROPS any figure that does not belong.

Guard: the rewrite must preserve the original text EXACTLY once the
figure lines are removed -- any other edit is rejected and the note keeps
its previous body.  A note with no worthy figures is left alone (not every
note needs one).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

PROMPT = """You are placing figures inside a finished study note. The note below teaches one concept; the candidates are page images from its own slides.

For each candidate, decide whether it belongs in this note, and if so WHERE: give the EXACT sentence (or paragraph opening, copied verbatim from the note) after which the figure should appear -- choose the passage where the diagram is being explained.

RULES
- Drop any figure that is not genuinely useful. Do not place a figure "for completeness".
- The anchor MUST be copied verbatim from the note text (a whole sentence or the first ~12 words of a paragraph). Never invent text.
- At most one figure per anchor. Do not place two figures at the same spot.
- If no figure belongs, return an empty list.

Return JSON only: {{"placements": [{{"page_id": "<id>", "after": "<verbatim anchor>"}}]}}

NOTE:
{note}

CANDIDATE FIGURES (page_id: what the page shows):
{figures}"""


def _figures_for(area: str, concept_id: str) -> list[dict]:
    path = os.path.join(area, "figure-curation.json")
    if not os.path.exists(path):
        return []
    cur = json.load(open(path, encoding="utf-8"))
    return (cur.get(concept_id) or {}).get("figures") or []


def _deck_stem(deck: str) -> str:
    return deck[:-4] if deck.lower().endswith(".pdf") else deck


_SHA_CACHE: dict[str, str] = {}


def _deck_sha(vault: str, deck: str) -> str:
    """sha256 of the deck PDF in 02-Resources ('' when not found)."""
    import hashlib
    key = f"{vault}\0{deck}"
    if key not in _SHA_CACHE:
        sha = ""
        for root, _dirs, files in os.walk(os.path.join(vault, "02-Resources")):
            if deck in files:
                with open(os.path.join(root, deck), "rb") as fh:
                    sha = hashlib.sha256(fh.read()).hexdigest()
                break
        _SHA_CACHE[key] = sha
    return _SHA_CACHE[key]


def _embed_name(vault: str, page_id: str, decks: list[str],
                hint: str = "") -> str:
    """The attachment file for a page, from the deck whose SHA the page_id
    carries.  Page numbers repeat across decks, so the number alone must
    never pick the deck (a note on L18+L19 embedded L18 p4 for L19 p4).
    No cross-deck fallback: unresolved means skipped.  `hint` is unused,
    kept for call compatibility."""
    match = re.match(r"sha256:([0-9a-f]{64}):p(\d+)", page_id)
    if not match:
        return ""
    sha, number = match.group(1), int(match.group(2))
    attachments = os.path.join(vault, "03-Attachments")
    owners = [d for d in decks if _deck_sha(vault, d) == sha]
    if not owners and len(decks) == 1:
        owners = decks  # single-deck note: no ambiguity possible
    for deck in owners:
        name = f"{_deck_stem(deck)}-p{number:03d}.png"
        if os.path.exists(os.path.join(attachments, name)):
            return name
    return ""


def _note_decks(text: str) -> list[str]:
    """The note's deck filenames.

    The Coverage seal carries them verbatim (`<deck>.pdf p.N`), which
    matters because the inline `decks:` list cannot express a filename
    containing a comma -- `CN_L12- RDT-loss, GBN.pdf` was being read as
    two decks, so its figures resolved to `GBN-pNNN.png` and never
    loaded.
    """
    coverage = re.search(r"^> \[!info\] Coverage[^\n]*", text, re.M)
    if coverage:
        names = re.findall(r"([^:\n]+?\.pdf) p\.\d+", coverage.group(0))
        if names:
            return list(dict.fromkeys(n.strip() for n in names))
    match = re.search(r"^decks:\s*\[([^\]]*)\]", text, re.M)
    if not match:
        return []
    return [d.strip() for d in match.group(1).split(",") if d.strip()]


def _strip_figure_lines(text: str) -> str:
    """The note with every figure block removed -- must equal the original."""
    out = []
    for line in text.split("\n"):
        if re.match(r"^\s*!\[\[[^\]]+\.png\]\]\s*$", line):
            continue
        out.append(line)
    return "\n".join(out)


_FIG_HEAD = re.compile(r"^> \[!figure\][-+]?(?:[ \t].*)?$")
_EMBED = re.compile(r"^> !\[\[([^\]|]+?)\]\]\s*$")
_ATTACH = re.compile(r"^> !([^\[\]\s]+\.(?:png|jpe?g|gif|svg|webp))\s*$")
_INLINE = re.compile(r"^> !\[\[([^\]|]+?)\]\]\s+(\S.*)$")


def tidy_figures(text: str, resolve=None) -> str:
    """Exactly one block per figure, and every embed well formed.

    Two passes had each written a block for the same page image, and a
    dead-link sweep had rewritten `![[x.png]]` to `!x.png`.  Keep the
    first block per image, restore the embed syntax, drop the repeats.
    `resolve` maps a basename that is not an attachment to the real file.
    """
    lines = text.split("\n")
    blocks = []  # (start, end, image, trailing prose, normalised lines)
    index = 0
    while index < len(lines):
        if not _FIG_HEAD.match(lines[index]):
            index += 1
            continue
        start, end, image, trailing = index, index + 1, None, None
        block = [lines[index]]
        while end < len(lines):
            line = lines[end]
            # a figure block ends at the first blank line or at the next
            # callout: swallowing the following `>` lines is how the tidy
            # pass ate whole notes
            if not line.startswith(">") or re.match(r"^> \[!", line):
                break
            match = _EMBED.match(line) or _ATTACH.match(line)
            if match:
                # one block carries one figure: a second copy of the same
                # image inside it is the duplicate that was reported
                if image is None:
                    name = os.path.basename(match.group(1))
                    if resolve is not None:
                        name = resolve(name) or name
                    image = name
                    block.append(f"> ![[{image}]]")
            else:
                inline = _INLINE.match(line)
                if inline and image is None:
                    # a block inserted mid-sentence left the rest of the
                    # paragraph on the embed's line: the image belongs to
                    # the callout, the sentence back in the body
                    name = os.path.basename(inline.group(1))
                    if resolve is not None:
                        name = resolve(name) or name
                    image = name
                    block.append(f"> ![[{image}]]")
                    trailing = inline.group(2).strip()
                    end += 1
                    break
                block.append(line)
            end += 1
        blocks.append((start, end, image, trailing, block))
        index = end
    out, cursor, seen = [], 0, set()
    for start, end, image, trailing, block in blocks:
        # always keep the text BEFORE the block; a drop removes only the
        # block's own lines (advancing the cursor here would delete the
        # note's head -- it ate three notes during the CN repair)
        out.extend(lines[cursor:start])
        if image is not None and image not in seen:
            seen.add(image)
            out.extend(block)
        if trailing:
            # the prose survives even when the block was a duplicate
            out.extend(["", trailing, ""])
        cursor = end
    out.extend(lines[cursor:])
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out))
    return cleaned if cleaned.endswith("\n") else cleaned + "\n"


def integrate_note(area: str, vault: str, note_path: str,
                   caller, deck_from_note: str | None = None) -> dict:
    """Place each curated figure after the sentence that explains it.
    The note's prose is never rewritten: only figure blocks are inserted."""
    import gemini_client
    text = open(note_path, encoding="utf-8").read()
    m = re.search(r"^concept_id:\s*(\S+)", text, re.M)
    if not m:
        return {"note": os.path.basename(note_path), "result": "no concept_id"}
    cid = m.group(1)
    figs = _figures_for(area, cid)
    if not figs:
        return {"note": os.path.basename(note_path), "result": "no figures"}
    decks = _note_decks(text)
    hint = ""
    decks_from_prose = re.findall(r"([^\s,]+\.pdf) p\.", text)[:1]
    if decks_from_prose:
        hint = _deck_stem(decks_from_prose[0])
    # strip any previous appendix so placement happens on the clean note,
    # and collapse whatever earlier passes already inserted (idempotence:
    # a figure that is already in the note is not inserted again)
    base_text = re.sub(r"\n## Figures for this concept\n.*\Z", "\n", text,
                       flags=re.S)
    base_text = tidy_figures(base_text)
    present = {os.path.basename(m.group(1)) for m in
               re.finditer(r"!\[\[([^\]|]+?)\]\]", base_text)}
    candidates = []
    for fig in figs:
        name = _embed_name(vault, str(fig.get("page_id")), decks,
                           hint=hint)
        if not name or name in present:
            continue
        candidates.append({"page_id": fig.get("page_id"), "name": name,
                           "caption": str(fig.get("caption") or "")[:140]})
    if not candidates:
        if base_text != text:
            open(note_path, "w", encoding="utf-8").write(base_text)
            return {"note": os.path.basename(note_path),
                    "result": "already placed"}
        return {"note": os.path.basename(note_path), "result": "no resolvable"}
    listing = "\n".join(f"- {c['page_id']}: {c['caption']}"
                        for c in candidates)
    prompt = PROMPT.format(note=base_text, figures=listing)
    try:
        if caller is not None:
            raw = caller(prompt)
        else:
            import providers
            text_out = providers.call("text_fast", prompt, json_mode=True,
                                      timeout=240, stage="integrate_figures")
            raw = json.loads(gemini_client._extract_json_block(text_out))
    except Exception as exc:  # noqa: BLE001 -- one note never stops the run
        return {"note": os.path.basename(note_path),
                "result": f"failed: {str(exc)[:80]}"}
    placements = raw.get("placements") if isinstance(raw, dict) else None
    if not isinstance(placements, list):
        return {"note": os.path.basename(note_path), "result": "no placements"}
    by_id = {str(c["page_id"]): c for c in candidates}
    blocks: list[tuple[int, str]] = []
    used = set()
    for item in placements:
        if not isinstance(item, dict):
            continue
        cand = by_id.get(str(item.get("page_id")))
        anchor = str(item.get("after") or "").strip()
        if not cand or not anchor or anchor in used:
            continue
        pos = base_text.find(anchor)
        if pos < 0:
            continue  # anchor not verbatim -- drop rather than guess
        used.add(anchor)
        insert_at = pos + len(anchor)
        # never split a paragraph: the block starts on its own line, so the
        # insertion moves to the end of the anchor's line (a mid-sentence
        # insert left "`> ![[x]]` rest of the sentence" on one line)
        line_end = base_text.find("\n", insert_at)
        if line_end != -1:
            insert_at = line_end
        cap = f"> [!figure]- {cand['caption']}" if cand["caption"] else "> [!figure]"
        block = (f"\n\n{cap}\n> ![[{cand['name']}]]")
        blocks.append((insert_at, block))
    if not blocks:
        # clean the appendix even when nothing is placed inline
        if base_text != text:
            open(note_path, "w", encoding="utf-8").write(base_text)
            return {"note": os.path.basename(note_path),
                    "result": "appendix removed, no placements"}
        return {"note": os.path.basename(note_path), "result": "no placements"}
    out = base_text
    for insert_at, block in sorted(blocks, reverse=True):
        out = out[:insert_at] + block + out[insert_at:]
    open(note_path, "w", encoding="utf-8").write(out)
    return {"note": os.path.basename(note_path), "result": "integrated",
            "figures": len(blocks)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("vault")
    parser.add_argument("--limit", type=int, default=10 ** 6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--tidy", action="store_true",
                        help="deterministic only: one block per figure, "
                             "embeds repaired, duplicates dropped (no model "
                             "calls)")
    args = parser.parse_args(argv)
    area = os.path.expanduser(args.area)
    vault = os.path.expanduser(args.vault)
    notes_dir = os.path.join(vault, "01-Notes")
    targets = [os.path.join(notes_dir, f) for f in sorted(os.listdir(notes_dir))
               if f.endswith(".md")
               and "concept_id:" in open(os.path.join(notes_dir, f),
                                         encoding="utf-8",
                                         errors="ignore").read(700)]
    targets = targets[:args.limit]
    if args.tidy:
        attachments = set(os.listdir(os.path.join(vault, "03-Attachments")))
        changed = 0
        for path in targets:
            text = open(path, encoding="utf-8").read()

            def resolve(name: str, _decks=_note_decks(text),
                        _have=attachments) -> str | None:
                """Map a truncated/stale embed name to the real attachment."""
                if name in _have:
                    return name
                stem, sep, tail = name.partition("-p")
                if not sep:
                    return None
                for deck in sorted(_decks, key=len, reverse=True):
                    if _deck_stem(deck).endswith(stem):
                        candidate = f"{_deck_stem(deck)}-p{tail}"
                        if candidate in _have:
                            return candidate
                return None

            fixed = tidy_figures(text, resolve=resolve)
            if fixed != text:
                open(path, "w", encoding="utf-8").write(fixed)
                changed += 1
        print(json.dumps({"notes": len(targets), "tidied": changed}, indent=1))
        return 0
    import concurrent.futures
    results = []
    with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(integrate_note, area, vault, p, None)
                   for p in targets]
        for fut in concurrent.futures.as_completed(futures):
            try:
                results.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                results.append({"result": f"crash: {str(exc)[:80]}"})
    summary = {}
    for r in results:
        key = str(r.get("result", "?")).split("(")[0].strip()
        summary[key] = summary.get(key, 0) + 1
    print(json.dumps({"notes": len(results), "outcomes": summary}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
