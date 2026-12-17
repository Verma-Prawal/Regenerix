# Story: Manage claims

As a policyholder, I want to see my claims and withdraw one I filed by mistake.

## Acceptance criteria
- Submitted claims can be withdrawn from the claims list; claims under review cannot.
- The claims list can be filtered by status.

```gherkin
Feature: Manage claims

  Scenario: Withdraw a submitted claim
    Given I open the app
    When I fill "Claim policy number" with "POL-1001"
    And I fill "Amount" with "2500"
    And I fill "Incident date" with "2026-06-01"
    And I fill "Description" with "Rear bumper damaged in a parking lot"
    And I click "Submit claim"
    Then "Claims table" should contain "submitted"
    When I click "Withdraw"
    Then "Claims table" should contain "withdrawn"

  Scenario: Filter claims by status
    Given I open the app
    When I fill "Claim policy number" with "POL-1001"
    And I fill "Amount" with "75000"
    And I fill "Incident date" with "2026-05-20"
    And I fill "Description" with "Kitchen fire damaged cabinets and appliances"
    And I click "Submit claim"
    Then "Claims table" should contain "under_review"
    When I select "submitted" from "Filter by status"
    Then "Claims table" should not contain "under_review"
```
