"""Prometheus metrics for the dashboard: HTTP traffic, run lifecycle, and the quality numbers each run produces.

Exposed at GET /metrics (Prometheus text format). Labels are kept to small, fixed sets (route templates,
provider ids, stage names), never run ids or user input, so series counts stay bounded.
"""

from __future__ import annotations

from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, Info, disable_created_metrics, generate_latest

from . import __version__

disable_created_metrics()  # drop the *_created series; Grafana never needs them

# Runs take minutes (browser + mutation testing); requests take milliseconds.
_RUN_BUCKETS = (10, 30, 60, 120, 180, 300, 450, 600, 900, 1200, 1800, 3600)
_STAGE_BUCKETS = (0.1, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120, 300, 600, 1200)

BUILD = Info("regenerix_build", "Regenerix build information")
BUILD.info({"version": __version__})

HTTP_REQUESTS = Counter("regenerix_http_requests_total", "Dashboard HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram("regenerix_http_request_duration_seconds", "Dashboard HTTP request latency", ["method", "route"])

RUNS_STARTED = Counter("regenerix_runs_started_total", "Pipeline runs accepted by the dashboard", ["provider"])
RUNS_FINISHED = Counter("regenerix_runs_finished_total", "Pipeline runs that finished", ["provider", "status"])
RUNS_REJECTED = Counter("regenerix_runs_rejected_total", "Run requests refused", ["reason"])
RUNS_IN_PROGRESS = Gauge("regenerix_runs_in_progress", "Pipeline runs currently executing")
RUN_DURATION = Histogram("regenerix_run_duration_seconds", "Wall-clock time of a pipeline run", ["provider", "status"],
                         buckets=_RUN_BUCKETS)  # fmt: skip
STAGE_DURATION = Histogram("regenerix_stage_duration_seconds", "Time spent in each pipeline stage", ["stage"],
                           buckets=_STAGE_BUCKETS)  # fmt: skip

TESTS_GENERATED = Counter("regenerix_tests_generated_total", "Tests in generated suites (not quarantined)", ["kind", "origin"])
DEFECTS_FOUND = Counter("regenerix_defects_found_total", "Suspected app defects reported by runs", ["verdict"])
MUTANTS = Counter("regenerix_mutants_total", "Mutants evaluated, by suite and outcome", ["suite", "outcome"])

MUTATION_SCORE = Gauge("regenerix_last_mutation_score_percent", "Mutation score of the last completed run", ["suite"])
LINE_COVERAGE = Gauge("regenerix_last_line_coverage_percent", "Line coverage of the last completed run", ["suite"])
BRANCH_COVERAGE = Gauge("regenerix_last_branch_coverage_percent", "Branch coverage of the last completed run", ["suite"])
SUITE_TESTS = Gauge("regenerix_last_suite_tests", "Tests in each suite of the last completed run", ["suite", "outcome"])

LLM_CALLS = Counter("regenerix_llm_calls_total", "LLM calls made by pipeline agents", ["provider", "agent"])
LLM_TOKENS = Counter("regenerix_llm_tokens_total", "LLM tokens used", ["provider", "direction"])

HEALS_FINISHED = Counter("regenerix_heal_runs_total", "Self-healing runs that finished", ["ui_version", "status"])
HEAL_DURATION = Histogram("regenerix_heal_duration_seconds", "Wall-clock time of a self-healing run", ["ui_version"],
                          buckets=_RUN_BUCKETS)  # fmt: skip
LOCATORS = Counter("regenerix_locators_total", "Broken locators seen during healing, by outcome", ["outcome"])
HEAL_PASSED = Gauge("regenerix_last_heal_ui_tests_passed", "UI tests passing on the redesigned UI in the last heal run", ["mode"])
HEAL_TOTAL = Gauge("regenerix_last_heal_ui_tests_total", "UI tests run on the redesigned UI in the last heal run", ["mode"])


def render() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST


def _set(gauge: Gauge, value: Any, **labels: str) -> None:
    if isinstance(value, (int, float)):
        gauge.labels(**labels).set(value)


def observe_report(report: dict[str, Any] | None, provider: str) -> None:
    """Record the quality numbers of a finished run. Tolerates partial reports."""
    if not isinstance(report, dict):
        return
    for stage, seconds in (report.get("timings_s") or {}).items():
        if isinstance(seconds, (int, float)):
            STAGE_DURATION.labels(stage=stage).observe(seconds)
    for name, s in (report.get("suites") or {}).items():
        _set(MUTATION_SCORE, s.get("mutation_score"), suite=name)
        _set(LINE_COVERAGE, s.get("line_coverage"), suite=name)
        _set(BRANCH_COVERAGE, s.get("branch_coverage"), suite=name)
        _set(SUITE_TESTS, s.get("passed"), suite=name, outcome="passed")
        _set(SUITE_TESTS, s.get("failed"), suite=name, outcome="failed")
    for t in report.get("tests") or []:
        if t.get("status") != "quarantined":
            TESTS_GENERATED.labels(kind=t.get("kind", "unknown"), origin=t.get("origin", "unknown")).inc()
    for d in report.get("defects") or []:
        DEFECTS_FOUND.labels(verdict=d.get("verdict", "unknown")).inc()
    for m in (report.get("mutation") or {}).get("mutants") or []:
        for suite in ("generated", "handwritten"):
            if m.get(suite):
                MUTANTS.labels(suite=suite, outcome=m[suite]).inc()
    usage = report.get("llm_usage") or {}
    if usage.get("calls"):
        LLM_TOKENS.labels(provider=provider, direction="input").inc(usage.get("input_tokens", 0))
        LLM_TOKENS.labels(provider=provider, direction="output").inc(usage.get("output_tokens", 0))
        for agent, n in (usage.get("by_agent") or {}).items():
            LLM_CALLS.labels(provider=provider, agent=agent).inc(n)


def observe_heal(result: dict[str, Any] | None) -> None:
    if not isinstance(result, dict):
        return
    for mode in ("healing_off", "healing_on", "handwritten"):
        block = result.get(mode) or {}
        _set(HEAL_PASSED, block.get("passed"), mode=mode)
        _set(HEAL_TOTAL, block.get("total"), mode=mode)
    for h in result.get("heals") or []:
        if not h.get("new_selector"):
            outcome = "refused"
        elif h.get("accepted"):
            outcome = "healed_accepted"
        else:
            outcome = "healed"
        LOCATORS.labels(outcome=outcome).inc()
