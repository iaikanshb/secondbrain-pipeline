"""Tests for the free-structure concept-note contract gate.

Covers each contract problem, and the placeholder scan's exemptions:
LaTeX argument groups and slide-verbatim protocol tokens (`<date>`,
`<CR><LF>`, "<file>" inside code spans, quotes, fenced blocks) are not
placeholders.
"""

import json
import os
import tempfile
import unittest

import verify_authored_contract as vac
from verify_authored_contract import PLACEHOLDER, check_note

VALID_BODY = (
    "> [!abstract] A concept\n"
    "\n"
    "Free-structure prose about the concept.\n"
    + ("word " * 80)
    + "\n\n## Sources\n"
    "- Lecture.pdf p.3\n")


class PlaceholderLatexTests(unittest.TestCase):
    """LaTeX argument groups must never count as template placeholders."""

    def test_frac_second_argument_not_flagged(self):
        self.assertFalse(PLACEHOLDER.search(
            r"$$\text{Grade} = \frac{88.25}{105} \times 100\%$$"))

    def test_script_arguments_not_flagged(self):
        self.assertFalse(PLACEHOLDER.search(
            r"$x^{12}$ and $a_{ij}$ appear in the sum."))

    def test_real_placeholder_still_flagged(self):
        self.assertTrue(PLACEHOLDER.search(
            "The {student_name} fills this in."))

    def test_numeric_brace_groups_are_set_notation(self):
        """A leading digit means a set/math group, never a template token:
        a slotted-ALOHA trace writes `slot 1: {1,2,3}; slot 4: {2}`."""
        self.assertFalse(PLACEHOLDER.search(
            "slot 1: {1,2,3}; slot 2: none; slot 3: {1,2}; slot 4: {2}"))


class ContractGateTests(unittest.TestCase):
    """check_note on staged proposals: each violation names its problem."""

    def setUp(self) -> None:
        self.area = tempfile.mkdtemp()
        self.pid = "T-000-000-prose"
        root = os.path.join(self.area, "stage", "proposals", self.pid)
        os.makedirs(root)
        with open(os.path.join(root, "manifest.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({"relative_path": "01-Notes/t.md"}, handle)
        self._stage(VALID_BODY)

    def _stage(self, body: str) -> None:
        path = os.path.join(self.area, "stage", "proposals", self.pid,
                            "proposal.md")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("---\ntitle: t\n---\n" + body)

    def _check(self) -> dict:
        return check_note(self.area, self.pid)

    def test_valid_body_passes(self):
        self.assertEqual(self._check()["problems"], [])

    def test_json_body_is_flagged(self):
        self._stage(json.dumps({"central_question": "q", "sources": []}))
        self.assertIn("the body is a JSON record, not prose",
                      self._check()["problems"])

    def test_missing_abstract_callout_is_flagged(self):
        self._stage(VALID_BODY.replace("> [!abstract] A concept\n", "", 1))
        self.assertEqual(self._check()["problems"],
                         ["missing [!abstract] callout"])

    def test_abstract_callout_is_case_insensitive(self):
        self._stage(VALID_BODY.replace("[!abstract]", "[!Abstract]", 1))
        self.assertEqual(self._check()["problems"], [])

    def test_missing_sources_heading_is_flagged(self):
        self._stage(VALID_BODY.replace("## Sources", "## References", 1))
        self.assertEqual(self._check()["problems"],
                         ["the note has no '## Sources' heading"])

    def test_short_note_is_flagged(self):
        self._stage(VALID_BODY.replace("word " * 80, "word " * 10, 1))
        self.assertEqual(self._check()["problems"], ["note is too short"])

    def test_missing_pdf_is_flagged(self):
        self._stage(VALID_BODY.replace("Lecture.pdf", "Lecture", 1))
        self.assertEqual(self._check()["problems"],
                         ["the note names no source document"])

    def test_real_placeholder_is_flagged(self):
        self._stage(VALID_BODY + "The {student_name} fills this in.\n")
        self.assertIn("a template placeholder is left in the body",
                      self._check()["problems"])

    def test_protocol_tokens_in_verbatim_spans_pass(self):
        """Slide-verbatim protocol tokens inside code spans, quotes and
        fenced blocks are not placeholders; outside them they are caught."""
        body = ("The client sends `If-modified-since: <date>` and the "
                "server ends data with `<CR><LF>.<CR><LF>`; the server "
                "answers with \"<file>\".\n\n"
                "```\nGET /index HTTP/1.1\nIf-modified-since: <date>\n```\n\n"
                + ("word " * 80)
                + "\n\n## Sources\n- Lecture.pdf p.3\n")
        self._stage("> [!abstract] A concept\n" + body)
        result = self._check()
        self.assertEqual(result["problems"], [])
        # the same token OUTSIDE a verbatim span is caught
        self._stage("> [!abstract] A concept\n" + body.replace(
            "`If-modified-since: <date>`", "sets the header to <date>", 1))
        self.assertEqual(self._check()["problems"],
                         ["a template placeholder is left in the body"])


if __name__ == "__main__":
    unittest.main()


class HtmlTagPlaceholders(unittest.TestCase):
    def test_benign_html_tags_are_not_placeholders(self):
        # free-structure concept notes use <br> in tables and <sub>/<sup>
        # in math -- these are content, not template leftovers
        body = ("| case | action |\n|---|---|\n| a <br> b | c <sub>1</sub> "
                "<strong>x</strong> |")
        stripped = vac._without_verbatim_spans(body)
        self.assertIsNone(vac.PLACEHOLDER.search(stripped))

    def test_real_placeholders_still_fail(self):
        for leftover in ("fill <name> here", "value {title}", "[TODO]"):
            stripped = vac._without_verbatim_spans(leftover)
            self.assertIsNotNone(vac.PLACEHOLDER.search(stripped), leftover)
