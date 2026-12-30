"""Role actions, handoff records and declared payload contracts."""

import pytest
from pydantic import ValidationError

from praxis.workflow.fields import FieldSpec, validate_payload
from praxis.workflow.messages import Handoff, parse_role_action
from praxis.workflow.validation import load_workflow

HANDOFF = {
    "action": "handoff",
    "summary": "One document is missing.",
    "findings": {
        "documents_complete": False,
        "missing_documents": ["tax form"],
    },
    "evidence": [
        {"kind": "tool_result", "ref": "call-1", "note": "No tax form listed."}
    ],
    "gaps": ["Insurance expiry date is not recorded."],
    "recommended_next_action": "Assess risk.",
}
DELEGATE = {"action": "delegate", "to_role": "analyst", "task": "Check it."}
CALL_TOOL = {
    "action": "call_tool",
    "tool_id": "tickets.read",
    "arguments": {"ticket_id": 7},
}
FINISH = {"action": "finish", "summary": "Done.", "output": {"x": 1}}


@pytest.mark.parametrize(
    "raw", [HANDOFF, DELEGATE, CALL_TOOL, FINISH], ids=lambda r: r["action"]
)
def test_each_action_parses(raw) -> None:
    assert parse_role_action(raw).action == raw["action"]


@pytest.mark.parametrize(
    "raw",
    [
        "free text",
        {"summary": "no action"},
        {**FINISH, "action": "approve_write"},
        {**HANDOFF, "summary": ""},
        {**HANDOFF, "from_role": "someone_else"},
        {**CALL_TOOL, "approved": True},
        {"action": "delegate", "to_role": "analyst"},
    ],
    ids=[
        "not an object",
        "missing action",
        "unknown action",
        "blank summary",
        "forged sender",
        "self-approval",
        "delegation without task",
    ],
)
def test_malformed_actions_are_rejected(raw) -> None:
    with pytest.raises(ValidationError):
        parse_role_action(raw)


def test_handoff_carries_reports_and_delegations_only() -> None:
    envelope = {"handoff_id": "h1", "from_role": "a", "to_role": "b"}
    assert Handoff(**envelope, body=HANDOFF).body.gaps
    assert Handoff(**envelope, body=DELEGATE).body.task == "Check it."
    with pytest.raises(ValidationError):
        Handoff(**envelope, body=FINISH)


def test_findings_are_checked_against_the_senders_contract(
    sequential, catalog, caps
) -> None:
    config = load_workflow(sequential, catalog=catalog, caps=caps)
    fields = config.roles[0].handoff_fields
    findings = HANDOFF["findings"]
    assert validate_payload(fields, findings) == findings
    with pytest.raises(ValidationError):
        validate_payload(fields, {"documents_complete": False})


def test_output_is_checked_against_the_workflow_contract(
    coordinator, catalog, caps
) -> None:
    config = load_workflow(coordinator, catalog=catalog, caps=caps)
    output = {"outcome": "escalate", "explanation": "No purchase date."}
    assert validate_payload(config.output_fields, output) == output
    with pytest.raises(ValidationError):
        validate_payload(config.output_fields, {**output, "outcome": "maybe"})


def test_tool_arguments_are_checked_against_the_declaration(catalog) -> None:
    parameters = catalog.get("tickets.add_label").parameters
    arguments = {"ticket_id": 7, "label": "escalated"}
    assert validate_payload(parameters, arguments) == arguments
    with pytest.raises(ValidationError):
        validate_payload(parameters, {**arguments, "repository": "other"})


@pytest.mark.parametrize(
    ("field_type", "good", "bad"),
    [
        ("string", "a", 1),
        ("integer", 1, "1"),
        ("integer", 1, True),
        ("number", 1.5, float("nan")),
        ("number", 2, "2"),
        ("boolean", True, "yes"),
        ("string_list", ["a"], ["a", 1]),
        ("string_list", [], None),
    ],
)
def test_payload_types_are_strict(field_type, good, bad) -> None:
    # "copy" is also a BaseModel attribute; declared names must not collide.
    field = FieldSpec(name="copy", type=field_type, description="A value.")
    assert validate_payload([field], {"copy": good}) == {"copy": good}
    with pytest.raises(ValidationError):
        validate_payload([field], {"copy": bad})


def test_optional_field_may_be_omitted_but_not_null() -> None:
    field = FieldSpec(
        name="note", type="string", description="A note.", required=False
    )
    assert validate_payload([field], {}) == {}
    with pytest.raises(ValidationError):
        validate_payload([field], {"note": None})
