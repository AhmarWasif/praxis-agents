"""Valid configs, derived routing, tool approval and immutability."""

import json

import pytest
from pydantic import ValidationError

from praxis.workflow.config import (
    allowed_next_roles,
    entry_role,
    finishing_role,
    minimum_steps,
    requires_owner_approval,
)
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import load_workflow


def test_sequential_fixture_loads_with_derived_routing(
    sequential, catalog, caps
) -> None:
    config = load_workflow(sequential, catalog=catalog, caps=caps)
    assert entry_role(config) == "document_analyst"
    assert allowed_next_roles(config, "document_analyst") == ("risk_assessor",)
    assert allowed_next_roles(config, "decision_writer") == ()
    assert finishing_role(config) == "decision_writer"
    assert minimum_steps(config) == 3


def test_coordinator_fixture_loads_with_derived_routing(
    coordinator, catalog, caps
) -> None:
    config = load_workflow(coordinator, catalog=catalog, caps=caps)
    assert entry_role(config) == finishing_role(config) == "case_manager"
    assert allowed_next_roles(config, "case_manager") == (
        "evidence_investigator",
        "policy_analyst",
    )
    assert allowed_next_roles(config, "policy_analyst") == ("case_manager",)
    assert minimum_steps(config) == 3


def test_routing_rejects_a_role_outside_the_orchestration(
    sequential, catalog, caps
) -> None:
    config = load_workflow(sequential, catalog=catalog, caps=caps)
    with pytest.raises(ValueError, match="not part of the orchestration"):
        allowed_next_roles(config, "ghost")


def test_single_role_workflow_is_valid(sequential, catalog, caps) -> None:
    """The shape used later for the single-agent baseline."""
    sequential["roles"] = [sequential["roles"][2]]
    sequential["orchestration"]["steps"] = ["decision_writer"]
    config = load_workflow(sequential, catalog=catalog, caps=caps)
    assert entry_role(config) == finishing_role(config) == "decision_writer"


def test_coordinator_may_finish_alone_when_no_specialist_is_required(
    coordinator, catalog, caps
) -> None:
    coordinator["orchestration"]["required_specialists"] = []
    coordinator["limits"].update(max_steps=1, max_model_calls=1)
    config = load_workflow(coordinator, catalog=catalog, caps=caps)
    assert minimum_steps(config) == 1


@pytest.mark.parametrize("name", ["sequential", "coordinator"])
def test_config_survives_json_round_trip(name, request, catalog, caps) -> None:
    config = load_workflow(
        request.getfixturevalue(name), catalog=catalog, caps=caps
    )
    restored = json.loads(config.model_dump_json())
    assert load_workflow(restored, catalog=catalog, caps=caps) == config


def test_config_fields_cannot_be_reassigned(sequential, catalog, caps) -> None:
    config = load_workflow(sequential, catalog=catalog, caps=caps)
    with pytest.raises(ValidationError):
        config.limits.max_steps = 999


# --- Permission is not approval ---------------------------------------------


def test_granted_write_tool_still_requires_approval(
    coordinator, catalog, caps
) -> None:
    config = load_workflow(coordinator, catalog=catalog, caps=caps)
    assert "tickets.add_label" in config.roles[0].tools
    assert config.extra_approval_tools == ()
    assert requires_owner_approval(config, catalog, "tickets.add_label")
    assert not requires_owner_approval(config, catalog, "tickets.read")


def test_config_can_add_approval_to_a_read_tool(
    coordinator, catalog, caps
) -> None:
    coordinator["extra_approval_tools"] = ["tickets.read"]
    config = load_workflow(coordinator, catalog=catalog, caps=caps)
    assert requires_owner_approval(config, catalog, "tickets.read")
    assert requires_owner_approval(config, catalog, "tickets.add_label")


def test_approval_lookup_fails_for_unregistered_tool(
    coordinator, catalog, caps
) -> None:
    config = load_workflow(coordinator, catalog=catalog, caps=caps)
    with pytest.raises(KeyError):
        requires_owner_approval(config, catalog, "tickets.delete")


def test_write_tool_cannot_be_declared_without_approval() -> None:
    with pytest.raises(ValidationError, match="must require approval"):
        ToolDeclaration(
            id="records.update",
            description="Change a record.",
            effect="write",
            requires_approval=False,
        )


def test_tool_parameter_names_must_be_unique(catalog) -> None:
    parameter = catalog.get("tickets.read").parameters[0]
    with pytest.raises(ValidationError, match="must be unique"):
        ToolDeclaration(
            id="records.read",
            description="Read a record.",
            parameters=[parameter, parameter],
            effect="read",
            requires_approval=False,
        )


def test_catalog_rejects_duplicate_ids(catalog) -> None:
    tool = catalog.get("tickets.read")
    with pytest.raises(ValueError, match="duplicate tool ID"):
        ToolCatalog([tool, tool])
