"""What may happen to a run whose worker stopped partway. Pure functions.

Nothing here decides THAT a worker is dead; an operator does. And nothing here
repeats a call: resuming only lets the engine take its next turn from the last
saved state.
"""

from datetime import timedelta
from typing import Any

from praxis.runtime.approval import about, settle
from praxis.runtime.state import (
    RunEvent,
    RunFailure,
    RunState,
    ToolCallRecord,
    event_for,
    settle_open_call,
    transition,
)


# A request that was sent may still be on its way for a moment after its process
# is gone. We assume that after this long it is not. The database checks it too.
SETTLED_AFTER = timedelta(minutes=15)

NOT_OBSERVED = {
    "error": "not_observed",
    "message": "It is unknown whether the action happened. It was not found "
    "when checked later. Do not say that it was done or that it was not, and "
    "do not propose it again. Report that a person has to check it.",
}


class RecoveryRefused(Exception):
    """The request is not safe or makes no sense. Nothing was changed."""


def uncertain_tool_call(state: RunState) -> ToolCallRecord | None:
    """A tool call that was started and has no recorded outcome."""
    return next(
        (call for call in state.tool_calls if call.status == "started"), None
    )


def interrupt(state: RunState) -> tuple[RunState, RunEvent]:
    """Mark a run whose worker is gone, charging any lost model call.

    A run that is already interrupted stays so: its next worker died before
    saving anything.
    """
    details = {"during": "between_calls"}
    if call := uncertain_tool_call(state):
        details = {
            "during": "tool_call",
            "tool_call_id": call.id,
            "tool_id": call.tool_id,
        }
        if call.action_id:
            details["action_id"] = call.action_id
    elif state.open_model_call:
        details = {
            "during": "model_call",
            "assumed_tokens": state.open_model_call.max_tokens,
        }
    if state.status != "interrupted":
        state = transition(settle_open_call(state), "interrupted")
    return state, event_for(state, "run_interrupted", **details)


def check_resumable(state: RunState) -> None:
    """Raise ``RecoveryRefused`` unless continuing cannot repeat an action."""
    if state.status != "interrupted":
        raise RecoveryRefused(f"the run is {state.status}, not interrupted")
    if state.pending and state.pending.status == "sending":
        raise RecoveryRefused(
            "it is unknown whether the approved action happened; use "
            "`reconcile`, which looks and never sends it again"
        )
    if call := uncertain_tool_call(state):
        raise RecoveryRefused(
            f"it is unknown whether tool call {call.id} ({call.tool_id}) "
            "happened; the run can only be marked failed"
        )


def uncertain_action(state: RunState) -> Any:
    """The write whose outcome is unknown. Raises if there is none."""
    pending = state.pending
    if (
        state.status != "interrupted"
        or pending is None
        or pending.status != "sending"
    ):
        raise RecoveryRefused("this run has no write with an unknown outcome")
    return pending


def reconcile(
    state: RunState,
    *,
    report: tuple[str, dict[str, Any]] | None = None,
    found: dict[str, Any] | None = None,
    sender_gone_for: timedelta | None = None,
) -> tuple[RunState, RunEvent]:
    """Settle an uncertain write by what is known. Sends nothing.

    ``report`` is what the worker itself recorded: outcome and result. ``found``
    is the effect as read back. Without either, the write must be absent long
    after its process was confirmed gone (``None``: not confirmed), and even
    then it is only "not observed". The run stays interrupted; it can then be
    resumed.
    """
    uncertain_action(state)
    if report is None and found is not None:
        report = ("performed", found)
    if report is None:
        if sender_gone_for is None or sender_gone_for < SETTLED_AFTER:
            raise RecoveryRefused("the write could still arrive")
        report = ("not_observed", NOT_OBSERVED)
    outcome, result = report
    event = event_for(
        state,
        "action_reconciled",
        **about(state),
        found=outcome == "performed",
        outcome=outcome,
    )
    status = {"performed": "ok", "not_observed": "not_observed"}
    return settle(state, status.get(outcome, "error"), result), event


def abandon(state: RunState) -> tuple[RunState, RunEvent]:
    """End an interrupted run as failed."""
    if state.status != "interrupted":
        raise RecoveryRefused(f"the run is {state.status}, not interrupted")
    failure = RunFailure(
        code="interrupted", message="ended by the operator after an interruption"
    )
    state = transition(state, "failed").evolve(failure=failure, step_turns=())
    return state, event_for(
        state, "run_failed", **failure.model_dump(exclude_none=True)
    )
