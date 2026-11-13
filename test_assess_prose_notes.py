"""Offline tests for the assessment record, its identity binding and the
repair targets.

Fixture-only: temporary directories, no real stage, no network, no model.
They pin what the record keeps (the reasons, not just the verdict), that a
verdict is DERIVED from the latest raw response whose recorded payload
matches the current identity exactly (prompt, trusted source, page AND a
verified image fingerprint), and that one merged note is repaired once for
all the pages it carries.

The trusted source is real: the fixture PDF's actual bytes hash to the
manifest digest, so _trusted_image's file verification is exercised, not
bypassed.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
from contextlib import contextmanager

import assess_prose_notes as apn
import repair_prose_notes as rp

FM = "---\ntitle: t\n---\n"

import pymupdf
with pymupdf.open() as fixture_pdf:
    for _ in range(3):
        fixture_pdf.new_page()
    TRUSTED_PDF = fixture_pdf.tobytes()
TRUSTED_DIGEST = hashlib.sha256(TRUSTED_PDF).hexdigest()
DG = TRUSTED_DIGEST[:12]
TRUSTED_RENDER = b"deterministic-render-bytes"


def _pid(n: int) -> str:
    """A page id carrying the FULL trusted digest, as production does."""
    return f"{TRUSTED_DIGEST}-p{n:06d}"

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

BODY = "## Explanation\n\nthe original body\n"
REPAIRED_BODY = "## Explanation\n\nthe repaired body\n"


def _write(path: str, payload) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if isinstance(payload, bytes):
        with open(path, "wb") as handle:
            handle.write(payload)
        return
    text = payload if isinstance(payload, str) else json.dumps(payload)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


@contextmanager
def _trusted_source(tmp: str, digest: str | None = None,
                    render: bytes = TRUSTED_RENDER):
    """A trusted source whose ACTUAL bytes hash to the manifest digest,
    plus a deterministic render — so identities bind a verifiable image."""
    pdf = os.path.join(tmp, "CMM_L1.pdf")
    _write(pdf, TRUSTED_PDF)
    spec = {"document_sha256": digest or TRUSTED_DIGEST, "pages": [1, 2, 3],
            "file": pdf}
    real = (apn.slice_assess.load_manifest, apn.slice_assess._render_page,
            apn.slice_assess._accepted_render)
    apn.slice_assess.load_manifest = lambda root=None: {"sources": [spec]}
    apn.slice_assess._render_page = lambda spec_, page_: render
    apn.slice_assess._accepted_render = lambda sha: None
    try:
        yield spec
    finally:
        (apn.slice_assess.load_manifest, apn.slice_assess._render_page,
         apn.slice_assess._accepted_render) = real


def _proposal(area: str, name: str, pages: list[str]) -> None:
    payload = {"page_ids": [f"sha256:{page.split('-p')[0]}:p{int(page.split('-p')[1]):06d}"
                            for page in pages],
               "title": name}
    _write(os.path.join(area, "stage", "proposals", name, "proposal.md"),
           FM + json.dumps(payload) + "\n")


def _prose(area: str, name: str, body: str = BODY) -> None:
    _write(os.path.join(area, "stage", "proposals", name, "proposal.md"),
           FM + body)
    _write(os.path.join(area, "stage", "proposals", name, "manifest.json"),
           {"relative_path": "CMM_L1.pdf"})


def _sections(area: str, name: str,
              pages: list[str]
              ) -> tuple[list[dict], list[dict[str, str]],
                         dict[str, dict[str, str]]]:
    """The sections build_sections() derives for one staged note."""
    _proposal(area, name[:-len("-prose")], pages)
    _prose(area, name)
    return apn.build_sections(area)


def _identity(area: str, sections: list[dict], bodies: dict,
              page: str) -> dict:
    """The page's identity with a VERIFIED image binding (real file hash)."""
    with _trusted_source(area):
        identities = apn._identities(area, sections, bodies)
    return identities[page]


def _raw(area: str, name: str, parsed, identity: dict | None = None,
         age: float = 0, drop: tuple[str, ...] = (),
         mutate: dict | None = None) -> None:
    """A stored dispatch record with its verifiable payload metadata."""
    record = {"text": "```json\n" + json.dumps(parsed) + "\n```"}
    if identity:
        record.update({field: identity[field]
                       for field in apn.IDENTITY_FIELDS
                       if field in identity})
        record["model"] = "gemini"
    for field in drop:
        record.pop(field, None)
    if mutate:
        record.update(mutate)
    path = os.path.join(area, "results", name)
    _write(path, record)
    if age:
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))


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

    def test_a_verdict_outside_the_schema_is_not_an_assessment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ({"verdict": "UNASSESSED"}, {"verdict": None},
                        {"verdict": "SURE_THING"}):
                path = os.path.join(tmp, "p.json")
                _write(path, {"text": json.dumps(bad)})
                self.assertIsNone(apn._read_result(path))

    def test_the_newest_numbered_attempt_wins_over_a_touched_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            _raw(tmp, "d-p0001.json", {"verdict": "INCOMPLETE"})
            _raw(tmp, "d-p0001.r20.json", {"verdict": "SUPPORTED"})
            future = time.time() + 9999
            os.utime(os.path.join(tmp, "results", "d-p0001.json"),
                     (future, future))
            newest = apn._newest_result(tmp, "d-p0001")
            assert newest is not None
            self.assertTrue(newest.endswith(".r20.json"))


class IdentityTests(unittest.TestCase):
    PAGE = f"{DG}-p0001"

    def _area(self, tmp: str) -> tuple[list[dict], list[dict[str, str]], dict]:
        sections, refused, bodies = _sections(
            tmp, "CMM-x-prose", [_pid(1), _pid(2)])
        self.assertEqual(refused, [])
        return sections, refused, bodies

    def _full_raw(self, tmp: str, parsed, identity: dict | None = None,
                  name: str | None = None, **kwargs) -> str:
        name = name or (self.PAGE + ".json")
        _raw(tmp, name, parsed, identity=identity, **kwargs)
        return os.path.join(tmp, "results", name)

    def test_the_digest_label_is_verified_against_actual_file_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            # a manifest whose digest LABEL does not match the real bytes
            # binds no image: the label alone is not trusted
            with _trusted_source(tmp, digest="f" * 64):
                identities = apn._identities(tmp, sections, bodies)
            self.assertNotIn("image_sha256", identities[self.PAGE])
            # and a wrongly labelled page yields no accepted record
            record, _un = apn._assessed(tmp, identities)
            self.assertNotIn(self.PAGE, record)

    def test_a_valid_cache_needs_the_full_verified_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            self.assertIn("image_sha256", identity)
            path = self._full_raw(tmp, {"verdict": "SUPPORTED"}, identity)
            self.assertIsNotNone(apn._raw_record(path, identity))
            record, _un = apn._assessed(tmp, {self.PAGE: identity})
            self.assertEqual(record[self.PAGE]["verdict"], "SUPPORTED")
            self.assertTrue(record[self.PAGE]["image_verified"])
            self.assertFalse(record[self.PAGE]["independent"])

    def test_a_verdict_without_raw_evidence_is_not_authority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            # a persisted SUPPORTED summary with NO raw behind it is a
            # derived cache nobody can validate: not coverage
            _write(os.path.join(tmp, "prose-assessment.json"),
                   {self.PAGE: dict(apn._summary({"verdict": "SUPPORTED"}),
                                    identity=identity)})
            record, _un = apn._assessed(tmp, {self.PAGE: identity})
            self.assertNotIn(self.PAGE, record)

    def test_a_verdict_bound_to_a_changed_note_is_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            self._full_raw(tmp, {"verdict": "SUPPORTED"}, identity)
            # the note is re-authored: the prompt identity changes, so the
            # old raw no longer matches and the verdict must not survive
            _prose(tmp, "CMM-x-prose", "## Explanation\n\na DIFFERENT body\n")
            new_sections, _r, new_bodies = apn.build_sections(tmp)
            with _trusted_source(tmp):
                identities = apn._identities(tmp, new_sections, new_bodies)
            record, _un = apn._assessed(tmp, identities)
            self.assertNotIn(self.PAGE, record)

    def test_an_unchanged_matching_raw_replay_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            self._full_raw(tmp,
                           {"verdict": "SUPPORTED", "claims": [],
                            "omissions": []}, identity)
            record, unassessed = apn._assessed(tmp, {self.PAGE: identity})
            self.assertEqual(record[self.PAGE]["verdict"], "SUPPORTED")
            self.assertEqual(unassessed, [])

    def test_a_copy_or_touch_does_not_change_validity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            self._full_raw(tmp, {"verdict": "SUPPORTED"}, identity)
            _raw(tmp, self.PAGE + ".r20.json", {"verdict": "SUPPORTED"},
                 identity=identity)
            future = time.time() + 9999
            os.utime(os.path.join(tmp, "results", self.PAGE + ".json"),
                     (future, future))
            record, _un = apn._assessed(tmp, {self.PAGE: identity})
            self.assertEqual(record[self.PAGE]["verdict"], "SUPPORTED")

    def test_raw_metadata_missing_or_mismatched_is_never_trusted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            self._full_raw(tmp, {"verdict": "SUPPORTED"}, identity,
                           drop=("prompt_sha256",))
            self._full_raw(tmp, {"verdict": "SUPPORTED"}, identity,
                           name=self.PAGE + ".r20.json",
                           mutate={"document_sha256": "deadbeef" * 8})
            record, _un = apn._assessed(tmp, {self.PAGE: identity})
            self.assertNotIn(self.PAGE, record)

    def test_the_latest_matching_malformed_attempt_leaves_unassessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            self._full_raw(tmp, {"verdict": "SUPPORTED"}, identity)
            later = self._full_raw(tmp, {"verdict": "CONTRADICTED"}, identity,
                                   name=self.PAGE + ".r1.json")
            with open(later, encoding="utf-8") as handle:
                data = json.load(handle)
            data["text"] = '{"verdict": "CONTRA'   # truncated, metadata kept
            _write(later, data)
            record, unassessed = apn._assessed(tmp, {self.PAGE: identity})
            self.assertNotIn(self.PAGE, record)
            self.assertIn(self.PAGE, unassessed)

    def test_a_failed_refresh_leaves_the_page_unassessed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            path = self._full_raw(tmp, {"verdict": "SUPPORTED"}, identity)
            record, _un = apn._assessed(
                tmp, {self.PAGE: identity}, skip={self.PAGE})
            self.assertNotIn(self.PAGE, record)
            self.assertTrue(os.path.exists(path))

    def test_an_identity_without_an_image_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, _refused, bodies = self._area(tmp)
            identity = _identity(tmp, sections, bodies, self.PAGE)
            partial = {k: v for k, v in identity.items()
                       if k != "image_sha256"}
            path = os.path.join(tmp, "results", self.PAGE + ".json")
            _raw(tmp, self.PAGE + ".json", {"verdict": "SUPPORTED"},
                 identity=partial)
            self.assertIsNone(apn._raw_record(path, partial),
                              "omitting the image skipped validation")
            record, _un = apn._assessed(tmp, {self.PAGE: partial})
            self.assertNotIn(self.PAGE, record)


class AttemptOrderTests(unittest.TestCase):
    PAGE = f"{DG}-p0001"

    def _two_attempts(self, tmp: str, latest: dict) -> tuple[dict, str, str]:
        sections, _refused, bodies = _sections(
            tmp, "CMM-x-prose", [_pid(1)])
        identity = _identity(tmp, sections, bodies, self.PAGE)
        base = os.path.join(tmp, "results", self.PAGE + ".json")
        later = os.path.join(tmp, "results", self.PAGE + ".r1.json")
        _raw(tmp, self.PAGE + ".json", {"verdict": "SUPPORTED"},
             identity=identity)
        _raw(tmp, self.PAGE + ".r1.json", latest, identity=identity)
        return identity, base, later

    def test_attempt_order_is_numeric_not_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            identity, base, _later = self._two_attempts(
                tmp, {"verdict": "CONTRADICTED"})
            future = time.time() + 9999
            os.utime(base, (future, future))
            record, _un = apn._assessed(tmp, {self.PAGE: identity})
            self.assertEqual(record[self.PAGE]["verdict"], "CONTRADICTED")


class RefreshEvidenceTests(unittest.TestCase):
    PAGE = f"{DG}-p0001"

    def _refresh_area(self, tmp: str) -> tuple[dict, str]:
        sections, _refused, bodies = _sections(
            tmp, "CMM-x-prose", [_pid(1)])
        identity = _identity(tmp, sections, bodies, self.PAGE)
        path = os.path.join(tmp, "results", self.PAGE + ".json")
        _raw(tmp, self.PAGE + ".json", {"verdict": "SUPPORTED"},
             identity=identity)
        return identity, path

    def test_a_failed_refresh_accepts_no_untouched_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            identity, path = self._refresh_area(tmp)

            def no_response(**kwargs):
                future = time.time() + 60
                os.utime(path, (future, future))
                return {"dispatched": 0}

            real = apn.slice_assess.run
            apn.slice_assess.run = no_response
            try:
                with _trusted_source(tmp):
                    result = apn.run(tmp, only=[self.PAGE], refresh=True)
            finally:
                apn.slice_assess.run = real
            self.assertEqual(result["assessed_total"], 0)
            self.assertIn(self.PAGE, result["unassessed"])
            self.assertTrue(os.path.exists(path))

    def test_a_refresh_accepts_a_genuinely_new_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            identity, _path = self._refresh_area(tmp)

            def new_response(**kwargs):
                _raw(tmp, self.PAGE + ".json", {"verdict": "CONTRADICTED"},
                     identity=identity)
                return {"dispatched": 1}

            real = apn.slice_assess.run
            apn.slice_assess.run = new_response
            try:
                with _trusted_source(tmp):
                    result = apn.run(tmp, only=[self.PAGE], refresh=True)
            finally:
                apn.slice_assess.run = real
            self.assertEqual(result["assessed_total"], 1)
            self.assertEqual(result["verdicts"][self.PAGE]["verdict"],
                             "CONTRADICTED")


class RepairSubstitutionTests(unittest.TestCase):
    def test_a_merged_repaired_note_appears_once_with_the_repaired_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = [f"{DG}-p0001", f"{DG}-p0002"]
            _proposal(tmp, "CMM-x", pages)
            _prose(tmp, "CMM-x-prose")
            _prose(tmp, "CMM-x-prose-r1", REPAIRED_BODY)
            _write(os.path.join(tmp, "prose-repairs.json"), {
                pages[0]: {"status": "repaired", "proposal_id": "CMM-x-prose",
                           "repaired_proposal_id": "CMM-x-prose-r1"},
                pages[1]: {"status": "repaired", "proposal_id": "CMM-x-prose",
                           "repaired_proposal_id": "CMM-x-prose-r1"}})
            sections, refused, bodies = apn.build_sections(tmp)
            self.assertEqual([s["text"] for s in sections],
                             [REPAIRED_BODY.strip()])
            self.assertEqual(refused, [])
            self.assertEqual(apn.pages_of(sections),
                             [f"{DG}-p0001", f"{DG}-p0002"])
            self.assertEqual(bodies[f"sha256:{DG}:p000001"]["body_id"],
                             "CMM-x-prose-r1")

    def test_a_missing_repair_payload_refuses_the_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _proposal(tmp, "CMM-x", [f"{DG}-p0001"])
            _prose(tmp, "CMM-x-prose")
            _write(os.path.join(tmp, "prose-repairs.json"), {
                f"{DG}-p0001": {
                    "status": "repaired", "proposal_id": "CMM-x-prose",
                    "repaired_proposal_id": "CMM-x-prose-r9"}})
            sections, refused, _bodies = apn.build_sections(tmp)
            self.assertEqual(sections, [])
            self.assertEqual(len(refused), 1)
            self.assertIn("missing", refused[0]["reason"])

    def test_conflicting_replacement_identities_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _proposal(tmp, "CMM-x", [f"{DG}-p0001"])
            _prose(tmp, "CMM-x-prose")
            _prose(tmp, "CMM-x-prose-r1", REPAIRED_BODY)
            _prose(tmp, "CMM-x-prose-r2", "another body again\n")
            _write(os.path.join(tmp, "prose-repairs.json"), {
                f"{DG}-p0001": {
                    "status": "repaired", "proposal_id": "CMM-x-prose",
                    "repaired_proposal_id": "CMM-x-prose-r1"},
                f"{DG}-p0002": {
                    "status": "repaired", "proposal_id": "CMM-x-prose",
                    "repaired_proposal_id": "CMM-x-prose-r2"}})
            sections, refused, _bodies = apn.build_sections(tmp)
            self.assertEqual(sections, [])
            self.assertEqual(len(refused), 1)
            self.assertIn("conflicting", refused[0]["reason"])

    def test_the_baseline_always_loads_the_original_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _proposal(tmp, "CMM-x", [f"{DG}-p0001"])
            _prose(tmp, "CMM-x-prose")
            _prose(tmp, "CMM-x-prose-r1", REPAIRED_BODY)
            _write(os.path.join(tmp, "prose-repairs.json"), {
                f"{DG}-p0001": {
                    "status": "repaired", "proposal_id": "CMM-x-prose",
                    "repaired_proposal_id": "CMM-x-prose-r1"}})
            sections, refused, _bodies = apn.build_sections(
                tmp, use_repair=False)
            self.assertEqual([s["text"] for s in sections], [BODY.strip()])
            self.assertEqual(refused, [])

    def test_run_reports_refused_notes_and_never_assesses_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _proposal(tmp, "CMM-x", [f"{DG}-p0001"])
            _prose(tmp, "CMM-x-prose")
            _write(os.path.join(tmp, "prose-repairs.json"), {
                f"{DG}-p0001": {
                    "status": "repaired", "proposal_id": "CMM-x-prose",
                    "repaired_proposal_id": "CMM-x-prose-r9"}})
            real = apn.slice_assess.run
            apn.slice_assess.run = lambda **kwargs: {"dispatched": 0}
            try:
                result = apn.run(tmp)
            finally:
                apn.slice_assess.run = real
            self.assertEqual(len(result["refused"]), 1)
            self.assertEqual(result["pages_in_scope"], 0)
            self.assertEqual(result["assessed_total"], 0)

    def test_a_no_op_rerun_makes_zero_dispatch_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _proposal(tmp, "CMM-x", [_pid(1)])
            _prose(tmp, "CMM-x-prose")
            sections, _refused, bodies = apn.build_sections(tmp)
            identity = _identity(tmp, sections, bodies, f"{DG}-p0001")
            # coverage comes from the raw evidence, not the cached summary
            _raw(tmp, f"{DG}-p0001.json", {"verdict": "SUPPORTED"},
                 identity=identity)
            calls: list[dict] = []
            real = apn.slice_assess.run
            apn.slice_assess.run = lambda **kwargs: calls.append(kwargs) or {}
            try:
                with _trusted_source(tmp):
                    result = apn.run(tmp)
            finally:
                apn.slice_assess.run = real
            self.assertEqual(calls, [])
            self.assertEqual(result["this_batch"], 0)
            self.assertEqual(result["assessed_total"], 1)


class RepairTargetTests(unittest.TestCase):
    def _area(self, tmp: str) -> None:
        _proposal(tmp, "CMM-x", ["abcd1234abcd-p0001", "abcd1234abcd-p0002"])
        _proposal(tmp, "CMM-y", ["efgh5678efgh-p0003"])
        for name in ("CMM-x-prose", "CMM-y-prose"):
            _write(os.path.join(tmp, "stage", "proposals", name,
                                "proposal.md"), FM + BODY)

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
    def test_stale_cache_entries_are_not_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _proposal(tmp, "CMM-x", [_pid(1)])
            _prose(tmp, "CMM-x-prose")
            sections, _refused, bodies = apn.build_sections(tmp)
            identity = _identity(tmp, sections, bodies, f"{DG}-p0001")
            _raw(tmp, f"{DG}-p0001.json", {"verdict": "SUPPORTED"},
                 identity=identity)
            # a stale cache entry for a page nothing claims, plus a
            # summary-only entry with no raw: neither is coverage
            _write(os.path.join(tmp, "prose-assessment.json"), {
                f"{DG}-p0001": dict(
                    apn._summary({"verdict": "SUPPORTED"}), identity=identity),
                f"{DG}-p0009": {"verdict": "SUPPORTED", "omissions": []}})
            real = apn.slice_assess.run
            apn.slice_assess.run = lambda **kwargs: {"dispatched": 0}
            try:
                with _trusted_source(tmp):
                    result = apn.run(tmp, limit=0)
            finally:
                apn.slice_assess.run = real
            self.assertEqual(result["assessed_total"], 1)
            self.assertEqual(result["out_of_scope"], [])
            with open(os.path.join(tmp, "prose-assessment.json"),
                      encoding="utf-8") as handle:
                record = json.load(handle)
            self.assertEqual(sorted(record), [f"{DG}-p0001"])


if __name__ == "__main__":
    unittest.main()


class PrimarySourceBoundaryTests(unittest.TestCase):
    def test_changed_pdf_is_rechecked_on_next_call(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "source.pdf")
            _write(path, "original")
            spec = {"file": path, "document_sha256": hashlib.sha256(b"original").hexdigest()}
            self.assertEqual(apn._verified_pdf_digest(spec), spec["document_sha256"])
            _write(path, "changed")
            self.assertIsNone(apn._verified_pdf_digest(spec))

    def test_missing_source_identity_never_dispatches(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            page = "abcd1234abcd-p0001"
            _sections(tmp, "CMM-x-prose", [page])
            with patch.object(apn, "_identities", return_value={page: {}}), \
                 patch.object(apn.slice_assess, "run", side_effect=AssertionError("unverified source dispatched")):
                result = apn.run(tmp)
            self.assertEqual(result["assessed_total"], 0)
            self.assertEqual(result["unassessed"], [page])
