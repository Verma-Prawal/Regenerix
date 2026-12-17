from __future__ import annotations

import os

from ..config import Settings
from .base import LLMClient

PROVIDERS = ("rules", "anthropic", "openai")


class ProviderNotConfigured(ValueError):
    pass


def make_llm(provider: str, settings: Settings) -> LLMClient | None:
    """Return an LLM client, or None for the deterministic rules-only mode."""
    if provider == "rules":
        return None
    if provider == "anthropic":
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            raise ProviderNotConfigured("ANTHROPIC_API_KEY is not set")
        from .providers import AnthropicLLM

        return AnthropicLLM(settings.anthropic_model, key)
    if provider == "openai":
        key = os.getenv("OPENAI_API_KEY") or ("local" if settings.openai_base_url else None)
        if not key:
            raise ProviderNotConfigured("OPENAI_API_KEY is not set (or set OPENAI_BASE_URL for a local server)")
        from .providers import OpenAICompatibleLLM

        return OpenAICompatibleLLM(settings.openai_model, key, settings.openai_base_url)
    raise ProviderNotConfigured(f"Unknown provider {provider!r}; expected one of {PROVIDERS}")


def available_providers() -> list[dict[str, object]]:
    return [
        {"id": "rules", "label": "Rules only (deterministic, offline)", "available": True},
        {"id": "anthropic", "label": "Anthropic Claude", "available": bool(os.getenv("ANTHROPIC_API_KEY"))},
        {
            "id": "openai",
            "label": "OpenAI / OpenAI-compatible (Ollama, vLLM)",
            "available": bool(os.getenv("OPENAI_API_KEY") or os.getenv("OPENAI_BASE_URL")),
        },
    ]
