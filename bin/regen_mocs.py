"""Regenerate every lecture MOC from the notes already in the vault.

Backfill-era lecture MOCs were written by the fast glm-flash model, whose
output often restated the prompt instead of narrating. MOCs are purely
additive link documents, so they can be rebuilt at any time without
touching the notes. Notes are regrouped from their `source` frontmatter,
which is exactly what the original build used. Run AFTER the backfill
completes, with a stronger text model wired into gemini_client.text_call.

Usage: SECONDBRAIN_VAULT=... PYTHONPATH=. .venv/bin/python bin/regen_mocs.py
"""
import datetime
import os
import sys

os.environ.setdefault("SECONDBRAIN_VAULT", os.path.expanduser("~/Documents/second-brain"))

import config  # noqa: E402
import moc  # noqa: E402
import vault  # noqa: E402
import yaml  # noqa: E402


def main() -> None:
    by_source: dict[str, list[tuple[str, str]]] = {}  # source -> [(course, title)]
    try:
        names = sorted(os.listdir(config.NOTES))
    except OSError as e:
        print(f"cannot list notes dir {config.NOTES}: {e}")
        sys.exit(1)
    for fn in names:
        if not fn.endswith(".md"):
            continue
        path = os.path.join(config.NOTES, fn)
        try:
            with open(path, encoding="utf-8") as f:
                head = f.read(4000)
        except OSError as e:
            print(f"  WARN: cannot read {path}: {e}")
            continue
        if not head.startswith("---"):
            continue
        end = head.find("\n---", 3)
        if end == -1:
            continue
        try:
            fm = yaml.safe_load(head[3:end]) or {}
        except yaml.YAMLError:
            continue
        # shared reader: exact labels only; ambiguous legacy scalars are
        # reported and skipped, never guessed into phantom MOC groupings
        try:
            labels = vault.read_source_labels(fm.get("source"), path=path)
        except vault.MetadataError as e:
            print(f"  WARN: ambiguous/unsupported source field, skipped: {e}")
            continue
        for src in labels:
            by_source.setdefault(src, []).append(
                (str(fm.get("course", "")), fn[:-3]))

    today = datetime.date.today().isoformat()
    rebuilt = 0
    for src, entries in sorted(by_source.items()):
        course = next((c for c, _ in entries if c), "")
        titles = [t for _, t in entries]
        path = moc.build_lecture_moc(src, course, titles, today)
        if path:
            rebuilt += 1
            print(f"rebuilt: {os.path.basename(path)} ({len(titles)} notes)")
    print(f"{rebuilt} lecture MOC(s) regenerated; course MOCs refresh on next ingest")
    sys.exit(0)


if __name__ == "__main__":
    main()
