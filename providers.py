"""Provider routing for text calls — Gemini first, z.ai subscription fallback.

Every model call in the pipeline goes through the existing clients
(gemini_client / zai_client); this module only picks the order for the
creation/text role and logs failovers.
"""
import os

import config

# The chain is configured once, in config.py's CLOUD AI block.
ROLES: dict[str, str] = {
    role: providers[0] for role, providers in config.AI_PROVIDER_CHAIN.items()}
FALLBACKS: dict[str, list[str]] = {
    role: list(providers[1:]) for role, providers in
    config.AI_PROVIDER_CHAIN.items()}


def _text_gemini(prompt: str, json_mode: bool,
                 timeout: int | None = None) -> str:
    import gemini_client
    payload: dict = {"contents": [{"parts": [{"text": prompt}]}]}
    if json_mode:
        payload["generationConfig"] = {"responseMimeType": "application/json"}
    kwargs: dict = {}
    if timeout is not None:
        kwargs["timeout"] = timeout
    return gemini_client._text_of(gemini_client._post(
        payload, validate=gemini_client._require_text, role="text",
        **kwargs))


def _text_zai(prompt: str, json_mode: bool,
              timeout: int | None = None) -> str:
    import zai_client
    return zai_client.chat(prompt, timeout=timeout or 120)


_TEXT = {"gemini": _text_gemini, "zai": _text_zai}


def text(prompt: str, json_mode: bool = False,
         timeout: int | None = None) -> str:
    """The creation/text call -- Gemini with z.ai fallback by default.
    timeout overrides the client default read timeout (large structuring
    prompts need minutes, not the 90s default)."""
    chain = [ROLES["creation"]] + FALLBACKS["creation"]
    last: Exception | None = None
    for index, provider in enumerate(chain):
        try:
            result = _TEXT[provider](prompt, json_mode, timeout)
            if index:
                print(f"  [fallback] creation: served by {provider}", flush=True)
            return result
        except Exception as e:  # noqa: BLE001 -- failover is the point
            last = e
            print(f"  [fallback] creation: {provider} unavailable ({str(e)[:100]})")
    raise RuntimeError(f"creation: all providers failed ({last})")
