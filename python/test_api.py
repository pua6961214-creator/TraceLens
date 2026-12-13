"""HTTP contract tests with a disposable database and no model servers."""
from fastapi.testclient import TestClient
import pytest

import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("TL_MYSQL_HOST", raising=False)
    monkeypatch.setenv("TL_EMBED_URL", "")
    monkeypatch.setattr(app.pilot, "ready", lambda _: False)
    monkeypatch.setattr(app.repair, "ready", lambda: False)
    with TestClient(app.create_app(tmp_path)) as http:
        yield http


def test_offline_workbench_and_replay(client):
    health = client.get("/api/health").json()
    assert health["storage"] == "SQLite" and not health["pilot"] and not health["repair"]
    assert "TraceLens" in client.get("/").text
    body = client.get("/api/samples").json()[0]
    headers = {"Idempotency-Key": "test-python"}
    def submit(payload):
        return client.post("/api/jobs?mode=rules", headers=headers, json=payload)
    job = submit(body).json()
    assert job["id"] == submit(body).json()["id"]
    assert submit(dict(body, log="another")).status_code == 409
    url = "/api/jobs/" + job["id"]
    stream = client.get(url + "/events")
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert client.get(url).json()["status"] == "SUCCEEDED"
    history = client.get(url + "/history").json()
    assert history[-1]["name"] == "done"
    last = str(history[-1]["seq"])
    assert client.get(url + "/events", headers={"Last-Event-ID": last}).content == b""
    assert client.post(url + "/cancel").status_code == 409


def test_fail_closed_inputs_and_broker(client):
    sample = {"title": "sample", "log": "print(2)", "tests": "2"}
    for change in [{"log": "  "}, {"unknown": True}, {"title": 3}]:
        assert client.post("/api/jobs", json=dict(sample, **change)).status_code == 400
    assert client.post("/api/jobs?mode=repair", json=sample).status_code == 503
    assert client.post("/api/jobs?mode=repair", json=dict(sample, diff="bad")).status_code == 400
    assert client.post("/api/jobs?mode=unknown", json=sample).status_code == 400
    assert client.post("/api/jobs", content=b"x" * 2097153).status_code == 413
    assert client.get("/api/jobs").json() == []
