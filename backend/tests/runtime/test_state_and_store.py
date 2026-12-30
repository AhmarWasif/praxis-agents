"""Lifecycle rules, storage isolation and the event record."""

import pytest

from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.state import InvalidTransition, RunEvent, transition
from tests.runtime.scripts import VENDOR_INPUT, assess_risk, vendor_replies


@pytest.fixture
def queued(sequential, store, catalog, caps):
    return Engine(FakeModel({}), store).start(
        sequential, VENDOR_INPUT, catalog=catalog, caps=caps
    )


def test_start_queues_without_calling_the_model(queued, store) -> None:
    assert (queued.status, queued.usage.model_calls) == ("queued", 0)
    assert [e.type for e in store.events(queued.run_id)] == ["run_queued"]


def test_only_legal_transitions_are_allowed(queued) -> None:
    running = transition(queued, "running")
    for state, target in [
        (queued, "succeeded"),
        (running, "queued"),
        (transition(running, "succeeded"), "running"),
        (transition(running, "failed"), "succeeded"),
    ]:
        with pytest.raises(InvalidTransition):
            transition(state, target)
    with pytest.raises(ValueError, match="transition"):
        queued.evolve(status="succeeded")


@pytest.mark.parametrize("status", ["running", "succeeded", "failed"])
def test_a_run_that_is_not_queued_is_refused_and_unchanged(
    status, queued, store
) -> None:
    state = transition(queued, "running")
    if status != "running":
        state = transition(state, status)
    store.save(state, [])
    before = store.events(queued.run_id)
    with pytest.raises(InvalidTransition):
        Engine(FakeModel({}), store).run(queued.run_id)
    assert store.load(queued.run_id) == state
    assert store.events(queued.run_id) == before


def test_loaded_state_cannot_edit_the_stored_run(queued, store) -> None:
    store.load(queued.run_id).task_input["annual_spend"] = 0.0
    queued.task_input["annual_spend"] = 0.0
    assert store.load(queued.run_id).task_input == VENDOR_INPUT


def test_model_cannot_edit_the_run_through_its_request(
    sequential, execute
) -> None:
    def tamper(request):
        reply = assess_risk(request)
        request.handoffs[0].body.findings["missing_documents"].clear()
        request.task_input["annual_spend"] = 0.0
        return reply

    replies = vendor_replies(["tax form"])
    replies["risk_assessor"] = [tamper]
    state = execute(sequential, VENDOR_INPUT, FakeModel(replies))
    assert state.handoffs[0].body.findings["missing_documents"] == ["tax form"]
    assert state.task_input == VENDOR_INPUT
    assert state.output["decision"] == "needs_information"


def test_editing_the_original_config_does_not_change_the_run(
    sequential, queued, store
) -> None:
    sequential["limits"]["max_steps"] = 1
    assert store.load(queued.run_id).config.limits.max_steps == 3


def test_failed_save_changes_nothing(queued, store) -> None:
    bad = RunEvent(type="run_started", step=0, role=None, details={"x": object()})
    with pytest.raises(ValueError):
        store.save(transition(queued, "running"), [bad])
    assert store.load(queued.run_id).status == "queued"
    assert len(store.events(queued.run_id)) == 1


def test_unknown_run(store) -> None:
    with pytest.raises(KeyError):
        store.load("nope")


def test_event_record_of_a_sequential_run(sequential, execute, store) -> None:
    state = execute(sequential, VENDOR_INPUT, FakeModel(vendor_replies([])))
    events = store.events(state.run_id)
    call = ["model_call_started", "model_call_completed"]
    assert [e.type for e in events] == [
        "run_queued",
        "run_started",
        *(["role_activated", *call, "handoff_recorded"] * 2),
        "role_activated",
        *call,
        "run_succeeded",
    ]
    assert [e.sequence for e in events] == list(range(1, 15))
    in_context = [
        e.details["handoffs_in_context"]
        for e in events
        if e.type == "model_call_started"
    ]
    assert in_context == [[], ["h1"], ["h1", "h2"]]
