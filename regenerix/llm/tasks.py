"""The LLM's jobs in Regenerix. Each returns validated data; nothing here executes model output.

write_story_tests    scenarios the deterministic compiler could not handle -> UI tests
write_rule_tests     business rules in the spec description / acceptance criteria -> API tests
kill_mutants         surviving mutants -> API tests that fail on the mutant and pass on the real code
triage_failure       a generated test fails on the unchanged app: app defect or test error?
choose_candidate     tie-breaker when locator healing is not confident
"""

from __future__ import annotations

import json
from typing import Any

from ..models import GeneratedTest
from ..validate import CodeRejected, check_test_code, to_generated
from .base import LLMClient, LLMError, extract_code, extract_json

PROMPT_VERSION = "2026-12-13.1"

FIXTURES_DOC = """Fixtures available (use only these as test arguments):
- api: HTTP client. Call api.request(METHOD, "/relative/path", json=..., params=..., headers=auth). Returns a response with .status_code, .json(), .text
- auth: dict of headers carrying the API key; pass headers=auth for secured operations
- check: check.schema(body, "SchemaName") validates a JSON body against a spec schema
- ui: browser helper with logical locator keys: ui.goto("/"), ui.fill(key, value), ui.select(key, value),
  ui.click(key), ui.expect_text(key, text), ui.expect_no_text(key, text), ui.expect_page_text(text)
Rules: plain pytest functions named test_*, a one-line docstring saying what the test proves, decorate API
tests with @pytest.mark.api and UI tests with @pytest.mark.ui. Only `import pytest` (and re/json/datetime/math
if needed). No absolute URLs, no file or network access other than the fixtures, no sleeps.
Return ONE ```python code block containing only imports and test functions."""


def _spec_summary(spec, max_ops: int = 30) -> str:
    lines = [f"API: {spec.title} {spec.version}", spec.description.strip()[:2500], "Operations:"]
    for op in spec.operations[:max_ops]:
        if op.is_reset:
            continue
        statuses = ", ".join(str(s) for s in sorted(op.responses))
        body = f" body={op.body_schema_name}" if op.body_schema_name else ""
        lines.append(f"- {op.operation_id}: {op.method} {op.path}{body} -> {statuses}{' (secured)' if op.secured else ''}")
        for name, ex in list(op.body_examples.items())[:2]:
            lines.append(f"    example {name}: {json.dumps(ex)}")
    lines.append(
        "Schemas: "
        + json.dumps({k: {p: v.get("type") for p, v in (s.get("properties") or {}).items()} for k, s in spec.schemas.items()})
    )
    return "\n".join(lines)


def _generate(llm: LLMClient, system: str, user: str, *, kind: str, origin: str, group: str, ref: str,
              catalog_keys: set[str] | None, known: set[str], attempts: int = 2) -> tuple[list[GeneratedTest], str | None]:  # fmt: skip
    feedback = ""
    last_error = None
    for _ in range(attempts):
        try:
            reply = llm.complete(system, user + feedback, max_tokens=6000).text
        except LLMError as exc:
            return [], f"LLM error: {exc}"
        code = extract_code(reply)
        try:
            parsed = check_test_code(code, catalog_keys, known)
            return to_generated(parsed, kind, origin, group, ref), None
        except CodeRejected as exc:
            last_error = str(exc)
            feedback = f"\n\nYour previous answer was rejected by the validator: {exc}. Fix it and answer again."
    return [], f"rejected: {last_error}"


def write_story_tests(llm, story, scenarios, catalog: dict[str, dict[str, Any]], known: set[str]):
    keys = {k: {"role": v.get("role"), "name": v.get("name"), "section": v.get("section")} for k, v in catalog.items()}
    system = "You are a senior QA automation engineer writing Playwright UI tests in Python.\n" + FIXTURES_DOC
    sc_text = "\n\n".join(f"Scenario: {s.name}\n" + "\n".join(f"  {st.keyword} {st.text}" for st in s.steps) for s in scenarios)
    user = (
        f"Story: {story.title}\n{story.narrative}\nAcceptance criteria:\n"
        + "\n".join(f"- {a}" for a in story.acceptance)
        + f"\n\nWrite one UI test per scenario below:\n{sc_text}\n\n"
        f"Locator keys you may use (key -> role, accessible name, page section):\n{json.dumps(keys, indent=1, ensure_ascii=False)}\n"
        "The app's clock is fixed at 2026-06-30. Prefix test names with test_" + story.slug + "__"
    )
    return _generate(llm, system, user, kind="ui", origin="llm-story", group=story.slug, ref=story.slug,
                     catalog_keys=set(catalog), known=known)  # fmt: skip


def write_rule_tests(llm, spec, stories, existing_titles: list[str], known: set[str]):
    system = "You are a senior QA engineer writing API contract tests with pytest.\n" + FIXTURES_DOC
    criteria = "\n".join(f"- {a}" for s in stories for a in s.acceptance)
    user = (
        f"{_spec_summary(spec)}\n\nAcceptance criteria from user stories:\n{criteria}\n\n"
        "Tests that already exist (do not duplicate):\n" + "\n".join(f"- {t}" for t in existing_titles[:120]) + "\n\n"
        "Write 6-12 API tests for the BUSINESS RULES above that the existing tests do not cover, especially "
        "exact boundaries of thresholds (at, just below and just above), and state transitions. "
        "Each test must be independent (create the data it needs). Prefix names with test_rules__"
    )
    return _generate(llm, system, user, kind="api", origin="llm-api", group="business_rules", ref="spec+stories",
                     catalog_keys=None, known=known)  # fmt: skip


def kill_mutants(llm, spec, survivors: list[dict[str, Any]], known: set[str]):
    system = (
        "You are a mutation-testing expert. Each mutant is a small change to the application code that the "
        "current test suite failed to detect. Write API tests that PASS on the original code and FAIL on the mutant, "
        "by asserting the exact behaviour the original code has. If a mutant is equivalent (cannot change behaviour "
        "observable through the API), skip it.\n" + FIXTURES_DOC
    )
    desc = "\n\n".join(
        f"Mutant {m['id']} in {m['file']} line {m['line']} ({m['operator']}):\n  original: {m['original']}\n  mutated:  {m['mutated']}\n"
        f"  function:\n{m.get('context', '')}"
        for m in survivors[:15]
    )
    user = f"{_spec_summary(spec)}\n\nSurviving mutants:\n{desc}\n\nPrefix names with test_mutant__"
    return _generate(llm, system, user, kind="api", origin="llm-mutant", group="mutation_hardening", ref="mutation",
                     catalog_keys=None, known=known)  # fmt: skip


def triage_failure(llm, spec, test: GeneratedTest, failure: str) -> dict[str, Any]:
    """Return {'verdict': 'app_defect'|'test_error', 'reason': str, 'fixed_code': str|None}."""
    system = (
        "You triage a failing automated test against an API whose OpenAPI spec is the source of truth. "
        "Decide whether the APPLICATION violates the spec/requirements (app_defect) or the TEST is wrong "
        "(test_error). If test_error, return a corrected test with the same name. Never weaken a test so that it "
        "accepts behaviour the spec forbids.\nReply with JSON only: "
        '{"verdict": "app_defect"|"test_error", "reason": str, "fixed_code": str|null}'
    )
    user = f"{_spec_summary(spec)}\n\nTest ({test.origin}):\n```python\n{test.code}\n```\n\nFailure:\n{failure[:3000]}"
    try:
        data = extract_json(llm.complete(system, user, max_tokens=3000).text)
    except (LLMError, ValueError) as exc:
        return {"verdict": "unknown", "reason": f"triage failed: {exc}", "fixed_code": None}
    verdict = data.get("verdict") if data.get("verdict") in ("app_defect", "test_error") else "unknown"
    return {"verdict": verdict, "reason": str(data.get("reason", ""))[:1000], "fixed_code": data.get("fixed_code")}


def choose_candidate(llm, fp: dict[str, Any], candidates: list[dict[str, Any]]) -> int | None:
    system = (
        "A UI test lost track of an element after a redesign. You get the element's old fingerprint and the "
        "closest candidates on the new page. Pick the candidate that is the SAME element (same purpose for the "
        'user), or none if the element is gone. Reply with JSON only: {"index": int|null, "reason": str}'
    )
    slim = [{k: c.get(k) for k in ("role", "text", "label", "aria_label", "placeholder", "id", "section")} for c in candidates]
    user = f"Old element:\n{json.dumps(fp, ensure_ascii=False)}\n\nCandidates:\n" + "\n".join(
        f"{i}: {json.dumps(c, ensure_ascii=False)}" for i, c in enumerate(slim)
    )
    try:
        data = extract_json(llm.complete(system, user, max_tokens=300).text)
    except (LLMError, ValueError):
        return None
    idx = data.get("index")
    return idx if isinstance(idx, int) and 0 <= idx < len(candidates) else None
