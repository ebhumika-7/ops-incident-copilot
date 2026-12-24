import json
import time

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.sim.world import build_world

KEY = {"X-API-Key": "test-key"}
INCIDENT = build_world().incidents[4]


@pytest.fixture
def no_lifespan(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-key")
    return TestClient(app)


@pytest.fixture
def client(db_url, monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-key")
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "llm_model", "")
    with TestClient(app, headers=KEY) as client:
        yield client


def events(response) -> list[tuple[str, dict]]:
    parsed = []
    for block in response.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        parsed.append((fields["event"], json.loads(fields["data"])))
    return parsed


def test_api_key_is_required(no_lifespan, monkeypatch):
    assert no_lifespan.get("/incidents").status_code == 401
    assert no_lifespan.get("/incidents", headers={"X-API-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(settings, "api_key", "")
    assert no_lifespan.get("/incidents", headers={"X-API-Key": ""}).status_code == 503
    assert no_lifespan.get("/health").status_code == 200


def test_web_page_is_public_but_holds_no_data(no_lifespan):
    page = no_lifespan.get("/")
    assert page.status_code == 200 and "Ops Incident Copilot" in page.text
    for name in ("app.js", "style.css", "icon.svg"):
        assert name in page.text and no_lifespan.get(f"/{name}").status_code == 200
    assert no_lifespan.get("/../config.py").status_code == 404


def test_every_endpoint_but_health_is_protected(no_lifespan):
    some_id = "00000000-0000-0000-0000-000000000000"
    for path, methods in no_lifespan.get("/openapi.json").json()["paths"].items():
        if path.startswith("/health"):
            continue
        for method in methods:
            url = path.replace("{incident_id}", some_id).replace("{run_id}", some_id)
            url = url.replace("{approval_id}", some_id)
            assert no_lifespan.request(method, url).status_code == 401, (method, path)


@pytest.mark.db
def test_full_flow_over_http(client):
    assert client.get("/health/db").json()["pgvector"]
    created = client.post(
        "/incidents",
        json={
            "title": INCIDENT.title,
            "severity": "sev1",
            "window_start": INCIDENT.window_start.isoformat(),
            "window_end": INCIDENT.window_end.isoformat(),
        },
    )
    assert created.status_code == 201
    incident_id = created.json()["id"]

    def listed():
        return next(row for row in client.get("/incidents").json() if row["id"] == incident_id)

    assert listed()["run_status"] is None
    signals = client.get(f"/incidents/{incident_id}/signals").json()
    assert len(signals["metrics"]) == 6 and signals["deployments"]
    points = signals["metrics"]["error_rate_pct"]["api-gateway"]
    assert 30 <= len(points) <= 201 and points[-1][1] > 5 * points[0][1]
    assert signals["start"] <= points[0][0] and points[-1][0] <= signals["end"]

    started = client.post(f"/incidents/{incident_id}/diagnose")
    assert started.status_code == 202
    run_id = started.json()["run_id"]

    stream = events(client.get(f"/runs/{run_id}/events"))
    kinds = [kind for kind, _ in stream]
    assert kinds.count("status") == 1 and kinds[-1] == "status" and len(kinds) > 10
    assert stream[-1][1]["status"] == "awaiting_approval"
    resumed = events(client.get(f"/runs/{run_id}/events", headers={"Last-Event-ID": "10"}))
    assert resumed[0][1]["seq"] == 11
    assert client.post(f"/incidents/{incident_id}/diagnose").status_code == 409

    approval_id = stream[-1][1]["approval_id"]
    assert approval_id in {row["id"] for row in client.get("/approvals").json()}
    body = {"decision": "approved", "decided_by": "tester"}
    assert client.post(f"/approvals/{approval_id}", json=body).status_code == 200
    assert client.post(f"/approvals/{approval_id}", json=body).status_code == 409
    for _ in range(100):
        run = client.get(f"/runs/{run_id}").json()
        if run["status"] != "running":
            break
        time.sleep(0.05)
    assert run["status"] == "completed" and run["result"]["executed"]
    assert (listed()["run_status"], listed()["decision"]) == ("completed", "approved")
    trace = client.get(f"/incidents/{incident_id}/trace").json()["runs"][0]
    assert {"supervisor", "log_analyst", "human", "executor"} <= {
        s["agent"] for s in trace["steps"]
    }


@pytest.mark.db
def test_bad_requests(client):
    missing = "00000000-0000-0000-0000-000000000000"
    for method, path in (
        ("GET", f"/incidents/{missing}"),
        ("GET", f"/incidents/{missing}/trace"),
        ("GET", f"/incidents/{missing}/signals"),
        ("POST", f"/incidents/{missing}/diagnose"),
        ("GET", f"/runs/{missing}/events"),
    ):
        assert client.request(method, path).status_code == 404, path
    body = {"decision": "approved", "decided_by": "x"}
    assert client.post(f"/approvals/{missing}", json=body).status_code == 404
    assert client.post(f"/approvals/{missing}", json={"decision": "maybe"}).status_code == 422
    backwards = {
        "title": "x",
        "window_start": "2026-03-02T10:00:00Z",
        "window_end": "2026-03-02T09:00:00Z",
    }
    assert client.post("/incidents", json=backwards).status_code == 422
