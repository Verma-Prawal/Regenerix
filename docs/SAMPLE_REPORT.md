# Regenerix report: ClaimDesk

Spec: ClaimDesk API 1.2.0 (8 operations) · provider: rules · 2026-12-13T09:15:50+00:00

## Generated vs hand-written

| Metric | Generated | Hand-written |
|---|---|---|
| Tests (API / UI) | 58 (50 / 8) | 12 (9 / 3) |
| Passing on the unchanged app | 57/58 | 12/12 |
| Line coverage | 97.3% | 88.0% |
| Branch coverage | 88.9% | 50.0% |
| Mutation score (API tests) | 67.4% | 34.8% |

Mutants killed only by the generated suite: **16** · only by the hand-written suite: **1**

## Suspected defects

- **createClaim: description shorter than 10 characters is rejected** (spec violation): assert 201 == 422

## Scenarios not automated

- file_claim#a_claim_exactly_at_the_review_threshold_is_not_sent_to_review: step "When I file a claim for exactly ₹50,000 on policy POL-1001" is not in the step vocabulary

## Surviving mutants (15)

- `domain-001` claimdesk/domain.py:7 50000 -> 50001: `REVIEW_THRESHOLD = 50000` → `REVIEW_THRESHOLD = 50001`
- `domain-002` claimdesk/domain.py:8 365 -> 366: `LATE_CLAIM_DAYS = 365` → `LATE_CLAIM_DAYS = 366`
- `domain-003` claimdesk/domain.py:9 5000 -> 5001: `SMALL_HEALTH_CLAIM = 5000` → `SMALL_HEALTH_CLAIM = 5001`
- `domain-004` claimdesk/domain.py:13 400 -> 401: `status = 400` → `status = 401`
- `domain-013` claimdesk/domain.py:59 Lt -> LtE: `if payout < 0:` → `if payout <= 0:`
- `domain-014` claimdesk/domain.py:61 Gt -> GtE: `if payout > coverage_limit:` → `if payout >= coverage_limit:`
- `domain-015` claimdesk/domain.py:67 Gt -> GtE: `if amount > REVIEW_THRESHOLD:` → `if amount >= REVIEW_THRESHOLD:`
- `domain-017` claimdesk/domain.py:73 Gt -> GtE: `if incident > today:` → `if incident >= today:`
- `domain-018` claimdesk/domain.py:75 Gt -> GtE: `if (today - incident).days > LATE_CLAIM_DAYS:` → `if (today - incident).days >= LATE_CLAIM_DAYS:`
- `domain-023` claimdesk/domain.py:52 LtE -> Lt: `if category == 'health' and amount <= SMALL_HEALTH_CLAIM:` → `if category == 'health' and amount < SMALL_HEALTH_CLAIM:`
- `domain-025` claimdesk/domain.py:59 0 -> 1: `if payout < 0:` → `if payout < 1:`
- `domain-026` claimdesk/domain.py:60 0.0 -> 1.0: `payout = 0.0` → `payout = 1.0`
- `domain-027` claimdesk/domain.py:63 2 -> 3: `return round(payout, 2)` → `return round(payout, 3)`
- `domain-032` claimdesk/domain.py:88 'withdrawn' -> 'XX': `return 'withdrawn'` → `return 'XX'`
- `app-005` claimdesk/app.py:115 status_code=204 -> 205: `@app.delete('/api/claims/{claim_id}', status_code=204)` → `@app.delete('/api/claims/{claim_id}', status_code=205)`

## Self-healing run on UI v2

Generated UI tests: 5/8 passed with healing, 0/8 without; hand-written UI tests: 0/3.

- `amount_input`: `#claim-amount` → `#fc-amount` (0.72, fingerprint; accepted)
- `category_select`: `#claim-category` → `#fc-category` (1.00, fingerprint; accepted)
- `claim_policy_number_input`: `#claim-policy` → `#fc-policy` (0.78, fingerprint; accepted)
- `claim_result_region`: `#claim-result` → `#claim-feedback` (1.00, fingerprint; accepted)
- `claims_table`: `#claims-table` → `#claims-grid` (1.00, fingerprint; accepted)
- `description_input`: `#claim-description` → `#fc-notes` (0.78, fingerprint; accepted)
- `incident_date_input`: `#claim-date` → `#fc-date` (0.86, fingerprint; accepted)
- `policy_number_input`: `[data-testid="lookup-policy-input"]` → `#policy-search` (0.83, fingerprint)
- `submit_claim_button`: `[data-testid="submit-claim"]` → `[data-testid="file-claim"]` (0.87, fingerprint; accepted)
- `withdraw_button`: `role=button[name="Withdraw"]` → `role=button[name="Withdraw claim"]` (1.00, fingerprint; accepted)
- `filter_by_status_select`: `#status-filter` → `refused` (0.14, failed)
- `look_up_button`: `[data-testid="lookup-button"]` → `refused` (0.50, failed)

LLM usage: 0 calls, 0 tokens.
