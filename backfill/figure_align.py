"""Deterministic caption<->page alignment for curated figures (no LLM).

The curation call sees one-line summaries of adjacent slides, so it can
return a caption that describes page N while naming page N+1 (HOL caption on
the output-queuing slide, FIFO caption on the priority slide).  Each page's
own title/observations are already staged, so the caption is checked against
them: a figure moves to another page of the same concept only when that page
matches the caption clearly better, and never onto a page already used.
"""
import json
import os
import re
import sys

MIN_EACH = 2    # a moved figure gains >= 1 unique title token
STRONG = 3     # gain that lets a move stand alone (else: shift chain only)
WINDOW = 2     # the error is a slide-shift: only look +-2 pages (same deck)
_ALIAS = {"fifo": "fcfs"}


def _tokens(text: str) -> set[str]:
    words = (_ALIAS.get(w, w) for w in re.findall(r"[a-z0-9]+",
                                                  str(text).lower()))
    return {w[:4] for w in words
            if len(w) > 2 and w not in {"the", "and", "for", "with", "when",
                                         "how", "that", "this", "from"}}


def _initials(title: str) -> set[str]:
    words = re.findall(r"[A-Za-z]+", str(title))
    acr = "".join(w[0] for w in words if w.lower() not in {"and", "the", "of"})
    return {acr.lower()[:4]} if len(acr) >= 3 else set()


def score(caption: str, title: str, df: dict | None = None) -> float:
    """2 per caption token the slide TITLE shares (+2 for an acronym that
    spells the title).  Titles only: observations are too generic."""
    cap = _tokens(caption)
    acr = {a for a in re.findall(r"[a-z0-9]+", str(title).lower())}
    # a token weighs 2 when one slide title carries it, less as more do:
    # generic words ("control", "network") must not pull a figure away
    w = lambda t: 2.0 / (df or {}).get(t, 1)
    s = sum(w(t) for t in cap & _tokens(title))
    s += 2 * len({a for a in re.findall(r"\(([A-Za-z]{3,6})\)", str(title))
                  if a.lower()[:4] in cap})
    return s


def _near(a: str, b: str) -> bool:
    ma = re.match(r"(sha256:[0-9a-f]{64}):p(\d+)", a)
    mb = re.match(r"(sha256:[0-9a-f]{64}):p(\d+)", b)
    return bool(ma and mb and ma[1] == mb[1]
                and abs(int(ma[2]) - int(mb[2])) <= WINDOW)


def align(figures: list[dict], pages: dict[str, dict]) -> list[dict]:
    """`pages`: page_id -> {"title"} for the concept's pages.

    Finds the one-page-per-figure assignment with the best total caption/
    title score (a run of one-slide-shifted captions is undone as a unit)
    and uses it only if it gains >= MIN_TOTAL overall and every figure that
    moves gains >= MIN_EACH.  Otherwise the curation is left untouched.
    """
    out = [dict(f) for f in figures]
    if len(out) > 6 or not all(f.get("page_id") in pages for f in out):
        return out
    ids = list(pages)
    df: dict = {}
    for p in ids:
        for t in _tokens(pages[p]["title"]):
            df[t] = df.get(t, 0) + 1
    sc = [[score(str(f.get("caption") or ""), pages[p]["title"], df)
           for p in ids]
          for f in out]
    own = [ids.index(f["page_id"]) for f in out]
    best = (sum(sc[i][own[i]] for i in range(len(out))), 0, list(own))

    def walk(i, used, total, moves, pick):
        nonlocal best
        if i == len(out):
            cand = (total, -moves, list(pick))
            if cand[:2] > best[:2]:
                best = cand
            return
        for j in range(len(ids)):
            if j in used:
                continue
            if j != own[i] and (sc[i][j] - sc[i][own[i]] < MIN_EACH
                                or not _near(ids[j], ids[own[i]])):
                continue
            pick.append(j); used.add(j)
            walk(i + 1, used, total + sc[i][j], moves + (j != own[i]), pick)
            pick.pop(); used.discard(j)

    base_total = sum(sc[i][own[i]] for i in range(len(out)))
    best = (base_total, 0, list(own))
    walk(0, set(), 0, 0, [])
    pick = best[2]
    gain = [sc[i][pick[i]] - sc[i][own[i]] for i in range(len(out))]
    # a move on >= 2 title tokens stands alone; a 1-token move only when its
    # page was taken over by an accepted move (a shift chain, e.g. FIFO/
    # priority/RR each sitting one slide late)
    ok = {i for i in range(len(out)) if pick[i] != own[i] and gain[i] >= STRONG}
    grew = True
    while grew:
        grew = False
        taken = {pick[i] for i in ok}
        for i in range(len(out)):
            if i not in ok and pick[i] != own[i] and own[i] in taken:
                ok.add(i); grew = True
    final = [pick[i] if i in ok else own[i] for i in range(len(out))]
    if ok and len(set(final)) == len(final):
        for f, j in zip(out, final):
            f["page_id"] = ids[j]
    return out


def _page_info(rec: dict) -> dict:
    return {"title": str(rec.get("title") or "")}


def align_curation(area: str, cur: dict, records=None) -> dict:
    """Align every concept in a figure-curation dict in place; returns
    {concept: [(old_page, new_page)]} for what moved."""
    import direct_assess
    area = os.path.expanduser(area)
    syl = json.load(open(os.path.join(area, "syllabus-manifest.json"),
                         encoding="utf-8"))
    recs = {r["page_id"]: r for r in (records or
            direct_assess.project_page_records(area))}
    moved = {}
    for c in syl["concepts"]:
        cid = c["concept_id"]
        figs = (cur.get(cid) or {}).get("figures") or []
        pages = {p: _page_info(recs[p]) for p in c["assigned_slide_ids"]
                 if p in recs and recs[p].get("title")}
        new = align(figs, pages)
        ch = [(a["page_id"], b["page_id"]) for a, b in zip(figs, new)
              if a["page_id"] != b["page_id"]]
        if ch:
            cur[cid]["figures"] = new
            moved[cid] = ch
    return moved


def _ensure_render(inf, vault: str, page_id: str, decks: list[str]) -> str:
    """Attachment name for the page, rendering it (pymupdf, 140 dpi, as the
    curation step does) when it was never needed before."""
    name = inf._embed_name(vault, page_id, decks)
    if name:
        return name
    m = re.match(r"sha256:([0-9a-f]{64}):p(\d+)", page_id)
    owner = next((d for d in decks if m and inf._deck_sha(vault, d) == m[1]),
                 None)
    if not owner:
        return ""
    import pymupdf
    page = int(m[2])
    src = next(os.path.join(r, owner) for r, _d, fs in
               os.walk(os.path.join(vault, "02-Resources")) if owner in fs)
    name = f"{inf._deck_stem(owner)}-p{page:03d}.png"
    with pymupdf.open(src) as doc:
        if not 1 <= page <= len(doc):
            return ""
        doc[page - 1].get_pixmap(dpi=140).save(
            os.path.join(vault, "03-Attachments", name))
    return name


def main(argv=None) -> int:
    """python -m backfill.figure_align <area> <vault> [--apply]
    Realigns figure-curation.json and swaps the embeds in the vault notes."""
    import integrate_figures as inf
    args = [a for a in (argv or sys.argv[1:]) if not a.startswith("--")]
    apply = "--apply" in (argv or sys.argv[1:])
    area, vault = os.path.expanduser(args[0]), os.path.expanduser(args[1])
    path = os.path.join(area, "figure-curation.json")
    cur = json.load(open(path, encoding="utf-8"))
    before = json.loads(json.dumps(cur))
    moved = align_curation(area, cur)
    notes = os.path.join(vault, "01-Notes")
    swaps = 0
    for cid, changes in moved.items():
        note = next((os.path.join(notes, f) for f in os.listdir(notes)
                     if f.endswith(".md") and re.search(
                         rf"^concept_id:\s*{re.escape(cid)}\s*$",
                         open(os.path.join(notes, f), encoding="utf-8").read(),
                         re.M)), None)
        text = open(note, encoding="utf-8").read() if note else ""
        decks = inf._note_decks(text) if note else []
        pairs = []
        for old, new in changes:
            a = inf._embed_name(vault, old, decks)
            b = _ensure_render(inf, vault, new, decks) if apply else \
                inf._embed_name(vault, new, decks) or "(render)"
            print(f"{cid}: {old[-8:]} -> {new[-8:]}  {a} -> {b}")
            if a and b:
                pairs.append((a, b))
        # swap through placeholders so a chain (A->B, B->C) cannot collide
        for k, (a, b) in enumerate(pairs):
            text = text.replace(f"![[{a}]]", f"![[@@{k}@@]]")
        for k, (a, b) in enumerate(pairs):
            text = text.replace(f"![[@@{k}@@]]", f"![[{b}]]")
        if apply and note and pairs:
            open(note, "w", encoding="utf-8").write(text)
            swaps += len(pairs)
    if apply:
        json.dump(cur, open(path, "w", encoding="utf-8"), indent=1,
                  sort_keys=True)
    print(f"{'applied' if apply else 'dry-run'}: {len(moved)} concepts, "
          f"{swaps} embeds swapped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
