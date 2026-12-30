"""What a role may do right now. Pure functions: no model, no storage.

The model proposes; these rules decide. Nothing here changes a run.
"""

from pydantic import ValidationError
from pydantic_core import PydanticSerializationError

from praxis.runtime.state import Rejection, RejectionCode, RunState, Usage
from praxis.workflow.config import (
    CoordinatorOrchestration,
    ExecutionLimits,
    RoleDefinition,
    WorkflowConfig,
    allowed_next_roles,
    finishing_role,
)
from praxis.workflow.fields import FieldSpec, validate_payload
from praxis.workflow.messages import (
    CallToolAction,
    DelegateAction,
    EvidenceRef,
    FinishAction,
    HandoffAction,
    RoleAction,
    parse_role_action,
)

_MAX_REPORTED_ERRORS = 5
_MAX_ERROR_LENGTH = 200


class ActionRejected(Exception):
    def __init__(self, code: RejectionCode, message: str) -> None:
        self.rejection = Rejection(code=code, message=message)
        super().__init__(f"{code}: {message}")


def role_definition(config: WorkflowConfig, role_id: str) -> RoleDefinition:
    return next(role for role in config.roles if role.id == role_id)


def allowed_actions(config: WorkflowConfig, role_id: str) -> tuple[str, ...]:
    """Action kinds open to a role, apart from tool calls.

    Those depend on the tools the server can run: see ``ToolDispatcher``.
    """
    orchestration = config.orchestration
    if (
        isinstance(orchestration, CoordinatorOrchestration)
        and role_id == orchestration.coordinator
    ):
        return ("delegate", "finish")
    if role_id == finishing_role(config):
        return ("finish",)
    return ("handoff",)


def outstanding_specialists(state: RunState) -> tuple[str, ...]:
    """Required specialists that have not yet handed back.

    Only an accepted report FROM the specialist counts. Delegating to it, or
    a report that was rejected, does not.
    """
    orchestration = state.config.orchestration
    if not isinstance(orchestration, CoordinatorOrchestration):
        return ()
    reported = {
        handoff.from_role
        for handoff in state.handoffs
        if isinstance(handoff.body, HandoffAction)
    }
    return tuple(
        role
        for role in orchestration.required_specialists
        if role not in reported
    )


def check_action(state: RunState, raw: object) -> RoleAction:
    """Return the validated action, or raise ``ActionRejected``.

    A well-formed tool request is returned as is. That is not permission to
    run it: only ``ToolDispatcher.authorize`` can give that.
    """
    try:
        action = parse_role_action(raw)
    except ValidationError as error:
        raise ActionRejected("malformed_output", describe_errors(error)) from None
    try:
        action.model_dump_json()
    except PydanticSerializationError:
        # For example text with a lone surrogate: a valid Python string that
        # cannot be stored. It is the model's mistake, not a runtime bug.
        raise ActionRejected(
            "malformed_output", "contains data that cannot be stored as JSON"
        ) from None

    if isinstance(action, CallToolAction):
        return action

    config, role_id = state.config, state.current_role
    permitted = allowed_actions(config, role_id)
    if action.action not in permitted:
        raise ActionRejected(
            "action_not_allowed",
            f"{role_id} may only use: {', '.join(permitted)}",
        )

    match action:
        case DelegateAction():
            destinations = allowed_next_roles(config, role_id)
            if action.to_role not in destinations:
                raise ActionRejected(
                    "route_not_allowed",
                    f"{role_id} may only delegate to: "
                    f"{', '.join(destinations)}",
                )
            return action
        case HandoffAction():
            fields = role_definition(config, role_id).handoff_fields
            findings = _payload(fields, action.findings, "invalid_findings")
            _check_evidence(state, action.evidence)
            return action.model_copy(update={"findings": findings})
        case FinishAction():
            if missing := outstanding_specialists(state):
                raise ActionRejected(
                    "required_specialist_missing",
                    f"must hand back before finishing: {', '.join(missing)}",
                )
            output = _payload(
                config.output_fields, action.output, "invalid_final_output"
            )
            _check_evidence(state, action.evidence)
            return action.model_copy(update={"output": output})


def limit_blocking_call(usage: Usage, limits: ExecutionLimits) -> str | None:
    """Name the limit that leaves no room for another model call, if any."""
    if usage.model_calls >= limits.max_model_calls:
        return "max_model_calls"
    if usage.total_tokens >= limits.max_total_tokens:
        return "max_total_tokens"
    if usage.total_seconds >= limits.max_duration_seconds:
        return "max_duration_seconds"
    return None


def limit_overspent(usage: Usage, limits: ExecutionLimits) -> str | None:
    """Name the limit the last call went past, if any.

    This notices overspending; it cannot prevent it. A single call may exceed
    the token or time limit, and a call that never returns is never noticed.
    The adapter also caps each request, but from an estimate: together these
    are best-effort safeguards, not a guaranteed ceiling.
    """
    if usage.total_tokens > limits.max_total_tokens:
        return "max_total_tokens"
    if usage.total_seconds > limits.max_duration_seconds:
        return "max_duration_seconds"
    return None


def _payload(
    fields: tuple[FieldSpec, ...], payload: object, code: RejectionCode
) -> dict:
    try:
        return validate_payload(fields, payload)
    except ValidationError as error:
        raise ActionRejected(code, describe_errors(error)) from None


def _check_evidence(state: RunState, evidence: tuple[EvidenceRef, ...]) -> None:
    """A reference must name a supplied input, a successful tool call or a
    requirement assigned to the current role.

    This makes a citation valid. It does NOT show that the role complied with
    the requirement: that is a judgement, left to evaluation and people.

    Roles never receive documents, so any reference to one is invented.
    """
    role = role_definition(state.config, state.current_role)
    assigned = role.requirement_ids
    results = [call.id for call in state.tool_calls if call.status == "ok"]
    available = {
        "task_input": list(state.task_input),
        "tool_result": results,
        "requirement": assigned,
    }
    for item in evidence:
        if item.ref not in available.get(item.kind, ()):
            raise ActionRejected(
                "unknown_evidence",
                f"no such {item.kind}; available task_input references: "
                f"{', '.join(state.task_input)}; tool_result references: "
                f"{', '.join(results) or 'none'}"
                + (
                    f"; requirement references: {', '.join(assigned)}"
                    if assigned
                    else ""
                ),
            )


def describe_errors(error: ValidationError) -> str:
    """Field paths and reasons, shortened: they can echo model text."""
    return "; ".join(
        f"{'.'.join(map(str, item['loc'])) or '(root)'}: {item['msg']}"[
            :_MAX_ERROR_LENGTH
        ]
        for item in error.errors(include_input=False)[:_MAX_REPORTED_ERRORS]
    )
