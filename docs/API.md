# Dashboard API

Base URL `http://localhost:8000`. JSON everywhere. Errors look like `{"detail": "..."}`. OpenAPI docs: `/docs`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | `{"status": "ok", "version": "0.1.0"}` |
| GET | `/api/providers` | which generators are configured |
| GET | `/api/projects` | projects the server may run (server-side allowlist) |
| POST | `/api/runs` | start a run |
| GET | `/api/runs?limit=30` | recent runs with summary (mutation score, defects) |
| GET | `/api/runs/{id}` | run state + full `report` once done |
| GET | `/api/runs/{id}/events?after=<n>` | incremental agent log (`id` is the cursor) |
| POST | `/api/runs/{id}/heal` | re-run UI tests on another UI version |
| GET | `/api/runs/{id}/files` | files of the generated suite |
| GET | `/api/runs/{id}/files/{name}` | one file (text) |
| GET | `/api/runs/{id}/report.md` | Markdown report |
| GET | `/api/runs/{id}/download` | zip of the suite + reports |
| GET | `/metrics` | Prometheus metrics; needs `Authorization: Bearer <METRICS_TOKEN>` if that is set ([Monitoring](MONITORING.md)) |

## POST /api/runs

```json
{"project": "claimdesk", "provider": "anthropic", "include_ui": true, "mutation": true,
 "strengthen": true, "compare_handwritten": true}
```
`202 {"id": "760c28579b8a", "status": "queued"}`

| Status | When |
|---|---|
| 401 | `APP_API_KEY` set, provider is not `rules`, header `X-API-Key` missing or wrong |
| 409 | another run is in progress (runs use a browser and mutation testing, so they run one at a time) |
| 422 | unknown project, unknown provider, or provider without an API key |

## POST /api/runs/{id}/heal

```json
{"ui_version": "v2", "accept": true, "use_llm": false}
```
`202`. Progress appears in the run's events (stage `heal`), and the result is appended to `report.heal_runs`. Returns `409` if the run has not completed, a heal is already running, or the run has no UI tests.

## Report shape (abridged)

```json
{
  "suites": {
    "generated":   {"tests": 58, "api_tests": 50, "ui_tests": 8, "passed": 57, "failed": 1,
                    "line_coverage": 97.3, "branch_coverage": 88.9, "mutation_score": 67.4,
                    "by_origin": {"spec-constraint": 21, "spec-example": 14, "...": 0}},
    "handwritten": {"tests": 12, "line_coverage": 88.0, "branch_coverage": 50.0, "mutation_score": 34.8}
  },
  "defects": [{"title": "createClaim: description shorter than 10 characters is rejected",
               "verdict": "spec violation", "evidence": "assert 201 == 422"}],
  "mutation": {"mutants": [{"id": "domain-015", "original": "if amount > REVIEW_THRESHOLD:",
                            "mutated": "if amount >= REVIEW_THRESHOLD:", "generated": "survived", "handwritten": "survived"}],
               "only_generated_kills": 16, "only_handwritten_kills": 1},
  "strengthen": {"proposed": 9, "kept": 8, "newly_killed": 7},
  "heal_runs": [{"ui_version": "v2", "healing_off": {"passed": 0, "total": 8}, "healing_on": {"passed": 5, "total": 8},
                 "handwritten": {"passed": 0, "total": 3}, "accepted": 9,
                 "heals": [{"key": "submit_claim_button", "old_selector": "[data-testid=\"submit-claim\"]",
                            "new_selector": "[data-testid=\"file-claim\"]", "score": 0.87, "accepted": true}]}],
  "llm_usage": {"calls": 0, "input_tokens": 0, "output_tokens": 0, "by_agent": {}}
}
```
The `strengthen` numbers above only show the format; rules-only runs have no `strengthen` section.
