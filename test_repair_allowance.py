"""Offline tests for the finite durable logical repair allowance.

Fixture-only: temporary directories, mocked repair_one, no network, no
model.  They pin the ACTUAL _run boundary: at most two logical repair
invocations per unchanged original candidate across reruns, durable held
claims that block blind replay after a crash, concurrent claims that do
not duplicate or lose history, malformed checkpoints that fail closed,
and legacy repair evidence that can never become a fresh zero count.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

import repair_prose_notes as rp

FM = "---\ntitle: t\n---\n"


def _write(path: str, payload) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class Fixture:
    """A staged candidate whose assessment currently fails."""

    def __init__(self, tmp: str):
        self.tmp = tmp
        self.calls: list[tuple[str, list[str]]] = []
        payload = {"page_ids": ["sha256:abcd1234abcd:p000001",
                                "sha256:abcd1234abcd:p000002"],
                   "title": "CMM-x"}
        _write(os.path.join(tmp, "stage", "proposals", "CMM-x",
                            "proposal.md"), FM + json.dumps(payload) + "\n")
        self.set_body(FM + "## Explanation\n\nthe original body\n")
        self.set_findings(["the first definition"])

    def set_body(self, body: str) -> None:
        _write(os.path.join(self.tmp, "stage", "proposals", "CMM-x-prose",
                            "proposal.md"), body)

    def set_findings(self, omissions: list[str]) -> None:
        _write(os.path.join(self.tmp, "prose-assessment.json"), {
            "abcd1234abcd-p0001": {"verdict": "INCOMPLETE",
                                   "omissions": omissions},
            "abcd1234abcd-p0002": {"verdict": "INCOMPLETE",
                                   "omissions": omissions}})

    def set_supported(self) -> None:
        _write(os.path.join(self.tmp, "prose-assessment.json"), {
            "abcd1234abcd-p0001": {"verdict": "SUPPORTED", "omissions": []},
            "abcd1234abcd-p0002": {"verdict": "SUPPORTED", "omissions": []}})

    def ok(self, area: str, proposal_id: str, omissions: list[str]) -> str:
        self.calls.append((proposal_id, list(omissions)))
        new_id = proposal_id + f"-r{len(self.calls)}"
        _write(os.path.join(area, "stage", "proposals", new_id,
                            "proposal.md"), FM + "the repaired body\n")
        return new_id

    def run(self) -> dict:
        with patch.object(rp, "repair_one", side_effect=self.ok):
            return rp._run(self.tmp)

    def checkpoint(self) -> dict:
        with open(os.path.join(self.tmp, "repair-allowance.json"),
                  encoding="utf-8") as handle:
            return json.load(handle)


class AllowanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = Fixture(self._tmp.name)

    def test_first_success_and_unchanged_run_do_not_repeat(self) -> None:
        result = self.fx.run()
        self.assertEqual(result["notes_repaired"], 1)
        self.assertEqual(len(self.fx.calls), 1)
        # no fresh failure: the accepted repair is not duplicated
        self.fx.set_supported()
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertEqual(result["notes_repaired"], 0)

    def test_a_success_is_not_duplicated_for_identical_findings(self) -> None:
        self.fx.run()
        before = len(self.fx.calls)
        # the assessment STILL fails with the exact same items: this is
        # the same already-repaired request - the durable mapping is
        # restored with zero model calls, never a duplicate inference
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertEqual(len(result["mapping_restored"]), 1)

    def test_two_failing_repairs_hit_the_cap_and_the_third_is_zero(self) -> None:
        self.fx.run()                                   # attempt 1
        self.fx.set_findings(["the SECOND failure"])    # a new failure
        self.fx.run()                                   # attempt 2
        self.assertEqual(len(self.fx.calls), 2)
        self.fx.set_findings(["a THIRD failure"])       # fresh, but capped
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertTrue(any("allowance exhausted" in b["reason"]
                            for b in result["blocked"]))

    def test_changing_omission_words_never_resets_the_cap(self) -> None:
        self.fx.run()
        self.fx.set_findings(["reworded: first definition"])
        self.fx.run()
        self.fx.set_findings(["reworded again: first definition"])
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertTrue(any("allowance exhausted" in b["reason"]
                            for b in result["blocked"]))
        # the reworded findings never created a second version
        self.assertEqual(
            len(self.fx.checkpoint()["units"]["CMM-x-prose"]["versions"]), 1)

    def test_changing_candidate_bytes_yields_a_distinct_version(self) -> None:
        self.fx.run()
        self.fx.set_findings(["the SECOND failure"])
        self.fx.run()
        old_version = self.fx.checkpoint()["units"]["CMM-x-prose"]["versions"]
        self.assertEqual(len(old_version), 1)
        # the CANDIDATE itself is re-authored: a genuinely different unit
        self.fx.set_body(FM + "## Explanation\n\na genuinely new body\n")
        self.fx.set_findings(["the SECOND failure"])
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before + 1)
        versions = self.fx.checkpoint()["units"]["CMM-x-prose"]["versions"]
        self.assertEqual(len(versions), 2)
        new_key = next(v for v in versions if v not in old_version)
        # the new version started with its own explicit fresh record
        self.assertEqual(len(versions[new_key]), 1)
        self.assertEqual(versions[new_key][0]["state"], "succeeded")

    def test_a_held_claim_from_a_crash_blocks_replay(self) -> None:
        self.fx.run()                            # attempt 1 succeeded
        gate = rp.Allowance(self.fx.tmp)
        version = rp._candidate_version(self.fx.tmp, "CMM-x-prose")
        allowed = gate.claim("CMM-x-prose", version, "fp")[0]
        self.assertTrue(allowed)
        # the process dies here: the claim stays held on disk
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertTrue(any("unresolved claimed claim" in b["reason"]
                            for b in result["blocked"]))

    def test_malformed_checkpoint_fails_closed_with_zero_calls(self) -> None:
        _write(os.path.join(self.fx.tmp, "repair-allowance.json"),
               "{not json at all")
        result = self.fx.run()
        self.assertEqual(self.fx.calls, [])
        self.assertTrue(any("malformed checkpoint" in b["reason"]
                            for b in result["blocked"]))

    def test_concurrent_claims_do_not_duplicate_or_lose_history(self) -> None:
        gate = rp.Allowance(self.fx.tmp)
        version = rp._candidate_version(self.fx.tmp, "CMM-x-prose")
        outcomes: list[bool] = []
        lock = threading.Lock()

        def claim() -> None:
            allowed = gate.claim("CMM-x-prose", version, "fp")[0]
            with lock:
                outcomes.append(allowed)

        threads = [threading.Thread(target=claim) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(outcomes.count(True), 1)
        history = gate.attempts_for("CMM-x-prose", version)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["state"], "claimed")

    def test_legacy_evidence_cannot_become_a_fresh_zero_count(self) -> None:
        _write(os.path.join(self.fx.tmp, "prose-repairs.json"), {
            "abcd1234abcd-p0001": {
                "status": "repaired", "proposal_id": "CMM-x-prose",
                "repaired_proposal_id": "CMM-x-prose-r1"}})
        _write(os.path.join(self.fx.tmp, "stage", "proposals",
                            "CMM-x-prose-r1", "proposal.md"), FM + "old\n")
        result = self.fx.run()
        self.assertEqual(self.fx.calls, [])
        self.assertTrue(any(
            b["reason"] == "legacy_attempts_unreconciled"
            for b in result["blocked"]))
        # all data preserved: nothing was erased or adopted
        self.assertTrue(os.path.exists(os.path.join(
            self.fx.tmp, "stage", "proposals", "CMM-x-prose-r1",
            "proposal.md")))

    def test_the_checkpoint_is_separate_from_the_page_mapping(self) -> None:
        self.fx.run()
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual(sorted(record),
                         ["abcd1234abcd-p0001", "abcd1234abcd-p0002"])
        self.assertEqual(record["abcd1234abcd-p0001"]["status"], "repaired")
        # the allowance checkpoint is a different file with its own schema
        state = self.fx.checkpoint()
        self.assertEqual(state["schema"], rp.ALLOWANCE_SCHEMA)
        self.assertEqual(state["policy"]["max_logical_repairs_per_version"],
                         rp.DEFAULT_MAX_LOGICAL_REPAIRS)




class RecoveryAndStateTests(unittest.TestCase):
    """Deep-state, tamper, recovery and cross-unit mapping contracts."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = Fixture(self._tmp.name)

    def test_a_deleted_established_checkpoint_fails_closed(self) -> None:
        self.fx.run()
        os.remove(os.path.join(self.fx.tmp, "repair-allowance.json"))
        self.fx.set_findings(["a NEW failure after deletion"])
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertTrue(any("missing" in b["reason"]
                            for b in result["blocked"]))

    def test_an_edited_pinned_cap_is_refused(self) -> None:
        self.fx.run()
        path = os.path.join(self.fx.tmp, "repair-allowance.json")
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
        state["policy"]["max_logical_repairs_per_version"] = 99
        _write(path, state)
        self.fx.set_findings(["a failure after cap tampering"])
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertTrue(any("fail closed" in b["reason"]
                            for b in result["blocked"]))

    def test_nested_garbage_attempt_state_is_refused(self) -> None:
        self.fx.run()
        path = os.path.join(self.fx.tmp, "repair-allowance.json")
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
        unit = state["units"]["CMM-x-prose"]["versions"]
        next(iter(unit.values()))[0]["state"] = "garbage"
        _write(path, state)
        self.fx.set_findings(["a failure after state tampering"])
        before = len(self.fx.calls)
        before = len(self.fx.calls)
        result = self.fx.run()
        # Deep validation refuses the malformed history without a rewrite.
        self.assertEqual(len(self.fx.calls), before)
        self.assertTrue(any("fail closed" in b["reason"]
                            for b in result["blocked"]))
        gate = rp.Allowance(self.fx.tmp)
        with gate._locked():
            _state, problem = gate._read_state()
        self.assertIn("malformed history", problem)

    def test_crash_after_success_before_mapping_restores_zero_model(self) -> None:
        self.fx.run()                     # succeeded; -r1 artifact exists
        # simulate the interrupted mapping write: the pages are gone
        _write(os.path.join(self.fx.tmp, "prose-repairs.json"), {})
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)  # zero model calls
        self.assertEqual(len(result["mapping_restored"]), 1)
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual(record["abcd1234abcd-p0001"]["status"], "repaired")

    def test_crash_after_success_without_artifact_needs_reconciliation(self):
        self.fx.run()
        _write(os.path.join(self.fx.tmp, "prose-repairs.json"), {})
        # the settled repair id's artifact is gone: evidence absent
        import shutil
        shutil.rmtree(os.path.join(self.fx.tmp, "stage", "proposals",
                                   "CMM-x-prose-r1"))
        before = len(self.fx.calls)
        result = self.fx.run()
        self.assertEqual(len(self.fx.calls), before)
        self.assertTrue(any("reconciliation required" in b["reason"]
                            for b in result["blocked"]))

    def test_a_malformed_legacy_record_blocks_instead_of_resetting(self) -> None:
        _write(os.path.join(self.fx.tmp, "prose-repairs.json"), "{broken")
        result = self.fx.run()
        self.assertEqual(self.fx.calls, [])
        self.assertTrue(any("legacy record" in b["reason"]
                            for b in result["blocked"]))
        # the malformed evidence itself is preserved, not clobbered
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{broken")

    def test_cross_unit_mapping_is_not_lost_by_a_later_run(self) -> None:
        other = {"status": "repaired", "proposal_id": "CMM-other-prose",
                 "repaired_proposal_id": "CMM-other-prose-r1"}
        _write(os.path.join(self.fx.tmp, "prose-repairs.json"),
               {"otherdigest-p0007": other})
        self.fx.run()
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertEqual(record["otherdigest-p0007"], other)
        self.assertEqual(record["abcd1234abcd-p0001"]["status"], "repaired")

    def test_missing_candidate_bytes_block_instead_of_new_version(self) -> None:
        os.remove(os.path.join(self.fx.tmp, "stage", "proposals",
                               "CMM-x-prose", "proposal.md"))
        result = self.fx.run()
        self.assertEqual(self.fx.calls, [])
        self.assertTrue(any("candidate/source bytes missing" in b["reason"]
                            for b in result["blocked"]))

    def test_settlement_needs_this_runs_own_claimed_identity(self) -> None:
        gate = rp.Allowance(self.fx.tmp)
        with self.assertRaises(ValueError):
            gate.settle("CMM-x-prose", "v", "succeeded", repair_id="r")
        with self.assertRaises(ValueError):
            gate.settle("CMM-x-prose", "v", "pending")


if __name__ == "__main__":
    unittest.main()


class PrimaryCheckpointCrashTests(unittest.TestCase):
    def test_completed_state_survives_marker_update_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = Fixture(tmp)
            original = rp.Allowance._write_marker
            def fail_after_completed_state(gate, digest=""):
                with open(gate.path, encoding="utf-8") as handle:
                    state = json.load(handle)
                histories = [history for unit in state["units"].values()
                             for history in unit["versions"].values()]
                if any(history[-1]["state"] == "succeeded" for history in histories):
                    raise RuntimeError("crash after completed state before marker")
                return original(gate, digest)
            with patch.object(rp.Allowance, "_write_marker", fail_after_completed_state):
                with self.assertRaisesRegex(RuntimeError, "crash after completed"):
                    fx.run()
            result = fx.run()
            self.assertEqual(len(fx.calls), 1)
            self.assertEqual(len(result["mapping_restored"]), 1)


    def test_malformed_establishment_marker_is_not_a_fresh_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = rp.Allowance(tmp)
            gate.has_unit("unit")
            with open(gate.lock_path, "w", encoding="utf-8") as handle:
                handle.write("broken marker")
            allowed, reason, _ = rp.Allowance(tmp).claim("unit", "version", "new")
            self.assertFalse(allowed)
            self.assertIn("marker", reason)
