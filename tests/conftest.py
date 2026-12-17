from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from regenerix.config import Settings
from regenerix.llm.base import LLMResponse

ROOT = Path(__file__).resolve().parents[1]
SUT = ROOT / "sut"
SPEC = SUT / "openapi.yaml"


class FakeLLM:
    """Scripted LLM: routes on words in the system prompt; each handler gets (system, user)."""

    name = "fake:scripted"

    def __init__(self, **handlers: Callable[[str, str], str]):
        self.handlers = handlers
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def role(system: str) -> str:
        for key, role in (("Playwright UI tests", "story"), ("mutation-testing expert", "mutants"),
                          ("API contract tests", "rules"), ("You triage", "triage"), ("lost track of an element", "heal")):  # fmt: skip
            if key in system:
                return role
        return "unknown"

    def complete(self, system: str, prompt: str, *, max_tokens: int = 8000) -> LLMResponse:
        role = self.role(system)
        self.calls.append((role, prompt))
        if role not in self.handlers:
            raise AssertionError(f"unexpected LLM call: {role}")
        return LLMResponse(self.handlers[role](system, prompt), 100, 40)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return replace(Settings(), runs_dir=tmp_path / "runs", mutant_timeout_s=60, mutation_workers=2)
