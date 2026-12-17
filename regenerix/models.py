from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class GeneratedTest:
    name: str  # python function name, unique within the suite
    kind: str  # api | ui
    origin: (
        str  # spec-example | spec-constraint | spec-security | spec-link | spec-smoke | story | llm-story | llm-api | llm-mutant
    )
    title: str  # one line: what the test proves
    code: str  # full function source (decorator + def)
    group: str  # file the test goes in (operation tag or story slug)
    source_ref: str = ""  # operationId / story#scenario / mutant id
    status: str = "new"  # new | passed | failed | quarantined | defect

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("code")
        return d


@dataclass
class Unresolved:
    ref: str
    reason: str


@dataclass
class GenerationResult:
    tests: list[GeneratedTest] = field(default_factory=list)
    locators: dict[str, dict[str, Any]] = field(default_factory=dict)
    unresolved: list[Unresolved] = field(default_factory=list)
