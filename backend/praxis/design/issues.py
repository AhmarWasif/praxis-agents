"""What is wrong with a brief, a decision or a proposal, or worth a look."""

from collections.abc import Sequence
from typing import Literal

from pydantic import ValidationError

from praxis.workflow.fields import ContractModel
from praxis.workflow.validation import IssueCode as WorkflowIssueCode

DesignIssueCode = Literal[
    # A brief
    "invalid_structure",
    "unknown_section",
    "quote_not_found",
    "wrong_ids",
    "unknown_requirement",
    # An owner decision
    "unknown_question",
    "already_answered",
    "unknown_id",
    "no_change",
    "contradiction_not_settled",
    # Confirming
    "stale_revision",
    "sources_changed",
    "open_question",
    "nothing_to_build",
    # A proposal
    "wrong_position",
    "need_decision_missing",
    "need_decision_duplicate",
    "unknown_need",
    "inconsistent_decision",
    "action_not_covered",
    "information_not_covered",
    "unregistered_tool",
    "tool_needs_approval",
    "write_not_needed",
    "tool_not_granted",
    "unjustified_tool",
    "unknown_input_field",
    "requirement_not_given",
    "path_exceeds_caps",
    # A review
    "evidence_missing",
    "inconsistent_finding",
    "unknown_output_field",
    "section_not_answered",
    "finding_not_answered",
    "not_resolved",
    "overrules_owner",
]


class Issue(ContractModel):
    """A reason to refuse something. Holds no document text."""

    code: DesignIssueCode | WorkflowIssueCode
    path: str
    message: str


class DesignIssues(ValueError):
    """Refused. Nothing was changed."""

    def __init__(self, issues: Sequence[Issue]) -> None:
        self.issues = tuple(issues)
        super().__init__(
            "; ".join(f"{i.code} at {i.path}: {i.message}" for i in self.issues)
        )


class Note(ContractModel):
    """Something the owner should look at. It refuses nothing."""

    code: Literal[
        "section_not_cited",
        "content_not_read",
        "number_not_in_source",
        "number_not_in_brief",
        "role_without_rules_or_tools",
        "one_specialist",
        "question_left_open",
    ]
    subject: str  # a section, requirement, question, document or role
    message: str


def structure_issues(error: ValidationError) -> list[Issue]:
    return [
        Issue(
            code="invalid_structure",
            path=".".join(map(str, item["loc"])) or "(root)",
            message=item["msg"],
        )
        for item in error.errors(include_input=False, include_url=False)
    ]
