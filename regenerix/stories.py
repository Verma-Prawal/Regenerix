"""User stories in Markdown with embedded Gherkin scenarios."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_KEYWORDS = ("Given", "When", "Then", "And", "But")


@dataclass
class Step:
    keyword: str
    text: str


@dataclass
class Scenario:
    name: str
    steps: list[Step]


@dataclass
class Story:
    slug: str
    title: str
    narrative: str
    acceptance: list[str]
    scenarios: list[Scenario] = field(default_factory=list)
    source: str = ""


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return s or "item"


def parse_story(text: str, slug: str) -> Story:
    title_m = re.search(r"^#\s+(?:Story:\s*)?(.+)$", text, re.MULTILINE)
    title = title_m.group(1).strip() if title_m else slug
    # narrative: first paragraph after the title that is not a heading or list
    narrative = ""
    for block in re.split(r"\n\s*\n", text):
        b = block.strip()
        if b and not b.startswith(("#", "-", "```", "*")):
            narrative = " ".join(b.split())
            break
    acceptance: list[str] = []
    ac = re.search(r"^##\s+Acceptance criteria\s*$(.*?)(?=^##\s|^```|\Z)", text, re.MULTILINE | re.DOTALL | re.IGNORECASE)
    if ac:
        acceptance = [line.strip()[1:].strip() for line in ac.group(1).splitlines() if line.strip().startswith(("-", "*"))]

    scenarios: list[Scenario] = []
    gherkin = "\n".join(re.findall(r"```(?:gherkin|feature)?\s*\n(.*?)```", text, re.DOTALL))
    current: Scenario | None = None
    for raw_line in gherkin.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^Scenario(?: Outline)?:\s*(.+)$", line)
        if m:
            current = Scenario(m.group(1).strip(), [])
            scenarios.append(current)
            continue
        kw = line.split(" ", 1)[0]
        if current is not None and kw in _KEYWORDS:
            current.steps.append(Step(kw, line[len(kw) :].strip()))
    return Story(slug=slug, title=title, narrative=narrative, acceptance=acceptance, scenarios=scenarios, source=text)


def load_stories(folder: Path) -> list[Story]:
    stories = []
    for path in sorted(Path(folder).glob("*.md")):
        stories.append(parse_story(path.read_text(encoding="utf-8"), slugify(path.stem)))
    return stories
