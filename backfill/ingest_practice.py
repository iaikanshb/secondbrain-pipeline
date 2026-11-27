#!/usr/bin/env python3
"""Ingest real assessment questions into the vault practice layer.

Deterministic, cache-first, offline-testable:

* catalog-driven extraction of exams/quizzes/tutorials/assignments from
  ``docs/COURSES_V2.json`` (PDF native text + 130 DPI page renders, or a
  directly supplied image);
* zero-LLM rescue of question slides already present in the V2 page caches;
* TF/overlap concept mapping against the live concept notes;
* publication of ``04-Practice/<COURSE> Exam Bank.md`` in a deliberately
  non-spoiler callout format;
* idempotent injection of real professor problems above ``(constructed)``
  drills in mapped notes.

Only model touchpoint: ``providers.call("vision_extract", ...)``.  It is
lazily imported and can be replaced with ``extract_fn`` in tests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from collections import defaultdict
from typing import Any, Callable

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import obsidian_hygiene  # noqa: E402

COURSES = ("BDA", "CMM", "CN", "EML", "EVS")
ASSESSMENT_CATEGORIES = ("exams", "quizzes", "tutorials",
                         "tutorial_solutions", "assignments")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MIME_BY_EXT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".png": "image/png", ".webp": "image/webp"}
SECTION_ORDER = ("Exams", "Quizzes", "Tutorials", "Assignments",
                 "Inbuilt Lecture Exercises")
SECTION_FOR = {"exams": "Exams", "quizzes": "Quizzes",
               "tutorials": "Tutorials", "tutorial_solutions": "Tutorials",
               "assignments": "Assignments", "inbuilt":
               "Inbuilt Lecture Exercises"}
LABEL_FOR = {"exams": "EXAM", "quizzes": "QUIZ", "tutorials": "TUTORIAL",
             "tutorial_solutions": "TUTORIAL SOLUTION",
             "assignments": "ASSIGNMENT", "inbuilt": "INBUILT"}
STATE_ROOT = os.path.expanduser(
    "~/.local/state/secondbrain-development")
DEFAULT_MAX_PAGES = 15

_STOP = set("""a an the and or of to in on for with by from is are was were be been
being this that these those it its as at into over under about after before
between during through we you they i he she them our your their not no if then
than so such can could may might must should would will do does did done have
has had using use used where when which who whom whose what why how all any
each other more most some only also both very just same given find show let
consider following case cases problem question answer solution marks mark
""".split())

EXTRACT_PROMPT = """You are transcribing genuine assessment questions from a
university course document.  The page text and page image(s) are the only
truth.  Never invent a question that is not present.

Return JSON only, exactly:
{{"questions": [{{"q_num": "Q1", "marks": "5 marks" or "",
  "problem": "complete self-contained question preserving LaTeX",
  "solution": "official solution if the source contains one, else a concise
  correct worked solution",
  "has_official_solution": true or false,
  "source_page": 1,
  "topic_keywords": ["keyword1", "keyword2"]}}]}}

Rules:
- Preserve formulas as LaTeX; include all sub-parts, numbers, units and
  assumptions needed to solve the problem without the original page.
- If the source supplies a solution, transcribe it as the official solution.
  Otherwise derive a concise worked solution and set has_official_solution
  false.
- SKIP administrative/non-question pages cleanly: cover pages, grading
  rubrics, attendance/QR password slides, logistics, reading lists.
- Return {{"questions": []}} when the page contains no assessable question.

--- DOCUMENT: {document} (category: {category}) ---
{page_text}
"""


# ---------------------------------------------------------------- utilities
def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha12(path: str) -> str:
    """First 12 hex chars of the file's SHA-256 (streamed, no full load)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()[:12]


def _atomic_write_text(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: str) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _extract_json(text: Any) -> Any | None:
    """First complete JSON object/array in a fenced or raw response."""
    if isinstance(text, (dict, list)):
        return text
    if not isinstance(text, str):
        return None
    text = text.strip()
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
            return value
        except ValueError:
            continue
    return None


def _parse_frontmatter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    try:
        import yaml
        data = yaml.safe_load(text[3:end])
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _frontmatter_value(fm: dict, key: str, default: str) -> str:
    value = fm.get(key, default)
    return str(value) if value is not None else default


# ------------------------------------------------------------- catalog layer
def catalog_path() -> str:
    return os.path.join(REPO, "docs", "COURSES_V2.json")


def load_catalog(path: str | None = None) -> dict:
    return _read_json(path or catalog_path())


def course_documents(catalog: dict, course: str,
                     categories: tuple[str, ...] = ASSESSMENT_CATEGORIES
                     ) -> list[dict]:
    """Non-deck assessment documents in the required priority order."""
    spec = catalog.get(course) or {}
    documents = []
    for category in categories:
        for filename in spec.get(category) or []:
            if isinstance(filename, str) and filename.strip():
                documents.append({"course": course, "category": category,
                                  "file": filename.strip()})
    return documents


def resolve_document(filename: str, resources: str | None = None) -> str:
    root = resources or os.environ.get("SECONDBRAIN_V2_RESOURCES") \
        or os.path.join(os.path.expanduser("~"), "Documents",
                        "second-brain-v2", "02-Resources")
    if os.path.isabs(filename):
        return filename
    return os.path.join(root, filename)


# -------------------------------------------------------------- PDF/images
def _pymupdf():
    try:
        import pymupdf  # noqa: F401
        return pymupdf
    except ImportError as exc:  # pragma: no cover - dependency is required
        raise RuntimeError("pymupdf is required for PDF ingestion") from exc


def _sparse_or_math(text: str) -> bool:
    compact = re.sub(r"\s+", "", text or "")
    if len(compact) < 220:
        return True
    math_marks = len(re.findall(r"[$\\^_{}=]|\\frac|\\sum|\\int", text or ""))
    return math_marks >= max(8, len(compact) // 90)


def _document_page_records(path: str, category: str,
                           max_pages: int = DEFAULT_MAX_PAGES
                           ) -> list[tuple[int, str, tuple[str, bytes] | None]]:
    """Return [(page_num, native_text, optional (mime, png_bytes)), ...]."""
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXTS:
        mime = MIME_BY_EXT.get(ext, "image/png")
        with open(path, "rb") as handle:
            return [(1, "", (mime, handle.read()))]
    if ext != ".pdf":
        raise ValueError(f"unsupported practice document: {os.path.basename(path)}")

    pymupdf = _pymupdf()
    records: list[tuple[int, str, tuple[str, bytes] | None]] = []
    with pymupdf.open(path) as doc:
        for page_index in range(min(len(doc), max(1, int(max_pages)))):
            page = doc[page_index]
            text = page.get_text("text") or ""
            always_render = category in {"exams", "quizzes", "tutorials",
                                         "tutorial_solutions"}
            img: tuple[str, bytes] | None = None
            if always_render or _sparse_or_math(text):
                pixmap = page.get_pixmap(dpi=120)
                img = ("image/png", pixmap.tobytes("png"))
            records.append((page_index + 1, text, img))
    return records


def document_pages(path: str, category: str,
                   max_pages: int = DEFAULT_MAX_PAGES) -> tuple[str, list[tuple[str, bytes]]]:
    """Return (native text with page markers, [(mime, png bytes), ...])."""
    recs = _document_page_records(path, category, max_pages)
    texts = [f"\n--- PAGE {p} ---\n{t}" for p, t, _ in recs if t or len(recs) > 1]
    images = [img for _, _, img in recs if img is not None]
    return "".join(texts), images


# -------------------------------------------------------------- extraction
def cache_path(vault: str, course: str, sha12: str) -> str:
    return os.path.join(vault, "04-Practice", ".cache", course,
                        f"{sha12}.json")


def _normalize_questions(payload: Any) -> list[dict]:
    if isinstance(payload, dict):
        rows = payload.get("questions")
        if rows is None:
            rows = payload.get("items") or []
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        problem = str(row.get("problem") or row.get("question") or "").strip()
        if not problem:
            continue
        try:
            page = int(row.get("source_page") or 1)
        except (TypeError, ValueError):
            page = 1
        keywords = row.get("topic_keywords") or []
        if isinstance(keywords, str):
            keywords = [k.strip() for k in keywords.split(",") if k.strip()]
        out.append({
            "q_num": str(row.get("q_num") or f"Q{len(out) + 1}").strip(),
            "marks": str(row.get("marks") or "").strip(),
            "problem": problem,
            "solution": str(row.get("solution") or "").strip(),
            "has_official_solution": bool(row.get("has_official_solution")),
            "source_page": page,
            "topic_keywords": [str(k) for k in keywords if str(k).strip()],
        })
    return out


def _default_extract(prompt: str, images: list[tuple[str, bytes]], *,
                     course: str, category: str) -> str:
    import providers
    return providers.call(
        "vision_extract", prompt, images=images, json_mode=True,
        course=course, stage="ingest_practice")


def question_id(course: str, category: str, doc: str, page: int,
                q_num: str, problem: str) -> str:
    raw = f"{course}|{category}|{doc}|{page}|{q_num}|{problem[:160]}"
    return "eb-" + _sha256_bytes(raw.encode("utf-8"))[:12]


def extract_document(path: str, *, course: str, category: str, vault: str,
                     max_pages: int = DEFAULT_MAX_PAGES,
                     extract_fn: Callable[..., Any] | None = None,
                     force: bool = False) -> list[dict]:
    """Extract one document with an atomic per-document cache."""
    sha12 = file_sha12(path)
    cached = cache_path(vault, course, sha12)
    if not force and os.path.exists(cached):
        payload = _read_json(cached)
        if isinstance(payload, dict) and isinstance(payload.get("questions"), list):
            return payload["questions"]

    recs = _document_page_records(path, category, max_pages)
    caller = extract_fn or _default_extract
    doc = os.path.basename(path)
    chunk_size = 4
    questions: list[dict] = []
    for start in range(0, max(1, len(recs)), chunk_size):
        chunk = recs[start:start + chunk_size]
        text = "".join(f"\n--- PAGE {p} ---\n{t}" for p, t, _ in chunk if t or len(recs) > 1)
        images = [img for _, _, img in chunk if img is not None]
        prompt = EXTRACT_PROMPT.format(
            document=doc, category=category,
            page_text=text or "(image-only document)")
        raw = caller(prompt, images, course=course, category=category)
        chunk_qs = _normalize_questions(_extract_json(raw))
        default_page = chunk[0][0] if chunk else 1
        for row in chunk_qs:
            row.update({
                "course": course,
                "category": category,
                "source_kind": "assessment",
                "doc": doc,
                "source_page": int(row.get("source_page") or default_page),
            })
            row["qid"] = question_id(course, category, doc, row["source_page"],
                                     row["q_num"], row["problem"])
            questions.append(row)
    # Deduplicate across chunks by qid while preserving order
    seen_qids: set[str] = set()
    deduped: list[dict] = []
    for q in questions:
        if q["qid"] not in seen_qids:
            seen_qids.add(q["qid"])
            deduped.append(q)
    questions = deduped
    payload = {"schema": "secondbrain-practice-cache/1", "course": course,
               "document": doc, "sha12": sha12, "questions": questions}
    _atomic_write_text(cached, json.dumps(payload, indent=1,
                                          sort_keys=True) + "\n")
    return questions


# ------------------------------------------------------ lecture rescue (0 LLM)
_ADMIN_PATTERNS = (
    r"note on the use of these powerpoint slides",
    r"all rights reserved",
    r"revision history",
    r"\bgrading\b|\bweightage\b|\brubric\b|\bmarks distribution\b",
    r"\battendance\b.*\b(qr|code|scan|pwd|password)\b",
    r"\bquiz[-\s]*\d+\s*\(\s*pwd",
    r"\bpwd\s*:",
    r"\bqr\s*code\b",
    r"forms\.gle|scan the (qr|code)|office hours|course logistics",
    r"\bchapter overview\b",
)
_ADMIN_RE = re.compile("|".join(_ADMIN_PATTERNS), re.IGNORECASE)
_Q_RE = re.compile(
    r"(^|\|\s*)(?:[-*•]\s+)?(?:(?:question|exercise|problem)\s*(?:\d+[a-z]?|[a-z])?\s*[:.\-]|"
    r"q\s*\d*\s*[:.\-])\s*\S",
    re.IGNORECASE,
)
_Q_ITEM_RE = re.compile(
    r"^\s*(?:[-*•]\s+)?(?:"
    r"(?:question|exercise|problem|q)\s*\d+[a-z]?\s+(?=\S)"
    r"|(?:question|exercise|problem)\s*(?:\d+[a-z]?|[a-z])?\s*[:.\-]\s*"
    r"|q\s*\d*\s*[:.\-]\s*"
    r")\S",
    re.IGNORECASE,
)
_OCR_LAYOUT_RE = re.compile(
    r"^\s*(?:panel\b|illustration\b|diagram\b|slide\s+(?:title|heading|footer|page)|"
    r"section\s+(?:heading|header)|title:|subtitle:|footer:|"
    r"(?:left|right|top|bottom)(?:[-\s]+(?:top|bottom|text|bullet|pseudocode))?\s*:|"
    r"text\s+block:|boxed\s+bullet|bullet\b|sub-?bullet\b)",
    re.IGNORECASE,
)
_PROBLEM_DECK_RE = re.compile(r"problems|crcexample", re.IGNORECASE)
_QUIZ_DECK_RE = re.compile(r"quiz\d", re.IGNORECASE)


def _items_text(items: list[Any]) -> str:
    return " | ".join(str(item) for item in items if str(item).strip())


def is_admin_slide(items: list[Any], doc: str = "") -> bool:
    text = _items_text(items)
    if _ADMIN_RE.search(text):
        return True
    if re.search(r"\b(cover|agenda|announcements?)\b", text, re.I) \
            and not _Q_RE.search(text):
        return True
    return False


def looks_like_question_slide(items: list[Any], doc: str = "") -> bool:
    if not items or is_admin_slide(items, doc):
        return False
    stem = os.path.splitext(os.path.basename(doc))[0]
    if _PROBLEM_DECK_RE.search(stem):
        return len([i for i in items if str(i).strip()]) >= 2
    cleaned = [str(i).strip() for i in items if str(i).strip()]
    if _QUIZ_DECK_RE.search(stem) and any(
        _Q_ITEM_RE.match(item) or re.search(r"\bquestion\s*\d+\b", item, re.I)
        for item in cleaned
    ):
        return True
    if any(_Q_ITEM_RE.match(item) for item in cleaned):
        # Skip pure slide-layout OCR dumps unless they actually ask/solve a prompt.
        non_layout = [item for item in cleaned if not _OCR_LAYOUT_RE.match(item)]
        return bool(non_layout)
    return False


def _strip_item_label(item: str) -> str:
    clean = str(item).strip().lstrip("-*• ").strip()
    return re.sub(
        r"^(?:(?:question|answer|solution|exercise|problem)\b\s*\d*\s*[:.\-]?"
        r"|(?:q|a)(?:\s*\d+)?\s*[:.\-])\s*",
        "",
        clean,
        flags=re.I,
    ).strip()


def _split_question(items: list[Any]) -> tuple[str, str]:
    cleaned = [str(i).strip() for i in items if str(i).strip()]
    if not cleaned:
        return "", ""
    start = next((i for i, item in enumerate(cleaned)
                  if _Q_RE.search(item)), 0)
    answer = next((i for i in range(start, len(cleaned))
                   if re.match(r"^\s*[>|]?\s*(a|answer|solution)\s*\d*"
                               r"\s*[:.\-]", cleaned[i], re.I)), None)
    if answer is None:
        # "Answer:" embedded at the end of one item.
        for i in range(start, len(cleaned)):
            parts = re.split(r"\s*\b(?:A|Answer|Solution)\s*\d*\s*[:.\-]\s*",
                             cleaned[i], maxsplit=1)
            if len(parts) == 2 and parts[0].strip():
                cleaned[i:i + 1] = [parts[0], "A: " + parts[1]]
                answer = i + 1
                break
    if answer is None:
        return "\n".join(_strip_item_label(i) for i in cleaned[start:]), ""
    problem = "\n".join(_strip_item_label(i) for i in cleaned[start:answer]
                        if _strip_item_label(i))
    solution = "\n".join(_strip_item_label(i) for i in cleaned[answer:]
                         if _strip_item_label(i))
    return problem, solution


def _keywords(text: str, limit: int = 10) -> list[str]:
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9+-]{2,}",
                                           text or "")]
    out = []
    for word in words:
        if word in _STOP or word in out:
            continue
        out.append(word)
        if len(out) >= limit:
            break
    return out


def _marks(text: str) -> str:
    match = re.search(r"\b\d+(?:\.\d+)?\s*marks?\b", text or "", re.I)
    return match.group(0) if match else ""


def _state_areas(course: str, state_root: str) -> list[str]:
    root = state_root or STATE_ROOT
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    prefixes = (f"v2-course-{course}", f"v2-concepts-{course}")
    return [os.path.join(root, name) for name in names
            if any(name == p or name.startswith(p + "-") for p in prefixes)]


def _source_names(area: str) -> dict[str, str]:
    path = os.path.join(area, "course-manifest.json")
    if not os.path.exists(path):
        return {}
    try:
        manifest = _read_json(path)
    except (OSError, ValueError):
        return {}
    return {str(src.get("document_sha256")): os.path.basename(
        str(src.get("file", ""))) for src in manifest.get("sources", [])
        if isinstance(src, dict) and src.get("document_sha256")}


def _syllabus_concepts(area: str) -> tuple[dict[str, str], list[dict]]:
    path = os.path.join(area, "syllabus-manifest.json")
    if not os.path.exists(path):
        return {}, []
    try:
        payload = _read_json(path)
    except (OSError, ValueError):
        return {}, []
    slide_to_note: dict[str, str] = {}
    concepts = []
    for concept in payload.get("concepts") or []:
        if not isinstance(concept, dict):
            continue
        note = str(concept.get("note_basename")
                   or concept.get("canonical_title") or "").strip()
        concepts.append(concept)
        for slide_id in concept.get("assigned_slide_ids") or []:
            slide_to_note[str(slide_id)] = note
    return slide_to_note, concepts


def _page_items(result: dict) -> list[str]:
    if isinstance(result.get("page_items"), list):
        return [str(i) for i in result["page_items"] if str(i).strip()]
    parsed = _extract_json(result.get("text") or "")
    if isinstance(parsed, dict) and isinstance(parsed.get("page_items"), list):
        return [str(i) for i in parsed["page_items"] if str(i).strip()]
    if isinstance(parsed, list):
        return [str(i) for i in parsed if str(i).strip()]
    return []


def _assessment_basenames(course: str, catalog: dict | None = None) -> set[str]:
    if catalog is None:
        cat_path = catalog_path()
        if os.path.exists(cat_path):
            try:
                catalog = _read_json(cat_path)
            except (OSError, ValueError):
                catalog = {}
        else:
            catalog = {}
    return {os.path.basename(d["file"])
            for d in course_documents(catalog, course)}


def rescue_inbuilt_questions(course: str, *, state_root: str | None = None,
                             concept_notes: list[dict] | None = None,
                             catalog: dict | None = None
                             ) -> list[dict]:
    """Rescue inbuilt lecture Q&A / worked-problem slides from page caches."""
    root = state_root or STATE_ROOT
    rescued: list[dict] = []
    seen: set[str] = set()
    areas = _state_areas(course, root)
    assess_docs = _assessment_basenames(course, catalog)
    slide_to_note: dict[str, str] = {}
    doc_by_sha: dict[str, str] = {}
    res_root = os.environ.get("SECONDBRAIN_V2_RESOURCES") or os.path.join(
        os.path.expanduser("~"), "Documents", "second-brain-v2", "02-Resources")
    existing_pdfs: set[str] = set()
    if os.path.isdir(res_root):
        for _root, _dirs, files in os.walk(res_root):
            existing_pdfs.update(files)
    # Prefer dated/newer areas and filenames that still exist in 02-Resources.
    ordered_areas = sorted(areas, key=lambda p: (
        bool(re.search(r"-20\d{6}", os.path.basename(p))),
        os.path.basename(p),
    ))
    doc_area: dict[str, str] = {}
    for area in ordered_areas:
        area_name = os.path.basename(area)
        for sha_k, fname in _source_names(area).items():
            current = doc_by_sha.get(sha_k)
            if current is None or (
                fname in existing_pdfs
                and (current not in existing_pdfs
                     or doc_area.get(sha_k, "") < area_name)
            ):
                doc_by_sha[sha_k] = fname
                doc_area[sha_k] = area_name
        slides, _concepts = _syllabus_concepts(area)
        slide_to_note.update(slides)
    for area in ordered_areas:
        results_dir = os.path.join(area, "results")
        if not os.path.isdir(results_dir):
            continue
        for name in sorted(os.listdir(results_dir)):
            if not name.endswith(".json"):
                continue
            try:
                result = _read_json(os.path.join(results_dir, name))
            except (OSError, ValueError):
                continue
            if not isinstance(result, dict):
                continue
            sha = str(result.get("document_sha256") or "")
            doc = doc_by_sha.get(sha) or str(result.get("source")
                                             or f"{sha[:12]}.pdf")
            if os.path.basename(doc) in assess_docs:
                continue
            items = _page_items(result)
            if not looks_like_question_slide(items, doc):
                continue
            try:
                page = int(result.get("physical_page") or 1)
            except (TypeError, ValueError):
                page = 1
            problem, solution = _split_question(items)
            if not problem:
                continue
            slide_id = f"sha256:{sha}:p{page:06d}"
            concept = slide_to_note.get(slide_id)
            qid = "ib-" + _sha256_bytes(
                f"{course}|inbuilt|{doc}|{page}|{problem[:160]}".encode()
            )[:12]
            if qid in seen:
                continue
            seen.add(qid)
            row = {
                "course": course, "category": "inbuilt",
                "source_kind": "inbuilt", "doc": doc, "source_page": page,
                "q_num": f"Slide {page}", "marks": _marks(problem),
                "problem": problem,
                "solution": solution or "Worked solution is on the lecture slide.",
                "has_official_solution": bool(solution),
                "topic_keywords": _keywords(problem),
                "qid": qid, "concept_note": concept or None,
            }
            if concept_notes and not row["concept_note"]:
                row["concept_note"] = map_question_to_concept(row, concept_notes)
            rescued.append(row)
    # One slide per (course, doc, page); the newest area's version wins so
    # the same slide cached in several state dirs appears exactly once.
    by_page: dict[tuple[str, str, int], dict] = {}
    for row in rescued:
        by_page[(row["course"], row["doc"], row["source_page"])] = row
    return list(by_page.values())


# ------------------------------------------------------------ concept mapping
def _abstract(text: str) -> str:
    match = re.search(r"^>\s*\[!abstract\][^\n]*\n((?:>.*(?:\n|$))*)",
                      text, re.M)
    if not match:
        return ""
    return " ".join(line.lstrip("> ").strip()
                    for line in match.group(1).splitlines() if line.strip())


def _concept_weights(title: str, tags: list[str], headings: list[str],
                     abstract: str) -> tuple[dict[str, float], float]:
    weights: dict[str, float] = defaultdict(float)
    title_terms = set(_keywords(title))
    for term in title_terms:
        weights[term] = max(weights[term], 4.0)
    for tag in tags:
        for term in _keywords(str(tag)):
            weights[term] = max(weights[term], 3.0)
    for heading in headings:
        for term in _keywords(str(heading)):
            weights[term] = max(weights[term], 2.0)
    for term in _keywords(abstract):
        weights[term] = max(weights[term], 1.0)
    return dict(weights), 0.0


def load_concept_notes(vault: str, course: str) -> list[dict]:
    notes_dir = os.path.join(vault, "01-Notes")
    notes = []
    if not os.path.isdir(notes_dir):
        return notes
    for name in sorted(os.listdir(notes_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(notes_dir, name)
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            continue
        fm = _parse_frontmatter(text)
        if str(fm.get("course") or "").strip() != course:
            continue
        title = str(fm.get("title") or name[:-3]).strip()
        tags = fm.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        headings = [h.strip() for h in re.findall(r"^##\s+(.+)$", text, re.M)
                    if h.strip().lower() != "sources"]
        notes.append({"basename": name[:-3], "title": title,
                      "tags": [str(t) for t in tags], "headings": headings,
                      "abstract": _abstract(text), "path": path})
    return notes


def map_question_to_concept(question: dict | str,
                            concepts: list[dict],
                            threshold: float = 0.12) -> str | None:
    """Best deterministic TF/overlap concept match, or None below threshold."""
    if not concepts:
        return None
    if isinstance(question, str):
        text = question
        keywords: list[str] = []
    else:
        text = str(question.get("problem") or "")
        keywords = [str(k) for k in question.get("topic_keywords") or []]
        text += " " + " ".join(keywords)
    q_terms = set(_keywords(text, limit=400))
    if not q_terms:
        return None
    best_note, best_score = None, 0.0
    for concept in concepts:
        weights, _ = _concept_weights(
            str(concept.get("title") or ""),
            list(concept.get("tags") or []),
            list(concept.get("headings") or []),
            str(concept.get("abstract") or ""))
        if not weights:
            continue
        overlap = sum(weights.get(term, 0.0) for term in q_terms)
        denom = math.sqrt(len(q_terms)) * math.sqrt(sum(weights.values()))
        score = overlap / denom if denom else 0.0
        title_terms = set(_keywords(str(concept.get("title") or "")))
        if q_terms & title_terms:
            score += 0.5 * len(q_terms & title_terms) / len(title_terms)
        if score > best_score:
            best_note, best_score = str(concept.get("basename")), score
    return best_note if best_score >= threshold else None


def map_all_questions(questions: list[dict],
                      concepts: list[dict]) -> list[dict]:
    for row in questions:
        if not row.get("concept_note"):
            best = map_question_to_concept(row, concepts)
            if best:
                row["concept_note"] = best
    return questions


# ------------------------------------------------------------ markdown output
def _quote_lines(text: str, prefix: str) -> list[str]:
    lines = str(text or "").replace("\r\n", "\n").split("\n") or [""]
    return [prefix + line if line else prefix.rstrip()
            for line in lines]


def _problem_block(row: dict, valid_notes: set[str] | None = None) -> list[str]:
    category = str(row.get("category") or "exams")
    label = LABEL_FOR.get(category, "EXAM")
    doc = str(row.get("doc") or "source.pdf")
    stem = os.path.splitext(doc)[0]
    page = int(row.get("source_page") or 1)
    marks = str(row.get("marks") or "").strip()
    title = f"[{label}: {stem} {row.get('q_num') or ''}"
    if marks:
        title += f" · {marks}"
    title += "]"
    ext = os.path.splitext(doc)[1].lower()
    anchor = f"#page={page}" if ext == ".pdf" else ""
    link = f"[[{doc}{anchor}|{stem} p.{page}]]"
    lines = [f"> [!example] {title} ({link})"]
    prob_clean = obsidian_hygiene.sanitize_obsidian_markdown(
        row.get("problem") or "")
    sol_clean = obsidian_hygiene.sanitize_obsidian_markdown(
        row.get("solution") or "Solution not stated in the source.")
    lines += _quote_lines(prob_clean, "> ")
    lines.append(">")
    concept = str(row.get("concept_note") or "")
    valid = valid_notes if valid_notes is not None else set()
    target = f" ([[{concept}]])" if concept and concept in valid else ""
    lines.append(f"> > [!tip]- Solution{target}")
    lines += _quote_lines(sol_clean, "> > ")
    return lines


def render_exam_bank(course: str, questions: list[dict],
                     valid_notes: set[str] | None = None) -> str:
    by_section: dict[str, list[dict]] = defaultdict(list)
    seen: set[str] = set()
    for row in questions:
        qid = str(row.get("qid") or "")
        if qid and qid in seen:
            continue
        seen.add(qid)
        by_section[SECTION_FOR.get(str(row.get("category")), "Exams")].append(row)
    lines = [
        "---",
        f"title: {course} Exam Bank",
        "type: practice",
        f"course: {course}",
        "tags: [practice, exam-bank]",
        "status: clean",
        "---",
        "",
        f"# {course} Exam Bank",
        "",
        "> [!info] Non-spoiler practice bank -- every worked solution is collapsed.",
        "",
    ]
    for section in SECTION_ORDER:
        rows = by_section.get(section)
        if not rows:
            continue
        rows.sort(key=lambda r: (str(r.get("doc")), int(r.get("source_page") or 0),
                                 str(r.get("q_num"))))
        lines += [f"## {section}", ""]
        for row in rows:
            lines += _problem_block(row, valid_notes)
            lines.append("")
    if not any(by_section.values()):
        lines += ["_No assessment questions ingested yet._", ""]
    return "\n".join(lines).rstrip() + "\n"


def publish_exam_bank(vault: str, course: str, questions: list[dict]) -> str:
    notes = {n["basename"] for n in load_concept_notes(vault, course)}
    path = os.path.join(vault, "04-Practice", f"{course} Exam Bank.md")
    _atomic_write_text(path, render_exam_bank(course, questions, notes))
    return path


def _injection_block(row: dict) -> list[str]:
    marker = f"<!-- exam-bank: {row['qid']} -->"
    return [marker] + _problem_block(row) + [""]


def _insert_index(lines: list[str]) -> int:
    for index, line in enumerate(lines):
        if line.lstrip().startswith("> [!example]"):
            window = "\n".join(lines[index:index + 3])
            if "(constructed)" in window:
                return index
    for index, line in enumerate(lines):
        if re.match(r"^##\s+Sources\s*$", line.strip(), re.I):
            return index
    return len(lines)


def _strip_injected_exam_bank_blocks(text: str) -> str:
    """Remove prior `<!-- exam-bank: ... -->` callout injections so stale
    formatting or pruned inbuilt slides are refreshed deterministically."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if re.match(r"^(?:>\s*)*<!--\s*exam-bank:\s*[^\s>]+\s*-->\s*$", lines[i]):
            i += 1
            # Consume ONLY the injected `> [!example]` callout; a human
            # `> [!warning]` / `> [!danger]` callout below it must survive.
            if i < n and re.match(r"^(?:>\s*)*\[!example\]", lines[i]):
                i += 1
                while i < n and lines[i].lstrip().startswith(">"):
                    if re.match(r"^>\s*\[!", lines[i]):
                        break
                    i += 1
            while i < n and not lines[i].strip() and out and not out[-1].strip():
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def inject_exam_problems_into_notes(vault: str, course: str,
                                    questions: list[dict],
                                    cap: int = 2) -> int:
    """Inject up to ``cap`` real problems above each note's constructed drill."""
    by_note: dict[str, list[dict]] = defaultdict(list)
    seen_qids: dict[str, set[str]] = defaultdict(set)
    for row in questions:
        note = str(row.get("concept_note") or "").strip()
        qid = str(row.get("qid") or "")
        if note and qid not in seen_qids[note]:
            seen_qids[note].add(qid)
            by_note[note].append(row)
    changed = 0
    notes_dir = os.path.join(vault, "01-Notes")
    candidates = set(by_note.keys())
    if os.path.isdir(notes_dir):
        for fname in sorted(os.listdir(notes_dir)):
            if not fname.endswith(".md"):
                continue
            note = fname[:-3]
            if note in candidates:
                continue
            p = os.path.join(notes_dir, fname)
            with open(p, encoding="utf-8") as handle:
                head = handle.read(600)
            fm = _parse_frontmatter(head)
            if str(fm.get("course") or "").strip() == course:
                candidates.add(note)
    for note in sorted(candidates):
        path = os.path.join(vault, "01-Notes", f"{note}.md")
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as handle:
            orig_text = handle.read()
        rows = by_note.get(note, [])
        stripped = _strip_injected_exam_bank_blocks(orig_text)
        text = stripped
        inserted = 0
        for row in rows[:cap]:
            lines = text.split("\n")
            block = _injection_block(row)
            index = _insert_index(lines)
            before = lines[:index]
            after = lines[index:]
            if before and before[-1].strip():
                block = [""] + block
            if after and after[0].strip() and block[-1].strip():
                block = block + [""]
            lines = before + block + after
            text = "\n".join(lines)
            inserted += 1
        if not text.endswith("\n"):
            text += "\n"
        if text != orig_text:
            _atomic_write_text(path, text)
            changed += inserted or 1
    return changed


# ---------------------------------------------------------------------- CLI
def run(vault: str, courses: list[str], max_pages: int = DEFAULT_MAX_PAGES,
        *, skip_inject: bool = False, rescue_only: bool = False,
        force: bool = False, extract_fn: Callable[..., Any] | None = None,
        catalog: dict | None = None, state_root: str | None = None) -> dict:
    vault = os.path.expanduser(vault)
    catalog = catalog or load_catalog()
    summary = {}
    for course in courses:
        concepts = load_concept_notes(vault, course)
        questions: list[dict] = []
        if not rescue_only:
            resources = os.environ.get("SECONDBRAIN_V2_RESOURCES")
            for document in course_documents(catalog, course):
                path = resolve_document(document["file"], resources)
                if not os.path.exists(path):
                    print(f"  [skip] missing {document['file']}", flush=True)
                    continue
                questions += extract_document(
                    path, course=course, category=document["category"],
                    vault=vault, max_pages=max_pages,
                    extract_fn=extract_fn, force=force)
        rescued = rescue_inbuilt_questions(
            course, state_root=state_root, concept_notes=concepts,
            catalog=catalog)
        questions += rescued
        map_all_questions(questions, concepts)
        published = publish_exam_bank(vault, course, questions)
        injected = 0
        if not skip_inject:
            injected = inject_exam_problems_into_notes(vault, course, questions)
        summary[course] = {"questions": len(questions),
                           "rescued": len(rescued), "injected": injected,
                           "bank": published}
        print(f"  {course}: {len(questions)} questions "
              f"({len(rescued)} rescued), injected {injected}", flush=True)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", default=os.environ.get(
        "SECONDBRAIN_VAULT", os.path.expanduser("~/Documents/second-brain-v2")))
    parser.add_argument("--courses", nargs="+", default=list(COURSES))
    parser.add_argument("--max-pages-per-doc", type=int,
                        default=DEFAULT_MAX_PAGES)
    parser.add_argument("--skip-inject", action="store_true")
    parser.add_argument("--rescue-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    run(args.vault, args.courses, args.max_pages_per_doc,
        skip_inject=args.skip_inject, rescue_only=args.rescue_only,
        force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
