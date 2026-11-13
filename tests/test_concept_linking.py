#!/usr/bin/env python3
"""Offline tests for concept_linking.py — mechanical parts only; model
calls are monkeypatched.  Run: PYTHONPATH=. .venv/bin/python test_concept_linking.py
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import concept_linking as cl  # noqa: E402


def make_vault(tmp: str, notes: dict[str, str]) -> str:
    vault = os.path.join(tmp, "vault")
    os.makedirs(os.path.join(vault, "01-Notes"))
    os.makedirs(os.path.join(vault, "05-MOCs"))
    for name, body in notes.items():
        with open(os.path.join(vault, "01-Notes", name),
                  "w", encoding="utf-8") as h:
            h.write(body)
    return vault


NOTE_A = """---
title: "Note A"
course: CMM
---
## Central question
How does recruitment order emerge?

## Explanation
Small motor neurons fire first because their input resistance is high.
`code {x} stays`

## Figures
none

## Worked example
x

## Sources
- CMM_L5.pdf p.3
"""

NOTE_B = NOTE_A.replace('"Note A"', '"Note B"').replace(
    "Small motor neurons fire first",
    "The size principle governs recruitment").replace("course: CMM",
                                                      "course: BDA")


class TestStrip(unittest.TestCase):
    def test_strip_removes_note_links_keeps_embeds_and_pdfs(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {
            "A.md": "---\ntitle: A\ncourse: C\n---\n"
                    "See [[B]] and [[B|the other]] but keep "
                    "![[img.png]] and [[deck.pdf#page=2|deck]] plain.\n",
            "B.md": "---\ntitle: B\ncourse: C\n---\nbody\n"})
        out = cl.strip_note_links(vault)
        self.assertEqual(out["stripped"], 2)
        text = open(os.path.join(vault, "01-Notes", "A.md")).read()
        self.assertNotIn("[[B", text)
        self.assertIn("![[img.png]]", text)
        self.assertIn("[[deck.pdf#page=2|deck]]", text)
        self.assertIn("the other", text)


class TestJoin(unittest.TestCase):
    def test_candidates_join_on_canonical_keys(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B,
                                 "C.md": NOTE_A.replace('"Note A"',
                                                        '"Note C"')})
        concepts = {"A": {"keys": [{"name": "motor recruitment"}]},
                    "B": {"keys": [{"name": "recruitment order"}]},
                    "C": {"keys": [{"name": "sodium pump"}]}}
        cl._dump_json(cl._reg_path(vault, "concepts.json"), concepts)
        cl._dump_json(cl._reg_path(vault, "canon.json"),
                      {"motor recruitment": "motor recruitment",
                       "recruitment order": "motor recruitment",
                       "sodium pump": "sodium pump"})
        cands = cl.candidates_for(vault)
        self.assertIn("B", cands["A"])
        self.assertIn("A", cands["B"])
        self.assertEqual(cands["C"], [])
        self.assertNotIn("C", cands["A"])


class TestAnchor(unittest.TestCase):
    def test_anchor_skips_code_links_headings_sources(self):
        body = ("## Explanation\n"
                "Small motor neurons fire first because resistance is high.\n"
                "`small motor neurons stay in code`\n"
                "[[X|small motor neurons linked]]\n"
                "## Sources\n- deck.pdf p.1\n"
                "also small motor neurons fire first again later.\n")
        pos = cl._find_anchor(body, "small motor neurons fire first")
        self.assertGreaterEqual(pos, 0)
        self.assertEqual(body[pos:pos + 30].lower(), "small motor neurons fire first")
        self.assertEqual(cl._find_anchor(body, "stay in code"), -1)
        self.assertEqual(cl._find_anchor(body, "linked"), -1)
        self.assertEqual(cl._find_anchor(body, "deck.pdf"), -1)
        # an anchor occurring ONLY in a heading yields -1
        self.assertEqual(cl._find_anchor(body, "Explanation"), -1)


class TestInject(unittest.TestCase):
    def test_inject_inline_and_footer_idempotent(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B})
        decisions = {"A": {"candidates_hash": cl._hash_candidates(["B"]),
                           "applied": False,
                           "links": [
                               {"target": "B",
                                "anchor": "input resistance is high",
                                "reason": "B generalises A's mechanism",
                                "same_concept": True,
                                "placement": "inline",
                                "audit": {"verdict": "help", "why": "ok"}},
                               {"target": "B",
                                "anchor": "",
                                "reason": "footer duplicate dropped by dedupe",
                                "same_concept": False,
                                "placement": "footer",
                                "audit": {"verdict": "help", "why": "ok"}}]}}
        cl._dump_json(cl._reg_path(vault, "link-decisions.json"), decisions)
        with mock.patch.object(cl, "candidates_for",
                               return_value={"A": ["B"], "B": []}):
            stats = cl.stage6_inject(vault, ["A"])
        self.assertEqual(stats["inline"], 1)
        text = open(os.path.join(vault, "01-Notes", "A.md")).read()
        self.assertIn("[[B|input resistance is high]]", text)
        self.assertNotIn("## Related notes", text)  # duplicate dropped
        # rerun: idempotent (no second wrap)
        with mock.patch.object(cl, "candidates_for",
                               return_value={"A": ["B"], "B": []}):
            cl.stage6_inject(vault, ["A"])
        text = open(os.path.join(vault, "01-Notes", "A.md")).read()
        self.assertEqual(text.count("[[B|"), 1)

    def test_stale_candidates_not_injected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B})
        decisions = {"A": {"candidates_hash": "oldhash", "applied": False,
                           "links": [{"target": "B", "anchor": "x y z",
                                      "reason": "r", "same_concept": False,
                                      "placement": "inline",
                                      "audit": {"verdict": "help",
                                                "why": ""}}]}}
        cl._dump_json(cl._reg_path(vault, "link-decisions.json"), decisions)
        with mock.patch.object(cl, "candidates_for",
                               return_value={"A": ["B"], "B": []}):
            stats = cl.stage6_inject(vault, ["A"])
        self.assertEqual(stats["skipped_stale"], 1)
        self.assertEqual(stats["inline"], 0)


class TestStaleRegistry(unittest.TestCase):
    """A registry entry outlives its note (concept notes supersede the
    per-slide ones).  Joining on those entries handed the judge 10,561
    candidates that no longer exist and it died on the first one."""

    def test_superseded_notes_are_never_candidates(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B})
        cl._dump_json(cl._reg_path(vault, "concepts.json"), {
            "A": {"keys": [{"name": "motor recruitment"}]},
            "B": {"keys": [{"name": "motor recruitment"}]},
            "Old Slide 3": {"keys": [{"name": "motor recruitment"}]},
        })
        cl._dump_json(cl._reg_path(vault, "canon.json"),
                      {"motor recruitment": "motor recruitment"})
        cands = cl.candidates_for(vault)
        self.assertEqual(sorted(cands), ["A", "B"])
        self.assertNotIn("Old Slide 3", cands["A"])
        self.assertEqual(cl.canonical_keys(vault)["A"],
                         {"motor recruitment"})

    def test_judge_is_never_offered_a_missing_note(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B})
        cl._dump_json(cl._reg_path(vault, "concepts.json"), {
            "A": {"keys": [{"name": "motor recruitment"}]},
            "Gone": {"keys": [{"name": "motor recruitment"}]},
        })
        cl._dump_json(cl._reg_path(vault, "canon.json"),
                      {"motor recruitment": "motor recruitment"})
        seen = []

        def fake(prompt):
            seen.append(prompt)
            return {"links": []}

        with mock.patch.object(cl, "_model_json", side_effect=fake):
            stats = cl.stage4_judge(vault)
        self.assertEqual(stats["judged"], 1)  # only the note on disk
        self.assertTrue(all("Gone" not in p for p in seen))


class TestRunScope(unittest.TestCase):
    """run(only=[...]) scopes the MAP, not the judge: a note published
    today must be able to link to an older note and vice versa."""

    def test_only_maps_this_course_but_judges_changed_old_notes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B})
        # A was judged earlier against an EMPTY candidate set
        cl._dump_json(cl._reg_path(vault, "concepts.json"), {
            "A": {"keys": [{"name": "motor recruitment",
                             "gloss": "order of firing"}]}})
        cl._dump_json(cl._reg_path(vault, "canon.json"),
                      {"motor recruitment": "motor recruitment"})
        cl._dump_json(cl._reg_path(vault, "link-decisions.json"), {
            "A": {"candidates_hash": cl._hash_candidates([]),
                  "links": [], "applied": True}})

        def fake(prompt):
            if "NOTE TITLE: Note B" in prompt:
                return {"concepts": [{"name": "motor recruitment",
                                       "gloss": "order of firing"}],
                        "analogies": []}
            if 'NOTE A — "Note A"' in prompt:
                return {"links": [{"target": "Note B",
                                   "anchor": "input resistance is high",
                                   "reason": "B generalises A's mechanism",
                                   "same_concept": False,
                                   "placement": "inline"}]}
            if "independent reviewer" in prompt:
                return [{"i": 0, "verdict": "help", "why": "deepens"}]
            return {"links": []}

        # bridges would need a real model call; no same_concept link here
        with mock.patch.object(cl, "_model_json", side_effect=fake):
            stats = cl.run(vault, only=["B"])
        self.assertEqual(stats["map"]["mapped"], 1)   # B only
        self.assertGreaterEqual(stats["judge"]["judged"], 1)
        self.assertEqual(stats["inject"]["inline"], 1)
        with open(os.path.join(vault, "01-Notes", "A.md"),
                  encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("[[B|input resistance is high]]", text)


class TestStageFlow(unittest.TestCase):
    """stage1/4/5 with the model monkeypatched: registry bookkeeping."""

    def test_map_judge_audit_flow(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B})

        def fake_map(prompt):
            if "NOTE TITLE: Note A" in prompt:
                return {"concepts": [{"name": "motor recruitment",
                                      "gloss": "order of unit firing"}],
                        "analogies": ["greedy prioritisation"]}
            return {"concepts": [{"name": "recruitment order",
                                  "gloss": "same thing"}], "analogies": []}

        with mock.patch.object(cl, "_model_json", side_effect=fake_map):
            stats = cl.stage1_map(vault)
        self.assertEqual(stats["mapped"], 2)
        concepts = json.load(open(cl._reg_path(vault, "concepts.json")))
        self.assertIn("motor recruitment",
                      [k["name"] for k in concepts["A"]["keys"]])

        cl._dump_json(cl._reg_path(vault, "canon.json"),
                      {"motor recruitment": "motor recruitment",
                       "recruitment order": "motor recruitment",
                       "greedy prioritisation": "greedy prioritisation"})

        def fake_judge(prompt):
            if 'NOTE A — "Note A"' in prompt:
                return {"links": [{"target": "Note B",
                                   "anchor": "input resistance is high",
                                   "reason": "B generalises A's mechanism",
                                   "same_concept": True,
                                   "placement": "inline"}]}
            return {"links": []}

        with mock.patch.object(cl, "_model_json", side_effect=fake_judge):
            stats = cl.stage4_judge(vault)
        self.assertEqual(stats["judged"], 2)
        decisions = json.load(open(cl._reg_path(vault,
                                                "link-decisions.json")))
        self.assertEqual(decisions["A"]["links"][0]["target"], "B")
        self.assertEqual(decisions["A"]["links"][0]["audit"], None)

        def fake_audit(prompt):
            self.assertIn("REASON: B generalises", prompt)
            return [{"i": 0, "verdict": "help", "why": "real deepening"}]

        with mock.patch.object(cl, "_model_json", side_effect=fake_audit):
            stats = cl.stage5_audit(vault)
        self.assertEqual(stats["audited"], 1)
        self.assertEqual(stats["kept_help"], 1)
        decisions = json.load(open(cl._reg_path(vault,
                                                "link-decisions.json")))
        self.assertEqual(decisions["A"]["links"][0]["audit"]["verdict"],
                         "help")

        with mock.patch.object(cl, "candidates_for",
                               return_value={"A": ["B"], "B": []}):
            stats = cl.stage6_inject(vault)
        self.assertEqual(stats["inline"], 1)


class TestMocSelection(unittest.TestCase):
    def test_moc_requires_breadth(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {n + ".md": NOTE_A.replace("course: CMM",
                                                           "course: " + c)
                                 for n, c in [("A", "CMM"), ("B", "CMM"),
                                              ("C", "CMM"), ("D", "BDA")]})
        concepts = {n: {"keys": [{"name": "motor recruitment",
                                  "gloss": "g"}]}
                    for n in "ABCD"}
        concepts["A"]["keys"].append({"name": "lonely concept", "gloss": ""})
        concepts["A"]["keys"].append({"name": "pair concept", "gloss": ""})
        concepts["B"]["keys"].append({"name": "pair concept", "gloss": ""})
        cl._dump_json(cl._reg_path(vault, "concepts.json"), concepts)
        cl._dump_json(cl._reg_path(vault, "canon.json"), {})
        stats = cl.write_concept_mocs(vault)
        self.assertEqual(stats["mocs"], 2)  # multi-course + >=2-note pair
        path = os.path.join(vault, "05-MOCs", "Concept - motor recruitment.md")
        text = open(path, encoding="utf-8").read()
        self.assertIn("### BDA", text)
        self.assertIn("### CMM", text)
        self.assertIn("g", text)
        self.assertFalse(os.path.exists(
            os.path.join(vault, "05-MOCs", "Concept - lonely concept.md")))

    def test_mocs_keep_their_properties(self):
        """A re-render must not strip the frontmatter the vault filters on."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {n + ".md": NOTE_A for n in "AB"})
        concepts = {n: {"keys": [{"name": "motor recruitment",
                                  "gloss": "g"}]} for n in "AB"}
        cl._dump_json(cl._reg_path(vault, "concepts.json"), concepts)
        cl._dump_json(cl._reg_path(vault, "canon.json"), {})
        cl.write_concept_mocs(vault)
        for name in ("Concept - motor recruitment.md", "Concept Index.md"):
            path = os.path.join(vault, "05-MOCs", name)
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            self.assertTrue(text.startswith("---\ntitle: "), name)
            self.assertIn("\ntype: moc\n", text)
            self.assertIn("\nstatus: clean\n", text)


if __name__ == "__main__":
    unittest.main()
