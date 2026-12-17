# Architecture

## Components

```mermaid
flowchart TB
    subgraph Inputs
        SPEC[openapi.yaml]
        STORIES[stories/*.md with Gherkin]
        CFG[regenerix.yaml]
    end
    subgraph Agent["regenerix (LangGraph pipeline)"]
        LOAD[spec.py / stories.py] --> EXP[explorer.py + healing/dom.js]
        EXP --> GEN[gen_api.py / gen_ui.py]
        GEN --> LLMGEN[llm/tasks.py + validate.py]
        LLMGEN --> REN[render.py]
        REN --> RUN[runner.py]
        RUN --> TRI[triage]
        TRI --> EVAL[evaluate.py + mutation.py]
        EVAL --> HARD[strengthen]
        HARD --> REP[report.py]
    end
    subgraph Runtime["Generated suite at run time"]
        PLUG[runtime/plugin.py: api, auth, check, ui fixtures]
        SMART[healing/smart_ui.py: SmartUI + HealRecorder]
    end
    SUT[(System under test: ClaimDesk API + UI)]
    Inputs --> LOAD
    RUN -->|pytest subprocess| PLUG --> SMART --> SUT
    PLUG -->|in-process TestClient| SUT
    EXP -->|Chromium| SUT
    LLMGEN -.-> LLM[(Claude / OpenAI / local model)]
    HEAL[heal.py] -->|UI v2| SMART
    DASH[api/app.py + web/] --> Agent
    DASH --> HEAL
```

`regenerix` never imports the system under test directly. It reads `regenerix.yaml` to learn how to start the app (for UI tests), how to load it in-process (for fast API tests and mutation testing), which package to mutate, and where the hand-written tests live.

## Pipeline

```mermaid
graph TD;
    __start__([start]) --> load;
    load --> explore;
    explore --> generate;
    generate --> validate;
    validate --> execute;
    execute --> triage;
    triage -.->|a test was repaired and budget left| execute;
    triage -.->|otherwise| evaluate;
    evaluate -.->|LLM mode and mutants survived| strengthen;
    evaluate -.->|otherwise| report;
    strengthen --> report;
    report --> __end__([end]);
```

| Node | LLM | What it does |
|---|---|---|
| load | no | Parses the OpenAPI 3 spec (local `$ref`s resolved) and Markdown stories with Gherkin |
| explore | no | Starts the app, seeds one record through the API so list rows exist, opens it in Chromium, and runs `dom.js` to catalogue every targetable element with a fingerprint |
| generate | optional | Deterministic API tests from the spec and UI tests compiled from Gherkin. The LLM writes UI tests for free-form scenarios and API tests for business rules in the spec description and acceptance criteria |
| validate | no | AST checks on LLM code (imports, builtins, fixtures, relative URLs, known locator keys), then `pytest --collect-only` on the whole suite |
| execute | no | API tests in-process and UI tests against a real server, both under coverage |
| triage | optional | A failing spec-derived test is a **spec violation** (the spec is the source of truth). A failing LLM test is triaged by the LLM: app defect, or test error with a fix (re-validated, then re-run). Otherwise it is quarantined |
| evaluate | no | Runs the hand-written suite the same way, generates AST mutants, and runs both suites' API tests against every mutant |
| strengthen | yes | Sends surviving mutants (diff + function source) to the LLM. New tests are kept only if they **pass on the real code**, then the survivors are re-tested |
| report | no | `report.json` and `report.md` |

## Test generation sources

| Origin | Source in the spec or story | Example |
|---|---|---|
| `spec-example` | named request example + same-named response example | `smallClaim` → 201, `payout_estimate == 2000` |
| `spec-constraint` | `minimum`, `maximum`, `minLength`, `maxLength`, `pattern`, `enum`, `format`, `type`, `required`. Only generated if the operation documents 400 or 422 | description of 9 characters → 422 |
| `spec-security` | `security` + documented 401 | no `X-API-Key` → 401 |
| `spec-link` | response `links` (+ optional `x-expect`) | create `largeClaim`, then approve → 200 |
| `spec-smoke` | operations without examples | `GET /health` → 200 + schema |
| `story` | Gherkin in the step vocabulary below | fill, click, expect text |
| `llm-story`, `llm-api`, `llm-mutant` | LLM, validated | boundary at exactly ₹50,000 |

Step vocabulary compiled without an LLM: `I open the app`, `I fill "<target>" with "<value>"`, `I enter "<value>" into "<target>"`, `I select "<value>" from "<target>"`, `I click "<target>"`, `"<target>" should contain "<text>"`, `"<target>" should not contain "<text>"`, `I should see "<text>"`. Targets are matched by visible text, label, aria-label or placeholder. A missing or **ambiguous** target leaves the scenario unresolved rather than guessing.

## Self-healing

```mermaid
sequenceDiagram
    participant T as Generated test
    participant S as SmartUI
    participant P as Page (Chromium)
    participant R as HealRecorder
    T->>S: ui.click("submit_claim_button")
    S->>S: locators.json → selector + fingerprint
    S->>P: wait for [data-testid="submit-claim"] (3 s)
    P-->>S: not found
    S->>P: evaluate dom.js (all candidates)
    S->>S: score each candidate against the fingerprint
    alt best ≥ 0.62 and beats runner-up by ≥ 0.08
        S->>P: rebuild a stable selector, check it is unique
        S->>R: heal event (old, new, score)
        S-->>T: locator → test continues
    else low confidence and an LLM tie-breaker is configured
        S->>S: LLM picks one of the top 5 candidates, or none
    else
        S->>R: refused event
        S-->>T: LocatorNotFound (with the 3 closest candidates)
    end
    Note over R: session end → heals.json with each test's outcome
    Note over R: heal --accept → write heals proven by a passing test into locators.json (history kept)
```

**Fingerprint signals and weights:** test id 0.20, id 0.15, text 0.22, label 0.22, aria-label 0.20, placeholder 0.06, name 0.10, section 0.15, classes 0.04, type 0.04, rank in section 0.06. The total is normalised over the signals the old element actually had. The role must match (a button never heals to a link). A bonus of 0.20 applies when the element was, and still is, the only one of its role in its section.

**Why it refuses:** in the v2 demo, the status filter was removed. Its best candidate scored 0.14, so the test fails, which is correct. "Look up" was renamed to "Search" and scored 0.50: structurally right, but the wording changed meaning, so without an LLM it is refused rather than guessed.

**Acceptance rule (`apply_heals`):** a heal is written back only if at least one passing test used it, no heal attempt for that key failed, and every test agreed on the same new selector.

## Mutation testing

- Operators: comparison swaps (`<`↔`<=`, `==`↔`!=`, ...), arithmetic swaps, number +1, `and`↔`or`, removing `not`, string literals in comparisons and returns, and constraint keywords (`ge=`, `le=`, `max_length=`, `status_code=`). Docstrings, f-strings and excluded functions (test-support routes) are skipped.
- Each mutant copies the app package into a temp dir that goes first on `PYTHONPATH`, then runs the suite's API tests in-process with `-x`, a timeout and 2 workers. The original source is never touched.
- Exit code 1 means killed, 0 or 5 means survived, 124 means timeout (counts as killed), anything else means error (the app crashed, so the mutant was detected).
- Tests that fail on the unchanged app are deselected so they cannot "kill" mutants.
- The UI tests are not mutation-tested (each run would need a server restart). They count toward coverage.

## Run folder (data model)

```mermaid
erDiagram
    RUN ||--|| SUITE : contains
    RUN ||--o{ EVENT : logs
    RUN ||--o| REPORT : produces
    SUITE ||--o{ TEST_FILE : has
    SUITE ||--|| LOCATORS : uses
    REPORT ||--o{ HEAL_RUN : appends
    RUN { string id "12 hex chars" string status "queued|running|completed|failed" string heal_status json options }
    EVENT { int line "polling cursor" string stage string level string message }
    SUITE { file conftest_py file pytest_ini file manifest_json }
    TEST_FILE { string name "test_api_<tag>.py / test_ui_<story>.py" }
    LOCATORS { string key "logical name" string selector bool multiple json fingerprint json history }
    REPORT { json suites "generated vs handwritten" json defects json mutation json strengthen json tests json llm_usage }
    HEAL_RUN { string ui_version json healing_on json healing_off json handwritten json heals int accepted }
```

`runs/<id>/` holds `run.json`, `events.jsonl`, `inventory.json`, `suite/`, `work/` (junit, coverage and heal files) and `report.{json,md}`. The generated suite is an ordinary pytest project. It only needs `regenerix` installed (for the fixtures) and four environment variables.

## Trust boundaries

| Input | Risk | Control |
|---|---|---|
| LLM-written tests | arbitrary code execution | AST allowlist (imports, no `eval`/`open`/dunders, fixtures only, relative URLs, known locator keys), then collection, then must pass on the real app (strengthen) or be triaged |
| LLM triage verdict | weakening a correct test | the prompt forbids it, the fix is re-validated and re-run, and spec-derived tests are never "repaired": their failures are reported as defects |
| LLM heal choice | clicking the wrong element | only consulted below threshold, picks from the top 5 scored candidates, and the result must be unique |
| Dashboard input | path traversal, abuse | project chosen from a server-side allowlist; run ids `^[0-9a-f]{12}$`; file names must be in the listing; one heavy run at a time; `APP_API_KEY` for LLM runs |
