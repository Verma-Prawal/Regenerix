"""In-memory data store with seeded policies."""

from __future__ import annotations

import threading
from datetime import UTC, datetime

SEED_POLICIES = {
    "POL-1001": {"policy_number": "POL-1001", "holder": "Asha Rao", "status": "active", "coverage_limit": 100000.0, "deductible": 500.0},
    "POL-1002": {"policy_number": "POL-1002", "holder": "Vikram Shah", "status": "active", "coverage_limit": 20000.0, "deductible": 1000.0},
    "POL-2001": {"policy_number": "POL-2001", "holder": "Neha Iyer", "status": "lapsed", "coverage_limit": 50000.0, "deductible": 750.0},
}  # fmt: skip


class Store:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.policies = {k: dict(v) for k, v in SEED_POLICIES.items()}
            self.claims: dict[str, dict] = {}
            self._seq = 0

    def add_claim(self, claim: dict) -> dict:
        with self._lock:
            self._seq += 1
            claim = {**claim, "id": f"CLM-{self._seq:04d}", "created_at": datetime.now(UTC).isoformat(timespec="seconds")}
            self.claims[claim["id"]] = claim
            return dict(claim)

    def update_status(self, claim_id: str, status: str) -> dict:
        with self._lock:
            self.claims[claim_id]["status"] = status
            return dict(self.claims[claim_id])
