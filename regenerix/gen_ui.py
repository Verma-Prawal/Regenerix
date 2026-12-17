"""Deterministic compilation of Gherkin scenarios into Playwright tests.

Steps in a small, documented vocabulary are compiled directly; their quoted targets are
resolved against the locator catalogue by visible text, label, aria-label or placeholder.
A scenario with any step outside the vocabulary (or a target that is not on the page) is
reported as unresolved and left to the LLM writer, instead of being guessed.
"""

from __future__ import annotations

import re
from typing import Any

from .models import GeneratedTest, GenerationResult, Unresolved
from .stories import Scenario, Story, slugify

STEP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("open", re.compile(r"^(?:I )?(?:open|am on|visit|go to) (?:the )?(?:app|application|home page|homepage)$", re.I)),
    ("fill", re.compile(r'^I (?:fill(?: in)?|set) "([^"]+)" (?:with|to|as) "([^"]*)"$', re.I)),
    ("fill_rev", re.compile(r'^I (?:enter|type) "([^"]*)" (?:into|in) "([^"]+)"$', re.I)),
    ("select", re.compile(r'^I (?:select|choose|pick) "([^"]+)" (?:from|in) "([^"]+)"$', re.I)),
    ("click", re.compile(r'^I (?:click|press|tap)(?: on)?(?: the)? "([^"]+)"(?: button| link)?$', re.I)),
    ("not_contains", re.compile(r'^(?:the )?"([^"]+)" should not (?:contain|show|display|include) "([^"]*)"$', re.I)),
    ("contains", re.compile(r'^(?:the )?"([^"]+)" should (?:contain|show|display|include) "([^"]*)"$', re.I)),
    ("see", re.compile(r'^I should see "([^"]*)"$', re.I)),
]

_ROLES_FOR = {
    "fill": {"textbox"},
    "select": {"combobox"},
    "click": {"button", "link"},
    "contains": None,  # any element
}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def resolve_target(target: str, action: str, catalog: dict[str, dict[str, Any]]) -> str | None:
    roles = _ROLES_FOR.get(action)
    t = _norm(target)
    exact, prefix = [], []
    for key, entry in catalog.items():
        if roles is not None and entry.get("role") not in roles:
            continue
        fp = entry.get("fingerprint", {})
        names = [_norm(fp.get(k, "")) for k in ("text", "label", "aria_label", "placeholder")]
        if t in names:
            exact.append(key)
        elif any(n.startswith(t) for n in names if n):
            prefix.append(key)
    if len(exact) == 1:
        return exact[0]
    if not exact and len(prefix) == 1:
        return prefix[0]
    return None  # missing or ambiguous: never guess


def compile_scenario(
    story: Story, scenario: Scenario, catalog: dict[str, dict[str, Any]]
) -> tuple[list[str], set[str], str | None]:
    lines: list[str] = []
    used: set[str] = set()
    for step in scenario.steps:
        text = step.text.strip()
        for kind, rx in STEP_PATTERNS:
            m = rx.match(text)
            if not m:
                continue
            if kind == "open":
                lines.append('    ui.goto("/")')
            elif kind == "see":
                lines.append(f"    ui.expect_page_text({m.group(1)!r})")
            else:
                if kind == "fill":
                    target, value = m.group(1), m.group(2)
                elif kind == "fill_rev":
                    value, target = m.group(1), m.group(2)
                    kind = "fill"
                elif kind == "select":
                    value, target = m.group(1), m.group(2)
                elif kind == "click":
                    target, value = m.group(1), None
                else:
                    target, value = m.group(1), m.group(2)
                key = resolve_target(target, "contains" if kind in ("contains", "not_contains") else kind, catalog)
                if key is None:
                    return [], set(), f'step "{step.keyword} {text}": no unique element for "{target}"'
                used.add(key)
                call = {
                    "fill": "fill",
                    "select": "select",
                    "click": "click",
                    "contains": "expect_text",
                    "not_contains": "expect_no_text",
                }[kind]
                args = f"{key!r}" if value is None else f"{key!r}, {value!r}"
                lines.append(f"    ui.{call}({args})")
            break
        else:
            return [], set(), f'step "{step.keyword} {text}" is not in the step vocabulary'
    return lines, used, None


def generate_ui_tests(stories: list[Story], catalog: dict[str, dict[str, Any]]) -> GenerationResult:
    result = GenerationResult()
    used_keys: set[str] = set()
    for story in stories:
        for sc in story.scenarios:
            ref = f"{story.slug}#{slugify(sc.name)}"
            lines, used, problem = compile_scenario(story, sc, catalog)
            if problem:
                result.unresolved.append(Unresolved(ref, problem))
                continue
            used_keys |= used
            name = f"test_{story.slug}__{slugify(sc.name)}"[:100]
            title = f"{story.title}: {sc.name}"
            code = "\n".join(["@pytest.mark.ui", f"def {name}(ui):", f'    """{title}"""', *lines])
            result.tests.append(GeneratedTest(name, "ui", "story", title, code, story.slug, ref))
    result.locators = {k: v for k, v in catalog.items() if k in used_keys}
    return result
