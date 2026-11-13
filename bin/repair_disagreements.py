"""Post-run repair: z.ai-arbitrate every page flagged 'review: models
disagree' during the run (filed before arbitration-on-disagreement
landed). For each flagged page: re-render at 250dpi, re-run the flash
escalation, arbitrate cached-local vs fresh-flash, and on a materially
different arbiter text update the cached assessment. Prints the docs
that must be requeued for re-filing.

Usage: SECONDBRAIN_VAULT=... PYTHONPATH=. .venv/bin/python bin/repair_disagreements.py
"""
import base64
import json
import os
import sys

os.environ.setdefault("SECONDBRAIN_VAULT", os.path.expanduser("~/Documents/second-brain"))

import config  # noqa: E402
import pymupdf  # noqa: E402
import zai_client  # noqa: E402

RESOURCES = config.RESOURCES
TRANSCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backfill", "transcripts")
ARBITRATION_PROMPT = ("Two transcriptions were made of the same page image; they disagree.\n\n"
                      "Transcription A:\n---\n{a}\n---\n\nTranscription B:\n---\n{b}\n---\n\n"
                      "Decide which transcription is correct, using ONLY what is visible in the image. "
                      "Output the corrected full transcription verbatim, with no commentary.")
CAP = 60
used = 0


def ground_ocr_vision_prompt() -> str:
    import ground_ocr
    return ground_ocr._VISION_PROMPT


def main() -> None:
    global used
    if not zai_client.available():
        print("ZAI_API_KEY not configured -- cannot arbitrate")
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
            print(f"skip {doc_name}: source PDF missing")
            continue
        try:
            with open(path, encoding="utf-8") as f:
                cache = json.load(f)
        except (OSError, ValueError) as e:
            print(f"skip {doc_name}: unreadable cache ({e})")
            continue
        changed = False
        doc = None
        for i, a in enumerate(cache.get("assessments", [])):
            if not any("models disagree" in r for r in (a.get("reasons") or [])):
                continue
            if used >= CAP:
                print(f"arbitration cap {CAP} reached; stopping")
                break
            if doc is None:
                doc = pymupdf.open(pdf)
            page = doc[i]
            png = page.get_pixmap(dpi=250).tobytes("png")
            try:
                flash = zai_client.chat(ground_ocr_vision_prompt(), image_b64=base64.b64encode(png).decode())
            except Exception as e:
                print(f"  {doc_name}:{i}: flash re-run failed ({str(e)[:80]})")
                continue
            if not flash.strip():
                continue
            try:
                arb = zai_client.chat(
                    ARBITRATION_PROMPT.format(a=a.get("text", ""), b=flash),
                    image_b64=base64.b64encode(png).decode()).strip()
            except Exception as e:
                print(f"  {doc_name}:{i}: z.ai failed ({str(e)[:80]})")
                continue
            used += 1
            if arb and arb != a.get("text"):
                a["text"] = arb
                a["source"] = "arbitrated"
                a["unverified"] = False
                a["reasons"] = [
                    ("repair: " + r.split(": ", 1)[1] + " (superseded by z.ai arbitration)")
                    if r.startswith("review:") else r
                    for r in a["reasons"]]
                a["reasons"].append("repair: completeness via z.ai arbitration (post-run)")
                changed = True
                print(f"  {doc_name}:{i}: arbitrated ({len(arb)} chars)")
        if changed:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(cache, f, indent=1)
            except OSError as e:
                print(f"  {doc_name}: cache write failed ({e}); not requeuing")
                continue
            requeue.append(doc_name)
    print("requeue for re-filing:", requeue)


if __name__ == "__main__":
    main()
