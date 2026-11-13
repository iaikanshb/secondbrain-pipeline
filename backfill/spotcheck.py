#!/usr/bin/env python3
"""One-off spot check: text-layer extraction vs cloud vision models on
math-heavy textbook pages. Writes per-page per-model transcripts to
backfill/spotcheck_out/ and prints a summary."""
import base64, json, os, re, sys, time

import pymupdf
import requests

PDF = os.path.expanduser("~/Documents/second-brain/02-Resources/Econometrics with Machine Learning.pdf")
PAGES = [244, 116, 250]  # 1-indexed, top math-glyph density
MODELS = ["kimi-k3:cloud", "glm-5.3-flash:cloud", "minimax-m3:cloud"]
OUT = os.path.join(os.path.dirname(__file__), "spotcheck_out")
URL = "http://localhost:11434/api/chat"
PROMPT = ("Transcribe this page verbatim, preserving all mathematical notation as LaTeX. "
          "Output only the transcription, nothing else.")

def transcribe(model: str, png: bytes) -> str:
    resp = requests.post(URL, json={
        "model": model,
        "messages": [{"role": "user", "content": PROMPT,
                      "images": [base64.b64encode(png).decode()]}],
        "stream": False,
        "options": {"num_ctx": 16384},
    }, timeout=900)
    resp.raise_for_status()
    return resp.json()["message"]["content"]

def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    doc = pymupdf.open(PDF)
    for pno in PAGES:
        page = doc[pno - 1]
        # explicit native text mode; the return must be a real str -- fail
        # loudly BEFORE writing/counting rather than stringify a non-str
        text_layer = page.get_text("text")
        if not isinstance(text_layer, str):
            raise TypeError(
                f"page {pno}: get_text('text') returned "
                f"{type(text_layer).__name__}, expected str")
        with open(f"{OUT}/p{pno}_textlayer.txt", "w") as f:
            f.write(text_layer)
        png = page.get_pixmap(dpi=200).tobytes("png")
        glyphs = len(re.findall(r"[α-ωΑ-Ω∑∫≤≥≈∂√∈λβ]", text_layer))
        print(f"== page {pno} ({len(text_layer)} chars text-layer, {glyphs} math glyphs)")
        for model in MODELS:
            tag = model.split(":")[0]
            path = f"{OUT}/p{pno}_{tag}.md"
            if os.path.exists(path):
                print(f"   {model}: cached")
                continue
            t0 = time.time()
            try:
                out = transcribe(model, png)
            except Exception as e:
                print(f"   {model}: FAILED ({str(e)[:120]})")
                continue
            dt = time.time() - t0
            with open(path, "w") as f:
                f.write(out)
            print(f"   {model}: {len(out)} chars in {dt:.0f}s -> {path}")

if __name__ == "__main__":
    main()
