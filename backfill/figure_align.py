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
_ALIAS: dict[str, str] = {"fifo": "fcfs"}


def _tokens(text: str) -> set[str]:
    words = [str(_ALIAS.get(w, w)) for w in re.findall(r"[a-z0-9]+",
                                                    str(text).lower())]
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


def _df(pages: dict[str, dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for info in pages.values():
        for t in _tokens(info["title"]):
            out[t] = out.get(t, 0) + 1
    return out


def align(figures: list[dict], pages: dict[str, dict],
          df: dict[str, int] | None = None) -> list[dict]:
    """`pages`: page_id -> {"title"} for the pages a figure may move onto;
    `df`: token counts over every titled page of the concept (the weights
    must not change just because a page is not a move target).

    Finds the one-page-per-figure assignment with the best total caption/
    title score (a run of one-slide-shifted captions is undone as a unit)
    and uses it only if it gains >= MIN_TOTAL overall and every figure that
    moves gains >= MIN_EACH.  Otherwise the curation is left untouched.
    """
    out = [dict(f) for f in figures]
    if len(out) > 6 or not all(f.get("page_id") in pages for f in out):
        return out
    ids = list(pages)
    df = _df(pages) if df is None else df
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


def _has_figure(rec: dict) -> bool:
    """True when the page's observations describe a figure.

    A caption must not land on a text slide that merely repeats its words:
    the EML DGP caption matched "Distinction Between Data Generation and
    DGP" by title, while the chain itself is drawn on the page before it.
    """
    return any(isinstance(f, dict) and (f.get("axes") or f.get("curves_or_objects")
                                        or f.get("regions"))
               for f in (rec.get("figure_observations") or []))


def align_curation(area: str, cur: dict, records=None) -> dict:
    """Align every concept in a figure-curation dict in place; returns
    {concept: [(old_page, new_page)]} for what moved."""
    import direct_assess
    area = os.path.expanduser(area)
    syl = _load(os.path.join(area, "syllabus-manifest.json"))
    recs = {r["page_id"]: r for r in (records or
            direct_assess.project_page_records(area))}
    moved = {}
    for c in syl["concepts"]:
        cid = c["concept_id"]
        figs = (cur.get(cid) or {}).get("figures") or []
        titled = {p: _page_info(recs[p]) for p in c["assigned_slide_ids"]
                  if p in recs and recs[p].get("title")}
        pages = {p: info for p, info in titled.items() if _has_figure(recs[p])}
        new = align(figs, pages, _df(titled))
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
    if not m or not owner:
        return ""
    import pymupdf
    page = int(m[2])
    src = next((os.path.join(r, owner) for r, _d, fs in
                os.walk(os.path.join(vault, "02-Resources")) if owner in fs),
               "")
    if not src:
        return ""
    name = f"{inf._deck_stem(owner)}-p{page:03d}.png"
    dest = os.path.join(vault, "03-Attachments", name)
    try:
        doc = pymupdf.open(src)
        if doc is None:
            return ""
        try:
            if not 1 <= page <= len(doc):
                return ""
            doc[page - 1].get_pixmap(dpi=140).save(dest)
        finally:
            doc.close()
    except Exception:  # noqa: BLE001 -- a page that will not render costs
        # one figure, never the run
        return ""
    return name


def _manifest(area: str) -> dict:
    try:
        with open(os.path.join(area, "syllabus-manifest.json"),
                  encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def newer_sibling(area: str) -> str:
    """A newer area for the same course, when one exists.

    An old area's curation describes the figures as they were before a later
    run, so applying it moves finished notes back (the CN-20261127b queueing
    figures were undone exactly this way).
    """
    course = str(_manifest(area).get("course") or "")
    generated = str(_manifest(area).get("generated") or "")
    if not course or not generated:
        return ""
    parent = os.path.dirname(os.path.abspath(area))
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return ""
    newer, newest = "", ""
    for name in names:
        if not name.startswith(f"v2-concepts-{course}"):
            continue
        other = os.path.join(parent, name)
        if os.path.abspath(other) == os.path.abspath(area):
            continue
        made = str(_manifest(other).get("generated") or "")
        if made > generated and made > newest:
            newer, newest = other, made
    return newer


def _read(path: str) -> str:
    """The file's text, or '' when it cannot be read."""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def _load(path: str) -> dict:
    """Parse a JSON checkpoint; a missing or broken file is fatal."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot read {os.path.basename(path)}: {exc}") from exc


def _write_text(path: str, text: str) -> None:
    """Write a file; a failed write is fatal, not silent."""
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise RuntimeError(f"cannot write {os.path.basename(path)}: {exc}") from exc


def _write_json(path: str, payload) -> None:
    _write_text(path, json.dumps(payload, indent=1, sort_keys=True))


def _note_for(notes: str, cid: str) -> str:
    """The note whose frontmatter carries this concept_id ('' when none)."""
    try:
        names = sorted(os.listdir(notes))
    except OSError:
        return ""
    for name in names:
        if not name.endswith(".md"):
            continue
        path = os.path.join(notes, name)
        head = _read(path)
        if re.search(rf"^concept_id:\s*{re.escape(cid)}\s*$", head, re.M):
            return path
    return ""


def main(argv=None) -> int:
    """python -m backfill.figure_align <area> <vault> [--apply] [--force]

    Realigns figure-curation.json and swaps the embeds in the vault notes.
    A concept is applied whole or not at all: when one of its moves cannot be
    resolved in the note, its curation keeps the old pairing, so the note and
    the curation never disagree (a later integration run would otherwise add
    a second figure instead of replacing the first).
    """
    import integrate_figures as inf
    argv = list(argv if argv is not None else sys.argv[1:])
    args = [a for a in argv if not a.startswith("--")]
    apply = "--apply" in argv
    area, vault = os.path.expanduser(args[0]), os.path.expanduser(args[1])
    stale = newer_sibling(area)
    if apply and stale and "--force" not in argv:
        print(f"refusing --apply: {os.path.basename(stale)} is a newer "
              f"{_manifest(area).get('course')} area (generated "
              f"{_manifest(stale).get('generated')}); align that one, or "
              f"pass --force")
        return 2
    path = os.path.join(area, "figure-curation.json")
    cur = _load(path)
    before = json.loads(json.dumps(cur))
    moved = align_curation(area, cur)
    notes = os.path.join(vault, "01-Notes")
    swaps = 0
    applied: dict[str, list] = {}
    for cid, changes in moved.items():
        note = _note_for(notes, cid)
        if not note:
            print(f"{cid}: skipped, no note carries this concept_id")
            continue
        text = _read(note)
        decks = inf._note_decks(text)
        pairs = []
        for old, new in changes:
            a = inf._embed_name(vault, old, decks)
            if not a or f"![[{a}]]" not in text:
                pairs = []
                print(f"{cid}: skipped, the old embed is not in the note "
                      f"({old[-8:]})")
                break
            b = (_ensure_render(inf, vault, new, decks) if apply
                 else inf._embed_name(vault, new, decks) or "<render>")
            if not b:
                pairs = []
                print(f"{cid}: skipped, cannot render the new page "
                      f"({new[-8:]})")
                break
            print(f"{cid}: {old[-8:]} -> {new[-8:]}  {a} -> {b}")
            pairs.append((a, b))
        if len(pairs) != len(changes):
            continue  # keep this concept's curation with the note
        # swap through placeholders so a chain (A->B, B->C) cannot collide
        for k, (a, _b) in enumerate(pairs):
            text = text.replace(f"![[{a}]]", f"![[@@{k}@@]]")
        for k, (_a, b) in enumerate(pairs):
            text = text.replace(f"![[@@{k}@@]]", f"![[{b}]]")
        if apply:
            _write_text(note, text)
        swaps += len(pairs)
        applied[cid] = changes
    for cid in moved:
        if cid not in applied:
            cur[cid] = before[cid]
    if apply:
        _write_json(path, cur)
        caps = {cid: {f.get("page_id"): str(f.get("caption") or "")
                      for f in ((before.get(cid) or {}).get("figures") or [])}
                for cid in applied}
        receipt = {cid: [{"from": o, "to": n, "caption": caps[cid].get(o, "")}
                         for o, n in changes]
                   for cid, changes in applied.items()}
        _write_json(os.path.join(area, "figure-align.json"), receipt)
    print(f"{'applied' if apply else 'dry-run'}: {len(applied)} concepts, "
          f"{swaps} embeds, {len(moved) - len(applied)} skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
