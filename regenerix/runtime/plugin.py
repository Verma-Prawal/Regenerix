"""pytest plugin loaded by every generated suite (`pytest_plugins = ["regenerix.runtime.plugin"]`).

Fixtures
  api    HTTP client: in-process (REGENERIX_INPROCESS_APP=module:factory) or against REGENERIX_BASE_URL
  auth   headers for the spec's API-key scheme (value from REGENERIX_API_KEY)
  check  contract helpers, e.g. check.schema(body, "Claim")
  ui     SmartUI (self-healing locators) on a fresh browser context

Environment
  REGENERIX_SPEC, REGENERIX_BASE_URL, REGENERIX_INPROCESS_APP, REGENERIX_API_KEY,
  REGENERIX_LOCATORS, REGENERIX_HEALS_OUT, REGENERIX_HEALING (1/0),
  REGENERIX_HEAL_THRESHOLD, REGENERIX_HEAL_MARGIN, REGENERIX_HEAL_LLM (anthropic|openai, optional)
"""

from __future__ import annotations

import importlib
import json
import os
import re
from pathlib import Path

import pytest

from ..healing.smart_ui import HealRecorder, SmartUI
from ..spec import load_spec, openapi_to_jsonschema

_RECORDER = HealRecorder()


def _env_path(name: str, default: Path) -> Path:
    return Path(os.getenv(name) or default)


@pytest.fixture(scope="session")
def spec():
    path = os.getenv("REGENERIX_SPEC")
    if not path:
        pytest.fail("REGENERIX_SPEC is not set")
    return load_spec(Path(path))


class Check:
    def __init__(self, spec):
        self._spec = spec

    def schema(self, body, schema_name: str) -> None:
        import jsonschema

        schema = self._spec.schemas.get(schema_name)
        assert schema is not None, f"schema {schema_name} not in spec"
        try:
            jsonschema.validate(body, openapi_to_jsonschema(schema), format_checker=jsonschema.FormatChecker())
        except jsonschema.ValidationError as exc:
            pytest.fail(f"response does not match schema {schema_name}: {exc.message} at {list(exc.absolute_path)}")


@pytest.fixture(scope="session")
def check(spec):
    return Check(spec)


@pytest.fixture(scope="session")
def auth(spec):
    if not spec.api_key_header:
        return {}
    return {spec.api_key_header: os.getenv("REGENERIX_API_KEY", "")}


@pytest.fixture
def api(spec):
    target = os.getenv("REGENERIX_INPROCESS_APP")
    if target:
        from fastapi.testclient import TestClient  # in-process: fast, and lets mutation testing swap code

        module, _, attr = target.partition(":")
        obj = getattr(importlib.import_module(module), attr or "app")
        app = obj() if callable(obj) and not hasattr(obj, "router") else obj
        with TestClient(app) as client:
            _reset(client, spec)
            yield client
    else:
        import httpx

        with httpx.Client(base_url=os.environ["REGENERIX_BASE_URL"], timeout=15) as client:
            _reset(client, spec)
            yield client


def _reset(client, spec) -> None:
    op = spec.reset_op
    if op is not None:
        r = client.request(op.method, op.path)
        if r.status_code >= 400:
            pytest.fail(f"reset operation {op.operation_id} failed with {r.status_code}")


# ---------------------------------------------------------------------------- UI


@pytest.fixture(scope="session")
def _browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture(scope="session")
def _locators(request):
    path = _env_path("REGENERIX_LOCATORS", Path(str(request.config.rootpath)) / "locators.json")
    if not path.exists():
        pytest.fail(f"locators file not found: {path} (set REGENERIX_LOCATORS to an absolute path)")
    return json.loads(path.read_text(encoding="utf-8"))


def _chooser():
    provider = os.getenv("REGENERIX_HEAL_LLM")
    if not provider:
        return None
    from ..config import get_settings
    from ..llm import make_llm
    from ..llm.tasks import choose_candidate

    llm = make_llm(provider, get_settings())
    return (lambda fp, cands: choose_candidate(llm, fp, cands)) if llm else None


@pytest.fixture
def ui(request, _browser, _locators, spec):
    import httpx

    base_url = os.environ["REGENERIX_BASE_URL"]
    if spec.reset_op is not None:
        httpx.request(spec.reset_op.method, base_url.rstrip("/") + spec.reset_op.path, timeout=10)
    context = _browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    smart = SmartUI(
        page,
        base_url,
        _locators,
        _RECORDER,
        request.node.nodeid,
        threshold=float(os.getenv("REGENERIX_HEAL_THRESHOLD", "0.62")),
        margin=float(os.getenv("REGENERIX_HEAL_MARGIN", "0.08")),
        chooser=_chooser(),
        healing=os.getenv("REGENERIX_HEALING", "1") != "0",
    )
    yield smart
    if getattr(request.node, "_regenerix_failed", False):
        shots = Path(str(request.config.rootpath)) / ".regenerix" / "screenshots"
        shots.mkdir(parents=True, exist_ok=True)
        name = re.sub(r"[^\w.-]+", "_", request.node.name)[:120]
        try:
            page.screenshot(path=str(shots / f"{name}.png"), full_page=True)
        except Exception:  # noqa: S110 - a screenshot must never mask the real failure
            pass
    context.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call":
        _RECORDER.outcomes[item.nodeid] = rep.outcome
        if rep.failed:
            item._regenerix_failed = True
    elif rep.failed:
        _RECORDER.outcomes[item.nodeid] = "failed"


def pytest_sessionfinish(session, exitstatus):
    out = os.getenv("REGENERIX_HEALS_OUT")
    if _RECORDER.events or out:
        path = Path(out) if out else Path(str(session.config.rootpath)) / ".regenerix" / "heals.json"
        _RECORDER.write(path)
