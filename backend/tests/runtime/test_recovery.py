"""Interrupted runs: what is kept, what is charged and what is refused."""

import pytest

from praxis.runtime import recovery
from praxis.runtime.engine import Engine, ModelMismatch
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelError
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.state import InvalidTransition
from praxis.runtime.store import ClaimLost, InMemoryRunStore, StoreError
from tests.crash import (
    CountingTools,
    Killed,
    killed,
    model_dying_at,
    model_from,
    run_until_killed,
)
from tests.tools.scripts import TRIAGE_INPUT, triage_config, triage_replies


@pytest.fixture
def crash(store, caps):
    """Queue a triage run and kill its worker. Returns the run ID."""

    def _crash(model, tools, raw=None, **options):
        engine = Engine(model, store, tools=tools, **options)
        run_id = engine.start(
            raw or triage_config(),
            TRIAGE_INPUT,
            catalog=tools.catalog,
            caps=caps,
        ).run_id
        run_until_killed(engine, run_id)
        return run_id

    return _crash


def interrupt(store, run_id):
    state, event = recovery.interrupt(store.load(run_id))
    store.save(state, [event])
    return state


def test_completed_tool_call_is_kept_and_not_repeated(crash, store) -> None:
    before = CountingTools()
    run_id = crash(model_dying_at(2), before)
    assert before.calls == ["github.get_issue"]
    saved = interrupt(store, run_id)
    assert [c.status for c in saved.tool_calls] == ["ok"]

    after, model = CountingTools(), model_from(2)
    state = Engine(model, store, tools=after).run(run_id)

    assert state.status == "succeeded", state.failure
    assert after.calls == ["github.list_issue_comments"]
    # The model is given the saved result, unchanged.
    first = model.requests[0].step_turns
    assert [turn.tool_call for turn in first] == list(saved.tool_calls)
    assert [c.id for c in state.tool_calls] == ["t1", "t2"]
    types = [e.type for e in store.events(run_id)]
    assert types.count("run_started") == types.count("run_resumed") == 1
    assert types.index("run_interrupted") + 1 == types.index("run_resumed")


def test_uncertain_tool_call_is_never_continued(crash, store) -> None:
    run_id = crash(
        FakeModel(triage_replies()), CountingTools(die_in="github.get_issue")
    )
    state = interrupt(store, run_id)
    event = store.events(run_id)[-1]
    assert event.details == {
        "during": "tool_call",
        "tool_call_id": "t1",
        "tool_id": "github.get_issue",
    }

    # The model's reply did arrive, so it is measured and not also assumed.
    assert (state.usage.input_tokens, state.usage.assumed_tokens) == (100, 0)
    assert state.usage.unmeasured_calls == 0

    # Even if the operator's check is bypassed, the engine refuses.
    model, tools = FakeModel(triage_replies()), CountingTools()
    with pytest.raises(RecoveryRefused, match="t1"):
        Engine(model, store, tools=tools).run(run_id)
    assert (model.requests, tools.calls) == ([], [])
    assert store.load(run_id) == state

    failed, _ = recovery.abandon(state)
    assert (failed.status, failed.failure.code) == ("failed", "interrupted")
    assert failed.tool_calls[0].status == "started"  # still unknown


def test_lost_model_call_is_charged_as_assumed_not_measured(
    crash, store
) -> None:
    run_id = crash(model_dying_at(2), CountingTools())
    before = store.load(run_id).usage
    usage = interrupt(store, run_id).usage
    assert before.model_calls == usage.model_calls == 2
    # Measured figures do not move; the estimate is kept apart.
    assert (usage.input_tokens, usage.output_tokens) == (100, 20)
    assert (usage.unmeasured_calls, usage.assumed_tokens) == (1, 120)
    assert usage.assumed_seconds == 1.0
    assert usage.unpriced_calls == before.unpriced_calls + 1
    assert usage.cost_usd == before.cost_usd
    assert usage.total_tokens == 240


def test_interrupting_twice_charges_once(crash, store) -> None:
    run_id = crash(model_dying_at(2), CountingTools())
    first = interrupt(store, run_id)
    assert interrupt(store, run_id).usage == first.usage


@pytest.mark.parametrize(
    ("limit", "maximum"),
    [
        ("max_total_tokens", 240),
        ("max_model_calls", 2),
        ("max_duration_seconds", 1),
    ],
)
def test_interruption_does_not_refill_a_budget(
    limit, maximum, crash, store
) -> None:
    raw = triage_config()
    raw["limits"][limit] = maximum
    run_id = crash(model_dying_at(2), CountingTools(), raw, clock=lambda: 0.0)
    interrupt(store, run_id)
    model = model_from(2)
    state = Engine(model, store, tools=CountingTools()).run(run_id)
    assert (state.failure.limit, model.requests) == (limit, [])


def test_interruption_does_not_refill_the_per_step_limit(crash, store) -> None:
    raw = triage_config()
    raw["roles"][0]["max_model_calls_per_step"] = 2
    run_id = crash(model_dying_at(2), CountingTools(), raw)
    interrupt(store, run_id)
    model = model_from(2)
    state = Engine(model, store, tools=CountingTools()).run(run_id)
    assert state.failure.limit == "max_model_calls_per_step"
    assert model.requests == []


def lost_reply(**options):
    return ModelError(retryable=True, may_be_billed=True, **options)


def test_timed_out_call_is_charged_like_an_interrupted_one(
    crash, store
) -> None:
    """Same tokens and counts. Only the time differs: here it was measured."""
    now = [0.0]

    def time_out(request):
        now[0] += 30.0
        raise lost_reply(retry_after=0.0)

    replies = {"investigator": [time_out, killed]}
    run_id = crash(FakeModel(replies), CountingTools(), clock=lambda: now[0])

    timed_out = store.load(run_id).usage  # before the crash is accounted for
    assert (timed_out.input_tokens, timed_out.output_tokens) == (0, 0)
    assert (timed_out.unmeasured_calls, timed_out.assumed_tokens) == (1, 120)
    assert timed_out.unpriced_calls == 1
    assert (timed_out.active_seconds, timed_out.assumed_seconds) == (30.0, 0.0)

    both = interrupt(store, run_id).usage
    assert (both.unmeasured_calls, both.assumed_tokens) == (2, 240)
    assert both.unpriced_calls == both.model_calls == 2
    assert (both.active_seconds, both.assumed_seconds) == (30.0, 1.0)


def test_crash_while_waiting_after_a_timeout_charges_it_once(
    crash, store
) -> None:
    replies = {"investigator": [lost_reply()]}
    run_id = crash(FakeModel(replies), CountingTools(), sleep=killed)
    before = store.load(run_id)
    assert before.open_model_call is None
    assert before.usage.assumed_tokens == 120
    assert interrupt(store, run_id).usage == before.usage


def test_last_timeout_is_charged_when_the_run_fails(store, caps) -> None:
    tools = CountingTools()
    model = FakeModel({"investigator": [lost_reply() for _ in range(3)]})
    engine = Engine(model, store, tools=tools, sleep=lambda seconds: None)
    run_id = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    state = engine.run(run_id)
    assert state.failure.code == "model_error"
    assert (state.usage.unmeasured_calls, state.usage.assumed_tokens) == (3, 360)
    assert state.usage.unpriced_calls == state.usage.model_calls == 3


@pytest.mark.parametrize(("maximum", "calls"), [(120, 1), (121, 2)])
def test_assumed_tokens_of_a_timeout_use_up_the_budget(
    maximum, calls, store, caps
) -> None:
    raw, tools = triage_config(), CountingTools()
    raw["limits"]["max_total_tokens"] = maximum
    model = FakeModel({"investigator": [lost_reply(), lost_reply()]})
    engine = Engine(model, store, tools=tools, sleep=lambda seconds: None)
    run_id = engine.start(
        raw, TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    state = engine.run(run_id)
    assert state.failure.limit == "max_total_tokens"
    assert len(model.requests) == calls


def test_interrupted_wait_is_already_charged(crash, store) -> None:
    replies = {
        "investigator": [ModelError(retryable=True, retry_after=7.0)]
    }
    run_id = crash(
        FakeModel(replies), CountingTools(), clock=lambda: 0.0, sleep=killed
    )
    assert store.load(run_id).usage.active_seconds == 7.0
    assert interrupt(store, run_id).usage.unmeasured_calls == 0


@pytest.mark.parametrize(
    "change", [{"model": "other"}, {"effort": "high"}, {"timeout_seconds": 5.0}]
)
def test_run_is_refused_by_any_other_model_settings(
    change, crash, store
) -> None:
    run_id = crash(model_dying_at(2), CountingTools())
    state = interrupt(store, run_id)
    model = model_from(2)
    model.pin = model.pin.model_copy(update=change)
    with pytest.raises(ModelMismatch):
        Engine(model, store, tools=CountingTools()).run(run_id)
    assert model.requests == []
    assert store.load(run_id) == state


def test_run_interrupted_before_it_started_begins_normally(
    store, caps
) -> None:
    tools = CountingTools()
    engine = Engine(FakeModel(triage_replies()), store, tools=tools)
    run_id = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    interrupt(store, run_id)
    assert engine.run(run_id).status == "succeeded"
    types = [e.type for e in store.events(run_id)]
    assert types[:3] == ["run_queued", "run_interrupted", "run_started"]


def test_only_interrupted_runs_can_be_recovered(crash, store) -> None:
    run_id = crash(model_dying_at(1), CountingTools())
    running = store.load(run_id)
    for refuse in (recovery.check_resumable, recovery.abandon):
        with pytest.raises(RecoveryRefused):
            refuse(running)
    with pytest.raises(InvalidTransition):  # nor simply run again
        Engine(model_from(1), store, tools=CountingTools()).run(run_id)
    finished, _ = recovery.abandon(interrupt(store, run_id))
    with pytest.raises(InvalidTransition):
        recovery.interrupt(finished)


@pytest.mark.parametrize("error", [StoreError, ClaimLost])
def test_store_failure_is_not_recorded_as_a_failed_run(error, caps) -> None:
    class Unreliable(InMemoryRunStore):
        def save(self, state, events):
            if any(e.type == "model_call_completed" for e in events):
                raise error
            super().save(state, events)

    store, tools = Unreliable(), CountingTools()
    engine = Engine(FakeModel(triage_replies()), store, tools=tools)
    run_id = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    with pytest.raises(error):
        engine.run(run_id)
    state = store.load(run_id)
    assert (state.status, state.failure) == ("running", None)
    assert state.open_model_call is not None


def test_bug_during_a_model_call_also_charges_the_estimate(
    store, caps
) -> None:
    tools = CountingTools()
    engine = Engine(FakeModel({}), store, tools=tools)
    run_id = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    with pytest.raises(RuntimeError):
        engine.run(run_id)
    state = store.load(run_id)
    assert state.failure.code == "internal_error"
    assert (state.usage.unmeasured_calls, state.open_model_call) == (1, None)


def test_killed_is_not_caught_by_the_engine() -> None:
    assert not issubclass(Killed, Exception)
