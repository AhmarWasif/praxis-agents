"""What a role may output, and the handoff record built from it.

These models check shape only. Whether a role may take an action right now
(route, tool grant, approval, limits) depends on the run: Milestone 3.3+.
"""

from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter

from praxis.workflow.fields import (
    ContractModel,
    Identifier,
    NonEmptyStr,
    ToolId,
    is_empty,
)


class EvidenceRef(ContractModel):
    """A pointer to something observed, or to a policy that was applied.

    The runtime checks that it exists and, for a requirement, that it belongs
    to the role citing it. It cannot check that the role followed the policy.
    """

    # "document" is always refused: roles are given requirements, never
    # documents. The kind is kept so that inventing one has a clear answer.
    kind: Literal["task_input", "tool_result", "document", "requirement"]
    ref: NonEmptyStr
    note: NonEmptyStr


class CallToolAction(ContractModel):
    """A request, not an execution."""

    action: Literal["call_tool"]
    tool_id: ToolId
    arguments: dict[str, Any]


class DelegateAction(ContractModel):
    """Coordinator asks one specialist to do a task."""

    action: Literal["delegate"]
    to_role: Identifier
    task: NonEmptyStr


class HandoffAction(ContractModel):
    """A role reports its work. The pattern decides who receives it."""

    action: Literal["handoff"]
    summary: NonEmptyStr
    findings: dict[str, Any]  # must match the sender's handoff_fields
    evidence: tuple[EvidenceRef, ...] = ()
    gaps: tuple[NonEmptyStr, ...] = ()
    recommended_next_action: NonEmptyStr | None = None


class FinishAction(ContractModel):
    action: Literal["finish"]
    summary: NonEmptyStr
    output: dict[str, Any]  # must match the workflow's output_fields
    evidence: tuple[EvidenceRef, ...] = Field(default=(), exclude_if=is_empty)


RoleAction = Annotated[
    CallToolAction | DelegateAction | HandoffAction | FinishAction,
    Field(discriminator="action"),
]

_ROLE_ACTION = TypeAdapter(RoleAction)


def parse_role_action(raw: object) -> RoleAction:
    """Parse untrusted role output. Raises ``pydantic.ValidationError``."""
    return _ROLE_ACTION.validate_python(raw)


class Handoff(ContractModel):
    """One message between roles.

    The model writes ``body``; the runtime fills in everything else, so a
    model cannot forge who a message is from.
    """

    handoff_id: NonEmptyStr
    from_role: Identifier
    to_role: Identifier
    body: Annotated[
        DelegateAction | HandoffAction, Field(discriminator="action")
    ]
