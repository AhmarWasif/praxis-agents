"""Tool results inside whole runs: fake model, sandbox issues."""

import json

import pytest

from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelError, ModelResponse, TokenBudgetTooSmall
from praxis.runtime.state import ToolScope
from praxis.tools.dispatcher import ToolDispatcher, ToolError
from praxis.tools.issues import comments_result, issue_catalog, issue_result
from tests.conftest import fictional_catalog
from tests.runtime.scripts import handoff
from tests.tools.scripts import (
    ERROR_CODE,
    GET_COMMENTS,
    GET_ISSUE,
    INCIDENT_CODE,
    TRIAGE_INPUT,
    call,
    comment,
    coordinated_replies,
    issue,
    sandbox,
    triage_config,
    triage_replies,
)


def log(store, state):
    return "".join(e.model_dump_json() for e in store.events(state.run_id))


# --- Evidence travels ----------------------------------------------------------


def test_sequential_run_uses_tool_results(triage, store) -> None:
    model = FakeModel(triage_replies())
    state = triage(triage_config(), model, sandbox())
    assert state.status == "succeeded"
    assert state.output["error_code"] == ERROR_CODE
    assert state.output["incident_code"] == INCIDENT_CODE
    assert [(c.id, c.status, c.mode) for c in state.tool_calls] == [
        ("t1", "ok", "sandbox"),
        ("t2", "ok", "sandbox"),
    ]
    assert [e.ref for e in state.handoffs[0].body.evidence] == ["t1", "t2"]
    assert (state.usage.model_calls, state.usage.tool_calls) == (4, 2)

    writer = model.requests[-1]
    assert writer.step_turns == ()  # findings only, not raw issue text
    assert writer.tools == ()
    assert "Export fails with" not in writer.model_dump_json()
    assert "Export fails with" not in log(store, state)


def test_coordinated_run_needs_both_specialists_findings(triage) -> None:
    model = FakeModel(coordinated_replies())
    state = triage(
        triage_config("issue_triage_coordinated"), model, sandbox()
    )
    assert state.status == "succeeded"
    assert state.output["error_code"] == ERROR_CODE
    assert state.output["incident_code"] == INCIDENT_CODE
    assert state.output["decision"] == "fix_now"

    # Each specialist used its own tool; the lead was offered none.
    assert [(c.role, c.tool_id) for c in state.tool_calls] == [
        ("issue_investigator", "github.get_issue"),
        ("impact_assessor", "github.list_issue_comments"),
    ]
    assert all(
        r.tools == () for r in model.requests if r.role.id == "triage_lead"
    )
    # The second specialist consumed the first one's finding.
    assert state.handoffs[3].body.findings["assessed_error_code"] == ERROR_CODE
    # Neither code was available before the read that found it.
    assert ERROR_CODE not in model.requests[1].model_dump_json()
    assert INCIDENT_CODE not in model.requests[4].model_dump_json()


@pytest.mark.parametrize(
    ("body", "comment_body", "decision"),
    [
        ("Fails: ERR-1", "blocked INC-1", "fix_now"),
        ("Fails: ERR-1", "cosmetic INC-1", "schedule"),
        ("Fails: ERR-1", "blocked, no code", "needs_information"),
        ("Fails, no code", "blocked INC-1", "needs_information"),
    ],
)
def test_changing_either_specialists_evidence_changes_the_decision(
    body, comment_body, decision, triage
) -> None:
    state = triage(
        triage_config("issue_triage_coordinated"),
        FakeModel(coordinated_replies()),
        sandbox(body, comment_body),
    )
    assert state.output["decision"] == decision


@pytest.mark.parametrize("skipped", ["issue_investigator", "impact_assessor"])
def test_lead_cannot_finish_without_either_specialist(skipped, triage) -> None:
    replies = coordinated_replies()
    first, second, _ = replies["triage_lead"]
    keep = second if skipped == "issue_investigator" else first
    early = {
        "action": "finish",
        "summary": "Early.",
        "output": {
            "error_code": "a",
            "incident_code": "b",
            "severity": "low",
            "decision": "schedule",
            "reason": "c",
        },
    }
    replies["triage_lead"] = [keep] + [early] * 3
    replies["impact_assessor"] = [
        handoff(
            {
                "assessed_error_code": "unknown",
                "incident_code": "unknown",
                "severity": "low",
                "impact": "x",
            }
        )
    ]
    state = triage(
        triage_config("issue_triage_coordinated"), FakeModel(replies), sandbox()
    )
    assert state.failure.rejection.code == "required_specialist_missing"
    assert skipped in state.failure.rejection.message


# --- Refused requests ----------------------------------------------------------


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        (call("made.up"), "tool_not_allowed"),
        (call(issue_number="12"), "invalid_arguments"),
        (
            call(issue_number=12, repository="someone/else"),
            "invalid_arguments",
        ),
    ],
)
def test_bad_request_is_corrected_without_running(bad, code, triage) -> None:
    replies = triage_replies()
    replies["investigator"].insert(0, bad)
    model = FakeModel(replies)
    state = triage(triage_config(), model, sandbox())
    assert state.status == "succeeded"
    assert state.usage.tool_calls == 2  # the refused request is not one
    (turn,) = model.requests[1].step_turns
    assert (turn.correction.code, turn.tool_call) == (code, None)


def test_injected_write_ends_the_run(coordinator, store, caps) -> None:
    """A model that obeys text telling it to label the ticket."""
    ran = []
    tools = ToolDispatcher(
        fictional_catalog(),
        {
            "tickets.read": lambda a, s: ran.append(a) or {},
            "vendors.lookup": lambda a, s: ran.append(a) or {},
        },
        ToolScope(mode="sandbox", resource="test"),
    )
    write = call("tickets.add_label", ticket_id=7, label="high-priority")
    engine = Engine(FakeModel({"case_manager": [write]}), store, tools=tools)
    run = engine.start(
        coordinator, {"ticket_id": 7}, catalog=tools.catalog, caps=caps
    )
    state = engine.run(run.run_id)
    assert state.failure.code == "approval_unavailable"
    assert (ran, state.usage.tool_calls) == ([], 0)


def test_run_cannot_continue_with_tools_of_another_scope(store, caps) -> None:
    ran = []
    first = sandbox()
    run = Engine(FakeModel({}), store, tools=first).start(
        triage_config(), TRIAGE_INPUT, catalog=first.catalog, caps=caps
    )
    live = ToolDispatcher(
        issue_catalog(),
        {"github.get_issue": lambda a, s: ran.append(a) or {}},
        ToolScope(mode="live", resource="owner/name"),
    )
    model = FakeModel({"investigator": [GET_ISSUE]})
    state = Engine(model, store, tools=live).run(run.run_id)
    assert (state.failure.code, ran) == ("scope_violation", [])


def test_start_refuses_a_catalog_that_is_not_the_dispatchers(
    store, catalog, caps
) -> None:
    engine = Engine(FakeModel({}), store, tools=sandbox())
    with pytest.raises(ValueError, match="catalog"):
        engine.start(triage_config(), TRIAGE_INPUT, catalog=catalog, caps=caps)


@pytest.mark.parametrize(
    ("stop", "code"),
    [("multiple_tool_calls", "multiple_tool_calls"), ("refused", "model_refused")],
)
def test_reply_that_ends_the_run_executes_nothing(stop, code, triage) -> None:
    reply = ModelResponse(
        output=GET_ISSUE, input_tokens=1, output_tokens=1, stop=stop
    )
    model = FakeModel({"investigator": [lambda _: reply]})
    state = triage(triage_config(), model, sandbox())
    assert (state.failure.code, state.usage.tool_calls) == (code, 0)


@pytest.mark.parametrize("stop", ["truncated", "unusable"])
def test_discarded_reply_is_not_run_or_remembered(stop, triage) -> None:
    reply = ModelResponse(
        output=GET_ISSUE,
        input_tokens=5,
        output_tokens=5,
        stop=stop,
        continuation="secret-continuation",
    )
    replies = triage_replies()
    replies["investigator"].insert(0, lambda _: reply)
    model = FakeModel(replies)
    state = triage(triage_config(), model, sandbox())
    assert (state.status, state.usage.tool_calls) == ("succeeded", 2)
    assert model.requests[1].step_turns == ()
    assert model.requests[1].correction.code == "unusable_output"


# --- Evidence references -------------------------------------------------------


@pytest.mark.parametrize("ref", ["t1", "t2"], ids=["failed call", "invented"])
def test_only_successful_calls_can_be_cited(ref, triage) -> None:
    replies = triage_replies()
    report = handoff(
        {
            "error_code": "x",
            "incident_code": "x",
            "problem": "x",
            "missing_details": [],
        },
        evidence=[{"kind": "tool_result", "ref": ref, "note": "x"}],
    )
    replies["investigator"] = [call(issue_number=99)] + [report] * 4
    state = triage(triage_config(), FakeModel(replies), sandbox())
    assert state.tool_calls[0].status == "error"
    assert state.failure.rejection.code == "unknown_evidence"


# --- Tool failures and limits --------------------------------------------------


def test_role_sees_a_recoverable_tool_error(triage) -> None:
    replies = triage_replies()
    replies["investigator"].insert(0, call(issue_number=99))
    model = FakeModel(replies)
    state = triage(triage_config(), model, sandbox())
    assert state.status == "succeeded"
    failed = model.requests[1].step_turns[0].tool_call
    assert (failed.status, failed.result["error"]) == ("error", "not_found")


def test_fatal_tool_error_ends_the_run(triage) -> None:
    def broken(arguments, seconds):
        raise ToolError("not_authorized", "bad credentials", fatal=True)

    tools = ToolDispatcher(
        issue_catalog(), {"github.get_issue": broken}, sandbox().scope
    )
    model = FakeModel({"investigator": [GET_ISSUE]})
    state = triage(triage_config(), model, tools)
    assert (state.failure.code, state.usage.tool_calls) == ("tool_error", 1)
    assert state.tool_calls[0].status == "error"


def test_crash_inside_a_tool_leaves_the_call_on_record(store, caps) -> None:
    def crash(arguments, seconds):
        raise KeyError("bug")

    tools = ToolDispatcher(
        issue_catalog(), {"github.get_issue": crash}, sandbox().scope
    )
    engine = Engine(
        FakeModel({"investigator": [GET_ISSUE]}), store, tools=tools
    )
    run = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    )
    with pytest.raises(KeyError):
        engine.run(run.run_id)
    state = store.load(run.run_id)
    assert state.failure.code == "internal_error"
    assert (state.usage.tool_calls, state.tool_calls[0].status) == (
        1,
        "started",
    )


@pytest.mark.parametrize(("maximum", "status"), [(2, "succeeded"), (1, "failed")])
def test_tool_limit_is_exact(maximum, status, triage) -> None:
    raw = triage_config()
    raw["limits"]["max_tool_calls"] = maximum
    model = FakeModel(triage_replies())
    state = triage(raw, model, sandbox())
    assert (state.status, state.usage.tool_calls) == (status, maximum)
    first = model.requests[1].step_turns[0].tool_call
    assert first.calls_remaining == maximum - 1
    # The offer does not change within a step.
    assert model.requests[0].tools == model.requests[1].tools
    if status == "failed":
        assert state.failure.limit == "max_tool_calls"


def test_tool_is_not_run_if_nobody_could_read_the_result(triage) -> None:
    raw = triage_config()
    raw["roles"][0]["max_model_calls_per_step"] = 1
    state = triage(raw, FakeModel({"investigator": [GET_ISSUE]}), sandbox())
    assert state.failure.limit == "max_model_calls_per_step"
    assert state.usage.tool_calls == 0


# --- Provider retries ----------------------------------------------------------


class Time:
    """A clock that only moves when something sleeps."""

    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def options(self):
        return {"clock": lambda: self.now, "sleep": self.sleep}

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def outage(**options):
    return ModelError("key sk-123", retryable=True, **options)


def test_retries_are_counted_and_waits_are_charged(triage, store) -> None:
    replies = triage_replies()
    replies["investigator"][1:1] = [outage(retry_after=7.0), outage()]
    model, time = FakeModel(replies), Time()
    state = triage(triage_config(), model, sandbox(), **time.options())
    assert state.status == "succeeded"
    assert state.usage.model_calls == len(model.requests) == 6
    assert time.sleeps == [7.0, 2.0]
    assert state.usage.active_seconds == 9.0
    # The retried request is the same conversation.
    assert model.requests[1].step_turns == model.requests[3].step_turns
    assert "sk-123" not in log(store, state) + state.model_dump_json()


def test_third_failure_in_a_row_ends_the_run(triage) -> None:
    model, time = FakeModel({"investigator": [outage()] * 5}), Time()
    state = triage(triage_config(), model, sandbox(), **time.options())
    assert (state.failure.code, len(model.requests)) == ("model_error", 3)


def test_retries_respect_the_per_step_limit(triage) -> None:
    raw = triage_config()
    raw["roles"][0]["max_model_calls_per_step"] = 1
    model, time = FakeModel({"investigator": [outage()] * 5}), Time()
    state = triage(raw, model, sandbox(), **time.options())
    assert (state.failure.code, len(model.requests)) == ("model_error", 1)
    assert time.sleeps == []


def test_retries_respect_the_global_call_limit(triage) -> None:
    raw = triage_config()
    raw["limits"]["max_model_calls"] = 2
    model, time = FakeModel({"investigator": [outage()] * 5}), Time()
    state = triage(raw, model, sandbox(), **time.options())
    assert (state.failure.limit, len(model.requests)) == ("max_model_calls", 2)


def test_wait_longer_than_the_run_is_not_started(triage) -> None:
    model = FakeModel({"investigator": [outage(retry_after=9999.0)]})
    time = Time()
    state = triage(triage_config(), model, sandbox(), **time.options())
    assert state.failure.limit == "max_duration_seconds"
    assert time.sleeps == []


def test_too_small_token_budget_is_a_limit_not_an_outage(triage) -> None:
    model = FakeModel({"investigator": [TokenBudgetTooSmall()]})
    state = triage(triage_config(), model, sandbox())
    assert state.failure.limit == "max_total_tokens"


# --- Opaque data ---------------------------------------------------------------


def test_continuation_stays_out_of_events_and_repr(triage, store) -> None:
    secret = "opaque-thinking-data"

    def with_continuation(output):
        return lambda _: ModelResponse(
            output=output, input_tokens=1, output_tokens=1, continuation=secret
        )

    replies = triage_replies()
    replies["investigator"][0] = with_continuation(GET_ISSUE)
    replies["investigator"].insert(1, with_continuation("bad"))
    model = FakeModel(replies)
    state = triage(triage_config(), model, sandbox())
    turns = model.requests[2].step_turns
    assert [t.continuation for t in turns] == [secret, secret]
    assert secret not in repr(model.requests[2]) + log(store, state)
    assert secret not in state.model_dump_json()  # cleared after the step


# --- Result bounds -------------------------------------------------------------


@pytest.mark.parametrize("text", ["a", '"', "\n", "\x00", "é", "\U0001f600"])
def test_long_text_is_cut_and_marked(text) -> None:
    result = issue_result(issue(body=text * 50_000))
    assert result["truncated"] is True
    assert 0 < len(json.dumps(result, ensure_ascii=False)) < 9_000
    listed = comments_result(12, [comment(text * 50_000)] * 30, more=False)
    assert listed["truncated"] is True
    assert len(listed["comments"]) == 20
    assert len(json.dumps(listed, ensure_ascii=False)) <= 24_000


def test_short_text_is_unchanged_and_unstorable_text_is_cleaned() -> None:
    assert issue_result(issue(body="hi"))["truncated"] is False
    assert issue_result(issue(body="a\ud800b"))["body"] == "a?b"
    assert GET_COMMENTS["arguments"] == {"issue_number": 12}
