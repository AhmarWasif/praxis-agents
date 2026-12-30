"""Smoke test for the health-check endpoint.

Uses FastAPI's TestClient, which drives the app in-process (no running
server required). This establishes the testing pattern the rest of the
project will build on.
"""

from fastapi.testclient import TestClient

from praxis.main import app

client = TestClient(app)


def test_health_returns_ok() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
