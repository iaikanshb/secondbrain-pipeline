"""build_spine offline tests: injected caller, staged proposals in a temp
area; validation branches and resume behavior, zero model calls."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import build_spine
import merge_topic_proposals as mtp


def _stage_page(area: str, pid: str, deck: str, title: str,
                sha: str, page: int) -> None:
    root = os.path.join(area, "stage", "proposals",
                        f"CN-{sha[:8]}-{page:03d}-000")
    os.makedirs(root, exist_ok=True)
    payload = {"page_ids": [pid], "title": title,
               "central_question": f"what is {title}?",
               "prerequisites": [], "symbols": [f"s{page}"],
               "relationships": [], "teaching_interpretation": [],
               "source_name": deck}
    with open(os.path.join(root, "proposal.md"), "w") as h:
        h.write("---\ntitle: t\ncourse: CN\n---\n\n"
                + json.dumps(payload))
    with open(os.path.join(root, "manifest.json"), "w") as h:
        json.dump({"proposal_id": os.path.basename(root)}, h)


def _area(pages: int = 12) -> str:
    area = tempfile.mkdtemp(prefix="spine-test-")
    os.makedirs(os.path.join(area, "stage", "proposals"), exist_ok=True)
    sources = []
    for index in range(2):
        sha = f"{index:08d}" + "0" * 56  # distinct 8-char prefixes
        deck = f"CN_L{index + 1}.pdf"
        deck_pages = list(range(1, pages // 2 + 1))
        sources.append({"file": f"/abs/{deck}", "document_sha256": sha,
                        "pages": deck_pages, "page_count": len(deck_pages)})
        for page in deck_pages:
            pid = f"sha256:{sha}:p{page:06d}"
            _stage_page(area, pid, deck, f"Topic {index}-{page}", sha, page)
    with open(os.path.join(area, "course-manifest.json"), "w") as h:
        json.dump({"schema": "x", "course": "CN", "sources": sources}, h)
    return area


def _caller_ok(area_pages):
    def call(prompt):
        # chunk the sorted pages into 8 equal concepts (min valid count)
        ids = sorted(area_pages)
        chunks = [ids[i::8] for i in range(8)]
        out = []
        for index, chunk in enumerate(chunks):
            out.append({
                "concept_id": f"unit-{index}",
                "canonical_title": f"Unit {index}",
                "assigned_slide_ids": chunk,
                "prerequisites": [f"unit-{index - 1}"] if index else [],
            })
        return out
    return call


class BuildSpineTests(unittest.TestCase):
    def setUp(self):
        self.area = _area()
        with open(os.path.join(self.area, "course-manifest.json")) as h:
            self.page_ids = [
                f"sha256:{s['document_sha256']}:p{p:06d}"
                for s in json.load(h)["sources"] for p in s["pages"]]

    def test_manifest_written_and_resume_is_free(self):
        calls = []
        def counting(prompt):
            calls.append(1)
            return _caller_ok(self.page_ids)(prompt)
        syllabus = build_spine.run(self.area, caller=counting)
        self.assertEqual(len(calls), 1)
        self.assertEqual(syllabus["schema"], build_spine.SCHEMA)
        self.assertEqual(len(syllabus["concepts"]), 8)
        again = build_spine.run(self.area, caller=counting)
        self.assertEqual(len(calls), 1)  # resume: zero calls
        self.assertEqual(again, syllabus)

    def test_basenames_sanitized_and_sorted_by_first_page(self):
        syllabus = build_spine.run(
            self.area, caller=_caller_ok(self.page_ids))
        first, second = syllabus["concepts"][0], syllabus["concepts"][1]
        self.assertEqual(first["note_basename"], "Unit 0")
        self.assertEqual(second["prerequisites"], ["unit-0"])

    def test_unassigned_page_rejected(self):
        def caller(prompt):
            out = _caller_ok(self.page_ids)(prompt)
            out[1]["assigned_slide_ids"] = out[1]["assigned_slide_ids"][:-1]
            return out
        with self.assertRaises(ValueError) as ctx:
            build_spine.run(self.area, caller=caller)
        self.assertIn("unassigned", str(ctx.exception))

    def test_duplicate_assignment_rejected(self):
        def caller(prompt):
            out = _caller_ok(self.page_ids)(prompt)
            out[1]["assigned_slide_ids"].append(
                out[0]["assigned_slide_ids"][0])
            return out
        with self.assertRaises(ValueError) as ctx:
            build_spine.run(self.area, caller=caller)
        self.assertIn("assigned to both", str(ctx.exception))

    def test_dangling_prerequisite_rejected(self):
        def caller(prompt):
            out = _caller_ok(self.page_ids)(prompt)
            out[3]["prerequisites"] = ["ghost"]
            return out
        with self.assertRaises(ValueError) as ctx:
            build_spine.run(self.area, caller=caller)
        self.assertIn("dangling prerequisite", str(ctx.exception))

    def test_prerequisite_cycle_pruned_not_fatal(self):
        def caller(prompt):
            out = _caller_ok(self.page_ids)(prompt)
            out[7]["prerequisites"] = ["unit-0"]
            out[0]["prerequisites"] = ["unit-7"]
            return out
        syllabus = build_spine.run(self.area, caller=caller)
        pruned = syllabus.get("pruned_prerequisite_edges")
        self.assertTrue(pruned, "the closing edge must be recorded as pruned")
        # the surviving graph is acyclic (study_plan can order it)
        import study_plan
        manifest = {"sources": [
            {"file": f"/abs/CN_L{i + 1}.pdf",
             "document_sha256": f"{i:08d}" + "0" * 56,
             "pages": list(range(1, 7))}
            for i in range(2)]}
        ordered = study_plan.order_concepts(syllabus, manifest)
        self.assertEqual(len(ordered), 8)

    def test_duplicate_note_basenames_rejected(self):
        def caller(prompt):
            out = _caller_ok(self.page_ids)(prompt)
            out[1]["canonical_title"] = out[0]["canonical_title"]
            return out
        with self.assertRaises(ValueError) as ctx:
            build_spine.run(self.area, caller=caller)
        self.assertIn("same note name", str(ctx.exception))

    def test_bad_concept_id_rejected(self):
        def caller(prompt):
            out = _caller_ok(self.page_ids)(prompt)
            out[3]["concept_id"] = "Not Kebab!"
            return out
        with self.assertRaises(ValueError) as ctx:
            build_spine.run(self.area, caller=caller)
        self.assertIn("bad concept_id", str(ctx.exception))

    def test_empty_area_fails_loud(self):
        empty = tempfile.mkdtemp(prefix="spine-empty-")
        os.makedirs(os.path.join(empty, "stage", "proposals"), exist_ok=True)
        with open(os.path.join(empty, "course-manifest.json"), "w") as h:
            json.dump({"course": "CN", "sources": []}, h)
        with self.assertRaises(ValueError):
            build_spine.run(empty, caller=lambda p: [])


if __name__ == "__main__":
    unittest.main()
