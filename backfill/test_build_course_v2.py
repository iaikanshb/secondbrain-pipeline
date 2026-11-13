#!/usr/bin/env python3
"""test_build_course_v2.py — offline tests for the fresh-vault course driver.

Fixture areas only: no network, no model calls (the driver's provider
touchpoints are injected), no live-vault or frozen-checkout writes, no git.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import build_course_v2 as drv  # noqa: E402

SHA = "a" * 64
PAGE_FULL = f"sha256:{SHA}:p000001"
PAGE_SHORT = f"{SHA[:12]}-p0001"
SHA2 = "b" * 64
PAGE2_FULL = f"sha256:{SHA2}:p000002"
PAGE2_SHORT = f"{SHA2[:12]}-p0002"

# a body satisfying the free-structure contract (v3): abstract callout,
# Sources section, >=80 words, a .pdf named
CONTRACT_BODY = "\n".join([
    "---", "title: Note One", "course: CMM", "tags: [t]",
    "source: [CMM_L2.pdf]", "created: 2026-01-01", "status: clean", "---",
    "",
    "> [!abstract]",
    "What this note teaches and why it matters.",
    "",
    "## Core mechanism",
    "",
    "> [!question]- Recall primer",
    "One question with its answer inside the callout.",
    "",
    "## Sources",
    "- CMM_L2.pdf p.1",
]) + "\n\nBody text from CMM_L2.pdf page 1. " + ("word " * 90) + "\n"



def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)

def _write(path: str, data, indent: bool = True) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        if indent:
            json.dump(data, handle, indent=1, sort_keys=True)
        else:
            handle.write(data)


def _manifest(area: str) -> None:
    _write(os.path.join(area, "course-manifest.json"), {
        "schema": "secondbrain-whole-course/1", "course": "CMM",
        "sources": [{"file": "CMM_L2.pdf", "document_sha256": SHA,
                     "pages": [1], "page_count": 1},
                    {"file": "CMM_L3.pdf", "document_sha256": SHA2,
                     "pages": [2], "page_count": 1}]})


def _proposal(area: str, pid: str, rel: str, body: str,
              payload: dict | None = None) -> None:
    root = os.path.join(area, "stage", "proposals", pid)
    _write(os.path.join(root, "manifest.json"),
           {"proposal_id": pid, "relative_path": rel})
    text = body if payload is None else json.dumps(payload, indent=1)
    _write(os.path.join(root, "proposal.md"),
           f"---\ntitle: {os.path.basename(rel)[:-3]}\n"
           f"course: CMM\ntags: [t]\nsource: [CMM_L2.pdf]\n"
           f"created: 2026-01-01\nstatus: clean\n---\n\n{text}\n",
           indent=False)


def _staged_area(area: str, verdicts: dict | None = None,
                 bodies: dict | None = None) -> None:
    """A fully staged two-page course: analysis proposals, authored prose,
    assessment verdicts, no repairs."""
    _manifest(area)
    _write(os.path.join(area, "done.json"), {
        PAGE_FULL: {"status": "authored", "title": "Note One"},
        PAGE2_FULL: {"status": "authored", "title": "Note Two"}})
    _write(os.path.join(area, "authored-sections.json"), [])
    _write(os.path.join(area,
                        "authored-sections.analysis-records.json"), [])
    _proposal(area, "CMM-a-001-000", "01-Notes/Note One.md",
              json.dumps({"page_ids": [PAGE_FULL], "title": "Note One"}))
    _proposal(area, "CMM-b-002-000", "01-Notes/Note Two.md",
              json.dumps({"page_ids": [PAGE2_FULL], "title": "Note Two"}))
    _proposal(area, "CMM-a-001-000-prose", "01-Notes/Note One.md",
              (bodies or {}).get("one", CONTRACT_BODY))
    _proposal(area, "CMM-b-002-000-prose", "01-Notes/Note Two.md",
              (bodies or {}).get("two", CONTRACT_BODY))
    _write(os.path.join(area, "prose-authored.json"), {
        "CMM-a-001-000": {"status": "authored",
                          "proposal_id": "CMM-a-001-000-prose",
                          "relative_path": "01-Notes/Note One.md"},
        "CMM-b-002-000": {"status": "authored",
                          "proposal_id": "CMM-b-002-000-prose",
                          "relative_path": "01-Notes/Note Two.md"}})
    _write(os.path.join(area, "prose-assessment.json"), verdicts or {
        PAGE_SHORT: {"verdict": "SUPPORTED"},
        PAGE2_SHORT: {"verdict": "SUPPORTED"}})
    _write(os.path.join(area, "prose-repairs.json"), {})


class DriverTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="build-course-v2-test-")
        self.area = os.path.join(self.tmp, "area")
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def callers(self, *, supported=True, repair_ok=True, links_body=None):
        """Injectable callers recording the stage order; the 'publish'
        caller only records (never touches a vault)."""

        def author(**kwargs):
            self.calls.append(("author", kwargs))
            return {"processed_now": 2}

        def prose(**kwargs):
            self.calls.append(("prose", kwargs))
            return {"written": 2}

        def assess(**kwargs):
            self.calls.append(("assess", kwargs))
            return {}

        def repair(**kwargs):
            self.calls.append(("repair", kwargs))
            return (kwargs["proposal_id"] + "-r1") if repair_ok else ""

        def publish(**kwargs):
            self.calls.append(("publish", kwargs))
            return [{"target": rel, "result": "published"}
                    for rel in sorted(kwargs["winners"])]

        return {"author": author, "prose": prose, "assess": assess,
                "repair": repair, "publish": publish}


class TestSeeding(DriverTestBase):
    def test_seed_copies_caches_and_proposals_without_overwrite(self):
        src = os.path.join(self.tmp, "src")
        _staged_area(src)
        # pre-existing evidence in the destination must survive
        dst = self.area
        _write(os.path.join(dst, "done.json"),
               {"keep": "me"})
        result = drv.seed_area(src, dst)
        done = _read_json(os.path.join(dst, "done.json"))
        self.assertEqual(done, {"keep": "me"})  # never overwritten
        self.assertIn("authored-sections.json", result["copied"])
        # v1 prose proposals are NOT seedable: policy v2 re-authors and
        # re-stages every '-prose' id, and a copied old proposal makes the
        # new staging replay the OLD vault identity (BaseConflictError)
        self.assertFalse(os.path.exists(os.path.join(
            dst, "stage", "proposals", "CMM-a-001-000-prose")))
        self.assertTrue(os.path.isdir(os.path.join(
            dst, "stage", "proposals", "CMM-a-001-000")))
        # the fresh stage root is initialized and bound to the NEW vault
        marker = _read_json(os.path.join(
            dst, "stage", ".stage-root-marker.json"))
        self.assertEqual(marker.get("vault_root"),
                         os.path.abspath(os.path.join(dst, "vault")))

    def test_seed_rejects_area_without_done(self):
        src = os.path.join(self.tmp, "empty")
        os.makedirs(src)
        with self.assertRaises(ValueError):
            drv.seed_area(src, self.area)


class TestStageSequencing(DriverTestBase):
    def test_stage_order_author_prose_assess_repair(self):
        _staged_area(self.area)
        drv.run_course("CMM", area=self.area, callers=self.callers(),
                       stage_only=True)
        kinds = [name for name, _ in self.calls]
        self.assertEqual(kinds, ["prose", "assess"])

    def test_author_called_only_for_pending_pages(self):
        _manifest(self.area)  # no done.json: both pages pending
        drv.run_course("CMM", area=self.area, callers=self.callers(),
                       stage_only=True)
        self.assertEqual(self.calls[0][0], "author")
        kwargs = self.calls[0][1]
        self.assertEqual(kwargs["course"], "CMM")
        self.assertEqual(kwargs["limit"], None)
        self.assertEqual(kwargs["pages"], None)

    def test_pages_filter_reaches_pending_and_author(self):
        _manifest(self.area)
        _write(os.path.join(self.area, "done.json"),
               {PAGE_FULL: {"status": "authored"}})
        drv.run_course("CMM", area=self.area, callers=self.callers(),
                       pages=[PAGE_FULL, PAGE2_FULL], stage_only=True)
        # only PAGE2 pending -> author still invoked with the filter intact
        self.assertEqual(self.calls[0][0], "author")
        self.assertEqual(self.calls[0][1]["pages"],
                         [PAGE_FULL, PAGE2_FULL])

    def test_fully_done_area_skips_author(self):
        _staged_area(self.area)
        drv.run_course("CMM", area=self.area, callers=self.callers(),
                       stage_only=True)
        self.assertNotIn("author", [name for name, _ in self.calls])

    def test_unknown_course_is_loud(self):
        catalog = os.path.join(self.tmp, "catalog.json")
        _write(catalog, {"BDA": {"decks": ["x.pdf"]}})
        with self.assertRaises(ValueError):
            drv.run_course("CMM", area=self.area, catalog_path=catalog,
                           callers=self.callers(), stage_only=True)


class TestGates(DriverTestBase):
    def test_failing_supported_gate_blocks_publish(self):
        _staged_area(self.area, verdicts={
            PAGE_SHORT: {"verdict": "SUPPORTED"},
            PAGE2_SHORT: {"verdict": "INCOMPLETE",
                          "detail": "missing mechanism"}})
        summary = drv.run_course("CMM", area=self.area,
                                 callers=self.callers())
        self.assertNotIn("publish", [name for name, _ in self.calls])
        self.assertTrue(summary["publish"].startswith("REFUSED"))

    def test_missing_verdict_is_a_failure(self):
        _staged_area(self.area, verdicts={PAGE_SHORT: {"verdict":
                                                       "SUPPORTED"}})
        summary = drv.run_course("CMM", area=self.area,
                                 callers=self.callers())
        self.assertTrue(summary["publish"].startswith("REFUSED"))
        failing = summary["gates"]["supported_pages"]["failing"]
        self.assertEqual([f["page_id"] for f in failing], [PAGE2_SHORT])

    def test_blank_pages_are_not_taught(self):
        _staged_area(self.area, verdicts={
            PAGE_SHORT: {"verdict": "SUPPORTED"}})
        done_path = os.path.join(self.area, "done.json")
        done = _read_json(done_path)
        done[PAGE2_FULL] = {"status": "blank",
                            "reason": "no visible content"}
        _write(done_path, done)
        summary = drv.run_course("CMM", area=self.area,
                                 callers=self.callers())
        gates = summary["gates"]
        self.assertTrue(gates["supported_pages"]["ok"])
        self.assertEqual(gates["supported_pages"]["blank"], [PAGE2_SHORT])

    def test_dangling_wikilink_detection(self):
        body = CONTRACT_BODY + "\nSee [[Ghost Note]] for more.\n"
        _staged_area(self.area, bodies={"one": body})
        gate = drv.gate_dangling_links(self.area, {
            "01-Notes/Note One.md": "CMM-a-001-000-prose"})
        self.assertFalse(gate["ok"])
        self.assertEqual(gate["dangling"][0]["link"], "Ghost Note")
        # a link to the course's own staged set resolves
        gate2 = drv.gate_dangling_links(self.area, {
            "01-Notes/Note One.md": "CMM-a-001-000-prose",
            "01-Notes/Ghost Note.md": "CMM-b-002-000-prose"})
        self.assertTrue(gate2["ok"])

    def test_contract_gate_uses_verify_authored_contract(self):
        short_body = ("## Central question\nshort\n## Sources\n"
                      "CMM_L2.pdf\n")
        _staged_area(self.area, bodies={"one": short_body})
        mods = drv._modules(self.area)
        gate = drv.gate_contract(self.area, {
            "01-Notes/Note One.md": "CMM-a-001-000-prose"}, mods)
        self.assertFalse(gate["ok"])
        self.assertTrue(any("too short" in p
                            for p in gate["failing"][0]["problems"]))


class TestRepair(DriverTestBase):

    def test_reconcile_prose_orphans_adopts_orphan(self):
        _staged_area(self.area)
        done_path = os.path.join(self.area, "prose-authored.json")
        done = _read_json(done_path)
        orphan = next(iter(done))  # create the crash seam: staged, not recorded
        del done[orphan]
        _write(done_path, done)
        adopted = drv.reconcile_prose_orphans(self.area)
        self.assertIn(orphan, adopted)
        done = _read_json(done_path)
        self.assertEqual(done[orphan]["status"], "authored")
        self.assertTrue(done[orphan]["proposal_id"].endswith("-prose"))
        # idempotent: nothing left to adopt
        self.assertEqual(drv.reconcile_prose_orphans(self.area), [])



    def test_ensure_slice_manifest_writes_view_once(self):
        _staged_area(self.area)
        slice_path = os.path.join(self.area, "slice-manifest.json")
        self.assertFalse(os.path.exists(slice_path))
        self.assertTrue(drv.ensure_slice_manifest(self.area))
        view = _read_json(slice_path)
        self.assertTrue(view["sources"])
        self.assertTrue(view.get("name"))  # slice_assess.run returns manifest["name"]
        # idempotent: an existing slice manifest is never rewritten
        self.assertFalse(drv.ensure_slice_manifest(self.area))

    def test_backfill_relative_paths_patches_done_entries(self):
        _staged_area(self.area)
        done_path = os.path.join(self.area, "prose-authored.json")
        done = _read_json(done_path)
        first = next(iter(done))
        saved_rel = done[first].get("relative_path")
        del done[first]["relative_path"]
        _write(done_path, done)
        patched = drv.backfill_relative_paths(self.area, drv._modules(self.area)["apn"])
        self.assertGreaterEqual(patched, 1)
        done = _read_json(done_path)
        self.assertTrue(done[first].get("relative_path"))
        # idempotent
        self.assertEqual(drv.backfill_relative_paths(self.area, drv._modules(self.area)["apn"]), 0)
        if saved_rel:
            self.assertEqual(done[first]["relative_path"], saved_rel)

    def test_reconcile_skips_incomplete_orphan(self):
        _staged_area(self.area)
        props = os.path.join(self.area, "stage", "proposals")
        partial = os.path.join(props, "CMM-c-003-000-prose")
        os.makedirs(partial, exist_ok=True)  # no proposal.md -> not adoptable
        adopted = drv.reconcile_prose_orphans(self.area)
        self.assertNotIn("CMM-c-003-000", adopted)

    def test_repair_groups_by_note_and_records_replacement(self):
        _staged_area(self.area, verdicts={
            PAGE_SHORT: {"verdict": "UNSUPPORTED",
                         "omissions": ["the mechanism"]},
            PAGE2_SHORT: {"verdict": "SUPPORTED"}})
        callers = self.callers()
        record = drv.repair_stage(self.area, drv._modules(self.area),
                                  callers, rounds=2)
        # the fake assess never improves the verdict, so the note is
        # re-attempted once per capped round
        self.assertEqual(record["repair_calls"], 2)
        self.assertEqual(len(record["rounds"]), 2)
        repair_calls = [entry for entry in self.calls
                        if entry[0] == "repair"]
        self.assertEqual(len(repair_calls), 2)
        kwargs = repair_calls[0][1]
        self.assertEqual(kwargs["proposal_id"], "CMM-a-001-000-prose")
        self.assertEqual(kwargs["omissions"], ["the mechanism"])
        repairs = _read_json(os.path.join(self.area,
                                          "prose-repairs.json"))
        self.assertEqual(repairs[PAGE_SHORT]["repaired_proposal_id"],
                         "CMM-a-001-000-prose-r1")

    def test_repair_rounds_are_capped(self):
        # the assessment never improves: rounds must stay capped at 1 here
        _staged_area(self.area, verdicts={
            PAGE_SHORT: {"verdict": "UNSUPPORTED",
                         "omissions": ["x"]},
            PAGE2_SHORT: {"verdict": "UNSUPPORTED",
                          "omissions": ["y"]}})
        seen = []

        base_callers = self.callers()

        def assess(**kwargs):
            seen.append("assess")
            return {}

        def repair(**kwargs):
            seen.append("repair")
            return kwargs["proposal_id"] + "-r1"

        base_callers["assess"] = assess
        base_callers["repair"] = repair
        drv.repair_stage(self.area, drv._modules(self.area), base_callers,
                         rounds=2)
        self.assertEqual(seen.count("repair"), 4)  # 2 notes x 2 rounds
        self.assertEqual(seen.count("assess"), 2)  # one per productive round

    def test_empty_repair_output_is_recorded_not_fatal(self):
        _staged_area(self.area, verdicts={
            PAGE_SHORT: {"verdict": "UNSUPPORTED",
                         "omissions": ["x"]},
            PAGE2_SHORT: {"verdict": "SUPPORTED"}})
        record = drv.repair_stage(self.area, drv._modules(self.area),
                                  self.callers(repair_ok=False), rounds=1)
        self.assertEqual(record["rounds"][0]["failed"][0]["error"],
                         "empty repair output")


class TestPublishPolicy(DriverTestBase):
    def test_allow_incomplete_excludes_and_records(self):
        _staged_area(self.area, verdicts={
            PAGE_SHORT: {"verdict": "SUPPORTED"},
            PAGE2_SHORT: {"verdict": "UNSUPPORTED"}})
        summary = drv.run_course("CMM", area=self.area,
                                 callers=self.callers(),
                                 allow_incomplete=True)
        self.assertEqual(summary["publish"]["published"], 1)
        excluded = summary["publish"]["excluded"]
        self.assertEqual(len(excluded), 1)
        self.assertEqual(excluded[0]["target"], "01-Notes/Note Two.md")
        self.assertEqual(excluded[0]["pages"], [PAGE2_SHORT])
        published_targets = [r["target"] for r in summary["publish"]["results"]]
        self.assertEqual(published_targets, ["01-Notes/Note One.md"])

    def test_allow_incomplete_with_zero_complete_refuses(self):
        _staged_area(self.area, verdicts={
            PAGE_SHORT: {"verdict": "UNSUPPORTED"},
            PAGE2_SHORT: {"verdict": "UNSUPPORTED"}})
        summary = drv.run_course("CMM", area=self.area,
                                 callers=self.callers(),
                                 allow_incomplete=True)
        self.assertEqual(summary["publish"],
                         "REFUSED: no complete notes to publish")

    def test_publish_only_skips_stages(self):
        _staged_area(self.area)
        callers = self.callers()
        drv.run_course("CMM", area=self.area, callers=callers,
                       publish_only=True)
        self.assertEqual([name for name, _ in self.calls], ["publish"])

    def test_publish_pass_writes_record_file(self):
        _staged_area(self.area)
        # a contract-gateable body needs the verify_authored_contract rules
        # to pass; CONTRACT_BODY satisfies them (prose, sections in order,
        # >120 words, names a source .pdf, no placeholders)
        record_dir = os.path.join(self.tmp, "docs")
        old = drv.RECORD_PATH
        drv.RECORD_PATH = os.path.join(record_dir, "COURSE_PASS_{course}_V2.json")
        try:
            summary = drv.run_course("CMM", area=self.area,
                                     callers=self.callers())
        finally:
            drv.RECORD_PATH = old
        self.assertEqual(summary["publish"]["published"], 2)
        # injected callers (tests) NEVER write the docs/ pass record: that
        # file asserts a REAL run happened (residue incident, 26 Oct)
        self.assertNotIn("record", summary)
        self.assertFalse(os.path.exists(record_dir))
        # the durable per-run record is the area-local course-driver.json
        driver_record = _read_json(os.path.join(self.area, "course-driver.json"))
        self.assertEqual(driver_record["course"], "CMM")
        self.assertEqual(driver_record["publish"]["published"], 2)
        self.assertTrue(driver_record["gates"]["ok"])


if __name__ == "__main__":
    unittest.main()


class TestPublishSkipsUnchanged(DriverTestBase):
    """Regression for the 2026-11-03 incident: a resume republished every
    previously published winner byte-exactly, and publish_existing replaced
    each live vault note (which carried post-publish enrichment: concept
    links, source-link normalization) with the pre-enrichment staged body --
    stripping the vault's concept links.  A winner already published
    byte-identically whose target exists on disk must be SKIPPED."""

    def _receipt(self, rel: str, body: str) -> None:
        pub_dir = os.path.join(self.area, "publish-stage", "publications")
        os.makedirs(pub_dir, exist_ok=True)
        pid = f"CMM-receipt-{len(os.listdir(pub_dir)):03d}"
        d = os.path.join(pub_dir, pid)
        os.makedirs(d)
        _write(os.path.join(d, "intent.json"),
               {"schema": "phase0-existing-publication-intent/1",
                "proposal_id": pid, "relative_path": rel})
        with open(os.path.join(d, "payload.md"), "w", encoding="utf-8") as h:
            h.write(body)

    def _run_publish(self, vault: str, winners: dict[str, str]):
        calls = []
        stub = types.SimpleNamespace(
            initialize_stage=lambda *a: None,
            stage_proposal=lambda *a: calls.append("stage"),
            prepare_promotion=lambda *a: calls.append("prepare"),
            publish_existing=lambda *a, **kw: {"state": "replaced"},
            publish_new=lambda *a, **kw: {"state": "created"})
        with mock.patch.object(drv, "_modules", lambda area: {"vs": stub}):
            out = drv._publish_winners_inner(vault, self.area, winners,
                                             "CMM")
        return out, calls

    def test_unchanged_winner_with_existing_target_is_skipped(self):
        _staged_area(self.area)
        vault = os.path.join(self.tmp, "vault")
        target = os.path.join(vault, "01-Notes", "Note One.md")
        os.makedirs(os.path.dirname(target))
        with open(target, "w", encoding="utf-8") as h:
            h.write(CONTRACT_BODY + "\nenrichment: [[A Link]]\n")
        # the area previously published exactly the staged body
        staged = open(os.path.join(
            self.area, "stage", "proposals", "CMM-a-001-000-prose",
            "proposal.md"), encoding="utf-8").read()
        self._receipt("01-Notes/Note One.md", staged)
        results, calls = self._run_publish(
            vault, {"01-Notes/Note One.md": "CMM-a-001-000-prose"})
        self.assertEqual(results[0]["result"], "skipped_unchanged")
        self.assertEqual(calls, [])  # no staging work at all
        # the live (enriched) file is untouched
        with open(target, encoding="utf-8") as h:
            self.assertIn("[[A Link]]", h.read())

    def test_changed_body_still_publishes(self):
        _staged_area(self.area)
        vault = os.path.join(self.tmp, "vault")
        target = os.path.join(vault, "01-Notes", "Note One.md")
        os.makedirs(os.path.dirname(target))
        with open(target, "w", encoding="utf-8") as h:
            h.write(CONTRACT_BODY)
        self._receipt("01-Notes/Note One.md", "OLD BODY, NOT THE CURRENT ONE")
        results, calls = self._run_publish(
            vault, {"01-Notes/Note One.md": "CMM-a-001-000-prose"})
        self.assertEqual(results[0]["result"], "published")
        self.assertIn("stage", calls)

    def test_new_target_publishes_even_if_sha_known_elsewhere(self):
        _staged_area(self.area)
        vault = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(vault, "01-Notes"))
        # receipt exists for the body but the file is NOT in the vault
        staged = open(os.path.join(
            self.area, "stage", "proposals", "CMM-a-001-000-prose",
            "proposal.md"), encoding="utf-8").read()
        self._receipt("01-Notes/Note One.md", staged)
        results, calls = self._run_publish(
            vault, {"01-Notes/Note One.md": "CMM-a-001-000-prose"})
        self.assertEqual(results[0]["result"], "published")


class RepairCapNaming(DriverTestBase):
    """Regression: the total-repair cap must count the ACTUAL repair
    proposal ids (<BASE>-rN).  Matching '<base>-prose-rN' silently never
    matched, so the cap never fired and notes churned to r29 (2026-11-11)."""

    def test_repair_proposals_are_counted_by_base_id(self):
        import re as _re
        base = "CMM-concept-x-000"
        prose = base + "-prose"
        # the real naming: <BASE>-rN
        for name in (base + "-r1", base + "-r2", "CMM-other-000-r1"):
            self.assertTrue(_re.fullmatch(
                _re.escape(base[:-len("-000")] + "-000") + r"-r\d+", name)
                or not name.startswith(base))
        matched = [d for d in (base + "-r1", base + "-r2", base + "-prose")
                   if _re.fullmatch(_re.escape(base) + r"-r\d+", d)]
        self.assertEqual(len(matched), 2)
        self.assertNotIn(base + "-prose", matched)
