"""Provider-neutral LLM interface.

Agents depend on this small protocol, not on a vendor SDK, so providers can be
swapped (Anthropic, OpenAI, or any OpenAI-compatible server such as Ollama/vLLM
running Qwen or Llama) and tests can use a scripted fake.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Protocol


class LLMError(RuntimeError):
    """Raised when a provider call fails after retries."""


@dataclass
class LLMResponse:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class LLMClient(Protocol):
    name: str

    def complete(self, system: str, prompt: str, *, max_tokens: int = 8000) -> LLMResponse: ...


@dataclass
class UsageMeter:
    """Thread-safe token and call counter, reported per job."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    by_agent: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, agent: str, resp: LLMResponse) -> None:
        with self._lock:
            self.calls += 1
            self.input_tokens += resp.input_tokens
            self.output_tokens += resp.output_tokens
            self.by_agent[agent] = self.by_agent.get(agent, 0) + 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "by_agent": dict(self.by_agent),
        }


_FENCE = re.compile(r"```(?:python|py|Python)?[ \t]*\n(.*?)```", re.DOTALL)
_JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\n(.*?)```", re.DOTALL)


def extract_code(text: str) -> str:
    """Return the largest fenced code block, or the whole text if there is none."""
    blocks = _FENCE.findall(text)
    if blocks:
        return max(blocks, key=len).strip() + "\n"
    return text.strip() + "\n"


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating a code fence or surrounding prose."""
    m = _JSON_FENCE.search(text)
    candidate = m.group(1) if m else text
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            return json.loads(candidate[start : end + 1])
        raise
