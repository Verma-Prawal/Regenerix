# Monitoring: Prometheus + Grafana

`docker compose up --build` starts the whole stack:

| Service | URL | What it is |
|---|---|---|
| Regenerix | http://localhost:8000 | Dashboard, agent and Chromium. Metrics at `/metrics` |
| Prometheus | http://localhost:9090 | Scrapes Regenerix every 15 s, evaluates the alert rules (`/alerts`) |
| Grafana | http://localhost:3000 | **Regenerix · Overview** dashboard is the home page. Anonymous read-only view; `admin` / `admin` to edit (change in `.env`) |

Start a run in the dashboard, trigger "Run on UI v2", and the Grafana panels fill in.

```
monitoring/
  prometheus/prometheus.yml           scrape config
  prometheus/alerts.yml               alert rules (availability, pipeline health, quality gates)
  grafana/provisioning/               datasource + dashboard provider (no clicking in the UI)
  grafana/dashboards/regenerix.json   the dashboard, provisioned read-only
```

## What is measured

The dashboard process exports metrics with `prometheus_client` (`regenerix/metrics.py`). Labels use small fixed
sets (route templates, provider ids, stage names), never run ids or user input, so the number of series stays bounded.

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `regenerix_runs_started_total` | counter | provider | Runs accepted |
| `regenerix_runs_finished_total` | counter | provider, status | Runs completed or failed |
| `regenerix_runs_rejected_total` | counter | reason | `busy`, `unauthorized`, `provider_not_configured`, `unknown_project` |
| `regenerix_runs_in_progress` | gauge | | Runs executing now |
| `regenerix_run_duration_seconds` | histogram | provider, status | Wall-clock time per run |
| `regenerix_stage_duration_seconds` | histogram | stage | load, explore, generate, validate, execute, triage, evaluate, strengthen, report |
| `regenerix_last_mutation_score_percent` | gauge | suite | Generated vs hand-written, last completed run |
| `regenerix_last_line_coverage_percent`, `..._branch_coverage_percent` | gauge | suite | Coverage, last completed run |
| `regenerix_last_suite_tests` | gauge | suite, outcome | Passed / failed tests |
| `regenerix_tests_generated_total` | counter | kind, origin | Tests written, by origin (`spec-example`, `spec-constraint`, `spec-link`, `spec-security`, `spec-smoke`, `story`, `llm-*`) |
| `regenerix_mutants_total` | counter | suite, outcome | Mutants killed / survived / timeout / error |
| `regenerix_defects_found_total` | counter | verdict | Spec violations and LLM-triaged defects |
| `regenerix_llm_calls_total` | counter | provider, agent | Calls by story_writer, rule_writer, triage, mutant_killer |
| `regenerix_llm_tokens_total` | counter | provider, direction | Input / output tokens |
| `regenerix_heal_runs_total`, `regenerix_heal_duration_seconds` | counter, histogram | ui_version (, status) | Self-healing runs |
| `regenerix_locators_total` | counter | outcome | `healed_accepted` (proven, written back), `healed`, `refused` |
| `regenerix_last_heal_ui_tests_passed` / `_total` | gauge | mode | UI tests passing on the redesigned UI: healing off, on, hand-written |
| `regenerix_http_requests_total`, `regenerix_http_request_duration_seconds` | counter, histogram | method, route (, status) | Dashboard API traffic |
| `process_*`, `python_*` | | | Memory, CPU, GC of the dashboard process (from `prometheus_client`) |

Process metrics cover the dashboard process only. pytest, Chromium and mutant runs are child processes.

## Alerts (`monitoring/prometheus/alerts.yml`)

| Alert | Fires when |
|---|---|
| `RegenerixDown` | `/metrics` cannot be scraped for 1 minute |
| `RegenerixHigh5xxRate` | More than 5% of requests return 5xx for 5 minutes |
| `RegenerixApiSlow` | p95 API latency above 1 s for 10 minutes |
| `RegenerixRunsFailing` | 2 or more failed runs in an hour |
| `RegenerixRunStuck` | A run has been executing for over 45 minutes |
| `GeneratedSuiteBelowHandwritten` | The generated suite no longer out-scores the hand-written one on mutation score |
| `SelfHealingRescuesNothing` | Healing on passes no more UI tests than healing off |
| `HighLlmTokenBurn` | More than 2 M LLM tokens in an hour |

The two quality alerts are the same gates CI enforces, evaluated continuously on a running instance. The rules show
in Prometheus under **Alerts**. To get notifications, add an Alertmanager service and an `alerting:` block to
`prometheus.yml`.

## Securing `/metrics`

On a public deployment, set `METRICS_TOKEN`. `/metrics` then requires `Authorization: Bearer <token>`. Put the same
token in a file, mount it into the Prometheus container, and uncomment the `authorization` block in `prometheus.yml`.
Set `GRAFANA_ANONYMOUS=false` and a real `GRAFANA_ADMIN_PASSWORD`.

## Checks

```bash
make check-monitoring   # compose config, promtool check config + rules, dashboard JSON
```

CI runs the same checks (job `monitoring`). The `docker` job also asserts that `/metrics` reports the completed run
and heal from its smoke test.
