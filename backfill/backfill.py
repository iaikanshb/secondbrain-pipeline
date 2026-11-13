#!/usr/bin/env python3
"""One-time full vault reconstruction driver (backfill branch ONLY).

Sequence (see conversation/design notes):
  1. Sources (textbooks/papers from .textbook_manifest.json): re-indexed
     from the archive with pure local extraction -- no transcription, no
     vision calls; their text layers are clean and this is what FTS5 needs.
  2. Lectures + practice PDFs, chronological (oldest first, so early
     lectures become the canonical notes later ones link/merge into, and
     every lecture grounds against the already-indexed textbooks):
     per page, vision-transcribe with z.ai glm-5.3-flash; a degenerate
     transcript (early stop, loopy, near-empty) keeps its best result and
     is flagged for review (kimi-k3 was dropped by decision).
  3. Per doc: classify -> file (lecture path incl. dedupe/grounding-time
     OCR/coverage/MOCs/flashcards, or practice path) -> git commit.

Resumable: page-level transcripts checkpoint to backfill/transcripts/,
per-doc completion to backfill/done.json -- a killed run picks up where
it stopped. Post-backfill: filing calls route to
z.ai glm-5.3-flash via zai_client (post-backfill topology).

`--wipe` is DISABLED (Phase 0): it now raises a loud RuntimeError before
any deletion; destructive wipe is not an approved migration strategy.
Normal ingestion is unchanged. Anki changes are outside this command.
"""
import contextlib
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile

import classify  # noqa: E402
import config  # noqa: E402
import coverage  # noqa: E402
import exercises  # noqa: E402
import filing  # noqa: E402
import flashcards  # noqa: E402
import glm_ocr  # noqa: E402
import ground_ocr  # noqa: E402
import moc  # noqa: E402
import practice  # noqa: E402
import proposal_merge  # noqa: E402
import protected_route  # noqa: E402
import textbook_index  # noqa: E402
import vault  # noqa: E402
import zai_client  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
TRANSCRIPTS = os.path.join(BASE, "transcripts")
DONE = os.path.join(BASE, "done.json")
ERRORS = os.path.join(BASE, "errors.log")

COV_ACCEPT = glm_ocr.COV_ACCEPT

# Degenerate-transcript thresholds: a real lecture/textbook page carries
# hundreds of chars; the length guard only applies when a page has no
# usable text-layer reference for coverage (title/divider pages).
_MIN_PAGE_CHARS = 200
_OCR_DPI = 200  # must match glm_ocr.ocr_pdf_page's default (cache identity)


_KEY_RE = re.compile(r"key=[^&\s\"']+")


def _redact(msg: str) -> str:
    """Gemini auth rides in the URL (?key=...); requests exceptions embed
    the URL, so any str(e) that reaches a log line could carry a live
    credential. Redact at the single logging chokepoint."""
    return _KEY_RE.sub("key=REDACTED", msg)


def _log_err(msg: str) -> None:
    msg = _redact(msg)
    try:
        with open(ERRORS, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat()} {msg}\n")
    except OSError:
        pass
    print(f"  ERROR: {msg}")


BLANK_SPREAD = 16  # max-min luminance at 40dpi; ink pages far exceed this


def _pixel_blank(page) -> bool:
    """True when the rendered page is near-uniform (no ink). Deterministic
    and cheap: any real content -- even faint scans -- puts strokes far
    darker than paper somewhere on the page, so a tight spread threshold
    cannot false-positive on content. Lets blank slides auto-resolve
    instead of burning dual-model calls and landing in human review."""
    import pymupdf
    try:
        pix = page.get_pixmap(dpi=40, colorspace=pymupdf.csGRAY)
    except (TypeError, ValueError, AttributeError):
        return False  # exotic page/fake: fail open, run the OCR ladder
    lo, hi = 255, 0
    for b in pix.samples:
        if b < lo:
            lo = b
        elif b > hi:
            hi = b
        if hi - lo > BLANK_SPREAD:
            return False
    return hi - lo <= BLANK_SPREAD


def _r3_vision(png: bytes) -> str:
    """R3 escalation vision call. Provider is a one-line toggle in
    providers.py (ROLES["r3"]); default z.ai glm-5.3-flash -- Gemini is
    reserved for creation and the rare arbitration seat. No fallback:
    an unreachable escalation provider leaves the page's honest flag."""
    import providers
    return providers.vision("r3", ground_ocr._VISION_PROMPT, png)


_ARBITRATION_CAP_MIN = 15  # z.ai escalations per document (floored)
_arbitration_cap = _ARBITRATION_CAP_MIN
_arbitrations_used = 0


def _arbitrate_disagreement(png: "bytes | None", a: str, b: str) -> str:
    """Third opinion from a different model family (Gemini) when local and
    flash disagree below threshold -- the ONE place Gemini touches the OCR
    stack, chosen so the arbiter shares no weights with either GLM
    transcriber. Returns "" when unavailable (no key, quota, cap, or no
    image to re-send); the page then keeps its honest review flag."""
    global _arbitrations_used
    import providers
    if png is None or _arbitrations_used >= _arbitration_cap:
        return ""
    prompt = providers.ARBITRATION_PROMPT.format(a=a, b=b)
    try:
        out = providers.arbitrate(prompt, png)
    except Exception as e:
        _log_err(f"{_redact(str(e))[:120]}")
        return ""
    _arbitrations_used += 1
    return out.strip()


def _page_transcript(doc, page_idx: int) -> dict:
    """OCR one page into an assessment record.

    R1: local glm-ocr (split-on-failure built in, coverage vs text layer)
    -> R3: flash full page when local is empty, degraded/unresolved, or
    measurably low coverage -> keep the better-verified result.

    coverage=None means completeness is UNVERIFIED (sparse/no text layer):
    length is never recorded as coverage, and length alone never selects a
    winner or certifies completeness. Returns:
      {text, source, coverage, unverified, reasons, raw}
    reasons entries prefixed 'repair:' are provenance; others are review
    conditions that must survive caching and reach the review list."""
    key = f"{os.path.basename(doc.name)}:{page_idx}"
    page = doc[page_idx]
    text_layer = page.get_text()

    if _pixel_blank(page):
        # Nothing to OCR: skip the ladder entirely. unverified stays False
        # -- a pixel-verified blank page is complete by definition.
        return {"text": "", "source": "pixel", "coverage": None,
                "unverified": False,
                "reasons": ["repair: blank page (pixel-verified)"],
                "raw": None}

    local = glm_ocr.ocr_pdf_page(page, dpi=_OCR_DPI, text_layer=text_layer)
    reasons = list(local.reasons)
    cov_l = local.coverage
    usable_l = bool(local.text.strip())

    # Title-page rule: lecture decks open with divider pages ("L5", a date,
    # a course name). Tiny content + no math/table markers means there is
    # nothing completeness heuristics could catch -- the unverified/short/
    # disagreement flags all invert into guaranteed false positives here.
    # Verified by inspection; skip the ladder entirely.
    combined = text_layer + "\n" + local.text
    title_words = re.findall(r"[A-Za-z]{2,}", combined)
    if len(title_words) < 10 and not re.search(r"[$\\^_{}=|]", combined):
        return {"text": local.text or text_layer, "source": "local",
                "coverage": None, "unverified": False,
                "reasons": ["repair: title page -- verified by inspection "
                            "(tiny content, no math/table markers)"],
                "raw": local.raw}

    # Image-only rule: a slide dominated by a photograph/diagram with a
    # short caption has nothing left to transcribe -- the caption IS the
    # text. "Completeness unverified" is meaningless for photo content
    # (OCR cannot read a photograph, and is not supposed to). Distinguished
    # from scanned-text pages, which are also image-dominant but produce
    # LONG transcripts (glm-ocr reads the whole scan) -- those keep the
    # full ladder. Photo slide = image-dominant AND short transcript.
    try:
        infos = page.get_image_info()
        img_area = sum(max(0.0, (i["bbox"][2] - i["bbox"][0]))
                       * max(0.0, (i["bbox"][3] - i["bbox"][1]))
                       for i in infos)
        page_area = abs(page.rect) or 1.0
    except Exception:
        img_area, page_area = 0.0, 1.0
    img_words = len(re.findall(r"[A-Za-z0-9]{2,}", combined))
    if (img_area / page_area >= 0.5 and img_words < 30
            and not re.search(r"[$\\^_{}=|]", combined)):
        return {"text": local.text or text_layer, "source": "local",
                "coverage": None, "unverified": False,
                "reasons": ["repair: image-only page -- caption transcribed; "
                            "photo/diagram content is not OCR-verifiable by "
                            "design"],
                "raw": local.raw}

    need_flash = (
        not usable_l
        or cov_l is None  # unverified (no text layer): escalate so
                          # dual-model agreement can verify completeness
        or any(not r.startswith("repair:") for r in reasons)
        or (cov_l is not None and cov_l < COV_ACCEPT)
    )
    best, cov, src, unverified = local.text, cov_l, "local", cov_l is None
    if need_flash:
        png = None
        try:
            png = page.get_pixmap(dpi=250).tobytes("png")
            out = _r3_vision(png)
        except Exception as e:
            _log_err(f"{key} R3 flash failed: {str(e)[:150]}")
            out = ""
        usable_f = bool(out.strip())
        cov_f = glm_ocr.coverage_recall(out, text_layer) if usable_f else None
        take_flash = usable_f and (
            not usable_l
            or (cov_f is not None and (cov_l is None or cov_f > cov_l))
            or (cov_f is None and cov_l is not None and cov_l < COV_ACCEPT)
        )
        if take_flash:
            best, cov, src, unverified = out, cov_f, "flash", cov_f is None
            if local.raw:
                reasons.append("repair: raw local attempt retained below")
            # A local 'review: low coverage' flag describes the LOCAL
            # attempt. Once flash is kept and verified against the text
            # layer it is stale provenance, not a review condition on the
            # transcript actually being kept -- demote it or every
            # flash-recovered page lands in the review list forever.
            if cov is not None and cov >= COV_ACCEPT:
                reasons = [
                    "repair: local attempt " + r.split(": ", 1)[1]
                    + " (superseded by flash)"
                    if r.startswith("review: low coverage") else r
                    for r in reasons
                ]
        if usable_f and cov_l is None and cov_f is None and best.strip():
            # No text layer on either side: fall back to dual-model
            # agreement. Two independent transcriptions of the same image
            # overlapping near-fully is completeness evidence that needs no
            # reference; uncorrelated failures (loops, truncation,
            # summary drift) show up as disagreement. Bidirectional min,
            # same multiset machinery as coverage_recall.
            # coverage_recall returns None for slide-sized references
            # (<40 tokens) -- fall back to set overlap there so short
            # image-only pages aren't auto-flagged as 0% disagreement.
            c_ab = glm_ocr.coverage_recall(local.text, out)
            c_ba = glm_ocr.coverage_recall(out, local.text)
            local_tok = len(re.findall(r"[a-z]{2,}", local.text.lower()))
            out_tok = len(re.findall(r"[a-z]{2,}", out.lower()))
            if c_ab is not None and c_ba is not None:
                agree = min(c_ab, c_ba)
            elif local_tok < 40 and out_tok < 40:
                # Both short (slides): count-based recall is noise, set
                # overlap is the meaningful signal.
                agree = glm_ocr.token_overlap(local.text, out)
            else:
                # Dense-vs-short: the short side is a summary. Set overlap
                # would false-certify it -- summaries share most of their
                # few word types. Not certifiable; escalate below.
                # Unless BOTH sides are tiny: 0% disagreement between two
                # ~empty transcripts is degenerate scoring, not dispute.
                if max(local_tok, out_tok) < 15:
                    agree = glm_ocr.token_overlap(local.text, out)
                else:
                    agree = 0.0
            if agree >= COV_ACCEPT:
                unverified = False
                # Demote the inherited local 'review: completeness
                # unverified' -- agreement >= COV_ACCEPT just certified
                # completeness, so leaving it flagged would put every
                # image-only page in the review list forever.
                reasons = [
                    ("repair: local attempt " + r.split(": ", 1)[1]
                     + " (verified by dual-model agreement)")
                    if r.startswith("review: completeness unverified")
                    # Two independent models agreeing disproves the
                    # loop-cut's suspicion -- degenerate repetition cannot
                    # produce independently-agreeing text.
                    else ("repair: loop suspicion cleared by dual-model agreement"
                          if r.startswith("review: possible generation loop") else r)
                    for r in reasons
                ]
                reasons.append(
                    f"repair: completeness via dual-model agreement "
                    f"{agree:.0%} (no text layer)")
            else:
                # Disagreement below threshold: local is a suspect reading
                # and flash disagrees loudly -- keeping local by default
                # files the damaged transcript. Escalate to a third opinion
                # (z.ai, different model family); its text is adopted and
                # counted as verified. If arbitration is unavailable, the
                # advisory flag remains.
                arb = _arbitrate_disagreement(png, local.text, out)
                if arb and arb.strip():
                    best, src = arb.strip(), "arbitrated"
                    unverified = False
                    reasons = [
                        "repair: local attempt " + r.split(": ", 1)[1]
                        + " (superseded by z.ai arbitration)"
                        if r.startswith("review:") else r
                        for r in reasons
                    ]
                    reasons.append(
                        f"repair: completeness via z.ai arbitration "
                        f"(models disagreed {agree:.0%})")
                else:
                    reasons.append(
                        f"review: models disagree {agree:.0%} (no text layer)")
                    _log_err(f"{key}: models disagree {agree:.0%} -- flagged")

    if cov is None:
        unverified = unverified and not any(
            r.startswith("repair: completeness via dual-model")
            for r in reasons)
    if cov is not None and cov < COV_ACCEPT:
        reasons.append(f"review: low coverage {cov:.0%} ({src})")
        _log_err(f"{key}: low coverage {cov:.0%} ({src}) -- flagged for review")
    if not best.strip():
        reasons.append("review: EMPTY transcript")
        _log_err(f"{key}: empty transcript ({src}) -- flagged for review")
    return {"text": best, "source": src, "coverage": cov,
            "unverified": unverified, "reasons": reasons, "raw": local.raw}


def _assessment_flags(a: dict, page_no: int) -> "list[str]":
    """Review flags for one page assessment. Below-threshold pages enter
    the review list regardless of length; unverified pages are labelled as
    such, never presented as verified."""
    flags = []
    cov = a.get("coverage")
    txt = a.get("text", "")
    # Dual-model agreement certified completeness for this page -- its
    # None coverage and short length are verified facts, not gaps. Same
    # for title pages (verified by inspection).
    certified = any(r.startswith("repair: completeness via dual-model")
                    or r.startswith("repair: completeness via z.ai arbitration")
                    or r.startswith("repair: title page")
                    or r.startswith("repair: image-only page")
                    or r.startswith("repair: blank page")
                    for r in a.get("reasons", []))
    if not txt.strip():
        # A pixel-verified blank slide legitimately has an empty transcript.
        if not certified:
            flags.append(f"page {page_no}: EMPTY transcript")
    else:
        if cov is not None and cov < COV_ACCEPT:
            flags.append(f"page {page_no}: low coverage {cov:.0%} "
                         f"({a.get('source')}), verify against source")
        if cov is None and not certified:
            flags.append(f"page {page_no}: completeness unverified (no usable "
                         "text-layer reference)")
        if len(txt.strip()) < _MIN_PAGE_CHARS and not certified:
            flags.append(f"page {page_no}: short transcript, verify against source")
    for r in a.get("reasons", []):
        if r.startswith("review:"):
            flags.append(f"page {page_no}: {r.split(': ', 1)[-1]}")
    return flags


def _cache_v2(doc, pdf_path: str) -> dict:
    """Cache envelope carrying enough identity to detect stale results."""
    try:
        st = os.stat(pdf_path)
        size, mtime = st.st_size, int(st.st_mtime)
    except OSError as e:
        raise RuntimeError(f"cannot stat source for cache identity: {e}") from e
    return {
        "version": 2,
        "page_count": doc.page_count,
        "model": glm_ocr.MODEL,
        "dpi": _OCR_DPI,
        "source": {"name": os.path.basename(pdf_path),
                   "size": size, "mtime": mtime},
        "assessments": [],
    }


def _cache_current(cache: dict, doc, pdf_path: str) -> bool:
    """A cache is current only if version/identity match AND it covers the
    whole document."""
    if not isinstance(cache, dict) or cache.get("version") != 2:
        return False
    try:
        st = os.stat(pdf_path)
    except OSError:
        return False
    ident = cache.get("source", {})
    return (cache.get("page_count") == doc.page_count
            and ident.get("size") == st.st_size
            and ident.get("name") == os.path.basename(pdf_path)
            and cache.get("model") == glm_ocr.MODEL)


def _save_cache(cache_path: str, cache: dict) -> None:
    """Atomic checkpoint: write temp then rename, so a crash never leaves a
    truncated cache that would masquerade as complete."""
    tmp = cache_path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, cache_path)
    except OSError as e:
        _log_err(f"checkpoint write failed ({e}); continuing in memory")


def _full_transcript(pdf_path: str) -> "tuple[list[str], list[str]] | None":
    """Returns (per-page transcripts, review flags) or None if the document
    is unrecoverable. Assessments are cached (v2): text plus coverage,
    reasons and provenance, so review flags survive resume. Legacy v1
    caches (plain string lists) are preserved as unverified entries."""
    import pymupdf

    global _arbitrations_used, _arbitration_cap
    _arbitrations_used = 0  # cap is per document

    name = os.path.basename(pdf_path)
    cache_path = os.path.join(TRANSCRIPTS, name + ".pages.json")
    doc = None
    try:
        doc = pymupdf.open(pdf_path)
        _arbitration_cap = max(doc.page_count, _ARBITRATION_CAP_MIN)
    except Exception as e:
        _log_err(f"{name}: cannot open source: {e}")
        return None

    cache = None
    try:
        os.makedirs(TRANSCRIPTS, exist_ok=True)
        if os.path.exists(cache_path):
            with open(cache_path, encoding="utf-8") as f:
                cache = json.load(f)
    except (OSError, ValueError) as e:
        _log_err(f"{name}: transcript cache unreadable ({e}), retranscribing")
        cache = None

    assessments: list[dict] = []
    if isinstance(cache, dict) and cache.get("version") == 2 \
            and _cache_current(cache, doc, pdf_path):
        assessments = cache.get("assessments", [])
        if len(assessments) > doc.page_count:
            _log_err(f"{name}: cache has more pages ({len(assessments)}) "
                     f"than source ({doc.page_count}) -- retranscribing")
            assessments = []
    elif isinstance(cache, list):
        # legacy v1: text-only strings, no coverage/reasons recorded. Keep
        # the data recoverably but never label it verified under v2 policy.
        _log_err(f"{name}: legacy cache migrated to v2, marked unverified")
        assessments = [{"text": t, "source": "legacy-cache",
                        "coverage": None, "unverified": True,
                        "reasons": ["review: legacy cache, completeness unverified"],
                        "raw": None} for t in cache]
        if len(assessments) > doc.page_count:
            assessments = assessments[:doc.page_count]
        # persist the migration: nothing below may rewrite the file when all
        # pages came from the legacy list, and a v2 cache on disk is what
        # makes this one-time (reruns must not re-migrate)
        cache = _cache_v2(doc, pdf_path)
        cache["assessments"] = assessments
        _save_cache(cache_path, cache)

    try:
        for i in range(len(assessments), doc.page_count):
            a = _page_transcript(doc, i)
            assessments.append(a)
            print(f"    page {i + 1}/{doc.page_count}: {len(a['text'])} chars "
                  f"({a['source']}, cov={a['coverage']})")
            # checkpoint incrementally -- each page costs a model call
            cache = _cache_v2(doc, pdf_path)
            cache["assessments"] = assessments
            _save_cache(cache_path, cache)
    except Exception as e:
        _log_err(f"{name}: transcription aborted: {type(e).__name__}: {str(e)[:200]}")
        return None

    review = []
    for i, a in enumerate(assessments, 1):
        review.extend(_assessment_flags(a, i))
    pages = [a["text"] for a in assessments]
    return pages, review


def _load_done() -> dict:
    """Completion ledger.  A MISSING done.json is a fresh start; one that
    exists but cannot be read or parsed FAILS LOUDLY: silently treating it
    as empty would make _mark_done overwrite the whole completion state
    with a single entry and re-process every completed document.  The
    corrupt file is never repaired/renamed/deleted in code -- the operator
    decides (evidence preserved)."""
    if not os.path.exists(DONE):
        return {}
    try:
        with open(DONE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise RuntimeError(
            f"done.json is present but unreadable/unparseable ({DONE}): {e}; "
            "refusing to treat completed documents as not-done") from e


def _mark_done(name: str, info: dict) -> None:
    done = _load_done()
    done[name] = info
    # Atomic + durable write (same discipline as vault_staging/
    # vault_journal): fresh temp file in the same directory, fsync, atomic
    # rename over DONE, then fsync the directory.  A crash mid-write can
    # no longer leave a truncated ledger; on a write failure the previous
    # COMPLETE state survives untouched and the document stays retryable
    # (log-and-continue, as accepted for the write-before-commit window).
    done_dir = os.path.dirname(DONE) or "."
    tmp_fd, tmp_path = tempfile.mkstemp(
        dir=done_dir, prefix=os.path.basename(DONE) + ".")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(done, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, DONE)
        dir_fd = os.open(done_dir, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as e:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        _log_err(f"cannot update done.json: {e}")


def _doc_order() -> "list[tuple[str, str]]":
    """All archived PDFs except indexed sources, as (path, sort_key).
    sort_key = oldest 'created' among existing notes citing this source
    (frontmatter), else file mtime."""
    import re

    import yaml

    sources = set()
    manifest_path = os.path.join(config.VAULT, ".textbook_manifest.json")
    try:
        with open(manifest_path, encoding="utf-8") as f:
            sources = set(json.load(f).keys())
    except (OSError, ValueError):
        sources = set()

    created = {}  # source name -> oldest created date seen in notes
    for sub in ("01-Notes", "04-Practice"):
        d = os.path.join(config.VAULT, sub)
        if not os.path.isdir(d):
            continue
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for fn in names:
            if not fn.endswith(".md"):
                continue
            p = os.path.join(d, fn)
            try:
                with open(p, encoding="utf-8") as f:
                    head = f.read(4000)
            except OSError:
                continue
            m = re.match(r"^---\n(.*?)\n---", head, re.S)
            if not m:
                continue
            try:
                fm = yaml.safe_load(m.group(1)) or {}
            except yaml.YAMLError as e:
                print(f"  WARN: bad frontmatter in {p}: {e}")
                continue
            c = str(fm.get("created", ""))
            if not c:
                continue
            # shared source reader: exact labels only -- ambiguous legacy
            # scalars are REPORTED, never split into phantom fragments
            try:
                labels = vault.read_source_labels(fm.get("source"), path=p)
            except vault.MetadataError as e:
                _log_err(f"ambiguous/unsupported source, skipped in "
                         f"created-date map: {e}")
                continue
            for part in labels:
                if part not in created or c < created[part]:
                    created[part] = c

    # Recovered true created-dates (from pre-wipe vault frontmatter, commit
    # c502d8a). Notes are gone after a wipe, but their frontmatter dates are
    # the real lecture chronology -- file mtime is only a weak proxy.
    recovered_path = os.path.join(os.path.dirname(__file__), "doc_created.json")
    try:
        with open(recovered_path, encoding="utf-8") as f:
            recovered = json.load(f)
    except (OSError, ValueError):
        recovered = {}

    def _course(fn: str) -> str:
        """Course group token, or the filename itself when none matches."""
        m = re.match(r"^([A-Z]{2,4})[\s_.]", fn)
        if m:
            return m.group(1)
        m = re.search(r"_(CN|CMM|BDA|EML|EVS|TCOM)\b", fn)
        if m:
            return m.group(1)
        return fn

    def _lecture_num(fn: str) -> int:
        m = re.search(r"Lectures?(\d+)", fn, re.I) or re.search(r"L(\d+)", fn)
        try:
            return int(m.group(1)) if m else 10_000
        except ValueError:
            return 10_000

    docs = []
    try:
        names = sorted(os.listdir(config.RESOURCES))
    except OSError as e:
        _log_err(f"cannot list {config.RESOURCES}: {e}")
        return docs
    for fn in names:
        if not fn.lower().endswith(".pdf") or fn in sources:
            continue
        p = os.path.join(config.RESOURCES, fn)
        # recovered (pre-wipe frontmatter) beats current-note dates: after
        # a reset every note is created 'today', which would flatten the
        # true chronology. Notes' own dates only fill gaps.
        date = recovered.get(fn) or created.get(fn) or datetime.datetime.fromtimestamp(
            os.path.getmtime(p)).isoformat()
        docs.append((p, fn, date))

    # Chronology first, then lecture-number sanity within each course:
    # frontmatter dates are noisy (EML_Lecture1 was created after L2-3;
    # CMM L2/L5 carry old mtimes while L3/L4 carry new ones), so inside a
    # course group anchor on the group's earliest date and order numbered
    # lectures by number; unnumbered docs (assignments, tutorials, quizzes)
    # trail the lectures of their course. Uncoursed files stay purely
    # chronological so global date flow is preserved.
    group_date: dict[str, str] = {}
    for _, fn, date in docs:
        g = _course(fn)
        if g != fn and (g not in group_date or date < group_date[g]):
            group_date[g] = date
    def _sort_key(t: "tuple[str, str, str]") -> "tuple[str, int, str, str]":
        _, fn, date = t
        anchor = group_date.get(_course(fn)) or date
        return (min(anchor, date), _lecture_num(fn), date, fn)
    docs.sort(key=_sort_key)
    return [(p, date) for p, _, date in docs]


def _process_doc(pdf_path: str) -> None:
    name = os.path.basename(pdf_path)
    print(f"[{name}] transcribing...")
    res = _full_transcript(pdf_path)
    if res is None:
        _log_err(f"{name}: unrecoverable transcript, SKIPPED")
        return
    pages, review = res
    transcript = "\n\n".join(
        f"--- page {i} ---\n{t}" for i, t in enumerate(pages, 1) if t.strip()
    )
    if len(transcript.strip()) < _MIN_PAGE_CHARS:
        _log_err(f"{name}: transcript effectively empty, SKIPPED")
        return

    doc_type = classify.classify_document(transcript, filename=name)
    print(f"[{name}] classified as: {doc_type} ({len(review)} review flags)")
    today = datetime.date.today().isoformat()
    touched = []

    if doc_type == "practice":
        # practice.py's annotation is Sequence[int | str] on disk; pyright
        # serves a stale cross-file index here.
        path = practice.file_practice(transcript, name, review)  # type: ignore[arg-type]
        print(f"  practice -> {os.path.relpath(path, config.VAULT)}")
        touched.append(path)
        commit_msg = f"Backfill {name} as practice material"
    else:
        written = filing.file_transcript(transcript, name, review)
        touched += written
        print(f"  filed {len(written)} note(s)")

        note_bodies = []
        for p in written:
            try:
                with open(p, encoding="utf-8") as f:
                    note_bodies.append(f.read())
            except OSError as e:
                _log_err(f"cannot re-read note {p}: {e}")
        missing = coverage.check_coverage(transcript, note_bodies)
        recovered = []
        if missing:
            print(f"  coverage: {len(missing)} page(s) uncovered, recovering...")
            recovered_flags = []
            try:
                with open(os.path.join(TRANSCRIPTS, name + ".pages.json"),
                          encoding="utf-8") as f:
                    assessments = json.load(f).get("assessments", [])
            except (OSError, ValueError):
                assessments = []
            for m_ in missing:
                p_ = m_.get("page")
                if isinstance(p_, int) and 0 < p_ <= len(assessments):
                    recovered_flags.extend(
                        _assessment_flags(assessments[p_ - 1], p_))
            recovered = filing.file_transcript(
                coverage.missing_text(pages, missing),
                f"{name} (coverage recovery)", recovered_flags
            )
            touched += recovered
            print(f"  recovered {len(recovered)} note(s)")
            # Recovered notes are notes of THIS lecture: they belong in the
            # map and in the cards, not only in the commit.  (The coverage
            # check itself still uses the initially filed bodies.)
            for p in recovered:
                try:
                    with open(p, encoding="utf-8") as f:
                        note_bodies.append(f.read())
                except OSError as e:
                    _log_err(f"cannot re-read recovered note {p}: {e}")

            # Validate that recovery actually closed the gaps BEFORE the
            # MOC/card/commit/done tail: committing a still-incomplete
            # document would mark it done and make retries skip it while
            # pages remain unrecovered.  Same guarded check_coverage path;
            # this second call runs only after a recovery attempt.
            still_missing = coverage.check_coverage(transcript, note_bodies)
            if still_missing:
                _log_err(f"{name}: coverage recovery left {len(still_missing)} "
                         f"page(s) uncovered; not committing")
                raise RuntimeError(
                    f"{name}: {len(still_missing)} page(s) still uncovered "
                    "after coverage recovery")

        course = vault.note_course(written[0]) if written else ""
        note_titles = [os.path.splitext(os.path.basename(p))[0]
                       for p in written + recovered]
        moc_path = moc.build_lecture_moc(name, course, note_titles, today)
        if moc_path:
            touched.append(moc_path)
            cm = moc.build_course_moc(course, today)
            if cm:
                touched.append(cm)

        cards = flashcards.generate_flashcards(note_bodies)
        card_path = flashcards.append_flashcards(course, cards)
        if card_path:
            print(f"  +{len(cards)} flashcard(s)")
            touched.append(card_path)

        commit_msg = f"Backfill {name}: {len(written)} note(s)"

        # Embedded exercise recovery: question sections inside a lecture
        # (Tutorial Questions, Think About It, problem sets) are not
        # concepts, so atomized filing drops them. Extract them verbatim
        # and file through the practice path, which links each question to
        # the concept notes that teach it -- exercises live in the
        # course's 04-Practice section instead of vanishing.
        try:
            frag = exercises.extract_embedded_exercises(transcript)
        except Exception as e:
            # An extraction failure must NOT complete the document:
            # committing and _mark_done here would make every retry skip
            # it while its embedded questions were never recovered.
            # Preserve the diagnostic and propagate so _run's existing
            # failure path handles it; the document stays uncommitted and
            # retryable.  Earlier note/MoC/card writes may already exist
            # on disk (the same write-before-commit interruption window
            # as any crash); this change only prevents the false
            # commit/completion.
            _log_err(f"{name}: embedded-exercise extraction failed: {str(e)[:150]}")
            raise
        if frag:
            ppath = practice.file_practice(frag, f"{name} (embedded exercises)", [])
            print(f"  exercises -> {os.path.relpath(ppath, config.VAULT)}")
            touched.append(ppath)
            commit_msg += " + embedded exercises"

    vault.git_commit(commit_msg, paths=touched)
    print(f"[{name}] committed.")
    _mark_done(name, {"type": doc_type, "notes": len(touched), "date": today})


def _reindex_sources() -> None:
    manifest_path = os.path.join(config.VAULT, ".textbook_manifest.json")
    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, ValueError) as e:
        _log_err(f"no/unreadable textbook manifest ({e}); skipping source indexing")
        return
    print(f"re-indexing {len(manifest)} source(s) (local extraction only)...")
    for name, info in manifest.items():
        path = os.path.join(config.RESOURCES, name)
        if not os.path.exists(path):
            _log_err(f"source missing from archive: {name}")
            continue
        textbook_index.index_textbook(path, info["course"])
        print(f"  {name} ({info['pages']} pages) -> {info['course']}")


def wipe() -> None:
    """DISABLED (Phase 0, op-9950): destructive wipe is no longer an
    approved migration strategy. This guard is unconditional and shared:
    both direct wipe() calls and `main() --wipe` land here and fail loudly
    BEFORE any Git query, file deletion or model warmup. Pending a
    protected staging/rollback design, nothing is deleted. The historical
    git-based deletion logic below is retained unreachable for reference
    only and MUST NOT be re-enabled without an explicit Phase 0 decision.
    """
    raise RuntimeError(
        "destructive wipe is DISABLED (Phase 0): not an approved migration "
        "strategy; a protected staging/rollback path is pending. No files "
        "were touched. Historical logic retained unreachable behind this "
        "guard.")

    # ---------------- historical disabled logic (unreachable) ----------------
    """Delete the generated layers -- TRACKED FILES ONLY, via git. The
    pre-wipe state is recorded by a git commit before this runs, so this
    is one-command reversible. rmtree is forbidden here: the vault can
    contain untracked user files (observed live: EML_Assignment1_Prototype
    .tex/pdf, a roll-number-named submission) that git could never bring
    back after an rmtree."""
    import subprocess

    for sub in ("01-Notes", "04-Practice", "05-MOCs", "06-Flashcards"):
        d = os.path.join(config.VAULT, sub)
        if not os.path.isdir(d):
            continue
        res = subprocess.run(
            ["git", "-C", config.VAULT, "ls-files", "--", sub],
            capture_output=True, text=True, timeout=120)
        if res.returncode != 0:
            _log_err(f"git ls-files failed for {sub}: {res.stderr[:200]}")
            continue
        tracked = [ln for ln in res.stdout.splitlines() if ln.strip()]
        for rel in tracked:
            p = os.path.join(config.VAULT, rel)
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError as e:
                _log_err(f"cannot remove {rel}: {e}")
        # remove dirs git left behind only if genuinely empty (no strays)
        try:
            if not any(os.scandir(d)):
                os.rmdir(d)
                print(f"wiped {sub}/")
            else:
                leftovers = [e.name for e in os.scandir(d)]
                print(f"kept {sub}/ (untracked files remain: {', '.join(leftovers[:5])}"
                      f"{'...' if len(leftovers) > 5 else ''})")
        except OSError as e:
            _log_err(f"cannot inspect {sub}: {e}")
    # stale caches that describe the old notes
    for f in (".embeddings.db",):
        p = os.path.join(config.VAULT, f)
        try:
            if os.path.exists(p):
                os.remove(p)
                print(f"removed {f}")
        except OSError as e:
            _log_err(f"cannot remove {f}: {e}")


def main() -> None:
    if "--wipe" in sys.argv:
        wipe()
        return
    if "--legacy-live" not in sys.argv:
        raise SystemExit(
            "Rollout gate 2 passed (docs/WHOLE_COURSE_PASS.json): the V2 staged "
            "route is the default and the legacy direct-write live ladder has "
            "left the default path. To opt back in, re-run with '--legacy-live "
            "--protected-stage <abs-stage-root>' (staged, protected) or "
            "'--legacy-live' alone (old direct-write route).")
    smoke = "--smoke" in sys.argv
    protected_stage = _protected_stage_root(sys.argv)

    glm_ocr.warmup()  # pay the model load once, not on the first page
    try:
        _run(smoke, protected_stage)
    finally:
        glm_ocr.unload()


def _protected_stage_root(argv) -> "str | None":
    """Stage root for the protected route (no longer the default path).

    Since rollout gate 2 the legacy direct-write live route requires an
    explicit ``--legacy-live`` opt-in (docs/ROLLOUT_GATE_2_DECISION.json).
    ``--protected-stage <dir>`` / ``--legacy-live <dir>`` require an
    ABSOLUTE, already initialized outside-vault stage root; the route never
    auto-initializes one (that would adopt unknown artifacts).
    """
    if "--protected-stage" in argv:
        index = argv.index("--protected-stage")
    elif "--legacy-live" in argv:
        index = argv.index("--legacy-live")
    else:
        return None
    if index + 1 >= len(argv):
        raise SystemExit("--protected-stage requires an absolute stage root path")
    root = argv[index + 1]
    if not os.path.isabs(root):
        raise SystemExit("--protected-stage requires an absolute stage root path")
    return root


def _proposal_namespace(name: str) -> str:
    """A stable, valid proposal namespace derived from the source filename."""
    slug = re.sub(r"[^A-Za-z0-9._-]", "-", name)[:64].strip("-.")
    return "doc-" + (slug or "source")


def _opening_projection(candidates) -> "dict[str, str]":
    """Opening lines projected from the PREPARED bodies (no live note read).

    The accepted legacy helper reads the written note; the protected route
    has not written anything yet, so the equivalent line is derived from the
    prepared body itself.
    """
    lines: "dict[str, str]" = {}
    for record in candidates:
        body = record.get("body") or ""
        picked = [line.strip() for line in body.splitlines()
                  if line.strip() and not line.strip().startswith("#")]
        lines[record["title"]] = picked[0][:150] if picked else ""
    return lines


def _process_doc_protected(pdf_path: str, stage_root: str) -> dict:
    """Stage ONE document as protected proposals; write NOTHING to the vault.

    Same transcription, classification and preparation as the legacy route,
    but every produced document becomes a staged proposal and the run
    manifest records the read-only ownership facts.  No live note/practice/
    MOC write, no Git commit, no flashcards, no ``done.json`` mark and no
    source re-index happen on this path.

    The course MOC is deliberately NOT staged here: its aggregate needs the
    complete lecture catalogue of the course, which only exists at
    promotion time.
    """
    name = os.path.basename(pdf_path)
    res = _full_transcript(pdf_path)
    if res is None:
        _log_err(f"{name}: unrecoverable transcript, SKIPPED")
        return {}
    pages, review = res
    transcript = "\n\n".join(
        f"--- page {i} ---\n{t}" for i, t in enumerate(pages, 1) if t.strip()
    )
    if len(transcript.strip()) < _MIN_PAGE_CHARS:
        _log_err(f"{name}: transcript effectively empty, SKIPPED")
        return {}

    doc_type = classify.classify_document(transcript, filename=name)
    today = datetime.date.today().isoformat()
    namespace = _proposal_namespace(name)

    if doc_type == "practice":
        candidate = practice.prepare_candidate(transcript, name, review)
        manifest = protected_route.stage_document(
            source_name=name, stage_root=stage_root,
            proposal_namespace=namespace, practice_candidate=candidate,
            vault_root=config.VAULT)
    else:
        candidates = filing.prepare_candidates(transcript, name, review)
        titles = [candidate["title"] for candidate in candidates]
        course = candidates[0]["course"] if candidates else ""
        lecture_candidate = None
        if len(titles) >= 2:
            lecture_candidate = moc.prepare_lecture_candidate(
                name, course, titles, today,
                opening_lines=_opening_projection(candidates))
        # Embedded exercise recovery mirrors the live route: question
        # sections inside a lecture (Tutorial Questions, Think About It,
        # problem sets) are staged as a practice proposal in the SAME
        # manifest, or a promoted course would silently lose them.  An
        # extraction failure stays loud and retryable: log the diagnostic
        # and re-raise so _run's per-document handler records the failure
        # and NOTHING is staged for this document; the protected path
        # never marks done, so a retry reaches it again.
        exercise_candidate = None
        try:
            frag = exercises.extract_embedded_exercises(transcript)
        except Exception as e:
            _log_err(f"{name}: embedded-exercise extraction failed: {str(e)[:150]}")
            raise
        if frag:
            exercise_candidate = practice.prepare_candidate(
                frag, f"{name} (embedded exercises)", [])
        manifest = protected_route.stage_document(
            source_name=name, stage_root=stage_root,
            proposal_namespace=namespace, notes=candidates,
            lecture_moc_candidate=lecture_candidate,
            practice_candidate=exercise_candidate, vault_root=config.VAULT)

    proposals = manifest.get("proposals", [])
    print(f"  staged {len(proposals)} proposal(s) for {name} "
          f"(no live write)")
    for proposal in proposals:
        print(f"    {proposal['relative_path']} [{proposal['ownership']}]")
    return manifest


_FRONT_SOURCE_KEY_RE = re.compile(r"^source:\s*$")
_FRONT_SOURCE_ITEM_RE = re.compile(r"^\s*-\s+(.+?)\s*$")


def _frontmatter_sources(text: str) -> "list[str]":
    """Parse the `source:` list items from a markdown frontmatter block."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return []
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return []
    sources: list[str] = []
    in_source = False
    for line in lines[1:end]:
        if _FRONT_SOURCE_KEY_RE.match(line):
            in_source = True
            continue
        if in_source:
            item = _FRONT_SOURCE_ITEM_RE.match(line)
            if item:
                sources.append(item.group(1))
            else:
                in_source = False
    return sources


def _source_doc_from_set(set_name: str) -> str:
    """Source label from a staged set name: doc-<name>-<seq> -> <name>."""
    if set_name.startswith("doc-"):
        rest = set_name[4:]
        head, sep, tail = rest.rpartition("-")
        if sep and tail.isdigit():
            return head
        return rest
    return set_name


def _read_set_file(set_dir: str, set_name: str, fname: str) -> bytes:
    """Read one artifact of a staged proposal set; fail loud when missing."""
    path = os.path.join(set_dir, fname)
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as exc:
        raise RuntimeError(
            f"staged set {set_name} has unreadable {fname}: {exc}") from exc


def merge_stage_conflicts(stage_root: str, merge_fn=None) -> dict:
    """Replace competing staged proposal sets with one merged set (offline).

    Scans <stage_root>/proposals/*/manifest.json and groups sets by
    manifest.relative_path. Groups of exactly 1 are untouched. Groups of
    >=2 are merged via proposal_merge.merge_competing against their shared
    base.md (all sets must agree on manifest.base.sha256, else RuntimeError
    -- no guessing) and REPLACED: a new set
    merged-<sanitized stem>-<short hash of sorted ids>/ is written first
    (base.md copied, proposal.md = merged text, intent.json = first intent
    with the merged proposal block plus "merged_from", manifest.json =
    same schema with "supersedes" and "merge_mode"), and only after it is
    fully written are the original set directories removed. A failure
    during the merged write removes the partial merged directory and
    re-raises (originals untouched); a failure while removing an original
    propagates loudly (merged set plus remaining originals are kept -- no
    silent loss; the stage is left for operator inspection).

    merge_fn: optional injectable semantic merge callable for
    proposal_merge (offline default None -> fallback mode; a real model
    call must go through the existing counted clients).

    Returns {"conflicts_found": n, "merged": [{"target", "supersedes",
    "mode"} ...], "stage_root": stage_root}. Deterministic; never writes
    the vault.
    """
    if not isinstance(stage_root, str) or not stage_root:
        raise ValueError("stage_root must be a non-empty string")
    proposals_dir = os.path.join(stage_root, "proposals")
    if not os.path.isdir(proposals_dir):
        raise RuntimeError(f"no proposals directory under {stage_root}")

    try:
        dir_names = sorted(os.listdir(proposals_dir))
    except OSError as exc:
        raise RuntimeError(
            f"cannot list proposals directory {proposals_dir}: {exc}") \
            from exc
    staged_sets: list[dict] = []
    for name in dir_names:
        manifest_path = os.path.join(proposals_dir, name, "manifest.json")
        if not os.path.isfile(manifest_path):
            continue
        try:
            with open(manifest_path, encoding="utf-8") as fh:
                manifest = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"unreadable manifest for staged set {name}: {exc}") from exc
        rel = manifest.get("relative_path")
        if not isinstance(rel, str) or not rel:
            raise RuntimeError(
                f"manifest for staged set {name} has no relative_path")
        staged_sets.append({"name": name, "manifest": manifest})

    groups: dict[str, list[dict]] = {}
    for staged in staged_sets:
        groups.setdefault(staged["manifest"]["relative_path"], []).append(
            staged)

    merged_records: list[dict] = []
    conflicts = 0
    for rel in sorted(groups):
        group = groups[rel]
        if len(group) < 2:
            continue
        conflicts += 1
        merged_records.append(
            _merge_group(proposals_dir, rel, group, merge_fn))
    return {"conflicts_found": conflicts, "merged": merged_records,
            "stage_root": stage_root}


def _merge_group(proposals_dir: str, rel: str, group: "list[dict]",
                 merge_fn) -> dict:
    """Merge one >=2 set group into a single merged staged set."""
    ids = sorted(staged["name"] for staged in group)
    first_manifest = group[0]["manifest"]
    base_sha = first_manifest.get("base", {}).get("sha256")
    if not isinstance(base_sha, str) or not base_sha:
        raise RuntimeError(
            f"staged set {ids[0]} manifest has no base.sha256")

    base_bytes: bytes = b""
    proposal_dicts: list[dict] = []
    intents: list[dict] = []
    for staged in group:
        name = staged["name"]
        manifest = staged["manifest"]
        if manifest.get("base", {}).get("sha256") != base_sha:
            raise RuntimeError(
                f"competing staged sets for {rel!r} disagree on base "
                f"sha256; refusing to guess (sets: {', '.join(ids)})")
        set_dir = os.path.join(proposals_dir, name)
        base_bytes = _read_set_file(set_dir, name, "base.md")
        if hashlib.sha256(base_bytes).hexdigest() != base_sha:
            raise RuntimeError(
                f"staged set {name} base.md does not match its recorded "
                f"base.sha256")
        proposal_text = _read_set_file(
            set_dir, name, "proposal.md").decode("utf-8")
        try:
            with open(os.path.join(set_dir, "intent.json"),
                      encoding="utf-8") as fh:
                intents.append(json.load(fh))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"unreadable intent.json for staged set {name}: {exc}") \
                from exc
        proposal_dicts.append({
            "source_doc": _source_doc_from_set(name),
            "text": proposal_text,
            "frontmatter_sources": _frontmatter_sources(proposal_text),
        })

    for intent in intents[1:]:
        for field in ("schema", "vault_root_id", "stage_root_id",
                      "stage_root", "relative_path", "base"):
            if intent.get(field) != intents[0].get(field):
                raise RuntimeError(
                    f"competing staged sets for {rel!r} disagree on "
                    f"intent field {field}; refusing to guess")

    merged = proposal_merge.merge_competing(
        base_bytes.decode("utf-8"), proposal_dicts, merge_fn)
    merged_bytes = merged["text"].encode("utf-8")
    short = hashlib.sha256("|".join(ids).encode("utf-8")).hexdigest()[:12]
    stem = os.path.splitext(os.path.basename(rel))[0]
    sanitized = re.sub(r"[^A-Za-z0-9._-]", "-", stem)
    merged_id = f"merged-{sanitized}-{short}"

    merged_manifest = dict(first_manifest)
    merged_manifest["proposal_id"] = merged_id
    merged_manifest["proposal"] = {
        "sha256": hashlib.sha256(merged_bytes).hexdigest(),
        "size": len(merged_bytes),
    }
    merged_manifest["supersedes"] = ids
    merged_manifest["merge_mode"] = merged["mode"]

    merged_intent = dict(intents[0])
    merged_intent["proposal_id"] = merged_id
    merged_intent["proposal"] = merged_manifest["proposal"]
    merged_intent["merged_from"] = ids

    merged_dir = os.path.join(proposals_dir, merged_id)
    try:
        os.mkdir(merged_dir)
        for fname, data in (
                ("base.md", base_bytes),
                ("proposal.md", merged_bytes),
                ("intent.json",
                 (json.dumps(merged_intent, indent=1) + "\n").encode("utf-8")),
                ("manifest.json",
                 (json.dumps(merged_manifest, indent=1) + "\n").encode("utf-8"))):
            with open(os.path.join(merged_dir, fname), "wb") as fh:
                fh.write(data)
    except BaseException:
        shutil.rmtree(merged_dir, ignore_errors=True)
        raise
    for name in ids:
        try:
            shutil.rmtree(os.path.join(proposals_dir, name))
        except OSError as exc:
            raise RuntimeError(
                f"failed to remove superseded staged set {name}: {exc}") \
                from exc
    return {"target": merged_id, "supersedes": ids,
            "mode": merged["mode"]}


def _run(smoke: bool, protected_stage: "str | None" = None) -> None:
    if protected_stage:
        marker = os.path.join(protected_stage, ".stage-root-marker.json")
        if not os.path.exists(marker):
            raise SystemExit(
                "protected stage root is not initialized: "
                + protected_stage + " (initialize it explicitly first)")
        # The protected route never touches the live vault, so the source
        # re-index (which rewrites vault state) is skipped on this path.
    else:
        _reindex_sources()
    docs = _doc_order()
    if smoke:
        docs = docs[:1]
        print(f"SMOKE: limiting to {len(docs)} doc")
    print(f"{len(docs)} doc(s) to process, oldest first")
    done = {} if protected_stage else _load_done()
    for i, (path, key) in enumerate(docs, 1):
        name = os.path.basename(path)
        if name in done:
            print(f"[{name}] already done, skipping")
            continue
        print(f"=== {i}/{len(docs)} {name} (order key {key[:10]})")
        try:
            if protected_stage:
                _process_doc_protected(path, protected_stage)
            else:
                _process_doc(path)
        except Exception as e:
            _log_err(f"{name}: {type(e).__name__}: {str(e)[:300]}")
            print(f"[{name}] FAILED, continuing with next doc")


if __name__ == "__main__":
    main()
