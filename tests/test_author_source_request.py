"""Fixture tests for the source-first author request preparation.

Pure request assembly only: real PDF bytes/renders for digest, page and
bounds validation, the AREA course manifest (whole_course.build_manifest
shape), canonical sha256:<64hex>:pNNNNNN identities, real native text,
zero model calls, zero file writes.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
import unittest.mock

import pymupdf

import author_prose_notes as apn

with pymupdf.open() as _doc:  # a real 3-page PDF fixture with native text
    for n in range(3):
        page = _doc.new_page()
        page.insert_text((72, 72), f"native page {n + 1} text")
    buf = io.BytesIO()
    _doc.save(buf)
TRUSTED_PDF = buf.getvalue()
TRUSTED_DIGEST = hashlib.sha256(TRUSTED_PDF).hexdigest()
DG = TRUSTED_DIGEST[:12]


def _pid(n: int) -> str:
    """The legacy unique-prefix page-id form (still strictly resolved)."""
    return f"{DG}-p{n:06d}"


def _canon(n: int) -> str:
    return f"sha256:{TRUSTED_DIGEST}:p{n:06d}"


def _write(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("---\n---\n\n" + json.dumps(payload))


class Fixture:
    """An isolated area: real PDF + real area course-manifest.json."""

    def __init__(self, tmp: str) -> None:
        self.tmp = tmp
        self.base = "CMM-merge-aaaabbbb-000"
        pdf = os.path.join(tmp, "trusted-fixture.pdf")
        with open(pdf, "wb") as handle:
            handle.write(TRUSTED_PDF)
        with open(os.path.join(tmp, "course-manifest.json"), "w") as handle:
            json.dump({"schema": "secondbrain-whole-course/1", "sources": [
                {"document_sha256": TRUSTED_DIGEST, "file": pdf,
                 "pages": [1, 2, 3], "page_count": 3}]}, handle)
        _write(os.path.join(tmp, "stage", "proposals", self.base,
                            "proposal.md"),
               {"title": "The 3 R's", "page_ids": [_pid(1), _pid(2)],
                "page_text": {_pid(1): "given: R1 = 2"},
                "figure_observations": ["figure 1: axes labelled x, y"]})

    def restore(self) -> None:  # no module mocks in use; kept for callers
        pass


class RequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = Fixture(self._tmp.name)

    def prepare(self) -> dict:
        return apn.prepare_author_request(self.fx.tmp, self.fx.base)

    def test_real_images_ordered_full_digest_and_hash(self) -> None:
        req = self.prepare()
        self.assertEqual([p["physical_page"] for p in req["source_pages"]],
                         [1, 2])
        self.assertEqual(req["source_pages"][0]["document_sha256"],
                         TRUSTED_DIGEST)          # FULL verified digest
        self.assertEqual(req["images"][0][:4], b"\x89PNG")
        self.assertEqual(req["source_pages"][0]["image_sha256"],
                         hashlib.sha256(req["images"][0]).hexdigest())

    def test_canonical_page_ids_are_kept_verbatim(self) -> None:
        _write(os.path.join(self.fx.tmp, "stage", "proposals", self.fx.base,
                            "proposal.md"),
               {"title": "t", "page_ids": [_canon(1)]})
        req = self.prepare()
        self.assertEqual(req["page_ids"], [_canon(1)])
        self.assertEqual(req["source_pages"][0]["page_id"], _canon(1))

    def test_legacy_prefix_resolves_to_full_identity(self) -> None:
        req = self.prepare()
        self.assertEqual(req["page_ids"], [_canon(1), _canon(2)])

    def test_ambiguous_prefix_is_refused(self) -> None:
        with open(os.path.join(self.fx.tmp, "course-manifest.json"),
                  "w") as handle:
            json.dump({"sources": [
                {"document_sha256": TRUSTED_DIGEST,
                 "file": os.path.join(self.fx.tmp, "a.pdf"),
                 "pages": [1]},
                {"document_sha256": DG + "0" * 52,
                 "file": os.path.join(self.fx.tmp, "b.pdf"),
                 "pages": [1]}]}, handle)
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("ambiguous", str(caught.exception))

    def test_malformed_page_id_is_refused(self) -> None:
        _write(os.path.join(self.fx.tmp, "stage", "proposals", self.fx.base,
                            "proposal.md"),
               {"title": "t", "page_ids": ["sha256:nothex:p000001",
                                           "../escape-p000001"]})
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("malformed page id", str(caught.exception))

    def test_noncanonical_physical_page_width_is_refused(self) -> None:
        _write(os.path.join(self.fx.tmp, "stage", "proposals", self.fx.base,
                            "proposal.md"),
               {"title": "t",
                "page_ids": [f"sha256:{TRUSTED_DIGEST}:p1"]})
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("malformed page id", str(caught.exception))

    def test_duplicate_original_page_union_is_refused(self) -> None:
        _write(os.path.join(self.fx.tmp, "stage", "proposals", self.fx.base,
                            "proposal.md"),
               {"title": "t", "page_ids": [_canon(1), _pid(1)]})
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("duplicate physical page", str(caught.exception))

    def test_unknown_canonical_digest_is_refused(self) -> None:
        _write(os.path.join(self.fx.tmp, "stage", "proposals", self.fx.base,
                            "proposal.md"),
               {"title": "t",
                "page_ids": [f"sha256:{'0' * 64}:p000001"]})
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("no course-manifest entry", str(caught.exception))

    def test_missing_or_malformed_course_manifest_fails_closed(self) -> None:
        os.remove(os.path.join(self.fx.tmp, "course-manifest.json"))
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("no course-manifest.json", str(caught.exception))
        with open(os.path.join(self.fx.tmp, "course-manifest.json"),
                  "w") as handle:
            handle.write("{broken")
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("malformed", str(caught.exception))

    def test_malformed_course_page_declaration_fails_closed(self) -> None:
        with open(os.path.join(self.fx.tmp, "course-manifest.json"),
                  "w") as handle:
            json.dump({"sources": [{
                "document_sha256": TRUSTED_DIGEST,
                "file": os.path.join(self.fx.tmp, "trusted-fixture.pdf"),
                "pages": [1, 1, True], "page_count": 3}]}, handle)
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("page declaration is malformed", str(caught.exception))

    def test_duplicate_conflicting_manifest_entries_refuse(self) -> None:
        with open(os.path.join(self.fx.tmp, "course-manifest.json"),
                  "w") as handle:
            json.dump({"sources": [
                {"document_sha256": TRUSTED_DIGEST,
                 "file": os.path.join(self.fx.tmp, "a.pdf"),
                 "pages": [1]},
                {"document_sha256": TRUSTED_DIGEST,
                 "file": os.path.join(self.fx.tmp, "b.pdf"),
                 "pages": [1]}]}, handle)
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("duplicate conflicting", str(caught.exception))

    def test_duplicate_manifest_render_evidence_conflict_refuses(self) -> None:
        source = {"document_sha256": TRUSTED_DIGEST,
                  "file": os.path.join(self.fx.tmp, "trusted-fixture.pdf"),
                  "pages": [1, 2, 3], "page_count": 3}
        with open(os.path.join(self.fx.tmp, "course-manifest.json"),
                  "w") as handle:
            json.dump({"sources": [
                source,
                {**source, "page_renders": {"1": "0" * 64}}]}, handle)
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("duplicate conflicting", str(caught.exception))

    def test_path_traversal_in_proposal_id_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            apn.prepare_author_request(self.fx.tmp, "../evil")
        with self.assertRaises(ValueError):
            apn.prepare_author_request(self.fx.tmp, "a/b")
        with self.assertRaises(ValueError):
            apn.prepare_author_request(self.fx.tmp, 7)  # type: ignore[arg-type]

    def test_nonstring_proposal_id_fails_before_registry_read(self) -> None:
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  "w") as handle:
            json.dump({}, handle)
        with self.assertRaises(ValueError):
            apn.prepare_author_request(self.fx.tmp, 7)  # type: ignore[arg-type]

    def test_malformed_repair_registry_refuses_absent_is_ok(self) -> None:
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  "w") as handle:
            handle.write("{broken")
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("malformed", str(caught.exception))
        os.remove(os.path.join(self.fx.tmp, "prose-repairs.json"))
        self.prepare()          # genuinely absent: no repairs, fine

    def test_malformed_repair_registry_entry_fails_closed(self) -> None:
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  "w") as handle:
            json.dump({"page-1": {"proposal_id": self.fx.base}}, handle)
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("status is malformed", str(caught.exception))

    def test_dangling_repair_registry_symlink_is_not_absent(self) -> None:
        path = os.path.join(self.fx.tmp, "prose-repairs.json")
        os.symlink(os.path.join(self.fx.tmp, "missing-registry-target"),
                   path)
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("not a regular file", str(caught.exception))

    def test_unreadable_repair_registry_fails_closed(self) -> None:
        import builtins
        path = os.path.join(self.fx.tmp, "prose-repairs.json")
        with open(path, "w") as handle:
            json.dump({}, handle)
        real_open = builtins.open

        def guarded_open(target, *args, **kwargs):
            if os.fspath(target) == path:
                raise PermissionError("fixture unreadable")
            return real_open(target, *args, **kwargs)

        with unittest.mock.patch("builtins.open", side_effect=guarded_open):
            with self.assertRaises(ValueError) as caught:
                self.prepare()
        self.assertIn("fixture unreadable", str(caught.exception))

    def test_conflicting_repaired_identity_refuses(self) -> None:
        with open(os.path.join(self.fx.tmp, "prose-repairs.json"),
                  "w") as handle:
            json.dump({"p1": {"status": "repaired",
                              "proposal_id": self.fx.base + "-prose",
                              "repaired_proposal_id": "x-prose-r3"},
                       "p2": {"status": "repaired",
                              "proposal_id": self.fx.base + "-prose",
                              "repaired_proposal_id": "x-prose-r4"}},
                      handle)
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("latest-rN", str(caught.exception))

    def test_native_text_without_model_page_text(self) -> None:
        _write(os.path.join(self.fx.tmp, "stage", "proposals", self.fx.base,
                            "proposal.md"),
               {"title": "t", "page_ids": [_pid(1)]})
        req = self.prepare()
        self.assertIn("native page 1 text",
                      " ".join(req["neighbor_context"]))
        self.assertIn("native page 1 text", " ".join(req["native_context"]))
        self.assertIn("native page 2 text", " ".join(req["neighbor_only"]))
        self.assertNotIn("native page 2 text",
                         " ".join(req["native_context"]))

    def test_model_page_text_is_aid_never_native(self) -> None:
        req = self.prepare()
        self.assertIn("given: R1 = 2", req["untrusted_aid"])
        self.assertIn("untrusted model page_text", req["untrusted_aid"])
        self.assertNotIn("given: R1 = 2",
                         " ".join(req["native_context"]))

    def test_merged_unit_keeps_the_whole_original_union(self) -> None:
        _write(os.path.join(self.fx.tmp, "stage", "proposals", self.fx.base,
                            "proposal.md"),
               {"title": "t",
                "page_ids": [_canon(3), _canon(1), _canon(2)]})
        req = self.prepare()
        self.assertEqual(len(req["images"]), 3)
        self.assertEqual(req["page_ids"],
                         [_canon(3), _canon(1), _canon(2)])

    def test_corrupt_source_pdf_fails_digest_check(self) -> None:
        with open(os.path.join(self.fx.tmp, "trusted-fixture.pdf"),
                  "wb") as handle:
            handle.write(b"corrupted bytes")
        with self.assertRaises(ValueError) as caught:
            self.prepare()
        self.assertIn("trusted evidence failed", str(caught.exception))

    def test_prompt_retains_the_full_author_contract(self) -> None:
        text = self.prepare()["prompt"]
        for needle in (_canon(1), "UNTRUSTED", "worked example",
                       "provenance vocabulary", "derived", "added",
                       "visible gap", "destinations and connections",
                       "map synthesis", "SUPPLIED solution",
                       "no arbitrary word cap", "SOURCE ASSET INTENT",
                       "never invented"):
            self.assertIn(needle, text)

    def test_asset_intent_writes_nothing_and_claims_no_paths(self) -> None:
        before = sorted(os.listdir(self.fx.tmp))
        req = self.prepare()
        self.assertEqual(sorted(os.listdir(self.fx.tmp)), before)
        self.assertIn("none claimed existing",
                      req["asset_intents"]["figures"])

    def test_no_model_call_is_made(self) -> None:
        def boom(*_a: object, **_k: object) -> None:
            raise AssertionError("prepare must not dispatch")
        with unittest.mock.patch.object(apn, "_call", side_effect=boom):
            self.prepare()


if __name__ == "__main__":
    unittest.main()
