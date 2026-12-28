import json

import pytest
from fastapi.testclient import TestClient

from orchestrator.receiver import create_app


def payload(alertname="PodContainerWaiting"):
    return {
        "version": "4",
        "status": "firing",
        "alerts": [{"labels": {"alertname": alertname}}],
    }


def test_valid_alert_is_saved(tmp_path):
    response = TestClient(create_app(tmp_path)).post("/alerts", json=payload())

    assert response.status_code == 200
    [saved] = list(tmp_path.iterdir())
    assert saved.name.endswith("-PodContainerWaiting.json")
    content = json.loads(saved.read_text(encoding="utf-8"))
    assert content["payload"] == payload()
    assert content["received_at"].endswith("+00:00")


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'{"foo": 1}',
        b'{"alerts": "x"}',
        b'{"alerts": []}',
        b'{"alerts": ["x"]}',
        b'{"alerts": [{"labels": "x"}]}',
        b'{"alerts": [{"labels": {"alertname": "A"}}, 5]}',
        b'{"alerts": [{"labels": {"alertname": "A"}}, {"labels": []}]}',
        b"[" * 200_000,
    ],
)
def test_invalid_body_is_rejected(tmp_path, body):
    response = TestClient(create_app(tmp_path)).post("/alerts", content=body)

    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_oversized_body_is_rejected(tmp_path):
    response = TestClient(create_app(tmp_path)).post("/alerts", content=b"x" * (1_048_576 + 1))

    assert response.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_alertname_cannot_escape_directory(tmp_path):
    alerts_dir = tmp_path / "alerts"
    response = TestClient(create_app(alerts_dir)).post("/alerts", json=payload("../../evil"))

    assert response.status_code == 200
    assert [p.name for p in tmp_path.iterdir()] == ["alerts"]
    [saved] = list(alerts_dir.iterdir())
    assert ".." not in saved.name
    assert saved.name.endswith("-evil.json")


def test_healthz(tmp_path):
    response = TestClient(create_app(tmp_path)).get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
