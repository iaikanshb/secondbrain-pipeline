#!/usr/bin/env python3
"""Regression tests for the deterministic figure tidy pass.

The CN repair shipped two bugs that these tests pin:
  * a dropped block advanced the cursor past everything before it, which
    deleted the head of three notes (frontmatter and all);
  * a second copy of the same image inside one callout was kept.
"""
from __future__ import annotations

import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

import backfill.integrate_figures as integrate_figures  # noqa: E402

NOTE = """---
title: Demo
course: CN
concept_id: demo
---

> [!info] Coverage -- 2 pages: D.pdf p.1 D.pdf p.2

> [!abstract]
The concept.

> [!figure]- Same caption written twice by two passes.
> ![[D-p001.png]]

> [!figure]- Same caption written twice by two passes.
> ![[D-p001.png]]
> !D-p001.png
- A bullet that must survive.

> [!danger] Trap
> body line

## Sources
- D.pdf p.1
"""


class TidyFigures(unittest.TestCase):
    def test_head_is_preserved(self):
        out = integrate_figures.tidy_figures(NOTE)
        self.assertTrue(out.startswith("---\ntitle: Demo\n"))
        self.assertIn("> [!abstract]\nThe concept.", out)
        self.assertIn("## Sources", out)

    def test_duplicates_collapse_to_one_block(self):
        out = integrate_figures.tidy_figures(NOTE)
        self.assertEqual(out.count("> [!figure]"), 1)
        self.assertEqual(out.count("![[D-p001.png]]"), 1)

    def test_mangled_embed_is_repaired(self):
        text = NOTE.replace("> ![[D-p001.png]]\n\n> [!figure]- Same caption "
                            "written twice by two passes.\n> ![[D-p001.png]]\n",
                            "")
        out = integrate_figures.tidy_figures(text)
        self.assertIn("> ![[D-p001.png]]", out)
        self.assertNotIn("> !D-p001.png", out)

    def test_body_after_a_figure_block_survives(self):
        out = integrate_figures.tidy_figures(NOTE)
        self.assertIn("- A bullet that must survive.", out)
        self.assertIn("> [!danger] Trap", out)

    def test_idempotent(self):
        once = integrate_figures.tidy_figures(NOTE)
        self.assertEqual(once, integrate_figures.tidy_figures(once))

    def test_prose_glued_to_an_embed_returns_to_the_body(self):
        """A block inserted mid-sentence left the rest of the paragraph on
        the embed's line (26 lines in the CN notes)."""
        text = ("---\ntitle: Demo\n---\n\n"
                "> [!figure]- Priority scheduling\n"
                "> ![[D-p001.png]] The scheduler always serves the highest "
                "priority queue.\n"
                "- Next bullet.\n")
        out = integrate_figures.tidy_figures(text)
        self.assertIn("> ![[D-p001.png]]\n", out)
        self.assertNotIn("![[D-p001.png]] The scheduler", out)
        self.assertIn("The scheduler always serves the highest priority "
                      "queue.", out)
        self.assertIn("- Next bullet.", out)
        self.assertEqual(out, integrate_figures.tidy_figures(out))


if __name__ == "__main__":
    unittest.main()
