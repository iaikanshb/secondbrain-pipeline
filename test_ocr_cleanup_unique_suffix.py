"""Offline test: OCR cleanup must not delete a unique suffix.

Runs the real ``glm_ocr.cleanup`` on synthetic bodies: no model call, no
endpoint, no network, no live-vault or frozen-checkout access, no install.

The cleanup cut everything after a verified repeated BLOCK.  On a page that
merely CONTAINS a repeated block -- the mirrored diagram labels recorded in
commit 8cfb2f9 -- that silently deleted the unique content after the
repetition.  A degeneration repeats the same block to the very end; only
that case may be cut.
"""
import unittest

import glm_ocr


MIRRORED_A = "ACK mirrored label on the diagram edge of the slide"
MIRRORED_B = "another mirrored label pair repeated by the figure layout"


class CleanupUniqueSuffixTests(unittest.TestCase):
    def test_mirrored_label_block_keeps_the_unique_suffix(self):
        unique = "A unique conclusion line that must survive the cleanup."
        body = "\n".join([MIRRORED_A, MIRRORED_B, MIRRORED_A, MIRRORED_B,
                          unique, ""])
        text, reasons, raw = glm_ocr.cleanup(body)
        self.assertIn(unique, text)
        self.assertIn(MIRRORED_A, text)
        self.assertIsNotNone(raw, "a non-destructive cleanup keeps the raw output")
        self.assertTrue(any("unique suffix" in reason for reason in reasons),
                        reasons)

    def test_a_pure_repetition_loop_is_still_cut(self):
        head = "Unique opening paragraph of the transcribed page. " * 5
        block = [MIRRORED_A, MIRRORED_B]
        body = "\n".join([head] + block + block + [""])
        text, reasons, raw = glm_ocr.cleanup(body)
        self.assertIsNotNone(raw)
        self.assertTrue(any("loop-cut applied" in reason for reason in reasons),
                        reasons)
        # the repeated tail is gone, the unique head survived
        self.assertTrue(text.startswith("Unique opening paragraph"))
        self.assertEqual(text.count(MIRRORED_A), 1)

    def test_a_single_repeated_line_never_cuts(self):
        heading = "Chapter 3: Estimation Theory Background"
        body = (f"{heading}\nFirst unique paragraph about variance estimation.\n"
                f"{heading}\nLater unique content that must survive cleanup.\n")
        text, reasons, raw = glm_ocr.cleanup(body)
        self.assertIn("Later unique content", text)
        self.assertIsNone(raw)
        self.assertEqual(reasons, [])


if __name__ == "__main__":
    unittest.main()
