"""Provider routing for SecondBrainPipelineV2 — strictly 2 models:
  1. gemini-4-hydrogen (free rotating keys -> optional paid credit key)
  2. opencode-go/deepseek-v4.1-flash (1017; vision + fast text)

All z.ai / glm dependencies are retired.
"""
from __future__ import annotations

import base64
from typing import Any

import config

ROLES: dict[str, str] = {
    role: providers[0] for role, providers in config.AI_PROVIDER_CHAIN.items()
}
FALLBACKS: dict[str, list[str]] = {
    role: list(providers[1:]) for role, providers in config.AI_PROVIDER_CHAIN.items()
}


def _normalize_images(images: list[tuple[str, str | bytes]] | None) -> list[tuple[str, str]] | None:
    if not images:
        return None
    out: list[tuple[str, str]] = []
    for mime, data in images:
        if isinstance(data, bytes):
            out.append((mime, base64.b64encode(data).decode()))
        else:
            out.append((mime, data))
    return out


def call_detailed(
    role: str,
    prompt: str,
    *,
    images: list[tuple[str, str | bytes]] | None = None,
    json_mode: bool | None = None,
    timeout: int | None = None,
    max_tokens: int | None = None,
    session_id: str | None = None,
    course: str = "",
    stage: str = "",
) -> dict[str, Any]:
    """Dispatch a logical role through its configured 2-model chain."""
    rcfg = config.ROLE_CONFIG.get(role) or config.ROLE_CONFIG["author_heavy"]
    chain = list(rcfg["chain"])
    norm_images = _normalize_images(images)
    use_json = rcfg["json_mode"] if json_mode is None else bool(json_mode)

    last: Exception | None = None
    for index, provider in enumerate(chain):
        try:
            if provider == "opencode_go":
                import opencode_client
                res = opencode_client.chat_detailed(
                    prompt,
                    thinking=rcfg["opencode_thinking"],
                    images=norm_images,
                    json_mode=use_json,
                    max_tokens=max_tokens or rcfg["max_tokens"],
                    temperature=rcfg["temperature"],
                    timeout=timeout or 180,
                    session_id=session_id,
                    role=role,
                    course=course,
                    stage=stage or role,
                )
                if index:
                    print(f"  [fallback] {role}: served by opencode-go", flush=True)
                return {**res, "provider": "opencode-go", "model": config.OPENCODE_GO_MODEL}

            if provider == "gemini":
                import gemini_client
                res = gemini_client.native_text_call_detailed(
                    prompt,
                    model=rcfg["gemini_model"],
                    max_tokens=max_tokens or rcfg["gemini_max_tokens"],
                    timeout=timeout or 240,
                    images=norm_images,
                    thinking_level=rcfg["gemini_thinking"],
                    json_mode=use_json,
                    temperature=rcfg["temperature"],
                    role=role,
                    course=course,
                    stage=stage or role,
                    allow_paid_spillover=(role in ("author_heavy", "plan_deep")),
                )
                if index:
                    print(f"  [fallback] {role}: served by gemini", flush=True)
                return {**res, "provider": res.get("provider", "gemini"), "model": rcfg["gemini_model"]}

            raise ValueError(f"unknown provider {provider!r}")
        except Exception as exc:  # noqa: BLE001 -- failover is the point
            last = exc
            print(f"  [fallback] {role}: {provider} unavailable ({str(exc)[:110]})", flush=True)
    raise RuntimeError(f"{role}: all providers failed ({last})")


def call(role: str, prompt: str, **kwargs) -> str:
    return call_detailed(role, prompt, **kwargs)["text"]


def text(prompt: str, json_mode: bool = False,
         timeout: int | None = None,
         role: str = "author_heavy") -> str:
    """Backward-compatible creation/text call routed through the 2-model chain."""
    return call(role, prompt, json_mode=json_mode, timeout=timeout)
