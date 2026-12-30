"""What has happened in one run: status, usage, handoffs, result and events.

A ``RunState`` holds everything the next turn needs, so a run never depends on
anything hidden inside the engine. States are replaced, not edited.
"""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import Field

from praxis.workflow.config import NonNegativeInt, WorkflowConfig
from praxis.workflow.fields import (
    ContractModel,
    Identifier,
    NonEmptyStr,
    ToolId,
    is_empty,
    is_none,
)
from praxis.workflow.messages import EvidenceRef, Handoff

# "interrupted" means that an operator must act: a worker stopped partway, or
# nobody can tell yet whether a write happened. "awaiting_approval" means that
# the owner must act; no worker is busy with the run meanwhile.
RunStatus = Literal[
    "queued",
    "running",
    "awaiting_approval",
    "interrupted",
    "succeeded",
    "failed",
]

_LEGAL_TRANSITIONS: dict[RunStatus, tuple[RunStatus, ...]] = {
    "queued": ("running", "interrupted", "failed"),
    "running": ("awaiting_approval", "interrupted", "succeeded", "failed"),
    "awaiting_approval": ("queued", "failed"),
    "interrupted": ("running", "failed"),
    "succeeded": (),
    "failed": (),
}

RejectionCode = Literal[
    "malformed_output",
    "unusable_output",
    "action_not_allowed",
    "route_not_allowed",
    "invalid_findings",
    "unknown_evidence",
    "required_specialist_missing",
    "invalid_final_output",
    "tool_not_allowed",
    "invalid_arguments",
    "action_declined",  # the owner already rejected this same action
]

FailureCode = Literal[
    "output_rejected",
    "limit_exceeded",
    "model_error",
    "model_refused",
    "multiple_tool_calls",
    "tools_unavailable",
    "approval_unavailable",
    "approval_expired",
    "approval_invalid",  # it does not fit what is about to be done
    "scope_violation",
    "tool_error",
    "internal_error",
    "interrupted",
    # A run of an approved workflow, refused before it began or continued.
    "tool_changed",
    "limit_lowered",
    "workflow_refused",
]

EventType = Literal[
    "run_queued",
    "run_started",
    "run_interrupted",
    "run_resumed",
    "role_activated",
    "model_call_started",
    "model_call_completed",
    "model_call_failed",
    "output_rejected",
    "tool_request_blocked",
    "tool_call_started",
    "tool_call_completed",
    "approval_requested",
    "approval_granted",
    "approval_rejected",
    "approval_expired",
    "action_outcome_unknown",
    "action_reconciled",
    "handoff_recorded",
    "run_succeeded",
    "run_failed",
]


class InvalidTransition(RuntimeError):
    """The requested status change is not legal."""


class Rejection(ContractModel):
    """Why a role's proposed action was refused. Sent back as feedback."""

    code: RejectionCode
    message: NonEmptyStr


class RunFailure(ContractModel):
    code: FailureCode
    message: NonEmptyStr
    limit: str | None = None  # set for limit_exceeded
    rejection: Rejection | None = None  # set for output_rejected


class ToolScope(ContractModel):
    """Where tools may act. Set by the server, never by a model or config."""

    mode: Literal["sandbox", "live"]
    resource: NonEmptyStr  # for example one repository, "owner/name"


class ModelPin(ContractModel):
    """Which model a run uses and how it is called. Never holds a key.

    Fixed when the run is created. A run is refused by any other model, so a
    changed server setting cannot alter it halfway through.
    """

    provider: NonEmptyStr
    model: NonEmptyStr
    effort: str | None = None
    max_output_tokens: NonNegativeInt | None = None
    timeout_seconds: Annotated[float, Field(gt=0)] | None = None


class OpenModelCall(ContractModel):
    """A model call that was started and has no recorded reply yet.

    Holds a high estimate of what it may use, made before it was sent. That
    is all we have to go on if the reply is lost.
    """

    max_tokens: NonNegativeInt
    max_seconds: Annotated[float, Field(ge=0)]


class ToolCallRecord(ContractModel):
    """One tool call. ``result`` is untrusted external data."""

    id: NonEmptyStr
    role: Identifier
    step: NonNegativeInt
    tool_id: ToolId
    arguments: dict[str, Any]
    mode: Literal["sandbox", "live"]
    # "started" is saved before the call, so a crash cannot hide it. A write
    # is first "proposed", and "rejected" if the owner said no. "not_observed"
    # is a write that was not found, which is no proof that it never happened.
    status: Literal[
        "proposed", "started", "ok", "error", "rejected", "not_observed"
    ] = "started"
    result: dict[str, Any] | None = None
    # Told to the model, because one call too many ends the run.
    calls_remaining: NonNegativeInt
    # Set for a write. The arguments above are what the role asked for; what
    # the owner approves is the ``ProposedAction`` with this ID.
    action_id: str | None = Field(default=None, exclude_if=is_none)


class ProposedAction(ContractModel):
    """One exact write, as shown to the owner. Never changed afterwards.

    An approval holds for this and nothing else: its hash covers the run, the
    workflow version, the place in the run, the tool, the repository, every
    argument and the expiry.
    """

    action_id: NonEmptyStr
    run_id: NonEmptyStr
    config_sha256: NonEmptyStr  # the exact workflow version
    role: Identifier
    step: NonNegativeInt
    tool_call_id: NonEmptyStr
    tool_id: ToolId
    scope: ToolScope
    arguments: dict[str, Any]
    expires_at: datetime

    @property
    def text(self) -> str:
        """The exact text that is stored and hashed."""
        return json.dumps(self.model_dump(mode="json"), sort_keys=True)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


class PendingAction(ContractModel):
    """The one write a run is occupied with, from proposal to known outcome."""

    action: ProposedAction
    # "sending" is saved before the write. If a run stops there, nobody knows
    # whether the write happened, and it is never sent again.
    status: Literal["requested", "approved", "rejected", "sending"] = (
        "requested"
    )
    sent_at: datetime | None = None
    # As in StepTurn: needed to continue the role's conversation.
    continuation: str | None = Field(default=None, repr=False)


class StepTurn(ContractModel):
    """One earlier model reply in the current step, and our answer to it.

    Exactly one of ``tool_call`` and ``correction`` is set.
    """

    # Provider data the adapter needs to continue the conversation. Opaque:
    # the engine never reads it, and it must never reach an event or a log.
    continuation: str | None = Field(default=None, repr=False)
    tool_call: ToolCallRecord | None = None
    correction: Rejection | None = None


class Usage(ContractModel):
    steps: NonNegativeInt = 0  # role activations
    model_calls: NonNegativeInt = 0  # includes rejected and failed calls
    tool_calls: NonNegativeInt = 0  # executed calls, including failed ones
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    # Time spent in model calls, tool calls and waits before a retry.
    active_seconds: Annotated[float, Field(ge=0)] = 0.0
    # An estimate from list prices. If unpriced_calls is not zero, the real
    # cost is at least this much.
    cost_usd: Annotated[Decimal, Field(ge=0)] = Decimal(0)
    unpriced_calls: NonNegativeInt = 0
    # Model calls that may have been processed but whose reply never arrived:
    # a timeout, a lost connection, or a worker that died. What they really
    # used is unknown, so estimates are kept apart from the measured figures
    # above, but still count against the limits.
    unmeasured_calls: NonNegativeInt = 0
    assumed_tokens: NonNegativeInt = 0
    assumed_seconds: Annotated[float, Field(ge=0)] = 0.0

    @property
    def total_tokens(self) -> int:
        """Measured plus assumed: the figure limits are checked against."""
        return self.input_tokens + self.output_tokens + self.assumed_tokens

    @property
    def total_seconds(self) -> float:
        """Measured plus assumed, as for tokens."""
        return self.active_seconds + self.assumed_seconds


class RunState(ContractModel):
    run_id: NonEmptyStr
    config: WorkflowConfig  # the snapshot this run is pinned to
    task_input: dict[str, Any]
    model_pin: ModelPin
    status: RunStatus = "queued"
    current_role: Identifier | None = None
    calls_this_step: NonNegativeInt = 0
    correction: Rejection | None = None  # why the last output was refused
    model_retries: NonNegativeInt = 0  # failed provider calls in a row
    open_model_call: OpenModelCall | None = None
    step_turns: tuple[StepTurn, ...] = ()  # current step only
    tool_scope: ToolScope | None = None  # pinned when the run is created
    tool_calls: tuple[ToolCallRecord, ...] = ()  # oldest first
    pending: PendingAction | None = Field(default=None, exclude_if=is_none)
    usage: Usage = Usage()
    handoffs: tuple[Handoff, ...] = ()  # accepted only, oldest first
    final_summary: str | None = None
    output: dict[str, Any] | None = None
    # What the finishing role cited for its result.
    final_evidence: tuple[EvidenceRef, ...] = Field(
        default=(), exclude_if=is_empty
    )
    failure: RunFailure | None = None

    def evolve(self, **changes: Any) -> "RunState":
        """Return a copy with changes. Status goes through ``transition``."""
        if "status" in changes:
            raise ValueError("use transition() to change status")
        return self.model_copy(update=changes)


def transition(state: RunState, status: RunStatus) -> RunState:
    """The only way to change status. Raises ``InvalidTransition``."""
    if status not in _LEGAL_TRANSITIONS[state.status]:
        raise InvalidTransition(f"{state.status} -> {status}")
    changes: dict[str, Any] = {"status": status}
    if status == "failed":
        changes["pending"] = None  # nothing more is done with it
    return state.model_copy(update=changes)


def settle_open_call(
    state: RunState, *, time_measured: bool = False
) -> RunState:
    """Charge a call whose reply was lost at its estimate, once.

    Closing the call is what prevents charging it twice. ``time_measured``
    means its duration is already in ``active_seconds``, because the process
    that made the call was still there to see it end.
    """
    call = state.open_model_call
    if call is None:
        return state
    usage = state.usage
    seconds = 0.0 if time_measured else call.max_seconds
    return state.evolve(
        open_model_call=None,
        usage=usage.model_copy(
            update={
                "unmeasured_calls": usage.unmeasured_calls + 1,
                "unpriced_calls": usage.unpriced_calls + 1,
                "assumed_tokens": usage.assumed_tokens + call.max_tokens,
                "assumed_seconds": usage.assumed_seconds + seconds,
            }
        ),
    )


class RunEvent(ContractModel):
    """One observable fact. Never holds raw rejected output or error text."""

    type: EventType
    step: NonNegativeInt
    role: Identifier | None
    details: dict[str, Any] = Field(default_factory=dict)
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RecordedEvent(RunEvent):
    """An event after the store has given it its place in the run."""

    sequence: Annotated[int, Field(strict=True, gt=0)]


def event_for(state: RunState, type_: EventType, **details: Any) -> RunEvent:
    return RunEvent(
        type=type_,
        step=state.usage.steps,
        role=state.current_role,
        details=details,
    )
