# Requirements and how each is checked

## Must

| # | Requirement | How it's checked | Automated proof |
|---|---|---|---|
| M1 | Read an OpenAPI 3 spec and generate REST API tests | ClaimDesk spec → 50 tests across examples, constraints, security, links and smoke; every file compiles and collects | `test_gen_api.py`, `test_spec_and_stories.py` |
| M2 | Read user stories and generate Playwright UI tests | 8 of 9 Gherkin scenarios compile to UI tests that pass on UI v1; the free-form one is reported as unresolved (rules) or written by the LLM | `test_ui_and_healing.py::test_compile_scenario_and_unresolved`, CI e2e |
| M3 | When a UI change breaks a locator, the test repairs itself | On UI v2: 0/8 generated UI tests pass with healing off, 5/8 with healing on. Accepted heals are written to `locators.json`, after which the suite passes with healing disabled | `test_dom_scan_and_heal_in_browser`, `test_apply_heals_rules`, CI quality gate |
| M4 | Healing must not hide real regressions | The removed status filter is refused (score 0.14) and its test fails | `test_heal_refuses_when_element_is_gone`, CI quality gate |
| M5 | Show mutation score and coverage against hand-written tests | `report.json` / dashboard show both suites' line %, branch % and mutation score, plus mutants killed by only one suite | CI quality gate (generated > hand-written) |

## Should

| # | Requirement | How it's checked | Automated proof |
|---|---|---|---|
| S1 | Find real defects, not just pass | The spec says `description` minLength 10; the app accepts 9 characters. Reported as a spec violation with evidence `assert 201 == 422` | `test_pipeline.py::test_llm_generation_validation_triage_and_repair`, CI gate |
| S2 | LLM output is never trusted blindly | Code with `import os`, absolute URLs, unknown fixtures or locator keys is rejected and the LLM is asked again | `test_validate_and_mutation.py::test_rejects_unsafe_or_invalid_code` |
| S3 | Wrong LLM tests are fixed or removed, never forced through | A test with a wrong expectation is triaged as `test_error`, fixed, re-validated and re-run green | `test_pipeline.py` |
| S4 | Use mutation results to improve the suite | Surviving mutants → LLM tests; a test that fails on the real code is dropped; survivors are re-tested and the score rises | `test_pipeline.py::test_mutation_hardening_keeps_only_tests_that_pass_on_real_code` |
| S5 | Works offline | `--provider rules` runs the whole pipeline without any key | CI e2e job |
| S6 | Dashboard | Start runs, watch the agent log, compare suites, run the heal on v2, browse and download the suite | `test_dashboard.py`, manual demo |

## Could

| # | Requirement | How it's checked |
|---|---|---|
| C1 | LLM tie-breaker for low-confidence heals | `--heal-llm anthropic` (or the dashboard checkbox): "Look up" → "Search" goes to the LLM instead of failing |
| C2 | Any OpenAPI/FastAPI-style app, not just ClaimDesk | Everything app-specific lives in `regenerix.yaml` |
| C3 | Local models | `OPENAI_BASE_URL` with Ollama or vLLM |
| C4 | One-command deployment | `docker compose up` starts the dashboard, Prometheus and Grafana |
| C5 | Monitoring | `/metrics`, a provisioned Grafana dashboard and Prometheus alert rules mirroring the CI gates ([Monitoring](MONITORING.md)) |
