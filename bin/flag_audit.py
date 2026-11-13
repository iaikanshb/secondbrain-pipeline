"""Flag audit: verify every 'possible generation loop' page against its
image via z.ai; clear the flag when the transcription is confirmed,
adopt the corrected text when not. Low-coverage-vs-text-layer flags are
objectively measured and are left untouched.

Usage: PYTHONPATH=. .venv/bin/python bin/flag_audit.py
"""
import base64
import json
import os
import sys

import pymupdf

import config  # noqa: E402
import zai_client  # noqa: E402

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backfill")
TRANSCRIPTS = os.path.join(BASE, "transcripts")
RESOURCES = config.RESOURCES

VERIFY = """Here is a page image and a transcription of it made by an OCR pass.
The OCR pass was suspected of a "generation loop" (repeating text), but the
suspected repetition may be legitimate structure (repeated figure captions,
sub-figure labels, list structure).

Check the transcription against the image line by line. If the transcription
faithfully captures the page content, answer CORRECT: yes. If it is wrong,
truncated, or repetitious beyond what the page shows, answer CORRECT: no and
provide the corrected full transcription.

Transcription:
---
{draft}
---

First line must be exactly "CORRECT: yes" or "CORRECT: no"."""


def main() -> None:
    if not zai_client.available():
        print("ZAI_API_KEY not configured")
        sys.exit(1)
    requeue = []
    try:
        names = sorted(os.listdir(TRANSCRIPTS))
    except OSError as e:
        print(f"cannot list transcripts: {e}")
        sys.exit(1)
    for fn in names:
        if not fn.endswith(".pages.json"):
            continue
        path = os.path.join(TRANSCRIPTS, fn)
        doc_name = fn[:-len(".pages.json")]
        pdf = os.path.join(RESOURCES, doc_name)
        if not os.path.exists(pdf):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                cache = json.load(f)
        except (OSError, ValueError):
            continue
        changed = False
        doc = None
        for i, a in enumerate(cache.get("assessments", []), 1):
            rs = a.get("reasons") or []
            if not any("possible generation loop" in r for r in rs):
                continue
            if doc is None:
                doc = pymupdf.open(pdf)
            png = doc[i - 1].get_pixmap(dpi=250).tobytes("png")
            prompt = VERIFY.format(draft=a.get("text", ""))
            try:
                out = gemini_client.vision_call(prompt, png, "image/png").strip()
            except Exception as e:
                print(f"  {doc_name}:{i}: Gemini unavailable ({str(e)[:80]}); trying z.ai")
                try:
                    out = zai_client.chat(prompt, image_b64=base64.b64encode(png).decode()).strip()
                except Exception as e2:
                    print(f"  {doc_name}:{i}: z.ai failed ({str(e2)[:80]})")
                    continue
            if out.lower().startswith("correct: yes"):
                a["reasons"] = [
                    ("repair: " + r.split(": ", 1)[1]
                     + " (cleared by z.ai verification)")
                    if r.startswith("review:") else r
                    for r in rs]
                changed = True
                print(f"  {doc_name}:{i}: CLEARED (transcription confirmed)")
            elif out.lower().startswith("correct: no"):
                body = out.split("\n", 1)[-1].strip()
                if body:
                    a["text"] = body
                a["reasons"] = [
                    ("repair: " + r.split(": ", 1)[1]
                     + " (superseded by z.ai verification)")
                    if r.startswith("review:") else r
                    for r in rs]
                a["reasons"].append(
                    "repair: completeness via z.ai verification (post-run)")
                changed = True
                print(f"  {doc_name}:{i}: CORRECTED ({len(body)} chars)")
            else:
                print(f"  {doc_name}:{i}: inconclusive reply, flag kept")
        if changed:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(cache, f, indent=1)
            except OSError as e:
                print(f"  {doc_name}: cache write failed ({e})")
                continue
            requeue.append(doc_name)
    print("requeue for re-filing:", requeue)


if __name__ == "__main__":
    main()
