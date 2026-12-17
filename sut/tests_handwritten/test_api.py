import pytest

HEADERS = {"X-API-Key": "demo-key"}
CLAIM = {
    "policy_number": "POL-1001",
    "amount": 2500,
    "incident_date": "2026-06-01",
    "category": "auto",
    "description": "Rear bumper damaged in a parking lot",
}


@pytest.mark.api
def test_health(api):
    assert api.get("/health").json() == {"status": "ok"}


@pytest.mark.api
def test_get_policy(api):
    r = api.get("/api/policies/POL-1001")
    assert r.status_code == 200
    assert r.json()["holder"] == "Asha Rao"


@pytest.mark.api
def test_unknown_policy(api):
    assert api.get("/api/policies/POL-9999").status_code == 404


@pytest.mark.api
def test_create_claim(api):
    r = api.post("/api/claims", json=CLAIM, headers=HEADERS)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "submitted"
    assert body["payout_estimate"] == 2000


@pytest.mark.api
def test_create_claim_requires_key(api):
    assert api.post("/api/claims", json=CLAIM).status_code == 401


@pytest.mark.api
def test_get_created_claim(api):
    created = api.post("/api/claims", json=CLAIM, headers=HEADERS).json()
    r = api.get(f"/api/claims/{created['id']}")
    assert r.status_code == 200
    assert r.json()["amount"] == 2500


@pytest.mark.api
def test_list_claims(api):
    api.post("/api/claims", json=CLAIM, headers=HEADERS)
    r = api.get("/api/claims")
    assert r.json()["total"] == 1


@pytest.mark.api
def test_withdraw_claim(api):
    created = api.post("/api/claims", json=CLAIM, headers=HEADERS).json()
    assert api.delete(f"/api/claims/{created['id']}", headers=HEADERS).status_code == 204
    assert api.get(f"/api/claims/{created['id']}").json()["status"] == "withdrawn"


@pytest.mark.api
def test_invalid_amount(api):
    r = api.post("/api/claims", json={**CLAIM, "amount": 0}, headers=HEADERS)
    assert r.status_code == 422
