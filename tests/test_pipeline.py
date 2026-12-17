"""End-to-end pipeline runs on ClaimDesk with a scripted LLM (no network). API-only for speed;
the browser paths are covered in test_ui_and_healing.py and the CI e2e job."""

from __future__ import annotations

import json

import pytest

from regenerix.pipeline import RunOptions, run_pipeline

from .conftest import SUT, FakeLLM

CLAIM = "{'policy_number': 'POL-1001', 'amount': %s, 'incident_date': '2026-06-01', 'category': 'auto', 'description': 'Rear bumper damaged in a parking lot'}"

UNSAFE = "```python\nimport os\n\ndef test_rules__x(api):\n    os.system('id')\n```"
RULE_TESTS = f'''```python
import pytest


@pytest.mark.api
def test_rules__exactly_threshold_is_submitted(api, auth):
    """A claim of exactly 50,000 is submitted directly"""
    resp = api.request("POST", "/api/claims", json={CLAIM % 50000}, headers=auth)
    assert resp.status_code == 201
    assert resp.json()["status"] == "submitted"


@pytest.mark.api
def test_rules__threshold_wrong_expectation(api, auth):
    """(deliberately wrong) a claim of 50,000 goes to review"""
    resp = api.request("POST", "/api/claims", json={CLAIM % 50000}, headers=auth)
    assert resp.json()["status"] == "under_review"
```'''
FIXED = (
    RULE_TESTS.split("@pytest.mark.api")[2]
    .replace("```", "")
    .replace('"under_review"', '"submitted"')
    .replace("(deliberately wrong) a claim of 50,000 goes to review", "A claim of 50,000 is not sent to review")
)


def triage(system, user):
    return json.dumps({"verdict": "test_error", "reason": "spec says above 50,000, so 50,000 is submitted",
                       "fixed_code": "import pytest\n\n@pytest.mark.api" + FIXED})  # fmt: skip


def test_llm_generation_validation_triage_and_repair(tmp_path, settings):
    replies = iter([UNSAFE, RULE_TESTS])
    llm = FakeLLM(rules=lambda s, u: next(replies), triage=triage)
    opts = RunOptions(provider="fake", include_ui=False, mutation=False, strengthen=False, compare_handwritten=False)
    events = []
    report = run_pipeline(SUT, tmp_path / "run", opts, settings, emit=lambda *e: events.append(e), llm=llm)

    roles = [r for r, _ in llm.calls]
    assert roles.count("rules") == 2  # first answer rejected by the validator (import os), second accepted
    assert "rejected by the validator: import of 'os'" in llm.calls[1][1]
    tests = {t["name"]: t for t in report["tests"]}
    assert tests["test_rules__exactly_threshold_is_submitted"]["status"] == "passed"
    assert tests["test_rules__threshold_wrong_expectation"]["status"] == "passed"  # repaired, then re-run green
    assert [d["ref"] for d in report["defects"]] == ["createClaim"]  # the planted spec violation, nothing else
    assert report["defects"][0]["evidence"] == "assert 201 == 422"
    assert report["llm_usage"]["by_agent"] == {"rule_writer": 2, "triage": 1}
    suite_file = (tmp_path / "run" / "suite" / "test_api_business_rules.py").read_text()
    assert '"under_review"' not in suite_file
    assert any(stage == "triage" for stage, _, _ in events)


@pytest.mark.slow
def test_mutation_hardening_keeps_only_tests_that_pass_on_real_code(tmp_path, settings):
    killers = f'''```python
import pytest


@pytest.mark.api
def test_mutant__fifty_thousand_is_submitted(api, auth):
    """Exactly 50,000 is submitted (kills > -> >=)"""
    assert api.request("POST", "/api/claims", json={CLAIM % 50000}, headers=auth).json()["status"] == "submitted"


@pytest.mark.api
def test_mutant__just_above_threshold_is_reviewed(api, auth):
    """50,001 is reviewed (kills threshold + 1)"""
    assert api.request("POST", "/api/claims", json={CLAIM % 50001}, headers=auth).json()["status"] == "under_review"


@pytest.mark.api
def test_mutant__wrong(api, auth):
    """Wrong on the real code: must be dropped"""
    assert api.request("POST", "/api/claims", json={CLAIM % 10}, headers=auth).json()["status"] == "under_review"
```'''
    llm = FakeLLM(rules=lambda s, u: "```python\nimport pytest\n\n@pytest.mark.api\ndef test_rules__noop(api):\n    \"\"\"health\"\"\"\n    assert api.request('GET', '/health').status_code == 200\n```",
                  mutants=lambda s, u: killers)  # fmt: skip
    opts = RunOptions(provider="fake", include_ui=False, mutation=True, strengthen=True, compare_handwritten=False)
    report = run_pipeline(SUT, tmp_path / "run", opts, settings, emit=lambda *e: None, llm=llm)
    s = report["strengthen"]
    assert s["proposed"] == 3 and s["kept"] == 2
    assert s["newly_killed"] >= 2
    status = {m["id"]: m["generated"] for m in report["mutation"]["mutants"]}
    assert status["domain-015"] != "survived"  # amount > REVIEW_THRESHOLD  ->  >=
    assert status["domain-001"] != "survived"  # REVIEW_THRESHOLD 50000 -> 50001
    quarantined = {t["name"] for t in report["tests"] if t["status"] == "quarantined"}
    assert "test_mutant__wrong" in quarantined
