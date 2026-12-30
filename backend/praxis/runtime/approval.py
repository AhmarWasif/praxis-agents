"""The owner's decision about one proposed write. Pure functions.

A role proposes, the run pauses, the owner decides, the engine carries on. What
is decided here is saved with the run; that an approval is used only once is
also enforced by the database (``praxis/db/approvals.py``).
"""

from datetime import timedelta
from typing import Any, Literal

from praxis.runtime.state import (
    RunEvent,
    RunFailure,
    RunState,
    StepTurn,
    event_for,
    transition,
)

APPROVAL_LIFETIME = timedelta(hours=24)
# A worker that has not begun to send by then must not begin any more.
SEND_WITHIN = timedelta(seconds=30)

# Told to the role. A run goes on after a rejection, without the write.
REJECTED = {
    "error": "rejected_by_owner",
    "message": "The owner rejected this action. It was not performed. Do not "
    "propose it again. Go on without it and report that it was not done.",
}

# Only for a worker that knows it did not send.
NOT_SENT = {
    "error": "not_sent",
    "message": "The approved action was not sent, because its worker was held "
    "up for too long. Trying it again needs a new approval.",
}

EXPIRED = RunFailure(
    code="approval_expired",
    message="the approval ran out before the action was sent; nothing was "
    "written",
)


class NotAwaitingDecision(Exception):
    """This run is not waiting for a decision about this action."""


def decide(
    state: RunState, action_id: str, *, approve: bool
) -> tuple[RunState, RunEvent]:
    """Record the decision and make the run ready for a worker again."""
    pending = _requested(state, action_id)
    status = "approved" if approve else "rejected"
    state = transition(state, "queued").evolve(
        pending=pending.model_copy(update={"status": status})
    )
    return state, event_for(
        state,
        "approval_granted" if approve else "approval_rejected",
        **about(state),
    )


def expire(
    state: RunState, action_id: str
) -> tuple[RunState, tuple[RunEvent, ...]]:
    """End a run whose owner did not decide in time."""
    _requested(state, action_id)
    expired = event_for(state, "approval_expired", **about(state))
    state = transition(state, "failed").evolve(failure=EXPIRED, step_turns=())
    return state, (
        expired,
        event_for(state, "run_failed", **EXPIRED.model_dump(exclude_none=True)),
    )


def about(state: RunState) -> dict[str, Any]:
    """IDs of the pending action, for events."""
    action = state.pending.action
    return {
        "action_id": action.action_id,
        "tool_call_id": action.tool_call_id,
        "tool_id": action.tool_id,
    }


def settle(
    state: RunState,
    status: Literal["ok", "error", "rejected", "not_observed"],
    result: dict[str, Any],
) -> RunState:
    """Close the pending action and give its role the outcome."""
    pending = state.pending
    record = next(
        call
        for call in state.tool_calls
        if call.action_id == pending.action.action_id
    ).model_copy(update={"status": status, "result": result})
    return state.evolve(
        pending=None,
        correction=None,
        tool_calls=tuple(
            record if call.id == record.id else call
            for call in state.tool_calls
        ),
        step_turns=(
            *state.step_turns,
            StepTurn(continuation=pending.continuation, tool_call=record),
        ),
    )


def _requested(state: RunState, action_id: str) -> Any:
    pending = state.pending
    if (
        state.status != "awaiting_approval"
        or pending is None
        or pending.status != "requested"
        or pending.action.action_id != action_id
    ):
        raise NotAwaitingDecision(action_id)
    return pending
