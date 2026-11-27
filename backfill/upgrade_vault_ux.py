#!/usr/bin/env python3
"""upgrade_vault_ux.py — Zero-cost deterministic live-vault repair & ADHD UX upgrade.

Applies cleanly and idempotently across ALL existing concept notes & MOCs:
  1. Restores all empty `## Sources` sections with verified clickable
     `[[Deck.pdf#page=N|Deck p.N]]` wikilinks (recovering from link_enrichment's
     old `break` bug) and deduplicates page numbers.
  2. Fixes the Spoiler Bug on every note:
       - `> [!question]- Recall primer` -> visible `> [!question] Recall check`
         with ONLY the answer inside nested `> [!success]- Answer`.
       - `> [!example]- Drill` -> visible `> [!example] Drill` (cleaned header)
         with ONLY Solution inside nested `> [!tip]- Solution`.
  3. Moves the noisy top Coverage Seal to a collapsed `> [!info]- Coverage -- N pages`
     callout under `## Sources`, putting `[!abstract]` + `[!info] Connections` at the top.
  4. Fixes live Markdown/metadata defects:
       - Escapes bare currency `$` (e.g. `$100/kg`, `$100,000`) outside math blocks.
       - Repairs broken `[!danger]` callout continuation bullets missing `> `.
       - Sets honest `status: partial` + `unverified_pages: N` on notes carrying
         `> [!note] N of this concept's M source pages are still being reviewed`.
       - Adds non-destructive mastery frontmatter (`mastery: 0`, `last_reviewed: null`,
         `next_review: null`) if absent.
  5. Rebuilds all 5 Course MOCs (Mermaid DAG + topological study order + accurate
     deck MOC tags + 0 dangling links), generates unified `00-Study-Dashboard.md`,
     per-course sessionized `05-MOCs/<COURSE> Study Plan.md` (with built-in 2-question
     inline Spaced Warmups!), and `04-Practice/<COURSE> Mixed Drills.md` (interleaved
     shuffled drills with topic hints stripped + collapsed solutions).
  6. Updates `Templates/Atomic Note.md` to V3 schema.

Zero LLM calls. 100% deterministic & idempotent.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if REPO not in sys.path:
    sys.path.insert(0, REPO)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import connections  # noqa: E402
import moc_metadata  # noqa: E402
import obsidian_hygiene  # noqa: E402
import study_plan  # noqa: E402

COURSES = ("BDA", "CMM", "CN", "EML", "EVS")
STATE_ROOT = Path(os.path.expanduser("~/.local/state/secondbrain-development"))


def _area_key(name: str, course: str) -> tuple[int, str]:
    """(date_int, suffix): `20261128-hotfix` > `20261127b` > `20261127` > base."""
    rest = name[len(f"v2-concepts-{course}"):].lstrip("-")
    m = re.match(r"(\d{8})(.*)$", rest)
    return (int(m.group(1)), m.group(2)) if m else (0, rest)


def _area_for(course: str) -> Path:
    # Newest concept area holding a syllabus manifest. Only the exact
    # `v2-concepts-<course>` prefix (optionally `-<suffix>`) may match, so
    # `CN` never picks up `CN2`/`CNEXTRA` state dirs.
    base = f"v2-concepts-{course}"
    cands = [
        (_area_key(p.name, course), p) for p in STATE_ROOT.glob(f"{base}*")
        if p.is_dir() and (p / "syllabus-manifest.json").exists()
        and (p.name == base or p.name.startswith(base + "-"))
    ]
    if cands:
        return max(cands, key=lambda item: item[0])[1]
    return STATE_ROOT / base


def _parse_coverage_refs(text: str) -> list[tuple[str, int]]:
    """Extract unique sorted (deck.pdf, page_int) pairs from Coverage or Sources."""
    seen: set[tuple[str, int]] = set()
    # Match both `Deck.pdf p.12` and `[[Deck.pdf#page=12|...]]`
    for m in re.finditer(r"([A-Za-z0-9_().\- ]+?\.pdf)\s+p\.(\d+)", text):
        seen.add((m.group(1).strip(), int(m.group(2))))
    for m in re.finditer(r"\[\[([^\]|#]+?\.pdf)#page=(\d+)", text):
        seen.add((m.group(1).strip(), int(m.group(2))))
    return sorted(seen, key=lambda x: (x[0], x[1]))


_CURRENCY_RE = obsidian_hygiene.CURRENCY_RE
_escape_currency_dollars = obsidian_hygiene.escape_currency_dollars


def _fix_broken_danger_callout(body: str) -> tuple[str, bool]:
    """If `> [!danger]` is immediately followed by unquoted `- ` bullets, re-attach them."""
    lines = body.splitlines()
    out = []
    i = 0
    changed = False
    while i < len(lines):
        line = lines[i]
        out.append(line)
        if re.match(r"^>\s*\[!danger\]", line, re.I):
            # Advance through already-quoted callout lines
            j = i + 1
            while j < len(lines) and lines[j].startswith(">"):
                out.append(lines[j])
                j += 1
            # If the very next lines (after optional single blank line? no, immediate bullet list!)
            # are `- ` bullets right after a bare `> [!danger]` header with 0 quoted body lines:
            if j == i + 1 and j < len(lines) and re.match(r"^[-*]\s+", lines[j]):
                while j < len(lines) and (re.match(r"^[-*]\s+", lines[j]) or (lines[j].startswith("  ") and lines[j].strip())):
                    out.append("> " + lines[j])
                    changed = True
                    j += 1
            i = j
            continue
        i += 1
    res = "\n".join(out)
    if body.endswith("\n"):
        res += "\n"
    return res, changed


def _collect_callout(lines: list[str], start: int) -> tuple[int, list[str]]:
    """Collect a full `> ...` callout block starting at `start`.

    Bare-body drills (`> [!example]-` header whose body was never `> `-quoted)
    absorb the following lines until the next heading / callout / rule and get
    their body converted into quoted lines.
    """
    end = start + 1
    while end < len(lines) and lines[end].startswith(">"):
        if "<!-- exam-bank:" in lines[end]:
            break
        end += 1
    if end == start + 1 and re.match(r"^>\s*\[!(?:example|question)\]-", lines[start], re.I):
        body_end = end
        while body_end < len(lines):
            ln = lines[body_end]
            if re.match(r"^#{1,2} ", ln) or re.match(r"^>\s*\[!", ln) \
                    or re.match(r"^---\s*$", ln) or "<!-- exam-bank:" in ln:
                break
            body_end += 1
        body = lines[end:body_end]
        while body and not body[-1].strip():
            body.pop()
        quoted = [f"> {ln}" if ln.strip() else ">" for ln in body]
        return end + len(body), [lines[start]] + quoted
    return end, lines[start:end]


def _split_recall_callout(block: list[str]) -> list[str]:
    """Convert `> [!question]- Recall primer` (spoiler!) into visible Q + nested collapsed Answer."""
    header = block[0]
    # Skip if already upgraded (nested `[!success]-`)
    if any("[!success]-" in ln for ln in block):
        return block
    if not re.match(r"^>\s*\[!question\]-", header, re.I):
        return block
    inner = [re.sub(r"^>\s?", "", ln) for ln in block[1:]]
    # Split into paragraphs separated by blank lines
    paras: list[list[str]] = []
    cur: list[str] = []
    for ln in inner:
        if not ln.strip():
            if cur:
                paras.append(cur)
                cur = []
        else:
            cur.append(ln)
    if cur:
        paras.append(cur)
    if len(paras) < 2:
        # Check if explicit Answer: marker inside single paragraph
        joined = "\n".join(inner)
        m = re.search(r"(\*\*Answer:?\*\*|Answer:)", joined, re.I)
        if m:
            q_part = joined[:m.start()].strip()
            a_part = joined[m.end():].strip()
        elif len(paras) == 1 and len(paras[0]) >= 2:
            # Bare 2+ line recall block: line 1 is question, remaining lines are answer.
            q_part = paras[0][0].strip()
            a_part = "\n".join(paras[0][1:]).strip()
        else:
            return block
    else:
        q_part = "\n".join(paras[0]).strip()
        a_part = "\n\n".join("\n".join(p) for p in paras[1:]).strip()
        a_part = re.sub(r"^\*\*Answer:?\*\*\s*", "", a_part, flags=re.I)

    out = ["> [!question] Recall check (try to answer before reading)"]
    for ln in q_part.splitlines():
        out.append(f"> {ln}" if ln.strip() else ">")
    out.append(">")
    out.append("> > [!success]- Answer")
    for ln in a_part.splitlines():
        out.append(f"> > {ln}" if ln.strip() else "> >")
    return out


def _clean_drill_header(header: str) -> str:
    """Clean redundant headers like `> [!example]- Drill (collapsed) -- (constructed)`."""
    h = re.sub(r"^>\s*\[!example\]-?\s*", "", header, flags=re.I).strip()
    h = re.sub(r"\s*\(collapsed\)\s*(?:--|-|—)\s*", " — ", h, flags=re.I).strip()
    h = re.sub(r"\s*\(collapsed\)\s*", " ", h, flags=re.I).strip()
    h = re.sub(r"\s*(?:--|—)\s*$", "", h).strip()
    if not h or h.lower() == "drill":
        return "> [!example] Drill"
    if not h.lower().startswith("drill"):
        h = "Drill — " + h
    h = h.replace(" -- ", " — ")
    return f"> [!example] {h}"


# Solution boundary inside a drill body. Tolerates `*Solution:*`,
# `**Solution**:`, `**Solution:**`, `**Answer:**`, `**Step-by-step evaluation:**`,
# `**Worked Solution**`, `### Derivation:` and an optional `- `/`* ` bullet.
_SOLUTION_MARKER_RE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*|\*|__|_)?\s*(?:#+\s*)?"
    r"(Solution|Solutions|Answers?|Worked Solution|"
    r"Step-by-step (?:Solution|evaluation)|Derivation)"
    r"(?:\*\*|\*|__|_)?\s*:?(?:\*\*|\*|__|_)?\s*(.*)$",
    re.I,
)


def _split_drill_callout(block: list[str]) -> list[str]:
    """Convert `> [!example]- Drill` into visible problem + nested collapsed `> [!tip]- Solution`."""
    header = block[0]
    if any("[!tip]-" in ln for ln in block):
        return block
    if not re.match(r"^>\s*\[!example\]-", header, re.I):
        return block
    inner = [re.sub(r"^>\s?", "", ln) for ln in block[1:]]
    sol_idx = None
    sol_match = None
    for idx, ln in enumerate(inner):
        sol_match = _SOLUTION_MARKER_RE.match(ln)
        if sol_match:
            sol_idx = idx
            break
    if sol_idx is None:
        # No solution marker (worked inline trace / problem-only drill): keep the
        # quoted body, just un-spoiler the header. No fake empty Solution callout.
        return [_clean_drill_header(header)] + [
            f"> {ln}" if ln.strip() else ">" for ln in inner
        ]
    prob_lines = inner[:sol_idx]
    while prob_lines and not prob_lines[-1].strip():
        prob_lines.pop()
    sol_lines = inner[sol_idx:]
    assert sol_match is not None  # sol_idx is not None
    # Strip the header marker (and any stray `:`, `*`, bullet) without leaking.
    remainder = sol_match.group(2).strip()
    if remainder:
        sol_lines[0] = remainder
    else:
        sol_lines = sol_lines[1:]
        while sol_lines and not sol_lines[0].strip():
            sol_lines.pop(0)

    out = [_clean_drill_header(header)]
    for ln in prob_lines:
        out.append(f"> {ln}" if ln.strip() else ">")
    out.append(">")
    out.append("> > [!tip]- Solution")
    for ln in sol_lines:
        out.append(f"> > {ln}" if ln.strip() else "> >")
    return out


_INJECTED_DRILL_HEADER_RE = re.compile(
    r"^>\s*\[!example\]-?\s*\[(?:INBUILT|EXAM|QUIZ|TUTORIAL|TUTORIAL SOLUTION|ASSIGNMENT):",
    re.I,
)


def _extract_qa_and_drill(body: str) -> tuple[tuple[str, str] | None, tuple[str, str, str] | None]:
    """Extract (recall_q, recall_a) and (drill_title, drill_problem, drill_solution)
    from an upgraded note body for Spaced Warmups and Interleaved Mixed Drills."""
    lines = body.splitlines()
    recall = None
    drill = None
    fallback_drill = None
    i = 0
    while i < len(lines):
        if re.match(r"^>\s*\[!question\]", lines[i], re.I) and recall is None:
            end, blk = _collect_callout(lines, i)
            q_lines, a_lines = [], []
            in_ans = False
            for ln in blk[1:]:
                if re.match(r"^>\s*>\s*\[!success\]-", ln, re.I):
                    in_ans = True
                    continue
                if in_ans:
                    a_lines.append(re.sub(r"^>\s*>\s?", "", ln))
                else:
                    q_lines.append(re.sub(r"^>\s?", "", ln))
            q = "\n".join(q_lines).strip()
            a = "\n".join(a_lines).strip()
            if q and a:
                recall = (q, a)
            i = end
            continue
        if re.match(r"^>\s*\[!example\]", lines[i], re.I) and drill is None:
            end, blk = _collect_callout(lines, i)
            is_injected = (
                (i > 0 and "<!-- exam-bank:" in lines[i - 1])
                or bool(_INJECTED_DRILL_HEADER_RE.match(blk[0]))
            )
            title = re.sub(r"^>\s*\[!example\]-?\s*", "", blk[0], flags=re.I).strip()
            p_lines, s_lines = [], []
            in_sol = False
            for ln in blk[1:]:
                if re.match(r"^>\s*>\s*\[!tip\]-", ln, re.I):
                    in_sol = True
                    continue
                if in_sol:
                    s_lines.append(re.sub(r"^>\s*>\s?", "", ln))
                else:
                    p_lines.append(re.sub(r"^>\s?", "", ln))
            p = "\n".join(p_lines).strip()
            s = "\n".join(s_lines).strip()
            if p and s:
                if is_injected:
                    if (
                        fallback_drill is None
                        and not s.lower().startswith("worked solution is on the lecture slide")
                    ):
                        fallback_drill = (title, p, s)
                else:
                    drill = (title, p, s)
            i = end
            continue
        i += 1
    return recall, (drill or fallback_drill)


def upgrade_note(note_path: Path, vault: Path, textbook_ref: str = "") -> dict[str, Any]:
    text = note_path.read_text(encoding="utf-8")
    fm_match = re.match(r"^---\n(.*?)\n---\n*", text, re.S)
    if not fm_match:
        return {"skipped": True}
    fm_raw = fm_match.group(1)
    body = text[fm_match.end():]

    # 1) Extract deduplicated source refs BEFORE touching Coverage seal
    refs = _parse_coverage_refs(body)
    valid_refs = [
        (deck, page) for deck, page in refs
        if (vault / "02-Resources" / deck).exists()
    ]
    all_refs = valid_refs or refs

    # 2) Check partial/unverified warning banner inside note
    unverified_m = re.search(
        r"(\d+)\s+of this concept's\s+\d+\s+source pages are still being reviewed",
        body,
    )
    fm_lines = fm_raw.splitlines()
    if unverified_m:
        n_unv = int(unverified_m.group(1))
        fm_lines = [
            "status: partial" if ln.strip() == "status: clean" else ln
            for ln in fm_lines
        ]
        if not any(ln.startswith("unverified_pages:") for ln in fm_lines):
            fm_lines.append(f"unverified_pages: {n_unv}")
    # Add mastery properties non-destructively (only if missing)
    for prop, default in (("mastery", "0"), ("last_reviewed", "null"), ("next_review", "null")):
        if not any(ln.startswith(f"{prop}:") for ln in fm_lines):
            fm_lines.append(f"{prop}: {default}")
    new_fm = "---\n" + "\n".join(fm_lines) + "\n---\n\n"

    # 3) Remove top-of-note noisy Coverage callout (we re-emit it collapsed under ## Sources)
    lines = body.splitlines()
    out_lines: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if re.match(r"^>\s*\[!info\]-?\s*Coverage\b", ln, re.I):
            end, _blk = _collect_callout(lines, i)
            i = end
            while i < len(lines) and not lines[i].strip():
                i += 1
            continue
        if re.match(r"^>\s*\[!question\]-", ln, re.I):
            end, blk = _collect_callout(lines, i)
            out_lines.extend(_split_recall_callout(blk))
            i = end
            continue
        if re.match(r"^>\s*\[!example\]-", ln, re.I):
            end, blk = _collect_callout(lines, i)
            out_lines.extend(_split_drill_callout(blk))
            i = end
            continue
        out_lines.append(ln)
        i += 1

    new_body = "\n".join(out_lines).strip() + "\n"

    # 4) Fix broken [!danger] callout bullets & normalize Obsidian MathJax/Markdown
    new_body, danger_fixed = _fix_broken_danger_callout(new_body)
    pre_esc = len(re.findall(r"(?<!\\)\\\$", new_body))
    new_body = obsidian_hygiene.sanitize_obsidian_markdown(new_body)
    currency_fixed = max(0, len(re.findall(r"(?<!\\)\\\$", new_body)) - pre_esc)

    # 5) Rebuild ## Sources with clickable [[Deck.pdf#page=N|Deck p.N]] + collapsed Coverage
    src_m = re.search(r"^## Sources\s*$", new_body, re.M)
    related_tail = ""
    if src_m:
        # Preserve any `## Related notes` block that appears AFTER ## Sources
        after_src = new_body[src_m.end():]
        rel_m = re.search(r"^## Related notes\s*$", after_src, re.M)
        if rel_m:
            related_tail = "\n\n" + after_src[rel_m.start():].strip()
        new_body = new_body[:src_m.start()].rstrip()

    src_lines = []
    for deck, page in all_refs:
        if (vault / "02-Resources" / deck).exists():
            src_lines.append(f"- [[{deck}#page={page}|{deck[:-4]} p.{page}]]")
        else:
            src_lines.append(f"- {deck} p.{page}")
    if textbook_ref:
        src_lines.append(f"- Textbook: {textbook_ref}")

    seal_str = " · ".join(f"{deck[:-4]} p.{page}" for deck, page in all_refs)
    sources_block = (
        "\n\n## Sources\n"
        + ("\n".join(src_lines) if src_lines else "- (no source pages recorded)")
        + (f"\n\n> [!info]- Coverage -- {len(all_refs)} unique pages\n> {seal_str}" if all_refs else "")
        + related_tail
        + "\n"
    )
    final = new_fm + new_body + sources_block
    changed = final != text
    if changed:
        note_path.write_text(final, encoding="utf-8")

    recall, drill = _extract_qa_and_drill(new_body)
    return {
        "skipped": False,
        "changed": changed,
        "sources": len(all_refs),
        "partial": bool(unverified_m),
        "danger_fixed": danger_fixed,
        "currency_fixed": currency_fixed,
        "recall": recall,
        "drill": drill,
    }


def build_sessionized_study_plan(
    course: str,
    ordered: list[dict],
    qa_by_basename: dict[str, tuple[str, str]],
    out_path: Path,
) -> dict[str, Any]:
    """Write 05-MOCs/<COURSE> Study Plan.md grouped into 25-40 min ADHD sessions,
    with built-in 2-question inline Spaced Warmups (zero separate flashcard app!)."""
    sessions: list[list[dict]] = []
    cur: list[dict] = []
    cur_min = 0
    for c in ordered:
        est = study_plan.estimate_minutes(c)
        if cur and (cur_min + est > 45 or len(cur) >= 3):
            sessions.append(cur)
            cur = []
            cur_min = 0
        cur.append(c)
        cur_min += est
    if cur:
        sessions.append(cur)

    total_min = sum(study_plan.estimate_minutes(c) for c in ordered)
    today = time.strftime("%Y-%m-%d")
    lines = [
        "---",
        f"title: {course} Study Plan",
        "type: moc",
        f"course: {course}",
        "tags:",
        "- moc",
        "- study-plan",
        f"created: '{today}'",
        "status: clean",
        "---",
        "",
        f"# {course} — ADHD Sessionized Study Plan",
        "",
        f"**{len(ordered)} concepts · {len(sessions)} focused sessions · ~{total_min} min total (~{round(total_min/60, 1)} hrs)**",
        "",
        f"> [!tip] How to use (zero flashcard app needed)",
        f"> 1. Do **1 session** (~25–45 min). Start with the 2-question **Spaced Warmup** right below before clicking today's notes.",
        f"> 2. Inside each note, try the **Recall check** before reading, read Core Mechanism, and finish the **Drill** without peeking.",
        f"> 3. Before an exam, switch to [[{course} Mixed Drills]] (interleaved, no topic hints).",
    ]
    vault = out_path.parent.parent
    if (vault / "04-Practice" / f"{course} Exam Bank.md").exists():
        lines.append(f"> - [[{course} Exam Bank]] (real professor exams, quizzes & tutorials)")
    if (vault / "05-MOCs" / f"{course} Cheat Sheet.md").exists():
        lines.append(f"> - [[{course} Cheat Sheet]] (master formulas + X vs Y comparison tables)")
    lines.append("")

    prior_pool: list[tuple[str, str, str]] = []  # (basename, q, a)
    for s_idx, sess in enumerate(sessions, 1):
        s_min = sum(study_plan.estimate_minutes(c) for c in sess)
        lines.append(f"## Session {s_idx} `[~{s_min} min]`")
        lines.append("")
        # Built-in Spaced Warmup: pull 2 questions from earlier sessions (1 recent + 1 older)
        if prior_pool:
            picks = [prior_pool[-1]]
            if len(prior_pool) >= 3:
                older_idx = max(0, len(prior_pool) - 4)
                if prior_pool[older_idx] != picks[0]:
                    picks.append(prior_pool[older_idx])
            elif len(prior_pool) == 2:
                picks.append(prior_pool[0])
            lines.append("> [!question] 3-min Spaced Warmup (from earlier sessions — answer before opening new notes)")
            for k, (base, q, a) in enumerate(picks, 1):
                q_one = " ".join(q.splitlines())
                a_one = " ".join(a.splitlines())
                lines.append(f"> **{k}.** {q_one}")
                lines.append(f"> > [!success]- Answer (from [[{base}]])")
                lines.append(f"> > {a_one}")
                lines.append(">")
            lines.append("")
        for c in sess:
            base = c.get("note_basename") or c["canonical_title"]
            est = study_plan.estimate_minutes(c)
            lines.append(f"- [ ] [[{base}]] `[~{est} min]`")
            if base in qa_by_basename:
                q, a = qa_by_basename[base]
                prior_pool.append((base, q, a))
        lines.append("")

    out_path.write_text(
        obsidian_hygiene.sanitize_obsidian_markdown("\n".join(lines).rstrip() + "\n"),
        encoding="utf-8",
    )
    return {"sessions": len(sessions), "concepts": len(ordered), "minutes": total_min}


def build_mixed_drills(
    course: str,
    ordered: list[dict],
    drills_by_basename: dict[str, tuple[str, str, str]],
    out_path: Path,
) -> int:
    """Write 04-Practice/<COURSE> Mixed Drills.md: interleaved shuffled drills with
    topic hints stripped + collapsed solutions linking back to the concept note."""
    items: list[tuple[str, str, str, str]] = []
    for c in ordered:
        base = c.get("note_basename") or c["canonical_title"]
        if base in drills_by_basename:
            title, prob, sol = drills_by_basename[base]
            items.append((base, title, prob, sol))
    if not items:
        return 0
    # Deterministic interleaving shuffle (stable across reruns, mixes early/mid/late topics!)
    items.sort(key=lambda x: hashlib.sha256(f"{course}:{x[0]}".encode()).hexdigest())
    today = time.strftime("%Y-%m-%d")
    lines = [
        "---",
        f"title: {course} Mixed Drills",
        "type: practice",
        f"course: {course}",
        "tags:",
        "- practice",
        "- interleaved",
        f"created: '{today}'",
        "status: clean",
        "---",
        "",
        f"# {course} — Interleaved Mixed Drills (Exam Mode)",
        "",
        f"**{len(items)} shuffled problems across all {course} concepts — topic names hidden so you practice picking the right method.**",
        "",
    ]
    set_size = 5
    for start in range(0, len(items), set_size):
        set_num = (start // set_size) + 1
        chunk = items[start:start + set_size]
        lines.append(f"## Mixed Set {set_num} ({len(chunk)} problems)")
        lines.append("")
        for idx, (base, _title, prob, sol) in enumerate(chunk, 1):
            lines.append(f"> [!example] Problem {set_num}.{idx}")
            for ln in prob.splitlines():
                lines.append(f"> {ln}" if ln.strip() else ">")
            lines.append(">")
            lines.append(f"> > [!tip]- Solution & Concept Link ([[{base}]])")
            for ln in sol.splitlines():
                lines.append(f"> > {ln}" if ln.strip() else "> >")
            lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        obsidian_hygiene.sanitize_obsidian_markdown("\n".join(lines).rstrip() + "\n"),
        encoding="utf-8",
    )
    return len(items)


def build_study_dashboard(vault: Path, course_stats: dict[str, dict[str, Any]]) -> None:
    today = time.strftime("%Y-%m-%d")
    tot_notes = sum(s["concepts"] for s in course_stats.values())
    tot_partial = sum(s["partial"] for s in course_stats.values())
    tot_min = sum(s["minutes"] for s in course_stats.values())
    lines = [
        "---",
        "title: Study Dashboard",
        "type: dashboard",
        "course: multi",
        "tags:",
        "- dashboard",
        f"created: '{today}'",
        "status: clean",
        "---",
        "",
        "# Second Brain — Multi-Course Study Dashboard",
        "",
        f"**{len(course_stats)} courses · {tot_notes} concept notes ({tot_notes - tot_partial} verified, {tot_partial} partial) · ~{round(tot_min/60, 1)} hrs total**",
        "",
        "| Course | Concepts | Verified / Partial | Study Time | Map & Plan | Exam Practice |",
        "|---|---:|---:|---:|---|---|",
    ]
    for c in sorted(course_stats):
        s = course_stats[c]
        ver = s["concepts"] - s["partial"]
        prac = f"[[{c} Mixed Drills]] ({s['drills']})"
        if (vault / "04-Practice" / f"{c} Exam Bank.md").exists():
            prac += f" · [[{c} Exam Bank]]"
        nav = f"[[{c} Course MOC]] · [[{c} Study Plan]]"
        if (vault / "05-MOCs" / f"{c} Cheat Sheet.md").exists():
            nav += f" · [[{c} Cheat Sheet]]"
        lines.append(
            f"| **{c}** | {s['concepts']} | {ver} / {s['partial']} | ~{round(s['minutes']/60, 1)}h ({s['sessions']} sess) | {nav} | {prac} |"
        )
    lines += [
        "",
        "## Cross-Course Navigation",
        "- [[Concept Index]] — shared mathematical & conceptual themes across courses",
        "- [[Course Index]] — deck archive index",
        "",
        "> [!info] Active Study Workflow (No Flashcard App Needed)",
        "> - **Learning mode:** Open a course's `Study Plan` → do 1 session (starts with a 3-min **Spaced Warmup** from earlier sessions, then 2–3 concepts with inline non-spoiler checks).",
        "> - **Exam mode:** Open `Mixed Drills` (topic hints stripped) + `Exam Bank` (real professor exams & tutorials) + `Cheat Sheet` (comparison tables).",
        "",
    ]
    (vault / "00-Study-Dashboard.md").write_text("\n".join(lines), encoding="utf-8")
    # Also update 00-Daily-Study-Plan.md so it points cleanly to all 5 courses instead of CN-only
    (vault / "00-Daily-Study-Plan.md").write_text(
        "# Daily Study Plan\n\n"
        "Moved to the multi-course hub: **[[00-Study-Dashboard]]**\n\n"
        + "\n".join(f"- **{c}**: [[{c} Study Plan]] · [[{c} Course MOC]] · [[{c} Mixed Drills]]" for c in sorted(course_stats))
        + "\n",
        encoding="utf-8",
    )


def update_template(vault: Path) -> None:
    tpl = vault / "Templates" / "Atomic Note.md"
    tpl.parent.mkdir(parents=True, exist_ok=True)
    tpl.write_text(
        "---\n"
        "title: \"{{title}}\"\n"
        "type: note\n"
        "course: \n"
        "tags:\n"
        "- concept\n"
        "concept_id: \n"
        "prerequisites: []\n"
        "decks: []\n"
        "created: '{{date}}'\n"
        "status: clean\n"
        "mastery: 0\n"
        "last_reviewed: null\n"
        "next_review: null\n"
        "---\n\n"
        "> [!abstract]\n> \n\n"
        "> [!question] Recall check\n> \n> > [!success]- Answer\n> > \n\n"
        "## Core mechanism\n\n"
        "## Sources\n",
        encoding="utf-8",
    )


def run_upgrade(vault_path: str) -> dict[str, Any]:
    vault = Path(os.path.expanduser(vault_path))
    notes_dir = vault / "01-Notes"
    mocs_dir = vault / "05-MOCs"
    practice_dir = vault / "04-Practice"
    practice_dir.mkdir(parents=True, exist_ok=True)

    # Load syllabus metadata for textbook refs and topological ordering
    ordered_by_course: dict[str, list[dict]] = {}
    tb_ref_by_base: dict[str, str] = {}
    for c in COURSES:
        area = _area_for(c)
        sp = area / "syllabus-manifest.json"
        mp = area / "course-manifest.json"
        if not sp.exists():
            continue
        syl = json.loads(sp.read_text(encoding="utf-8"))
        if (vault / "01-Notes").is_dir():
            try:
                connections.apply(str(area), str(vault))
            except OSError as exc:
                print(f"  [skip] connections {c}: {exc}", flush=True)
        ordered = list(syl.get("concepts") or [])
        if mp.exists():
            try:
                ordered = study_plan.order_concepts(syl, json.loads(mp.read_text(encoding="utf-8")))
            except ValueError:
                pass
        ordered_by_course[c] = ordered
        for concept in ordered:
            base = concept.get("note_basename") or concept["canonical_title"]
            if concept.get("textbook_ref"):
                tb_ref_by_base[base] = str(concept["textbook_ref"])

    # 1) Upgrade all 106 live concept notes
    totals = {"notes": 0, "changed": 0, "sources_restored": 0, "partial": 0,
              "danger_fixed": 0, "currency_fixed": 0}
    qa_by_base: dict[str, tuple[str, str]] = {}
    drills_by_base: dict[str, tuple[str, str, str]] = {}
    partial_by_course: dict[str, int] = {c: 0 for c in COURSES}

    for md in sorted(notes_dir.glob("*.md")):
        res = upgrade_note(md, vault, textbook_ref=tb_ref_by_base.get(md.stem, ""))
        if res.get("skipped"):
            continue
        totals["notes"] += 1
        totals["changed"] += int(res["changed"])
        totals["sources_restored"] += int(res["sources"] > 0)
        totals["partial"] += int(res["partial"])
        totals["danger_fixed"] += int(res["danger_fixed"])
        totals["currency_fixed"] += int(res["currency_fixed"])
        if res.get("recall"):
            qa_by_base[md.stem] = res["recall"]
        if res.get("drill"):
            drills_by_base[md.stem] = res["drill"]
        if res["partial"]:
            head = md.read_text(encoding="utf-8")[:500]
            cm = re.search(r"^course:\s*(\S+)", head, re.M)
            if cm and cm.group(1) in partial_by_course:
                partial_by_course[cm.group(1)] += 1

    # 2) Rebuild all 5 Course MOCs (Mermaid DAG + topological order + fix 18 deck MOC tags)
    course_stats: dict[str, dict[str, Any]] = {}
    mocs_tagged = 0
    for c in COURSES:
        area = _area_for(c)
        if not area.is_dir():
            continue
        hub = moc_metadata.build_course_hub(str(vault), str(area))
        mocs_tagged += hub["mocs_tagged"]
        ordered = ordered_by_course.get(c, [])
        sp_info = build_sessionized_study_plan(
            c, ordered, qa_by_base, mocs_dir / f"{c} Study Plan.md"
        )
        n_drills = build_mixed_drills(
            c, ordered, drills_by_base, practice_dir / f"{c} Mixed Drills.md"
        )
        course_stats[c] = {
            **sp_info,
            "partial": partial_by_course.get(c, 0),
            "drills": n_drills,
        }

    # 3) Normalize Cheat Sheets (table pipes in math, inline $$) & Concept Index
    for cs in sorted(mocs_dir.glob("*Cheat Sheet.md")):
        cs_raw = cs.read_text(encoding="utf-8")
        cs_clean = obsidian_hygiene.sanitize_obsidian_markdown(cs_raw)
        if cs_clean != cs_raw:
            cs.write_text(cs_clean, encoding="utf-8")

    # Remove dangling links in Concept Index.md (until Phase 4 rebuilds clean Concept Index)
    ci_path = mocs_dir / "Concept Index.md"
    ci_fixed = 0
    if ci_path.exists():
        ci_lines = ci_path.read_text(encoding="utf-8").splitlines()
        kept = []
        for ln in ci_lines:
            m = re.search(r"\[\[(Concept - [^\]]+)\]\]", ln)
            if m and not (mocs_dir / f"{m.group(1)}.md").exists():
                ci_fixed += 1
                continue
            kept.append(ln)
        ci_path.write_text("\n".join(kept) + "\n", encoding="utf-8")

    # 4) Build multi-course Study Dashboard & update template
    build_study_dashboard(vault, course_stats)
    update_template(vault)

    return {
        **totals,
        "mocs_retagged": mocs_tagged,
        "concept_index_dangling_removed": ci_fixed,
        "courses": course_stats,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", default=os.path.expanduser("~/Documents/second-brain-v2"))
    args = parser.parse_args(argv)
    print(json.dumps(run_upgrade(args.vault), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
