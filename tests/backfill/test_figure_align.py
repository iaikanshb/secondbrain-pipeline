import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import backfill.figure_align as fa

SHA = "sha256:" + "a" * 64
T = {1: "Input Port Queuing and Head-of-the-Line (HOL) Blocking",
     2: "Output Port Queuing, Drop Policies, and Scheduling",
     3: "Output port queuing and buffer overflow",
     6: "Packet Scheduling: Overview and FCFS",
     7: "Priority Scheduling Policy and Packet Service Order",
     8: "Scheduling policies: round robin",
     9: "Scheduling policies: weighted fair queueing (WFQ)"}
PAGES = {f"{SHA}:p{n:06d}": {"title": t} for n, t in T.items()}


def fig(n, cap):
    return {"page_id": f"{SHA}:p{n:06d}", "caption": cap}


class AlignTest(unittest.TestCase):
    def test_shifted_scheduling_captions_realign(self):
        got = fa.align([
            fig(3, "Head-of-Line (HOL) blocking in input-queued switches when output ports contend."),
            fig(7, "FIFO packet scheduling and departure timeline under varying arrival times."),
            fig(8, "Priority scheduling architecture: incoming packets classified into distinct queues."),
            fig(9, "Round-robin / Weighted Fair Queuing (WFQ) multiplexing across classified queues."),
        ], PAGES)
        self.assertEqual([int(f["page_id"][-6:]) for f in got], [1, 6, 7, 9])

    def test_correct_figures_untouched(self):
        figs = [fig(1, "HOL blocking at input ports"),
                fig(9, "Weighted fair queueing (WFQ) weights")]
        self.assertEqual(fa.align(figs, PAGES), figs)


class CurationTest(unittest.TestCase):
    """A caption must not be moved onto a slide that only talks about it."""

    CAPTION = ("DGP flow chain showing how real-world physical processes "
               "generate observed data")

    def setUp(self):
        self.area = tempfile.mkdtemp()
        _dump(os.path.join(self.area, "syllabus-manifest.json"), {
            "concepts": [{"concept_id": "zz", "canonical_title": "Z",
                          "assigned_slide_ids": [f"{SHA}:p000001",
                                                 f"{SHA}:p000002"]}]})
        self.cur = {"zz": {"figures": [dict(fig(1, self.CAPTION),
                                             importance="essential")]}}

    def _records(self, second_page_has_a_figure):
        return [{"page_id": f"{SHA}:p000001",
                 "title": "Engineering Analogy: DGP Perspective vs Model-Based",
                 "figure_observations": [{"axes": "the chain"}]},
                {"page_id": f"{SHA}:p000002",
                 "title": "Distinction Between Data Generation and DGP",
                 "figure_observations": [{"regions": "a box"}]
                 if second_page_has_a_figure else []}]

    def test_text_slide_is_not_a_move_target(self):
        self.assertEqual(fa.align_curation(self.area, self.cur,
                                           records=self._records(False)), {})
        self.assertEqual(self.cur["zz"]["figures"][0]["page_id"],
                         f"{SHA}:p000001")

    def test_a_figure_slide_is_a_move_target(self):
        moved = fa.align_curation(self.area, self.cur, records=self._records(True))
        self.assertEqual(moved, {"zz": [(f"{SHA}:p000001", f"{SHA}:p000002")]})
        self.assertEqual(self.cur["zz"]["figures"][0]["page_id"],
                         f"{SHA}:p000002")


@mock.patch("backfill.integrate_figures._embed_name")
class MainTest(unittest.TestCase):
    """--apply must never leave the curation ahead of the note."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.area = os.path.join(self.tmp, "v2-concepts-ZZ")
        self.notes = os.path.join(self.tmp, "vault", "01-Notes")
        os.makedirs(self.area)
        os.makedirs(self.notes)
        self.cur_path = os.path.join(self.area, "figure-curation.json")
        self.receipt = os.path.join(self.area, "figure-align.json")
        _dump(os.path.join(self.area, "syllabus-manifest.json"), {
            "course": "ZZ", "generated": "2026-01-01T00:00:00Z",
            "concepts": [{"concept_id": "zz", "canonical_title": "Z",
                          "assigned_slide_ids": []}]})
        _dump(self.cur_path, {"zz": {"figures": [fig(1, "old caption")]}})
        self.note = os.path.join(self.notes, "Z.md")
        with open(self.note, "w", encoding="utf-8") as handle:
            handle.write("---\nconcept_id: zz\n---\n\n"
                         "> [!figure]- old caption\n> ![[D-p001.png]]\n")
        self.move = {"zz": [(f"{SHA}:p000001", f"{SHA}:p000002")]}

    def _names(self, _vault, page_id, _decks):
        return {f"{SHA}:p000001": "D-p001.png",
                f"{SHA}:p000002": "D-p002.png"}.get(page_id, "")

    def _align(self, _area, cur, _records=None):
        """align_curation's contract: move the pages in place, return what
        moved (main persists `cur` itself, so a bare return value is not
        enough to reproduce the real call)."""
        for cid, changes in self.move.items():
            for old, new in changes:
                for figure in cur[cid]["figures"]:
                    if figure["page_id"] == old:
                        figure["page_id"] = new
        return self.move

    def _run(self, *extra):
        """Drive main() with the move list and the page names stubbed out.

        main() imports integrate_figures under its flat module name; mapping
        that name onto the module this suite imported keeps the mock and the
        code under test pointing at one object.
        """
        import backfill.integrate_figures as inf
        with mock.patch.dict(sys.modules, {"integrate_figures": inf}), \
                mock.patch.object(inf, "_embed_name", side_effect=self._names), \
                mock.patch.object(fa, "align_curation", side_effect=self._align), \
                mock.patch.object(fa, "_ensure_render", return_value="D-p002.png"):
            return fa.main([self.area, os.path.join(self.tmp, "vault"),
                            *extra])

    def test_applied_move_swaps_the_embed_and_lands_in_the_receipt(self, _names):
        self.assertEqual(self._run("--apply"), 0)
        with open(self.note, encoding="utf-8") as handle:
            self.assertIn("![[D-p002.png]]", handle.read())
        with open(self.cur_path, encoding="utf-8") as handle:
            self.assertEqual(_page(json.load(handle)), f"{SHA}:p000002")
        with open(self.receipt, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["zz"][0]["to"], f"{SHA}:p000002")

    def test_unresolvable_move_keeps_the_curation_with_the_note(self, _names):
        with open(self.note, "w", encoding="utf-8") as handle:
            handle.write("---\nconcept_id: zz\n---\n\n> ![[SOMETHING-ELSE.png]]\n")
        self.assertEqual(self._run("--apply"), 0)
        with open(self.cur_path, encoding="utf-8") as handle:
            self.assertEqual(_page(json.load(handle)), f"{SHA}:p000001")
        with open(self.receipt, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {})

    def test_superseded_area_is_refused(self, _names):
        newer = os.path.join(self.tmp, "v2-concepts-ZZ-20260102")
        os.makedirs(newer)
        _dump(os.path.join(newer, "syllabus-manifest.json"),
              {"course": "ZZ", "generated": "2026-01-02T00:00:00Z"})
        self.assertEqual(self._run("--apply"), 2)
        with open(self.cur_path, encoding="utf-8") as handle:
            self.assertEqual(_page(json.load(handle)), f"{SHA}:p000001")


def _dump(path, payload):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)


def _page(cur):
    return cur["zz"]["figures"][0]["page_id"]


if __name__ == "__main__":
    unittest.main()
