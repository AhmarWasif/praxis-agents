"""Pausing for the owner, and writing once. Offline: sandbox and fake model."""

from datetime import UTC, datetime, timedelta

import pytest

from praxis.runtime.approval import (
    APPROVAL_LIFETIME,
    NotAwaitingDecision,
    decide,
    expire,
)
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.recovery import (
    SETTLED_AFTER,
    RecoveryRefused,
    abandon,
    check_resumable,
    interrupt,
    reconcile,
)
from praxis.runtime.state import InvalidTransition, ToolScope
from praxis.runtime.store import (
    ApprovalRefused,
    ClaimLost,
    InMemoryRunStore,
    StoreError,
)
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT
from praxis.tools.dispatcher import ToolBlocked, ToolDispatcher, ToolError
from praxis.workflow.validation import PlatformCaps
from tests.actions import (
    COMMENT,
    LABEL,
    LABELS,
    MemoryEffects,
    action_config,
    owner_says,
    sandbox_with_actions,
)
from tests.crash import Killed, killed
from tests.runtime.scripts import finish
from tests.tools.scripts import GET_ISSUE, call

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
DONE = finish({"done": "yes"})


class Desk:
    """One run, its store and the sandbox's outside world."""

    def __init__(self, *replies, labels=LABELS, **limits):
        self.store, self.effects = InMemoryRunStore(), MemoryEffects()
        self.tools = sandbox_with_actions(self.effects, labels=labels)
        self.model = FakeModel({"clerk": replies})
        self.now = NOW
        self.run_id = (
            self.engine()
            .start(
                action_config(**limits),
                {"issue_number": 12},
                catalog=self.tools.catalog,
                caps=PlatformCaps(),
            )
            .run_id
        )

    def engine(self):
        """A new one each time, as after a restart."""
        return Engine(
            self.model, self.store, tools=self.tools, now=lambda: self.now
        )

    def run(self):
        return self.engine().run(self.run_id)

    @property
    def state(self):
        return self.store.load(self.run_id)

    @property
    def written(self):
        return [effect.tool_id for _, effect in self.effects.all]

    @property
    def events(self):
        return [event.type for event in self.store.events(self.run_id)]

    def decide(self, approve):
        return owner_says(self.store, self.run_id, approve=approve)

    def writer(self, tool_id=CREATE_COMMENT):
        return self.tools._writers[tool_id]

    def crash(self):
        """The worker died; an operator says so."""
        state, event = interrupt(self.state)
        self.store.save(state, [event])

    def reconcile(self, gone_for=None):
        action = self.state.pending.action
        state, event = reconcile(
            self.state,
            report=self.store.reports.get(action.action_id),
            found=self.tools.writer_for(action).find(action, 1.0),
            sender_gone_for=gone_for,
        )
        self.store.save(state, [event])


def last_result(desk):
    return desk.model.requests[-1].step_turns[-1].tool_call


# --- Pausing ----------------------------------------------------------------------


def test_a_write_pauses_and_nothing_is_written() -> None:
    desk = Desk(COMMENT)
    state = desk.run()
    assert state.status == "awaiting_approval"
    assert desk.written == []
    assert len(desk.model.requests) == 1
    action = state.pending.action
    assert (action.run_id, action.tool_id) == (desk.run_id, CREATE_COMMENT)
    assert action.scope == desk.tools.scope
    assert action.expires_at == NOW + APPROVAL_LIFETIME
    assert desk.events[-1] == "approval_requested"
    assert state.tool_calls[0].status == "proposed"


def test_the_owner_sees_the_marker_and_it_holds_only_a_random_id() -> None:
    action = Desk(COMMENT).run().pending.action
    assert action.arguments == {
        "issue_number": 12,
        "body": "Exports are blocked.\n\n"
        f"<!-- praxis-action:{action.action_id} -->",
    }
    assert action.run_id not in action.arguments["body"]


@pytest.mark.parametrize(
    "change",
    [
        {"run_id": "other"},
        {"config_sha256": "0" * 64},
        {"tool_id": ADD_LABELS},
        {"scope": ToolScope(mode="live", resource="sandbox")},
        {"scope": ToolScope(mode="sandbox", resource="other")},
        {"arguments": {"issue_number": 13, "body": "x"}},
        {"role": "other"},
        {"step": 2},
        {"tool_call_id": "t9"},
        {"action_id": "other"},
        {"expires_at": NOW + timedelta(days=9)},
    ],
)
def test_the_hash_covers_everything(change) -> None:
    action = Desk(COMMENT).run().pending.action
    assert action.model_copy(update=change).sha256 != action.sha256


def test_a_paused_run_cannot_be_run_without_a_decision() -> None:
    desk = Desk(COMMENT, DONE)
    before = desk.run()
    with pytest.raises(InvalidTransition):
        desk.run()
    assert (desk.state, desk.written) == (before, [])


# --- Deciding ---------------------------------------------------------------------


def test_an_approved_write_is_sent_once_and_read_back() -> None:
    desk = Desk(COMMENT, GET_ISSUE, DONE)
    desk.run()
    assert desk.decide(True).status == "queued"
    assert desk.written == []  # the decision itself writes nothing
    state = desk.run()
    assert (state.status, state.pending) == ("succeeded", None)
    assert desk.written == [CREATE_COMMENT]
    told = desk.model.requests[1].step_turns[0].tool_call
    assert (told.status, told.result["comment_id"]) == ("ok", 1)
    assert last_result(desk).result["comment_count"] == 2  # was 1
    assert desk.events.count("tool_call_started") == 2


def test_labels_are_added_beside_the_existing_ones() -> None:
    desk = Desk(LABEL, GET_ISSUE, DONE)
    desk.run()
    desk.decide(True)
    assert desk.run().status == "succeeded"
    assert last_result(desk).result["labels"] == ["bug", "priority-high"]


def test_a_rejected_write_never_happens_and_the_role_goes_on() -> None:
    desk = Desk(COMMENT, COMMENT, LABEL)
    desk.run()
    desk.decide(False)
    state = desk.run()
    told = desk.model.requests[1].step_turns[0].tool_call
    assert (told.status, told.result["error"]) == (
        "rejected",
        "rejected_by_owner",
    )
    # Asking for the same again is refused by code, not put to the owner.
    refused = desk.model.requests[2].step_turns[1].correction
    assert refused.code == "action_declined"
    # A different action may still be proposed, and needs its own approval.
    assert state.status == "awaiting_approval"
    assert state.pending.action.tool_id == ADD_LABELS
    assert desk.written == []


def test_one_approval_does_not_cover_a_second_action() -> None:
    desk = Desk(COMMENT, COMMENT)
    first = desk.run().pending.action
    desk.decide(True)
    state = desk.run()
    assert state.status == "awaiting_approval"
    assert state.pending.action.action_id != first.action_id
    assert desk.written == [CREATE_COMMENT]


@pytest.mark.parametrize("approve", [True, False])
def test_a_second_decision_is_refused(approve) -> None:
    desk = Desk(COMMENT, DONE)
    action = desk.run().pending.action
    state = desk.decide(approve)
    for again in (True, False):
        with pytest.raises(NotAwaitingDecision):
            decide(state, action.action_id, approve=again)
    with pytest.raises(NotAwaitingDecision):
        expire(state, action.action_id)


def test_a_decision_needs_the_right_action() -> None:
    state = Desk(COMMENT).run()
    with pytest.raises(NotAwaitingDecision):
        decide(state, "another", approve=True)


# --- Expiry -----------------------------------------------------------------------


def test_an_approval_that_ran_out_before_sending_is_not_used() -> None:
    desk = Desk(COMMENT, DONE)
    desk.run()
    desk.decide(True)
    desk.now += APPROVAL_LIFETIME
    state = desk.run()
    assert (state.status, state.failure.code) == ("failed", "approval_expired")
    assert (desk.written, state.pending) == ([], None)


def test_a_request_nobody_answers_ends_the_run() -> None:
    desk = Desk(COMMENT, DONE)
    state = desk.run()
    ended, events = expire(state, state.pending.action.action_id)
    assert (ended.status, ended.failure.code) == ("failed", "approval_expired")
    assert [e.type for e in events] == ["approval_expired", "run_failed"]


@pytest.mark.parametrize("code", ["approval_expired", "approval_invalid"])
def test_nothing_is_sent_if_the_store_refuses_the_approval(code) -> None:
    desk = Desk(COMMENT, DONE)
    desk.run()
    desk.decide(True)
    save = desk.store.save

    def refuse(state, events):
        if state.pending and state.pending.status == "sending":
            raise ApprovalRefused(code)
        save(state, events)

    desk.store.save = refuse
    state = desk.run()
    assert (state.status, state.failure.code) == ("failed", code)
    assert desk.written == []


# --- Checking again before sending ------------------------------------------------


def approved(desk):
    desk.run()
    return desk.decide(True)


def change_action(state, **changes):
    action = state.pending.action.model_copy(update=changes)
    pending = state.pending.model_copy(update={"action": action})
    return state.evolve(pending=pending)


@pytest.mark.parametrize(
    "changes",
    [
        {"arguments": {"issue_number": 12, "body": "Something else."}},
        {"arguments": {"issue_number": 13, "body": "Exports are blocked."}},
        {"tool_id": ADD_LABELS},
        {"run_id": "another"},
        {"config_sha256": "0" * 64},
        {"role": "another"},
        {"step": 7},
        {"tool_call_id": "t9"},
        {"action_id": "another"},
        {"scope": ToolScope(mode="sandbox", resource="another")},
        {"scope": ToolScope(mode="live", resource="sandbox")},
    ],
)
def test_a_changed_action_is_not_sent(changes) -> None:
    desk = Desk(COMMENT, DONE)
    desk.store.save(change_action(approved(desk), **changes), [])
    state = desk.run()
    assert state.status == "failed"
    assert state.failure.code in ("approval_invalid", "scope_violation")
    assert desk.written == []


def test_permission_is_checked_again_before_sending() -> None:
    """The server's label list became shorter after the approval."""
    desk = Desk(LABEL, DONE)
    approved(desk)
    desk.tools = sandbox_with_actions(desk.effects, labels=("bug",))
    state = desk.run()
    assert state.failure.code == "approval_invalid"
    assert desk.written == []


def test_an_action_is_not_sent_by_a_server_without_its_writer() -> None:
    desk = Desk(COMMENT, DONE)
    approved(desk)
    tools = desk.tools
    desk.tools = ToolDispatcher(tools.catalog, {}, tools.scope)
    assert desk.run().failure.code == "approval_invalid"
    assert desk.written == []


@pytest.mark.parametrize("status", ["requested", "rejected", "sending"])
def test_only_an_approved_action_gets_a_writer(status) -> None:
    desk = Desk(COMMENT)
    state = approved(desk)
    pending = state.pending.model_copy(update={"status": status})
    with pytest.raises(ToolBlocked):
        desk.tools.approved_writer(state.evolve(pending=pending))


# --- Outcomes ---------------------------------------------------------------------


def test_a_refused_write_is_reported_as_not_done() -> None:
    desk = Desk(call(CREATE_COMMENT, issue_number=99, body="Hello."), DONE)
    approved(desk)
    assert desk.run().status == "succeeded"
    assert last_result(desk).status == "error"
    assert last_result(desk).result["error"] == "not_found"
    assert desk.written == []


def test_a_fatal_refusal_ends_the_run() -> None:
    desk = Desk(COMMENT, DONE)

    def refuse(action, seconds):
        raise ToolError("not_authorized", "no", fatal=True)

    desk.writer().write = refuse
    approved(desk)
    assert desk.run().failure.code == "tool_error"


def test_a_lost_reply_is_settled_by_looking_not_by_sending_again() -> None:
    desk = Desk(COMMENT, DONE)
    send = desk.writer().write

    def lose_the_reply(action, seconds):
        send(action, seconds)
        raise TimeoutError

    desk.writer().write = lose_the_reply
    approved(desk)
    assert desk.run().status == "succeeded"
    assert desk.written == [CREATE_COMMENT]
    assert last_result(desk).status == "ok"
    assert "action_reconciled" in desk.events


def lose_the_request(action, seconds):
    raise TimeoutError


def write_nothing(action, seconds):
    """Reports success although nothing happened."""


def refuse_the_write(action, seconds):
    raise ToolError("not_found", "x")


def cannot_look(action, seconds):
    raise ToolError("unavailable", "x")


@pytest.mark.parametrize("write", [lose_the_request, write_nothing])
def test_an_unseen_write_stops_the_run_and_is_not_repeated(write) -> None:
    desk = Desk(COMMENT, DONE)
    desk.writer().write = write
    approved(desk)
    state = desk.run()
    assert (state.status, state.pending.status) == ("interrupted", "sending")
    assert desk.events[-1] == "action_outcome_unknown"
    with pytest.raises(RecoveryRefused, match="reconcile"):
        check_resumable(state)
    with pytest.raises(RecoveryRefused):
        desk.run()
    # As long as it could still arrive, nobody can settle it.
    for gone_for in (None, timedelta(0), SETTLED_AFTER - timedelta(seconds=1)):
        with pytest.raises(RecoveryRefused, match="still arrive"):
            desk.reconcile(gone_for)
    desk.reconcile(SETTLED_AFTER)
    assert desk.run().status == "succeeded"
    # Even then nobody claims that it never happened.
    assert last_result(desk).status == "not_observed"
    assert "unknown whether" in last_result(desk).result["message"]
    assert desk.written == []


def test_a_write_that_was_not_observed_cannot_be_proposed_again() -> None:
    desk = Desk(COMMENT, COMMENT, DONE)
    desk.writer().write = lose_the_request
    approved(desk)
    desk.run()
    desk.reconcile(SETTLED_AFTER)
    assert desk.run().status == "succeeded"
    assert last_result(desk) is None  # its last turn is the refusal
    refused = desk.model.requests[-1].step_turns[-1].correction
    assert refused.code == "action_declined"
    assert desk.events.count("approval_requested") == 1


# --- A worker that was suspended ---------------------------------------------------


def sleeping(desk, answer=True):
    """The computer sleeps while the last question is being answered."""

    def confirm_send(state):
        desk.now += timedelta(hours=1)
        if isinstance(answer, Exception):
            raise answer
        return answer

    desk.store.confirm_send = confirm_send


@pytest.mark.parametrize("answer", [True, False])
def test_a_worker_that_overslept_does_not_send(answer) -> None:
    desk = Desk(COMMENT, COMMENT)
    approved(desk)
    sleeping(desk, answer)
    state = desk.run()
    assert desk.written == []
    told = desk.model.requests[1].step_turns[0].tool_call
    assert (told.status, told.result["error"]) == ("error", "not_sent")
    # It is certain that nothing was sent, so it may be proposed again. That
    # needs a new approval.
    assert state.status == "awaiting_approval"


def test_a_clock_that_went_backwards_does_not_send() -> None:
    desk = Desk(COMMENT, DONE)
    approved(desk)
    desk.store.confirm_send = lambda state: setattr(
        desk, "now", desk.now - timedelta(hours=1)
    ) or True
    assert desk.run().status == "succeeded"
    assert desk.written == []


def test_a_worker_that_lost_the_run_records_that_it_did_not_send() -> None:
    desk = Desk(COMMENT, DONE)
    approved(desk)
    sleeping(desk, ClaimLost("taken"))
    with pytest.raises(ClaimLost):
        desk.run()
    assert desk.written == []
    ((outcome, _),) = desk.store.reports.values()
    assert outcome == "not_sent"
    # Its own word settles the write at once.
    desk.crash()
    del desk.store.confirm_send
    desk.reconcile()
    assert desk.run().status == "succeeded"
    assert last_result(desk).result["error"] == "not_sent"


def test_if_the_last_question_fails_nothing_is_sent_or_claimed() -> None:
    desk = Desk(COMMENT)
    approved(desk)
    sleeping(desk, StoreError("gone"))
    with pytest.raises(StoreError):
        desk.run()
    assert (desk.written, desk.store.reports) == ([], {})
    assert desk.state.pending.status == "sending"


@pytest.mark.parametrize("sent", [True, False])
def test_a_late_worker_still_reports_what_it_knows(sent) -> None:
    desk = Desk(COMMENT)
    if not sent:
        desk.writer().write = refuse_the_write
    approved(desk)
    save = desk.store.save

    def lost_afterwards(state, events):
        if any(e.type == "tool_call_completed" for e in events):
            raise ClaimLost("taken")
        save(state, events)

    desk.store.save = lost_afterwards
    with pytest.raises(ClaimLost):
        desk.run()
    ((outcome, _),) = desk.store.reports.values()
    assert outcome == ("performed" if sent else "not_performed")


def test_if_looking_fails_too_the_outcome_stays_unknown() -> None:
    desk = Desk(COMMENT, DONE)
    desk.writer().find = cannot_look
    approved(desk)
    assert desk.run().status == "interrupted"
    assert desk.written == [CREATE_COMMENT]
    del desk.writer().find  # the service answers again
    desk.reconcile()
    assert desk.run().status == "succeeded"
    assert desk.written == [CREATE_COMMENT]


def test_an_uncertain_run_can_be_ended_without_an_answer() -> None:
    desk = Desk(COMMENT)
    desk.writer().write = lose_the_request
    approved(desk)
    ended, _ = abandon(desk.run())
    assert (ended.status, ended.pending) == ("failed", None)
    assert ended.tool_calls[0].status == "started"  # still unknown


def test_reconcile_is_only_for_an_uncertain_write() -> None:
    desk = Desk(COMMENT)
    desk.run()
    with pytest.raises(RecoveryRefused):
        reconcile(desk.state, sender_gone_for=SETTLED_AFTER)


# --- Crashes ----------------------------------------------------------------------


def carry_on(desk):
    """What an operator and the owner do until the run ends."""
    for _ in range(12):
        state = desk.state
        match state.status:
            case "queued":
                desk.run()
            case "awaiting_approval":
                desk.decide(True)
            case "running":
                desk.crash()
            case "interrupted" if (
                state.pending and state.pending.status == "sending"
            ):
                desk.reconcile(SETTLED_AFTER)
            case "interrupted":
                desk.run()
            case _:
                return state
    raise AssertionError("the run does not end")


def replying(request):
    """By what happened so far, so that a repeated call gets the same reply."""
    return DONE if request.step_turns else COMMENT


@pytest.mark.parametrize("before", [True, False], ids=["before", "after"])
@pytest.mark.parametrize("nth", range(1, 13))
def test_a_crash_at_any_save_never_writes_twice(nth, before) -> None:
    desk = Desk(*[replying] * 9)
    save, saves = desk.store.save, iter(range(1, 1000))

    def dying(state, events):
        now = next(saves) == nth
        if now and before:
            raise Killed
        save(state, events)
        if now:
            raise Killed

    desk.store.save = dying
    for _ in range(3):
        try:
            state = carry_on(desk)
            break
        except Killed:
            continue
    assert state.status == "succeeded", state.failure
    # Killed right after saving that it was about to send: it never did.
    never_sent = (nth, before) == (7, False)
    assert desk.written == ([] if never_sent else [CREATE_COMMENT])
    assert state.tool_calls[0].status == (
        "not_observed" if never_sent else "ok"
    )


@pytest.mark.parametrize("sent", [True, False])
def test_a_crash_during_the_write(sent) -> None:
    desk = Desk(COMMENT, DONE)
    send = desk.writer().write

    def die(action, seconds):
        if sent:
            send(action, seconds)
        killed()

    desk.writer().write = die
    approved(desk)
    with pytest.raises(Killed):
        desk.run()
    desk.writer().write = send
    state = carry_on(desk)
    assert state.status == "succeeded"
    assert desk.written == [CREATE_COMMENT] * sent
    assert last_result(desk).status == ("ok" if sent else "not_observed")


# --- What may be proposed ---------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        call(ADD_LABELS, issue_number=12, labels=["made-up"]),
        call(ADD_LABELS, issue_number=12, labels=[]),
        call(ADD_LABELS, issue_number=0, labels=["bug"]),
        call(CREATE_COMMENT, issue_number=12, body="  "),
        call(CREATE_COMMENT, issue_number=12, body="x" * 4_001),
        call(CREATE_COMMENT, issue_number=12, body="Hi <!-- secret -->"),
        call(CREATE_COMMENT, issue_number=12, body="x", repository="a/b"),
    ],
)
def test_a_bad_proposal_is_not_put_to_the_owner(bad) -> None:
    desk = Desk(bad, DONE)
    assert desk.run().status == "succeeded"
    refused = desk.model.requests[1].correction
    assert refused.code == "invalid_arguments"
    assert "approval_requested" not in desk.events


def test_the_refusal_names_the_allowed_labels() -> None:
    desk = Desk(call(ADD_LABELS, issue_number=12, labels=["x"]), DONE)
    desk.run()
    assert "bug, priority-high" in desk.model.requests[1].correction.message


def test_proposals_use_up_the_tool_calls() -> None:
    desk = Desk(COMMENT, LABEL, max_tool_calls=1)
    desk.run()
    desk.decide(False)
    state = desk.run()
    assert state.failure.limit == "max_tool_calls"
    assert desk.written == []


def test_no_question_if_the_role_could_not_read_the_answer() -> None:
    desk = Desk(COMMENT, max_model_calls=1)
    assert desk.run().failure.limit == "max_model_calls"
    assert "approval_requested" not in desk.events


def test_waiting_costs_no_run_time() -> None:
    desk = Desk(COMMENT, DONE)
    desk.run()
    desk.now += APPROVAL_LIFETIME / 2
    desk.decide(True)
    assert desk.run().usage.active_seconds < 5


def test_a_run_sees_only_its_own_effects() -> None:
    desk, other = Desk(COMMENT, DONE), Desk(GET_ISSUE, DONE)
    other.tools = sandbox_with_actions(desk.effects)
    approved(desk)
    desk.run()
    other.run()
    assert last_result(other).result["comment_count"] == 1
