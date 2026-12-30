"""Invalid configs. Each case makes one change to a valid fixture."""

from typing import get_args

import pytest
from pydantic import ValidationError

from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import (
    IssueCode,
    PlatformCaps,
    WorkflowValidationError,
    load_workflow,
)


def issues_for(raw, catalog, caps):
    with pytest.raises(WorkflowValidationError) as caught:
        load_workflow(raw, catalog=catalog, caps=caps)
    return caught.value.issues


def requirement(name="R1", **changes):
    quote = {"kind": "quote", "section_id": "D1-S001", "quote": "A tax form."}
    return {
        "id": name,
        "statement": "A tax form is required.",
        "applicability": "Every vendor.",
        "sources": [quote],
        **changes,
    }


def add_requirements(config, *items, first_role=()):
    config.update(requirements=list(items))
    config["roles"][0].update(requirement_ids=list(first_role))


# (name, change to the sequential fixture, path that must be reported)
STRUCTURE_CASES = [
    ("missing objective", lambda c: c.pop("objective"), "objective"),
    ("blank objective", lambda c: c.update(objective="  "), "objective"),
    ("no roles", lambda c: c.update(roles=[]), "roles"),
    ("no input fields", lambda c: c.update(input_fields=[]), "input_fields"),
    ("unknown field", lambda c: c.update(python_code="x"), "python_code"),
    ("wrong version", lambda c: c.update(schema_version="2"), "schema_version"),
    (
        "no responsibilities",
        lambda c: c["roles"][0].update(responsibilities=[]),
        "roles.0.responsibilities",
    ),
    (
        "bad role ID",
        lambda c: c["roles"][0].update(id="Bad Role"),
        "roles.0.id",
    ),
    (
        "unsupported pattern",
        lambda c: c["orchestration"].update(pattern="parallel"),
        "orchestration",
    ),
    (
        "field from the other pattern",
        lambda c: c["orchestration"].update(coordinator="risk_assessor"),
        "orchestration.sequential.coordinator",
    ),
    (
        "no steps",
        lambda c: c["orchestration"].update(steps=[]),
        "orchestration.sequential.steps",
    ),
    (
        "requirement ID in another form",
        lambda c: add_requirements(c, requirement("policy-1")),
        "requirements.0.id",
    ),
    (
        "requirement without a source",
        lambda c: add_requirements(c, requirement(sources=[])),
        "requirements.0.sources",
    ),
    (
        "requirement that does not say when it applies",
        lambda c: add_requirements(c, requirement(applicability=" ")),
        "requirements.0.applicability",
    ),
    (
        "owner decision that claims to be in a document",
        lambda c: add_requirements(
            c,
            requirement(
                sources=[
                    {
                        "kind": "owner_decision",
                        "text": "x",
                        "section_id": "D1-S001",
                    },
                    *requirement()["sources"],
                ]
            ),
        ),
        "requirements.0.sources.0.owner_decision.section_id",
    ),
    ("zero limit", lambda c: c["limits"].update(max_steps=0), "limits.max_steps"),
    (
        "negative limit",
        lambda c: c["limits"].update(max_tool_calls=-1),
        "limits.max_tool_calls",
    ),
    (
        "string limit",
        lambda c: c["limits"].update(max_steps="3"),
        "limits.max_steps",
    ),
    (
        "boolean limit",
        lambda c: c["limits"].update(max_steps=True),
        "limits.max_steps",
    ),
    (
        "missing limit",
        lambda c: c["limits"].pop("max_total_tokens"),
        "limits.max_total_tokens",
    ),
    (
        "enum without values",
        lambda c: c["output_fields"][0].pop("allowed_values"),
        "output_fields.0",
    ),
    (
        "values on a non-enum",
        lambda c: c["output_fields"][1].update(allowed_values=["x"]),
        "output_fields.1",
    ),
]


@pytest.mark.parametrize(
    ("change", "path"),
    [case[1:] for case in STRUCTURE_CASES],
    ids=[case[0] for case in STRUCTURE_CASES],
)
def test_invalid_structure(change, path, sequential, catalog, caps) -> None:
    change(sequential)
    issues = issues_for(sequential, catalog, caps)
    assert [(i.code, i.path) for i in issues] == [("invalid_structure", path)]


def test_non_object_input_is_rejected(catalog, caps) -> None:
    issues = issues_for("not a config", catalog, caps)
    assert [(i.code, i.path) for i in issues] == [
        ("invalid_structure", "(root)")
    ]


# (name, fixture, change, exact set of codes expected)
MEANING_CASES = [
    (
        "duplicate role",
        "sequential",
        lambda c: c["roles"].append(c["roles"][0]),
        {"duplicate_role"},
    ),
    (
        "unused role",
        "sequential",
        lambda c: c["orchestration"]["steps"].remove("risk_assessor"),
        {"unused_role"},
    ),
    (
        "step names an unknown role",
        "sequential",
        lambda c: c["orchestration"]["steps"].insert(1, "ghost"),
        {"unknown_role"},
    ),
    (
        "unknown coordinator",
        "coordinator",
        lambda c: c["orchestration"].update(coordinator="ghost"),
        {"unknown_role", "unused_role"},
    ),
    (
        "step repeated",
        "sequential",
        lambda c: c["orchestration"]["steps"].append("risk_assessor"),
        {"duplicate_route_role"},
    ),
    (
        "coordinator delegates to itself",
        "coordinator",
        lambda c: c["orchestration"]["specialists"].append("case_manager"),
        {"coordinator_is_specialist"},
    ),
    (
        "required role is not a specialist",
        "coordinator",
        lambda c: c["orchestration"].update(
            required_specialists=["case_manager"]
        ),
        {"required_specialist_not_listed"},
    ),
    (
        "tool the server does not have",
        "sequential",
        lambda c: c["allowed_tools"].append("vendors.delete"),
        {"unregistered_tool"},
    ),
    (
        "registered tool not allowed in this workflow",
        "sequential",
        lambda c: c["roles"][1].update(tools=["tickets.read"]),
        {"tool_not_allowed"},
    ),
    (
        "extra approval on a tool not allowed",
        "sequential",
        lambda c: c.update(extra_approval_tools=["tickets.read"]),
        {"approval_tool_not_allowed"},
    ),
    (
        "duplicate field",
        "sequential",
        lambda c: c["input_fields"].append(c["input_fields"][0]),
        {"duplicate_field"},
    ),
    (
        "specialist without a handoff contract",
        "coordinator",
        lambda c: c["roles"][2].update(handoff_fields=[]),
        {"missing_handoff_fields"},
    ),
    (
        "finishing role with a handoff contract",
        "sequential",
        lambda c: c["roles"][2].update(
            handoff_fields=c["roles"][1]["handoff_fields"]
        ),
        {"unexpected_handoff_fields"},
    ),
    (
        "requirement defined twice",
        "sequential",
        lambda c: add_requirements(
            c, requirement(), requirement(), first_role=["R1"]
        ),
        {"duplicate_requirement"},
    ),
    (
        "requirement given twice to one role",
        "sequential",
        lambda c: add_requirements(
            c, requirement(), first_role=["R1", "R1"]
        ),
        {"duplicate_requirement_reference"},
    ),
    (
        "role given a requirement that does not exist",
        "sequential",
        lambda c: add_requirements(c, first_role=["R1"]),
        {"unknown_requirement"},
    ),
    (
        "requirement that no role is given",
        "sequential",
        lambda c: add_requirements(c, requirement()),
        {"unassigned_requirement"},
    ),
    (
        "limit above the platform cap",
        "sequential",
        lambda c: c["limits"].update(max_steps=10_000),
        {"limit_exceeds_cap"},
    ),
    (
        "too few steps to finish the sequence",
        "sequential",
        lambda c: c["limits"].update(max_steps=2),
        {"limit_too_low"},
    ),
    (
        "too few steps to consult a required specialist",
        "coordinator",
        lambda c: c["limits"].update(max_steps=2),
        {"limit_too_low"},
    ),
    (
        "too few model calls",
        "coordinator",
        lambda c: c["limits"].update(max_model_calls=2),
        {"limit_too_low"},
    ),
]


@pytest.mark.parametrize(
    ("fixture", "change", "codes"),
    [case[1:] for case in MEANING_CASES],
    ids=[case[0] for case in MEANING_CASES],
)
def test_invalid_meaning(
    fixture, change, codes, request, catalog, caps
) -> None:
    raw = request.getfixturevalue(fixture)
    change(raw)
    assert {i.code for i in issues_for(raw, catalog, caps)} == codes


def test_every_issue_code_has_a_case() -> None:
    covered = set().union(*(case[3] for case in MEANING_CASES))
    assert covered | {"invalid_structure"} == set(get_args(IssueCode))


def test_independent_problems_are_reported_together(
    sequential, catalog, caps
) -> None:
    sequential["orchestration"]["steps"].insert(1, "ghost")
    sequential["roles"][1]["tools"] = ["tickets.read"]
    sequential["limits"]["max_steps"] = 10_000
    assert {i.code for i in issues_for(sequential, catalog, caps)} == {
        "unknown_role",
        "tool_not_allowed",
        "limit_exceeds_cap",
    }


def test_config_is_rejected_after_its_tool_is_unregistered(
    sequential, catalog, caps
) -> None:
    load_workflow(sequential, catalog=catalog, caps=caps)
    issues = issues_for(sequential, ToolCatalog(), caps)
    assert {i.code for i in issues} == {"unregistered_tool"}


def test_caps_are_supplied_by_the_server(sequential, catalog) -> None:
    issues = issues_for(sequential, catalog, PlatformCaps(max_total_tokens=10))
    assert [(i.code, i.path) for i in issues] == [
        ("limit_exceeds_cap", "limits.max_total_tokens")
    ]


@pytest.mark.parametrize("bad", [0, -1, "20", True])
def test_platform_caps_are_as_strict_as_limits(bad) -> None:
    with pytest.raises(ValidationError):
        PlatformCaps(max_steps=bad)
