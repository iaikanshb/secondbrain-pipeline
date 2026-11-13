"""Regression tests for the placeholder check's LaTeX handling.

Confirmed live: every "template placeholder" contract failure on the CMM
run was a LaTeX argument group ({105} after \frac{88.25}{, {12} after ^,
{ij} after _) -- the gate had a 100% false-positive rate on math-bearing
notes.
"""

import unittest

from verify_authored_contract import PLACEHOLDER


class PlaceholderLatexTests(unittest.TestCase):
    """LaTeX argument groups must never count as template placeholders."""

    def _body(self, extra: str) -> str:
        return ("## Central question\nq\n## Explanation\ne\n## Figures\nf\n"
                "## Worked example\nw\n## Where each source item went\ng\n"
                "## Sources\nX.pdf\n" + extra)

    def test_frac_second_argument_not_flagged(self):
        self.assertFalse(PLACEHOLDER.search(
            self._body(r"$$\text{Grade} = \frac{88.25}{105} \times 100\%$$")))

    def test_script_arguments_not_flagged(self):
        self.assertFalse(PLACEHOLDER.search(
            self._body(r"$x^{12}$ and $a_{ij}$ appear in the sum.")))

    def test_real_placeholder_still_flagged(self):
        self.assertTrue(PLACEHOLDER.search(
            self._body("The {student_name} fills this in.")))


if __name__ == "__main__":
    unittest.main()


def test_protocol_angle_bracket_notation_is_not_a_placeholder(self):
    """Slide-verbatim protocol tokens (`<date>`, `<CR><LF>`, "<file>")
    carried in code spans or quotes are not template placeholders."""
    import tempfile, os
    area = tempfile.mkdtemp()
    pid = "T-000-000-prose"
    root = os.path.join(area, "stage", "proposals", pid)
    os.makedirs(root)
    json.dump({"relative_path": "01-Notes/t.md"}, open(
        os.path.join(root, "manifest.json"), "w"))
    body = ("## Central question\nq\n\n## Explanation\nThe client sends "
            "`If-modified-since: <date>` and the server ends data with "
            "`<CR><LF>.<CR><LF>`; the server answers with \"<file>\". "
            + ("word " * 80)
            + "\n\n## Figures\nnone\n\n## Worked example\nx\n\n"
            "## Where each source item went\nall\n\n## Sources\n"
            "- Lecture.pdf p.3\n")
    open(os.path.join(root, "proposal.md"), "w").write(
        "---\ntitle: t\n---\n" + body)
    from verify_authored_contract import check_note
    result = check_note(area, pid)
    self.assertEqual([p for p in result["problems"]
                      if "placeholder" in p], [])
    # a REAL placeholder outside verbatim spans is still caught
    body2 = body.replace("`If-modified-since: <date>`",
                         "sets the header to <date>")
    open(os.path.join(root, "proposal.md"), "w").write(
        "---\ntitle: t\n---\n" + body2)
    result = check_note(area, pid)
    self.assertIn("a template placeholder is left in the body",
                  result["problems"])
