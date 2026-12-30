"""What an owner may correct or bring back in a brief, and how it is marked."""

import json

import pytest

from praxis.design.brief import Brief, OwnerDecision, confirm, decide
from praxis.design.issues import DesignIssues
from praxis.design.steps import _brief_data
from praxis.design.tasks import next_revision
from tests.design.processes import LIBRARY, NOW, TRAVEL, brief_of, sources_of
from tests.design.reviews import OUT_OF_SCOPE

WHY = "The document is out of date here."


@pytest.fixture
def sources():
    return sources_of(LIBRARY)


@pytest.fixture
def brief(sources):
    return brief_of(LIBRARY, sources)


def codes(error):
    return [(i.code, i.path) for i in error.value.issues]


def correct(brief, sources, **parts):
    decision = OwnerDecision(text=WHY, corrects=parts)
    return next_revision(brief, [decision], sources)


def test_owner_text_is_marked_and_extracted_text_is_not(brief, sources) -> None:
    (kept,) = LIBRARY.draft["steps"]
    new = {"kind": "task", "description": "Tell the team.", "section_ids": []}
    changed = correct(
        brief,
        sources,
        summary="A library is checked.",
        steps=[kept, new],
        inputs=[{**LIBRARY.draft["inputs"][0], "description": "The request."}],
        assumptions=["Issues are in English."],
    )
    assert [step.owner_decision for step in changed.steps] == [None, WHY]
    assert changed.inputs[0].owner_decision == WHY
    assert changed.outputs == brief.outputs
    assert changed.outputs[0].owner_decision is None
    assert changed.summary_owner_decision == WHY
    assert changed.owner_assumptions == ("Issues are in English.",)
    # The rules, and where they come from, are as before.
    assert changed.requirements == brief.requirements
    assert (changed.revision, changed.previous_sha256) == (2, brief.sha256)
    # The stored text says the same after a round trip.
    again = Brief.model_validate_json(changed.model_dump_json())
    assert again.sha256 == changed.sha256


def test_mark_stays_with_the_text_through_later_corrections(
    brief, sources
) -> None:
    new = {"kind": "task", "description": "Tell the team.", "section_ids": []}
    first = correct(brief, sources, steps=[*LIBRARY.draft["steps"], new])
    later = OwnerDecision(text="Another reason.", corrects={"steps": [new]})
    second = decide(first, [later])
    assert [s.owner_decision for s in second.steps] == [WHY]
    # Nothing is lost: the earlier revision still has both.
    assert len(first.steps) == 2


def test_an_extracted_assumption_keeps_its_origin(sources) -> None:
    brief = brief_of(LIBRARY, sources).model_copy(
        update={"assumptions": ("One issue at a time.",)}
    )
    changed = correct(
        brief, sources, assumptions=["One issue at a time.", "Weekdays only."]
    )
    assert changed.owner_assumptions == ("Weekdays only.",)


def test_corrections_are_no_rules_and_reach_the_models_as_data(
    brief, sources
) -> None:
    changed = correct(brief, sources, summary="A library is checked.")
    confirmed = confirm(changed, changed.sha256, sources=sources, at=NOW)
    data = _brief_data(confirmed)
    assert data["brief"]["summary"] == "A library is checked."
    assert {"question": None, "decision": WHY} in data["owner_decisions"]


@pytest.mark.parametrize("part", ["steps", "inputs", "outputs"])
def test_references_of_corrections_are_checked(brief, sources, part) -> None:
    item = {**LIBRARY.draft[part][0], "section_ids": ["D1-S099"]}
    with pytest.raises(DesignIssues) as error:
        correct(brief, sources, **{part: [item]})
    path = f"decisions.0.corrects.{part}.0.section_ids"
    assert codes(error) == [("unknown_section", path)]
    # And again when confirming, should such a revision ever exist.
    decision = OwnerDecision(text=WHY, corrects={part: [item]})
    slipped = decide(brief, [decision])
    with pytest.raises(DesignIssues) as error:
        confirm(slipped, slipped.sha256, sources=sources, at=NOW)
    assert codes(error) == [("unknown_section", f"{part}.0")]


@pytest.mark.parametrize("parts", [{}, {"summary": LIBRARY.draft["summary"]}])
def test_a_correction_must_correct_something(brief, sources, parts) -> None:
    with pytest.raises(DesignIssues) as error:
        correct(brief, sources, **parts)
    assert codes(error) == [("no_change", "decisions.0.corrects")]


def test_an_answer_with_a_correction_is_still_a_rule(brief, sources) -> None:
    answer = OwnerDecision(
        question_id="Q1",
        text="The requester says so.",
        corrects={"summary": "Checked by the requester."},
    )
    changed = next_revision(brief, [answer], sources)
    assert changed.requirements[-1].statement == "The requester says so."


def test_a_correction_cannot_settle_a_contradiction() -> None:
    travel = brief_of(TRAVEL, sources_of(TRAVEL))
    answer = OwnerDecision(
        question_id="Q1", text="Fine.", corrects={"summary": "Fine."}
    )
    with pytest.raises(DesignIssues) as error:
        decide(travel, [answer])
    assert codes(error) == [("contradiction_not_settled", "decisions.0")]


# --- Bringing something back ---------------------------------------------------


def test_restored_need_leaves_the_scope_decisions(brief) -> None:
    without = decide(brief, [OUT_OF_SCOPE])
    assert [d.need.id for d in without.scope_decisions] == ["N4"]
    back = decide(without, [OwnerDecision(text="It is ours.", restores=["N4"])])
    assert back.needs == brief.needs
    assert (back.withdrawn_needs, back.scope_decisions) == ((), ())
    again = decide(back, [OwnerDecision(text="No, not ours.", withdraws=["N4"])])
    # The last reason counts, and only once.
    assert [d.decision for d in again.scope_decisions] == ["No, not ours."]
    assert len(again.decisions) == 3


def test_restored_rule_keeps_its_number_and_quotes(brief, sources) -> None:
    without = decide(brief, [OwnerDecision(text="Too strict.", withdraws=["R1"])])
    back = decide(without, [OwnerDecision(text="Needed.", restores=["R1"])])
    assert [r.id for r in back.requirements] == ["R1", "R2"]
    old, new = brief.requirements[0], back.requirements[0]
    assert (new.statement, new.sources[:-1]) == (old.statement, old.sources)
    assert new.sources[-1].text == "Needed."
    confirm(back, back.sha256, sources=sources, at=NOW)


def test_restored_contradiction_blocks_again() -> None:
    sources = sources_of(TRAVEL)
    brief = brief_of(TRAVEL, sources)
    settled = decide(
        brief,
        [
            OwnerDecision(question_id="Q1", text="30 days.", withdraws=["R4"]),
            TRAVEL.decisions[1],
        ],
    )
    confirm(settled, settled.sha256, sources=sources, at=NOW)
    back = decide(settled, [OwnerDecision(text="Both.", restores=["R4"])])
    with pytest.raises(DesignIssues) as error:
        confirm(back, back.sha256, sources=sources, at=NOW)
    assert codes(error) == [("contradiction_not_settled", "questions.Q1")]


@pytest.mark.parametrize(
    "change",
    [
        {"restores": ["N3"]},  # was never withdrawn
        {"restores": ["N9"]},
        {"restores": ["N4", "N4"]},
        {"restores": ["N4"], "withdraws": ["N4"]},
    ],
)
def test_only_withdrawn_things_can_be_restored(brief, change) -> None:
    without = decide(brief, [OUT_OF_SCOPE])
    with pytest.raises(DesignIssues) as error:
        decide(without, [OwnerDecision(text="x", **change)])
    assert codes(error)[0][0] == "unknown_id"


def test_quotes_and_marks_cannot_be_sent() -> None:
    step = {**LIBRARY.draft["steps"][0], "owner_decision": "x"}
    for parts in (
        {"steps": [step]},
        {"requirements": []},
        {"objective": "Something else."},
    ):
        with pytest.raises(ValueError):
            OwnerDecision(text="x", corrects=json.loads(json.dumps(parts)))
