"""CLI error handling, LLM provider selection and retries, Prometheus metrics, heal input checks."""

from __future__ import annotations

import pytest

from regenerix import metrics
from regenerix.cli import main
from regenerix.config import Settings
from regenerix.heal import run_heal
from regenerix.llm import ProviderNotConfigured, available_providers, make_llm
from regenerix.llm import providers as prov
from regenerix.llm.base import LLMError, LLMResponse

from .conftest import SUT

# ------------------------------------------------------------------ CLI


def test_cli_graph_prints_mermaid(capsys):
    assert main(["graph"]) == 0
    out = capsys.readouterr().out
    assert "load" in out and "strengthen" in out


def test_cli_rejects_missing_project_folder(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["run", str(tmp_path / "nope")])
    assert exc.value.code == 2
    assert "project folder not found" in capsys.readouterr().err


def test_cli_rejects_folder_that_is_not_a_run(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["heal", str(tmp_path)])
    assert exc.value.code == 2
    assert "not a run folder" in capsys.readouterr().err


def test_cli_reports_config_errors_without_traceback(tmp_path, monkeypatch, capsys):
    """A project folder without regenerix.yaml, or an LLM provider without a key, is one readable line, exit 2."""
    monkeypatch.setenv("REGENERIX_RUNS_DIR", str(tmp_path / "runs"))
    assert main(["run", str(tmp_path), "--no-ui", "--no-mutation"]) == 2
    assert capsys.readouterr().err.startswith("error: ")

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["run", str(SUT), "--provider", "anthropic", "--out", str(tmp_path / "r")]) == 2
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err


def test_bad_numeric_setting_names_the_variable(monkeypatch):
    monkeypatch.setenv("REGENERIX_HEAL_THRESHOLD", "high")
    with pytest.raises(ValueError, match="REGENERIX_HEAL_THRESHOLD must be a number"):
        Settings()


# ------------------------------------------------------------------ LLM providers


def test_provider_selection(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    s = Settings()
    assert make_llm("rules", s) is None
    with pytest.raises(ProviderNotConfigured, match="ANTHROPIC_API_KEY"):
        make_llm("anthropic", s)
    with pytest.raises(ProviderNotConfigured, match="OPENAI_API_KEY"):
        make_llm("openai", s)
    with pytest.raises(ProviderNotConfigured, match="Unknown provider"):
        make_llm("skynet", s)
    assert {p["id"]: p["available"] for p in available_providers()} == {"rules": True, "anthropic": False, "openai": False}


def test_retries_transient_errors_then_succeeds(monkeypatch):
    monkeypatch.setattr(prov.time, "sleep", lambda s: None)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("network blip")
        return LLMResponse("ok")

    assert prov._with_retries(flaky).text == "ok"
    assert len(calls) == 3


def test_does_not_retry_auth_errors(monkeypatch):
    monkeypatch.setattr(prov.time, "sleep", lambda s: None)

    class AuthenticationError(Exception):
        pass

    calls = []

    def bad_key():
        calls.append(1)
        raise AuthenticationError("invalid x-api-key")

    with pytest.raises(LLMError, match="AuthenticationError: invalid x-api-key"):
        prov._with_retries(bad_key)
    assert len(calls) == 1


def test_gives_up_after_retry_budget(monkeypatch):
    monkeypatch.setattr(prov.time, "sleep", lambda s: None)

    def always_down():
        raise ConnectionError("503")

    with pytest.raises(LLMError, match="ConnectionError"):
        prov._with_retries(always_down)


# ------------------------------------------------------------------ metrics


def _sample(metric: str, **labels: str) -> float | None:
    from prometheus_client import REGISTRY

    return REGISTRY.get_sample_value(metric, labels)


def test_observe_report_records_quality_and_llm_usage():
    before = _sample("regenerix_llm_tokens_total", provider="anthropic", direction="input") or 0
    metrics.observe_report(
        {
            "timings_s": {"execute": 12.5},
            "suites": {
                "generated": {"mutation_score": 81.0, "line_coverage": 96.0, "branch_coverage": 90.0, "passed": 40, "failed": 1},
                "handwritten": {"mutation_score": 35.0, "line_coverage": None},
            },
            "tests": [{"kind": "api", "origin": "spec-example", "status": "passed"}, {"kind": "api", "origin": "llm-api", "status": "quarantined"}],
            "defects": [{"verdict": "spec violation"}],
            "mutation": {"mutants": [{"generated": "killed", "handwritten": "survived"}]},
            "llm_usage": {"calls": 2, "input_tokens": 300, "output_tokens": 50, "by_agent": {"triage": 2}},
        },
        provider="anthropic",
    )  # fmt: skip
    assert _sample("regenerix_last_mutation_score_percent", suite="generated") == 81.0
    assert _sample("regenerix_last_branch_coverage_percent", suite="generated") == 90.0
    assert _sample("regenerix_last_suite_tests", suite="generated", outcome="failed") == 1
    assert _sample("regenerix_llm_tokens_total", provider="anthropic", direction="input") == before + 300
    assert _sample("regenerix_llm_calls_total", provider="anthropic", agent="triage") >= 2
    assert _sample("regenerix_stage_duration_seconds_count", stage="execute") >= 1
    metrics.observe_report(None, provider="rules")  # partial or missing reports never raise


def test_observe_heal_classifies_locators():
    before = {o: _sample("regenerix_locators_total", outcome=o) or 0 for o in ("healed_accepted", "healed", "refused")}
    metrics.observe_heal(
        {
            "healing_off": {"passed": 0, "total": 8},
            "healing_on": {"passed": 5, "total": 8},
            "heals": [
                {"new_selector": "#a", "accepted": True},
                {"new_selector": "#b", "accepted": False},
                {"new_selector": None, "accepted": False},
            ],
        }
    )
    assert _sample("regenerix_last_heal_ui_tests_passed", mode="healing_on") == 5
    for outcome in before:
        assert _sample("regenerix_locators_total", outcome=outcome) == before[outcome] + 1


# ------------------------------------------------------------------ heal input checks


def test_heal_needs_ui_tests(tmp_path, settings):
    (tmp_path / "suite").mkdir()
    with pytest.raises(ValueError, match="no generated UI tests"):
        run_heal(SUT, tmp_path, "v2", accept=False, settings=settings, emit=lambda *a: None)
