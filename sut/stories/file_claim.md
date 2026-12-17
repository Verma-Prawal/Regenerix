# Story: File a claim

As a policyholder, I want to file a claim online so that I get an estimate of my payout straight away.

## Acceptance criteria
- A claim on an active policy is submitted and shows the estimated payout (amount minus deductible).
- Claims above ₹50,000 go to manual review instead of being submitted directly.
- Claims on a lapsed policy are refused with a clear message.
- All fields are required; the form tells me what is missing.

```gherkin
Feature: File a claim

  Scenario: Small claim is submitted with a payout estimate
    Given I open the app
    When I fill "Claim policy number" with "POL-1001"
    And I fill "Amount" with "2500"
    And I fill "Incident date" with "2026-06-01"
    And I select "auto" from "Category"
    And I fill "Description" with "Rear bumper damaged in a parking lot"
    And I click "Submit claim"
    Then "Claim result" should contain "submitted"
    And "Claim result" should contain "₹2,000"
    And "Claims table" should contain "POL-1001"

  Scenario: Large claim goes to manual review
    Given I open the app
    When I fill "Claim policy number" with "POL-1001"
    And I fill "Amount" with "75000"
    And I fill "Incident date" with "2026-05-20"
    And I select "home" from "Category"
    And I fill "Description" with "Kitchen fire damaged cabinets and appliances"
    And I click "Submit claim"
    Then "Claim result" should contain "under_review"

  Scenario: Lapsed policy is refused
    Given I open the app
    When I fill "Claim policy number" with "POL-2001"
    And I fill "Amount" with "1200"
    And I fill "Incident date" with "2026-06-01"
    And I fill "Description" with "Side mirror broken by a passing truck"
    And I click "Submit claim"
    Then "Claim result" should contain "not active"

  Scenario: Missing fields are reported
    Given I open the app
    When I fill "Claim policy number" with "POL-1001"
    And I click "Submit claim"
    Then "Claim result" should contain "Please fill in"
    And "Claim result" should contain "description"

  Scenario: A claim exactly at the review threshold is not sent to review
    Given I open the app
    When I file a claim for exactly ₹50,000 on policy POL-1001
    Then the claim is submitted, not sent to manual review
```
