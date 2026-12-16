"""UI server + mock core: every Contract endpoint, and the demo story end to end."""

import importlib

import pytest
from fastapi.testclient import TestClient

from ui import mock_core

PR1 = "01K9Q3V7M2X8T4R6N0B5C1D2E3"
PR2 = "01K9R8W2H5J7K3M9P4Q6S1T0V8"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("USE_MOCK", "1")
    monkeypatch.setattr(mock_core, "STATE_FILE", tmp_path / "mock_state.json")
    from ui import server
    server = importlib.reload(server)
    return TestClient(server.app)


def review(client, checkpoint, memory=True):
    decisions = client.get(f"/api/extract/{checkpoint}").json()
    r = client.post("/api/check", json={"decisions": decisions, "memory": memory})
    assert r.status_code == 200
    return {v["id"]: v for v in r.json()}


def test_page_and_prs(client):
    assert "Signoff" in client.get("/").text
    prs = client.get("/api/prs").json()
    assert [p["pr_id"] for p in prs] == [1, 2]
    assert "fixture" not in prs[0]


def test_pr1_verdicts_match_demo_story(client):
    v = review(client, PR1)
    assert {k: x["verdict"] for k, x in v.items()} == {
        "PR1-D1": "cleared", "PR1-D2": "cleared", "PR1-D3": "cleared",
        "PR1-D4": "conflict", "PR1-D5": "new", "PR1-D6": "new"}
    assert [e["id"] for e in v["PR1-D4"]["evidence"]] == ["INC-104", "STD-2"]
    assert v["PR1-D4"]["snyk"]["severity"] == "high"


def test_memory_off_makes_everything_new(client):
    v = review(client, PR1, memory=False)
    assert all(x["verdict"] == "new" and not x["evidence"] for x in v.values())


def test_signoff_becomes_precedent_for_pr2_and_survives_restart(client, tmp_path, monkeypatch):
    assert review(client, PR2)["PR2-D3"]["verdict"] == "new"
    for d in ("PR1-D5", "PR1-D6"):
        r = client.post("/api/sign_off", json={"pr_id": 1, "decision_id": d, "reviewer": "Priya"})
        assert r.status_code == 200 and r.json()["precedent_id"].startswith("P-")

    # "Restart": fresh server module, same state file on disk.
    from ui import server
    restarted = TestClient(importlib.reload(server).app)
    v = review(restarted, PR2)
    assert v["PR2-D3"]["verdict"] == "cleared" and v["PR2-D4"]["verdict"] == "cleared"
    assert v["PR2-D3"]["evidence"][0]["type"] == "precedent"

    audit = restarted.get("/api/audit/1").json()
    assert [a["id"] for a in audit["human_approved"]] == ["PR1-D5", "PR1-D6"]
    assert [b["id"] for b in audit["blocked"]] == ["PR1-D4"]
    assert restarted.get("/api/metrics").json()["auto_cleared_pct"] > 0


def test_graph_and_ask(client):
    g = client.get("/api/graph/PR1-D4").json()
    assert {"INC-104", "STD-2", "TCK-311"} <= {n["id"] for n in g["nodes"]}
    a = client.post("/api/ask", json={"question": "Why was the rate limiter blocked?"}).json()
    assert any(s["id"] == "INC-104" for s in a["sources"])


def test_errors_are_readable_json(client):
    r = client.get("/api/extract/not-a-checkpoint")
    assert r.status_code == 400 and "checkpoint" in r.json()["error"].lower()
    r = client.post("/api/sign_off", json={"pr_id": 2, "decision_id": "PR1-D5", "reviewer": "Priya"})
    assert r.status_code == 400 and "PR #2" in r.json()["error"]
    # like the real backend: only "new" decisions can be signed off, and reviewer names are restricted
    r = client.post("/api/sign_off", json={"pr_id": 1, "decision_id": "PR1-D4", "reviewer": "Priya"})
    assert r.status_code == 400 and "Only 'new'" in r.json()["error"]
    r = client.post("/api/sign_off", json={"pr_id": 1, "decision_id": "PR1-D5", "reviewer": "<b>x</b>"})
    assert r.status_code == 400 and "reviewer" in r.json()["error"].lower()
    assert client.get("/api/graph/../../etc").status_code in (404, 422)


def test_memory_endpoint_on_mock():
    from fastapi.testclient import TestClient

    from ui.server import app

    r = TestClient(app).get("/api/memory")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 11 and set(body["datasets"]) == {"incidents", "tickets", "standards", "signoffs", "checkpoints"}
