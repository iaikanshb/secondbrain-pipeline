"""Offline tests for the deterministic cheat-sheet builder."""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import backfill.build_cheat_sheets as cs  # noqa: E402


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _note(vault: str, name: str, course: str, title: str,
          abstract: str, formula: str, trap: str,
          heading: str) -> None:
    _write(os.path.join(vault, "01-Notes", f"{name}.md"), "\n".join([
        "---", f"title: {title}", "course: " + course, "tags: [concept]",
        "---", "", "> [!abstract]", f"> {abstract}", "",
        f"$${formula}$$", "", f"> [!danger] Trap", f"> {trap}", "",
        f"## {heading}", "Body text.", "", "## Sources", "- deck.pdf p.1",
        "",
    ]))


LLM_BODY = """```markdown
---
title: malicious
---
# CN Cheat Sheet

## Master Comparison Tables
| A | B |
|---|---|
| x | y |

## Formula & Threshold Quick-Reference
$$T = \\frac{MSS}{RTT\\sqrt{L}}$$

## Top Exam Traps & Decision Rules
- Use [[Alpha Note]]; never [[Fake Note]].
- [[Missing Note|fallback text]] stays readable.

## Concept Quick-Links
- [[Alpha Note]] · [[Beta Note]]
```
"""


class CheatSheetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="cheat-sheet-")
        self.vault = os.path.join(self.tmp, "vault")
        _note(self.vault, "Alpha Note", "CN", "Alpha Note",
              "Alpha abstraction for ethernet.", "x = 1", "Never invert x",
              "Alpha mechanism")
        _note(self.vault, "Beta Note", "CN", "Beta Note",
              "Beta abstraction for tcp.", "y = 2", "Never invert y",
              "Beta mechanism")
        _note(self.vault, "Other Course", "BDA", "Other Course",
              "Not in CN.", "z = 3", "irrelevant", "Other")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_digest_reads_only_matching_course_notes(self):
        digest = cs.course_digest(self.vault, "CN")
        self.assertEqual([n["basename"] for n in digest["notes"]],
                         ["Alpha Note", "Beta Note"])
        alpha = digest["notes"][0]
        self.assertEqual(alpha["title"], "Alpha Note")
        self.assertIn("Alpha abstraction", alpha["abstract"])
        self.assertIn("x = 1", alpha["formulas"])
        self.assertIn("Never invert x", alpha["pitfalls"])
        self.assertIn("Alpha mechanism", alpha["headings"])

    def test_generation_caches_and_strips_hallucinated_links(self):
        calls = []

        def fake_llm(prompt, course):
            calls.append((prompt, course))
            self.assertIn("Alpha Note", prompt)
            return LLM_BODY

        result = cs.generate_cheat_sheet(self.vault, "CN", llm_fn=fake_llm)
        self.assertEqual(len(calls), 1)
        self.assertTrue(os.path.exists(os.path.join(
            self.vault, "05-MOCs", ".cache", "CN-cheatsheet.md")))
        target = os.path.join(self.vault, "05-MOCs", "CN Cheat Sheet.md")
        self.assertTrue(os.path.exists(target))
        text = open(target, encoding="utf-8").read()
        self.assertNotIn("```", text)
        self.assertNotIn("---\ntitle: malicious", text)
        self.assertIn("[[Alpha Note]]", text)
        self.assertNotIn("[[Fake Note]]", text)
        self.assertNotIn("[[Missing Note", text)
        self.assertIn("fallback text", text)
        for heading in cs.SECTIONS:
            self.assertIn(f"## {heading}", text)

        # Zero dangling wikilinks: every target is a real note basename.
        valid = cs.valid_note_basenames(self.vault)
        targets = re.findall(r"\[\[([^\]|#]+)", text)
        self.assertTrue(targets)
        self.assertEqual([t for t in targets if t.strip() not in valid], [])

    def test_second_run_uses_cache_and_force_recalls(self):
        calls = []

        def fake_llm(prompt, course):
            calls.append(course)
            return LLM_BODY

        first = cs.generate_cheat_sheet(self.vault, "CN", llm_fn=fake_llm)
        second = cs.generate_cheat_sheet(self.vault, "CN", llm_fn=fake_llm)
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(calls, ["CN"])
        forced = cs.generate_cheat_sheet(self.vault, "CN", llm_fn=fake_llm,
                                         force=True)
        self.assertFalse(forced["cached"])
        self.assertEqual(calls, ["CN", "CN"])

    def test_frontmatter_is_clean_and_validated(self):
        result = cs.generate_cheat_sheet(
            self.vault, "CN", llm_fn=lambda prompt, course: LLM_BODY)
        fm = cs.validate_frontmatter(result["text"], "CN")
        self.assertEqual(fm, {
            "title": "CN Cheat Sheet", "type": "moc", "course": "CN",
            "tags": ["moc", "cheat-sheet"], "status": "clean"})
        self.assertTrue(result["text"].startswith(
            "---\ntitle: CN Cheat Sheet\ntype: moc\ncourse: CN\n"))
        with self.assertRaises(ValueError):
            cs.validate_frontmatter(result["text"], "BDA")

    def test_missing_section_is_restored(self):
        body = "## Master Comparison Tables\n\nonly one"
        text = cs.render_cheat_sheet("CN", body, {"Alpha Note"})
        for heading in cs.SECTIONS:
            self.assertIn(f"## {heading}", text)


if __name__ == "__main__":
    unittest.main()
