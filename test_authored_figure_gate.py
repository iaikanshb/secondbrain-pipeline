"""Offline tests for the deterministic figure gates.

Fixture-only: temporary directories, no real stage, no network, no model.
They cover the shared figure-content predicate in merge_topic_proposals
and the way both verify_authored gates use it.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import merge_topic_proposals as mtp
import verify_authored_destinations as dest
import verify_authored_figures as figures

FM = "---\ntitle: t\n---\n"


def _stage(tmp: str, base: str, record_json: str, note_body: str) -> None:
    os.makedirs(os.path.join(tmp, "stage", "proposals", base))
    with open(os.path.join(tmp, "stage", "proposals", base,
                           "proposal.md"), "w", encoding="utf-8") as h:
        h.write(FM + record_json + "\n")
    os.makedirs(os.path.join(tmp, "stage", "proposals", base + "-prose"))
    with open(os.path.join(tmp, "stage", "proposals", base + "-prose",
                           "proposal.md"), "w", encoding="utf-8") as h:
        h.write(FM + note_body + "\n")


def _rec(observations: list[str]) -> str:
    """A minimal analysis-record body for the given observations."""
    return '{"page_id": "p", "figure_observations": [' + \
        ", ".join(observations) + ']}'


EMPTY = '{"page_id": "p", "axes": [], "curves_or_objects": [], ' \
        '"regions": [], "labels": []}'
REAL = '{"page_id": "p", "axes": ["x"], "curves_or_objects": [], ' \
       '"regions": [], "labels": ["L5", "Gait"]}'


class PredicateTests(unittest.TestCase):
    def test_empty_observation_is_not_a_figure(self) -> None:
        self.assertFalse(mtp.figure_carries_content({}))
        self.assertFalse(mtp.figure_carries_content(
            {"page_id": "p", "axes": [], "curves_or_objects": [],
             "regions": [], "labels": []}))

    def test_plain_string_counts_as_content(self) -> None:
        self.assertTrue(mtp.figure_carries_content("a bar chart"))
        self.assertFalse(mtp.figure_carries_content("   "))

    def test_each_label_shape_counts_as_content(self) -> None:
        shapes = [
            {"labels": ["Gait", "Limping"]},
            {"labels": [{"label": "POz"}, {"label": "Cz"}]},
            {"labels": [{"label_text": "Invasive Methodologies",
                         "location": "Center"}]},
            {"labels": [{"description": "Title 'Population Coding'"}]},
            {"labels": ["['Neuron activation', 'Monkey does action']"]},
            {"curves_or_objects": [{"description": "four traces",
                                    "label": "panels (a), (b)"}]},
            {"regions": [{"description": "upper plot", "type": "graph"}]},
            {"axes": [{"axis": "time (ms)", "units": "ms"}]},
        ]
        for shape in shapes:
            self.assertTrue(mtp.figure_carries_content(shape), shape)

    def test_deck_number_is_not_a_figure(self) -> None:
        # a slide's own number is not a figure, however it is recorded
        for shape in ({"labels": [{"text": "L7"}]},
                      {"labels": [{"label": "L6"}]},
                      {"labels": [{"description":
                                   "The alphanumeric label 'L6' centered "
                                   "on the page."}]},
                      {"labels": [{"text": "Lecture 3"}]}):
            self.assertFalse(mtp.figure_carries_content(shape), shape)

    def test_label_texts_are_flattened(self) -> None:
        self.assertEqual(
            mtp.figure_label_texts({"labels": ["L5", {"label": "POz"},
                                               {"text": "L7"},
                                               {"label_text": "IM",
                                                "location": "Center"}],
                                    "curves_or_objects": [
                                        {"label": "panels (a), (b)"}]}),
            ["POz", "IM", "panels (a), (b)"])
        self.assertEqual(mtp.figure_label_texts("a bar chart"),
                         ["a bar chart"])

    def test_a_caption_is_named_by_most_of_its_words(self) -> None:
        # the record sometimes stores a sentence where a label belongs
        caption = ("Two images: left shows a face and eye-tracking scanpaths "
                   "with URL 'https://en.wikipedia.org/wiki/Saccade'; right "
                   "shows a blurred urban scene depicting motion/retinal "
                   "smearing.")
        self.assertTrue(mtp.figure_label_named(
            "the left image shows a face and eye-tracking scanpaths labelled "
            "with the url; the right image shows a blurred urban scene "
            "depicting motion/retinal smearing", caption))
        self.assertFalse(mtp.figure_label_named("figures a bar chart", caption))
        # a short label must be written as it is
        self.assertTrue(mtp.figure_label_named("the gait cycle", "Gait"))
        self.assertFalse(mtp.figure_label_named("the walking cycle", "Gait"))


class GateTests(unittest.TestCase):
    def _run(self, tmp: str):
        figures.AREA = tmp
        dest.AREA = tmp
        return {"figures": figures.run(area=tmp),
                "destinations": dest.run(area=tmp)}

    def test_empty_observation_is_not_a_defect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _stage(tmp, "CMM-x", _rec([EMPTY]),
                   "## Figures\n\nThis page carries no figure.\n\n"
                   "## Where each source item went\n\n- none\n")
            reports = self._run(tmp)
            self.assertEqual(reports["figures"]["failing"], 0)
            self.assertEqual(reports["destinations"]["failing"], 0)

    def test_real_figure_with_unnamed_label_still_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _stage(tmp, "CMM-x", _rec([REAL]),
                   "## Figures\n\nThe figure shows the data.\n\n"
                   "## Where each source item went\n\n- one artefact\n")
            reports = self._run(tmp)
            self.assertEqual(reports["figures"]["failing"], 1)
            with open(os.path.join(tmp, "authored-figures.json"),
                      encoding="utf-8") as h:
                detail = json.load(h)["detail"]
            self.assertTrue(detail[0]["problems"])
            self.assertEqual(reports["destinations"]["failing"], 0)

    def test_label_shape_is_matched_case_insensitively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _stage(tmp, "CMM-x",
                   _rec(['{"labels": [{"label_text": '
                         '"Invasive Methodologies"}]}']),
                   "## Figures\n\nSee invasive methodologies chart.\n\n"
                   "## Where each source item went\n\n- one artefact\n")
            reports = self._run(tmp)
            self.assertEqual(reports["figures"]["failing"], 0)

    def test_destination_expected_items_ignores_empty_observations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _stage(tmp, "CMM-x", _rec([EMPTY, REAL]),
                   "## Where each source item went\n\n- one artefact\n")
            reports = self._run(tmp)
            self.assertEqual(reports["destinations"]["failing"], 0)
            with open(os.path.join(tmp, "authored-destinations.json"),
                      encoding="utf-8") as h:
                detail = json.load(h)["detail"]
            self.assertEqual(detail[0]["expected_items"], 1)

    def test_a_denial_with_an_aside_still_fails(self) -> None:
        # the parenthetical explains the denial, it does not describe a figure
        with tempfile.TemporaryDirectory() as tmp:
            _stage(tmp, "CMM-x", _rec([REAL]),
                   "## Figures\n\nThis page carries no figure. (The visual "
                   "elements observed consist of the slide labels.)\n\n"
                   "## Where each source item went\n\n- one artefact\n")
            self.assertEqual(self._run(tmp)["figures"]["failing"], 1)

    def test_a_merged_note_denies_only_the_pages_without_a_figure(self) -> None:
        # denying one page while describing another is not a contradiction
        with tempfile.TemporaryDirectory() as tmp:
            _stage(tmp, "CMM-x", _rec([REAL, EMPTY]),
                   "## Figures\n\n"
                   "- **Figure 1 (p029):** the gait chart, labelled Gait.\n"
                   "- **Figure 2 (p030):** This page carries no figure.\n\n"
                   "## Where each source item went\n\n- one artefact\n")
            self.assertEqual(self._run(tmp)["figures"]["failing"], 0)

    def test_missing_sections_still_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _stage(tmp, "CMM-x", _rec([REAL]), "## Explanation\n\nbody\n")
            reports = self._run(tmp)
            self.assertEqual(reports["figures"]["failing"], 1)
            self.assertEqual(reports["destinations"]["failing"], 1)


if __name__ == "__main__":
    unittest.main()
