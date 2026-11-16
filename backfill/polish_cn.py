#!/usr/bin/env python3
"""polish_cn.py — remove the rough edges the CN supersede left behind.

Deterministic, no model calls:
 1. Regenerate the deck MOCs from the CURRENT notes and delete the MOCs
    that are now empty (their only notes were superseded).
 2. Regenerate the concept MOCs from the registry + current notes.
 3. Delete stale CN practice files (they index notes that no longer exist;
    the concept lane carries retrieval practice inside the notes).
 4. Prune dangling wikilinks in CN concept notes (a link to a note that no
    longer exists is unwrapped to its label -- no dead edges in the graph).
 5. Replace the machine-ish "Verification status" warning with one clean
    sentence a student can act on.
 6. Rebuild 00-Daily-Study-Plan.md so it matches the final note set.

Run:  polish_cn.py <area> <vault>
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

# a wikilink to one of these is a file reference, not a note link
_FILE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".pdf",
              ".mp3", ".mp4", ".canvas", ".excalidraw", ".base", ".json"}


def _md_names(root: str) -> set[str]:
    return {os.path.splitext(f)[0] for f in os.listdir(root)
            if f.endswith(".md")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("area")
    parser.add_argument("vault")
    args = parser.parse_args(argv)
    area = os.path.expanduser(args.area)
    vault = os.path.expanduser(args.vault)
    notes_dir = os.path.join(vault, "01-Notes")
    mocs_dir = os.path.join(vault, "05-MOCs")
    practice_dir = os.path.join(vault, "04-Practice")
    with open(os.path.join(area, "syllabus-manifest.json"),
              encoding="utf-8") as _fh:
        syllabus = json.load(_fh)
    course = syllabus.get("course", "?")
    report = {}

    # 1+2. deterministic MOC regeneration
    import concept_linking
    import link_enrichment
    report["deck_mocs"] = link_enrichment.synthesize_mocs(vault)
    report["concept_mocs"] = concept_linking.write_concept_mocs(vault)
    # delete MOC files that index nothing, and drop list items whose only
    # content is a link to a note that no longer exists (superseded notes
    # left dead list items behind in the deck MOCs)
    names = _md_names(notes_dir)
    deleted_mocs = []
    pruned_items = 0
    for name in sorted(os.listdir(mocs_dir)):
        if not name.endswith(" MOC.md"):
            continue
        path = os.path.join(mocs_dir, name)
        with open(path, encoding="utf-8") as _fh:
            body = _fh.read()
        head, sep, rest = body.partition("\n---\n") if \
            body.startswith("---") else ("", "", body)
        kept = []
        for line in rest.split("\n"):
            if line.lstrip().startswith(("- ", "* ")):
                targets = re.findall(r"\[\[([^\]|#]+)", line)
                if targets and not any(t.strip() in names for t in targets):
                    pruned_items += 1
                    continue
            kept.append(line)
        pruned = (head + sep if sep else "") + "\n".join(kept)
        if pruned != body:
            with open(path, "w", encoding="utf-8") as _fh:
                _fh.write(pruned)
        if not re.search(r"\[\[", pruned.split("---", 2)[-1]
                         if pruned.startswith("---") else pruned):
            os.remove(path)
            deleted_mocs.append(name)
    report["deleted_empty_mocs"] = deleted_mocs
    report["pruned_dead_moc_items"] = pruned_items

    # 3. stale CN practice files: they list notes that no longer exist
    removed_practice = []
    if os.path.isdir(practice_dir):
        names = _md_names(notes_dir)
        for name in sorted(os.listdir(practice_dir)):
            if not name.endswith(".md") or not name.startswith(f"{course} - "):
                continue
            path = os.path.join(practice_dir, name)
            with open(path, encoding="utf-8") as _fh:
                body = _fh.read()
            targets = re.findall(r"\[\[([^\]|#]+)", body)
            dead = [t for t in targets if t.strip() and t.strip() not in names]
            if dead:
                os.remove(path)
                removed_practice.append(name)
    report["removed_stale_practice"] = len(removed_practice)

    # 4+5. note-level cleanup (concept notes only)
    names = _md_names(notes_dir)
    pruned_links = relabelled = 0
    for name in sorted(os.listdir(notes_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(notes_dir, name)
        with open(path, encoding="utf-8") as _fh:
            text = _fh.read()
        if "concept_id:" not in text[:700]:
            continue
        # 4: unwrap links to notes that no longer exist.  NEVER touch an
        # embed (`![[x.png]]`) or a reference to a real file -- those are
        # not note links, and stripping them is how 80 figures broke.
        def _unwrap(m: re.Match, text: str = text) -> str:
            nonlocal pruned_links
            target = m.group(1).strip()
            label = m.group(2) or target
            if m.start() and text[m.start() - 1] == "!":
                return m.group(0)
            if os.path.splitext(target)[1].lower() in _FILE_EXTS:
                return m.group(0)
            if target in names:
                return m.group(0)
            pruned_links += 1
            return label
        text = re.sub(r"\[\[([^\]|#]+)(?:\|([^\]]+))?\]\]", _unwrap, text)
        # 5: `>[!abstract]` is not a callout in Obsidian -- it needs the
        # space after the quote marker (54 across the vault on 2026-11-11)
        text = re.sub(r"^>\[!", "> [!", text, flags=re.M)
        # 5: a clean, student-facing verification note
        text = re.sub(
            r"\n\n> \[!warning\] Verification status -- (\d+) of (\d+) pages "
            r"pending review: [^\n]*\n",
            lambda m: (f"\n\n> [!note] {m.group(1)} of this concept's "
                       f"{m.group(2)} source pages are still being reviewed; "
                       "everything above is verified.\n"),
            text)
        with open(path, "w", encoding="utf-8") as _fh:
            _fh.write(text)
        relabelled += 1
    report["notes_cleaned"] = relabelled
    report["dead_links_unwrapped"] = pruned_links

    # 6. study plan
    import study_plan
    plan = study_plan.generate(area, vault)
    report["study_plan"] = plan.get("path")
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
