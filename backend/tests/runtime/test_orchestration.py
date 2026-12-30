"""Both patterns end to end, handoff metadata and context propagation."""

import pytest

from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from tests.runtime.scripts import (
    REFUND_INPUT,
    VENDOR_INPUT,
    decide_refund,
    delegate,
    finish,
    handoff,
    refund_model_with_premature_finish,
    refund_replies,
    vendor_replies,
)


def routes(state):
    return [(h.handoff_id, h.from_role, h.to_role) for h in state.handoffs]


def test_sequential_roles_run_in_order(sequential, execute) -> None:
    state = execute(sequential, VENDOR_INPUT, FakeModel(vendor_replies([])))
    assert state.status == "succeeded"
    assert state.output["decision"] == "approve"
    assert routes(state) == [
        ("h1", "document_analyst", "risk_assessor"),
        ("h2", "risk_assessor", "decision_writer"),
    ]
    assert (state.usage.steps, state.usage.model_calls) == (3, 3)
    assert state.usage.total_tokens == 360


def test_single_role_workflow(sequential, execute) -> None:
    sequential["roles"] = [sequential["roles"][2]]
    sequential["orchestration"]["steps"] = ["decision_writer"]
    reply = finish({"decision": "approve", "reason": "Fine."})
    state = execute(
        sequential, VENDOR_INPUT, FakeModel({"decision_writer": [reply]})
    )
    assert (state.status, state.handoffs) == ("succeeded", ())


def test_coordinator_delegates_and_specialists_report_back(
    coordinator, execute
) -> None:
    state = execute(coordinator, REFUND_INPUT, FakeModel(refund_replies(12)))
    assert state.status == "succeeded"
    assert routes(state) == [
        ("h1", "case_manager", "evidence_investigator"),
        ("h2", "evidence_investigator", "case_manager"),
        ("h3", "case_manager", "policy_analyst"),
        ("h4", "policy_analyst", "case_manager"),
    ]
    assert state.usage.steps == 5


def test_coordinator_may_consult_a_specialist_again(
    coordinator, execute
) -> None:
    replies = refund_replies(None)
    replies["case_manager"].insert(1, delegate("evidence_investigator"))
    replies["evidence_investigator"].append(
        handoff({"days_since_purchase": 5, "missing_details": []})
    )
    state = execute(coordinator, REFUND_INPUT, FakeModel(replies))
    # The policy analyst used the follow-up finding, not the first one.
    assert state.output["outcome"] == "eligible"
    assert state.usage.steps == 7


def test_coordinator_may_finish_alone_if_no_specialist_is_required(
    coordinator, execute
) -> None:
    coordinator["orchestration"]["required_specialists"] = []
    reply = finish({"outcome": "escalate", "explanation": "Unclear."})
    state = execute(
        coordinator, REFUND_INPUT, FakeModel({"case_manager": [reply]})
    )
    assert (state.status, state.usage.steps) == ("succeeded", 1)


# --- Context propagation -----------------------------------------------------


def test_request_contains_the_exact_earlier_handoff(
    sequential, execute
) -> None:
    """Inspects the model's input directly; reply content is irrelevant."""
    report = handoff(
        {"documents_complete": False, "missing_documents": ["marker-7f3a"]},
        gaps=["Expiry date unreadable."],
        evidence=[
            {"kind": "task_input", "ref": "vendor_id", "note": "Vendor."}
        ],
    )
    replies = vendor_replies([])
    replies["document_analyst"] = [report]
    model = FakeModel(replies)
    state = execute(sequential, VENDOR_INPUT, model)

    first, second, third = model.requests
    assert first.handoffs == ()
    assert second.role.id == "risk_assessor"
    (received,) = second.handoffs
    assert received.body.findings["missing_documents"] == ["marker-7f3a"]
    assert received.body.gaps == ("Expiry date unreadable.",)
    assert received.body.evidence[0].ref == "vendor_id"
    assert received.to_role == "risk_assessor"
    assert third.handoffs == state.handoffs


def test_specialist_sees_the_task_and_another_specialists_findings(
    coordinator, execute
) -> None:
    model = FakeModel(refund_replies(12))
    execute(coordinator, REFUND_INPUT, model)
    (request,) = [r for r in model.requests if r.role.id == "policy_analyst"]
    assert request.handoffs[1].from_role == "evidence_investigator"
    assert request.handoffs[1].body.findings["days_since_purchase"] == 12
    # The last handoff is the one that activated this role.
    assert request.handoffs[-1].to_role == "policy_analyst"
    assert request.handoffs[-1].body.task == "Apply the return window."


@pytest.mark.parametrize(
    ("days", "outcome"), [(12, "eligible"), (45, "escalate"), (None, "escalate")]
)
def test_changing_an_upstream_finding_changes_the_result(
    days, outcome, coordinator, execute
) -> None:
    state = execute(coordinator, REFUND_INPUT, FakeModel(refund_replies(days)))
    assert state.output["outcome"] == outcome


def test_request_describes_the_roles_own_contract(
    coordinator, execute
) -> None:
    model = FakeModel(refund_replies(12))
    state = execute(coordinator, REFUND_INPUT, model)
    manager, investigator = model.requests[:2]
    assert manager.allowed_actions == ("delegate", "finish")
    assert manager.result_fields == state.config.output_fields
    assert manager.outstanding_specialists == ("policy_analyst",)
    assert investigator.allowed_actions == ("handoff",)
    assert investigator.allowed_destinations == ("case_manager",)
    assert investigator.result_fields == investigator.role.handoff_fields
    assert model.requests[-1].outstanding_specialists == ()


# --- Required specialists ----------------------------------------------------


def test_finish_is_refused_until_the_required_specialist_reports(
    coordinator, execute, store
) -> None:
    model = refund_model_with_premature_finish()
    state = execute(coordinator, REFUND_INPUT, model)
    assert state.status == "succeeded"
    assert state.output["outcome"] == "escalate"  # not the premature answer
    retry = model.requests[3]
    assert retry.correction.code == "required_specialist_missing"
    assert "policy_analyst" in retry.correction.message
    types = [event.type for event in store.events(state.run_id)]
    assert types.count("output_rejected") == 1


def test_a_specialist_whose_report_is_rejected_was_not_consulted(
    coordinator, execute
) -> None:
    replies = refund_replies(12)
    replies["policy_analyst"] = [handoff({"within_policy": "yes"})] * 2
    replies["case_manager"] = replies["case_manager"][:2]
    model = FakeModel(replies)
    state = execute(coordinator, REFUND_INPUT, model)
    assert state.failure.code == "output_rejected"
    assert state.failure.rejection.code == "invalid_findings"
    # Delegated to, but its invalid report was never recorded.
    assert state.handoffs[-1].to_role == "policy_analyst"
    assert model.requests[-1].outstanding_specialists == ("policy_analyst",)


def test_coordinator_that_never_consults_the_specialist_fails(
    coordinator, execute
) -> None:
    early = finish({"outcome": "eligible", "explanation": "Trust me."})
    model = FakeModel({"case_manager": [early] * 3})
    state = execute(coordinator, REFUND_INPUT, model)
    assert state.failure.rejection.code == "required_specialist_missing"
    assert state.output is None


# --- Independent runs --------------------------------------------------------


def test_runs_of_the_same_workflow_do_not_share_state(
    coordinator, store, catalog, caps
) -> None:
    """Run B executes completely while run A is paused inside a model call."""
    engine_b = Engine(FakeModel(refund_replies(45)), store)
    options = {"catalog": catalog, "caps": caps}
    run_b = engine_b.start(coordinator, {"ticket_id": 2}, **options).run_id

    def run_b_then_decide(request):
        engine_b.run(run_b)
        return decide_refund(request)

    replies = refund_replies(12)
    replies["case_manager"][-1] = run_b_then_decide
    engine_a = Engine(FakeModel(replies), store)
    run_a = engine_a.start(coordinator, {"ticket_id": 1}, **options).run_id
    engine_a.run(run_a)

    a, b = store.load(run_a), store.load(run_b)
    assert run_a != run_b
    assert (a.task_input["ticket_id"], b.task_input["ticket_id"]) == (1, 2)
    assert (a.output["outcome"], b.output["outcome"]) == (
        "eligible",
        "escalate",
    )
    assert a.handoffs[1].body.findings["days_since_purchase"] == 12
    assert b.handoffs[1].body.findings["days_since_purchase"] == 45
    for state in (a, b):
        assert (state.usage.steps, state.usage.model_calls) == (5, 5)
        assert [h.handoff_id for h in state.handoffs] == [
            "h1",
            "h2",
            "h3",
            "h4",
        ]
        sequence = [e.sequence for e in store.events(state.run_id)]
        assert sequence == list(range(1, len(sequence) + 1))


def test_one_failed_run_does_not_affect_another(sequential, execute) -> None:
    failed = execute(
        sequential, VENDOR_INPUT, FakeModel({"document_analyst": ["bad"] * 4})
    )
    good = execute(sequential, VENDOR_INPUT, FakeModel(vendor_replies([])))
    assert (failed.status, good.status) == ("failed", "succeeded")
    assert good.usage.model_calls == 3
