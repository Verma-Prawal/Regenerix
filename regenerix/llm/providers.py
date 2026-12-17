"""Concrete LLM providers. SDK imports are lazy so the app runs without them in rules-only mode."""

from __future__ import annotations

import time

from .base import LLMError, LLMResponse

_RETRIES = 3
_NON_RETRYABLE = {"AuthenticationError", "PermissionDeniedError", "BadRequestError", "NotFoundError"}


def _with_retries(fn):
    last: Exception | None = None
    for attempt in range(_RETRIES):
        try:
            return fn()
        except Exception as exc:  # SDK-specific errors differ; normalise to LLMError
            last = exc
            if type(exc).__name__ in _NON_RETRYABLE:
                break  # a bad key or bad request will not fix itself
            time.sleep(min(2**attempt, 8))
    raise LLMError(f"LLM call failed: {type(last).__name__}: {last}") from last


class AnthropicLLM:
    def __init__(self, model: str, api_key: str):
        import anthropic

        self.name = f"anthropic:{model}"
        self.model = model
        # The SDK also retries on 429/5xx; we keep our own loop for a uniform error type.
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=180)

    def complete(self, system: str, prompt: str, *, max_tokens: int = 8000) -> LLMResponse:
        def call() -> LLMResponse:
            resp = self._client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                # No temperature: current Claude models reject non-default sampling parameters with a 400.
                system=system,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(getattr(b, "text", "") for b in resp.content)
            return LLMResponse(text, resp.usage.input_tokens, resp.usage.output_tokens)

        return _with_retries(call)


class OpenAICompatibleLLM:
    """OpenAI, or any OpenAI-compatible endpoint (Ollama, vLLM, LM Studio) via base_url."""

    def __init__(self, model: str, api_key: str, base_url: str | None = None):
        import openai

        self.name = f"openai:{model}" if base_url is None else f"openai-compatible:{model}"
        self.model = model
        self._client = openai.OpenAI(api_key=api_key, base_url=base_url, max_retries=2, timeout=180)

    def complete(self, system: str, prompt: str, *, max_tokens: int = 8000) -> LLMResponse:
        def call() -> LLMResponse:
            resp = self._client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=max_tokens,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            )
            usage = resp.usage
            return LLMResponse(
                resp.choices[0].message.content or "",
                getattr(usage, "prompt_tokens", 0) or 0,
                getattr(usage, "completion_tokens", 0) or 0,
            )

        return _with_retries(call)
