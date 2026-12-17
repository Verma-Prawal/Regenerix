"""ClaimDesk HTTP API and UI.

Environment:
  CLAIMDESK_API_KEY     key required for write operations (default: demo-key)
  CLAIMDESK_TODAY       fixed "today" (YYYY-MM-DD) so date rules are reproducible in tests
  CLAIMDESK_UI_VERSION  v1 (default) or v2 (a redesigned UI used to demo self-healing tests)
  CLAIMDESK_TEST_MODE   1 enables POST /api/test/reset
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from . import domain
from .store import Store

HERE = Path(__file__).parent
SPEC_PATH = HERE.parent / "openapi.yaml"


class ClaimIn(BaseModel):
    policy_number: str = Field(pattern=r"^POL-\d{4}$")
    amount: float = Field(ge=1, le=1_000_000)
    incident_date: date
    category: Literal["auto", "home", "health"]
    # NOTE: the spec requires minLength 10. This known defect is left in on purpose so the
    # generated spec-based tests have a real bug to find (the hand-written suite misses it).
    description: str = Field(max_length=500)


def _today() -> date:
    fixed = os.getenv("CLAIMDESK_TODAY")
    return date.fromisoformat(fixed) if fixed else date.today()


def create_app() -> FastAPI:
    app = FastAPI(title="ClaimDesk", docs_url=None, redoc_url=None, openapi_url=None)
    store = Store()
    app.state.store = store

    def require_key(x_api_key: str | None) -> None:
        if x_api_key != os.getenv("CLAIMDESK_API_KEY", "demo-key"):
            raise HTTPException(status_code=401, detail="Missing or invalid API key")

    @app.exception_handler(domain.DomainError)
    async def domain_error(_: Request, exc: domain.DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "code": exc.code})

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": "HTTP_ERROR"})

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/openapi.yaml")
    def spec() -> FileResponse:
        return FileResponse(SPEC_PATH, media_type="application/yaml")

    @app.get("/api/policies/{policy_number}")
    def get_policy(policy_number: str) -> dict:
        policy = store.policies.get(policy_number)
        if policy is None:
            raise domain.PolicyNotFound(f"Policy {policy_number} not found")
        return policy

    @app.post("/api/claims", status_code=201)
    def create_claim(claim: ClaimIn, x_api_key: str | None = Header(default=None)) -> dict:
        require_key(x_api_key)
        policy = store.policies.get(claim.policy_number)
        if policy is None:
            raise domain.PolicyNotFound(f"Policy {claim.policy_number} not found")
        domain.check_policy_active(policy["status"])
        domain.check_incident_date(claim.incident_date, _today())
        deductible = domain.effective_deductible(claim.category, claim.amount, policy["deductible"])
        return store.add_claim(
            {
                "policy_number": claim.policy_number,
                "amount": claim.amount,
                "incident_date": claim.incident_date.isoformat(),
                "category": claim.category,
                "description": claim.description,
                "status": domain.initial_status(claim.amount),
                "payout_estimate": domain.payout_estimate(claim.amount, deductible, policy["coverage_limit"]),
            }
        )

    @app.get("/api/claims")
    def list_claims(status: str | None = None, policy_number: str | None = None) -> dict:
        items = [
            c
            for c in store.claims.values()
            if (status is None or c["status"] == status) and (policy_number is None or c["policy_number"] == policy_number)
        ]
        return {"items": items, "total": len(items)}

    def _claim(claim_id: str) -> dict:
        claim = store.claims.get(claim_id)
        if claim is None:
            raise domain.ClaimNotFound(f"Claim {claim_id} not found")
        return claim

    @app.get("/api/claims/{claim_id}")
    def get_claim(claim_id: str) -> dict:
        return _claim(claim_id)

    @app.delete("/api/claims/{claim_id}", status_code=204)
    def withdraw_claim(claim_id: str, x_api_key: str | None = Header(default=None)) -> Response:
        require_key(x_api_key)
        claim = _claim(claim_id)
        store.update_status(claim_id, domain.next_status(claim["status"], "withdraw"))
        return Response(status_code=204)

    @app.post("/api/claims/{claim_id}/approve")
    def approve_claim(claim_id: str, x_api_key: str | None = Header(default=None)) -> dict:
        require_key(x_api_key)
        claim = _claim(claim_id)
        return store.update_status(claim_id, domain.next_status(claim["status"], "approve"))

    @app.post("/api/test/reset", status_code=204)
    def reset() -> Response:
        if os.getenv("CLAIMDESK_TEST_MODE") != "1":
            raise HTTPException(status_code=404, detail="Not found")
        store.reset()
        return Response(status_code=204)

    @app.get("/")
    def index() -> FileResponse:
        version = os.getenv("CLAIMDESK_UI_VERSION", "v1")
        if version not in ("v1", "v2"):
            version = "v1"
        return FileResponse(HERE / "static" / version / "index.html")

    @app.get("/static/{name}")
    def static(name: str) -> FileResponse:
        if name not in ("app.js", "style.css"):
            raise HTTPException(status_code=404, detail="Not found")
        return FileResponse(HERE / "static" / name)

    return app


app = create_app()
