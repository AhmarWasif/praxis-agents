"""Every check stands between a request and a handler."""

import pytest

from praxis.runtime.rules import ActionRejected
from praxis.runtime.state import ModelPin, RunState, ToolScope, Usage
from praxis.tools.dispatcher import ToolBlocked, ToolDispatcher, ToolError
from praxis.workflow.config import WorkflowConfig
from praxis.workflow.messages import CallToolAction
from tests.conftest import fictional_catalog

SCOPE = ToolScope(mode="sandbox", resource="test")


class Spy:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"ok": True}

    def __call__(self, arguments, seconds):
        self.calls.append((arguments, seconds))
        return self.result


@pytest.fixture
def spy():
    return Spy()


@pytest.fixture
def dispatcher(spy):
    return ToolDispatcher(
        fictional_catalog(), {"vendors.lookup": spy, "tickets.read": spy}, SCOPE
    )


def state(raw, role, **changes):
    values = {
        "run_id": "r",
        "config": WorkflowConfig.model_validate(raw),
        "task_input": {},
        "model_pin": ModelPin(provider="fake", model="scripted"),
        "status": "running",
        "current_role": role,
        "tool_scope": SCOPE,
    }
    return RunState(**{**values, **changes})


def request(tool_id="tickets.read", **arguments):
    return CallToolAction(
        action="call_tool",
        tool_id=tool_id,
        arguments=arguments or {"ticket_id": 7},
    )


def test_permitted_read_reaches_the_handler(coordinator, dispatcher, spy):
    call = dispatcher.authorize(
        state(coordinator, "evidence_investigator"), request()
    )
    assert spy.calls == []  # authorizing alone runs nothing
    assert call.execute(5.0) == {"ok": True}
    assert spy.calls == [({"ticket_id": 7}, 5.0)]


@pytest.mark.parametrize(
    "tool_id",
    ["made.up", "vendors.lookup", "tickets.add_label"],
    ids=["unregistered", "not in workflow", "not granted to role"],
)
def test_ungranted_tool_is_rejected(tool_id, coordinator, dispatcher, spy):
    with pytest.raises(ActionRejected) as caught:
        dispatcher.authorize(
            state(coordinator, "evidence_investigator"), request(tool_id)
        )
    assert caught.value.rejection.code == "tool_not_allowed"
    assert "tickets.read" in caught.value.rejection.message
    assert spy.calls == []


def test_granted_write_is_blocked_and_never_offered(
    coordinator, dispatcher, spy
):
    current = state(coordinator, "case_manager")
    assert dispatcher.offered(current) == ()
    with pytest.raises(ToolBlocked) as caught:
        dispatcher.authorize(
            current, request("tickets.add_label", ticket_id=7, label="x")
        )
    assert caught.value.failure.code == "approval_unavailable"
    assert spy.calls == []


def test_read_needing_extra_approval_is_blocked_and_never_offered(
    coordinator, dispatcher, spy
):
    coordinator["extra_approval_tools"] = ["tickets.read"]
    current = state(coordinator, "evidence_investigator")
    assert dispatcher.offered(current) == ()
    with pytest.raises(ToolBlocked) as caught:
        dispatcher.authorize(current, request())
    assert caught.value.failure.code == "approval_unavailable"
    assert spy.calls == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"ticket_id": "7"},
        {"ticket_id": True},
        {"other": 1},
        {"ticket_id": 7, "repository": "someone/else"},
    ],
)
def test_invalid_arguments_are_rejected(
    arguments, coordinator, dispatcher, spy
):
    with pytest.raises(ActionRejected) as caught:
        dispatcher.authorize(
            state(coordinator, "evidence_investigator"), request(**arguments)
        )
    assert caught.value.rejection.code == "invalid_arguments"
    assert spy.calls == []


@pytest.mark.parametrize(
    "scope",
    [
        None,
        ToolScope(mode="live", resource="test"),
        ToolScope(mode="sandbox", resource="other"),
    ],
)
def test_run_pinned_to_another_scope_is_blocked(
    scope, coordinator, dispatcher, spy
):
    current = state(coordinator, "evidence_investigator", tool_scope=scope)
    with pytest.raises(ToolBlocked) as caught:
        dispatcher.authorize(current, request())
    assert caught.value.failure.code == "scope_violation"
    assert spy.calls == []


def test_used_up_tool_limit_is_blocked(coordinator, dispatcher, spy):
    current = state(
        coordinator, "evidence_investigator", usage=Usage(tool_calls=6)
    )
    assert dispatcher.offered(current) == ()
    with pytest.raises(ToolBlocked) as caught:
        dispatcher.authorize(current, request())
    assert caught.value.failure.limit == "max_tool_calls"
    assert spy.calls == []


@pytest.mark.parametrize("tool_id", ["tickets.add_label", "made.up"])
def test_write_or_unknown_handler_cannot_be_registered(tool_id, spy):
    with pytest.raises(ValueError):
        ToolDispatcher(fictional_catalog(), {tool_id: spy}, SCOPE)


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ({"x": "a" * 25_000}, "result_too_large"),
        ({"x": "\ud800"}, "unusable_result"),
        ({"x": object()}, "unusable_result"),
        ({"x": float("nan")}, "unusable_result"),
    ],
)
def test_bad_handler_result_becomes_an_error(result, code, coordinator):
    dispatcher = ToolDispatcher(
        fictional_catalog(), {"tickets.read": Spy(result)}, SCOPE
    )
    call = dispatcher.authorize(
        state(coordinator, "evidence_investigator"), request()
    )
    with pytest.raises(ToolError) as caught:
        call.execute(5.0)
    assert caught.value.code == code


def test_only_a_write_tool_can_have_a_writer(spy):
    for tool_id in ("tickets.read", "made.up"):
        with pytest.raises(ValueError):
            ToolDispatcher(fictional_catalog(), {}, SCOPE, {tool_id: spy})


def test_live_tools_and_plain_sandboxes_cannot_write():
    from pydantic import SecretStr

    from praxis.tools.github import GitHubIssues, github_dispatcher
    from praxis.tools.sandbox import demo_dispatcher

    live = github_dispatcher(GitHubIssues(SecretStr("x"), "owner/name"))
    for tools in (live, demo_dispatcher()):
        assert tools._writers == {}
        assert all(tool.effect == "read" for tool in tools.catalog)
