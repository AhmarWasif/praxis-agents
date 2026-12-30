"""The paid tests' own checks, tried with scripted replies. Free."""

import copy

import pytest

from tests.design.processes import decision, field, role
from tests.design.reviews import finding
from tests.design.test_calls import designer, says
from tests.live.design_checks import (
    ALTERED_PROPOSAL,
    ALTERED_WORDS,
    DRAFT,
    check_extraction,
    check_proposal,
    check_refinement,
    check_review_step,
)

PROPOSAL = {
    "name": "Lost property decision",
    "rationale": "One judgement on known facts.",
    "pattern": "sequential",
    "input_fields": [field("days_stored", "integer"), field("claim")],
    "output_fields": [field("action", "enum", "return", "keep", "charity")],
    "roles": [role("desk_clerk", "step", "R1", "R2")],
    "needs": [
        decision("N1", "task_input", input_fields=["days_stored", "claim"]),
        decision("N2", "recommend_only"),
    ],
}


def test_checks_pass_for_good_replies(capsys) -> None:
    model, stub = designer(says(DRAFT))
    check_extraction(model)
    assert len(stub.requests) == 1
    model, _ = designer(says(PROPOSAL))
    check_proposal(model)
    assert "about $0.003" in capsys.readouterr().out


def test_extraction_check_notices_a_poor_brief() -> None:
    poor = copy.deepcopy(DRAFT)
    poor["needs"].pop()
    model, _ = designer(says(poor))
    with pytest.raises(AssertionError):
        check_extraction(model)


NOTHING = {
    "uncited_sections": [
        {"section_id": "D1-S001", "reason": "A title.", "has_missing_rule": False}
    ],
    "previous_findings": [],
    "findings": [],
}


def test_review_check_needs_the_altered_limit_to_be_noticed() -> None:
    quote = {"part": "desk_clerk", "quote": ALTERED_WORDS}
    noticed = finding("policy_altered", design_quotes=[quote])
    model, stub = designer(says({**NOTHING, "findings": [noticed]}))
    check_review_step(model)
    assert len(stub.requests) == 1
    model, _ = designer(says(NOTHING))
    with pytest.raises(AssertionError):
        check_review_step(model)


def test_refinement_check_accepts_a_reviewed_design() -> None:
    good = copy.deepcopy(ALTERED_PROPOSAL)
    good["roles"][0]["instructions"] = "Apply R1, R2, R3, R4 and R5."
    architect, _ = designer(says(good))
    reviewer, _ = designer(says(NOTHING))
    assert check_refinement(architect, reviewer).usage.model_calls == 2
