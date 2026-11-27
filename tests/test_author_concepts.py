"""author_concepts offline tests: injected caller, no vault staging, no
model calls. Covers prompt assembly, note assembly (seal/frontmatter/
sources), ledger resume, and the staged-proposal shape the assessor
needs (base payload page_ids)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import author_concepts as ac
import merge_topic_proposals as mtp

BODY = """> [!abstract]
TCP congestion control keeps a network busy without overflowing it.

> [!question]- Why does AIMD converge to fairness?
Because multiplicative decrease punishes big senders harder.

## Core mechanism
cwnd grows additively, halves on loss.
"""


def _area() -> str:
    area = tempfile.mkdtemp(prefix="concepts-test-")
    os.makedirs(os.path.join(area, "stage", "proposals"), exist_ok=True)
    sha = "ab" * 32
    deck = "CN_L15_TCP_Performance.pdf"
    for page in (3, 4):
        payload = {"page_ids": [f"sha256:{sha}:p{page:06d}"],
                   "title": f"TCP {page}", "central_question": "q",
                   "explanation": [{"text": f"congestion part {page}"}],
                   "figure_observations": [], "symbols": ["cwnd"],
                   "relationships": [], "teaching_interpretation": [],
                   "prerequisites": [], "source_name": deck}
        root = os.path.join(area, "stage", "proposals",
                            f"CN-{sha[:8]}-{page:03d}-000")
        os.makedirs(root)
        with open(os.path.join(root, "proposal.md"), "w") as h:
            h.write("---\ntitle: t\ncourse: CN\n---\n\n"
                    + json.dumps(payload))
        with open(os.path.join(root, "manifest.json"), "w") as h:
            json.dump({"proposal_id": os.path.basename(root)}, h)
    pid = f"sha256:{sha}:p000003"
    pid2 = f"sha256:{sha}:p000004"
    syllabus = {"schema": ac.__dict__.get("SCHEMA", "secondbrain-syllabus/1"),
                "course": "CN", "concepts": [
                    {"concept_id": "tcp-congestion",
                     "canonical_title": "TCP Congestion Control",
                     "note_basename": "TCP Congestion Control",
                     "type": "concept", "textbook_ref": "Kurose 3.7",
                     "assigned_slide_ids": [pid, pid2],
                     "prerequisites": ["tcp-basics"]},
                    {"concept_id": "tcp-basics",
                     "canonical_title": "TCP Basics",
                     "note_basename": "TCP Basics",
                     "type": "concept", "textbook_ref": "",
                     "assigned_slide_ids": [pid2],
                     "prerequisites": []}]}
    with open(os.path.join(area, "syllabus-manifest.json"), "w") as h:
        json.dump(syllabus, h)
    return area


class AuthorConceptsTests(unittest.TestCase):
    def setUp(self):
        self.area = _area()
        with open(os.path.join(self.area, "syllabus-manifest.json")) as h:
            self.syllabus = json.load(h)
        mtp.STAGE = os.path.join(self.area, "stage")

    def test_prompt_carries_evidence_and_title(self):
        records = [c["payload"] for c in mtp.candidate_proposals(self.area)]
        prompt = ac.concept_prompt(
            self.area, dict(self.syllabus["concepts"][0], _course="CN"),
            records)
        self.assertIn("TCP Congestion Control", prompt)
        self.assertIn("congestion part 3", prompt)
        self.assertIn("congestion part 4", prompt)

    def test_assemble_shape(self):
        records = [c["payload"] for c in mtp.candidate_proposals(self.area)]
        note = ac.assemble(self.syllabus["concepts"][0], BODY, records,
                           self.syllabus)
        # one connection surface: spine edges as clickable note links
        # carrying the reason the edge exists (no separate "Spine" line
        # and "Related notes" footer)
        self.assertIn("> [!info] Connections", note)
        self.assertIn("**Builds on** [[TCP Basics]]", note)
        # "Leads to" appears on the DEPENDED-ON note (tcp-basics)
        base_note = ac.assemble(
            self.syllabus["concepts"][1], BODY, records, self.syllabus)
        self.assertIn("**Leads to** [[TCP Congestion Control]]", base_note)
        self.assertNotIn("[!info] Spine", note)
        self.assertNotIn("---\ntitle:", note)  # no frontmatter in the body
        self.assertIn("[!info]- Coverage -- 2 pages", note)
        self.assertIn("CN_L15_TCP_Performance.pdf p.3", note)
        self.assertNotIn("[[CN_L15", note)  # links arrive post-publish
        self.assertIn("## Sources", note)
        self.assertIn("Textbook: Kurose 3.7", note)
        self.assertIn("[!abstract]", note)  # body kept intact

    def test_run_ledger_and_resume(self):
        calls = []
        def caller(prompt):
            calls.append(1)
            return BODY
        out = ac.run(self.area, caller=caller, stage=False)  # syllabus auto-loaded
        self.assertEqual(out["written"], 2)  # two concepts in the fixture
        self.assertEqual(len(calls), 2)
        with open(os.path.join(
                self.area, "prose-authored.json")) as _fh:
            ledger = json.load(_fh)
        entry = ledger["CN-concept-tcp-congestion-000"]
        self.assertEqual(entry["status"], "authored")
        self.assertEqual(entry["relative_path"],
                         "01-Notes/TCP Congestion Control.md")
        again = ac.run(self.area, caller=caller, stage=False)
        self.assertEqual(len(calls), 2)  # resume: zero calls
        self.assertEqual(again["authored_total"], 2)

    def test_short_body_marked_failed_not_authored(self):
        out = ac.run(self.area, caller=lambda p: "too short", stage=False)
        self.assertEqual(out["written"], 0)
        self.assertEqual(out["failed"], 2)

    def test_extra_frontmatter_lines(self):
        records = [c["payload"] for c in mtp.candidate_proposals(self.area)]
        lines = ac._extra_frontmatter(self.syllabus["concepts"][0], records)
        self.assertIn("concept_id: tcp-congestion", lines)
        self.assertTrue(any(line.startswith("decks: [") and
                            "CN_L15_TCP_Performance.pdf" in line
                            for line in lines))

    def test_primary_deck(self):
        records = [c["payload"] for c in mtp.candidate_proposals(self.area)]
        self.assertEqual(ac._primary_deck(self.syllabus["concepts"][0],
                                          records),
                         "CN_L15_TCP_Performance.pdf")


if __name__ == "__main__":
    unittest.main()
