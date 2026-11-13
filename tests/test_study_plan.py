"""Offline tests for the deterministic study-plan generator.

Tempdir fixtures only: no model calls, no vault, no network.  Covers
the ordering contract (topology, deterministic tie-breaks, cycle
naming), the minute estimate, the markdown checklist and generate()'s
manifest/file behaviour including byte-identical regeneration.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import study_plan as sp

DECK_A = "a" * 64
DECK_B = "b" * 64


def _page_id(digest: str, page: int) -> str:
    """The frozen page-id form: sha256:<sha>:p%06d."""
    return f"sha256:{digest}:p{page:06d}"


def _course_manifest(*decks: str) -> dict:
    return {"schema": "secondbrain-whole-course/1",
            "sources": [{"file": f"/abs/deck{i}.pdf", "document_sha256": d,
                         "pages": [1, 2, 3, 4, 5, 6, 7]}
                        for i, d in enumerate(decks, start=1)]}


def _concept(cid: str, slides=(), prereqs=()) -> dict:
    title = "TCP Congestion Control" if cid == "tcp-congestion" else cid
    return {"concept_id": cid, "canonical_title": title,
            "note_basename": title, "type": "concept",
            "assigned_slide_ids": list(slides),
            "prerequisites": list(prereqs)}


def _syllabus(concepts, course="CN") -> dict:
    return {"schema": "secondbrain-syllabus/1", "course": course,
            "concepts": list(concepts)}


class AreaTestCase(unittest.TestCase):
    """Base: a temp course area with both manifests on disk."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.area = os.path.join(self._tmp.name, "area")
        os.makedirs(self.area)
        self.vault = os.path.join(self._tmp.name, "vaults", "CN")

    def write_manifests(self, syllabus: dict,
                        manifest: dict | None = None) -> None:
        for name, payload in (("syllabus-manifest.json", syllabus),
                              ("course-manifest.json",
                               manifest or _course_manifest(DECK_A, DECK_B))):
            with open(os.path.join(self.area, name), "w",
                      encoding="utf-8") as handle:
                json.dump(payload, handle)

    def read_plan(self) -> bytes:
        with open(os.path.join(self.vault, sp.PLAN_FILENAME), "rb") as handle:
            return handle.read()


class OrderTests(AreaTestCase):
    """order_concepts: topology, tie-breaks, cycle detection."""

    def test_linear_dag_orders_correctly(self) -> None:
        # declared out of study order; prereqs force a -> b -> c
        syllabus = _syllabus([
            _concept("c-layer", (_page_id(DECK_A, 7),), ["b-arq"]),
            _concept("b-arq", (_page_id(DECK_A, 3),), ["a-intro"]),
            _concept("a-intro", (_page_id(DECK_A, 1),)),
        ])
        ordered = sp.order_concepts(syllabus,
                                    _course_manifest(DECK_A, DECK_B))
        self.assertEqual([c["concept_id"] for c in ordered],
                         ["a-intro", "b-arq", "c-layer"])

    def test_tie_break_deck_order_then_page_then_id(self) -> None:
        # no prereqs at all: pure tie-break ordering
        syllabus = _syllabus([
            _concept("z-late-deck", (_page_id(DECK_B, 1),)),   # deck 2
            _concept("m-page3", (_page_id(DECK_A, 3),)),       # deck 1 p3
            _concept("k-page1", (_page_id(DECK_A, 1),)),       # deck 1 p1
        ])
        manifest = _course_manifest(DECK_A, DECK_B)
        ordered = sp.order_concepts(syllabus, manifest)
        self.assertEqual([c["concept_id"] for c in ordered],
                         ["k-page1", "m-page3", "z-late-deck"])

        # identical earliest page (same slide on two concepts): the
        # concept_id breaks the remaining tie, and the result is stable
        syllabus = _syllabus([
            _concept("beta", (_page_id(DECK_A, 2),)),
            _concept("alpha", (_page_id(DECK_A, 2),)),
        ])
        first = sp.order_concepts(syllabus, manifest)
        self.assertEqual([c["concept_id"] for c in first], ["alpha", "beta"])
        self.assertEqual(sp.order_concepts(syllabus, manifest), first)

    def test_unpaginated_concepts_sort_last(self) -> None:
        syllabus = _syllabus([
            _concept("no-slides"),
            _concept("has-slides", (_page_id(DECK_B, 5),)),
        ])
        ordered = sp.order_concepts(syllabus, _course_manifest(DECK_A, DECK_B))
        self.assertEqual([c["concept_id"] for c in ordered],
                         ["has-slides", "no-slides"])

    def test_diamond_dag_orders_correctly(self) -> None:
        syllabus = _syllabus([
            _concept("d-top", (_page_id(DECK_A, 4),), ["b-left", "c-right"]),
            _concept("c-right", (_page_id(DECK_A, 2),), ["a-root"]),
            _concept("b-left", (_page_id(DECK_A, 1),), ["a-root"]),
            _concept("a-root", (_page_id(DECK_A, 1),)),
        ])
        ordered = sp.order_concepts(syllabus, _course_manifest(DECK_A))
        self.assertEqual([c["concept_id"] for c in ordered],
                         ["a-root", "b-left", "c-right", "d-top"])

    def test_cycle_raises_value_error_naming_it(self) -> None:
        syllabus = _syllabus([
            _concept("retransmission", (_page_id(DECK_A, 3),),
                     ["window-scaling"]),
            _concept("window-scaling", (_page_id(DECK_A, 2),),
                     ["congestion-avoidance"]),
            _concept("congestion-avoidance", (_page_id(DECK_A, 1),),
                     ["retransmission"]),
            _concept("unrelated", (_page_id(DECK_B, 1),)),
        ])
        with self.assertRaises(ValueError) as caught:
            sp.order_concepts(syllabus, _course_manifest(DECK_A, DECK_B))
        message = str(caught.exception)
        self.assertIn("prerequisite cycle", message)
        for cid in ("retransmission", "window-scaling",
                    "congestion-avoidance"):
            self.assertIn(cid, message)
        self.assertNotIn("unrelated", message)

    def test_self_prerequisite_is_a_named_cycle(self) -> None:
        syllabus = _syllabus([_concept("selfish", prereqs=["selfish"])])
        with self.assertRaises(ValueError) as caught:
            sp.order_concepts(syllabus, _course_manifest(DECK_A))
        self.assertIn("selfish", str(caught.exception))

    def test_unknown_prerequisite_fails_closed(self) -> None:
        syllabus = _syllabus([_concept("orphan", prereqs=["ghost"])])
        with self.assertRaises(ValueError):
            sp.order_concepts(syllabus, _course_manifest(DECK_A))

    def test_slide_id_absent_from_course_manifest_fails_closed(self) -> None:
        syllabus = _syllabus([_concept("stray", (_page_id("c" * 64, 1),))])
        with self.assertRaises(ValueError):
            sp.order_concepts(syllabus, _course_manifest(DECK_A))


class EstimateTests(unittest.TestCase):
    """estimate_minutes: 4 + 1 per slide, rounded UP to the nearest 5."""

    def test_seven_pages_eleven_minutes_rounds_to_fifteen(self) -> None:
        concept = _concept("tcp-congestion",
                           [_page_id(DECK_A, n) for n in range(1, 8)])
        self.assertEqual(len(concept["assigned_slide_ids"]), 7)
        self.assertEqual(sp.estimate_minutes(concept), 15)

    def test_rounding_boundaries(self) -> None:
        for slides, expected in (([], 5),          # 4 -> 5
                                 (range(1), 5),    # 5 -> 5
                                 (range(5), 10),   # 9 -> 10
                                 (range(6), 10),   # 10 -> 10
                                 (range(11), 15)): # 15 -> 15
            self.assertEqual(sp.estimate_minutes(_concept("x", slides)),
                             expected, f"{len(list(slides))} slides")


class GenerateTests(AreaTestCase):
    """generate: markdown, return shape, fail-closed manifest reads."""

    def test_markdown_checklist_in_order_with_after_clause(self) -> None:
        # 1 / 6 / 11 assigned slides -> 5 / 10 / 15 min, 30 total
        syllabus = _syllabus([
            _concept("c-https", (_page_id(DECK_A, p) for p in range(3, 14)),
                     ["a-basics", "b-tls"]),
            _concept("b-tls", (_page_id(DECK_A, p) for p in range(2, 8)),
                     ["a-basics"]),
            _concept("a-basics", (_page_id(DECK_A, 1),)),
        ])
        self.write_manifests(syllabus)
        result = sp.generate(self.area, self.vault)
        self.assertEqual(result, {"concepts": 3,
                                  "ordered": ["a-basics", "b-tls", "c-https"],
                                  "total_minutes": 30,
                                  "path": os.path.join(
                                      self.vault, sp.PLAN_FILENAME)})
        self.assertEqual(self.read_plan().decode("utf-8"), "\n".join([
            "# CN — sequential study plan",
            "",
            "3 concept notes · ~30 min total",
            "",
            "- [ ] [[a-basics]] — a-basics [~5 min]",
            "- [ ] [[b-tls]] — b-tls [~10 min] (after: a-basics)",
            "- [ ] [[c-https]] — c-https [~15 min] "
            "(after: a-basics, b-tls)",
            "",
        ]))

    def test_generate_twice_is_byte_identical(self) -> None:
        syllabus = _syllabus([
            _concept("z", (_page_id(DECK_B, 2),), ["m"]),
            _concept("m", (_page_id(DECK_A, 5),)),
        ])
        self.write_manifests(syllabus)
        sp.generate(self.area, self.vault)
        first = self.read_plan()
        sp.generate(self.area, self.vault)  # deterministic overwrite
        self.assertEqual(self.read_plan(), first)

    def test_generate_without_vault_writes_nothing(self) -> None:
        self.write_manifests(_syllabus([_concept("solo",
                                                 (_page_id(DECK_A, 1),))]))
        result = sp.generate(self.area)
        self.assertIsNone(result["path"])
        self.assertFalse(os.path.exists(self.vault))

    def test_generate_creates_missing_vault_dirs(self) -> None:
        self.write_manifests(_syllabus([_concept("solo",
                                                 (_page_id(DECK_A, 1),))]))
        deep = os.path.join(self.vault, "nested", "deeper")
        self.assertEqual(sp.generate(self.area, deep)["path"],
                         os.path.join(deep, sp.PLAN_FILENAME))
        self.assertTrue(os.path.exists(
            os.path.join(deep, sp.PLAN_FILENAME)))

    def test_missing_syllabus_raises_value_error(self) -> None:
        with open(os.path.join(self.area, "course-manifest.json"), "w",
                  encoding="utf-8") as handle:
            json.dump(_course_manifest(DECK_A), handle)
        with self.assertRaises(ValueError):
            sp.generate(self.area)

    def test_missing_course_manifest_raises_value_error(self) -> None:
        self.write_manifests(_syllabus([_concept("solo")]))
        os.remove(os.path.join(self.area, "course-manifest.json"))
        with self.assertRaises(ValueError):
            sp.generate(self.area, self.vault)

    def test_malformed_manifest_raises_value_error(self) -> None:
        self.write_manifests(_syllabus([_concept("solo")]))
        with open(os.path.join(self.area, "syllabus-manifest.json"), "w",
                  encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(ValueError):
            sp.generate(self.area)

    def test_unsupported_schema_fails_closed(self) -> None:
        self.write_manifests({"schema": "secondbrain-syllabus/9",
                              "course": "CN", "concepts": []})
        with self.assertRaises(ValueError):
            sp.generate(self.area)

    def test_empty_syllabus_plans_zero(self) -> None:
        self.write_manifests(_syllabus([]))
        result = sp.generate(self.area, self.vault)
        self.assertEqual(result["concepts"], 0)
        self.assertEqual(result["total_minutes"], 0)
        self.assertEqual(self.read_plan().decode("utf-8"), "\n".join([
            "# CN — sequential study plan",
            "",
            "0 concept notes · ~0 min total",
            "",
        ]) + "\n")


if __name__ == "__main__":
    unittest.main()
