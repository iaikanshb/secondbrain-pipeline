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


def v3_note(title: str, course: str, abstract: str, mechanism: str) -> str:
    lines = [f'---\ntitle: "{title}"\ncourse: {course}\n---',
             "> [!abstract]"]
    lines += [f"> {line}" for line in abstract.splitlines()]
    lines += ["", "## Core mechanism", mechanism, "",
              "## Sources", f"- {course}_L1.pdf p.1", ""]
    return "\n".join(lines)


class TestNoteInfoV3(unittest.TestCase):
    def test_abstract_callout_summary_and_headings(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        body = ("> [!abstract]\n> TCP congestion control keeps the network busy\n"
                "> without overflowing it.\n\n## Core mechanism\ncwnd grows.\n\n"
                "## Sources\n- CN_L1.pdf p.1\n")
        vault = make_vault(tmp, {"TCP.md": "---\ntitle: \"TCP\"\n"
                                         "course: CN\n---\n" + body})
        info = cl.note_info(vault, "TCP.md")
        self.assertEqual(info["question"],
                         "TCP congestion control keeps the network busy "
                         "without overflowing it.")
        self.assertEqual(info["summary"], info["question"])
        self.assertEqual(info["headings"], ["Core mechanism", "Sources"])
        self.assertEqual(info["course"], "CN")
        self.assertEqual(info["title"], "TCP")

    def test_central_question_fallback_and_vanished_note(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A})
        info = cl.note_info(vault, "A.md")
        self.assertEqual(info["question"],
                         "How does recruitment order emerge?")
        gone = cl.note_info(vault, "Missing.md")
        self.assertEqual(gone["basename"], "Missing")
        self.assertEqual(gone["body"], "")


class TestPruneRegistry(unittest.TestCase):
    def test_zombie_v2_entries_are_removed(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A})
        cl._dump_json(cl._reg_path(vault, "concepts.json"), {
            "A": {"keys": [{"name": "motor recruitment",
                              "kind": "concept"}]},
            "Old Slide 3": {"keys": [{"name": "zombie key"}]}})
        cl._dump_json(cl._reg_path(vault, "link-decisions.json"), {
            "A": {"candidates_hash": "x", "links": []},
            "Old Slide 3": {"candidates_hash": "y", "links": []}})
        cl._dump_json(cl._reg_path(vault, "canon.json"), {
            "motor recruitment": "motor recruitment",
            "zombie key": "zombie key",
            "orphan": "orphan"})
        stats = cl.prune_registry(vault)
        self.assertEqual(stats, {"pruned_concepts": 1, "pruned_decisions": 1,
                                 "pruned_canon": 2})
        self.assertEqual(sorted(json.load(open(cl._reg_path(
            vault, "concepts.json")))), ["A"])
        self.assertEqual(sorted(json.load(open(cl._reg_path(
            vault, "link-decisions.json")))), ["A"])
        self.assertEqual(sorted(json.load(open(cl._reg_path(
            vault, "canon.json")))), ["motor recruitment"])


class TestMocKindAndGloss(unittest.TestCase):
    def test_analogies_never_moc_and_canonical_gloss_survives(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A,
                                 "B.md": NOTE_B.replace("CMM", "CMM")})
        concepts = {}
        for base in "AB":
            concepts[base] = {"keys": [
                {"name": "size principle", "gloss": "recruitment order",
                 "kind": "concept"},
                {"name": "greedy prioritisation", "kind": "analogy",
                 "gloss": "analogy gloss"}]}
        cl._dump_json(cl._reg_path(vault, "concepts.json"), concepts)
        cl._dump_json(cl._reg_path(vault, "canon.json"),
                      {"size principle": "motor recruitment"})
        cl.write_concept_mocs(vault)
        mocs = os.path.join(vault, "05-MOCs")
        self.assertFalse(os.path.exists(
            os.path.join(mocs, "Concept - greedy prioritisation.md")))
        text = open(os.path.join(
            mocs, "Concept - motor recruitment.md"), encoding="utf-8").read()
        self.assertIn("recruitment order", text)
        index = open(os.path.join(mocs, "Concept Index.md"),
                     encoding="utf-8").read()
        self.assertNotIn("greedy prioritisation", index)
        self.assertIn("## Within-Course Recurring Themes", index)


class TestFooterBeforeSources(unittest.TestCase):
    def test_related_notes_heading_precedes_sources(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = make_vault(tmp, {"A.md": NOTE_A, "B.md": NOTE_B})
        cl._dump_json(cl._reg_path(vault, "concepts.json"), {
            "A": {"keys": [{"name": "motor recruitment"}]},
            "B": {"keys": [{"name": "motor recruitment"}]}})
        cl._dump_json(cl._reg_path(vault, "canon.json"),
                      {"motor recruitment": "motor recruitment"})
        cl._dump_json(cl._reg_path(vault, "link-decisions.json"), {
            "A": {"candidates_hash": cl._hash_candidates(["B"]),
                  "applied": False,
                  "links": [{"target": "B", "anchor": "no such phrase",
                             "reason": "deeper framing", "same_concept": False,
                             "placement": "footer",
                             "audit": {"verdict": "help", "why": "ok"}}]}})
        cl.stage6_inject(vault)
        text = open(os.path.join(vault, "01-Notes", "A.md"),
                    encoding="utf-8").read()
        self.assertIn("- [[B]] — deeper framing", text)
        self.assertLess(text.index("## Related notes"), text.index("## Sources"))
        cl.stage6_inject(vault)
        text = open(os.path.join(vault, "01-Notes", "A.md"),
                    encoding="utf-8").read()
        self.assertEqual(text.count("[[B]]"), 1)


class TestRunV3(unittest.TestCase):
    def _vault(self, tmp):
        return make_vault(tmp, {
            "TCP Congestion Control.md": v3_note(
                "TCP Congestion Control", "CN",
                "TCP congestion control keeps the network busy.\nAIMD converges to fairness.",
                "cwnd grows additively and halves on loss."),
            "Queueing Delay.md": v3_note(
                "Queueing Delay", "CN", "Queues fill when arrivals exceed service.",
                "M/M/1 mean wait is 1/(mu-lambda)."),
            "Queueing Delay Analysis.md": v3_note(
                "Queueing Delay Analysis", "BDA",
                "Batch jobs wait in a scheduler queue.",
                "Little's law relates wait to queue length.")})

    def _responses(self):
        return {
            "CN": {"links": [
                {"source": "TCP Congestion Control", "target": "Queueing Delay",
                 "anchor": "cwnd grows additively",
                 "reason": "both derive from a shared queueing model"},
                {"source": "TCP Congestion Control", "target": "Ghost Note",
                 "anchor": "invented", "reason": "invalid target"}],
                "themes": [{"name": "additive increase", "gloss": "g",
                            "notes": ["TCP Congestion Control",
                                      "Queueing Delay"]}]},
            "BDA": {"links": [], "themes": []},
            "CROSS_COURSE": {"links": [
                {"source": "TCP Congestion Control",
                 "target": "Queueing Delay Analysis",
                 "anchor": "phrase that is not in the note",
                 "reason": "shared queueing formalism across courses"}],
                "themes": [{"name": "queueing delay model",
                            "gloss": "mean wait from arrival and service rates",
                            "notes": ["Queueing Delay",
                                      "Queueing Delay Analysis"]}]}}

    def test_end_to_end_validation_caching_and_idempotency(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        vault = self._vault(tmp)
        responses = self._responses()
        seen = []

        def llm(prompt, label):
            seen.append(label)
            return responses[label]

        stats = cl.run_v3(vault, llm_fn=llm)
        self.assertEqual(stats["rejected"], 1)   # Ghost Note
        self.assertEqual(stats["calls"], 3)      # CN, BDA, CROSS_COURSE
        self.assertEqual(stats["cached"], 0)
        cache = os.path.join(vault, "linking", "v3-cache")
        for name in ("CN.json", "BDA.json", "CROSS_COURSE.json"):
            self.assertTrue(os.path.exists(os.path.join(cache, name)), name)

        tcp = open(os.path.join(vault, "01-Notes",
                                "TCP Congestion Control.md"),
                   encoding="utf-8").read()
        self.assertIn("[[Queueing Delay|cwnd grows additively]]", tcp)
        self.assertNotIn("Ghost Note", tcp)
        self.assertLess(tcp.index("## Related notes"), tcp.index("## Sources"))
        self.assertIn("- [[Queueing Delay Analysis]]", tcp)

        mocs = os.path.join(vault, "05-MOCs")
        self.assertTrue(os.path.exists(
            os.path.join(mocs, "Concept - queueing delay model.md")))
        index = open(os.path.join(mocs, "Concept Index.md"),
                     encoding="utf-8").read()
        self.assertIn("## Cross-Course Themes", index)
        self.assertIn("[[Concept - queueing delay model]] (2 notes, 2 courses)",
                      index)
        self.assertIn(
            "#", index)
        self.assertIn("status: clean", index)

        # rerun: cache hit, zero model calls, zero new links
        seen.clear()
        stats2 = cl.run_v3(vault, llm_fn=llm)
        self.assertEqual(seen, [])
        self.assertEqual(stats2["calls"], 0)
        self.assertEqual(stats2["cached"], 3)
        self.assertEqual(stats2["inject"]["inline"], 0)
        self.assertEqual(stats2["inject"]["footer"], 0)
        tcp2 = open(os.path.join(vault, "01-Notes",
                                 "TCP Congestion Control.md"),
                    encoding="utf-8").read()
        self.assertEqual(tcp2.count("[[Queueing Delay|"), 1)
        self.assertNotIn("[[Queueing Delay]]", tcp2)
        self.assertEqual(tcp2.count("## Related notes"), 1)
        self.assertEqual(tcp2.count("[[Queueing Delay Analysis]]"), 1)


if __name__ == "__main__":
    unittest.main()
