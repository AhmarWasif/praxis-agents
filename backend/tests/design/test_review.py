"""What the Reviewer may report, and what counts as evidence."""

import copy

import pytest
from pydantic import ValidationError

from praxis.design.brief import OwnerDecision, confirm, decide
from praxis.design.compile import compile_workflow
from praxis.design.issues import DesignIssues
from praxis.design.proposal import WorkflowProposal
from praxis.design.review import RULES, Reviewed, ReviewReply, check_review
from tests.design.processes import (
    LIBRARY,
    NOW,
    TRAVEL,
    confirmed_of,
    decision,
    sources_of,
)
from tests.design.reviews import (
    ALTERED_FINDING,
    CAPS,
    CATALOG,
    FIXED,
    altered_proposal,
    answer,
    finding,
    in_design,
    in_source,
)


class Case:
    """One process, with reviews of any proposal for it."""

    def __init__(self, process, confirmed=None):
        self.sources = sources_of(process)
        self.confirmed = confirmed or confirmed_of(process, self.sources)

    def draft(self, proposal):
        return compile_workflow(
            WorkflowProposal.model_validate(proposal),
            self.confirmed,
            catalog=CATALOG,
            caps=CAPS,
        )

    def review(
        self, proposal, *findings, previous=(), earlier=(), sections=None
    ):
        uncited = {"D1-S001": False} if self.is_travel else {}
        reply = {
            "findings": findings,
            "previous_findings": previous,
            "uncited_sections": [
                {"section_id": n, "reason": "Read.", "has_missing_rule": missing}
                for n, missing in (
                    uncited if sections is None else sections
                ).items()
            ],
        }
        return check_review(
            ReviewReply.model_validate(reply),
            draft=self.draft(proposal),
            confirmed=self.confirmed,
            sources=self.sources,
            earlier=earlier,
        )

    @property
    def is_travel(self):
        return self.sources.documents[0].name == "travel.md"

    def codes(self, *args, **options):
        with pytest.raises(DesignIssues) as caught:
            self.review(*args, **options)
        return {issue.code for issue in caught.value.issues}


@pytest.fixture(scope="module")
def travel():
    return Case(TRAVEL)


@pytest.fixture(scope="module")
def library():
    return Case(LIBRARY)


# --- Findings --------------------------------------------------------------------

GOOD = {
    "policy_altered": {
        "design_quotes": [in_design("request_router", "Apply R1 and R2 and R5.")]
    },
    "requirement_misplaced": {
        "requirement_ids": ["R1"],
        "role_ids": ["deadline_checker"],
    },
    "capability_misjudged": {"need_ids": ["N2"]},
    "design_incomplete": {"role_ids": ["request_router"]},
    "policy_omitted": {
        "source_quotes": [in_source("D1-S004", "The travel desk books flights")]
    },
    "need_omitted": {
        "source_quotes": [in_source("D1-S004", "The travel desk books flights")]
    },
    "rules_conflict": {"requirement_ids": ["R1", "R2"]},
    "decision_undefined": {"output_fields": ["decided_by"]},
    "needless_complexity": {"role_ids": ["deadline_checker"]},
    "case_undefined": {},
    "other": {},
}


@pytest.mark.parametrize("category", RULES)
def test_category_decides_severity_and_evidence(travel, category) -> None:
    evidence = GOOD[category]
    (found,) = travel.review(
        TRAVEL.proposal, finding(category, **evidence)
    ).findings
    rule = RULES[category]
    assert (found.id, found.severity, found.fixed_by) == ("F1", *rule[:2])
    advisory = {"needless_complexity", "case_undefined", "other"}
    assert (found.severity == "advisory") == (category in advisory)
    for name in rule.evidence:
        without = finding(category, **{**evidence, name: []})
        assert "evidence_missing" in travel.codes(TRAVEL.proposal, without)


def test_every_category_was_tried() -> None:
    assert set(GOOD) == set(RULES)


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        (finding("other", requirement_ids=["R9"]), "unknown_requirement"),
        (finding("other", need_ids=["N9"]), "unknown_need"),
        (finding("other", role_ids=["boss"]), "unknown_role"),
        (
            finding("decision_undefined", output_fields=["mood"]),
            "unknown_output_field",
        ),
        (
            finding("other", source_quotes=[in_source("D9-S001", "a long quote")]),
            "unknown_section",
        ),
        (
            finding(
                "other",
                source_quotes=[in_source("D1-S002", "up to $9,500 are decided")],
            ),
            "quote_not_found",
        ),
        (
            finding("other", design_quotes=[in_design("boss", "a long quote")]),
            "unknown_role",
        ),
        (
            # The words exist, but in the other role.
            finding(
                "other",
                design_quotes=[
                    in_design("deadline_checker", "Apply R1 and R2 and R5.")
                ],
            ),
            "quote_not_found",
        ),
        (finding("rules_conflict", requirement_ids=["R1", "R1"]), "evidence_missing"),
        # The owner said when each of these two applies.
        (finding("rules_conflict", requirement_ids=["R4", "R3"]), "overrules_owner"),
    ],
)
def test_one_bad_reference_refuses_the_review(travel, bad, code) -> None:
    assert travel.codes(TRAVEL.proposal, finding("other"), bad) == {code}


def test_material_gap_cannot_be_filed_as_a_minor_case(travel) -> None:
    minor = finding("case_undefined", output_fields=["decided_by"])
    assert travel.codes(TRAVEL.proposal, minor) == {"inconsistent_finding"}


def test_withdrawn_rule_cannot_be_called_omitted() -> None:
    sources = sources_of(TRAVEL)
    brief = confirmed_of(TRAVEL, sources).brief
    brief = decide(brief, [OwnerDecision(text="Not ours.", withdraws=["R1"])])
    case = Case(TRAVEL, confirm(brief, brief.sha256, sources=sources, at=NOW))
    proposal = copy.deepcopy(TRAVEL.proposal)
    proposal["roles"][1] |= {
        "requirement_ids": ["R2", "R5"],
        "instructions": "Apply R2 and R5.",
    }
    quote = in_source("D1-S002", "Requests up to $1,500 are decided")
    omitted = finding("policy_omitted", source_quotes=[quote])
    assert case.codes(proposal, omitted) == {"overrules_owner"}


def test_document_quotes_keep_the_documents_own_words(travel) -> None:
    quote = in_source("D1-S002", "Requests above $1,500 need a written")
    (found,) = travel.review(
        TRAVEL.proposal, finding("policy_omitted", source_quotes=[quote])
    ).findings
    assert found.source_quotes[0].quote.endswith("need\na written")


@pytest.mark.parametrize(
    "extra",
    [
        *("severity", "fixed_by", "suggested_config", "tools", "limits"),
        *("status", "approved", "requirement_text"),
    ],
)
def test_reviewer_has_no_way_to_decide_or_change(extra) -> None:
    empty = {"uncited_sections": [], "previous_findings": [], "findings": []}
    with pytest.raises(ValidationError, match="Extra inputs"):
        ReviewReply.model_validate({**empty, extra: "x"})
    inside = {**empty, "findings": [{**finding("other"), extra: "x"}]}
    with pytest.raises(ValidationError, match="Extra inputs"):
        ReviewReply.model_validate(inside)


def test_too_many_findings_are_refused() -> None:
    many = {
        "uncited_sections": [],
        "previous_findings": [],
        "findings": [finding("other")] * 21,
    }
    with pytest.raises(ValidationError, match="at most 20"):
        ReviewReply.model_validate(many)


# --- Sections nothing refers to -------------------------------------------------


@pytest.mark.parametrize(
    ("sections", "code"),
    [
        ({}, "section_not_answered"),
        ({"D1-S001": False, "D1-S002": False}, "section_not_answered"),
        # Says a rule is missing, but reports nothing.
        ({"D1-S001": True}, "inconsistent_finding"),
    ],
)
def test_uncited_sections_cannot_be_skipped(travel, sections, code) -> None:
    assert travel.codes(TRAVEL.proposal, sections=sections) == {code}


# --- Was a finding really resolved? ----------------------------------------------


@pytest.fixture
def after(travel):
    """Reviews a new proposal after the altered limit was reported."""
    old = Reviewed(
        travel.draft(altered_proposal()),
        travel.review(altered_proposal(), ALTERED_FINDING),
    )

    def _after(proposal, *previous, act=travel.review, findings=()):
        return act(proposal, *findings, previous=previous, earlier=(old,))

    return _after


def test_resolution_records_what_code_confirmed(after) -> None:
    done = after(TRAVEL.proposal, FIXED, findings=[finding("other")])
    (resolution,) = done.resolutions
    assert resolution.finding.id == "F1"
    assert resolution.checks == ("quoted_words_gone", "new_words_found")
    # Numbers go on; F1 always means the same finding.
    assert [f.id for f in done.findings] == ["F2"]
    assert done.blocking == ()


def test_finding_that_is_still_open_keeps_blocking(after) -> None:
    done = after(altered_proposal("Apply R1 to $1,800."), answer("F1", "still_open"))
    assert [f.id for f in done.blocking] == ["F1"]
    assert done.resolutions == ()


NEW_WORDS = in_design("request_router", "Apply R1 and R2 and R5.")


@pytest.mark.parametrize(
    ("proposal", "previous", "code"),
    [
        (TRAVEL.proposal, [], "finding_not_answered"),
        (TRAVEL.proposal, [FIXED, FIXED], "finding_not_answered"),
        (TRAVEL.proposal, [answer("F7", "still_open")], "finding_not_answered"),
        (TRAVEL.proposal, [answer("F1")], "evidence_missing"),
        (
            altered_proposal("Take care. Apply R1 up to $2,000, R2 and R5."),
            [
                answer(
                    "F1",
                    design_quotes=[in_design("request_router", "Take care.")],
                )
            ],
            "not_resolved",
        ),
        (
            TRAVEL.proposal,
            [
                answer(
                    "F1",
                    design_quotes=[
                        in_design("request_router", "Do this part of the process")
                    ],
                )
            ],
            "not_resolved",
        ),
        (
            TRAVEL.proposal,
            [answer("F1", design_quotes=[in_design("request_router", "Invented.")])],
            "quote_not_found",
        ),
        (
            TRAVEL.proposal,
            [answer("F1", design_quotes=[NEW_WORDS], requirement_ids=["R1"])],
            "not_resolved",
        ),
        (
            TRAVEL.proposal,
            [answer("F1", design_quotes=[NEW_WORDS], need_ids=["N2"])],
            "not_resolved",
        ),
    ],
    ids=[
        "not mentioned",
        "answered twice",
        "unknown finding",
        "only a claim",
        "altered words still there",
        "evidence is old text",
        "evidence does not exist",
        "same roles as before",
        "need decided as before",
    ],
)
def test_resolution_without_a_verified_change_is_refused(
    travel, after, proposal, previous, code
) -> None:
    assert after(proposal, *previous, act=travel.codes) == {code}


def test_altered_words_may_not_move_to_another_role(travel, after) -> None:
    moved = copy.deepcopy(TRAVEL.proposal)
    moved["roles"][0]["goal"] = "Know: Apply R1 up to $2,000"
    moved["roles"][0]["requirement_ids"].append("R1")
    assert after(moved, FIXED, act=travel.codes) == {"not_resolved"}


def test_changed_assignment_is_evidence_only_if_it_changed(travel) -> None:
    lacks = finding(
        "requirement_misplaced",
        requirement_ids=["R2"],
        role_ids=["deadline_checker"],
    )
    old = Reviewed(
        travel.draft(TRAVEL.proposal), travel.review(TRAVEL.proposal, lacks)
    )
    claim = answer("F1", requirement_ids=["R2"])
    same = travel.codes(TRAVEL.proposal, previous=[claim], earlier=(old,))
    assert same == {"not_resolved"}
    given = copy.deepcopy(TRAVEL.proposal)
    given["roles"][0]["requirement_ids"].append("R2")
    done = travel.review(given, previous=[claim], earlier=(old,))
    assert done.resolutions[0].checks == ("assignment_changed",)


def test_changed_need_decision_is_evidence_only_if_it_changed(library) -> None:
    wrong = finding("capability_misjudged", need_ids=["N4"])
    old = Reviewed(
        library.draft(LIBRARY.proposal), library.review(LIBRARY.proposal, wrong)
    )
    claim = answer("F1", need_ids=["N4"])
    reworded = copy.deepcopy(LIBRARY.proposal)
    reworded["needs"][3]["reason"] = "Said in other words."
    assert library.codes(reworded, previous=[claim], earlier=(old,)) == {
        "not_resolved"
    }
    changed = copy.deepcopy(LIBRARY.proposal)
    changed["needs"][3] = decision("N4", "recommend_only")
    done = library.review(changed, previous=[claim], earlier=(old,))
    assert done.resolutions[0].checks == ("need_decision_changed",)


@pytest.mark.parametrize(
    ("category", "more"),
    [
        ("design_incomplete", {}),
        ("requirement_misplaced", {"requirement_ids": ["R1"]}),
    ],
)
def test_removed_role_is_evidence(library, category, more) -> None:
    wrong = finding(category, role_ids=["maintenance_reviewer"], **more)
    old = Reviewed(
        library.draft(LIBRARY.proposal), library.review(LIBRARY.proposal, wrong)
    )
    smaller = copy.deepcopy(LIBRARY.proposal)
    gone = smaller["roles"].pop()
    smaller["roles"][1]["tools"] += gone["tools"]
    done = library.review(smaller, previous=[answer("F1")], earlier=(old,))
    assert done.resolutions[0].checks == ("role_removed",)
    # Code noticed that one specialist leaves nothing to coordinate.
    assert "one_specialist" in {n.code for n in library.draft(smaller).notes}
