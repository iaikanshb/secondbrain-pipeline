"""Provider routing -- THE toggle file.

Every model call in the pipeline goes through one of four roles. To swap
a role's provider, edit the single string in ROLES below. Valid values:
"zai", "gemini", "ollama-cloud".

    ROLES = {
        "r3":        "zai",     # R3 vision escalation (OCR ladder)
        "arbiter":   "gemini",  # rare disagreement arbitration
        "creation":  "gemini",  # filing / flashcards / MOCs / classify
        "grounding": "zai",     # textbook page re-OCR for grounding
    }

Each role has a fallback chain (FALLBACKS) used when the primary fails;
edit those the same way. Nothing else in the codebase names a provider.
"""
import os

ROLES: dict[str, str] = {
    "r3": "ollama-cloud",
    "arbiter": "gemini",
    "creation": "gemini",
    "grounding": "ollama-cloud",
}

FALLBACKS: dict[str, list[str]] = {
    "r3": [],                # OCR ladder stays single-family; page keeps its flag
    "arbiter": ["zai"],
    "creation": ["zai"],
    "grounding": [],
}

# Ollama-cloud model name, only used when a role is set to "ollama-cloud"
OLLAMA_CLOUD_MODEL = os.environ.get("OLLAMA_CLOUD_MODEL", "glm-5.3-flash:cloud")
_OLLAMA_CHAT = "http://localhost:11434/api/chat"


def _vision_zai(prompt: str, png: bytes) -> str:
    import base64
    import zai_client
    return zai_client.chat(prompt, image_b64=base64.b64encode(png).decode())


def _vision_gemini(prompt: str, png: bytes) -> str:
    import gemini_client
    return gemini_client.vision_call(prompt, png, "image/png")


def _vision_ollama_cloud(prompt: str, png: bytes) -> str:
    import ground_ocr
    # the caller's prompt is forwarded (Phase0 prompt-forwarding repair):
    # this route used to send its fixed transcription prompt instead
    return ground_ocr._ocr_chat(png, OLLAMA_CLOUD_MODEL, prompt)


def _text_gemini(prompt: str, json_mode: bool) -> str:
    import gemini_client
    payload: dict = {"contents": [{"parts": [{"text": prompt}]}]}
    if json_mode:
        payload["generationConfig"] = {"responseMimeType": "application/json"}
    return gemini_client._text_of(gemini_client._post(
        payload, validate=gemini_client._require_text, role="text"))


def _text_zai(prompt: str, json_mode: bool) -> str:
    import zai_client
    return zai_client.chat(prompt)


def _text_ollama_cloud(prompt: str, json_mode: bool) -> str:
    import requests
    payload = {"model": OLLAMA_CLOUD_MODEL,
               "messages": [{"role": "user", "content": prompt}],
               "stream": False, "think": True,
               "options": {"num_ctx": 32768}}
    if json_mode:
        payload["format"] = "json"
    resp = requests.post(_OLLAMA_CHAT, json=payload, timeout=600)
    resp.raise_for_status()
    text = resp.json()["message"]["content"]
    if not text or not text.strip():
        raise RuntimeError(f"{OLLAMA_CLOUD_MODEL}: empty response")
    return text


ARBITRATION_PROMPT = """Two transcriptions were made of the same page image; they disagree.

Transcription A:
---
{a}
---

Transcription B:
---
{b}
---

Decide which transcription is correct, using ONLY what is visible in the image. Output the corrected full transcription verbatim, with no commentary."""


_VISION = {"zai": _vision_zai, "gemini": _vision_gemini,
           "ollama-cloud": _vision_ollama_cloud}
_TEXT = {"gemini": _text_gemini, "zai": _text_zai,
         "ollama-cloud": _text_ollama_cloud}


def _log_failover(role: str, provider: str, err: Exception, chain: list[str]) -> None:
    line = f"{role}: {provider} unavailable ({str(err)[:100]})"
    try:
        with open(os.path.join(os.path.dirname(__file__), "backfill", "errors.log"),
                  "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(f"  [fallback] {line}")


def vision(role: str, prompt: str, png: bytes) -> str:
    """Route a vision call through ROLES[role], then its fallbacks."""
    chain = [ROLES[role]] + FALLBACKS.get(role, [])
    last: Exception | None = None
    for i, provider in enumerate(chain):
        try:
            return _VISION[provider](prompt, png)
        except Exception as e:  # noqa: BLE001 -- failover is the point
            last = e
            _log_failover(role, provider, e, chain)
    raise RuntimeError(f"{role}: all providers failed ({last})")


def text(prompt: str, json_mode: bool = False) -> str:
    """The creation/filing call -- Gemini with z.ai fallback by default."""
    return _with_fallbacks("creation", lambda p: _TEXT[p](prompt, json_mode))


def arbitrate(prompt: str, png: bytes) -> str:
    """The rare third-opinion call -- Gemini by default."""
    return _with_fallbacks("arbiter", lambda p: _VISION[p](prompt, png))


def _with_fallbacks(role: str, run):
    chain = [ROLES[role]] + FALLBACKS.get(role, [])
    last: Exception | None = None
    for index, provider in enumerate(chain):
        try:
            result = run(provider)
            if index:
                print(f"  [fallback] {role}: served by {provider}", flush=True)
            return result
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"  [fallback] {role}: {provider} unavailable ({str(e)[:100]})")
    raise RuntimeError(f"{role}: all providers failed ({last})")
