"""Workflow configuration: what a run is allowed to do.

This is not execution state. Current role, saved handoffs, tool results and
usage so far belong to a run: see ``praxis/runtime/state.py``.
"""

import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from praxis.workflow.fields import (
    ContractModel,
    FieldSpec,
    Identifier,
    NonEmptyStr,
    ToolId,
    is_empty,
)
from praxis.workflow.tools import ToolCatalog

PositiveInt = Annotated[int, Field(strict=True, gt=0)]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
RequirementId = Annotated[
    str, StringConstraints(pattern=r"^R[1-9][0-9]{0,2}$")
]
SectionId = Annotated[
    str, StringConstraints(pattern=r"^D[1-9][0-9]*-S[0-9]{3,}$")
]


class QuoteSource(ContractModel):
    """The document's own words, and the section they are in.

    This only has the right shape. Whether the quote is really there can be
    checked only against the documents, before a workflow is built from them.
    """

    kind: Literal["quote"]
    section_id: SectionId
    quote: NonEmptyStr


class OwnerDecisionSource(ContractModel):
    """What the owner decided, in their words. Not found in any document."""

    kind: Literal["owner_decision"]
    text: NonEmptyStr


class Requirement(ContractModel):
    """One policy the workflow must follow, and where it comes from."""

    id: RequirementId
    statement: NonEmptyStr
    applicability: NonEmptyStr  # when it applies
    sources: tuple[
        Annotated[
            QuoteSource | OwnerDecisionSource, Field(discriminator="kind")
        ],
        ...,
    ] = Field(min_length=1)


class RoleDefinition(ContractModel):
    id: Identifier
    goal: NonEmptyStr
    responsibilities: tuple[NonEmptyStr, ...] = Field(min_length=1)
    instructions: NonEmptyStr
    # Permission to REQUEST these tools. Not approval to execute them.
    tools: tuple[ToolId, ...] = ()
    # Findings this role hands on. Empty only for the finishing role, whose
    # result is described by WorkflowConfig.output_fields instead.
    handoff_fields: tuple[FieldSpec, ...] = ()
    # The policies this role is shown and may cite. It never sees the others.
    requirement_ids: tuple[RequirementId, ...] = Field(
        default=(), exclude_if=is_empty
    )
    max_model_calls_per_step: PositiveInt


class SequentialOrchestration(ContractModel):
    """Roles run in order. A single step is the single-agent baseline."""

    pattern: Literal["sequential"]
    steps: tuple[Identifier, ...] = Field(min_length=1)


class CoordinatorOrchestration(ContractModel):
    """A coordinator delegates to specialists, which report back to it.

    The runtime must refuse to finish until every required specialist has
    handed back. With none required, the coordinator may finish directly.
    """

    pattern: Literal["coordinator"]
    coordinator: Identifier
    specialists: tuple[Identifier, ...] = Field(min_length=1)
    required_specialists: tuple[Identifier, ...] = ()


Orchestration = Annotated[
    SequentialOrchestration | CoordinatorOrchestration,
    Field(discriminator="pattern"),
]


class ExecutionLimits(ContractModel):
    """Per-run ceilings. One step is one activation of one role."""

    max_steps: PositiveInt
    max_model_calls: PositiveInt
    max_tool_calls: NonNegativeInt
    max_total_tokens: PositiveInt
    max_duration_seconds: PositiveInt


class WorkflowConfig(ContractModel):
    schema_version: Literal["1"]
    name: NonEmptyStr
    objective: NonEmptyStr
    input_fields: tuple[FieldSpec, ...] = Field(min_length=1)
    output_fields: tuple[FieldSpec, ...] = Field(min_length=1)
    roles: tuple[RoleDefinition, ...] = Field(min_length=1)
    orchestration: Orchestration
    allowed_tools: tuple[ToolId, ...] = ()
    # Adds approval on top of the server's rules. Cannot remove any.
    extra_approval_tools: tuple[ToolId, ...] = ()
    requirements: tuple[Requirement, ...] = Field(
        default=(), exclude_if=is_empty
    )
    limits: ExecutionLimits


def config_sha256(config: WorkflowConfig) -> str:
    """Identifies a snapshot. Saved runs depend on it: see tests/compat."""
    text = json.dumps(config.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def entry_role(config: WorkflowConfig) -> str:
    match config.orchestration:
        case SequentialOrchestration(steps=steps):
            return steps[0]
        case CoordinatorOrchestration(coordinator=coordinator):
            return coordinator


def finishing_role(config: WorkflowConfig) -> str:
    """The only role that may end the run."""
    match config.orchestration:
        case SequentialOrchestration(steps=steps):
            return steps[-1]
        case CoordinatorOrchestration(coordinator=coordinator):
            return coordinator


def allowed_next_roles(config: WorkflowConfig, role_id: str) -> tuple[str, ...]:
    """Legal destinations from a role. Raises ``ValueError`` if not routed."""
    match config.orchestration:
        case SequentialOrchestration(steps=steps) if role_id in steps:
            position = steps.index(role_id)
            return steps[position + 1 : position + 2]
        case CoordinatorOrchestration() as team if role_id == team.coordinator:
            return team.specialists
        case CoordinatorOrchestration() as team if role_id in team.specialists:
            return (team.coordinator,)
    raise ValueError(f"role is not part of the orchestration: {role_id}")


def minimum_steps(config: WorkflowConfig) -> int:
    """Fewest role activations in which this workflow could finish."""
    match config.orchestration:
        case SequentialOrchestration(steps=steps):
            return len(steps)
        case CoordinatorOrchestration(required_specialists=required):
            # One opening turn, then out-and-back per required specialist.
            return 1 + 2 * len(required)


def requires_owner_approval(
    config: WorkflowConfig, catalog: ToolCatalog, tool_id: str
) -> bool:
    """Whether a call to this tool must pause for owner approval.

    The server's rule is read from the catalog and a config can only add to
    it. Being granted a tool never answers this question. Raises ``KeyError``
    for an unregistered tool.
    """
    return (
        catalog.get(tool_id).requires_approval
        or tool_id in config.extra_approval_tools
    )
