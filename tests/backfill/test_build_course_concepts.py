"""Offline integration test of the concept driver: real seeding, real
staging, injected provider touchpoints (spine/author/assess/repair/
publish) -- zero model calls. Verifies the glue: coverage gate, winners,
gates, supersede, study plan."""
import json
import os
import shutil
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)

import backfill.build_course_concepts as drv  # noqa: E402
import build_spine  # noqa: E402

BODY = """> [!abstract]
Reliable delivery retransmits lost or corrupted segments so a channel
that drops data still delivers a correct byte stream in order.

> [!question]- What exactly does a checksum prove?
That the segment is intact as sent -- nothing about delivery.

## Core mechanism
Sequence numbers, timers, ACKs and retransmission: the sender retransmits
on timeout or duplicate ACKs; the receiver discards corruption and
reorders nothing. This is the machinery every later transport trick
builds on (inferred).

> [!danger] Confusing loss with corruption
Corruption is detected per segment; loss only by timeout.

> [!example]- Drill (collapsed)
Adapted from the tutorial set: compute the window after three losses.
Marked (constructed).
"""


def _source_area(tmp: str) -> tuple[str, list[str]]:
    src = os.path.join(tmp, "v2-course-TN")
    os.makedirs(os.path.join(src, "stage", "proposals"))
    sources = []
    ids = []
    for deck_index in range(2):
        sha = f"{deck_index:08d}" + "9" * 56
        deck = f"TN_L{deck_index + 1}.pdf"
        pages = list(range(1, 9))
        sources.append({"file": f"/abs/{deck}", "document_sha256": sha,
                        "pages": pages, "page_count": len(pages)})
        for page in pages:
            pid = f"sha256:{sha}:p{page:06d}"
            ids.append(pid)
            root = os.path.join(src, "stage", "proposals",
                                f"TN-{sha[:8]}-{page:03d}-000")
            os.makedirs(root)
            payload = {"page_ids": [pid], "title": f"Reliable {page}",
                       "central_question": "how is loss handled?",
                       "explanation": [{"text": "rdt mechanics"}],
                       "figure_observations": [], "symbols": ["ACK"],
                       "relationships": [], "teaching_interpretation": [],
                       "prerequisites": [], "source_name": deck}
            with open(os.path.join(root, "proposal.md"), "w") as h:
                h.write("---\ntitle: t\ncourse: TN\n---\n\n"
                        + json.dumps(payload))
            with open(os.path.join(root, "manifest.json"), "w") as h:
                json.dump({"proposal_id": os.path.basename(root),
                           "relative_path": f"01-Notes/Reliable {page}.md"},
                          h)
    with open(os.path.join(src, "course-manifest.json"), "w") as h:
        json.dump({"schema": "x", "course": "TN", "sources": sources}, h)
    with open(os.path.join(src, "done.json"), "w") as h:
        json.dump({pid: {"status": "authored"} for pid in ids}, h)
    with open(os.path.join(src, "authored-sections.json"), "w") as h:
        json.dump([], h)
    return src, ids


class ConceptDriverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="concept-driver-")
        self.src, self.ids = _source_area(self.tmp)
        self.area = os.path.join(self.tmp, "v2-concepts-TN")
        self.vault = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(self.vault, "01-Notes"))
        with open(os.path.join(self.vault, "01-Notes",
                               "Old Slide Note.md"), "w") as h:
            h.write("---\ntitle: Old Slide Note\ncourse: TN\n---\nbody\n")
        with open(os.path.join(self.vault, "01-Notes",
                               "Other Course.md"), "w") as h:
            h.write("---\ntitle: Other\ncourse: EVS\n---\nbody\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _partition(self):
        chunks = [sorted(self.ids)[i::8] for i in range(8)]
        def call(prompt):
            return [{"concept_id": f"unit-{i}",
                     "canonical_title": f"Unit {i}",
                     "assigned_slide_ids": chunk,
                     "prerequisites": [f"unit-{i - 1}"] if i else []}
                    for i, chunk in enumerate(chunks)]
        return call

    def _spine(self):
        return lambda: build_spine.run(self.area, caller=self._partition())

    def _callers(self):
        def fake_assess(area):
            with open(os.path.join(
                    area, "course-manifest.json")) as _fh:
                manifest = json.load(_fh)
            verdicts = {}
            for source in manifest["sources"]:
                for page in source["pages"]:
                    short = f"{source['document_sha256'][:12]}-p{page:04d}"
                    verdicts[short] = {"verdict": "SUPPORTED"}
            with open(os.path.join(area, "prose-assessment.json"),
                      "w") as h:
                json.dump(verdicts, h)
            return {"dispatched": len(verdicts)}

        def fake_publish(fresh_vault, area, winners):
            results = []
            for rel in sorted(winners):
                path = os.path.join(fresh_vault, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                # the real publisher writes the staged body; any content
                # carrying the frontmatter is enough for supersede's check
                if not os.path.exists(path):
                    with open(path, "w") as h:
                        h.write(f"---\ntitle: {os.path.basename(rel)[:-3]}"
                                "\ncourse: TN\n---\nbody\n")
                results.append({"target": rel, "result": "published"})
            return results
        return {"spine": self._spine(),
                "author": lambda: __import__("author_concepts").run(
                    self.area, caller=lambda prompt: BODY),
                "assess": fake_assess,
                "repair": lambda *a, **k: "",
                "publish": fake_publish}

    def test_full_lane_publishes_supersedes_and_plans(self):
        os.environ["SECONDBRAIN_VAULT"] = self.vault
        summary = drv.run_course("TN", area=self.area, seed_from=self.src,
                                 callers=self._callers())
        self.assertNotIn("refused", summary, summary.get("refused"))
        self.assertTrue(summary["gates"]["ok"])
        self.assertEqual(summary["publish"]["published"], 8)
        # old per-slide TN note gone, other course kept, concept notes kept
        notes = set(os.listdir(os.path.join(self.vault, "01-Notes")))
        self.assertNotIn("Old Slide Note.md", notes)
        self.assertIn("Other Course.md", notes)
        self.assertIn("Unit 0.md", notes)
        self.assertEqual(summary["superseded"], 1)
        plan = os.path.join(self.vault, "00-Daily-Study-Plan.md")
        self.assertTrue(os.path.exists(plan))
        with open(plan) as _fh:
            body = _fh.read()
        self.assertIn("[[Unit 1]]", body)
        # journal recorded the supersede
        with open(os.path.join(self.area, "superseded.json")) as _fh:
            journal = json.load(_fh)
        self.assertEqual(journal["notes"], ["Old Slide Note.md"])

    def test_coverage_gap_refuses_before_authoring(self):
        os.environ["SECONDBRAIN_VAULT"] = self.vault
        def spine_gap():
            result = self._spine()()
            result["concepts"][7]["assigned_slide_ids"] = \
                result["concepts"][7]["assigned_slide_ids"][:-1]
            # persist the gap: the audit reads the file, not the dict
            with open(os.path.join(self.area, "syllabus-manifest.json"),
                      "w") as h:
                json.dump(result, h, indent=1, sort_keys=True)
            return result
        # a syllabus written with a gap on disk -> audit refuses
        summary = drv.run_course("TN", area=self.area, seed_from=self.src,
                                 callers={**self._callers(),
                                          "spine": spine_gap})
        self.assertIn("coverage audit failed", summary.get("refused", ""))


if __name__ == "__main__":
    unittest.main()


class ReviewerFindingTests(ConceptDriverTests):
    """Regression tests for the 2026-11-04 review findings."""

    def _run_once(self):
        os.environ["SECONDBRAIN_VAULT"] = self.vault
        return drv.run_course("TN", area=self.area, seed_from=self.src,
                              callers=self._callers())

    def _counting_callers(self, counters):
        def spine():
            def call(prompt):
                counters["spine"] = counters.get("spine", 0) + 1
                return self._partition()(prompt)
            return build_spine.run(self.area, caller=call)

        def author():
            def call(prompt):
                counters["author"] = counters.get("author", 0) + 1
                return BODY
            return __import__("author_concepts").run(self.area, caller=call)
        return {**self._callers(), "spine": spine, "author": author}

    def test_staged_prose_shape_single_frontmatter_no_seal_dup(self):
        self._run_once()
        path = os.path.join(self.area, "stage", "proposals",
                            "TN-concept-unit-0-000-prose", "proposal.md")
        with open(path, encoding="utf-8") as _fh:
            text = _fh.read()
        # exactly ONE frontmatter block (stage_markdown's), carrying the
        # concept identity lines -- never a second embedded block
        self.assertTrue(text.startswith("---\n"))
        self.assertEqual(text.count("\n---\n"), 1)
        self.assertIn("concept_id: unit-0", text)
        self.assertIn("prerequisites: []", text)
        # the seal lists each page exactly once (no base-record pollution)
        seal = [line for line in text.splitlines() if line.startswith("> [!info] Coverage")]
        self.assertEqual(len(seal), 1)
        self.assertEqual(seal[0].count("TN_L1.pdf p."), 1)
        # one connection surface resolving spine edges to clickable links
        conn = [line for line in text.splitlines()
                if line.startswith("> [!info] Connections")]
        self.assertEqual(len(conn), 1)
        self.assertNotIn("## Related notes", text)

    def test_rerun_makes_zero_model_calls(self):
        counters = {}
        first = drv.run_course("TN", area=self.area, seed_from=self.src,
                               callers=self._counting_callers(counters))
        self.assertTrue(first["gates"]["ok"])
        self.assertEqual(counters, {"spine": 1, "author": 8})
        # run 2 (resume): manifest + ledger exist -> zero model calls
        drv.run_course("TN", area=self.area, seed_from=self.src,
                       callers=self._counting_callers(counters))
        self.assertEqual(counters, {"spine": 1, "author": 8})

    def test_incremental_new_deck_extends_spine_and_authors_only_new_concepts(self):
        os.environ["SECONDBRAIN_VAULT"] = self.vault
        counters = {}
        first = drv.run_course("TN", area=self.area, seed_from=self.src,
                               callers=self._counting_callers(counters))
        self.assertTrue(first["gates"]["ok"])
        self.assertEqual(counters, {"spine": 1, "author": 8})

        # Add a 3rd deck with 4 new pages to the V2 seed area
        new_sha = "00000002" + "9" * 56
        new_ids = []
        for page in range(1, 5):
            pid = f"sha256:{new_sha}:p{page:06d}"
            new_ids.append(pid)
            root = os.path.join(self.src, "stage", "proposals",
                                f"TN-{new_sha[:8]}-{page:03d}-000")
            os.makedirs(root)
            payload = {"page_ids": [pid], "title": f"Link {page}",
                       "central_question": "how does framing work?",
                       "explanation": [{"text": "link layer mechanics"}],
                       "figure_observations": [], "symbols": ["CRC"],
                       "relationships": [], "teaching_interpretation": [],
                       "prerequisites": [], "source_name": "TN_L3.pdf"}
            with open(os.path.join(root, "proposal.md"), "w") as h:
                h.write("---\ntitle: t\ncourse: TN\n---\n\n"
                        + json.dumps(payload))
            with open(os.path.join(root, "manifest.json"), "w") as h:
                json.dump({"proposal_id": os.path.basename(root),
                           "relative_path": f"01-Notes/Link {page}.md"}, h)
        mpath = os.path.join(self.src, "course-manifest.json")
        manifest = json.load(open(mpath))
        manifest["sources"].append({
            "file": "/abs/TN_L3.pdf", "document_sha256": new_sha,
            "pages": [1, 2, 3, 4], "page_count": 4})
        with open(mpath, "w") as h:
            json.dump(manifest, h)
        dpath = os.path.join(self.src, "done.json")
        done = json.load(open(dpath))
        for pid in new_ids:
            done[pid] = {"status": "authored"}
        with open(dpath, "w") as h:
            json.dump(done, h)

        def extend_spine(incoming_ids):
            counters["extend_spine"] = counters.get("extend_spine", 0) + 1
            self.assertEqual(set(incoming_ids), set(new_ids))
            return build_spine.extend(
                self.area, incoming_ids,
                caller=lambda prompt: [{
                    "concept_id": "unit-8",
                    "canonical_title": "Unit 8 Link Layer",
                    "assigned_slide_ids": ["P1", "P2", "P3", "P4"],
                    "prerequisites": ["unit-7"],
                }])

        callers = {**self._counting_callers(counters),
                   "extend_spine": extend_spine}
        second = drv.run_course("TN", area=self.area, seed_from=self.src,
                                callers=callers)
        self.assertNotIn("refused", second, second.get("refused"))
        self.assertTrue(second["gates"]["ok"])
        self.assertEqual(counters, {"spine": 1, "extend_spine": 1, "author": 9})
        self.assertEqual(second["stages"]["incremental_sync"]["new_pages"], 4)
        slice_man = json.load(open(os.path.join(self.area, "slice-manifest.json")))
        self.assertEqual(len(slice_man["sources"]), 3)
        self.assertIn("Unit 8 Link Layer.md",
                      os.listdir(os.path.join(self.vault, "01-Notes")))

    def test_repair_owner_is_the_concept_note(self):
        self._run_once()
        with open(os.path.join(
                self.area, "course-manifest.json")) as _fh:
            manifest = json.load(_fh)
        sha = manifest["sources"][0]["document_sha256"]
        short = f"{sha[:12]}-p0003"  # short_page_id is 4-digit
        with open(os.path.join(
                self.area, "prose-assessment.json")) as _fh:
            verdicts = json.load(_fh)
        verdicts[short] = {"verdict": "INCOMPLETE",
                           "omissions": ["the loss-detection timer"]}
        with open(os.path.join(self.area, "prose-assessment.json"),
                  "w") as h:
            json.dump(verdicts, h)
        mods = drv._modules(self.area)
        called = []

        def recording_repair(*, area, proposal_id, omissions):
            called.append(proposal_id)
            return ""

        drv.repair_stage(self.area, mods,
                                  {"repair": recording_repair,
                                   "assess": self._callers()["assess"]},
                                  rounds=1)
        self.assertEqual(len(called), 1)
        self.assertTrue(called[0].startswith("TN-concept-"),
                        f"repair targeted {called[0]}")
        self.assertFalse(called[0].startswith("TN-" + sha[:8]))


class WholeNoteRepairRecording(ReviewerFindingTests):
    """2026-11-04 stall regression: a second repair round that fixes only
    the FAILING SUBSET of a note's pages must still record the new
    replacement for EVERY page of the note, or per-page replacement maps
    diverge (r1 vs r2) and the note is refused as conflicting."""

    def test_second_round_partial_repair_keeps_map_consistent(self):
        self._run_once()
        mods = drv._modules(self.area)
        from backfill.build_course_v2 import _note_pages, _record_repair
        note_pages = _note_pages(self.area, mods)
        owner = "TN-concept-unit-0-000"
        pages = sorted(note_pages[owner])
        # round 1: whole note repaired
        _record_repair(self.area, pages[0], owner + "-prose", owner + "-r1")
        _record_repair(self.area, pages[1], owner + "-prose", owner + "-r1")
        # round 2: only the first page still failing -- driver records for
        # EVERY page of the note now
        for page in note_pages[owner]:
            _record_repair(self.area, page, owner + "-prose", owner + "-r2")
        import assess_prose_notes as anp
        import merge_topic_proposals as mtp_mod
        mtp_mod.STAGE = os.path.join(self.area, "stage")
        repaired, conflicts = anp._repair_map(self.area)
        self.assertEqual(repaired.get(owner + "-prose"), owner + "-r2")
        self.assertNotIn(owner + "-prose", conflicts)
