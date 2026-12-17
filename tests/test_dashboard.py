import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from regenerix.api.app import create_app


def fake_pipeline(project, run_dir, opts, settings, emit):
    emit("load", "info", "loaded")
    suite = run_dir / "suite"
    suite.mkdir(parents=True)
    (suite / "locators.json").write_text("{}")
    (suite / "test_api_claims.py").write_text("def test_x(api): pass\n")
    (suite / ".regenerix").mkdir()
    (run_dir / "report.json").write_text(
        json.dumps({"suites": {"generated": {"mutation_score": 70.0}}, "defects": [], "heal_runs": []})
    )
    (run_dir / "report.md").write_text("# report")
    emit("report", "info", "done")


def fake_heal(project, run_dir, version, accept, settings, emit):
    emit("heal", "info", f"healed on {version} accept={accept}")


class Sync:
    """Executor stand-in that runs jobs inline."""

    def __init__(self, *a, **k):
        pass

    def submit(self, fn, *args):
        fn(*args)

    def shutdown(self, **k):
        pass


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.setattr("regenerix.api.app.ThreadPoolExecutor", Sync)
    with TestClient(create_app(settings, fake_pipeline, fake_heal)) as c:
        yield c


def test_run_lifecycle(client):
    r = client.post("/api/runs", json={"provider": "rules"})
    assert r.status_code == 202
    rid = r.json()["id"]
    run = client.get(f"/api/runs/{rid}").json()
    assert run["status"] == "completed" and run["report"]["suites"]["generated"]["mutation_score"] == 70.0
    assert [e["stage"] for e in client.get(f"/api/runs/{rid}/events").json()] == ["load", "report"]
    assert client.get(f"/api/runs/{rid}/events?after=1").json()[0]["stage"] == "report"
    assert {f["name"] for f in client.get(f"/api/runs/{rid}/files").json()} == {"locators.json", "test_api_claims.py"}
    assert client.get(f"/api/runs/{rid}/files/test_api_claims.py").text.startswith("def test_x")
    assert client.get(f"/api/runs/{rid}/report.md").text == "# report"
    dl = client.get(f"/api/runs/{rid}/download")
    assert dl.status_code == 200 and dl.headers["content-type"] == "application/zip"
    assert client.get("/api/runs").json()[0]["summary"]["mutation_score"] == 70.0

    h = client.post(f"/api/runs/{rid}/heal", json={"ui_version": "v2", "accept": False})
    assert h.status_code == 202
    assert client.get(f"/api/runs/{rid}").json()["heal_status"] == "completed"
    assert client.get(f"/api/runs/{rid}/events").json()[-1]["message"] == "healed on v2 accept=False"


@pytest.mark.parametrize("body,status,msg", [
    ({"project": "../../etc"}, 422, "Unknown project"),
    ({"provider": "skynet"}, 422, None),
    ({"provider": "anthropic"}, 422, "not configured"),
])  # fmt: skip
def test_run_validation(client, monkeypatch, body, status, msg):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = client.post("/api/runs", json=body)
    assert r.status_code == status
    if msg:
        assert msg in r.json()["detail"]


def test_traversal_and_unknown_ids(client):
    rid = client.post("/api/runs", json={}).json()["id"]
    assert client.get(f"/api/runs/{rid}/files/..%2F..%2Freport.json").status_code == 404
    assert client.get(f"/api/runs/{rid}/files/.regenerix").status_code == 404
    assert client.get("/api/runs/../../etc").status_code == 404
    assert client.get("/api/runs/abcdef123456").status_code == 404


def test_llm_runs_need_api_key_when_configured(settings, monkeypatch):
    monkeypatch.setattr("regenerix.api.app.ThreadPoolExecutor", Sync)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    with TestClient(create_app(replace(settings, api_key="s3cret"), fake_pipeline, fake_heal)) as c:
        assert c.post("/api/runs", json={"provider": "anthropic"}).status_code == 401
        assert c.post("/api/runs", json={"provider": "rules"}).status_code == 202  # free mode stays open


def test_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_metrics_endpoint_records_runs_and_heals(client):
    rid = client.post("/api/runs", json={"provider": "rules"}).json()["id"]
    client.post(f"/api/runs/{rid}/heal", json={"ui_version": "v2", "accept": True})
    client.get(f"/api/runs/{rid}")
    r = client.get("/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert 'regenerix_runs_finished_total{provider="rules",status="completed"}' in body
    assert 'regenerix_last_mutation_score_percent{suite="generated"} 70.0' in body
    assert 'regenerix_heal_runs_total{status="completed",ui_version="v2"}' in body
    # Labels use the route template, never the raw run id.
    assert 'route="/api/runs/{run_id}"' in body and rid not in body


def test_metrics_token(settings, monkeypatch):
    monkeypatch.setattr("regenerix.api.app.ThreadPoolExecutor", Sync)
    with TestClient(create_app(replace(settings, metrics_token="tok"), fake_pipeline, fake_heal)) as c:
        assert c.get("/metrics").status_code == 401
        assert c.get("/metrics", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert c.get("/metrics", headers={"Authorization": "Bearer tok"}).status_code == 200
