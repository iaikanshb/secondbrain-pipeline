"""Slice 1 regression: currency escaping, bare-body drill splitting, and
idempotent note upgrades for backfill/upgrade_vault_ux.py.

Fully offline: every note fixture is written to a TemporaryDirectory. The real
EVS vault at /tmp/sb-vault-test is only ever read (never mutated).
"""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (REPO, os.path.join(REPO, "backfill")):
    if p not in sys.path:
        sys.path.insert(0, p)

import upgrade_vault_ux as u  # noqa: E402

TEST_VAULT = Path("/tmp/sb-vault-test")

# Two REAL vault lines carrying the only 4 currency amounts in 01-Notes.
REAL_HOTSPOTS = (
    "   * High-value targets: Elephant tusks (ivory fetching up to $100/kg), "
    "leopard fur coats (fetching up to $100,000 in destinations like Japan), "
    "and rare live specimens (e.g., the Brazilian hyacinth macaw fetching up "
    "to $10,000)."
)
REAL_DEFOREST = (
    "4. **Industrial Raw Materials & Timber Extraction:** The international "
    "timber trade exceeds **US $40 billion per year**."
)


class CurrencyEscapeTests(unittest.TestCase):
    def test_real_evs_lines_escape_exactly_four_amounts(self):
        text = REAL_HOTSPOTS + "\n" + REAL_DEFOREST + "\n"
        out, n = u._escape_currency_dollars(text)
        self.assertEqual(n, 4)
        self.assertEqual(out, text
                         .replace("$100/kg", r"\$100/kg")
                         .replace("$100,000", r"\$100,000")
                         .replace("$10,000", r"\$10,000")
                         .replace("$40 billion", r"\$40 billion"))
        self.assertNotIn("\n$", out)  # no bare currency `$` left at line start
        self.assertEqual(out.count("\\$"), 4)

    def test_inline_latex_math_openers_untouched(self):
        latex = (r"$1\text{ MSS}$ growth, $6\text{CO}_2$ emissions, "
                 r"$9 + 1 = 10$ exactly, and $\ge 0.5\%$ of the total.")
        out, n = u._escape_currency_dollars(latex)
        self.assertEqual(n, 0)
        self.assertEqual(out, latex)

    def test_display_math_block_untouched(self):
        math = "$$\nE = mc^2 + $100 + $250\n$$\n"
        out, n = u._escape_currency_dollars(math)
        self.assertEqual((out, n), (math, 0))

    def test_fenced_code_block_untouched(self):
        code = "```bash\necho $10000 > /dev/null\n```\n"
        out, n = u._escape_currency_dollars(code)
        self.assertEqual((out, n), (code, 0))

    def test_preescaped_currency_math_is_not_double_escaped(self):
        line = r"Damage worth $\$300\text{ billion/year}$ was reported."
        out, n = u._escape_currency_dollars(line)
        self.assertEqual((out, n), (line, 0))

    def test_odd_dollar_parity_line_escapes_only_currency(self):
        line = "Let $x = 5$ and the fee is $100."
        out, n = u._escape_currency_dollars(line)
        self.assertEqual(n, 1)
        self.assertEqual(out, r"Let $x = 5$ and the fee is \$100.")

    def test_balanced_math_line_is_left_alone(self):
        line = "Rates scale as $5$ and $20$ per unit."
        out, n = u._escape_currency_dollars(line)
        self.assertEqual((out, n), (line, 0))


class DrillSplitTests(unittest.TestCase):
    def _split(self, *lines):
        block = list(lines)
        return u._split_drill_callout(block), block

    def test_prefixed_drill_with_bold_solution(self):
        out, block = self._split(
            "> [!example]- Drill (collapsed) -- rates",
            "> A car travels 120 km in 2 h.",
            ">",
            "> **Solution:** 60 km/h.",
        )
        self.assertNotEqual(out, block)
        self.assertEqual(out[0], "> [!example] Drill — rates")
        self.assertIn("> > [!tip]- Solution", out)
        self.assertIn("> > 60 km/h.", out)
        self.assertNotIn("> > **Solution:** 60 km/h.", out)

    def test_star_solution_header_is_fully_stripped(self):
        out, _ = self._split(
            "> [!example]- Drill", "> Compute x.", "> *Solution:* x = 4")
        self.assertEqual(out[-2:], ["> > [!tip]- Solution", "> > x = 4"])

    def test_solution_star_colon_no_leak(self):
        out, _ = self._split(
            "> [!example]- Drill", "> Q?", "> **Solution**: because.")
        self.assertEqual(out[-1], "> > because.")
        self.assertNotIn(":", out[-1])
        self.assertNotIn("*", out[-1])

    def test_step_by_step_evaluation_header(self):
        out, _ = self._split(
            "> [!example]- Drill", "> Q?", "> **Step-by-step evaluation:**",
            "> Step 1: ok.")
        self.assertEqual(out[-2:], ["> > [!tip]- Solution", "> > Step 1: ok."])
        self.assertFalse(any("Step-by-step evaluation" in ln for ln in out))

    def test_dash_bullet_solution_marker(self):
        out, _ = self._split(
            "> [!example]- Drill", "> Q?", "> - **Solution:** Add a bit.")
        self.assertIn("> > [!tip]- Solution", out)
        self.assertEqual(out[-1], "> > Add a bit.")

    def test_answer_marker(self):
        out, _ = self._split(
            "> [!example]- Drill", "> Q?", "> **Answer:** 42")
        self.assertEqual(out[-1], "> > 42")

    def test_no_solution_marker_keeps_body_without_fake_tip(self):
        out, block = self._split(
            "> [!example]- Drill (constructed)", "> Trace the values.",
            "> Step A -> 1.", "> Step B -> 2.")
        self.assertNotIn("> > [!tip]- Solution", out)
        self.assertEqual(out[0], "> [!example] Drill (constructed)")
        self.assertEqual(out[1:], ["> Trace the values.",
                                   "> Step A -> 1.",
                                   "> Step B -> 2."])
        self.assertNotEqual(out, block)

    def test_already_upgraded_drill_is_untouched(self):
        block = ["> [!example]- Drill", "> Q?", ">", "> > [!tip]- Solution",
                 "> > A."]
        self.assertEqual(u._split_drill_callout(block), block)

    def test_bare_body_drill_is_collected_and_converted(self):
        lines = [
            "> [!example]- Drill (collapsed) -- EVS worked example",
            "**Problem:** compute H.",
            "1. Sum terms.",
            "",
            "**Solution:** H = 1.07.",
            "",
            "## Sources",
            "- (none)",
        ]
        end, block = u._collect_callout(lines, 0)
        self.assertEqual(end, 5)  # blank line after the body is not consumed
        self.assertEqual(block[0], lines[0])
        self.assertTrue(all(ln.startswith(">") for ln in block))
        self.assertIn("> **Solution:** H = 1.07.", block)
        self.assertNotIn("> ## Sources", block)
        out = u._split_drill_callout(block)
        self.assertIn("> > [!tip]- Solution", out)
        self.assertIn("> > H = 1.07.", out)
        self.assertEqual(out[0], "> [!example] Drill — EVS worked example")

    def test_bare_body_drill_stops_at_next_callout_and_rule(self):
        lines = [
            "> [!example]- Drill",
            "**Problem:** q?",
            "> [!info]- Coverage -- 2 pages",
            "> a · b",
            "---",
        ]
        end, block = u._collect_callout(lines, 0)
        self.assertEqual(end, 2)
        self.assertEqual(block, [lines[0], "> **Problem:** q?"])

    def test_quoted_drill_not_extended(self):
        lines = ["> [!example]- Drill", "> Body.", "", "Tail prose."]
        end, block = u._collect_callout(lines, 0)
        self.assertEqual(end, 2)
        self.assertEqual(block, lines[:2])


NOTE_FIXTURE = """---
title: Test Note
type: note
course: EVS
status: clean
---

> [!question]- Recall primer
> What is the main driver?
>
> It is habitat loss.

> [!example]- Drill (collapsed) -- real problem
**Problem:** A reserve loses 30% cover worth $100/kg.
Global timber trade exceeds US $40 billion per year.

**Solution:** Recover the buffer.

## Sources
"""


class UpgradeNoteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name)
        for d in ("01-Notes", "02-Resources", "05-MOCs", "04-Practice"):
            (self.vault / d).mkdir(parents=True, exist_ok=True)
        self.note = self.vault / "01-Notes" / "Test Note.md"
        self.note.write_text(NOTE_FIXTURE, encoding="utf-8")

    def test_recall_split_sources_restoration_and_idempotency(self):
        first = u.upgrade_note(self.note, self.vault)
        self.assertTrue(first["changed"])
        text = self.note.read_text(encoding="utf-8")
        # Recall spoiler removed, answer nested and collapsed.
        self.assertNotIn("[!question]-", text)
        self.assertIn("> [!question] Recall check", text)
        self.assertIn("> > [!success]- Answer", text)
        # Drill split with the solution marker cleanly stripped.
        self.assertIn("> > [!tip]- Solution", text)
        self.assertIn("> > Recover the buffer.", text)
        self.assertNotIn("**Solution:**", text)
        # Currency escaped, `## Sources` restored exactly once.
        self.assertIn(r"\$100/kg", text)
        self.assertIn(r"\$40 billion", text)
        self.assertEqual(text.count("## Sources"), 1)
        self.assertIn("mastery: 0", text)

        second = u.upgrade_note(self.note, self.vault)
        self.assertFalse(second["changed"], "upgrade_note must be idempotent")
        self.assertEqual(self.note.read_text(encoding="utf-8"), text)

    def test_no_solution_drill_upgraded_once_without_fake_tip(self):
        self.note.write_text(NOTE_FIXTURE.replace(
            "**Solution:** Recover the buffer.", "Trace: 30% -> recover."),
            encoding="utf-8")
        u.upgrade_note(self.note, self.vault)
        text = self.note.read_text(encoding="utf-8")
        self.assertNotIn("[!example]-", text)
        self.assertIn("> [!example] Drill — real problem", text)
        self.assertNotIn("[!tip]-", text)
        self.assertIn("> Trace: 30% -> recover.", text)
        self.assertFalse(u.upgrade_note(self.note, self.vault)["changed"])

    def test_study_plan_links_exam_bank_and_cheat_sheet(self):
        (self.vault / "04-Practice" / "EVS Exam Bank.md").write_text("x")
        (self.vault / "05-MOCs" / "EVS Cheat Sheet.md").write_text("x")
        out = self.vault / "05-MOCs" / "EVS Study Plan.md"
        u.build_sessionized_study_plan("EVS", [], {}, out)
        text = out.read_text(encoding="utf-8")
        self.assertIn("[[EVS Exam Bank]]", text)
        self.assertIn("[[EVS Cheat Sheet]]", text)

    def test_study_plan_omits_missing_links(self):
        out = self.vault / "05-MOCs" / "EVS Study Plan.md"
        u.build_sessionized_study_plan("EVS", [], {}, out)
        text = out.read_text(encoding="utf-8")
        self.assertNotIn("Exam Bank", text)
        self.assertNotIn("Cheat Sheet", text)

    def test_mixed_drills_skips_injected_ocr_blocks_and_fixes_latex(self):
        body = (
            "> [!question] Recall check\n> Q?\n>\n> > [!success]- Answer\n> > A.\n\n"
            "<!-- exam-bank: ib-123 -->\n"
            "> [!example] [INBUILT: EML Slide 3] ([[EML.pdf#page=3|EML p.3]])\n"
            "> Diagram: confusing OCR dump\n>\n> > [!tip]- Solution\n> > Worked solution is on the lecture slide.\n\n"
            "> [!example] Drill — Matrix\n"
            "> Compute A_{2\\times 2} with \\(x = 1\\).\n>\n"
            "> > [!tip]- Solution\n"
            "> >      $$x = 1$$\n"
        )
        recall, drill = u._extract_qa_and_drill(body)
        self.assertIsNotNone(recall)
        self.assertIsNotNone(drill)
        self.assertEqual(drill[0], "Drill — Matrix")
        md_out = self.vault / "04-Practice" / "EVS Mixed Drills.md"
        u.build_mixed_drills(
            "EVS",
            [{"note_basename": "Test Note", "canonical_title": "Test Note"}],
            {"Test Note": drill},
            md_out,
        )
        mixed = md_out.read_text(encoding="utf-8")
        self.assertNotIn("confusing OCR dump", mixed)
        self.assertIn("$A_{2\\times 2}$", mixed)
        self.assertIn("$x = 1$", mixed)
        self.assertNotIn("> >      $$", mixed)

    def test_obsidian_hygiene_fixes_table_pipes_inline_dd_and_code_blocks(self):
        import obsidian_hygiene as oh
        raw = (
            "---\ntitle: t\n---\n\n"
            "| Estimator | Penalty |\n|---|---|\n"
            "| Adaptive | $\\lambda \\sum_{j=1}^p w_j |\\beta_j|$ |\n\n"
            "- DNS record: $$\\text{(Name, Type)}$$.\n"
            "     $$K_A^+ = R$$\n"
            "```bash\necho $1000 $ not math $\n```\n"
        )
        cleaned = oh.sanitize_obsidian_markdown(raw)
        self.assertIn(r"\lvert \beta_j \rvert", cleaned)
        self.assertIn("$\\text{(Name, Type)}$", cleaned)
        self.assertIn("\n  $$K_A^+ = R$$\n", cleaned)
        self.assertIn("echo $1000 $ not math $", cleaned)
        self.assertEqual(cleaned, oh.sanitize_obsidian_markdown(cleaned))


@unittest.skipUnless(TEST_VAULT.is_dir(), "test vault not present")
class ReadOnlyRealVaultTests(unittest.TestCase):
    """Read-only assertions against /tmp/sb-vault-test (never mutated)."""

    def _notes(self):
        return sorted((TEST_VAULT / "01-Notes").glob("*.md"))

    def test_currency_dry_run_is_four_escapes_and_zero_math_corruption(self):
        total = 0
        per_file = {}
        latex_openers = 0
        corrupted = []
        for note in self._notes():
            raw = note.read_text(encoding="utf-8")
            out, n = u._escape_currency_dollars(raw)
            if n:
                per_file[note.name] = n
            total += n
            escaped_starts = set()
            offset = 0
            for line in raw.split("\n"):
                if len(re.findall(r"(?<!\\)\$", line)) % 2:
                    for m in u._CURRENCY_RE.finditer(line):
                        escaped_starts.add(offset + m.start())
                offset += len(line) + 1
            for m in re.finditer(r"(?<!\\)\$(?=\d)", raw):
                if m.start() not in escaped_starts:
                    latex_openers += 1
                    if out[m.start():m.start() + 2] == "\\$":
                        corrupted.append((note.name, raw[m.start():m.start() + 16]))
            self.assertEqual(len(out) - len(raw), n)
        self.assertEqual(total, 4)
        self.assertEqual(per_file, {
            "Biodiversity Hotspots, Extinction Threats, and Wildlife "
            "Conflicts.md": 3,
            "Deforestation Causes, Mining, and River Valley Dam Impacts.md": 1,
        })
        self.assertEqual(corrupted, [])
        self.assertGreater(latex_openers, 600)  # ~702 inline math `$<digit>` openers

    def test_drill_dry_run_splits_the_bare_body_drills(self):
        bare = split = 0
        for note in self._notes():
            lines = note.read_text(encoding="utf-8").splitlines()
            i = 0
            while i < len(lines):
                if re.match(r"^>\s*\[!example\]-", lines[i], re.I):
                    end, block = u._collect_callout(lines, i)
                    if not (i + 1 < len(lines) and lines[i + 1].startswith(">")):
                        bare += 1
                    if any("[!tip]-" in ln for ln in u._split_drill_callout(block)):
                        split += 1
                    i = end
                    continue
                i += 1
        self.assertEqual(bare, 44)
        self.assertGreaterEqual(split, 90)  # 94 with the widened marker regex
class HygieneSurgicalFixTests(unittest.TestCase):
    def test_even_currency_count_line_is_still_escaped(self):
        line = "It costs $5 per unit and $10 per box."
        out, n = u._escape_currency_dollars(line)
        self.assertEqual(n, 2)
        self.assertEqual(out, r"It costs \$5 per unit and \$10 per box.")
        # Valid numeric/fractional inline math must NEVER be escaped as currency.
        math_line = (
            "Near $1.0$, around $3,000$, ratio $1/N$, pair ($1,u$), "
            "window $1, 1, 1, 0, 1$, rate $0.10$, and cost $100/kg ($200/ton)."
        )
        out2, n2 = u._escape_currency_dollars(math_line)
        self.assertEqual(n2, 2)
        self.assertIn("$1.0$", out2)
        self.assertIn("$3,000$", out2)
        self.assertIn("$1/N$", out2)
        self.assertIn("($1,u$)", out2)
        self.assertIn("$1, 1, 1, 0, 1$", out2)
        self.assertIn("$0.10$", out2)
        self.assertIn(r"\$100/kg (\$200/ton)", out2)

    def test_inline_code_wikilink_and_windows_path_survive_sanitize(self):
        import obsidian_hygiene as oh
        raw = ("Run `echo $100/kg` and `$ x $` now.\n"
               "See [[$5 note]] at C:\\text\\bin\\file.\n")
        cleaned = oh.sanitize_obsidian_markdown(raw)
        self.assertIn("`echo $100/kg`", cleaned)
        self.assertIn("`$ x $`", cleaned)
        self.assertIn("[[$5 note]]", cleaned)
        self.assertIn(r"C:\text\bin\file", cleaned)
        self.assertEqual(cleaned, oh.sanitize_obsidian_markdown(cleaned))

    def test_table_math_pipes_convert_paired_and_mid(self):
        import obsidian_hygiene as oh
        raw = ("| a | $\\|x\\| + |y|$ |\n"
               "| b | $P(A|B) \\cdot P(C|D)$ |\n")
        cleaned = oh.sanitize_obsidian_markdown(raw)
        self.assertIn(r"$\|x\| + \lvert y \rvert$", cleaned)
        self.assertIn(r"$P(A \mid B) \cdot P(C \mid D)$", cleaned)

    def test_multiline_display_math_inside_blockquote(self):
        import obsidian_hygiene as oh
        raw = "> [!note] Step\n> \\[\n> E = mc^2\n> \\]\n"
        cleaned = oh.sanitize_obsidian_markdown(raw)
        self.assertIn("> $$\n> E = mc^2\n> $$", cleaned)
        self.assertEqual(cleaned, oh.sanitize_obsidian_markdown(cleaned))

    def test_deindent_display_math_in_list_and_nested_callout(self):
        import obsidian_hygiene as oh
        self.assertEqual(oh._deindent_display_math("- item\n     $$x = 1$$"),
                         "- item\n  $$x = 1$$")
        self.assertEqual(oh._deindent_display_math("> >     $$E = mc^2$$"),
                         "> > $$E = mc^2$$")
        self.assertEqual(oh._deindent_display_math("$$y$$"), "$$y$$")


class AreaSelectionTests(unittest.TestCase):
    def test_area_for_orders_dates_and_isolates_prefix(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        names = ("v2-concepts-CN", "v2-concepts-CN-20261127",
                 "v2-concepts-CN-20261127b",
                 "v2-concepts-CN-20261128-hotfix",
                 "v2-concepts-CNX-20270101",
                 "v2-concepts-CNEXTRA-20270101")
        for name in names:
            (root / name).mkdir()
            (root / name / "syllabus-manifest.json").write_text(
                "{}", encoding="utf-8")
        old = u.STATE_ROOT
        u.STATE_ROOT = root
        try:
            for expected in ("v2-concepts-CN-20261128-hotfix",
                             "v2-concepts-CN-20261127b",
                             "v2-concepts-CN-20261127",
                             "v2-concepts-CN"):
                self.assertEqual(u._area_for("CN").name, expected)
                (root / expected / "syllabus-manifest.json").unlink()
        finally:
            u.STATE_ROOT = old


if __name__ == "__main__":
    unittest.main()
