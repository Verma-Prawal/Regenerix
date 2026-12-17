# Story: Look up a policy

As a customer-service agent, I want to look up a policy by number so that I can confirm its status and coverage.

## Acceptance criteria
- Looking up an active policy shows the holder, status, coverage limit and deductible.
- Looking up an unknown policy says it was not found.

```gherkin
Feature: Policy lookup

  Scenario: Active policy shows coverage
    Given I open the app
    When I fill "Policy number" with "POL-1001"
    And I click "Look up"
    Then "Policy details" should contain "Asha Rao"
    And "Policy details" should contain "active"
    And "Policy details" should contain "₹1,00,000"

  Scenario: Unknown policy is not found
    Given I open the app
    When I fill "Policy number" with "POL-9999"
    And I click "Look up"
    Then "Policy details" should contain "not found"
```
