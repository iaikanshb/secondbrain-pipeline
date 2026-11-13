"""Offline tests for proposal_merge (union + semantic-dedup merge step).

All stdlib unittest; no model calls, no network, no vault or stage writes.
Run (from repo root):
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest test_proposal_merge -v
"""

import unittest

from proposal_merge import merge_competing, semantic_dedup


def build_doc(title: str, sources: list[str], body: str) -> str:
    """A normal proposal/base markdown document for merge tests."""
    front = ["---", f"title: {title}", "type: note", "source:"]
    front += [f"- {s}" for s in sources]
    front += ["status: clean", "---", ""]
    return "\n".join(front) + body


def normalized_lines(text: str) -> list[str]:
    return [" ".join(line.split()) for line in text.splitlines()]


class UnionAndDedupTests(unittest.TestCase):
    def setUp(self):
        self.base = build_doc(
            "Timing Problem",
            ["CMM_L2.pdf"],
            "Base paragraph one.\n\nBase paragraph two.",
        )
        self.prop_a = {
            "source_doc": "CMM_L3.pdf",
            "text": build_doc(
                "Timing Problem",
                ["CMM_L3.pdf"],
                "Base paragraph one.\n\n"
                "Added prose about spoonerisms.\n\n"
                "Added prose about coarticulation.",
            ),
            "frontmatter_sources": ["CMM_L3.pdf"],
        }
        self.prop_b = {
            "source_doc": "CMM_L4.pdf",
            "text": build_doc(
                "Timing Problem",
                ["CMM_L4.pdf"],
                "Base paragraph one.\n\n"
                "Added prose about motor buffers.",
            ),
            "frontmatter_sources": ["CMM_L4.pdf"],
        }

    def test_union_keeps_all_distinct_lines_from_both(self):
        result = merge_competing(self.base, [self.prop_a, self.prop_b])
        self.assertEqual(result["mode"], "fallback")
        for line in (
            "Added prose about spoonerisms.",
            "Added prose about coarticulation.",
            "Added prose about motor buffers.",
            "Base paragraph one.",
            "Base paragraph two.",
        ):
            self.assertIn(line, result["text"])

    def test_near_duplicate_lines_deduplicated_exactly_once(self):
        prop_b_dup = {
            "source_doc": "CMM_L4.pdf",
            "text": build_doc(
                "Timing Problem",
                ["CMM_L4.pdf"],
                "Base paragraph one.\n\n"
                "Added prose about  spoonerisms.\n",
            ),
            "frontmatter_sources": ["CMM_L4.pdf"],
        }
        result = merge_competing(self.base, [self.prop_a, prop_b_dup])
        hits = normalized_lines(result["text"]).count(
            "Added prose about spoonerisms."
        )
        self.assertEqual(
            hits, 1, "near-duplicate line must appear exactly once"
        )

    def test_sources_union_cites_every_contributing_lecture(self):
        result = merge_competing(self.base, [self.prop_a, self.prop_b])
        self.assertEqual(
            result["sources"], ["CMM_L2.pdf", "CMM_L3.pdf", "CMM_L4.pdf"]
        )
        for source in result["sources"]:
            self.assertIn(f"- {source}", result["text"])

    def test_proposal_frontmatter_does_not_leak_into_body(self):
        result = merge_competing(self.base, [self.prop_a, self.prop_b])
        self.assertNotIn("status: clean\n\n", result["text"])
        body = result["text"].split("---", 2)[-1]
        self.assertNotIn("- action-slips", body)
        self.assertNotIn("type: note", body)


class FallbackModeTests(unittest.TestCase):
    def setUp(self):
        self.base = build_doc("Timing Problem", [], "Shared base paragraph.")
        self.prop_a = {
            "source_doc": "CMM_L3.pdf",
            "text": build_doc(
                "Timing Problem", [], "Shared base paragraph.\n\nAlpha line."
            ),
            "frontmatter_sources": ["CMM_L3.pdf"],
        }
        self.prop_b = {
            "source_doc": "CMM_L4.pdf",
            "text": build_doc(
                "Timing Problem", [], "Shared base paragraph.\n\nBeta line."
            ),
            "frontmatter_sources": ["CMM_L4.pdf"],
        }
        self.proposals = [self.prop_a, self.prop_b]

    def test_merge_fn_none_uses_labeled_sections_with_zero_loss(self):
        result = merge_competing(self.base, self.proposals, merge_fn=None)
        self.assertEqual(result["mode"], "fallback")
        self.assertIn("## From CMM_L3.pdf", result["text"])
        self.assertIn("## From CMM_L4.pdf", result["text"])
        for line in ("Shared base paragraph.", "Alpha line.", "Beta line."):
            self.assertIn(line, result["text"])

    def test_merge_fn_returning_none_triggers_fallback(self):
        result = merge_competing(
            self.base, self.proposals, merge_fn=lambda a, b: None
        )
        self.assertEqual(result["mode"], "fallback")
        self.assertIn("Alpha line.", result["text"])
        self.assertIn("Beta line.", result["text"])

    def test_merge_fn_returning_malformed_triggers_fallback(self):
        for bad in (42, ["not", "a", "string"], {"text": "nope"}):
            with self.subTest(bad=bad):
                result = merge_competing(
                    self.base, self.proposals, merge_fn=lambda a, b, bad=bad: bad
                )
                self.assertEqual(result["mode"], "fallback")
                self.assertIn("Alpha line.", result["text"])

    def test_merge_fn_raising_triggers_fallback(self):
        def boom(a, b):
            raise RuntimeError("offline test explosion")

        result = merge_competing(self.base, self.proposals, merge_fn=boom)
        self.assertEqual(result["mode"], "fallback")
        self.assertIn("## From CMM_L3.pdf", result["text"])
        self.assertIn("## From CMM_L4.pdf", result["text"])
        self.assertIn("Alpha line.", result["text"])
        self.assertIn("Beta line.", result["text"])


class SemanticModeTests(unittest.TestCase):
    def test_successful_merge_fn_produces_semantic_mode(self):
        base = build_doc("Timing Problem", [], "Shared base paragraph.")
        prop_a = {
            "source_doc": "CMM_L3.pdf",
            "text": build_doc(
                "Timing Problem", [], "Shared base paragraph.\n\nAlpha line."
            ),
            "frontmatter_sources": ["CMM_L3.pdf"],
        }
        prop_b = {
            "source_doc": "CMM_L4.pdf",
            "text": build_doc(
                "Timing Problem", [], "Shared base paragraph.\n\nBeta line."
            ),
            "frontmatter_sources": ["CMM_L4.pdf"],
        }

        def joiner(a, b):
            return a + "\n" + b

        result = merge_competing(base, [prop_a, prop_b], merge_fn=joiner)
        self.assertEqual(result["mode"], "semantic")
        self.assertIn("Alpha line.", result["text"])
        self.assertIn("Beta line.", result["text"])
        self.assertNotIn("## From ", result["text"])
        self.assertEqual(result["sources"], ["CMM_L3.pdf", "CMM_L4.pdf"])

    def test_semantic_dedup_none_for_no_merge_fn(self):
        self.assertIsNone(semantic_dedup([{"source_doc": "x", "lines": ["a"]}]))

    def test_semantic_dedup_folds_sections_left_to_right(self):
        sections = [
            {"source_doc": "A.pdf", "lines": ["one", "two"]},
            {"source_doc": "B.pdf", "lines": ["three"]},
        ]
        result = semantic_dedup(sections, merge_fn=lambda a, b: f"{a}|{b}")
        self.assertEqual(
            result, {"mode": "semantic", "lines": ["one", "two|three"]}
        )


class DeterminismTests(unittest.TestCase):
    def test_same_inputs_byte_identical_output(self):
        base = build_doc("Timing Problem", [], "Shared base paragraph.")
        proposals = [
            {
                "source_doc": "CMM_L3.pdf",
                "text": build_doc(
                    "Timing Problem",
                    [],
                    "Shared base paragraph.\n\nAlpha line.\n\nMore alpha.",
                ),
                "frontmatter_sources": ["CMM_L3.pdf"],
            },
            {
                "source_doc": "CMM_L4.pdf",
                "text": build_doc(
                    "Timing Problem",
                    [],
                    "Shared base paragraph.\n\nBeta line.",
                ),
                "frontmatter_sources": ["CMM_L4.pdf"],
            },
        ]
        first = merge_competing(base, proposals)
        second = merge_competing(base, proposals)
        self.assertEqual(first, second)
        third = merge_competing(base, proposals, merge_fn=lambda a, b: a)
        fourth = merge_competing(base, proposals, merge_fn=lambda a, b: a)
        self.assertEqual(third, fourth)
        self.assertEqual(third["mode"], "semantic")


class FailLoudTests(unittest.TestCase):
    def setUp(self):
        self.base = build_doc("Timing Problem", [], "Base body.")
        self.proposal = {
            "source_doc": "CMM_L3.pdf",
            "text": build_doc("Timing Problem", [], "Base body.\n\nExtra."),
            "frontmatter_sources": ["CMM_L3.pdf"],
        }

    def test_empty_proposals_raises(self):
        with self.assertRaises(ValueError):
            merge_competing(self.base, [])

    def test_single_proposal_raises(self):
        with self.assertRaises(ValueError):
            merge_competing(self.base, [self.proposal])

    def test_malformed_proposal_dicts_raise(self):
        with self.assertRaises(ValueError):
            merge_competing(self.base, [self.proposal, {"source_doc": "x"}])
        with self.assertRaises(ValueError):
            merge_competing(self.base, [self.proposal, "not a dict"])  # type: ignore[arg-type]
        bad_text = dict(self.proposal, text=42)
        with self.assertRaises(ValueError):
            merge_competing(self.base, [self.proposal, bad_text])
        bad_sources = dict(self.proposal, frontmatter_sources="CMM_L3.pdf")
        with self.assertRaises(ValueError):
            merge_competing(self.base, [self.proposal, bad_sources])

    def test_non_string_base_raises(self):
        with self.assertRaises(ValueError):
            merge_competing(None, [self.proposal, self.proposal])  # type: ignore[arg-type]


class RealConflictShapeTests(unittest.TestCase):
    """Replica of the real CMM_L3 vs CMM_L4 conflict (no identical lines)."""

    def test_real_conflict_shape_union_and_citation(self):
        base = build_doc(
            "The Sequencing and Timing Problem",
            ["CMM_L3.pdf", "CMM_L4.pdf"],
            "## Sequencing, timing, and coarticulation\n\n"
            "Complex actions require components to occur in the right order "
            "and at the right times.\n\n"
            "## Sources\n\n"
            "- [[CMM_L3.pdf#page=26|CMM_L3.pdf, PDF pp. 26, 27]]\n"
            "- [[CMM_L4.pdf#page=6|CMM_L4.pdf, PDF pp. 6, 7]]",
        )
        prop_l3 = {
            "source_doc": "CMM_L3.pdf",
            "frontmatter_sources": ["CMM_L3.pdf", "CMM_L4.pdf"],
            "text": build_doc(
                "The Sequencing and Timing Problem",
                ["CMM_L3.pdf", "CMM_L4.pdf"],
                "## Sequencing, timing, and coarticulation\n\n"
                "### Errors in Sequencing and Timing\n\n"
                "- **Spoonerisms**: sounds interchanged between words.\n"
                "- **Action Slips**: unintended motor action mid-routine.\n",
            ),
        }
        prop_l4 = {
            "source_doc": "CMM_L4.pdf",
            "frontmatter_sources": ["CMM_L3.pdf", "CMM_L4.pdf"],
            "text": build_doc(
                "The Sequencing and Timing Problem",
                ["CMM_L3.pdf", "CMM_L4.pdf"],
                "## Sequencing, timing, and coarticulation\n\n"
                "### Errors as Window into Control\n\n"
                "- **Spoonerisms**: assembled in advance in a parallel "
                "motor buffer.\n"
                "- **Action Slips**: automated sequence overrides the goal.\n",
            ),
        }
        result = merge_competing(base, [prop_l3, prop_l4])
        self.assertEqual(result["sources"], ["CMM_L3.pdf", "CMM_L4.pdf"])
        self.assertEqual(result["mode"], "fallback")
        for line in (
            "### Errors in Sequencing and Timing",
            "### Errors as Window into Control",
            "- **Spoonerisms**: sounds interchanged between words.",
            "- **Spoonerisms**: assembled in advance in a parallel motor "
            "buffer.",
            "## Sources",
        ):
            self.assertIn(line, result["text"])
        # base frontmatter fields kept verbatim; source list unioned once
        self.assertTrue(result["text"].startswith(
            "---\ntitle: The Sequencing and Timing Problem\ntype: note\n"
            "source:\n- CMM_L3.pdf\n- CMM_L4.pdf\n"
        ))
        hits = normalized_lines(result["text"]).count("source:")
        self.assertEqual(hits, 1, "frontmatter source list must appear once")


if __name__ == "__main__":
    unittest.main()
