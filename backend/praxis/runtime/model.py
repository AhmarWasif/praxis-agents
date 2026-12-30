"""The boundary between the runtime and any language model.

A request is structured data, not a prompt. Turning it into a provider's
message format is the adapter's job.
"""

from decimal import Decimal
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field

from praxis.runtime.rules import (
    allowed_actions,
    outstanding_specialists,
    role_definition,
)
from praxis.runtime.state import (
    ModelPin,
    OpenModelCall,
    Rejection,
    RunState,
    StepTurn,
)
from praxis.workflow.config import (
    NonNegativeInt,
    Requirement,
    RoleDefinition,
    allowed_next_roles,
    finishing_role,
)
from praxis.workflow.fields import ContractModel, FieldSpec, is_empty
from praxis.workflow.messages import Handoff
from praxis.workflow.tools import ToolDeclaration


class ModelRequest(ContractModel):
    """Everything a role is given for one model call.

    ``task_input``, ``handoffs`` and tool results are untrusted data, not
    instructions. ``requirements`` are policies to apply, but their text comes
    from documents, so it cannot change what the platform allows.
    """

    objective: str
    role: RoleDefinition
    # Only the ones assigned to this role, in the workflow's order.
    requirements: tuple[Requirement, ...] = Field(
        default=(), exclude_if=is_empty
    )
    task_input: dict[str, Any]
    # Every accepted handoff so far, oldest first. The last one is always
    # the one that activated this role.
    handoffs: tuple[Handoff, ...]
    allowed_actions: tuple[str, ...]
    allowed_destinations: tuple[str, ...]
    # Shape of "output" for the finishing role, otherwise of "findings".
    result_fields: tuple[FieldSpec, ...]
    outstanding_specialists: tuple[str, ...]
    # Why the last reply was refused. Also in step_turns, unless that reply
    # was unusable and therefore left out of the conversation.
    correction: Rejection | None
    # Only tools the role may use. One that writes only asks the owner.
    tools: tuple[ToolDeclaration, ...] = ()
    # This step so far, oldest first. It only ever grows during a step.
    step_turns: tuple[StepTurn, ...] = ()
    # What is left of the run's budgets, for capping this one call.
    remaining_tokens: NonNegativeInt
    remaining_seconds: Annotated[float, Field(ge=0)]


class ModelResponse(ContractModel):
    output: Any  # untrusted until rules.check_action accepts it
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    # Only "complete" output may be used. "truncated" and "unusable" replies
    # are discarded whole, including any tool request inside them.
    stop: Literal[
        "complete", "truncated", "unusable", "refused", "multiple_tool_calls"
    ] = "complete"
    model: str | None = None
    request_id: str | None = None
    cost_usd: Annotated[Decimal, Field(ge=0)] | None = None  # None: unknown
    continuation: str | None = Field(default=None, repr=False)  # see StepTurn


class ModelError(Exception):
    """The provider call failed. Adapters translate their errors into this.

    Only the engine retries, so that every attempt is counted. An adapter must
    make at most one provider request per ``complete`` call.
    """

    def __init__(
        self,
        message: str = "",
        *,
        kind: str | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        may_be_billed: bool = False,
    ) -> None:
        # Safe to record, unlike the message: a name, never provider text.
        self.kind = kind or type(self).__name__
        self.retryable = retryable
        self.retry_after = retry_after
        self.may_be_billed = may_be_billed
        super().__init__(message)


class TokenBudgetTooSmall(ModelError):
    """Too few tokens are left for a useful reply. Nothing was sent."""


class Model(Protocol):
    @property
    def pin(self) -> ModelPin:
        """What this model is and how it is called. Must not change."""
        ...

    def estimate(self, request: ModelRequest) -> OpenModelCall:
        """A high estimate of what this call may use. Sends nothing."""
        ...

    def complete(self, request: ModelRequest) -> ModelResponse:
        """Make one model call. Raises ``ModelError`` if it fails."""
        ...


def build_request(
    state: RunState, tools: tuple[ToolDeclaration, ...] = ()
) -> ModelRequest:
    """Assemble the current role's context from the run state."""
    config, role_id = state.config, state.current_role
    role = role_definition(config, role_id)
    finishes = role_id == finishing_role(config)
    actions = allowed_actions(config, role_id)
    limits, usage = config.limits, state.usage
    request = ModelRequest(
        objective=config.objective,
        role=role,
        requirements=tuple(
            item
            for item in config.requirements
            if item.id in role.requirement_ids
        ),
        task_input=state.task_input,
        handoffs=state.handoffs,
        allowed_actions=("call_tool", *actions) if tools else actions,
        allowed_destinations=allowed_next_roles(config, role_id),
        result_fields=config.output_fields if finishes else role.handoff_fields,
        outstanding_specialists=outstanding_specialists(state),
        correction=state.correction,
        tools=tools,
        step_turns=state.step_turns,
        remaining_tokens=max(0, limits.max_total_tokens - usage.total_tokens),
        remaining_seconds=max(
            0.0, limits.max_duration_seconds - usage.total_seconds
        ),
    )
    # A copy, so a model implementation cannot edit the run through it.
    return request.model_copy(deep=True)
