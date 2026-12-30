"""What the API may show about a run.

Two different things are returned, and they must not be confused:

- **Metadata** (events, failures, usage). Every value is checked against the
  form we expect: a number, a known word or an ID. Anything else is left out,
  so free text from a model, a tool or an error cannot appear here.
- **The model's result** (``RunResult``). It is what the caller asked for, so
  it is passed on. It is untrusted text and may quote sensitive data.
"""

import json
import math
import re
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, get_args
from uuid import UUID

import anthropic
from pydantic import Field, ValidationError

from praxis.db.store import RunRecord
from praxis.runtime.state import (
    EventType,
    FailureCode,
    RecordedEvent,
    RejectionCode,
    RunFailure,
    RunStatus,
    Usage,
)
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT
from praxis.tools.issues import GET_ISSUE, LIST_COMMENTS
from praxis.workflow.config import ExecutionLimits
from praxis.workflow.fields import ContractModel

# --- Checks for one value -------------------------------------------------------

Check = Callable[[Any], bool]


def _word(*known: str) -> Check:
    return lambda value: isinstance(value, str) and value in known


def _form(pattern: str) -> Check:
    compiled = re.compile(pattern)
    return lambda value: (
        isinstance(value, str) and compiled.fullmatch(value) is not None
    )


def _count(value: Any) -> bool:
    return type(value) is int and 0 <= value < 10**12


def _seconds(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _flag(value: Any) -> bool:
    return isinstance(value, bool)


def _money(value: Any) -> bool:
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return False
    return amount.is_finite() and amount >= 0


def _list_of(check: Check) -> Check:
    return lambda value: (
        isinstance(value, list) and len(value) <= 100 and all(map(check, value))
    )


# The names of exception classes: Anthropic's, and those of our own adapter.
_MODEL_ERRORS = {
    name
    for name, item in vars(anthropic).items()
    if isinstance(item, type) and issubclass(item, Exception)
} | {"ModelError", "TokenBudgetTooSmall", "UnexpectedResponse", "spending_limit"}

# Codes written by our own tool handlers. A test keeps this list complete.
TOOL_ERRORS = {
    "bad_response",
    "invalid_comment",
    "invalid_issue_number",
    "invalid_labels",
    "issue_not_allowed",
    "label_missing",
    "label_not_allowed",
    "moved",
    "not_authorized",
    "not_found",
    "out_of_scope",
    "pull_request",
    "rate_limited",
    "response_too_large",
    "result_too_large",
    "timeout",
    "too_many_comments",
    "unavailable",
    "unexpected_status",
    "unusable_result",
    "write_limit",
    "writes_disabled",
}

_role = _form(r"[a-z][a-z0-9_]{0,63}")  # from the caller's own workflow
_handoff_id = _form(r"h[0-9]{1,6}")
_tool = {
    "tool_call_id": _form(r"t[0-9]{1,6}"),
    "tool_id": _word(GET_ISSUE, LIST_COMMENTS, ADD_LABELS, CREATE_COMMENT),
}
_action = {"action_id": _form(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")}
_limit = _word(*ExecutionLimits.model_fields, "max_model_calls_per_step")

# --- Events ---------------------------------------------------------------------

# Fields that may be shown, for every event type. Not listed means not shown.
EVENT_FIELDS: dict[EventType, dict[str, Check]] = {
    "run_queued": {},
    "run_started": {},
    "run_interrupted": {
        "during": _word("between_calls", "model_call", "tool_call"),
        "assumed_tokens": _count,
        **_tool,
        **_action,
    },
    "run_resumed": {},
    "role_activated": {},
    "model_call_started": {
        "call": _count,
        "handoffs_in_context": _list_of(_handoff_id),
    },
    "model_call_completed": {
        "input_tokens": _count,
        "output_tokens": _count,
        "stop": _word(
            "complete",
            "truncated",
            "unusable",
            "refused",
            "multiple_tool_calls",
        ),
        "model": _form(r"claude-[a-z0-9-]{1,60}"),
        "cost_usd": _money,
    },
    "model_call_failed": {
        "error": _word(*_MODEL_ERRORS),
        "retry": _flag,
        "assumed_tokens": _count,
    },
    "output_rejected": {"code": _word(*get_args(RejectionCode))},
    # Not the tool's name: the model wrote it.
    "tool_request_blocked": {"reason": _word(*get_args(FailureCode))},
    "tool_call_started": {
        **_tool,
        **_action,
        "mode": _word("sandbox", "live"),
    },
    "tool_call_completed": {
        **_tool,
        **_action,
        "mode": _word("sandbox", "live"),
        "status": _word("ok", "error"),
        "error": _word(*TOOL_ERRORS, "not_sent"),
        "result_chars": _count,
        "seconds": _seconds,
    },
    "approval_requested": {
        **_tool,
        **_action,
        "mode": _word("sandbox", "live"),
    },
    "approval_granted": {**_tool, **_action},
    "approval_rejected": {**_tool, **_action},
    "approval_expired": {**_tool, **_action},
    "action_outcome_unknown": {**_tool, **_action},
    "action_reconciled": {
        **_tool,
        **_action,
        "found": _flag,
        "outcome": _word(
            "performed", "not_performed", "not_sent", "not_observed"
        ),
    },
    "handoff_recorded": {
        "handoff_id": _handoff_id,
        "kind": _word("delegate", "handoff"),
        "from_role": _role,
        "to_role": _role,
    },
    "run_succeeded": {},
    "run_failed": {
        "code": _word(*get_args(FailureCode)),
        "limit": _limit,
        "tool_id": _tool["tool_id"],
    },
}


class EventView(ContractModel):
    sequence: int
    type: EventType
    step: int
    role: str | None
    at: datetime
    details: dict[str, Any]


class EventList(ContractModel):
    run_id: str
    events: list[EventView]


def event_view(event: RecordedEvent) -> EventView:
    checks = EVENT_FIELDS.get(event.type, {})
    return EventView(
        sequence=event.sequence,
        type=event.type,
        step=event.step,
        role=event.role,
        at=event.at,
        details=only_expected(event.details, checks),
    )


def only_expected(
    details: dict[str, Any], checks: dict[str, Check]
) -> dict[str, Any]:
    return {
        name: value
        for name, value in details.items()
        if name in checks and checks[name](value)
    }


# --- Runs -----------------------------------------------------------------------

# Fixed sentences. The stored messages are for the operator, not the API.
FAILURE_TEXT: dict[FailureCode, str] = {
    "output_rejected": "a role ran out of attempts to give a valid reply",
    "limit_exceeded": "a limit of the workflow was reached",
    "model_error": "the model service failed",
    "model_refused": "the model declined to reply",
    "multiple_tool_calls": "the model asked for several tools at once",
    "tools_unavailable": "no tools are connected",
    "approval_unavailable": "the tool needs an approval, which this server "
    "does not offer for it",
    "approval_expired": "nobody approved the action in time, or it was not "
    "sent in time; nothing was written",
    "approval_invalid": "the approval did not fit what was about to be "
    "written; nothing was written",
    "scope_violation": "the tools belong to another scope",
    "tool_error": "a tool failed and the run could not go on",
    "internal_error": "an unexpected error in Praxis",
    "interrupted": "ended by an operator after an interruption",
    "tool_changed": "a tool this workflow uses was changed or removed after "
    "the run was queued",
    "limit_lowered": "the platform now allows less than this workflow needs",
    "workflow_refused": "this workflow no longer passes the platform's checks",
}


class FailureView(ContractModel):
    code: FailureCode
    message: str
    limit: str | None
    rejection_code: RejectionCode | None


class UsageView(ContractModel):
    steps: int
    model_calls: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    active_seconds: float
    cost_usd: Decimal = Field(
        description="Estimated from list prices, for priced calls only."
    )
    unpriced_calls: int
    unmeasured_calls: int = Field(
        description="Calls whose reply was lost. Their real use is unknown."
    )
    assumed_tokens: int = Field(
        description="An estimate for unmeasured calls. Counts toward limits."
    )
    assumed_seconds: float


class RunResult(ContractModel):
    """Written by a model. Untrusted: it may be wrong, may hold instructions
    and may quote sensitive data from what the model read.
    """

    summary: str | None
    output: dict[str, Any] | None


class RunCreated(ContractModel):
    run_id: str
    status: RunStatus


class RunView(ContractModel):
    run_id: str
    status: RunStatus = Field(
        description="'awaiting_approval' waits for the owner. 'interrupted' "
        "waits for an operator. 'running' is the last saved status. It does not prove "
        "that a worker is still alive."
    )
    current_role: str | None
    snapshot_id: UUID
    tool_mode: str | None
    model: str
    created_at: datetime
    updated_at: datetime
    usage: UsageView
    failure: FailureView | None
    result: RunResult | None = Field(
        description="Untrusted model text, only for a run that succeeded."
    )


def run_view(record: RunRecord) -> RunView:
    """Built field by field, so new state is private until added here."""
    state = record.state
    return RunView(
        run_id=state.run_id,
        status=state.status,
        current_role=state.current_role,
        snapshot_id=record.snapshot_id,
        tool_mode=state.tool_scope.mode if state.tool_scope else None,
        model=state.model_pin.model,
        created_at=record.created_at,
        updated_at=record.updated_at,
        usage=_usage(state.usage),
        failure=_failure(state.failure) if state.failure else None,
        result=RunResult(summary=state.final_summary, output=state.output)
        if state.status == "succeeded"
        else None,
    )


def _usage(usage: Usage) -> UsageView:
    return UsageView(
        **{name: getattr(usage, name) for name in UsageView.model_fields}
    )


def _failure(failure: RunFailure) -> FailureView:
    return FailureView(
        code=failure.code,
        message=FAILURE_TEXT[failure.code],
        limit=failure.limit if _limit(failure.limit) else None,
        rejection_code=failure.rejection.code if failure.rejection else None,
    )


# --- Refused requests -----------------------------------------------------------


class Problem(ContractModel):
    """What is wrong and where. Never repeats what was sent."""

    path: str
    code: str


def property_names(schema: Any) -> set[str]:
    """Every property name in a JSON schema."""
    if isinstance(schema, list):
        return set().union(*map(property_names, schema))
    if not isinstance(schema, dict):
        return set()
    properties = schema.get("properties")
    own = set(properties) if isinstance(properties, dict) else set()
    return own.union(*map(property_names, schema.values()))


def safe_path(parts: tuple[Any, ...], known: set[str]) -> str:
    """Positions and names we know. Any other name becomes "?"."""
    return ".".join(
        str(part) if type(part) is int or part in known else "?"
        for part in parts
    )


def input_problems(error: ValidationError) -> list[Problem]:
    """What a workflow's declared input fields refuse."""
    problems = []
    for item in error.errors(include_input=False, include_url=False):
        # Names declared by the workflow, except one that should not be there.
        known = {"input", *(p for p in item["loc"] if isinstance(p, str))}
        if item["type"] == "extra_forbidden":
            known = {"input"}
        path = safe_path(("input", *item["loc"]), known)
        problems.append(Problem(path=path, code=item["type"]))
    return problems


def storable(value: Any) -> bool:
    """Broken Unicode passes as text in Python but cannot be saved."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        return False
    return True
