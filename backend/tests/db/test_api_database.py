"""API, queue and worker together on the real database. Free: fake model."""

import os

import pytest
from fastapi.testclient import TestClient

from praxis.api import routes
from praxis.api.routes import RunTerms, _open_store, run_terms
from praxis.main import create_app
from praxis.tools.issues import issue_catalog
from praxis.worker import StopRequest, work
from praxis.workflow.validation import PlatformCaps
from tests.db.crash_lab import PIN, SCOPE, ScriptedModel, scripted_tools
from tests.tools.scripts import ERROR_CODE, TRIAGE_INPUT, triage_config

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

# The raw-run endpoint these tests use exists only in developer mode.
app = create_app(developer=True)
TOKEN = "t" * 40


@pytest.fixture
def api(database, monkeypatch):
    """The real API, pointed at the throwaway schema and the fake model."""
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    monkeypatch.setattr(routes, "database_settings", lambda: database)
    app.dependency_overrides[run_terms] = lambda: RunTerms(
        PIN, SCOPE, issue_catalog(), PlatformCaps()
    )
    yield TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    app.dependency_overrides.clear()


class LastRun(ScriptedModel):
    """Asks the worker to stop once the final role is reached."""

    def __init__(self, stop):
        super().__init__()
        self._stop = stop

    def complete(self, request):
        self._stop.requested = request.role.id == "triage_writer"
        return super().complete(request)


def test_run_from_request_to_result(api, conn) -> None:
    reply = api.post(
        "/runs", json={"workflow": triage_config(), "input": TRIAGE_INPUT}
    )
    assert reply.status_code == 202, reply.text
    run_id = reply.json()["run_id"]
    queued = api.get(f"/runs/{run_id}").json()
    assert (queued["status"], queued["result"]) == ("queued", None)
    seen = api.get(f"/runs/{run_id}/events").json()["events"]
    assert [e["type"] for e in seen] == ["run_queued"]

    stop = StopRequest()
    work(conn, LastRun(stop), scripted_tools(), stop)

    done = api.get(f"/runs/{run_id}").json()
    assert (done["status"], done["failure"]) == ("succeeded", None)
    assert done["result"]["output"]["error_code"] == ERROR_CODE
    assert done["snapshot_id"] == queued["snapshot_id"]
    assert done["created_at"] == queued["created_at"]
    assert done["updated_at"] > queued["updated_at"]
    later = api.get(f"/runs/{run_id}/events?after=1").json()["events"]
    assert [e["sequence"] for e in later] == list(range(2, len(later) + 2))
    assert (later[0]["type"], later[-1]["type"]) == (
        "run_started",
        "run_succeeded",
    )


def test_refused_request_saves_nothing(api, conn) -> None:
    def rows():
        return [
            conn.execute(f"select count(*) from {table}").fetchone()[0]
            for table in ("workflow_snapshots", "runs", "run_events", "jobs")
        ]

    before = rows()
    reply = api.post("/runs", json={"workflow": triage_config(), "input": {}})
    assert reply.status_code == 422
    assert rows() == before
    missing = "/runs/00000000-0000-0000-0000-000000000000"
    assert api.get(missing).status_code == 404


def test_store_opener_uses_the_configured_schema(api, database) -> None:
    with _open_store() as store:
        (schema,) = store._conn.execute("select current_schema()").fetchone()
    assert schema == database.schema_name
