"""Offline tests for the assessment record and the repair targets.

Fixture-only: temporary directories, no real stage, no network, no model.
They pin what the record keeps (the reasons, not just the verdict), what it
refuses to keep (a response that could not be read), and that one merged
note is repaired once for all the pages it carries.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest

import assess_prose_notes as apn
import repair_prose_notes as rp

FM = "---\ntitle: t\n---\n"

CONTRADICTED = {
    "verdict": "CONTRADICTED",
    "claims": [
        {"id": "C1", "claim": "This page carries no figure.",
         "verdict": "CONTRADICTED",
         "evidence": "a labelled diagram of the cerebral cortex"},
        {"id": "C2", "claim": "The slide is L8.",
         "verdict": "SUPPORTED", "evidence": "L8 in the corner"},
    ],
    "omissions": ["the axis label 'time (ms)'"],
    "notes": "the figure claim is contradicted by the diagram",
}


def _write(path: str, payload) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _result(area: str, name: str, parsed, age: float = 0) -> None:
    """A stored model response, optionally older than the sections file."""
    path = os.path.join(area, "results", name)
    _write(path, {"text": "```json\n" + json.dumps(parsed) + "\n```"})
    if age:
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))


def _proposal(area: str, name: str, pages: list[str]) -> None:
    payload = {"page_ids": ["sha256:%s:p%04d" % (page.split("-p")[0], int(page.split("-p")[1]))
                            for page in pages],
               "title": name}
    _write(os.path.join(area, "stage", "proposals", name, "proposal.md"),
           FM + json.dumps(payload) + "\n")


class SummaryTests(unittest.TestCase):
    def test_the_reasons_are_kept_not_just_the_verdict(self) -> None:
        summary = apn._summary(CONTRADICTED)
        self.assertEqual(summary["verdict"], "CONTRADICTED")
        self.assertEqual(summary["omissions"], ["the axis label 'time (ms)'"])
        self.assertEqual(len(summary["contradicted"]), 1)
        self.assertIn("This page carries no figure.", summary["contradicted"][0])
        self.assertIn("cerebral cortex", summary["contradicted"][0])
        self.assertTrue(summary["notes"])

    def test_a_supported_claim_is_not_a_reason(self) -> None:
        summary = apn._summary(CONTRADICTED)
        self.assertFalse([text for text in summary["contradicted"]
                          if "L8" in text])


class ReadResultTests(unittest.TestCase):
    def test_a_truncated_response_is_not_an_assessment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.r20.json")
            _write(path, {"text": '{"page_items": ["a formula'})
            self.assertIsNone(apn._read_result(path))

    def test_a_missing_file_is_not_an_assessment(self) -> None:
        self.assertIsNone(apn._read_result("/nonexistent/p.json"))

    def test_the_newest_attempt_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _result(tmp, "d-p0001.json", {"verdict": "INCOMPLETE"})
            _result(tmp, "d-p0001.r20.json", {"verdict": "SUPPORTED"})
            newest = apn._newest_result(tmp, "d-p0001")
            self.assertTrue(newest.endswith(".r20.json"))


class AssessedTests(unittest.TestCase):
    def _area(self, tmp: str) -> None:
        _write(os.path.join(tmp, "authored-sections.json"), [{"page_ids": ["a"]}])
        _proposal(tmp, "CMM-x", ["abcd1234abcd-p0001", "abcd1234abcd-p0002"])

    def test_an_unreadable_response_leaves_the_page_unassessed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._area(tmp)
            _result(tmp, "abcd1234abcd-p0001.r20.json", {"verdict": "SUPPORTED"})
            _write(os.path.join(tmp, "results", "abcd1234abcd-p0002.r20.json"),
                   {"text": '{"page_items": ["a formula'})
            _write(os.path.join(tmp, "prose-assessment.json"),
                   {"abcd1234abcd-p0009": {"verdict": None, "omissions": []}})
            record, unassessed = apn._assessed(tmp)
            self.assertEqual(record["abcd1234abcd-p0001"]["verdict"],
                             "SUPPORTED")
            self.assertNotIn("abcd1234abcd-p0002", record)
            self.assertIn("abcd1234abcd-p0002", unassessed)
            # a page recorded without a verdict is not an assessment either
            self.assertNotIn("abcd1234abcd-p0009", record)
            self.assertIn("abcd1234abcd-p0009", unassessed)

    def test_an_older_result_is_an_analysis_record_assessment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._area(tmp)
            _result(tmp, "abcd1234abcd-p0001.r20.json",
                    {"verdict": "SUPPORTED"}, age=600)
            record, _unassessed = apn._assessed(tmp)
            self.assertEqual(record, {})


class RepairTargetTests(unittest.TestCase):
    def _area(self, tmp: str) -> None:
        _proposal(tmp, "CMM-x", ["abcd1234abcd-p0001", "abcd1234abcd-p0002"])
        _proposal(tmp, "CMM-y", ["efgh5678efgh-p0003"])
        for name in ("CMM-x-prose", "CMM-y-prose"):
            _write(os.path.join(tmp, "stage", "proposals", name,
                                "proposal.md"), FM + "## Explanation\n\nbody\n")

    def test_a_contradiction_reaches_the_repair_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._area(tmp)
            _write(os.path.join(tmp, "prose-assessment.json"), {
                "abcd1234abcd-p0001": apn._summary(CONTRADICTED)})
            targets = rp._unsupported(tmp)
            self.assertEqual(len(targets), 1)
            self.assertTrue(any("CONTRADICTED" in text
                                for text in targets[0]["omissions"]))
            self.assertTrue(any("time (ms)" in text
                                for text in targets[0]["omissions"]))

    def test_a_supported_page_with_a_gate_finding_is_still_repaired(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._area(tmp)
            _write(os.path.join(tmp, "prose-assessment.json"), {
                "efgh5678efgh-p0003": {"verdict": "SUPPORTED",
                                       "omissions": []}})
            _write(os.path.join(tmp, "authored-figures.json"), {
                "detail": [{"proposal_id": "CMM-y-prose",
                            "problems": ["no label of the figure is named"]}]})
            calls = []

            def fake(area: str, proposal_id: str, omissions: list[str]) -> str:
                calls.append((proposal_id, omissions))
                return proposal_id + "-r1"

            real = rp.repair_one
            rp.repair_one = fake
            try:
                result = rp._run(tmp)
            finally:
                rp.repair_one = real
            self.assertEqual(calls, [("CMM-y-prose",
                                      ["no label of the figure is named"])])
            self.assertEqual(result["notes_repaired"], 1)

    def test_a_merged_note_is_repaired_once_for_all_its_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._area(tmp)
            _write(os.path.join(tmp, "prose-assessment.json"), {
                "abcd1234abcd-p0001": {"verdict": "INCOMPLETE",
                                       "omissions": ["the first definition"]},
                "abcd1234abcd-p0002": {"verdict": "INCOMPLETE",
                                       "omissions": ["the second definition"]}})
            calls = []

            def fake(area: str, proposal_id: str, omissions: list[str]) -> str:
                calls.append((proposal_id, list(omissions)))
                return proposal_id + "-r1"

            real = rp.repair_one
            rp.repair_one = fake
            try:
                result = rp._run(tmp)
            finally:
                rp.repair_one = real
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "CMM-x-prose")
            self.assertEqual(calls[0][1], ["the first definition",
                                           "the second definition"])
            with open(os.path.join(tmp, "prose-repairs.json"),
                      encoding="utf-8") as handle:
                record = json.load(handle)
            self.assertEqual(record["abcd1234abcd-p0001"]
                             ["repaired_proposal_id"], "CMM-x-prose-r1")
            self.assertEqual(record["abcd1234abcd-p0002"]
                             ["repaired_proposal_id"], "CMM-x-prose-r1")
            self.assertEqual(result["notes_repaired"], 1)

    def test_a_page_supported_now_is_not_repaired_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._area(tmp)
            # the assessment still lists the page, but it is SUPPORTED: only
            # a non-SUPPORTED verdict is a repair target in the first place
            _write(os.path.join(tmp, "prose-assessment.json"), {
                "abcd1234abcd-p0001": {"verdict": "SUPPORTED",
                                       "omissions": []}})
            calls = []
            real = rp.repair_one
            rp.repair_one = lambda area, pid, items: calls.append(pid) or ""
            try:
                rp._run(tmp)
            finally:
                rp.repair_one = real
            self.assertEqual(calls, [])


class ScopeTests(unittest.TestCase):
    def test_a_page_no_note_carries_is_not_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _proposal(tmp, "CMM-x", ["abcd1234abcd-p0001"])
            _write(os.path.join(tmp, "stage", "proposals", "CMM-x-prose",
                                "proposal.md"), FM + "## Explanation\n\nbody\n")
            _write(os.path.join(tmp, "stage", "proposals", "CMM-x-prose",
                                "manifest.json"),
                   {"relative_path": "CMM_L1.pdf"})
            _write(os.path.join(tmp, "prose-assessment.json"), {
                "abcd1234abcd-p0001": {"verdict": "SUPPORTED",
                                       "omissions": []},
                "abcd1234abcd-p0009": {"verdict": "SUPPORTED",
                                       "omissions": []}})
            real = apn.slice_assess.run
            apn.slice_assess.run = lambda **kwargs: {"dispatched": 0}
            try:
                result = apn.run(tmp, limit=0)
            finally:
                apn.slice_assess.run = real
            self.assertEqual(result["out_of_scope"], ["abcd1234abcd-p0009"])
            self.assertEqual(result["assessed_total"], 1)
            with open(os.path.join(tmp, "prose-assessment.json"),
                      encoding="utf-8") as handle:
                record = json.load(handle)
            self.assertNotIn("abcd1234abcd-p0009", record)


if __name__ == "__main__":
    unittest.main()
