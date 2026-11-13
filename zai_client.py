"""z.ai GLM client -- the arbitration tier for OCR disagreements.

Arbitration only (a handful of calls per document, a few K tokens each);
OpenAI-compatible chat completions against the z.ai endpoint your GLM
subscription already covers. Reads ZAI_API_KEY (and optionally ZAI_URL,
ZAI_MODEL) from the environment -- config.py's dotenv load has already
run by the time any caller needs this, via the `import config` below.
"""
import os

import requests

import config  # noqa: F401 -- side effect: loads .env into os.environ

DEFAULT_URL = "https://api.z.ai/api/paas/v4/chat/completions"
DEFAULT_MODEL = "glm-5.3-flash"


def available() -> bool:
    return bool(os.environ.get("ZAI_API_KEY", "").strip())


def chat(prompt: str, image_b64: str | None = None,
         mime_type: str = "image/png", timeout: int = 120) -> str:
    key = os.environ.get("ZAI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ZAI_API_KEY not configured")
    url = os.environ.get("ZAI_URL", "").strip() or DEFAULT_URL
    model = os.environ.get("ZAI_MODEL", "").strip() or DEFAULT_MODEL

    content: list = [{"type": "text", "text": prompt}]
    if image_b64:
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{image_b64}"}})
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model,
              "messages": [{"role": "user", "content": content}],
              "temperature": 0.1, "max_tokens": 4096},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]
