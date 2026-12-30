"""Quotes, contradictions, owner decisions and confirmation."""

import copy

import pytest
from pydantic import ValidationError

from praxis.design.brief import (
    BriefDraft,
    ConfirmedBrief,
    OwnerDecision,
    check_brief,
    confirm,
    decide,
    review_notes,
)
from praxis.design.grounding import find_quote, numbers
from praxis.design.issues import DesignIssues
from praxis.intake.extract import extract_document, extract_pasted
from praxis.intake.sources import source_set
from tests.design.processes import (
    NOW,
    TRAVEL,
    TRAVEL_DECISIONS,
    TRAVEL_DRAFT,
    TRAVEL_SOP,
    sources_of,
)


def codes(act, *args, **options):
    with pytest.raises(DesignIssues) as caught:
        act(*args, **options)
    return {issue.code for issue in caught.value.issues}


@pytest.fixture(scope="module")
def sources():
    return sources_of(TRAVEL)


@pytest.fixture
def raw():
    return copy.deepcopy(TRAVEL_DRAFT)


@pytest.fixture
def check(sources):
    def _check(raw):
        return check_brief(
            BriefDraft.model_validate(raw),
            objective=TRAVEL.objective,
            sources=sources,
        )

    return _check


@pytest.fixture
def brief(check, raw):
    return check(raw)


@pytest.fixture
def settled(brief):
    return decide(brief, TRAVEL_DECISIONS)


# --- Quotes -------------------------------------------------------------------

TEXT = "Pay up to $1,500.\nAbove $1,500 a manager,\n  not the clerk, decides. 1.Ask"


@pytest.mark.parametrize(
    ("quote", "found"),
    [
        ("a manager, not the clerk, decides.", "a manager,\n  not the clerk, decides."),
        ("Pay up to $1,500", "Pay up to $1,500"),
        ("Pay up to $1", None),  # a number cut short
        ("500. Above $1,500", None),
        ("Pay up to $1,600", None),
        ("a manager decides", None),  # words left out
        ("a manager, not the cler", None),  # part of a word
        ("Above $1,500 A manager", None),
        ("clerk", None),  # too short to prove anything
        ("Ask", None),
        ("", None),
    ],
)
def test_find_quote(quote, found) -> None:
    assert find_quote(TEXT, quote) == found


def test_quote_may_start_after_a_list_number() -> None:
    assert find_quote("1.Submit the form.", "Submit the form.")


def test_find_quote_treats_the_quote_as_plain_text() -> None:
    assert find_quote("costs (more|less) than", "costs (more|less) than")
    assert find_quote("costs more than ten", "costs (more|less) than") is None


def test_numbers() -> None:
    text = "R4 and D1-S003: 1,500 or 30 days, 2.5%, $7. No Q12."
    assert numbers(text) == {"1500", "30", "2.5", "7"}


def test_the_documents_words_are_kept_not_the_models(brief) -> None:
    (source,) = brief.requirements[1].sources
    assert "\n" not in TRAVEL_DRAFT["requirements"][1]["quotes"][0]["quote"]
    assert source.quote in TRAVEL_SOP
    assert "need\na written" in source.quote


def set_quote(raw, quote=None, section=None):
    target = raw["requirements"][0]["quotes"][0]
    target.update(quote=quote or target["quote"])
    target.update(section_id=section or target["section_id"])


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (
            lambda r: set_quote(
                r, "Requests up to $5,000 are decided by the team lead."
            ),
            "quote_not_found",
        ),
        (lambda r: set_quote(r, section="D1-S003"), "quote_not_found"),
        (
            lambda r: set_quote(
                r,
                "decision by the department head. Requests must arrive at least",
            ),
            "quote_not_found",
        ),
        (lambda r: set_quote(r, section="D1-S009"), "unknown_section"),
        (lambda r: r["requirements"][0].update(quotes=[]), "invalid_structure"),
        (lambda r: r["requirements"][0].update(id="R7"), "wrong_ids"),
        (lambda r: r["requirements"].reverse(), "wrong_ids"),
        (lambda r: r["needs"][0].update(id="N2"), "wrong_ids"),
        (
            lambda r: r["steps"][0].update(section_ids=["D9-S001"]),
            "unknown_section",
        ),
        (
            lambda r: r["questions"][0].update(requirement_ids=["R9"]),
            "unknown_requirement",
        ),
        (
            lambda r: r["contradictions"][0].update(requirement_ids=["R3", "R3"]),
            "invalid_structure",
        ),
    ],
    ids=[
        "changed number",
        "wrong section",
        "across sections",
        "invented section",
        "no quote",
        "wrong ID",
        "wrong order",
        "duplicate need",
        "invented section in a step",
        "invented requirement",
        "contradiction with itself",
    ],
)
def test_bad_reference_refuses_the_whole_draft(check, raw, change, code) -> None:
    change(raw)
    assert codes(check, raw) == {code}


# --- What the owner is shown --------------------------------------------------


def test_owner_is_told_what_was_not_cited_or_not_read(check, raw) -> None:
    raw["needs"].pop()  # the only reference to the last section
    raw["requirements"][0]["statement"] = "The team lead decides up to $5,000."
    notes = review_notes(check(raw), sources_of(TRAVEL))
    assert {(n.code, n.subject) for n in notes} == {
        ("section_not_cited", "D1-S001"),
        ("section_not_cited", "D1-S004"),
        ("number_not_in_source", "R1"),
        ("question_left_open", "Q1"),
        ("question_left_open", "Q2"),
    }
    image = source_set([extract_document("a.md", b"![chart](x.png) Some text.")])
    assert "content_not_read" in {n.code for n in review_notes(check(raw), image)}


# --- Contradictions and decisions ---------------------------------------------


def test_every_contradiction_becomes_a_blocking_question(brief) -> None:
    first, second = brief.questions
    assert (first.id, first.kind, first.blocking) == ("Q1", "contradiction", True)
    assert first.requirement_ids == ("R3", "R4")
    assert (second.id, second.kind) == ("Q2", "missing")


def when(*texts, names=("R3", "R4")):
    return [
        {"requirement_id": name, "applicability": text}
        for name, text in zip(names, texts)
    ]


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"text": "Both apply."},
        {"applies_when": when("Every single request.", "every  single REQUEST.")},
        {"applies_when": when("Both apply.", "Always.")},
        {"applies_when": when("Trips to another country.")},
        {"adds": [{"statement": "Use 20 days.", "applicability": "Always."}]},
        {"withdraws": ["R1"]},
    ],
    ids=[
        "no resolution",
        "only a yes",
        "same condition twice",
        "no real condition",
        "one condition only",
        "a third rule beside both",
        "another rule withdrawn",
    ],
)
def test_contradiction_needs_a_real_resolution(brief, change) -> None:
    decision = OwnerDecision(**{"question_id": "Q1", "text": "Decided.", **change})
    assert codes(decide, brief, [decision]) == {"contradiction_not_settled"}


@pytest.mark.parametrize(
    "change",
    [
        {"withdraws": ["R4"]},
        {
            "withdraws": ["R3", "R4"],
            "adds": [{"statement": "20 days.", "applicability": "Every request."}],
        },
        {
            "applies_when": when(
                "Trips to another country.", "Trips within the country."
            )
        },
    ],
    ids=["one withdrawn", "both replaced", "different conditions"],
)
def test_ways_to_settle_a_contradiction(brief, change) -> None:
    decision = OwnerDecision(question_id="Q1", text="Decided.", **change)
    after = decide(brief, [decision])
    assert "Q1" not in {question.id for question in after.open_questions}


def test_decisions_make_a_new_revision_and_keep_the_old(brief, settled) -> None:
    before = brief.sha256
    assert (brief.revision, settled.revision) == (1, 2)
    assert settled.previous_sha256 == brief.sha256 == before != settled.sha256
    assert brief.decisions == () and len(brief.open_questions) == 2

    old, new = brief.requirements[2], settled.requirements[2]
    # Narrowed, but the statement and its quote are as they were.
    assert (new.statement, new.sources[0]) == (old.statement, old.sources[0])
    assert new.applicability == "Trips to another country."
    assert new.sources[1].kind == "owner_decision"


def test_an_answer_becomes_a_requirement_in_the_owners_words(settled) -> None:
    added = settled.requirements[-1]
    assert (added.id, added.statement) == ("R5", TRAVEL_DECISIONS[1].text)
    # Never presented as a quote from a document.
    assert [s.kind for s in added.sources] == ["owner_decision"]


def test_withdrawn_ids_are_kept_and_never_reused(brief) -> None:
    new = {"statement": "New rule.", "applicability": "Every request."}
    after = decide(
        brief,
        [
            OwnerDecision(text="Not ours.", withdraws=["R4", "N2"]),
            OwnerDecision(text="Ours.", adds=[new]),
            OwnerDecision(text="Wrong.", withdraws=["R5"]),
            OwnerDecision(text="Ours.", adds=[new]),
        ],
    )
    assert [r.id for r in after.requirements] == ["R1", "R2", "R3", "R6"]
    assert [r.id for r in after.withdrawn_requirements] == ["R4", "R5"]
    assert [n.id for n in after.withdrawn_needs] == ["N2"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"question_id": "Q9"}, "unknown_question"),
        ({}, "no_change"),
        ({"withdraws": ["R9"]}, "unknown_id"),
        ({"applies_when": when("Some other time.", names=["R9"])}, "unknown_id"),
        (
            {
                "withdraws": ["R3"],
                "applies_when": when("Some other time.", names=["R3"]),
            },
            "unknown_id",
        ),
    ],
)
def test_refused_decisions_change_nothing(brief, change, code) -> None:
    good = OwnerDecision(text="Fine.", withdraws=["R1"])
    bad = OwnerDecision(**{"text": "Decided.", **change})
    before = brief.sha256
    assert codes(decide, brief, [good, bad]) == {code}
    assert brief.sha256 == before


def test_one_decision_can_settle_a_repeated_question(brief) -> None:
    """Benchmark 01: one conflict was listed as a contradiction and again as a
    question. The answer settled only one, and the other still blocked.
    """
    both = OwnerDecision(
        question_id="Q1", also_answers=["Q2"], text="20.", withdraws=["R4"]
    )
    after = decide(brief, [both])
    assert after.open_questions == ()
    assert both.answers == ("Q1", "Q2")
    # Nobody said that they are the same, so the other stays open.
    one = both.model_copy(update={"also_answers": ()})
    assert [q.id for q in decide(brief, [one]).open_questions] == ["Q2"]


def test_a_contradiction_named_second_must_be_settled_too(brief) -> None:
    lazy = OwnerDecision(question_id="Q2", also_answers=["Q1"], text="Yes.")
    assert codes(decide, brief, [lazy]) == {"contradiction_not_settled"}


@pytest.mark.parametrize(
    ("names", "code"),
    [
        (["Q9"], "unknown_question"),
        (["Q1"], "already_answered"),
        (["Q2", "Q2"], "already_answered"),
    ],
)
def test_other_questions_are_named_once_and_exist(brief, names, code) -> None:
    bad = OwnerDecision(
        question_id="Q1", also_answers=names, text="20.", withdraws=["R4"]
    )
    assert codes(decide, brief, [bad]) == {code}


def test_the_new_field_does_not_change_stored_decisions() -> None:
    assert "also_answers" not in OwnerDecision(text="x").model_dump(mode="json")


def test_a_question_is_answered_once(settled) -> None:
    again = OwnerDecision(question_id="Q2", text="Something else.")
    assert codes(decide, settled, [again]) == {"already_answered"}


# --- Confirmation -------------------------------------------------------------


def test_confirming_binds_one_revision_and_one_source_set(
    settled, sources
) -> None:
    confirmed = confirm(settled, settled.sha256, sources=sources, at=NOW)
    assert confirmed.brief_sha256 == settled.sha256
    assert confirmed.source_fingerprint == sources.fingerprint
    # It survives storage, and cannot be altered there unnoticed.
    text = confirmed.model_dump_json()
    assert ConfirmedBrief.model_validate_json(text) == confirmed
    with pytest.raises(ValidationError):
        ConfirmedBrief.model_validate_json(text.replace("$1,500", "$9,500"))


def test_open_blocking_questions_stop_confirmation(brief, sources) -> None:
    found = codes(confirm, brief, brief.sha256, sources=sources, at=NOW)
    assert found == {"open_question", "contradiction_not_settled"}


def test_another_revision_is_not_confirmed(brief, settled, sources) -> None:
    assert codes(confirm, settled, brief.sha256, sources=sources, at=NOW) == {
        "stale_revision"
    }


def test_changed_documents_stop_confirmation(settled) -> None:
    changed = TRAVEL_SOP.replace("$1,500 are", "$2,500 are").encode()
    others = source_set([extract_document("travel.md", changed)])
    assert codes(
        confirm, settled, settled.sha256, sources=others, at=NOW
    ) == {"sources_changed", "quote_not_found"}


def test_an_edited_quote_stops_confirmation(settled, sources) -> None:
    """Even if the hash was computed again after the edit."""
    first = settled.requirements[0]
    source = first.sources[0].model_copy(update={"quote": "Everything is allowed."})
    edited = settled.model_copy(
        update={
            "requirements": (
                first.model_copy(update={"sources": (source,)}),
                *settled.requirements[1:],
            )
        }
    )
    assert codes(
        confirm, edited, edited.sha256, sources=sources, at=NOW
    ) == {"quote_not_found"}


def test_a_later_decision_cannot_bring_a_contradiction_back(
    settled, sources
) -> None:
    same = OwnerDecision(
        text="On second thought.",
        applies_when=when("Trips to another country.", names=["R4"]),
    )
    after = decide(settled, [same])
    assert codes(confirm, after, after.sha256, sources=sources, at=NOW) == {
        "contradiction_not_settled"
    }


def test_documents_without_a_process_cannot_be_confirmed() -> None:
    sources = source_set([extract_pasted("A poem about the sea.")])
    empty = {name: [] for name in BriefDraft.model_fields} | {
        "summary": "No process is described."
    }
    brief = check_brief(
        BriefDraft.model_validate(empty), objective="x", sources=sources
    )
    assert codes(confirm, brief, brief.sha256, sources=sources, at=NOW) == {
        "nothing_to_build"
    }
