#!/usr/bin/env python3
"""Deterministic Obsidian Markdown, MathJax, and diagram hygiene helpers.

Normalizes LLM- and OCR-generated Markdown into valid Obsidian CommonMark +
MathJax without touching YAML frontmatter, fenced code blocks, inline code
spans, URLs, or ``[[wikilinks]]``.

Idempotent and dependency-free.
"""
from __future__ import annotations

import re

# Bare currency tokens like `$100/kg`, `$100,000`, `$40 billion`, `$1000/month`.
# Lookahead excludes math continuations (`\`, `^`, `_`, `{`, `+`, `-`, `*`, `=`, `<`, `>`),
# mathematical fractions (`$1/N$`, `$1/k$`), and decimal/comma continuations (`$1.0$`, `$3,000$`).
CURRENCY_RE = re.compile(
    r"(?<!\\)\$(\d[\d,]*(?:\.\d+)?)"
    r"(?=\s*(?:/(?:kg|g|lb|ton|tonne|yr|year|mo|month|wk|week|day|hr|hour|min|"
    r"unit|item|piece|capita|person|user|req|token|kwh|mwh|gb|tb|mb|barrel|bbl|"
    r"acre|ha|sqm|sqft|liter|litre|gal)\b|"
    r"in\b|billion\b|million\b|trillion\b|thousand\b|per\b|"
    r"kg\b|ton\b|yr\b|year\b|month\b|[,.)](?![\dA-Za-z])|$))",
    re.I,
)

# Unambiguous LaTeX commands outside math delimiters (skipping URLs/paths/code).
_LATEX_CMD_RE = re.compile(
    r"\\(?:frac|dfrac|tfrac|hat|bar|tilde|vec|boldsymbol|mathbf|mathrm|mathcal|"
    r"mathbb|operatorname|text|sqrt|sum|prod|int|lim|arg|min|max|sup|inf|log|"
    r"ln|exp|sin|cos|alpha|beta|gamma|delta|epsilon|varepsilon|zeta|eta|theta|"
    r"iota|kappa|lambda|mu|nu|xi|pi|rho|sigma|tau|upsilon|phi|varphi|chi|psi|"
    r"omega|Gamma|Delta|Theta|Lambda|Sigma|Phi|Psi|Omega|times|cdot|div|pm|mp|"
    r"approx|equiv|sim|simeq|propto|le|leq|ge|geq|neq|in|notin|subset|"
    r"subseteq|cup|cap|emptyset|to|rightarrow|leftarrow|leftrightarrow|"
    r"Rightarrow|implies|iff|infty|partial|nabla|forall|exists|ell|pmod|bmod|"
    r"quad|qquad|left|right|big|Big|bigl|bigr|langle|rangle|ldots|cdots|dots|"
    r"begin|end|[|{}%])"
)
_SUBSUP_BRACED_RE = re.compile(r"[A-Za-z0-9)\\\}\]][_^]\{[^}\n]+\}")
_BARE_TRIGGER_RE = re.compile(
    r"(?:" + _LATEX_CMD_RE.pattern + r"|" + _SUBSUP_BRACED_RE.pattern + r")"
)

_OCR_QUOTED_FORMULA_RE = re.compile(
    r"^((?:>\s*)*(?:[-*]\s+)?(?:Formula|Boxed formula|Condition(?:/definition)?|"
    r"Answer|Solution|Text(?: block)?)\s*:\s*)'(.+)'([.,;]?\s*)$",
    re.I,
)

_BLOCKQUOTE_PREFIX_RE = re.compile(r"^((?:>\s?)*)(.*)$")

_CURRENCY_UNIT_RE = re.compile(
    r"^\d[\d,]*(?:\.\d+)?\s*(?:/(?:kg|g|lb|ton|tonne|yr|year|mo|month|wk|week|"
    r"day|hr|hour|min|unit|item|piece|capita|person|user|req|token|kwh|mwh|"
    r"gb|tb|mb|barrel|bbl|acre|ha|sqm|sqft|liter|litre|gal)\b|"
    r"billion\b|million\b|trillion\b|thousand\b|per\b|"
    r"kg\b|ton\b|yr\b|year\b|month\b)",
    re.I,
)


def _split_frontmatter(text: str) -> tuple[str, str]:
    match = re.match(r"^---\n.*?\n---\n*", text, re.S)
    if not match:
        return "", text
    return text[:match.end()], text[match.end():]


def _stash_protected(text: str, *, keep_inline_math: bool = False,
                     bucket: list[str] | None = None
                     ) -> tuple[str, list[str]]:
    """Replace fenced code blocks, wikilinks, URLs, backtick spans, and
    optionally `$...$`/`$$...$$` with NUL tokens so rewrites skip them."""
    if bucket is None:
        bucket = []

    def _put(match: re.Match) -> str:
        bucket.append(match.group(0))
        return f"\x00PROT{len(bucket) - 1}\x00"

    # Preserve already-stashed tokens verbatim when re-stashing.
    out = text
    # Protect fenced code blocks (including inside `> ` blockquotes).
    out = re.sub(
        r"(?:^|\n)(?:>\s*)*```[^\n]*\n(?:.*?\n)?(?:>\s*)*```(?=\n|$)",
        _put,
        out,
        flags=re.S,
    )
    if keep_inline_math:
        out = re.sub(r"\$\$.*?\$\$", _put, out, flags=re.S)
    # Protect inline backticks, wikilinks, markdown links, bare URLs
    out = re.sub(r"`[^`\n]+`", _put, out)
    out = re.sub(r"!?\[\[[^\]\n]+\]\]", _put, out)
    out = re.sub(r"\[[^\]\n]+\]\([^\)\n]+\)", _put, out)
    out = re.sub(r"https?://\S+", _put, out)
    # Protect Windows drive paths (`C:\\text\\bin\\file`) from bare-LaTeX wrapping.
    out = re.sub(r"[A-Za-z]:\\[^\s\"'<>|]+", _put, out)
    if keep_inline_math:
        def _protect_line_math(line: str) -> str:
            res: list[str] = []
            pos = 0
            n = len(line)
            while pos < n:
                idx = line.find("$", pos)
                if idx == -1:
                    res.append(line[pos:])
                    break
                if idx > 0 and line[idx - 1] == "\\":
                    res.append(line[pos:idx + 1])
                    pos = idx + 1
                    continue
                if idx + 1 < n and line[idx + 1] == "$":
                    res.append(line[pos:idx + 2])
                    pos = idx + 2
                    continue
                end = idx + 1
                found = -1
                while end < n:
                    cand = line.find("$", end)
                    if cand == -1:
                        break
                    if line[cand - 1] == "\\":
                        end = cand + 1
                        continue
                    if cand + 1 < n and line[cand + 1] == "$":
                        end = cand + 2
                        continue
                    found = cand
                    break
                if found == -1:
                    res.append(line[pos:])
                    break
                res.append(line[pos:idx])
                span = line[idx:found + 1]
                bucket.append(span)
                res.append(f"\x00PROT{len(bucket) - 1}\x00")
                pos = found + 1
            return "".join(res)

        out = "\n".join(_protect_line_math(ln) for ln in out.split("\n"))
    return out, bucket


def _restore_protected(text: str, bucket: list[str], start: int = 0) -> str:
    for idx in range(len(bucket) - 1, start - 1, -1):
        text = text.replace(f"\x00PROT{idx}\x00", bucket[idx])
    return text


def _deindent_display_math(text: str) -> str:
    """Ensure `$$` display-math blocks never trigger 4-space CommonMark code."""
    lines = text.split("\n")
    out: list[str] = []
    in_dd = False
    prev_list = False
    for line in lines:
        m = _BLOCKQUOTE_PREFIX_RE.match(line)
        bq = m.group(1) if m else ""
        rest = m.group(2) if m else line
        # Normalize blockquote prefix to `> ` / `> > ` with single trailing space
        norm_bq = " ".join(">" for _ in range(bq.count(">")))
        if norm_bq:
            norm_bq += " "
        stripped = rest.lstrip(" \t")
        indent = len(rest) - len(stripped)
        has_dd = "$$" in rest.replace(r"\$", "")
        if indent and (stripped.startswith("$$") or (in_dd and indent >= 4)):
            if bq:
                out.append(norm_bq + stripped)
            else:
                out.append(("  " if prev_list else "") + stripped)
        else:
            out.append(line)
        if has_dd and rest.replace(r"\$", "").count("$$") % 2 == 1:
            in_dd = not in_dd
        prev_list = bool(re.match(r"^\s*(?:\d+\.|[-*])\s+", line))
    return "\n".join(out)


def _line_bq_prefix(text: str, pos: int) -> str:
    """Blockquote prefix (`> `, `> > `) at the start of `pos`'s line."""
    m = _BLOCKQUOTE_PREFIX_RE.match(text[text.rfind("\n", 0, pos) + 1:pos])
    return m.group(1) if m else ""


def _convert_latex_delimiters(text: str) -> str:
    """Convert Obsidian-unsupported `\\(...\\)` and `\\[...\\]` to `$...$`/`$$...$$`."""
    # Display \[ ... \] (possibly multi-line)
    def _repl_display(match: re.Match) -> str:
        inner = match.group(1).strip()
        # Escape bare currency $ inside converted display math
        inner = CURRENCY_RE.sub(lambda m: r"\$" + m.group(1), inner)
        if "\n" not in inner:
            return f"$${inner}$$"
        # Multi-line: keep the blockquote prefix on every emitted line so the
        # conversion never leaves an orphan `>` (or pushes text out of a callout).
        bq = _line_bq_prefix(match.string, match.start())
        rows = inner.split("\n")
        if not bq:
            return "$$\n" + "\n".join(rows) + "\n$$"
        rows = [re.sub(r"^(?:>\s?)*", "", row).rstrip() for row in rows]
        while rows and not rows[0].strip():
            rows.pop(0)
        while rows and not rows[-1].strip():
            rows.pop()
        return "$$\n" + "\n".join(
            (bq + row).rstrip() if row.strip() else bq.rstrip()
            for row in rows) + "\n" + bq + "$$"

    text = re.sub(r"\\\[(.+?)\\\]", _repl_display, text, flags=re.S)

    # Inline \( ... \)
    def _repl_inline(match: re.Match) -> str:
        inner = match.group(1).strip()
        inner = re.sub(r"\s*\n\s*", " ", inner)
        inner = CURRENCY_RE.sub(lambda m: r"\$" + m.group(1), inner)
        return f"${inner}$" if inner else ""

    text = re.sub(r"\\\((.+?)\\\)", _repl_inline, text, flags=re.S)
    return text


def _inline_bullet_double_dollar(text: str) -> str:
    """Convert inline `$$expr$$` embedded inside prose/bullet lines to `$expr$`."""
    out_lines: list[str] = []
    for line in text.split("\n"):
        m = _BLOCKQUOTE_PREFIX_RE.match(line)
        bq = m.group(1) if m else ""
        rest = m.group(2) if m else line
        stripped = rest.strip()
        if "$$" in stripped and not stripped.startswith("$$") and r"\begin{" not in stripped:
            # Replace balanced `$$...$$` inline segments on prose lines
            def _sub_inline_dd(mm: re.Match) -> str:
                inner = mm.group(1).strip()
                return f"${inner}$" if inner else ""

            rest = re.sub(r"\$\$([^$\n]+?)\$\$", _sub_inline_dd, rest)
            out_lines.append(bq + rest)
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


_PROSE_FUNCS = frozenset({
    "sin", "cos", "tan", "log", "ln", "exp", "min", "max", "sup", "inf",
    "lim", "arg", "det", "dim", "gcd", "mod", "bmod", "iid", "deg", "var",
    "cov", "corr", "std", "mse", "sgn", "sign",
})


def _find_balanced_math_end(s: str, start: int) -> int:
    """Scan a single contiguous bare-LaTeX span starting at `start` without
    crossing into plain English prose or PROT tokens."""
    n = len(s)
    i = start
    paren_depth = 0
    bracket_depth = 0
    brace_depth = 0
    while i < n:
        ch = s[i]
        if ch == "\x00":
            break
        if ch == "{":
            brace_depth += 1
            i += 1
            continue
        if ch == "}":
            if brace_depth > 0:
                brace_depth -= 1
                i += 1
                continue
            break
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
                i += 1
                continue
            break
        if ch == "[":
            bracket_depth += 1
            i += 1
            continue
        if ch == "]":
            if bracket_depth > 0:
                bracket_depth -= 1
                i += 1
                continue
            break
        if brace_depth > 0:
            i += 1
            continue
        # Outside `{...}`: check backslash escape / command
        if ch == "\\":
            i += 1
            if i < n and s[i].isalpha():
                while i < n and s[i].isalpha():
                    i += 1
            elif i < n:
                i += 1
            continue
        # Quotes: `'` is transpose ONLY if surrounded tightly by math chars or after `)` before math
        if ch == '"':
            break
        if ch == "'":
            prev_ch = s[i - 1] if i > start else ""
            next_ch = s[i + 1] if i + 1 < n else ""
            if (prev_ch.isalnum() or prev_ch in ")}") and (
                next_ch.isalnum() or next_ch in "()[]=+-*/\\^_,"
            ):
                i += 1
                continue
            break
        # Sentence/list trailing punctuation ends span when at depth 0
        if ch in ".?!;" and paren_depth == 0 and bracket_depth == 0:
            if ch == "." and i + 1 < n and s[i + 1].isdigit():
                i += 1
                continue
            break
        if ch == ":" and paren_depth == 0:
            break
        # Comma at top level continues ONLY if next non-space token is math
        if ch == "," and paren_depth == 0 and bracket_depth == 0:
            rest = s[i + 1:].lstrip(" ")
            if not rest or rest.startswith("\x00"):
                break
            m_next_w = re.match(r"([A-Za-z]{2,})(?![A-Za-z0-9_^\\])", rest)
            if m_next_w and m_next_w.group(1).lower() not in _PROSE_FUNCS:
                break
            if re.match(r"[A-Za-z]{2,}\b", rest):
                w = re.match(r"([A-Za-z]+)", rest).group(1)
                if w.lower() not in _PROSE_FUNCS and not rest[len(w):].startswith(("(", "_", "^")):
                    break
        if ch.isspace():
            if ch == "\n":
                break
            j = i
            while j < n and s[j] == " ":
                j += 1
            if j >= n or s[j] in "\x00.\n;?!\"":
                break
            rest = s[j:]
            # Stop before prose words (`and`, `for`, `in`, `where`, `with`, etc.) unless math call/sub
            mw = re.match(r"([A-Za-z]{2,})", rest)
            if mw:
                w = mw.group(1)
                after_w = rest[len(w):]
                if w.lower() not in _PROSE_FUNCS and not after_w.startswith(("(", "_", "^")):
                    break
                # Even single-letter English word (`a`, `is` caught above, `I`?) -> stop if followed by space + alpha
                if w.lower() == "or" and not after_w.startswith(("(", "_")):
                    break
            elif re.match(r"[A-Za-z](?=\s+[A-Za-z]{2,})", rest):
                # single English letter like `a` before another prose word (`a function`)
                next2 = re.match(r"[A-Za-z]\s+([A-Za-z]+)", rest).group(1)
                if next2.lower() not in _PROSE_FUNCS:
                    break
            i = j
            continue
        i += 1
    while i > start and s[i - 1].isspace():
        i -= 1
    return i


def _wrap_line_bare_math(line: str, bucket: list[str] | None = None) -> str:
    """Wrap un-delimited LaTeX runs in `$...$` without swallowing English prose."""
    if not _BARE_TRIGGER_RE.search(line):
        return line

    if bucket is None:
        bucket = []

    # 1. Handle `\begin{env}...\end{env}` single-line spans cleanly.
    def _wrap_env(mm: re.Match) -> str:
        prefix = mm.group(1) or ""
        return f"${prefix}{mm.group(2)}$"

    line = re.sub(
        r"([A-Za-z][A-Za-z0-9_']*'(?:[A-Za-z0-9_']+)?\s*=\s*|[A-Za-z0-9_]+\s*=\s*)?"
        r"(\\begin\{[a-zA-Z*]+\}.*?\\end\{[a-zA-Z*]+\})",
        _wrap_env,
        line,
    )

    # Re-protect any newly created $...$ spans before scanning remaining bare runs.
    if "$" in line:
        prot, bucket = _stash_protected(line, keep_inline_math=True, bucket=bucket)
        if not _BARE_TRIGGER_RE.search(prot):
            return prot
    else:
        prot = line

    # 2. Wrap maximal contiguous math expressions anchored on `_BARE_TRIGGER_RE`.
    out: list[str] = []
    idx = 0
    n = len(prot)
    while idx < n:
        trig = _BARE_TRIGGER_RE.search(prot, idx)
        if not trig:
            out.append(prot[idx:])
            break
        # Expand start left across tight math prefix (never crossing prose words, `:`, or bare integer counts)
        start = trig.start()
        while start > idx:
            sub = prot[idx:start]
            # Tight preceding symbol/paren/sub/operator directly touching `start`
            m_tight = re.search(
                r"(?:"
                r"(?:[A-Za-z][A-Za-z0-9_']*'(?:[A-Za-z0-9_']+)?|[A-Za-z0-9_]+(?:[_^](?:\{[^{}\n]*\}|[A-Za-z0-9]+))?|[0-9]+(?:\.[0-9]+)?|\)|\]|\})\s*[=<>+\-*/]\s*"
                r"|(?:\\(?:left|big|bigl)?|[A-Za-z0-9_'()\[\]+*/=<>|+-]+)$"
                r")$",
                sub,
            )
            if not m_tight:
                break
            chunk = m_tight.group(0)
            if "\x00" in chunk or ":" in chunk:
                break
            head = chunk.strip()
            # Stop if head is a multi-letter English word with no operators/math punctuation
            m_plain = re.match(r"^([A-Za-z]{2,})[\)\],;]*$", head)
            if m_plain and m_plain.group(1).lower() not in _PROSE_FUNCS:
                break
            # Do not cross unmatched opening `(` if it's preceded by prose space like `(45 \beta`
            if head.startswith("(") and head.count("(") > head.count(")"):
                # Keep `(` only if the math span actually closes it or looks like `(` math group
                break
            start = idx + m_tight.start()
            while start < trig.start() and prot[start].isspace():
                start += 1
            if start == trig.start():
                break

        end = _find_balanced_math_end(prot, start if start < trig.start() else trig.start())
        if end < trig.end():
            end = _find_balanced_math_end(prot, trig.start())
        expr = prot[start:end].strip()
        # Strip unmatched trailing `)` if we didn't open `(` inside expr
        while expr.endswith(")") and expr.count(")") > expr.count("("):
            expr = expr[:-1].rstrip()
            end -= 1
        if expr:
            out.append(prot[idx:start])
            out.append(f"${expr}$")
        else:
            out.append(prot[idx:end])
        idx = max(end, trig.end())

    return "".join(out)


def _wrap_bare_latex(text: str, bucket: list[str] | None = None) -> str:
    if bucket is None:
        bucket = []
    out_lines: list[str] = []
    in_dd = False
    for line in text.split("\n"):
        m = _BLOCKQUOTE_PREFIX_RE.match(line)
        bq = m.group(1) if m else ""
        rest = m.group(2) if m else line
        dd_cnt = rest.replace(r"\$", "").count("$$")
        if dd_cnt % 2 == 1:
            in_dd = not in_dd
            out_lines.append(line)
            continue
        if in_dd or dd_cnt >= 2:
            out_lines.append(line)
            continue

        # 1) Unwrap OCR single-quoted formula lines like `Formula: '\hat{\beta}_L = ...'`
        qm = _OCR_QUOTED_FORMULA_RE.match(line)
        if qm and _BARE_TRIGGER_RE.search(qm.group(2)):
            inner = qm.group(2).strip()
            if len(inner) >= 2 and inner.startswith("$") and inner.endswith("$"):
                inner = inner.strip("$").strip()
            prefix_word = ""
            if inner.lower().startswith("where "):
                prefix_word = inner[:6]
                inner = inner[6:].strip()
            trail = ""
            if inner.endswith((".", ",")) and not inner.endswith(r"\."):
                trail = inner[-1]
                inner = inner[:-1].rstrip()
            end_trail = trail + qm.group(3)
            out_lines.append(f"{qm.group(1)}{prefix_word}${inner}${end_trail}")
            continue

        # 2) Wrap bare LaTeX spans outside protected tokens / existing $...$
        prot, bucket = _stash_protected(rest, keep_inline_math=True, bucket=bucket)
        wrapped = _wrap_line_bare_math(prot, bucket=bucket)
        out_lines.append(bq + wrapped)
    return "\n".join(out_lines)


def _trim_inline_dollar_spaces(text: str) -> str:
    """Obsidian CommonMark ignores `$ x$` or `$x $`; trim adjacent inner spaces."""
    out_lines: list[str] = []
    in_dd = False
    in_code = False
    for line in text.split("\n"):
        if re.sub(r"^(?:>\s?)*", "", line).lstrip().startswith("```"):
            in_code = not in_code
            out_lines.append(line)
            continue
        if in_code:
            out_lines.append(line)
            continue
        no_esc = line.replace(r"\$", "")
        if no_esc.count("$$") % 2 == 1:
            in_dd = not in_dd
            out_lines.append(line)
            continue
        if in_dd or "$$" in no_esc:
            out_lines.append(line)
            continue

        def _fix_line(ln: str) -> str:
            res: list[str] = []
            pos = 0
            n = len(ln)
            while pos < n:
                idx = ln.find("$", pos)
                if idx == -1:
                    res.append(ln[pos:])
                    break
                if idx > 0 and ln[idx - 1] == "\\":
                    res.append(ln[pos:idx + 1])
                    pos = idx + 1
                    continue
                if idx + 1 < n and ln[idx + 1] == "$":
                    res.append(ln[pos:idx + 2])
                    pos = idx + 2
                    continue
                end = idx + 1
                found = -1
                while end < n:
                    cand = ln.find("$", end)
                    if cand == -1:
                        break
                    if ln[cand - 1] == "\\":
                        end = cand + 1
                        continue
                    if cand + 1 < n and ln[cand + 1] == "$":
                        end = cand + 2
                        continue
                    found = cand
                    break
                if found == -1:
                    res.append(ln[pos:])
                    break
                inner = ln[idx + 1:found]
                # Only trim spaces if it's real math (not `$50 and $60`,
                # `$5 per unit and $10`, nor any other currency prose).
                trimmed = inner.strip()
                currency = bool(CURRENCY_RE.match("$" + trimmed)) or bool(
                    re.search(r"\$\d[\d,.]*\s+(?:per|and|or|to|in)\b", inner))
                if (trimmed and trimmed != inner and not currency
                        and not re.match(r"^\d[\d,.]*\s+(?:and|or|to)\b", inner)):
                    res.append(ln[pos:idx] + f"${trimmed}$")
                else:
                    res.append(ln[pos:found + 1])
                pos = found + 1
            return "".join(res)

        out_lines.append(_fix_line(line))
    return "\n".join(out_lines)


def _fix_table_math_pipes(text: str) -> str:
    """Inside Markdown table rows, replace unescaped `|` inside `$...$` with `\\lvert...\\rvert` / `\\mid`."""
    out_lines: list[str] = []
    in_code = False
    for line in text.split("\n"):
        if re.sub(r"^(?:>\s?)*", "", line).lstrip().startswith("```"):
            in_code = not in_code
            out_lines.append(line)
            continue
        if in_code:
            out_lines.append(line)
            continue
        stripped = line.lstrip("> ").strip()
        if not (stripped.startswith("|") and "|" in stripped[1:]):
            out_lines.append(line)
            continue

        def _clean_math(m: re.Match) -> str:
            span = m.group(0)
            if "|" not in span:
                return span
            inner = span[1:-1]
            # Paired simple `|term|` -> `\lvert term \rvert`; everything else
            # (e.g. `P(A|B)`) is a relation -> `\mid`.
            inner = re.sub(r"(?<!\\)\|([^|\n()]+?)(?<!\\)\|",
                           r"\\lvert \1 \\rvert", inner)
            inner = re.sub(r"(?<!\\)\|", r" \\mid ", inner)
            inner = re.sub(r"\s{2,}", " ", inner).strip()
            return f"${inner}$"

        out_lines.append(re.sub(r"(?<!\\)\$(?!\$)([^$\n]+?)(?<!\\)\$(?!\$)", _clean_math, line))
    return "\n".join(out_lines)


def escape_currency_dollars(text: str) -> tuple[str, int]:
    """Escape bare currency like `$100/kg` or `$1000/month` outside code,
    display math, and balanced inline math spans."""
    blocks: list[str] = []

    def _stash(m: re.Match) -> str:
        blocks.append(m.group(0))
        return f"\x00MATHBLOCK{len(blocks) - 1}\x00"

    protected = re.sub(r"```.*?```", _stash, text, flags=re.S)
    protected = re.sub(r"\$\$.*?\$\$", _stash, protected, flags=re.S)

    count = 0
    out_lines: list[str] = []
    for line in protected.split("\n"):
        if "$" not in line:
            out_lines.append(line)
            continue

        # Hold balanced inline math spans (`$1.0$`, `$1/N$`, `$3,000$`,
        # `$1\text{ MSS}$`, `$\$300\text{ billion/year}$`) while leaving
        # non-math currency prose (`$5 per unit and $10`, `$100/kg ($200/ton)`)
        # exposed for escaping.
        held: list[str] = []

        def _hold(m: re.Match) -> str:
            inner = m.group(1)
            if inner[0].isspace() or inner[-1].isspace():
                return m.group(0)
            if _CURRENCY_UNIT_RE.match(inner) and not re.search(r"[\\^_=<>]", inner):
                return m.group(0)
            held.append(m.group(0))
            return f"\x00SPAN{len(held) - 1}\x00"

        stash_line = re.sub(r"(?<!\\)\$(?!\$)([^$\n]+?)(?<!\\)\$(?!\$)",
                            _hold, line)

        def _repl(m: re.Match) -> str:
            nonlocal count
            count += 1
            return r"\$" + m.group(1)

        fixed = CURRENCY_RE.sub(_repl, stash_line)
        for idx, span in enumerate(held):
            fixed = fixed.replace(f"\x00SPAN{idx}\x00", span)
        out_lines.append(fixed)

    restored = "\n".join(out_lines)
    for idx, blk in enumerate(blocks):
        restored = restored.replace(f"\x00MATHBLOCK{idx}\x00", blk)
    return restored, count


def sanitize_obsidian_markdown(text: str) -> str:
    """Normalize LaTeX delimiters, bare TeX, indented `$$`, table pipes, and currency."""
    if not text:
        return text
    fm, body = _split_frontmatter(text)
    prot, bkt = _stash_protected(body, keep_inline_math=False)
    outer_len = len(bkt)
    cleaned = _deindent_display_math(prot)
    cleaned = _convert_latex_delimiters(cleaned)
    cleaned = _inline_bullet_double_dollar(cleaned)
    cleaned = _wrap_bare_latex(cleaned, bucket=bkt)
    # Restore ONLY the inline-math tokens added by `_wrap_bare_latex`; code
    # spans, wikilinks, URLs and drive paths stay stashed until the very end.
    cleaned = _restore_protected(cleaned, bkt, start=outer_len)
    del bkt[outer_len:]
    cleaned = _trim_inline_dollar_spaces(cleaned)
    cleaned = _fix_table_math_pipes(cleaned)
    cleaned, _ = escape_currency_dollars(cleaned)
    cleaned = _restore_protected(cleaned, bkt)
    return fm + cleaned
