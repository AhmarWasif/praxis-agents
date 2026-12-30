"""The run API in-process, with an in-memory store."""

import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from praxis import main as server
from praxis.api.routes import _WORKFLOW_NAMES, store_opener
from praxis.api.views import (
    EVENT_FIELDS,
    FAILURE_TEXT,
    TOOL_ERRORS,
    event_view,
    run_view,
)
from praxis.db.store import RunRecord
from praxis.main import create_app
from praxis.runtime.engine import Engine
from praxis.runtime.state import (
    EventType,
    FailureCode,
    RecordedEvent,
    Rejection,
    RunFailure,
    StepTurn,
    transition,
)
from praxis.runtime.store import InMemoryRunStore, StoreError
from praxis.tools.issues import issue_catalog
from tests.db.crash_lab import ScriptedModel, scripted_tools
from tests.tools.scripts import ERROR_CODE, TRIAGE_INPUT, triage_config

# The raw-run endpoint these tests use exists only in developer mode.
app = create_app(developer=True)
TOKEN = "t" * 40
SECRET = "hunter2-planted"
SNAPSHOT = UUID(int=7)
NOW = datetime(2026, 12, 27, tzinfo=UTC)
GOOD = {"workflow": triage_config(), "input": TRIAGE_INPUT}


class Store(InMemoryRunStore):
    def record(self, run_id):
        return RunRecord(self.load(run_id), SNAPSHOT, NOW, NOW)


@pytest.fixture
def store(monkeypatch):
    """No Claude key and no GitHub token: the API must not need them."""
    for name in (
        "ANTHROPIC_API_KEY",
        "PRAXIS_GITHUB_TOKEN",
        "PRAXIS_TOOL_MODE",
        "PRAXIS_MODEL",
        "PRAXIS_MODEL_EFFORT",
        "PRAXIS_MAX_OUTPUT_TOKENS",
        "PRAXIS_MODEL_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    kept = Store()

    @contextmanager
    def opened():
        yield kept

    app.dependency_overrides[store_opener] = lambda: opened
    yield kept
    app.dependency_overrides.clear()


def client(token=TOKEN, host="127.0.0.1", peer="127.0.0.1", **headers):
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return TestClient(
        app,
        base_url=f"http://{host}:8000",
        client=(peer, 50000),
        headers={k.replace("_", "-"): v for k, v in headers.items()},
        raise_server_exceptions=False,
    )


# --- Creating and reading a run ------------------------------------------------------


def test_run_is_queued_and_pinned_by_the_server(store) -> None:
    reply = client().post("/runs", json=GOOD)
    assert reply.status_code == 202
    run_id = reply.json()["run_id"]
    assert reply.json() == {"run_id": run_id, "status": "queued"}
    state = store.load(run_id)
    assert (state.status, state.usage.model_calls) == ("queued", 0)
    assert (state.model_pin.provider, state.model_pin.model) == (
        "anthropic",
        "claude-sonnet-5-6",
    )
    assert state.tool_scope.model_dump() == {
        "mode": "sandbox",
        "resource": "demo",
    }


def test_live_scope_comes_from_the_settings(store, monkeypatch) -> None:
    monkeypatch.setenv("PRAXIS_TOOL_MODE", "live")
    monkeypatch.setenv("PRAXIS_GITHUB_REPOSITORY", "owner/name")
    run_id = client().post("/runs", json=GOOD).json()["run_id"]
    assert store.load(run_id).tool_scope.resource == "owner/name"


@pytest.mark.parametrize("extra", ["tool_scope", "model_pin", "tool_mode"])
def test_caller_cannot_choose_scope_or_model(store, extra) -> None:
    reply = client().post("/runs", json={**GOOD, extra: "live"})
    assert reply.status_code == 422
    assert store._states == {}


@pytest.fixture
def finished(store, caps):
    model, tools = ScriptedModel(), scripted_tools()
    engine = Engine(model, store, tools=tools)
    run_id = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    engine.run(run_id)
    return run_id


def test_finished_run(finished) -> None:
    body = client().get(f"/runs/{finished}").json()
    assert (body["status"], body["failure"]) == ("succeeded", None)
    assert body["result"]["output"]["error_code"] == ERROR_CODE
    assert body["snapshot_id"] == str(SNAPSHOT)
    assert body["usage"]["model_calls"] == 4
    assert body["usage"]["assumed_tokens"] == 0
    # Exactly these; anything new must be added on purpose.
    assert set(body) == {
        *("run_id", "status", "current_role", "snapshot_id", "tool_mode"),
        *("model", "created_at", "updated_at", "usage", "failure", "result"),
    }


def test_events_can_be_polled(finished) -> None:
    events = client().get(f"/runs/{finished}/events").json()["events"]
    assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
    assert events[-1]["type"] == "run_succeeded"
    done = next(e for e in events if e["type"] == "tool_call_completed")
    assert done["details"]["tool_id"] == "github.get_issue"
    assert done["details"]["status"] == "ok"
    later = client().get(f"/runs/{finished}/events?after=5").json()["events"]
    assert later == events[5:]
    last = len(events)
    reply = client().get(f"/runs/{finished}/events?after={last}")
    assert reply.json()["events"] == []


def test_real_events_lose_no_expected_detail(finished, store) -> None:
    """The allowlist must not hide what a normal run records."""
    for event in store.events(finished):
        shown = event_view(event).details
        hidden = {
            k
            for k, v in event.details.items()
            if k not in shown and v is not None
        }
        assert hidden <= {"request_id"}, event.type


@pytest.mark.parametrize("path", ["", "/events"])
@pytest.mark.parametrize("run_id", ["nope", str(uuid4())])
def test_unknown_run(store, path, run_id) -> None:
    reply = client().get(f"/runs/{run_id}{path}")
    assert (reply.status_code, reply.json()) == (404, {"error": "no_such_run"})


def test_refused_requirement_is_not_repeated_in_the_reply(store) -> None:
    workflow = triage_config()
    workflow["requirements"] = [
        {
            "id": "R1",
            "statement": "Private policy text.",
            "applicability": "Always.",
            "sources": [{"kind": "owner_decision", "text": "Private words."}],
        }
    ]
    reply = client().post(
        "/runs", json={"workflow": workflow, "input": TRIAGE_INPUT}
    )
    assert reply.status_code == 422
    assert reply.json()["problems"] == [
        {"path": "workflow.requirements", "code": "unassigned_requirement"}
    ]
    assert "Private" not in reply.text


# --- Who may ask ---------------------------------------------------------------------


def protected_routes():
    open_paths = {
        *("/health", "/docs", "/docs/oauth2-redirect", "/redoc"),
        "/openapi.json",
    }
    return [
        (method, route.path.replace("{run_id}", "x"))
        for route in app.routes
        if route.path not in open_paths
        for method in route.methods
    ]


@pytest.mark.parametrize("token", [None, "wrong", TOKEN + "x", TOKEN[:-1], "é"])
def test_every_route_needs_the_token(store, token) -> None:
    assert len(protected_routes()) == 32
    header = {}
    if token:
        header = {"Authorization": f"Bearer {token}".encode("latin-1")}
    for method, path in protected_routes():
        reply = client(token=None).request(
            method, path, content=b"{not json", headers=header
        )
        assert reply.status_code == 401
        assert reply.json() == {"error": "missing_or_wrong_token"}


def test_unknown_paths_need_the_token_too(store) -> None:
    assert client(token=None).get("/later").status_code == 401
    assert client(token=None).get("/health/").status_code == 401


@pytest.mark.parametrize("token", [None, "short"])
def test_without_a_configured_token_nothing_is_served(
    store, monkeypatch, token
) -> None:
    monkeypatch.delenv("PRAXIS_API_TOKEN")
    if token:
        monkeypatch.setenv("PRAXIS_API_TOKEN", token)
    reply = client(token=token or "").get("/runs/x")
    assert reply.status_code == 503
    assert reply.json() == {"error": "api_token_not_configured"}


@pytest.mark.parametrize(
    "from_elsewhere",
    [
        {"peer": "192.168.1.20"},
        {"peer": "not-an-address"},
        {"host": "evil.example"},
        {"host": "localhost.evil.example"},
        {"X_Forwarded_For": "127.0.0.1"},
        {"X_Forwarded_Host": "localhost"},
        {"Forwarded": "for=127.0.0.1"},
        {"X_Real_IP": "127.0.0.1"},
        # A remote caller cannot claim to be local.
        {"peer": "192.168.1.20", "X_Forwarded_For": "127.0.0.1"},
    ],
    ids=str,
)
def test_only_direct_local_requests_are_served(store, from_elsewhere) -> None:
    caller = client(**from_elsewhere)
    for reply in (
        caller.post("/runs", json=GOOD),
        caller.get("/runs/x"),
        caller.get("/docs"),
    ):
        assert reply.status_code == 403
        assert reply.json() == {"error": "local_requests_only"}
    assert store._states == {}


def test_localhost_by_name(finished) -> None:
    assert client(host="localhost").get(f"/runs/{finished}").status_code == 200


def test_server_listens_on_this_machine_only(monkeypatch) -> None:
    seen = {}
    monkeypatch.setattr(
        server.uvicorn, "run", lambda app, **options: seen.update(options)
    )
    server.main()
    assert seen["host"] == "127.0.0.1"
    assert seen["proxy_headers"] is False


# --- Refused requests ----------------------------------------------------------------


def changed(**changes):
    return {**GOOD, "workflow": {**GOOD["workflow"], **changes}}


@pytest.mark.parametrize(
    ("body", "path", "code"),
    [
        ({"workflow": {}}, "body.input", "missing"),
        ({**GOOD, SECRET: SECRET}, "body.?", "extra_forbidden"),
        ({**GOOD, "input": SECRET}, "body.input", "dict_type"),
        (changed(name=[SECRET]), "workflow.name", "invalid_structure"),
        (changed(**{SECRET: 1}), "workflow.?", "invalid_structure"),
        (
            changed(allowed_tools=["secret.hunter2"]),
            "workflow.allowed_tools",
            "unregistered_tool",
        ),
        ({**GOOD, "input": {}}, "input.issue_number", "missing"),
        (
            {**GOOD, "input": {"issue_number": SECRET}},
            "input.issue_number",
            "int_type",
        ),
        (
            {**GOOD, "input": {**TRIAGE_INPUT, SECRET: 1}},
            "input.?",
            "extra_forbidden",
        ),
    ],
)
def test_invalid_request_says_where_but_repeats_nothing(
    store, body, path, code
) -> None:
    reply = client().post("/runs", json=body)
    assert reply.status_code == 422
    assert {"path": path, "code": code} in reply.json()["problems"]
    assert "hunter2" not in reply.text
    assert store._states == {}


def test_limit_above_the_cap_is_refused(store) -> None:
    limits = {**GOOD["workflow"]["limits"], "max_total_tokens": 10**7}
    reply = client().post("/runs", json=changed(limits=limits))
    assert reply.json()["problems"] == [
        {
            "path": "workflow.limits.max_total_tokens",
            "code": "limit_exceeds_cap",
        }
    ]


@pytest.mark.parametrize(
    "raw",
    [
        rb'{"workflow": {"name": "\ud800"}, "input": {}}',
        rb'{"workflow": {}, "input": {"issue_number": NaN}}',
        rb'{"workflow": {}, "input": {"\ud800": 1}}',
    ],
)
def test_text_that_cannot_be_stored_is_refused(store, raw) -> None:
    reply = client().post(
        "/runs", content=raw, headers={"Content-Type": "application/json"}
    )
    assert reply.status_code == 422
    assert reply.json()["problems"] == [
        {"path": "", "code": "text_not_storable"}
    ]


@pytest.mark.parametrize("raw", [b"{", b"[" * 100_000, b"\xff", b""])
def test_malformed_body(store, raw) -> None:
    reply = client().post(
        "/runs", content=raw, headers={"Content-Type": "application/json"}
    )
    assert reply.status_code in (400, 422)


def test_bad_position(finished) -> None:
    reply = client().get(f"/runs/{finished}/events?after={SECRET}")
    assert reply.status_code == 422
    assert reply.json()["problems"] == [
        {"path": "query.after", "code": "int_parsing"}
    ]


def test_database_failure_gives_no_details(store) -> None:
    @contextmanager
    def broken():
        raise StoreError(SECRET)
        yield

    app.dependency_overrides[store_opener] = lambda: broken
    for reply in (
        client().post("/runs", json=GOOD),
        client().get("/runs/x"),
        client().get("/runs/x/events"),
    ):
        assert reply.status_code == 503
        assert reply.json() == {"error": "database_unavailable"}


def test_missing_server_settings(store, monkeypatch) -> None:
    monkeypatch.setenv("PRAXIS_TOOL_MODE", "live")
    monkeypatch.delenv("PRAXIS_GITHUB_REPOSITORY", raising=False)
    reply = client().post("/runs", json=GOOD)
    assert reply.status_code == 503
    assert reply.json() == {"error": "server_not_configured"}


# --- What is never shown -------------------------------------------------------------


def test_private_state_is_not_shown(finished, store) -> None:
    """Plant a secret in everything private, in a run of every status."""
    state = store.load(finished)
    rejection = Rejection(code="invalid_findings", message=SECRET)
    record = state.tool_calls[0].model_copy(
        update={"result": {"x": SECRET}, "arguments": {"y": SECRET}}
    )
    turn = StepTurn(continuation=SECRET, correction=rejection)
    body = state.handoffs[0].body.model_copy(update={"summary": SECRET})
    private = {
        "task_input": {"x": SECRET},
        "tool_calls": (record,),
        "step_turns": (turn,),
        "correction": rejection,
        "handoffs": (state.handoffs[0].model_copy(update={"body": body}),),
    }
    result = {"final_summary": SECRET, "output": {"x": SECRET}}
    for status in ("queued", "running", "interrupted", "failed"):
        planted = state.model_copy(
            update={**private, **result, "status": status}
        )
        if status == "failed":
            failure = RunFailure(
                code="output_rejected",
                message=SECRET,
                limit=SECRET,
                rejection=rejection,
            )
            planted = planted.evolve(failure=failure)
        store.save(planted, [])
        assert SECRET in store.load(finished).model_dump_json()
        reply = client().get(f"/runs/{finished}")
        assert reply.status_code == 200
        assert SECRET not in reply.text
    assert reply.json()["failure"] == {
        "code": "output_rejected",
        "message": FAILURE_TEXT["output_rejected"],
        "limit": None,
        "rejection_code": "invalid_findings",
    }


def test_result_is_the_only_place_for_model_text(finished, store) -> None:
    """The result is what the caller asked for. It is passed on unfiltered."""
    state = store.load(finished).evolve(
        final_summary=SECRET, output={"reason": SECRET}
    )
    view = run_view(RunRecord(state, SNAPSHOT, NOW, NOW)).model_dump(mode="json")
    assert view.pop("result") == {
        "summary": SECRET,
        "output": {"reason": SECRET},
    }
    assert SECRET not in json.dumps(view)


def recorded(type_, details):
    return RecordedEvent(
        sequence=1, type=type_, step=0, role=None, details=details
    )


UNSAFE = [
    f"text with {SECRET}",
    SECRET,
    "AuthenticationError: invalid x-api-key",
    {"nested": SECRET},
    [SECRET],
    [[1]],
    -1,
    float("nan"),
    float("inf"),
    None,
]


@pytest.mark.parametrize("type_", get_args(EventType))
def test_unexpected_values_are_dropped(type_) -> None:
    """Even an allowed field shows only the kind of value we expect."""
    names = {name for fields in EVENT_FIELDS.values() for name in fields}
    for bad in UNSAFE:
        details = {name: bad for name in names | {"message", "request_id"}}
        assert event_view(recorded(type_, details)).details == {}


def test_every_event_and_failure_has_an_entry() -> None:
    assert set(EVENT_FIELDS) == set(get_args(EventType))
    assert set(FAILURE_TEXT) == set(get_args(FailureCode))


def test_only_our_own_error_names_are_shown() -> None:
    def shown(type_, error):
        return event_view(recorded(type_, {"error": error})).details

    assert shown("model_call_failed", "APITimeoutError")
    assert shown("model_call_failed", "RateLimitError")
    assert not shown("model_call_failed", "SomethingElseError")
    assert shown("tool_call_completed", "not_found")
    assert not shown("tool_call_completed", "hunter2")


def test_tool_error_list_is_complete() -> None:
    source = "".join(
        file.read_text()
        for file in Path(server.__file__).parent.glob("tools/*.py")
    )
    codes = re.findall(r'ToolError\(\s*"([a-z_]+)"', source)
    assert set(codes) == TOOL_ERRORS


def test_known_names_match_the_catalog_and_the_contract() -> None:
    for tool_id in ("github.get_issue", "github.list_issue_comments"):
        assert tool_id in issue_catalog()
        assert EVENT_FIELDS["tool_call_started"]["tool_id"](tool_id)
    assert {"roles", "limits", "max_steps", "steps"} <= _WORKFLOW_NAMES


def test_interrupted_run_is_shown_as_such(store) -> None:
    run_id = client().post("/runs", json=GOOD).json()["run_id"]
    store.save(transition(store.load(run_id), "interrupted"), [])
    assert client().get(f"/runs/{run_id}").json()["status"] == "interrupted"
