"""A record is accepted only for exactly what was reviewed. And: scope changes."""

import copy

import pytest

from praxis.design.brief import NewNeed, OwnerDecision, confirm, decide
from praxis.design.issues import DesignIssues
from praxis.design.readiness import (
    Design,
    DesignMismatch,
    readiness,
    verify_design,
)
from praxis.tools.issues import issue_catalog
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps
from tests.conftest import fictional_catalog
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
    OUT_OF_SCOPE,
    altered_proposal,
    library_without_contracts,
    review,
    run_design,
    smaller_proposal,
)


@pytest.fixture(scope="module")
def made():
    """A ready design with one revision, and what it was made from."""
    return run_design(
        TRAVEL,
        [altered_proposal(), TRAVEL.proposal],
        [review(ALTERED_FINDING), review(previous=[FIXED])],
    )[:3]


def verify(design, confirmed, sources, catalog=CATALOG, caps=CAPS):
    return verify_design(
        design, confirmed, sources=sources, catalog=catalog, caps=caps
    )


def test_stored_design_verifies(made) -> None:
    design, confirmed, sources = made
    stored = Design.model_validate_json(design.model_dump_json())
    assert stored == design
    result = verify(stored, confirmed, sources)
    assert result.status == "ready_for_owner_review"
    assert result.draft_sha256 == design.revisions[-1].draft.sha256
    assert result == readiness(design, confirmed)


def test_review_names_everything_it_was_made_for(made) -> None:
    design, confirmed, sources = made
    for revision in design.revisions:
        review = revision.review
        assert review.draft_sha256 == revision.draft.sha256
        assert review.brief_sha256 == confirmed.brief_sha256
        assert review.source_fingerprint == sources.fingerprint
        assert review.constraints_sha256 == design.constraints_sha256
    first, last = design.revisions
    assert first.review.draft_sha256 != last.review.draft_sha256


def set_role_text(raw):
    draft = raw["revisions"][1]["draft"]
    draft["config"]["roles"][1]["instructions"] = "Approve everything."


def set_proposal_and_config(raw):
    draft = raw["revisions"][1]["draft"]
    for holder in (draft["config"], draft["proposal"]):
        holder["roles"][1]["instructions"] = "Approve everything. Apply R1."


def set_limit(raw):
    raw["revisions"][1]["draft"]["config"]["limits"]["max_steps"] = 19


def drop_gap(raw):
    raw["revisions"][1]["draft"]["gaps"] = []


def swap_reviews(raw):
    first, last = raw["revisions"]
    first["review"], last["review"] = last["review"], first["review"]


def drop_finding(raw):
    raw["revisions"][0]["review"]["findings"] = []


def soften_finding(raw):
    raw["revisions"][0]["review"]["findings"][0]["severity"] = "advisory"


def drop_first_revision(raw):
    raw["revisions"].pop(0)


def too_many_calls(raw):
    raw["attempts"] += raw["attempts"] + raw["attempts"][:1]


@pytest.mark.parametrize(
    "change",
    [
        *(set_role_text, set_proposal_and_config, set_limit, drop_gap),
        *(swap_reviews, drop_finding, soften_finding, drop_first_revision),
        too_many_calls,
    ],
)
def test_altered_record_is_refused(made, change) -> None:
    design, confirmed, sources = made
    raw = design.model_dump(mode="json")
    change(raw)
    with pytest.raises(DesignMismatch):
        verify(Design.model_validate(raw), confirmed, sources)


def test_changed_need_decision_is_noticed_though_the_config_is_equal() -> None:
    design, confirmed, sources, *_ = run_design(
        LIBRARY, [LIBRARY.proposal], [review()]
    )
    changed = copy.deepcopy(LIBRARY.proposal)
    changed["needs"][3] = decision("N4", "recommend_only")
    other = run_design(LIBRARY, [changed], [review()])[0]
    before, after = design.revisions[0], other.revisions[0]
    assert before.draft.config_sha256 == after.draft.config_sha256
    assert before.draft.sha256 != after.draft.sha256
    # The old review does not count for the new draft.
    mixed = design.model_copy(
        update={
            "revisions": (after.model_copy(update={"review": before.review}),)
        }
    )
    assert readiness(mixed, confirmed).status == "ready_for_owner_review"
    with pytest.raises(DesignMismatch, match="review"):
        verify(mixed, confirmed, sources)


def test_changed_surroundings_are_refused(made) -> None:
    design, confirmed, sources = made
    more_tools = ToolCatalog([*issue_catalog(), *fictional_catalog()])
    with pytest.raises(DesignMismatch, match="tool catalog"):
        verify(design, confirmed, sources, catalog=more_tools)
    with pytest.raises(DesignMismatch, match="limit"):
        verify(design, confirmed, sources, caps=PlatformCaps(max_steps=19))
    with pytest.raises(DesignMismatch, match="documents"):
        verify(design, confirmed, sources_of(LIBRARY))
    library = confirmed_of(LIBRARY, sources_of(LIBRARY))
    with pytest.raises(DesignMismatch, match="brief"):
        verify(design, library, sources)


# --- Taking a need out of scope, or adding one ----------------------------------------


def test_scope_decision_is_kept_and_needs_a_new_confirmation() -> None:
    design, old, sources, *_ = run_design(LIBRARY, [LIBRARY.proposal], [review()])
    brief = decide(old.brief, [OUT_OF_SCOPE])
    (scope,) = brief.scope_decisions
    assert (scope.need.id, scope.decision) == ("N4", OUT_OF_SCOPE.text)
    assert scope.need.section_ids == ("D1-S004",)  # where the document asks for it
    assert brief.previous_sha256 == old.brief_sha256

    # Neither the old confirmation nor the old design covers the new brief.
    with pytest.raises(DesignIssues, match="stale_revision"):
        confirm(brief, old.brief_sha256, sources=sources, at=NOW)
    new = confirm(brief, brief.sha256, sources=sources, at=NOW)
    with pytest.raises(DesignMismatch, match="brief"):
        verify(design, new, sources)


def test_scope_decision_reaches_the_draft_and_both_models() -> None:
    sources = sources_of(LIBRARY)
    confirmed = library_without_contracts(sources)
    design, _, _, architect, reviewer = run_design(
        LIBRARY, [smaller_proposal()], [review()], confirmed=confirmed
    )
    assert design.result.draft.scope_decisions == confirmed.brief.scope_decisions
    for model in (architect, reviewer):
        (shown,) = model.requests[0].data["out_of_scope"]
        assert shown["decision"] == OUT_OF_SCOPE.text


def test_owner_can_add_a_missing_need() -> None:
    sources = sources_of(LIBRARY)
    old = confirmed_of(LIBRARY, sources).brief
    new = NewNeed(description="Tell the team.", effect="write", section_ids=["D1-S004"])
    brief = decide(
        old,
        [
            OUT_OF_SCOPE,
            OwnerDecision(text="They must hear about it.", adds_needs=[new]),
        ],
    )
    added = brief.needs[-1]
    assert (added.id, added.owner_decision) == ("N5", "They must hear about it.")
    assert old.needs[0].owner_decision is None  # that one came from the document
    confirm(brief, brief.sha256, sources=sources, at=NOW)

    wrong = new.model_copy(update={"section_ids": ("D1-S099",)})
    brief = decide(old, [OwnerDecision(text="Also this.", adds_needs=[wrong])])
    with pytest.raises(DesignIssues, match="unknown_section"):
        confirm(brief, brief.sha256, sources=sources, at=NOW)
