# Model approach and evaluation

This document explains which "models" Regenerix uses, why none of them is trained or fine-tuned, how each one is
constrained, and how the output is evaluated. All numbers come from `runs/demo` (offline rules mode, ClaimDesk) and
can be reproduced with `make demo && make heal`.

## 1. Summary

| Component | Kind of model | Trained? | How it is kept honest |
|---|---|---|---|
| API test generator (`gen_api.py`) | Deterministic rules over the OpenAPI spec | No model | Every test traces to a spec line (example, constraint, security scheme, link) |
| UI test compiler (`gen_ui.py`) | Deterministic Gherkin compiler with a small step vocabulary | No model | Ambiguous targets are refused, not guessed |
| LLM tasks (`llm/tasks.py`) | Pre-trained LLM (Claude, OpenAI or a local model), used through prompts | **No fine-tuning** | Static validator → pytest collection → must pass on the real app |
| Locator healer (`healing/fingerprint.py`) | Weighted similarity model plus a decision rule (threshold and margin) | **Hand-set weights**, no training data | Heals are accepted only when a passing test proves them |

## 2. Why nothing is trained

This was a deliberate choice, not a missing step:

1. **No labelled data exists for this task.** Training a test generator would need many pairs of (spec, good tests).
   Training a healer would need many (old element, redesigned page, correct element) triples. Neither dataset exists
   for a new app, and building one would take far longer than the system itself.
2. **The output can be checked by running it.** A generated test either collects, runs and passes on the real app, or
   it does not. Mutation testing then measures how many bugs it catches. Execution is a stronger check than any
   training loss, so the effort goes into checking output rather than training a model to produce it.
3. **Rules win where the spec is precise.** Examples, schema constraints, security schemes and links are turned into
   tests by rules: free, reproducible and explainable. The LLM is only used for the gaps (free-form scenarios,
   business rules written in prose, tests that kill surviving mutants, failure triage).
4. **The LLM can be swapped.** All model access goes through one small interface (`llm/base.py`). Claude, OpenAI and any
   OpenAI-compatible local server (Ollama, vLLM) work without code changes, and tests use a scripted fake.

## 3. The LLM component

### Tasks and how each output is accepted

| Task | Input | Output | Accepted only if |
|---|---|---|---|
| `write_story_tests` | Gherkin scenarios the compiler could not handle, plus the locator catalogue | Playwright UI tests | Passes the validator, uses only known locator keys, collects |
| `write_rule_tests` | Spec description and acceptance criteria | Business-rule API tests | Passes the validator, collects, runs |
| `triage_failure` | A failing LLM test plus the failure message | `app_defect` or `test_error` with a fix | A fix is re-validated and must define the same test; repairs are capped by `REGENERIX_MAX_REPAIRS` |
| `kill_mutants` | Surviving mutants (diff and context) | API tests aimed at them | **Must pass on the real code**; otherwise dropped as wrong behaviour |
| `choose_candidate` | Top 5 heal candidates | One candidate or none | Only among the given candidates; still has to be proven by a passing test |

### Prompt design

- **One contract for all code-writing prompts** (`FIXTURES_DOC`): the allowed fixtures, imports and markers, relative
  URLs only, and exactly one fenced code block in the reply. Model output is parsed with `extract_code` /
  `extract_json`, which tolerate code fences and surrounding prose.
- **Prompts are versioned** (`PROMPT_VERSION`), and the version is written into every generated suite's
  `manifest.json`, so a result can be traced back to the prompt that produced it.
- **Deterministic where the API allows it:** `temperature=0` for OpenAI-compatible models. Current Claude models reject
  non-default sampling parameters, so none are sent to them.
- **Bounded context:** the spec summary is capped (operations and description length), so large specs cannot blow up
  token usage.

### Guardrails (`validate.py`)

LLM code is treated as untrusted input. Before it runs, the validator parses it as Python (AST) and rejects:

- imports outside an allowlist, `eval` / `exec` / `open`, and dunder access
- fixtures that do not exist, absolute URLs, and locator keys that are not in the catalogue

Rejected code goes back to the LLM once with the reason. A file that still fails to collect is quarantined, so the
rest of the suite keeps running. Generated suites always run in subprocesses.

### Errors and cost

- Provider calls are retried 3 times with exponential backoff. Authentication and bad-request errors are not retried.
  All failures become a single `LLMError` type.
- A missing API key fails early with a clear message (`ProviderNotConfigured`), both in the CLI (exit code 2) and the
  dashboard (HTTP 422).
- Every call is metered per agent (`UsageMeter`). Token counts appear in `report.json` and as the Prometheus metric
  `regenerix_llm_tokens_total`.

## 4. The locator-healing model

When a selector stops matching, every element on the page is scored against the fingerprint recorded at generation time.

**Features and weights** (normalised over the signals the old element actually had):

| Signal | Weight | Signal | Weight |
|---|---|---|---|
| visible text | 0.22 | section (heading it sits under) | 0.15 |
| label | 0.22 | name attribute | 0.10 |
| test id | 0.20 | placeholder | 0.06 |
| aria-label | 0.20 | rank within section | 0.06 |
| id | 0.15 | classes, input type | 0.04 each |

The role must match (a button never heals to a link). A +0.20 bonus applies when the element was, and still is, the
only one of its role in its section. The weights are set by hand: user-facing signals (text, label, aria-label) weigh
more than implementation details (classes), because they change less in a redesign.

**Decision rule:** accept a heal only if the best score is ≥ **0.62** *and* beats the runner-up by ≥ **0.08**. Both are
configurable (`REGENERIX_HEAL_THRESHOLD`, `REGENERIX_HEAL_MARGIN`). The margin matters as much as the threshold: when
two candidates look alike, the test fails instead of clicking the wrong one.

**Observed scores on the v1 → v2 redesign:**

| Locator key | Change in v2 | Best score | Runner-up | Result |
|---|---|---|---|---|
| category_select, claims_table, claim_result_region | id changed | 1.00 | ≤ 0.12 | healed, written back |
| withdraw_button | button text "Withdraw" → "Withdraw claim" | 1.00 | 0.16 | healed, written back |
| submit_claim_button | test id renamed | 0.87 | 0.06 | healed, written back |
| incident_date_input, claim_policy_number_input, description_input, amount_input | ids renamed | 0.72–0.86 | ≤ 0.40 | healed, written back |
| policy_number_input | test id removed | 0.83 | 0.29 | healed but **not written back**: the tests that used it failed later (on "Look up") |
| look_up_button | "Look up" → "Search" | 0.50 | | **refused** (offline); the LLM tie-breaker can decide |
| filter_by_status_select | element removed | 0.14 | | **refused**, which is correct: a real regression must fail |

The 0.62 threshold sits between the lowest correct heal (0.72) and the highest refused one (0.50). The two refusals
are the cases the threshold must catch.

**Write-back rule:** a heal goes into `locators.json` only if at least one passing test used it, no attempt for that
key failed, and all tests agreed on the same new selector. The previous selector is kept in history for rollback.

## 5. How the output is evaluated

The baseline is the **hand-written suite** shipped with ClaimDesk (`sut/tests_handwritten`). Both suites run against
the same app with the same tooling.

| Metric | How it is measured | Why it matters |
|---|---|---|
| Line and branch coverage | `coverage.py` over the app, API tests in-process and UI tests against a live server, combined | Necessary, but not enough: coverage shows code ran, not that bugs would be caught |
| **Mutation score** | 46 AST mutants (comparison, arithmetic, boolean, constant and constraint-keyword swaps); each one runs in a temporary copy of the app; % detected | The main quality measure: how many injected bugs the suite catches |
| Mutants killed only by one suite | Per-mutant comparison of the two suites | Shows whether the generated suite *adds* to the hand-written one |
| Defect detection | A planted spec deviation (`description` minLength 10, the app accepts 9 characters) | A test generator must find real bugs, not just pass |
| Healing effectiveness | UI tests passing on the redesigned UI (v2): healing off, healing on, hand-written | Shows what healing rescues |
| False-heal safety | A removed element must be refused, not healed | Healing must never hide a regression |
| Cost | LLM calls and tokens per agent | Keeps LLM mode affordable |

**Results (rules mode, no LLM):**

| | Generated | Hand-written |
|---|---|---|
| Tests (API / UI) | 58 (50 / 8) | 12 (9 / 3) |
| Line / branch coverage | 97.3% / 88.9% | 88.0% / 50.0% |
| Mutation score | **67.4%** (31 of 46) | 34.8% |
| Mutants killed only by this suite | 16 | 1 |
| Planted defect found | yes | no |
| UI tests passing on v2 | 0 / 8 without healing, **5 / 8 with healing** | 0 / 3 |
| Removed element healed by mistake | no | |

**Continuous evaluation:** CI runs the full pipeline and the heal on every push, and **fails the build** if the
generated suite stops out-scoring the hand-written one, the planted defect is missed, healing stops rescuing tests,
or the removed element gets healed. On a running instance, the same gates are Prometheus alerts
(`monitoring/prometheus/alerts.yml`).

## 6. Limitations

- **One benchmark app and one redesign.** The heal weights and threshold were checked against ClaimDesk v1 → v2 only.
  They may be fitted too closely to it. A set of redesigns held out from tuning is the next step for a fair
  estimate.
- **The planted defect is known in advance.** It shows the triage logic works, but not how often real defects are
  found in other apps.
- **Equivalent mutants** (for example `round(x, 2)` → `round(x, 3)` on whole-rupee amounts) count as survivors, so the
  mutation score is a lower bound. They are listed in the report for review.
- **UI tests are not mutation-tested**, because each mutant would need a server restart. UI tests count toward
  coverage only.
- **LLM mode is not fully deterministic.** Its tests are only kept after they pass, but two LLM runs can produce
  different suites. Rules mode is deterministic.

## 7. Re-running and tuning

```bash
make demo                                   # generate, run, compare, mutation-test → runs/demo/report.md
make heal                                   # v2 redesign: healing off vs on, write proven heals back
REGENERIX_HEAL_THRESHOLD=0.55 make heal     # try a looser threshold: more heals, more risk
python -m regenerix run sut --provider anthropic   # LLM mode: adds story, rule and mutant-killing tests
```

Each run writes `report.json` with every metric above, plus `timings_s` and `llm_usage`, so two configurations can be
compared directly.
