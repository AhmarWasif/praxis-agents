"""The read-only additions for the app, with stores in memory."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from praxis.api import overview
from praxis.api.overview import overview_opener, trace_view
from praxis.db.overview import ProjectSummary, RunSummary
from praxis.db.projects import UnknownProject
from praxis.runtime.state import Rejection, StepTurn
from tests.test_api import app, client, finished, store

NOW = datetime(2026, 12, 30, tzinfo=UTC)
KEY = uuid4()


class Listed:
    def projects(self):
        return (
            ProjectSummary(
                *(KEY, "Support", "Sort tickets.", NOW, 2, True, 3, 2),
                *(False, 4, 1, NOW),
            ),
        )

    def runs(self, project_id):
        if project_id != KEY:
            raise UnknownProject(project_id)
        return (
            RunSummary(
                *(uuid4(), uuid4(), 2, "awaiting_approval", "sandbox"),
                *(3, 2, Decimal("0.0412"), 1, NOW, NOW),
            ),
        )


@pytest.fixture
def listed(store):
    @contextmanager
    def opened():
        yield Listed()

    app.dependency_overrides[overview_opener] = lambda: opened


def test_lists(listed) -> None:
    (project,) = client().get("/projects").json()["projects"]
    assert (project["name"], project["waiting_approvals"]) == ("Support", 1)
    (run,) = client().get(f"/projects/{KEY}/runs").json()["runs"]
    assert (run["version_number"], run["cost_usd"]) == (2, "0.0412")
    for unknown in (uuid4(), "nonsense"):
        reply = client().get(f"/projects/{unknown}/runs")
        assert (reply.status_code, reply.json()) == (404, {"error": "not_found"})


def test_the_server_says_what_it_does_but_no_secret(
    store, monkeypatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("PRAXIS_GITHUB_TOKEN", "github-secret")
    reply = client().get("/server")
    body = reply.json()
    assert body["tool_mode"] == "sandbox"
    writes = {t["id"] for t in body["tools"] if t["effect"] == "write"}
    assert writes == {"github.add_labels", "github.create_comment"}
    assert all(t["requires_approval"] for t in body["tools"] if t["id"] in writes)
    assert body["design_limits"]["max_calls"] == 8
    assert "secret" not in reply.text
    monkeypatch.setenv("PRAXIS_TOOL_MODE", "live")
    monkeypatch.setenv("PRAXIS_GITHUB_REPOSITORY", "octo-org/reading")
    body = client().get("/server").json()
    assert (body["tool_mode"], body["resource"]) == ("live", "octo-org/reading")
    assert {t["effect"] for t in body["tools"]} == {"read"}


def test_trace_shows_handoffs_and_tool_results(finished, store) -> None:
    state = store.load(finished)
    body = client().get(f"/runs/{finished}/trace").json()
    assert [c["id"] for c in body["tool_calls"]] == [
        c.id for c in state.tool_calls
    ]
    assert body["tool_calls"][0]["result"]["value"] == state.tool_calls[0].result
    assert body["handoffs"][0]["from_role"] == state.handoffs[0].from_role
    assert body["workflow"]["name"] == state.config.name
    assert not any(c["arguments"]["cut"] for c in body["tool_calls"])
    reply = client().get(f"/runs/{uuid4()}/trace")
    assert (reply.status_code, reply.json()) == (404, {"error": "no_such_run"})


def test_trace_leaves_out_what_is_private(finished, store) -> None:
    refused = Rejection(code="invalid_findings", message="PRIVATE")
    planted = store.load(finished).model_copy(
        update={
            "step_turns": (
                StepTurn(continuation="PRIVATE", correction=refused),
            ),
            "correction": refused,
        }
    )
    assert "PRIVATE" in planted.model_dump_json()
    assert "PRIVATE" not in trace_view(planted).model_dump_json()


def test_trace_is_limited_in_size(finished, store) -> None:
    state = store.load(finished)
    deep = {"x": "end"}
    for _ in range(20):
        deep = {"x": deep}
    for result in (
        {"body": "x" * 1_000_000},
        {"many": ["y" * 3_000] * 5_000},
        {str(n): "z" for n in range(5_000)},
        deep,
    ):
        call = state.tool_calls[0].model_copy(update={"result": result})
        view = trace_view(state.model_copy(update={"tool_calls": (call,) * 40}))
        assert all(c.result.cut for c in view.tool_calls)
        text = json.dumps(view.model_dump(mode="json", exclude={"workflow"}))
        assert len(text) < 2 * overview.MAX_TOTAL
