#!/usr/bin/env python3
"""concept_linking.py — model-judged concept links for the V2 vault.

Replaces the retired string-matcher (link_enrichment.inject_wikilinks):
every note-to-note link is decided by gemini-4-hydrogen with a written
reason and must survive an independent audit judgment before it is
injected.  No similarity heuristics anywhere: candidate sets are built
by exact-joining notes over concepts the model itself declared and a
model-canonicalized vocabulary.

Stages (each resumable; zero model calls for unchanged work):
  1 map     — per note: 3-6 declared concepts (+gloss) and analogy keys
  2 canon   — batched model merge of concept names into one vocabulary
  3 join    — mechanical: candidates = notes sharing a canonical key
  4 judge   — per note: accept/reject candidates, anchors + reasons
  5 audit   — independent batched judge of every accepted link
  6 inject  — validated anchors wrapped inline; Related-notes footer
  v3        — whole-vault synthesis: one call per course + one cross-
              course call, then the same deterministic validation and
              injection (no candidates heuristics, no V2 zombies)

Registry lives WITH the vault, in <vault>/linking/:
  concepts.json      note -> declared keys (+canonical forms)
  canon.json         concept name -> canonical name
  link-decisions.json note -> {candidates_hash, links[...audit]}
  runs.jsonl         per-run manifest (calls/ok/fail per stage)

Derived artifacts (deterministic, free): 05-MOCs/Concept - *.md pages,
the Concept Index hub, and capped model-authored bridge notes for
concepts taught by several courses.

The model lane is author_prose_notes._call: pinned gemini-4-hydrogen
through the accepted provider chain (free AI Studio keys, rotated on
429/503; there is no paid lane), so no provider rules are bypassed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from typing import Any

VAULT = os.environ.get("SECONDBRAIN_VAULT",
                       os.path.expanduser("~/Documents/second-brain-v2"))
REGISTRY_DIR = "linking"

MAX_CANDIDATES = 30        # cap per judgment call
MAX_INLINE = 5             # inline links per note
MAX_FOOTER = 2             # footer links per note
BRIDGE_CAP = 20            # bridge notes vault-wide
CANON_BATCH = 150          # names per canon call
AUDIT_BATCH = 10           # links per audit call
BODY_LIMIT = 6000          # chars of note body sent to the model

_FRONTMATTER = re.compile(r"\A---\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_CODE = re.compile(r"(```.*?```|`[^`]+`|\$\$.*?\$\$|\$[^$\n]+\$)", re.S)
_EXISTING_LINK = re.compile(r"\[\[[^\]]+\]\]|\[[^\]]*\]\([^)]*\)")
_HEADING = re.compile(r"^#{1,6} .*$", re.M)
_WIKILINK = re.compile(r"(!?)\[\[([^\]|#]+)(?:\|([^\]]*))?\]\]")
_ABSTRACT = re.compile(r"^>\s*\[!abstract\][ \t]*(.*)$", re.I | re.M)
_INFO_CALLOUT = re.compile(r"^>\s*\[!info\][^\n]*$", re.I | re.M)
_QUESTION_HEADING = re.compile(r"^#{1,6}\s*central question\b[^\n]*$",
                               re.I | re.M)
_ANY_HEADING = re.compile(r"^#{1,6}\s", re.M)
_H2 = re.compile(r"^##\s+(.+?)\s*$", re.M)


# --------------------------------------------------------------------------
# registry + vault plumbing
# --------------------------------------------------------------------------

def _reg_path(vault: str, name: str) -> str:
    return os.path.join(vault, REGISTRY_DIR, name)


def _load_json(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _dump_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, sort_keys=True, ensure_ascii=False)
    os.replace(tmp, path)


def _manifest(vault: str, stage: str, stats: dict[str, Any]) -> None:
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "stage": stage}
    entry.update(stats)
    path = _reg_path(vault, "runs.jsonl")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as h:
        h.write(json.dumps(entry, ensure_ascii=False) + "\n")


def note_files(vault: str) -> list[str]:
    notes = os.path.join(vault, "01-Notes")
    try:
        return sorted(f for f in os.listdir(notes) if f.endswith(".md"))
    except OSError:
        return []


def _collapse(text: str, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _callout_lines(body: str, marker: re.Match[str]) -> list[str]:
    """The marker line plus the contiguous `> ...` lines that follow it."""
    lines = body[marker.start():].splitlines()
    block = [lines[0]] if lines else []
    for line in lines[1:]:
        if line.strip().startswith(">"):
            block.append(line)
        else:
            break
    return block


def _abstract_body(body: str) -> str:
    """Text of the first `> [!abstract]` callout (V3 note summary)."""
    marker = _ABSTRACT.search(body)
    if marker is None:
        return ""
    parts = [marker.group(1)]
    for line in _callout_lines(body, marker)[1:]:
        parts.append(line.strip().lstrip(">").strip())
    return _collapse(" ".join(parts), 350)


def _section_text(body: str, marker: re.Match[str]) -> str:
    """Body between a heading match and the next heading of same-or-higher
    level."""
    head = marker.group(0)
    level = len(head) - len(head.lstrip("#"))
    rest = body[marker.end():]
    end = len(rest)
    for nxt in _ANY_HEADING.finditer(rest):
        if len(nxt.group(0).strip()) <= level:
            end = nxt.start()
            break
    return rest[:end]


def _first_paragraph(body: str) -> str:
    """First substantive non-callout prose paragraph (fallback summary)."""
    paragraphs: list[str] = []
    current: list[str] = []
    fenced = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            fenced = not fenced
            current = []
            continue
        if fenced:
            continue
        if not stripped:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        if (stripped.startswith(("#", ">", "|", "!", "-", "*", "+"))
                or re.match(r"^\d+[.)]\s", stripped)):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        current.append(stripped)
    if current:
        paragraphs.append(" ".join(current))
    for para in paragraphs:
        if len(para) >= 60:
            return _collapse(para, 350)
    return _collapse(paragraphs[0], 350) if paragraphs else ""


def _empty_info(fname: str) -> dict[str, Any]:
    base = fname[:-3] if fname.endswith(".md") else fname
    return {"basename": base, "title": base, "course": "", "question": "",
            "summary": "", "headings": [], "body": ""}


def note_info(vault: str, fname: str) -> dict[str, Any]:
    """title / course / summary (central question) / headings / body.

    Works for both V2 notes (`## Central question`) and V3 concept notes
    (`> [!abstract]`).  A vanished note yields an empty record instead of
    raising: every caller already treats a missing note as stale.
    """
    path = os.path.join(vault, "01-Notes", fname)
    if not os.path.exists(path):
        return _empty_info(fname)
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    fm = _FRONTMATTER.match(text)
    head = fm.group(0) if fm else ""
    body = text[fm.end():] if fm else text
    title = re.search(r'^title:\s*"?(.+?)"?\s*$', head, re.M)
    course = re.search(r"^course:\s*\"?([^\"\n]+)\"?\s*$", head, re.M)
    question = (_abstract_body(body)
                or _central_question(body)
                or _first_paragraph(body))
    headings = [_collapse(h, 80) for h in _H2.findall(body) if h.strip()]
    return {"basename": fname[:-3],
            "title": title.group(1).strip() if title else fname[:-3],
            "course": course.group(1).strip() if course else "",
            "question": question, "summary": question,
            "headings": headings, "body": body}


def _central_question(body: str) -> str:
    marker = _QUESTION_HEADING.search(body)
    if marker is None:
        return ""
    return _collapse(_section_text(body, marker), 350)


def title_map(vault: str) -> dict[str, str]:
    out = {}
    for fname in note_files(vault):
        info = note_info(vault, fname)
        out[info["title"]] = info["basename"]
        out[info["basename"]] = info["basename"]
    return out


def prune_registry(vault: str) -> dict[str, int]:
    """Drop registry entries whose note no longer exists on disk.

    V2 leftovers (superseded per-slide notes) kept joining against live
    notes and poisoned every candidate/dedupe pass.  canon keys with no
    surviving note referencing them are dropped too.
    """
    live = {f[:-3] for f in note_files(vault)}
    concepts = _load_json(_reg_path(vault, "concepts.json"), {})
    decisions = _load_json(_reg_path(vault, "link-decisions.json"), {})
    canon = _load_json(_reg_path(vault, "canon.json"), {})
    pruned_concepts = [b for b in concepts if b not in live]
    for base in pruned_concepts:
        concepts.pop(base, None)
    pruned_decisions = [b for b in decisions if b not in live]
    for base in pruned_decisions:
        decisions.pop(base, None)
    referenced = {str(key.get("name"))
                  for entry in concepts.values()
                  for key in _keys_of(entry) if key.get("name")}
    pruned_canon = [name for name in canon if name not in referenced]
    for name in pruned_canon:
        canon.pop(name, None)
    if pruned_concepts:
        _dump_json(_reg_path(vault, "concepts.json"), concepts)
    if pruned_decisions:
        _dump_json(_reg_path(vault, "link-decisions.json"), decisions)
    if pruned_canon:
        _dump_json(_reg_path(vault, "canon.json"), canon)
    stats = {"pruned_concepts": len(pruned_concepts),
             "pruned_decisions": len(pruned_decisions),
             "pruned_canon": len(pruned_canon)}
    _manifest(vault, "prune", stats)
    return stats


# --------------------------------------------------------------------------
# model lane (pinned 3.8-flash through the accepted provider chain)
# --------------------------------------------------------------------------

def _model_json(prompt: str, tries: int = 6, sleep: int = 40) -> Any:
    import author_prose_notes as apn
    import gemini_client
    last = "no attempt"
    for _ in range(tries):
        try:
            raw = apn._call(prompt)
            block = gemini_client._extract_json_block(raw or "")
            if block:
                try:
                    return json.loads(block)
                except ValueError:
                    last = "invalid json block"
                    continue
            last = "unparseable response"
        except Exception as exc:  # noqa: BLE001 -- retried, then raised
            last = str(exc)[:140]
        time.sleep(sleep)
    raise RuntimeError(f"model json failed ({last})")


# --------------------------------------------------------------------------
# stage 1 — concept map
# --------------------------------------------------------------------------

_MAP_PROMPT = """You are cataloguing a study note for a concept-index system.

NOTE TITLE: {title}
COURSE: {course}
NOTE BODY:
{body}

List the 3-6 DISTINCT concepts this note actually TEACHES (not words it
merely mentions). A concept is a named idea a student must understand.
Use short canonical noun phrases, lowercase, no course prefixes, no
proper deck names (e.g. "motor unit recruitment", "map-reduce shuffle",
"reliability via acknowledgements"). One gloss line each, max 20 words.
Also list 0-3 ANALOGY KEYS: general ideas from OTHER domains whose
mechanism resembles this note's (e.g. "greedy prioritisation", "funnel",
"hysteresis"), or [] if none.

Answer with JSON only, exactly:
{{"concepts": [{{"name": "...", "gloss": "..."}}],
 "analogies": ["..."]}}"""


def _keys_of(entry: dict[str, Any]) -> list[dict[str, str]]:
    return (entry or {}).get("keys") or []


def stage1_map(vault: str, only: list[str] | None = None,
               limit: int = 10**9) -> dict[str, Any]:
    concepts = _load_json(_reg_path(vault, "concepts.json"), {})
    pending = [f for f in note_files(vault)
               if f[:-3] not in concepts
               and (only is None or f[:-3] in only)]
    calls = ok = 0
    for fname in pending[:limit]:
        info = note_info(vault, fname)
        try:
            data = _model_json(_MAP_PROMPT.format(
                title=info["title"], course=info["course"],
                body=info["body"][:BODY_LIMIT]))
            if isinstance(data, list):  # tolerate a bare concepts array
                data = {"concepts": data}
        except RuntimeError as exc:
            print(f"map_failed {fname}: {exc}", flush=True)
            continue
        calls += 1
        keys = []
        for c in (data.get("concepts") or [])[:6]:
            name = str(c.get("name", "")).strip().lower()[:60]
            gloss = str(c.get("gloss", "")).strip()[:160]
            if 2 <= len(name):
                keys.append({"name": name, "gloss": gloss, "kind": "concept"})
        for a in (data.get("analogies") or [])[:3]:
            name = str(a).strip().lower()[:60]
            if name:
                keys.append({"name": name, "gloss": "", "kind": "analogy"})
        if not keys:
            continue  # leave absent: retried next run
        concepts[info["basename"]] = {"title": info["title"],
                                      "course": info["course"], "keys": keys}
        ok += 1
        _dump_json(_reg_path(vault, "concepts.json"), concepts)
    stats = {"calls": calls, "mapped": ok, "pending": len(pending) - ok}
    _manifest(vault, "map", stats)
    return stats


# --------------------------------------------------------------------------
# stage 2 — vocabulary canon
# --------------------------------------------------------------------------

_CANON_PROMPT = """You are normalising a concept vocabulary harvested from
study notes. Merge names that denote the SAME underlying idea under one
canonical name (the shortest clear noun phrase). Do NOT merge distinct
ideas, and do NOT merge a generic word with a specific concept. Names
you do not mention stay unchanged.

LIST (name :: gloss):
{list}

Answer with JSON only, exactly:
[{{"merge": ["name a", "name b"], "canonical": "..."}},
 ...one object per merge group...]"""


def stage2_canon(vault: str) -> dict[str, Any]:
    concepts = _load_json(_reg_path(vault, "concepts.json"), {})
    canon = _load_json(_reg_path(vault, "canon.json"), {})
    gloss: dict[str, str] = {}
    for entry in concepts.values():
        for key in _keys_of(entry):
            gloss.setdefault(key["name"], key["gloss"])
    fresh = sorted(n for n in gloss if n not in canon)
    calls = ok = 0
    for start in range(0, len(fresh), CANON_BATCH):
        batch = fresh[start:start + CANON_BATCH]
        listing = "\n".join(f"- {n} :: {gloss[n]}" for n in batch)
        try:
            merges = _model_json(_CANON_PROMPT.format(list=listing))
        except RuntimeError as exc:
            print(f"canon_failed batch@{start}: {exc}", flush=True)
            continue
        calls += 1
        known = set(batch)
        for group in merges if isinstance(merges, list) else []:
            members = [str(m) for m in (group.get("merge") or [])
                       if str(m) in known]
            canonical = str(group.get("canonical", "")).strip().lower()[:60]
            if len(members) >= 2 and canonical and canonical in known | set(members):
                for m in members:
                    canon[m] = canonical
        for n in batch:
            canon.setdefault(n, n)
        ok += 1
        _dump_json(_reg_path(vault, "canon.json"), canon)
    stats = {"calls": calls, "batches_ok": ok, "names": len(fresh)}
    _manifest(vault, "canon", stats)
    return stats


def canonical_keys(vault: str) -> dict[str, set[str]]:
    concepts = _load_json(_reg_path(vault, "concepts.json"), {})
    canon = _load_json(_reg_path(vault, "canon.json"), {})
    live = {f[:-3] for f in note_files(vault)}
    out: dict[str, set[str]] = {}
    for base, entry in concepts.items():
        # A registry entry outlives its note (concept notes supersede the
        # per-slide ones).  Joining on those entries offered the judge
        # 10,561 candidates that no longer exist and crashed it on the
        # first one -- only notes on disk can be candidates.
        if base not in live:
            continue
        keys = {canon.get(k["name"], k["name"]) for k in _keys_of(entry)}
        out[base] = keys
    return out


# --------------------------------------------------------------------------
# stage 3 — mechanical join (no judgment, no calls)
# --------------------------------------------------------------------------

def candidates_for(vault: str) -> dict[str, list[str]]:
    ckeys = canonical_keys(vault)
    by_key: dict[str, list[str]] = {}
    for base, keys in ckeys.items():
        for key in keys:
            by_key.setdefault(key, []).append(base)
    out: dict[str, list[str]] = {}
    for base, keys in sorted(ckeys.items()):
        score: dict[str, int] = {}
        for key in keys:
            for other in by_key[key]:
                if other != base:
                    score[other] = score.get(other, 0) + 1
        ranked = sorted(score, key=lambda b: (-score[b], b))[:MAX_CANDIDATES]
        out[base] = ranked
    return out


def _hash_candidates(cands: list[str]) -> str:
    return hashlib.sha256("\n".join(cands).encode()).hexdigest()[:16]


# --------------------------------------------------------------------------
# stage 4 — link judgment
# --------------------------------------------------------------------------

_JUDGE_PROMPT = """You curate links in a study vault. Below is NOTE A
(finished) and CANDIDATE notes that share declared concepts with it.

Add a link ONLY when following it would genuinely help someone studying
NOTE A understand its concept better: a deeper mechanism, a
prerequisite, a contrasting case, or the same idea in another course's
framing. Do NOT link notes that merely share vocabulary or topic area.
When in doubt, do not link.

- "anchor" must be an EXACT substring copied from NOTE A's body, 3-8
  words, at the point where the connection belongs.
- "placement": "inline" for a concept mention, "footer" for a broader
  connection (reason shown in a Related-notes list).
- "same_concept": true only when the candidate teaches the SAME core
  idea as NOTE A (possibly another course's framing).
- Target must be the candidate's exact title.

Max {max_inline} inline and {max_footer} footer links.

NOTE A — "{title}" ({course})
{body}

CANDIDATES (title | course | central question | shared concepts):
{candidates}

Answer with JSON only, exactly:
{{"links": [{{"target": "...", "anchor": "...", "reason": "...",
 "same_concept": false, "placement": "inline"}}]}}"""


def stage4_judge(vault: str, only: list[str] | None = None,
                 limit: int = 10**9) -> dict[str, Any]:
    concepts = _load_json(_reg_path(vault, "concepts.json"), {})
    cands = candidates_for(vault)
    decisions = _load_json(_reg_path(vault, "link-decisions.json"), {})
    titles = title_map(vault)
    ckeys = canonical_keys(vault)
    pending = []
    for base in sorted(cands):
        if only is not None and base not in only:
            continue
        want_hash = _hash_candidates(cands[base])
        have = decisions.get(base)
        if not have or have.get("candidates_hash") != want_hash:
            pending.append(base)
    calls = ok = 0
    for base in pending[:limit]:
        info = note_info(vault, base + ".md")
        # the central question lives in the note files, not concepts.json
        clines = []
        for other in cands[base]:
            oc = concepts.get(other, {})
            oinfo = note_info(vault, other + ".md")
            shared = sorted(ckeys.get(base, set()) & ckeys.get(other, set()))
            clines.append(f"- {oinfo['title']} | {oinfo['course']} | "
                          f"{oinfo['question'][:120]} | {'; '.join(shared[:4])}")
        try:
            data = _model_json(_JUDGE_PROMPT.format(
                title=info["title"], course=info["course"],
                body=info["body"][:BODY_LIMIT],
                candidates="\n".join(clines),
                max_inline=MAX_INLINE, max_footer=MAX_FOOTER))
        except RuntimeError as exc:
            print(f"judge_failed {base}: {exc}", flush=True)
            continue
        calls += 1
        seen: set[str] = set()
        inline = footer = 0
        links = []
        for link in (data.get("links") or []):
            target = titles.get(str(link.get("target", "")).strip())
            if not target or target == base or target in seen:
                continue
            placement = "footer" if str(link.get("placement")) == "footer" \
                else "inline"
            if placement == "inline":
                if inline >= MAX_INLINE:
                    placement = "footer"
            if placement == "footer" and footer >= MAX_FOOTER:
                continue
            anchor = " ".join(str(link.get("anchor", "")).split())
            if placement == "inline" and not 8 <= len(anchor) <= 90:
                placement = "footer"
            reason = " ".join(str(link.get("reason", "")).split())[:220]
            if not reason:
                continue
            links.append({"target": target, "anchor": anchor,
                          "reason": reason,
                          "same_concept": bool(link.get("same_concept")),
                          "placement": placement, "audit": None})
            seen.add(target)
            inline += placement == "inline"
            footer += placement == "footer"
        decisions[base] = {"candidates_hash": _hash_candidates(cands[base]),
                           "links": links, "applied": False}
        ok += 1
        _dump_json(_reg_path(vault, "link-decisions.json"), decisions)
    stats = {"calls": calls, "judged": ok, "pending": len(pending) - ok}
    _manifest(vault, "judge", stats)
    return stats


def _find_anchor(body: str, anchor: str) -> int:
    hit = _find_anchor_hit(body, anchor)
    return hit[0] if hit else -1


# --------------------------------------------------------------------------
# stage 5 — independent audit
# --------------------------------------------------------------------------

_AUDIT_PROMPT = """You are an independent reviewer of proposed study-vault
links. For EACH item: would following the link help, confuse, or do
nothing for a student who just read the source note? Judge only from the
information given; be strict about vague or topical-only connections.

ITEMS:
{items}

Answer with JSON only, a list with one object per item, in order:
[{{"i": 0, "verdict": "help"|"confuse"|"neutral", "why": "..."}}]"""


def stage5_audit(vault: str, limit: int = 10**9) -> dict[str, Any]:
    decisions = _load_json(_reg_path(vault, "link-decisions.json"), {})
    items: list[tuple[str, int, dict[str, Any]]] = []
    for base in sorted(decisions):
        for idx, link in enumerate(decisions[base]["links"]):
            if link.get("audit") is None:
                items.append((base, idx, link))
    calls = ok = 0
    kept = 0
    for start in range(0, min(len(items), limit * AUDIT_BATCH), AUDIT_BATCH):
        batch = items[start:start + AUDIT_BATCH]
        lines = []
        for i, (base, idx, link) in enumerate(batch):
            src = note_info(vault, base + ".md")
            tgt = note_info(vault, link["target"] + ".md")
            lines.append(f"[{i}] SOURCE: {src['title']} ({src['course']}) "
                         f"— {src['question'][:100]}\n"
                         f"    TARGET: {tgt['title']} ({tgt['course']}) "
                         f"— {tgt['question'][:100]}\n"
                         f"    REASON: {link['reason']}")
        try:
            verdicts = _model_json(
                _AUDIT_PROMPT.format(items="\n".join(lines)))
        except RuntimeError as exc:
            print(f"audit_failed batch@{start}: {exc}", flush=True)
            continue
        calls += 1
        vmap = {int(v.get("i", -1)): v for v in verdicts} \
            if isinstance(verdicts, list) else {}
        for i, (base, idx, link) in enumerate(batch):
            v = vmap.get(i, {})
            link["audit"] = {"verdict": str(v.get("verdict", "neutral")),
                             "why": str(v.get("why", ""))[:160]}
            if link["audit"]["verdict"] == "help":
                kept += 1
        ok += 1
        _dump_json(_reg_path(vault, "link-decisions.json"), decisions)
    stats = {"calls": calls, "batches_ok": ok, "audited": len(items),
             "kept_help": kept}
    _manifest(vault, "audit", stats)
    return stats


# --------------------------------------------------------------------------
# stage 6 — validated injection (idempotent)
# --------------------------------------------------------------------------

def _masked(body: str) -> list[tuple[int, int]]:
    masks = []
    for pat in (_CODE, _EXISTING_LINK, _HEADING):
        for m in pat.finditer(body):
            masks.append((m.start(), m.end()))
    # `> [!info] Connections` blocks are authored prerequisite links; an
    # anchor may never be wrapped inside one.
    for m in _INFO_CALLOUT.finditer(body):
        block = _callout_lines(body, m)
        masks.append((m.start(), m.start() + len("\n".join(block))))
    return masks


def _find_anchor_hit(body: str, anchor: str):
    """First unmasked, unlinked occurrence of the exact anchor, or -1."""
    masks = _masked(body)
    finder = re.compile(re.escape(anchor), re.I)
    start = 0
    while True:
        hit = finder.search(body, start)
        if hit is None:
            return None
        pos = hit.start()
        end = hit.end()
        if any(a <= pos < b or a < end <= b for a, b in masks):
            start = end
            continue
        last_head = None
        for m in re.finditer(r"^##\s+(.+)$", body[:pos], re.M):
            last_head = m.group(1).strip().lower()
        if last_head and last_head.startswith(
                ("sources", "related notes", "where each source")):
            start = end
            continue
        return (pos, end)


def _linked_targets(body: str, basenames: set[str]) -> set[str]:
    out = set()
    for m in _WIKILINK.finditer(body):
        if m.group(1) != "!" and m.group(2).strip() in basenames:
            out.add(m.group(2).strip())
    return out


def _related_section(body: str) -> re.Match[str] | None:
    return re.search(r"^##\s+Related notes\s*$", body, re.M | re.I)


def _link_target(line: str) -> str:
    m = _WIKILINK.search(line)
    return m.group(2).strip() if m else ""


def _place_related(body: str, lines: list[str]) -> str:
    """Insert Related-notes bullets before `## Sources`; never duplicate a
    `[[target]]` bullet already present in the section."""
    existing = _related_section(body)
    if existing is not None:
        rest_start = existing.end()
        rest = body[rest_start:]
        nxt = re.search(r"^##\s+", rest, re.M)
        end = rest_start + (nxt.start() if nxt else len(rest))
        section = body[rest_start:end]
        keep = []
        for line in lines:
            target = _link_target(line)
            if target and re.search(r"\[\[" + re.escape(target)
                                    + r"(?:\||\]\])", section):
                continue
            keep.append(line)
        if not keep:
            return body
        new_section = (section.rstrip("\n") + "\n" + "\n".join(keep) + "\n")
        tail = body[end:]
        return body[:rest_start] + new_section + ("\n" + tail if tail else "")
    block = "## Related notes\n" + "\n".join(lines) + "\n"
    sources = re.search(r"^##\s+Sources\s*$", body, re.M | re.I)
    if sources is not None:
        before = body[:sources.start()].rstrip()
        after = body[sources.start():]
        return before + "\n\n" + block + "\n" + after
    return body.rstrip() + "\n\n" + block


def stage6_inject(vault: str, only: list[str] | None = None) -> dict[str, Any]:
    decisions = _load_json(_reg_path(vault, "link-decisions.json"), {})
    cands = candidates_for(vault)
    basenames = {f[:-3] for f in note_files(vault)}
    injected = footer_added = skipped_stale = 0
    for base in sorted(decisions):
        if only is not None and base not in only:
            continue
        decision = decisions[base]
        if decision.get("candidates_hash") != _hash_candidates(cands.get(base, [])):
            skipped_stale += 1
            continue
        good = [l for l in decision["links"]
                if (l.get("audit") or {}).get("verdict") == "help"]
        path = os.path.join(vault, "01-Notes", base + ".md")
        if not os.path.exists(path):
            # the note was superseded (a concept note replaced the
            # per-slide ones); its decisions are simply obsolete
            skipped_stale += 1
            continue
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        fm = _FRONTMATTER.match(text)
        body = text[fm.end():] if fm else text
        linked = _linked_targets(body, basenames)
        inline_edits: list[tuple[int, int, str]] = []
        footer_lines = []
        for link in good:
            if link["target"] in linked or link["target"] == base:
                continue
            if link["placement"] == "inline":
                hit = _find_anchor_hit(body, link["anchor"])
                if hit is None:
                    link["placement"] = "footer"
                else:
                    pos, end = hit
                    matched = body[pos:end]
                    inline_edits.append(
                        (pos, end,
                         f"[[{link['target']}|{matched}]]"))
                    linked.add(link["target"])
                    injected += 1
            if link["placement"] == "footer":
                footer_lines.append(
                    f"- [[{link['target']}]] — {link['reason']}")
                linked.add(link["target"])
                footer_added += 1
        if not inline_edits and not footer_lines:
            decision["applied"] = True
            _dump_json(_reg_path(vault, "link-decisions.json"), decisions)
            continue
        out, last = [], 0
        for start, end, repl in sorted(inline_edits):
            out.append(body[last:start]); out.append(repl); last = end
        out.append(body[last:])
        body = "".join(out)
        if footer_lines:
            body = _place_related(body, footer_lines)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write((fm.group(0) if fm else "") + body)
        decision["applied"] = True
        _dump_json(_reg_path(vault, "link-decisions.json"), decisions)
    stats = {"inline": injected, "footer": footer_added,
             "skipped_stale": skipped_stale}
    _manifest(vault, "inject", stats)
    return stats


# --------------------------------------------------------------------------
# bridge notes (cross-course same-concept, model-authored, capped)
# --------------------------------------------------------------------------

_BRIDGE_PROMPT = """You are writing a BRIDGE note for a concept taught by
several university courses. The note lets a student see how each course
frames the SAME idea and what comparing the framings teaches.

Shared concept: "{concept}" ({gloss})

COURSE FRAMINGS (from that course's notes):
{framings}

Write <=260 words with EXACTLY these sections:
## Central question
## {course1} framing
## {course2} framing   (one ## per course, in the order given)
## What the comparison teaches
## Sources

Rules: each framing section must state how THAT course uses the concept
(mechanism, notation, or example) in 2-3 sentences and link that course's
notes as [[<exact basename>]]; the comparison section must name at least
one concrete difference in framing; the Sources section must list every
deck PDF name (e.g. "- MMDS.pdf") drawn from above. Plain prose, no
frontmatter, no code blocks."""


def bridge_groups(vault: str) -> list[dict[str, Any]]:
    """Cross-course same_concept+help link pairs grouped by shared concept."""
    decisions = _load_json(_reg_path(vault, "link-decisions.json"), {})
    ckeys = canonical_keys(vault)
    concepts = _load_json(_reg_path(vault, "concepts.json"), {})
    groups: dict[str, dict[str, Any]] = {}
    for base in sorted(decisions):
        for link in decisions[base]["links"]:
            if not link.get("same_concept"):
                continue
            if (link.get("audit") or {}).get("verdict") != "help":
                continue
            other = link["target"]
            c_base = (note_info(vault, base + ".md")["course"]
                      if os.path.exists(os.path.join(vault, "01-Notes",
                                                     base + ".md")) else "")
            c_other = (note_info(vault, other + ".md")["course"]
                       if os.path.exists(os.path.join(vault, "01-Notes",
                                                      other + ".md")) else "")
            if not c_base or not c_other or c_base == c_other:
                continue
            shared = ckeys.get(base, set()) & ckeys.get(other, set())
            if not shared:
                continue
            concept = sorted(shared, key=lambda k: (-len(k), k))[0]
            g = groups.setdefault(concept, {"pairs": set(), "notes": {}})
            g["pairs"].add(tuple(sorted((base, other))))
            for n in (base, other):
                info = note_info(vault, n + ".md")
                g["notes"][n] = {"title": info["title"], "course":
                                 info["course"], "question": info["question"]}
    out = []
    for concept, g in groups.items():
        if len({n["course"] for n in g["notes"].values()}) < 2:
            continue
        out.append({"concept": concept, "pairs": len(g["pairs"]),
                    "notes": g["notes"]})
    out.sort(key=lambda g: (-g["pairs"], g["concept"]))
    return out[:BRIDGE_CAP]


def write_bridges(vault: str) -> dict[str, Any]:
    groups = bridge_groups(vault)
    registry = _load_json(_reg_path(vault, "bridges.json"), {})
    import author_prose_notes as apn
    written = 0
    for group in groups:
        concept = group["concept"]
        if concept in registry:
            continue
        by_course: dict[str, list[dict[str, Any]]] = {}
        for note in group["notes"].values():
            by_course.setdefault(note["course"], []).append(note)
        courses = sorted(by_course)
        if len(courses) < 2:
            continue
        gloss = ""
        for entry in _load_json(_reg_path(vault, "concepts.json"), {}).values():
            for key in _keys_of(entry):
                if key["name"] == concept and key["gloss"]:
                    gloss = key["gloss"]
                    break
            if gloss:
                break
        framings = []
        for course in courses:
            lines = [f"### {course}"]
            for note in sorted(by_course[course], key=lambda n: n["title"]):
                base = title_map(vault).get(note["title"], note["title"])
                lines.append(f"- [[{base}|{note['title']}]]: "
                             f"{note['question'][:140]}")
            framings.append("\n".join(lines))
        prompt = _BRIDGE_PROMPT.format(
            concept=concept, gloss=gloss or "(no gloss recorded)",
            framings="\n\n".join(framings),
            course1=courses[0], course2=courses[1] if len(courses) > 1 else courses[0])
        body = ""
        for _ in range(6):
            try:
                raw = apn._call(prompt)
                if raw and len(raw.strip()) > 200:
                    body = raw.strip()
                    break
            except Exception:  # noqa: BLE001 -- retried below
                pass
            time.sleep(40)
        if not body:
            print(f"bridge_failed {concept}: no body", flush=True)
            continue
        # light contract gate: sections, resolvable note links, sources
        if "## Sources" not in body or "## Central question" not in body:
            continue
        basenames = {f[:-3] for f in note_files(vault)}
        linked = {m.group(2).strip() for m in _WIKILINK.finditer(body)
                  if m.group(1) != "!"}
        if len(linked & basenames) < 2 or not re.search(r"\.pdf", body):
            continue
        safe = re.sub(r"[/\\:?*\"<>|]", "", concept)[:60].strip()
        fm = ("---\ntitle: \"Bridge - " + concept + "\"\ntype: note\n"
              "course: BRIDGE\ntags:\n- bridge\n- whole-course\n"
              "source:\n- cross-course\ncreated: '2026-01-01'\n"
              "status: clean\n---\n\n")
        path = os.path.join(vault, "01-Notes", f"Bridge - {safe}.md")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(fm + body + "\n")
        registry[concept] = {"file": os.path.basename(path),
                             "courses": courses, "pairs": group["pairs"]}
        _dump_json(_reg_path(vault, "bridges.json"), registry)
        written += 1
        print(f"bridge written: {concept} ({','.join(courses)})", flush=True)
    stats = {"groups": len(groups), "written": written}
    _manifest(vault, "bridges", stats)
    return stats


def _moc_frontmatter(title: str, courses: list[str],
                     kind: str = "concept") -> str:
    """The properties every MOC carries (same shape moc_metadata.py wrote).

    Emitted here so rendering a MOC never strips its properties: the vault
    filters on `course:`, and a bare MOC renders as an empty node.
    """
    course = courses[0] if len(courses) == 1 else "multi"
    tags = "[moc]"
    if kind == "concept":
        tags = "[moc, concept]"
    listing = "[" + ", ".join(courses) + "]"
    return ("---\n"
            f"title: {title}\n"
            "type: moc\n"
            f"course: {course}\n"
            f"courses: {listing}\n"
            f"tags: {tags}\n"
            "created: '2026-01-01'\n"
            "status: clean\n"
            "---\n\n")


def write_concept_mocs(vault: str) -> dict[str, Any]:
    ckeys = canonical_keys(vault)
    concepts = _load_json(_reg_path(vault, "concepts.json"), {})
    canon = _load_json(_reg_path(vault, "canon.json"), {})
    notes_dir = os.path.join(vault, "01-Notes")
    by_key: dict[str, list[dict[str, str]]] = {}
    glosses: dict[str, str] = {}
    for base in sorted(ckeys):
        if not os.path.exists(os.path.join(notes_dir, base + ".md")):
            continue  # the note was superseded/deleted; skip, never crash
        info = note_info(vault, base + ".md")
        seen: set[str] = set()
        for key in _keys_of(concepts.get(base) or {}):
            # ONLY declared concepts become MOCs.  Analogy keys are a
            # metaphor, not a concept page (user decision 2027-01-15).
            if str(key.get("kind") or "concept") != "concept":
                continue
            name = str(key.get("name") or "")
            if not name:
                continue
            canonical = canon.get(name, name)
            if canonical not in ckeys[base] or canonical in seen:
                continue
            seen.add(canonical)
            if key.get("gloss"):
                glosses.setdefault(canonical, str(key["gloss"]))
            by_key.setdefault(canonical, []).append(
                {"base": base, "title": info["title"],
                 "course": info["course"]})
    mocs = os.path.join(vault, "05-MOCs")
    os.makedirs(mocs, exist_ok=True)
    written = removed = 0
    seen_files: set[str] = set()
    cross: list[dict[str, Any]] = []
    within: list[dict[str, Any]] = []
    for canonical in sorted(by_key):
        recs = by_key[canonical]
        # user decision 2026-10-29: index every concept held by >= 2 notes
        if len(recs) < 2:
            continue
        courses = sorted({r["course"] for r in recs if r["course"]})
        gloss = glosses.get(canonical, "")
        body = [f"# {canonical}", ""]
        if gloss:
            body += [gloss, ""]
        body += ["## Notes teaching this concept", ""]
        for course in courses:
            body.append(f"### {course}")
            for r in sorted((r for r in recs if r["course"] == course),
                            key=lambda r: r["title"]):
                body.append(f"- [[{r['base']}|{r['title']}]]")
            body.append("")
        safe = re.sub(r"[/\\:?*\"<>|]", "", canonical)[:60].strip()
        fname = f"Concept - {safe}.md"
        seen_files.add(fname)
        path = os.path.join(mocs, fname)
        content = "\n".join(body)
        current = ""
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                current = handle.read()
        content = _moc_frontmatter(canonical, courses) + content
        if current != content:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)
            written += 1
        entry = {"name": fname[:-3], "notes": len(recs), "courses": courses,
                 "line": f"- [[{fname[:-3]}]] ({len(recs)} notes, "
                         f"{len(courses)} courses)"}
        (cross if len(courses) >= 2 else within).append(entry)
    cross.sort(key=lambda e: (-len(e["courses"]), -e["notes"], e["name"]))
    within.sort(key=lambda e: (-e["notes"], e["name"]))
    index_courses = sorted({c for e in cross + within for c in e["courses"]})
    index = "# Concept index\n\n## Cross-Course Themes\n\n"
    index += "\n".join(e["line"] for e in cross) + "\n"
    index += "\n## Within-Course Recurring Themes\n\n"
    index += "\n".join(e["line"] for e in within) + "\n"
    ipath = os.path.join(mocs, "Concept Index.md")
    index = _moc_frontmatter("Concept Index", index_courses,
                             kind="index") + index
    icurrent = ""
    if os.path.exists(ipath):
        with open(ipath, encoding="utf-8") as handle:
            icurrent = handle.read()
    if icurrent != index:
        with open(ipath, "w", encoding="utf-8") as handle:
            handle.write(index)
        written += 1
    for fn in os.listdir(mocs):
        if (fn.startswith("Concept - ") and fn.endswith(".md")
                and fn not in seen_files):
            os.remove(os.path.join(mocs, fn))
            removed += 1
    stats = {"mocs": len(seen_files), "written": written, "removed": removed}
    _manifest(vault, "concept-mocs", stats)
    return stats


# --------------------------------------------------------------------------
# safety: strip legacy string-matched note links (phase A helper)
# --------------------------------------------------------------------------

def strip_note_links(vault: str) -> dict[str, int]:
    """Remove note-to-note wikilinks from 01-Notes (embeds and PDF links
    are kept).  Used once to retire the string-matcher output; kept for
    provenance and future cleanups."""
    notes = os.path.join(vault, "01-Notes")
    basenames = {f[:-3] for f in os.listdir(notes) if f.endswith(".md")}
    stripped = files = 0
    for fn in sorted(os.listdir(notes)):
        if not fn.endswith(".md"):
            continue
        path = os.path.join(notes, fn)
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        out, last, n = [], 0, 0
        for m in _WIKILINK.finditer(text):
            tgt = m.group(2).strip()
            if m.group(1) == "!" or tgt not in basenames:
                continue
            out.append(text[last:m.start()])
            out.append(m.group(3) if m.group(3) else tgt)
            last = m.end()
            n += 1
        if n:
            out.append(text[last:])
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("".join(out))
            stripped += n
            files += 1
    return {"stripped": stripped, "files": files}


# --------------------------------------------------------------------------
# v3 — whole-vault synthesis (one call per course + one cross-course call)
# --------------------------------------------------------------------------

V3_CACHE = "v3-cache"
MAX_V3_LINKS = 5

_V3_COURSE_PROMPT = """You are building the concept graph of ONE course in a
study vault.

COURSE: @@COURSE@@

NOTES (basename | title | summary | headings):
@@CARDS@@

Find links between notes of THIS course and the concepts they share.

Rules:
- A link must express a REAL relationship: a deeper mechanism, a formal
definition the other note uses, a prerequisite, a proof technique, or a
contrasting case.
- BAN vague metaphors and surface analogies. If two notes only resemble
each other poetically ("feedback", "flow", "balance"), DO NOT link them.
- "source" and "target" must be exact note basenames from the list above.
- "anchor" must be a short phrase copied EXACTLY from the source note, or
"" when you cannot quote it exactly. Never invent text.
- "reason" states the precise technical/mathematical link, <=180 chars.
- Themes are recurring technical concepts: a canonical name <=50 chars, a
one-sentence gloss <=160 chars, and >=2 note basenames that teach them.

Answer with JSON only, exactly:
{"links": [{"source": "...", "target": "...", "anchor": "...", "reason": "..."}],
 "themes": [{"name": "...", "gloss": "...", "notes": ["..."]}]}"""

_V3_CROSS_PROMPT = """You are linking study notes ACROSS several university
courses in one vault.

NOTES grouped by course (basename | title | summary | headings):
@@CARDS@@

Permit ONLY genuine formal connections: the same mathematical object or
theorem, the same algorithm or data structure, a shared statistical
estimator or identifiability argument, a systems-engineering mechanism
(congestion/feedback control, queueing, error correction, scheduling), or
a prerequisite relationship.

STRICTLY BANNED — poetic or surface analogies. For example: DO NOT equate
biological motor control with TCP congestion control; DO NOT equate an
ecosystem with network protocol layers; DO NOT equate market forces with
gradient descent; DO NOT link two notes merely because both mention
"feedback" or "optimisation". If the shared structure is not formally the
same thing, DO NOT link.

- "source" and "target" must be exact note basenames from the list above.
- "anchor" must be a short phrase copied EXACTLY from the source note, or
"" when you cannot quote it exactly. Never invent text.
- "reason" states the precise shared formalism, <=180 chars.
- A theme must be taught by notes from >=2 DIFFERENT courses; name
<=50 chars, gloss <=160 chars.

Answer with JSON only, exactly:
{"links": [{"source": "...", "target": "...", "anchor": "...", "reason": "..."}],
 "themes": [{"name": "...", "gloss": "...", "notes": ["..."]}]}"""


def _v3_cache_path(vault: str, cache_dir: str | None, label: str) -> str:
    root = cache_dir or os.path.join(vault, REGISTRY_DIR, V3_CACHE)
    return os.path.join(root, f"{label}.json")


def _course_slug(course: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", course or "UNKNOWN").strip("_") \
        or "UNKNOWN"


def _base_of(value: Any) -> str:
    name = " ".join(str(value or "").split())
    for wrapper in ("[[", "]]"):
        name = name.replace(wrapper, "")
    if name.lower().endswith(".md"):
        name = name[:-3]
    if "|" in name:
        name = name.split("|", 1)[0]
    return name.replace("#", "").strip()


def _json_from_text(raw: str) -> Any:
    text = str(raw or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start = text.find("{")
    while start >= 0:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return {}


def _v3_payload(llm_fn: Any, prompt: str, label: str) -> dict[str, Any]:
    if llm_fn is None:
        import providers
        raw = providers.call("author_heavy", prompt, json_mode=True,
                             course=label, stage="concept_linking_v3")
    else:
        raw = llm_fn(prompt, label)
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        return {"links": raw, "themes": []}
    parsed = _json_from_text(raw)
    return parsed if isinstance(parsed, dict) else {}


def _v3_cards(vault: str) -> list[dict[str, Any]]:
    cards = []
    for fname in note_files(vault):
        if fname.startswith("Bridge - "):
            continue
        info = note_info(vault, fname)
        cards.append({"basename": info["basename"], "course": info["course"],
                      "title": info["title"],
                      "summary": info.get("summary") or info["question"],
                      "headings": list(info.get("headings") or [])[:6]})
    return cards


def _render_cards(cards: list[dict[str, Any]]) -> str:
    lines = []
    for card in cards:
        heads = "; ".join(card["headings"]) or "-"
        lines.append(f"- {card['basename']} | {card['title']} | "
                     f"{_collapse(card['summary'], 300)} | {heads}")
    return "\n".join(lines)


def _v3_signals(data: dict[str, Any]) -> tuple[list[Any], list[Any]]:
    return (data.get("links") or [], data.get("themes") or [])


def run_v3(vault: str, *, llm_fn: Any = None, force: bool = False,
           cache_dir: str | None = None) -> dict[str, Any]:
    """Clean whole-vault synthesis: prune zombies, one synthesis call per
    course + one cross-course call, then deterministic validation,
    registry rewrite, injection and MOC rendering."""
    pruned = prune_registry(vault)
    cards = _v3_cards(vault)
    live = {card["basename"]: card for card in cards}
    by_course: dict[str, list[dict[str, Any]]] = {}
    for card in cards:
        by_course.setdefault(card["course"], []).append(card)

    calls = cached = 0
    course_data: dict[str, dict[str, Any]] = {}
    for course in sorted(by_course):
        path = _v3_cache_path(vault, cache_dir, _course_slug(course))
        data = None if force else _load_json(path, None)
        if not isinstance(data, dict):
            prompt = (_V3_COURSE_PROMPT.replace("@@COURSE@@", course)
                      .replace("@@CARDS@@", _render_cards(by_course[course])))
            data = _v3_payload(llm_fn, prompt, course)
            _dump_json(path, data)
            calls += 1
        else:
            cached += 1
        course_data[course] = data

    cross_path = _v3_cache_path(vault, cache_dir, "CROSS_COURSE")
    cross = None if force else _load_json(cross_path, None)
    if not isinstance(cross, dict):
        grouped = []
        for course in sorted(by_course):
            grouped.append(f"## {course}")
            grouped.append(_render_cards(by_course[course]))
        cross = _v3_payload(llm_fn, _V3_CROSS_PROMPT.replace(
            "@@CARDS@@", "\n".join(grouped)), "CROSS_COURSE")
        _dump_json(cross_path, cross)
        calls += 1
    else:
        cached += 1

    # ---- deterministic validation -------------------------------------
    raw: list[tuple[Any, bool]] = []
    for course in sorted(course_data):
        raw += [(link, False) for link in _v3_signals(course_data[course])[0]]
    raw += [(link, True) for link in _v3_signals(cross)[0]]
    seen: set[tuple[str, str]] = set()
    per_source: dict[str, list[dict[str, Any]]] = {}
    rejected = 0
    for item, is_cross in raw:
        if not isinstance(item, dict):
            rejected += 1
            continue
        src = _base_of(item.get("source"))
        tgt = _base_of(item.get("target"))
        if not src or not tgt or src == tgt or src not in live or tgt not in live:
            rejected += 1
            continue
        if (src, tgt) in seen:
            continue
        reason = _collapse(item.get("reason"), 180)
        if not reason:
            rejected += 1
            continue
        seen.add((src, tgt))
        anchor = _collapse(item.get("anchor"), 120)
        hit = _find_anchor_hit(note_info(vault, src + ".md")["body"],
                               anchor) if anchor else None
        src_course = live[src]["course"]
        tgt_course = live[tgt]["course"]
        per_source.setdefault(src, []).append({
            "target": tgt, "anchor": anchor if hit else "", "reason": reason,
            "cross": is_cross or bool(src_course and tgt_course
                                      and src_course != tgt_course),
            "inline": hit is not None})

    decisions: dict[str, Any] = {}
    accepted = 0

    # ---- themes (kind "concept" only) ---------------------------------
    theme_map: dict[str, dict[str, Any]] = {}
    for data, need_cross in ([(d, False) for d in course_data.values()]
                             + [(cross, True)]):
        for theme in _v3_signals(data)[1]:
            if not isinstance(theme, dict):
                continue
            name = _collapse(theme.get("name"), 50)
            notes = []
            for n in (theme.get("notes") or []):
                base = _base_of(n)
                if base in live and base not in notes:
                    notes.append(base)
            if not name or len(notes) < 2:
                continue
            courses = {live[n]["course"] for n in notes if live[n]["course"]}
            if need_cross and len(courses) < 2:
                continue
            rec = theme_map.setdefault(name.lower(), {"name": name,
                                                       "gloss": "",
                                                       "notes": []})
            if not rec["gloss"]:
                rec["gloss"] = _collapse(theme.get("gloss"), 160)
            for n in notes:
                if n not in rec["notes"]:
                    rec["notes"].append(n)
    themes = [theme_map[k] for k in sorted(theme_map)]

    concepts: dict[str, Any] = {}
    for card in cards:
        concepts[card["basename"]] = {"title": card["title"],
                                       "course": card["course"], "keys": []}
    for theme in themes:
        for base in theme["notes"]:
            concepts[base]["keys"].append({"name": theme["name"],
                                            "gloss": theme["gloss"],
                                            "kind": "concept"})
    _dump_json(_reg_path(vault, "concepts.json"), concepts)
    _dump_json(_reg_path(vault, "canon.json"),
               {theme["name"]: theme["name"] for theme in themes})

    cands = candidates_for(vault)
    for src in sorted(per_source):
        ranked = sorted(per_source[src], key=lambda r: (
            0 if r["cross"] else 1, 0 if r["inline"] else 1, r["target"]))
        decisions[src] = {
            "candidates_hash": _hash_candidates(cands.get(src, [])),
            "links": [{"target": rec["target"], "anchor": rec["anchor"],
                       "reason": rec["reason"], "same_concept": rec["cross"],
                       "placement": "inline" if rec["inline"] else "footer",
                       "audit": {"verdict": "help",
                                 "why": "v3 whole-vault synthesis"}}
                      for rec in ranked[:MAX_V3_LINKS]],
            "applied": False}
        accepted += len(ranked[:MAX_V3_LINKS])
    _dump_json(_reg_path(vault, "link-decisions.json"), decisions)

    inject = stage6_inject(vault)
    mocs = write_concept_mocs(vault)
    stats = {"notes": len(cards), "courses": sorted(by_course),
             "calls": calls, "cached": cached, "rejected": rejected,
             "links": accepted, "sources": len(decisions),
             "themes": len(themes), "pruned": pruned, "inject": inject,
             "mocs": mocs}
    _manifest(vault, "v3", {k: v for k, v in stats.items() if k != "inject"})
    return stats


# --------------------------------------------------------------------------
# driver + CLI
# --------------------------------------------------------------------------

def run(vault: str = VAULT, only: list[str] | None = None,
        limit: int = 10**9, do_bridges: bool = True) -> dict[str, Any]:
    """Full pipeline over the vault; processes only what is missing."""
    out: dict[str, Any] = {}
    out["map"] = stage1_map(vault, only, limit)
    out["canon"] = stage2_canon(vault)
    # judge/inject are NOT scoped by `only`: their candidates hash already
    # makes them incremental (an unchanged candidate set costs zero calls),
    # and scoping them means a note published today can never gain a link
    # to a note a later course publishes.
    out["judge"] = stage4_judge(vault, None, limit)
    out["audit"] = stage5_audit(vault, limit)
    out["inject"] = stage6_inject(vault, None)
    if do_bridges:
        out["bridges"] = write_bridges(vault)
    out["mocs"] = write_concept_mocs(vault)
    return out


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", default=VAULT)
    parser.add_argument("--stage", default="all",
                        choices=("all", "map", "canon", "judge", "audit",
                                 "inject", "bridges", "mocs", "strip", "v3"))
    parser.add_argument("--limit", type=int, default=10**9)
    parser.add_argument("--force", action="store_true",
                        help="v3: ignore the synthesis cache")
    parser.add_argument("--cache-dir", default=None,
                        help="v3: override <vault>/linking/v3-cache")
    parser.add_argument("--only", nargs="*", default=None,
                        help="note basenames")
    args = parser.parse_args()
    vault = os.path.expanduser(args.vault)
    if args.stage == "strip":
        print(json.dumps(strip_note_links(vault), indent=1))
    elif args.stage == "map":
        print(json.dumps(stage1_map(vault, args.only, args.limit), indent=1))
    elif args.stage == "canon":
        print(json.dumps(stage2_canon(vault), indent=1))
    elif args.stage == "judge":
        print(json.dumps(stage4_judge(vault, args.only, args.limit), indent=1))
    elif args.stage == "audit":
        print(json.dumps(stage5_audit(vault, args.limit), indent=1))
    elif args.stage == "inject":
        print(json.dumps(stage6_inject(vault, args.only), indent=1))
    elif args.stage == "bridges":
        print(json.dumps(write_bridges(vault), indent=1))
    elif args.stage == "mocs":
        print(json.dumps(write_concept_mocs(vault), indent=1))
    elif args.stage == "v3":
        print(json.dumps(run_v3(vault, force=args.force,
                                cache_dir=args.cache_dir), indent=1))
    else:
        print(json.dumps(run(vault, args.only, args.limit), indent=1))
