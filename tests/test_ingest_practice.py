"""Offline tests for real-assessment practice ingestion."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import backfill.ingest_practice as ip  # noqa: E402


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _note(path: str, title: str, course: str, abstract: str,
          headings: list[str], tags: list[str] | None = None) -> None:
    _write(path, "\n".join([
        "---", f"title: {title}", "type: note", f"course: {course}",
        "tags: [" + ", ".join(tags or ["concept"]) + "]", "---", "",
        "> [!abstract]", f"> {abstract}", "",
        *[f"## {heading}\nBody." for heading in headings],
        "", "## Sources", "- deck.pdf p.1", "",
    ]))


class PdfAndImageExtraction(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="ingest-practice-")
        self.vault = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(self.vault, "01-Notes"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pdf(self) -> str:
        import pymupdf
        path = os.path.join(self.tmp, "CN_MIDSEM.pdf")
        doc = pymupdf.open()
        for index in range(2):
            page = doc.new_page()
            page.insert_text((72, 72), f"Question {index + 1}: compute $x$.")
        doc.save(path)
        doc.close()
        return path

    def test_pdf_native_text_and_rendered_pages(self):
        path = self._pdf()
        calls = []

        def fake(prompt, images, *, course, category):
            calls.append((prompt, images))
            return {"questions": [{
                "q_num": "Q1", "marks": "5 marks",
                "problem": "Compute x.", "solution": "$x=1$",
                "has_official_solution": False, "source_page": 1,
                "topic_keywords": ["compute"]}]}

        rows = ip.extract_document(path, course="CN", category="exams",
                                   vault=self.vault, extract_fn=fake)
        self.assertEqual(len(rows), 1)
        self.assertEqual(calls[0][1][0][0], "image/png")
        self.assertIn("--- PAGE 1 ---", calls[0][0])
        self.assertIn("--- PAGE 2 ---", calls[0][0])
        self.assertEqual(rows[0]["doc"], "CN_MIDSEM.pdf")

    def test_image_file_is_sent_directly(self):
        path = os.path.join(self.tmp, "quiz-photo.png")
        with open(path, "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\nfake")
        seen = {}

        def fake(prompt, images, *, course, category):
            seen["mime"] = images[0][0]
            return {"questions": [{"q_num": "Q1", "problem": "Photo question",
                                    "source_page": 1}]}

        rows = ip.extract_document(path, course="CN", category="quizzes",
                                   vault=self.vault, extract_fn=fake)
        self.assertEqual(seen["mime"], "image/png")
        self.assertEqual(rows[0]["problem"], "Photo question")

    def test_catalog_priority_and_atomic_cache_resume(self):
        catalog = {"CN": {"decks": ["L1.pdf"], "exams": ["E.pdf"],
                          "quizzes": ["Q.pdf"], "tutorials": ["T.pdf"],
                          "tutorial_solutions": [], "assignments": ["A.pdf"]}}
        docs = ip.course_documents(catalog, "CN")
        self.assertEqual([d["category"] for d in docs],
                         ["exams", "quizzes", "tutorials", "assignments"])

        path = self._pdf()
        calls = []

        def fake(prompt, images, *, course, category):
            calls.append(category)
            return {"questions": [{"q_num": "Q1", "problem": "Resume me",
                                    "source_page": 1}]}

        first = ip.extract_document(path, course="CN", category="exams",
                                    vault=self.vault, extract_fn=fake)
        second = ip.extract_document(path, course="CN", category="exams",
                                     vault=self.vault, extract_fn=fake)
        self.assertEqual(first, second)
        self.assertEqual(calls, ["exams"])
        sha12 = ip.file_sha12(path)
        self.assertTrue(os.path.exists(
            os.path.join(self.vault, "04-Practice", ".cache", "CN",
                         f"{sha12}.json")))
        ip.extract_document(path, course="CN", category="exams",
                            vault=self.vault, extract_fn=fake, force=True)
        self.assertEqual(calls, ["exams", "exams"])


class LectureRescue(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="rescue-")
        self.state = os.path.join(self.tmp, "state")
        self.course = os.path.join(self.state, "v2-course-CN")
        self.concepts = os.path.join(self.state, "v2-concepts-CN")
        sha = "a" * 64
        self.sha = sha
        _write(os.path.join(self.course, "course-manifest.json"),
               json.dumps({"sources": [{"document_sha256": sha,
                                        "file": "/x/CN_L23_Problems.pdf"}]}))
        _write(os.path.join(self.concepts, "syllabus-manifest.json"),
               json.dumps({"concepts": [{
                   "note_basename": "CSMA CD",
                   "assigned_slide_ids": [f"sha256:{sha}:p000002"]}]}))
        results = os.path.join(self.course, "results")
        self._result(results, "a-p0002.json", 2,
                     ["Question 2: Compute the backoff.", "Solution: K=3."])
        self._result(results, "a-p0009.json", 9,
                     ["Quiz-8 (PWD: 1234)", "Scan the QR code to attend"])
        self._result(results, "a-p0010.json", 10,
                     ["Slide title: Chapter overview", "Bullet: nothing here"])

    def _result(self, directory: str, name: str, page: int,
                items: list[str]) -> None:
        _write(os.path.join(directory, name), json.dumps({
            "document_sha256": self.sha, "physical_page": page,
            "text": json.dumps({"page_items": items})}))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rescues_questions_and_filters_admin_slides(self):
        rows = ip.rescue_inbuilt_questions("CN", state_root=self.state)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_page"], 2)
        self.assertIn("backoff", rows[0]["problem"])
        self.assertIn("K=3", rows[0]["solution"])
        self.assertEqual(rows[0]["concept_note"], "CSMA CD")
        self.assertEqual(rows[0]["category"], "inbuilt")

    def test_problem_deck_pages_without_markers_are_rescued(self):
        rows = ip.rescue_inbuilt_questions("CN", state_root=self.state)
        self.assertTrue(all("QR" not in r["problem"]
                            and "PWD" not in r["problem"] for r in rows))


class ConceptMappingAndRendering(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="mapping-")
        self.vault = os.path.join(self.tmp, "vault")
        _note(os.path.join(self.vault, "01-Notes", "CSMA CD.md"),
              "CSMA/CD and Ethernet LAN Architecture", "CN",
              "Ethernet uses CSMA/CD and binary exponential backoff on "
              "shared broadcast links; collision detection timing.",
              ["Collision detection", "Binary exponential backoff"],
              ["ethernet", "csma"])
        _note(os.path.join(self.vault, "01-Notes", "TCP Flow.md"),
              "TCP Flow Control and Congestion", "CN",
              "Receiver window, congestion window, slow start and AIMD.",
              ["Flow control", "Congestion window"], ["tcp"])

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_concept_mapping_uses_live_notes(self):
        notes = ip.load_concept_notes(self.vault, "CN")
        question = {"problem": "Ethernet CSMA/CD collision detection and "
                               "binary exponential backoff timing",
                    "topic_keywords": ["ethernet", "backoff"]}
        self.assertEqual(ip.map_question_to_concept(question, notes),
                         "CSMA CD")
        other = {"problem": "Receiver window congestion window slow start "
                            "AIMD TCP flow",
                 "topic_keywords": ["tcp", "congestion"]}
        self.assertEqual(ip.map_question_to_concept(other, notes), "TCP Flow")

    def test_exam_bank_is_non_spoiler_and_links_are_valid(self):
        rows = [{
            "course": "CN", "category": "exams", "doc": "CN_MIDSEM.pdf",
            "source_page": 2, "q_num": "Q3", "marks": "5 marks",
            "problem": "Compute the efficiency.\nShow every step.",
            "solution": "The efficiency is 0.9.",
            "concept_note": "CSMA CD", "qid": "eb-1",
        }, {
            "course": "CN", "category": "quizzes", "doc": "CN_QUIZ.pdf",
            "source_page": 1, "q_num": "Q1", "marks": "",
            "problem": "Pick the correct option.", "solution": "B.",
            "concept_note": "Missing Note", "qid": "eb-2",
        }]
        text = ip.render_exam_bank("CN", rows, {"CSMA CD"})
        self.assertIn("> [!example] [EXAM: CN_MIDSEM Q3 · 5 marks] "
                      "([[CN_MIDSEM.pdf#page=2|CN_MIDSEM p.2]])", text)
        self.assertIn("> > [!tip]- Solution ([[CSMA CD]])", text)
        self.assertIn("> > The efficiency is 0.9.", text)
        self.assertNotIn("> > [!tip]- Solution ([[Missing Note]])", text)
        for line in text.splitlines():
            if "The efficiency is 0.9." in line:
                self.assertTrue(line.startswith("> > "))
        self.assertIn("## Exams", text)
        self.assertIn("## Quizzes", text)
        self.assertNotIn("## Assignments", text)

    def test_injection_is_idempotent_and_above_constructed_drill(self):
        path = os.path.join(self.vault, "01-Notes", "CSMA CD.md")
        original = open(path, encoding="utf-8").read()
        original += "\n> [!example]- Drill (collapsed) -- (constructed)\n> invented\n"
        _write(path, original)
        rows = [{
            "course": "CN", "category": "exams", "doc": "CN_MIDSEM.pdf",
            "source_page": 2, "q_num": f"Q{i}", "marks": "5 marks",
            "problem": f"Real professor problem {i}.",
            "solution": "Worked answer.",
            "concept_note": "CSMA CD", "qid": f"eb-{i}",
        } for i in range(1, 4)]
        self.assertEqual(ip.inject_exam_problems_into_notes(
            self.vault, "CN", rows), 2)
        ip.inject_exam_problems_into_notes(self.vault, "CN", rows)
        text = open(path, encoding="utf-8").read()
        self.assertEqual(text.count("<!-- exam-bank: eb-"), 2)
        self.assertIn("> [!example]- Drill (collapsed) -- (constructed)", text)
        self.assertLess(text.index("<!-- exam-bank: eb-"),
                        text.index("> [!example]- Drill (collapsed)"))
        self.assertNotIn("Real professor problem 3.", text)

    def test_strip_label_preserves_words_and_hygiene_renders_latex(self):
        self.assertEqual(ip._strip_item_label("Question 2: Compute."), "Compute.")
        self.assertEqual(ip._strip_item_label("Answer: 42"), "42")
        self.assertEqual(ip._strip_item_label("Arrow labeled '<--- Past'"),
                         "Arrow labeled '<--- Past'")
        self.assertFalse(ip.looks_like_question_slide(
            ["Title: 'THE DEGREES OF FREEDOM PROBLEM'",
             "Diagram: arm sketch", "Section heading: Traditional Solutions"],
            doc="CMM_L4.pdf",
        ))
        self.assertFalse(ip.looks_like_question_slide(
            ["Text block: For all a: if a adjacent to u then D(a) = c_{u,a}"],
            doc="CN_L20_Routing.pdf",
        ))
        blk = "\n".join(ip._problem_block({
            "category": "exams", "doc": "CN_MIDSEM.pdf", "source_page": 1,
            "q_num": "Q1", "marks": "",
            "problem": r"Cost is $1000/month and \(x = 1\) with A_{10\times 2}.",
            "solution": r"Formula: 's = \begin{bmatrix} 1 \\ 2 \end{bmatrix}'",
            "concept_note": "CSMA CD", "qid": "eb-latex",
        }, {"CSMA CD"}))
        self.assertIn(r"\$1000/month", blk)
        self.assertIn("$x = 1$", blk)
        self.assertIn("$A_{10\\times 2}$", blk)
        self.assertNotIn(r"\(", blk)
        self.assertIn(r"$s = \begin{bmatrix} 1 \\ 2 \end{bmatrix}$", blk)

    def test_stale_quoted_exam_bank_blocks_are_cleaned_on_reinject(self):
        path = os.path.join(self.vault, "01-Notes", "CSMA CD.md")
        with open(path, encoding="utf-8") as handle:
            base = handle.read()
        base += (
            "\n> [!example] Drill (constructed)\n> Work\n>\n"
            "> > [!tip]- Solution\n> > Done.\n"
            "> > <!-- exam-bank: ib-stale -->\n"
            "> > [!example] [INBUILT: Stale Slide 1] ([[x.pdf#page=1|x p.1]])\n"
            "> > junk\n"
        )
        _write(path, base)
        rows = [{
            "course": "CN", "category": "tutorials", "doc": "CN_T1.pdf",
            "source_page": 1, "q_num": "Q1", "marks": "",
            "problem": r"Evaluate \(R = 2\text{ Mbps}\).",
            "solution": "Done.", "concept_note": "CSMA CD", "qid": "eb-clean",
        }]
        self.assertGreater(ip.inject_exam_problems_into_notes(
            self.vault, "CN", rows), 0)
        text = open(path, encoding="utf-8").read()
        self.assertNotIn("ib-stale", text)
        self.assertIn("<!-- exam-bank: eb-clean -->", text)
        self.assertIn("$R = 2\\text{ Mbps}$", text)
        self.assertEqual(ip.inject_exam_problems_into_notes(
            self.vault, "CN", rows), 0)
class SurgicalFixTests(unittest.TestCase):
    def test_strip_item_label_handles_letter_numbered_prompts(self):
        self.assertEqual(ip._strip_item_label("Q1: find it"), "find it")
        self.assertEqual(ip._strip_item_label("A1: yes"), "yes")
        self.assertEqual(ip._strip_item_label("Q3: find it"), "find it")
        for keep in ("Arrow labeled '<--- Past'", "Questions are hard"):
            self.assertEqual(ip._strip_item_label(keep), keep)

    def test_unpunctuated_numbered_prompts_are_question_slides(self):
        self.assertTrue(ip.looks_like_question_slide(
            ["Question 3 Determine the transmit efficiency."], doc="CN_L4.pdf"))
        self.assertTrue(ip.looks_like_question_slide(
            ["Q2 Compute the CRC for 1101."], doc="CN_L4.pdf"))
        self.assertTrue(ip.looks_like_question_slide(
            ["Q3 x"], doc="CN_L4.pdf"))
        self.assertTrue(ip.looks_like_question_slide(
            ["Q3a Find x"], doc="CN_L4.pdf"))
        self.assertFalse(ip.looks_like_question_slide(
            ["Q3xyz is a label"], doc="CN_L4.pdf"))
        self.assertFalse(ip.looks_like_question_slide(
            ["Q3x"], doc="CN_L4.pdf"))
        self.assertFalse(ip.looks_like_question_slide(
            ["THE DEGREES OF FREEDOM PROBLEM"], doc="CMM_L4.pdf"))
        self.assertFalse(ip.looks_like_question_slide(
            ["Two different problems appear here"], doc="CMM_L4.pdf"))

    def test_strip_injected_block_keeps_following_human_callout(self):
        text = (
            "Intro\n\n"
            "<!-- exam-bank: eb-1 -->\n"
            "> [!example] [EXAM: E Q1] ([[E.pdf#page=1|E p.1]])\n"
            "> injected body\n>\n"
            "> > [!tip]- Solution\n> > answer\n\n"
            "> [!warning] Human note\n> keep me\n"
        )
        out = ip._strip_injected_exam_bank_blocks(text)
        self.assertNotIn("exam-bank: eb-1", out)
        self.assertNotIn("injected body", out)
        self.assertNotIn("answer", out)
        self.assertIn("> [!warning] Human note", out)
        self.assertIn("> keep me", out)


if __name__ == "__main__":
    unittest.main()
