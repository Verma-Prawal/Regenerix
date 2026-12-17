"""Business rules for claims. This module is the main mutation-testing target."""

from __future__ import annotations

from datetime import date

REVIEW_THRESHOLD = 50_000  # claims above this amount need manual review
LATE_CLAIM_DAYS = 365  # claims for incidents older than this are rejected
SMALL_HEALTH_CLAIM = 5_000  # health claims up to this amount have the deductible waived


class DomainError(Exception):
    status = 400
    code = "DOMAIN_ERROR"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class PolicyNotFound(DomainError):
    status = 404
    code = "POLICY_NOT_FOUND"


class PolicyLapsed(DomainError):
    status = 409
    code = "POLICY_LAPSED"


class ClaimNotFound(DomainError):
    status = 404
    code = "CLAIM_NOT_FOUND"


class InvalidTransition(DomainError):
    status = 409
    code = "INVALID_TRANSITION"


class LateClaim(DomainError):
    status = 422
    code = "LATE_CLAIM"


class FutureIncident(DomainError):
    status = 422
    code = "FUTURE_INCIDENT"


def effective_deductible(category: str, amount: float, deductible: float) -> float:
    if category == "health" and amount <= SMALL_HEALTH_CLAIM:
        return 0.0
    return deductible


def payout_estimate(amount: float, deductible: float, coverage_limit: float) -> float:
    payout = amount - deductible
    if payout < 0:
        payout = 0.0
    if payout > coverage_limit:
        payout = coverage_limit
    return round(payout, 2)


def initial_status(amount: float) -> str:
    if amount > REVIEW_THRESHOLD:
        return "under_review"
    return "submitted"


def check_incident_date(incident: date, today: date) -> None:
    if incident > today:
        raise FutureIncident("Incident date cannot be in the future")
    if (today - incident).days > LATE_CLAIM_DAYS:
        raise LateClaim(f"Claims must be filed within {LATE_CLAIM_DAYS} days of the incident")


def check_policy_active(status: str) -> None:
    if status != "active":
        raise PolicyLapsed("Policy is not active")


def next_status(current: str, action: str) -> str:
    if action == "withdraw":
        if current != "submitted":
            raise InvalidTransition(f"Only submitted claims can be withdrawn (claim is {current})")
        return "withdrawn"
    if action == "approve":
        if current != "under_review":
            raise InvalidTransition(f"Only claims under review can be approved (claim is {current})")
        return "approved"
    raise InvalidTransition(f"Unknown action {action}")
