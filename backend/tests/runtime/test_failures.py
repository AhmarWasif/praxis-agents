"""Bad output, forbidden actions, limits, model errors and tool requests."""

import pytest

from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelError, ModelResponse
from praxis.workflow.validation import WorkflowValidationError
from tests.runtime.scripts import (
    REFUND_INPUT,
    VENDOR_INPUT,
    assess_risk,
    delegate,
    finish,
    handoff,
    refund_replies,
    vendor_replies,
)

GOOD_FINDINGS = {"documents_complete": True, "missing_documents": []}
GOOD_OUTPUT = {"decision": "approve", "reason": "Fine."}
TOOL_CALL = {
    "action": "call_tool",
    "tool_id": "vendors.lookup",
    "arguments": {"vendor_id": "V-204"},
}


def evidence(kind, ref):
    return handoff(
        GOOD_FINDINGS, evidence=[{"kind": kind, "ref": ref, "note": "x"}]
    )


# --- Rejected output ---------------------------------------------------------

# (fixture, role that misbehaves, its bad output, rejection expected)
REJECTIONS = {
    "free text": ("sequential", 0, "I approve!", "malformed_output"),
    "no output": ("sequential", 0, None, "malformed_output"),
    "unknown action": (
        "sequential",
        0,
        {"action": "approve_write"},
        "malformed_output",
    ),
    "forged sender": (
        "sequential",
        0,
        {**handoff(GOOD_FINDINGS), "from_role": "decision_writer"},
        "malformed_output",
    ),
    "chosen receiver": (
        "sequential",
        0,
        {**handoff(GOOD_FINDINGS), "to_role": "decision_writer"},
        "malformed_output",
    ),
    "unencodable text": (
        "sequential",
        0,
        {"action": "\ud800"},
        "malformed_output",
    ),
    "unencodable finding": (
        "sequential",
        0,
        handoff({**GOOD_FINDINGS, "missing_documents": ["\ud800"]}),
        "malformed_output",
    ),
    "missing finding": (
        "sequential",
        0,
        handoff({"documents_complete": True}),
        "invalid_findings",
    ),
    "mistyped finding": (
        "sequential",
        0,
        handoff({**GOOD_FINDINGS, "documents_complete": "yes"}),
        "invalid_findings",
    ),
    "unknown input evidence": (
        "sequential",
        0,
        evidence("task_input", "bank_account"),
        "unknown_evidence",
    ),
    "invented tool result": (
        "sequential",
        0,
        evidence("tool_result", "call-1"),
        "unknown_evidence",
    ),
    "invented document": (
        "sequential",
        0,
        evidence("document", "sop-1"),
        "unknown_evidence",
    ),
    "invented requirement": (
        "sequential",
        0,
        evidence("requirement", "R1"),
        "unknown_evidence",
    ),
    "invented evidence for the result": (
        "sequential",
        2,
        {
            **finish(GOOD_OUTPUT),
            "evidence": [{"kind": "document", "ref": "sop-1", "note": "x"}],
        },
        "unknown_evidence",
    ),
    "finish mid-sequence": (
        "sequential",
        0,
        finish(GOOD_OUTPUT),
        "action_not_allowed",
    ),
    "delegate in a sequence": (
        "sequential",
        0,
        delegate("decision_writer"),
        "action_not_allowed",
    ),
    "invalid output value": (
        "sequential",
        2,
        finish({**GOOD_OUTPUT, "decision": "maybe"}),
        "invalid_final_output",
    ),
    "missing output field": (
        "sequential",
        2,
        finish({"decision": "approve"}),
        "invalid_final_output",
    ),
    "extra output field": (
        "sequential",
        2,
        finish({**GOOD_OUTPUT, "refund_sent": True}),
        "invalid_final_output",
    ),
    "delegate to unknown role": (
        "coordinator",
        0,
        delegate("payments_agent"),
        "route_not_allowed",
    ),
    "delegate to itself": (
        "coordinator",
        0,
        delegate("case_manager"),
        "route_not_allowed",
    ),
    "coordinator reports": (
        "coordinator",
        0,
        handoff({}),
        "action_not_allowed",
    ),
    "specialist delegates": (
        "coordinator",
        1,
        delegate("policy_analyst"),
        "action_not_allowed",
    ),
    "specialist finishes": (
        "coordinator",
        1,
        finish({"outcome": "eligible", "explanation": "x"}),
        "action_not_allowed",
    ),
}


def _workflow(fixture):
    if fixture == "sequential":
        return VENDOR_INPUT, vendor_replies([])
    return REFUND_INPUT, refund_replies(12)


@pytest.mark.parametrize("case", REJECTIONS.values(), ids=REJECTIONS.keys())
def test_bad_output_is_corrected_on_retry(
    case, request, execute, store
) -> None:
    fixture, index, bad, code = case
    raw = request.getfixturevalue(fixture)
    role = raw["roles"][index]["id"]
    task_input, replies = _workflow(fixture)
    baseline_calls = sum(len(items) for items in replies.values())
    replies[role].insert(0, bad)
    model = FakeModel(replies)
    state = execute(raw, task_input, model)

    assert state.status == "succeeded"
    assert state.usage.model_calls == baseline_calls + 1
    rejected = [
        e for e in store.events(state.run_id) if e.type == "output_rejected"
    ]
    assert [e.details["code"] for e in rejected] == [code]
    attempts = [r for r in model.requests if r.role.id == role]
    assert attempts[0].correction is None
    assert attempts[1].correction.code == code
    # Feedback does not leak into the next role's request.
    others = [r for r in model.requests if r.role.id != role]
    assert all(r.correction is None for r in others)


@pytest.mark.parametrize("case", REJECTIONS.values(), ids=REJECTIONS.keys())
def test_repeated_bad_output_fails_at_the_per_step_limit(
    case, request, execute
) -> None:
    fixture, index, bad, code = case
    raw = request.getfixturevalue(fixture)
    role = raw["roles"][index]
    task_input, replies = _workflow(fixture)
    replies[role["id"]] = [bad] * 10
    if fixture == "coordinator" and index == 1:
        replies["case_manager"] = replies["case_manager"][:1]
    model = FakeModel(replies)
    state = execute(raw, task_input, model)

    assert (state.status, state.failure.code) == ("failed", "output_rejected")
    assert state.failure.rejection.code == code
    assert state.output is None
    attempts = [r for r in model.requests if r.role.id == role["id"]]
    assert len(attempts) == role["max_model_calls_per_step"]
    assert role["id"] not in [h.from_role for h in state.handoffs]


def test_rejected_text_is_not_logged_in_full(sequential, execute, store) -> None:
    bad = {**handoff(GOOD_FINDINGS), "summary": 1, "k" * 5000: "secret-value"}
    replies = vendor_replies([])
    replies["document_analyst"].insert(0, bad)
    state = execute(sequential, VENDOR_INPUT, FakeModel(replies))
    log = "".join(e.model_dump_json() for e in store.events(state.run_id))
    assert "secret-value" not in log
    assert "k" * 300 not in log


# --- Limits ------------------------------------------------------------------


def test_step_limit_is_checked_before_activating_the_next_role(
    coordinator, execute, store
) -> None:
    coordinator["limits"]["max_steps"] = 3
    model = FakeModel(refund_replies(12))
    state = execute(coordinator, REFUND_INPUT, model)
    assert (state.failure.code, state.failure.limit) == (
        "limit_exceeded",
        "max_steps",
    )
    assert state.usage.steps == 3
    # The third step's delegation is kept, but its receiver never ran.
    assert state.handoffs[-1].to_role == "policy_analyst"
    assert "policy_analyst" not in [r.role.id for r in model.requests]
    events = store.events(state.run_id)
    assert [e.type for e in events].count("role_activated") == 3
    assert [e.type for e in events[-2:]] == ["handoff_recorded", "run_failed"]


def test_corrective_retries_count_toward_the_global_call_limit(
    sequential, execute
) -> None:
    sequential["limits"]["max_model_calls"] = 3
    replies = vendor_replies([])
    replies["document_analyst"][:0] = ["bad", "bad"]
    model = FakeModel(replies)
    state = execute(sequential, VENDOR_INPUT, model)
    assert state.failure.limit == "max_model_calls"
    assert len(model.requests) == state.usage.model_calls == 3
    assert [h.handoff_id for h in state.handoffs] == ["h1"]


def test_global_call_limit_stops_a_retry_within_a_step(
    sequential, execute
) -> None:
    sequential["limits"]["max_model_calls"] = 3
    model = FakeModel({"document_analyst": ["bad"] * 4})  # per-step limit: 4
    state = execute(sequential, VENDOR_INPUT, model)
    assert state.failure.limit == "max_model_calls"
    assert len(model.requests) == 3


def test_per_step_calls_reset_when_a_role_is_activated_again(
    coordinator, execute
) -> None:
    replies = refund_replies(12)
    first, second, last = replies["case_manager"]
    replies["case_manager"] = ["bad", "bad", first, "bad", "bad", second, last]
    state = execute(coordinator, REFUND_INPUT, FakeModel(replies))
    assert (state.status, state.usage.model_calls) == ("succeeded", 9)


@pytest.mark.parametrize(
    ("maximum", "status", "calls"),
    [(360, "succeeded", 3), (359, "failed", 3), (240, "failed", 2)],
    ids=["exactly at limit", "overshot by last call", "used up before a call"],
)
def test_token_limit(maximum, status, calls, sequential, execute) -> None:
    sequential["limits"]["max_total_tokens"] = maximum
    model = FakeModel(vendor_replies([]))
    state = execute(sequential, VENDOR_INPUT, model)
    assert (state.status, len(model.requests)) == (status, calls)
    if status == "failed":
        assert state.failure.limit == "max_total_tokens"
        assert state.output is None


@pytest.mark.parametrize(
    ("maximum", "status", "calls"),
    [(30, "succeeded", 3), (29, "failed", 3), (20, "failed", 2)],
    ids=["exactly at limit", "overshot by last call", "used up before a call"],
)
def test_time_limit(maximum, status, calls, sequential, execute) -> None:
    now = 0.0

    def clock() -> float:
        return now

    def slowly(reply):
        def answer(request):
            nonlocal now
            now += 10
            return reply(request) if callable(reply) else reply

        return answer

    sequential["limits"]["max_duration_seconds"] = maximum
    replies = {
        role: [slowly(reply) for reply in items]
        for role, items in vendor_replies([]).items()
    }
    model = FakeModel(replies)
    state = execute(sequential, VENDOR_INPUT, model, clock=clock)
    assert (state.status, len(model.requests)) == (status, calls)
    if status == "failed":
        assert state.failure.limit == "max_duration_seconds"


# --- Model failures ----------------------------------------------------------


def test_model_error_fails_the_run_without_leaking_its_message(
    sequential, execute, store
) -> None:
    replies = vendor_replies([])
    replies["risk_assessor"] = [ModelError("key sk-123 refused"), assess_risk]
    model = FakeModel(replies)
    state = execute(sequential, VENDOR_INPUT, model)
    assert (state.status, state.failure.code) == ("failed", "model_error")
    assert state.usage.model_calls == len(model.requests) == 2  # no retry
    assert len(state.handoffs) == 1  # earlier work is kept
    log = "".join(e.model_dump_json() for e in store.events(state.run_id))
    assert "sk-123" not in log + state.model_dump_json()


def test_unexpected_error_marks_the_run_failed_and_propagates(
    sequential, store, catalog, caps
) -> None:
    engine = Engine(FakeModel({"document_analyst": [KeyError("bug")]}), store)
    run_id = engine.start(
        sequential, VENDOR_INPUT, catalog=catalog, caps=caps
    ).run_id
    with pytest.raises(KeyError):
        engine.run(run_id)
    state = store.load(run_id)
    assert (state.status, state.failure.code) == ("failed", "internal_error")


# --- Tool requests fail closed -----------------------------------------------


@pytest.mark.parametrize(
    ("tool_id", "granted"),
    [
        ("vendors.lookup", True),
        ("tickets.add_label", False),
        ("made.up", False),
    ],
)
def test_every_tool_request_ends_the_run(
    tool_id, granted, sequential, execute, store
) -> None:
    replies = vendor_replies([])
    replies["document_analyst"].insert(0, {**TOOL_CALL, "tool_id": tool_id})
    model = FakeModel(replies)
    state = execute(sequential, VENDOR_INPUT, model)
    assert (state.status, state.failure.code) == ("failed", "tools_unavailable")
    assert (state.output, state.handoffs) == (None, ())
    assert len(model.requests) == 1  # the model gets no chance to carry on
    blocked = store.events(state.run_id)[-2]
    assert blocked.type == "tool_request_blocked"
    assert blocked.details == {"tool_id": tool_id, "granted_to_role": granted}


def test_write_tool_granted_to_the_coordinator_is_blocked(
    coordinator, execute
) -> None:
    call = {
        "action": "call_tool",
        "tool_id": "tickets.add_label",
        "arguments": {"ticket_id": 7, "label": "refund"},
    }
    state = execute(
        coordinator, REFUND_INPUT, FakeModel({"case_manager": [call]})
    )
    assert state.failure.code == "tools_unavailable"


# --- Invalid starts ----------------------------------------------------------


def test_invalid_config_or_input_never_creates_a_run(
    sequential, catalog, caps
) -> None:
    class NoSaves:
        def save(self, state, events):
            raise AssertionError("nothing should be saved")

    engine = Engine(FakeModel({}), NoSaves())
    with pytest.raises(ValueError):
        engine.start(
            sequential, {"vendor_id": 5}, catalog=catalog, caps=caps
        )
    sequential["limits"]["max_steps"] = 10_000
    with pytest.raises(WorkflowValidationError):
        engine.start(sequential, VENDOR_INPUT, catalog=catalog, caps=caps)


def test_negative_token_counts_are_impossible() -> None:
    with pytest.raises(ValueError):
        ModelResponse(output={}, input_tokens=-1, output_tokens=0)
