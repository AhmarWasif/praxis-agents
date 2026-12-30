"""What the Architect may propose. Not a workflow yet: see ``compile.py``.

It has no place for limits, approval rules, the objective or the wording of a
requirement, so the model cannot choose them. Every field is required.
"""

from typing import Literal

from praxis.workflow.fields import (
    ContractModel,
    FieldType,
    Identifier,
    NonEmptyStr,
)


class ProposedField(ContractModel):
    name: Identifier
    type: FieldType
    description: NonEmptyStr
    allowed_values: tuple[NonEmptyStr, ...]  # for "enum" only
    required: bool


class ProposedRole(ContractModel):
    id: Identifier
    position: Literal["step", "coordinator", "specialist"]
    must_report: bool  # a specialist the coordinator may not skip
    goal: NonEmptyStr
    responsibilities: tuple[NonEmptyStr, ...]
    instructions: NonEmptyStr
    requirement_ids: tuple[str, ...]
    tools: tuple[str, ...]
    handoff_fields: tuple[ProposedField, ...]


class NeedDecision(ContractModel):
    """How one need is met, or that it is not."""

    need_id: str
    decision: Literal["tool", "task_input", "recommend_only", "unsupported"]
    reason: NonEmptyStr
    tools: tuple[str, ...]
    input_fields: tuple[str, ...]


class WorkflowProposal(ContractModel):
    name: NonEmptyStr
    rationale: NonEmptyStr
    pattern: Literal["sequential", "coordinator"]
    input_fields: tuple[ProposedField, ...]
    output_fields: tuple[ProposedField, ...]
    roles: tuple[ProposedRole, ...]  # in running order, for "sequential"
    needs: tuple[NeedDecision, ...]
