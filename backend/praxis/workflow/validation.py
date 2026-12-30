"""Turns untrusted data into a checked WorkflowConfig, or explains why not.

Two stages: shape (Pydantic), then meaning (the ``_check_*`` functions). No
model calls and no knowledge of any business process.

Passing means a workflow is safe to attempt. It does not mean the design is
good, and it does not approve any tool call.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Literal

from pydantic import ValidationError

from praxis.workflow.config import (
    CoordinatorOrchestration,
    ExecutionLimits,
    NonNegativeInt,
    PositiveInt,
    SequentialOrchestration,
    WorkflowConfig,
    finishing_role,
    minimum_steps,
)
from praxis.workflow.fields import ContractModel, FieldSpec
from praxis.workflow.tools import ToolCatalog

IssueCode = Literal[
    "invalid_structure",
    "duplicate_role",
    "unknown_role",
    "unused_role",
    "duplicate_route_role",
    "coordinator_is_specialist",
    "required_specialist_not_listed",
    "unregistered_tool",
    "tool_not_allowed",
    "approval_tool_not_allowed",
    "duplicate_field",
    "duplicate_requirement",
    "unknown_requirement",
    "duplicate_requirement_reference",
    "unassigned_requirement",
    "missing_handoff_fields",
    "unexpected_handoff_fields",
    "limit_exceeds_cap",
    "limit_too_low",
]


class PlatformCaps(ExecutionLimits):
    """Highest limits any workflow may ask for. Owned by the server.

    Defaults are enforced, but their values are placeholders until they are
    calibrated with real usage in the evaluation phase.
    """

    max_steps: PositiveInt = 20
    max_model_calls: PositiveInt = 40
    max_tool_calls: NonNegativeInt = 40
    max_total_tokens: PositiveInt = 200_000
    max_duration_seconds: PositiveInt = 600


class ValidationIssue(ContractModel):
    code: IssueCode
    path: str
    message: str


class WorkflowValidationError(ValueError):
    def __init__(self, issues: Sequence[ValidationIssue]) -> None:
        self.issues = tuple(issues)
        super().__init__(
            "; ".join(f"{i.code} at {i.path}: {i.message}" for i in self.issues)
        )


def load_workflow(
    raw: object, *, catalog: ToolCatalog, caps: PlatformCaps
) -> WorkflowConfig:
    """Return a checked config or raise ``WorkflowValidationError``.

    Call this again at the start of every run: the catalog or caps may have
    changed since the config was saved.
    """
    try:
        config = WorkflowConfig.model_validate(raw)
    except ValidationError as error:
        raise WorkflowValidationError(
            [
                _issue(
                    "invalid_structure",
                    ".".join(str(part) for part in detail["loc"]) or "(root)",
                    detail["msg"],
                )
                for detail in error.errors()
            ]
        ) from None

    routing_issues = _check_roles_and_routing(config)
    issues = [
        *routing_issues,
        *_check_fields(config),
        *_check_requirements(config),
        *_check_tools(config, catalog),
        *_check_caps(config, caps),
    ]
    # These two rely on sound routing; otherwise they would only add noise.
    if not routing_issues:
        issues += _check_handoff_contracts(config)
        issues += _check_limits_allow_completion(config)

    if issues:
        raise WorkflowValidationError(issues)
    return config


def _issue(code: IssueCode, path: str, message: str) -> ValidationIssue:
    return ValidationIssue(code=code, path=path, message=message)


def _duplicates(values: Iterable[str]) -> list[str]:
    return [value for value, count in Counter(values).items() if count > 1]


def _check_roles_and_routing(config: WorkflowConfig) -> list[ValidationIssue]:
    defined = [role.id for role in config.roles]
    issues = [
        _issue("duplicate_role", "roles", f"role '{role}' is defined twice")
        for role in _duplicates(defined)
    ]

    # Every place the orchestration names roles, by path.
    match config.orchestration:
        case SequentialOrchestration(steps=steps):
            references = {"orchestration.steps": steps}
        case CoordinatorOrchestration() as team:
            references = {
                "orchestration.coordinator": (team.coordinator,),
                "orchestration.specialists": team.specialists,
                "orchestration.required_specialists": team.required_specialists,
            }
            if team.coordinator in team.specialists:
                issues.append(
                    _issue(
                        "coordinator_is_specialist",
                        "orchestration.specialists",
                        f"'{team.coordinator}' cannot delegate to itself",
                    )
                )
            for role in team.required_specialists:
                if role not in team.specialists:
                    issues.append(
                        _issue(
                            "required_specialist_not_listed",
                            "orchestration.required_specialists",
                            f"'{role}' is not one of the specialists",
                        )
                    )

    for path, names in references.items():
        for role in _duplicates(names):
            issues.append(
                _issue("duplicate_route_role", path, f"'{role}' appears twice")
            )
        for role in dict.fromkeys(names):
            if role not in defined:
                issues.append(
                    _issue("unknown_role", path, f"no role named '{role}'")
                )

    routed = {role for names in references.values() for role in names}
    for role in dict.fromkeys(defined):
        if role not in routed:
            issues.append(
                _issue("unused_role", "roles", f"'{role}' can never run")
            )
    return issues


def _check_fields(config: WorkflowConfig) -> list[ValidationIssue]:
    groups: list[tuple[str, tuple[FieldSpec, ...]]] = [
        ("input_fields", config.input_fields),
        ("output_fields", config.output_fields),
    ]
    groups += [
        (f"roles.{index}.handoff_fields", role.handoff_fields)
        for index, role in enumerate(config.roles)
    ]
    return [
        _issue("duplicate_field", path, f"field '{name}' is declared twice")
        for path, fields in groups
        for name in _duplicates(field.name for field in fields)
    ]


def _check_requirements(config: WorkflowConfig) -> list[ValidationIssue]:
    """Every policy is unique and is given to at least one role."""
    defined = [item.id for item in config.requirements]
    issues = [
        _issue(
            "duplicate_requirement", "requirements", f"'{name}' is defined twice"
        )
        for name in _duplicates(defined)
    ]
    for index, role in enumerate(config.roles):
        path = f"roles.{index}.requirement_ids"
        issues += [
            _issue(
                "duplicate_requirement_reference",
                path,
                f"'{name}' appears twice",
            )
            for name in _duplicates(role.requirement_ids)
        ]
        issues += [
            _issue("unknown_requirement", path, f"no requirement '{name}'")
            for name in dict.fromkeys(role.requirement_ids)
            if name not in defined
        ]
    assigned = {name for role in config.roles for name in role.requirement_ids}
    issues += [
        _issue(
            "unassigned_requirement",
            "requirements",
            f"no role is given '{name}'",
        )
        for name in dict.fromkeys(defined)
        if name not in assigned
    ]
    return issues


def _check_tools(
    config: WorkflowConfig, catalog: ToolCatalog
) -> list[ValidationIssue]:
    """Permission checks only. Approval is decided per call, at run time."""
    issues = [
        _issue(
            "unregistered_tool",
            "allowed_tools",
            f"the server has no tool '{tool}'",
        )
        for tool in config.allowed_tools
        if tool not in catalog
    ]
    for index, role in enumerate(config.roles):
        issues += [
            _issue(
                "tool_not_allowed",
                f"roles.{index}.tools",
                f"'{tool}' is not in this workflow's allowed_tools",
            )
            for tool in role.tools
            if tool not in config.allowed_tools
        ]
    issues += [
        _issue(
            "approval_tool_not_allowed",
            "extra_approval_tools",
            f"'{tool}' is not in this workflow's allowed_tools",
        )
        for tool in config.extra_approval_tools
        if tool not in config.allowed_tools
    ]
    return issues


def _check_caps(
    config: WorkflowConfig, caps: PlatformCaps
) -> list[ValidationIssue]:
    issues = []
    for name in ExecutionLimits.model_fields:
        value, cap = getattr(config.limits, name), getattr(caps, name)
        if value > cap:
            issues.append(
                _issue(
                    "limit_exceeds_cap",
                    f"limits.{name}",
                    f"{value} is above the platform cap of {cap}",
                )
            )
    return issues


def _check_handoff_contracts(config: WorkflowConfig) -> list[ValidationIssue]:
    finisher = finishing_role(config)
    issues = []
    for index, role in enumerate(config.roles):
        path = f"roles.{index}.handoff_fields"
        if role.id == finisher and role.handoff_fields:
            issues.append(
                _issue(
                    "unexpected_handoff_fields",
                    path,
                    f"'{role.id}' finishes the run; use output_fields",
                )
            )
        elif role.id != finisher and not role.handoff_fields:
            issues.append(
                _issue(
                    "missing_handoff_fields",
                    path,
                    f"'{role.id}' must declare what it hands on",
                )
            )
    return issues


def _check_limits_allow_completion(
    config: WorkflowConfig,
) -> list[ValidationIssue]:
    needed = minimum_steps(config)
    # Every step needs at least one model call.
    return [
        _issue(
            "limit_too_low",
            f"limits.{name}",
            f"this workflow needs at least {needed} to finish",
        )
        for name in ("max_steps", "max_model_calls")
        if getattr(config.limits, name) < needed
    ]
