"""Rules for tasks and stored briefs, and the record of every model call."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from praxis.design import tasks
from praxis.design.brief import (
    Brief,
    OwnerDecision,
    canonical_json,
    confirm,
    content_sha256,
    decide,
)
from praxis.design.calls import DesignBudget, DesignFailed
from praxis.design.fake_model import FakeDesigner
from praxis.design.issues import DesignIssues
from praxis.design.recording import RecordedModel
from praxis.design.steps import extract_brief
from praxis.design.tasks import (
    StoredBrief,
    next_revision,
    usage_of,
    valid_confirmation,
)
from praxis.intake.extract import extract_document, extract_pasted
from praxis.intake.sources import source_set
from praxis.runtime.model import (
    ModelError,
    ModelResponse,
    TokenBudgetTooSmall,
)
from praxis.runtime.store import ClaimLost
from tests.design.memory import AWKWARD, CallRecord
from tests.design.processes import LIBRARY, TRAVEL, brief_of, sources_of
from tests.design.test_calls import BAD

NOW = datetime(2026, 12, 27, tzinfo=UTC)
BUSY = ModelError(kind="Busy", retryable=True)
LOST = ModelError(kind="Lost", retryable=True, may_be_billed=True)
PRICED = ModelResponse(
    output=TRAVEL.draft, input_tokens=7, output_tokens=5, cost_usd="0.0123"
)
CUT = ModelResponse(
    output=None, stop="truncated", input_tokens=9, output_tokens=8
)


@pytest.fixture(scope="module")
def sources():
    return sources_of(TRAVEL)


@pytest.fixture(scope="module")
def library():
    documents = sources_of(LIBRARY)
    return brief_of(LIBRARY, documents), documents


def extract(sources, *replies, log=None, **budget):
    """Returns (result or failure, what was recorded, the fake model)."""
    log, model = log or CallRecord(), FakeDesigner(*replies)
    try:
        done = extract_brief(
            RecordedModel(model, log, clock=lambda: 0.0),
            sources,
            TRAVEL.objective,
            budget=DesignBudget(**budget),
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )
    except DesignFailed as error:
        done = error
    return done, log.events, model


# --- Recording calls ---------------------------------------------------------


@pytest.mark.parametrize(
    ("replies", "recorded"),
    [
        ([PRICED], [("first", "replied")]),
        (
            [BAD, PRICED],
            [("first", "replied"), ("correction", "replied")],
        ),
        (
            [BUSY, LOST, PRICED],
            [("first", "error"), ("retry", "error"), ("retry", "replied")],
        ),
        (
            [BAD, LOST, PRICED],
            [("first", "replied"), ("correction", "error"), ("retry", "replied")],
        ),
        ([CUT, PRICED], [("first", "replied"), ("retry", "replied")]),
        ([BAD, BAD, BAD], [("first", "replied")] + [("correction", "replied")] * 2),
        ([ModelError(kind="Denied")], [("first", "error")]),
        ([TokenBudgetTooSmall()], [("first", "not_sent")]),
    ],
    ids=str,
)
def test_every_attempt_is_recorded_and_counted_once(
    sources, replies, recorded
) -> None:
    done, events, model = extract(sources, *replies)
    starts = [e for e in events if e.type == "call_started"]
    ends = [e for e in events if e.type == "call_ended"]
    assert [
        (s.details["reason"], e.details["outcome"])
        for s, e in zip(starts, ends, strict=True)
    ] == recorded
    assert [e.call for e in ends] == list(range(1, len(model.requests) + 1))
    # The loop counts on its own. Both must come to the same figures.
    calculated = usage_of(events).model_dump(exclude={"active_seconds"})
    assert calculated == done.usage.model_dump(exclude={"active_seconds"})


def test_a_call_counts_as_estimated_or_as_measured_never_both(sources) -> None:
    _, events, _ = extract(sources, BAD, PRICED)
    for cut in range(len(events) + 1):
        seen = events[:cut]
        open_calls = cut % 2
        usage = usage_of(seen)
        assert usage.model_calls == (cut + 1) // 2
        assert usage.unmeasured_calls == open_calls
        assert usage.assumed_tokens == 1_000 * open_calls
        assert usage.input_tokens == (0, 0, 100, 100, 107)[cut]
        # Reading twice, or reading a record twice, changes nothing.
        assert usage_of([*seen, *seen]) == usage


def test_nothing_is_sent_if_the_call_cannot_be_recorded(sources) -> None:
    class Revoked(CallRecord):
        def call_started(self, call, details):
            if call == 2:
                raise ClaimLost("x")
            super().call_started(call, details)

    model = FakeDesigner(BAD, PRICED)
    with pytest.raises(ClaimLost):
        extract_brief(
            RecordedModel(model, Revoked()), sources, TRAVEL.objective
        )
    assert len(model.requests) == 1


def test_unexpected_error_leaves_the_call_at_its_estimate(sources) -> None:
    log = CallRecord()
    with pytest.raises(RuntimeError):
        extract(sources, RuntimeError("bug"), log=log)
    assert [e.type for e in log.events] == ["call_started"]
    assert usage_of(log.events).assumed_tokens == 1_000


def test_records_hold_no_text(sources) -> None:
    _, events, _ = extract(sources, BAD, PRICED)
    text = json.dumps([e.details for e in events])
    assert "team lead" not in text and "unter2" not in text


def test_a_long_requested_wait_ends_the_task(sources) -> None:
    long = ModelError(kind="Busy", retryable=True, retry_after=301)
    done, _, model = extract(sources, long, PRICED)
    assert (done.code, len(model.requests)) == ("model_error", 1)
    allowed = ModelError(kind="Busy", retryable=True, retry_after=300)
    done, _, model = extract(sources, allowed, PRICED)
    assert len(model.requests) == 2 and done.value


# --- Hashes ------------------------------------------------------------------


def test_the_hash_is_that_of_the_stored_text(library) -> None:
    """Migration 0003 hashes the stored text as UTF-8. So must we."""
    brief, _ = library
    for text in AWKWARD:
        rule = {"statement": text, "applicability": text}
        changed = decide(brief, [OwnerDecision(text=text, adds=[rule])])
        stored = canonical_json(changed.model_dump(mode="json"))
        assert stored.isascii()  # so no encoding can change it
        assert hashlib.sha256(stored.encode()).hexdigest() == changed.sha256
        assert Brief.model_validate_json(stored) == changed
        assert Brief.model_validate_json(stored).sha256 == changed.sha256


def test_hashing_ignores_key_order_and_nothing_else() -> None:
    assert content_sha256({"a": 1, "b": 2}) == content_sha256({"b": 2, "a": 1})
    different = [
        *AWKWARD,
        *([1], [True], ["1"], [None], [], {}, "", [1, 2], [2, 1]),
    ]
    assert len({content_sha256(item) for item in different}) == len(different)
    # Fixed for good: stored hashes depend on it.
    assert canonical_json({"b": "é\U0001f600", "a": [1, None]}) == (
        '{"a": [1, null], "b": "\\u00e9\\ud83d\\ude00"}'
    )


# --- Decisions and confirmations -----------------------------------------------


def stored(brief, confirmed_at=NOW, key=1):
    return StoredBrief(
        UUID(int=key), uuid4(), uuid4(), key, brief, NOW, confirmed_at
    )


def test_when_a_confirmation_counts(library) -> None:
    brief, documents = library
    mine, newer = stored(brief), stored(brief, None, key=2)
    first = confirm(brief, brief.sha256, sources=documents, at=NOW)
    assert valid_confirmation(mine, mine, documents) == first
    assert valid_confirmation(stored(brief, None), mine, documents) is None
    assert valid_confirmation(mine, newer, documents) is None

    (document,) = documents.documents
    extra = extract_pasted("Another rule.")
    for other in ([document, extra], [extra, document], [extra]):
        assert valid_confirmation(mine, mine, source_set(other)) is None
    # The same file uploaded again under another name says the same.
    again = extract_document("renamed.md", LIBRARY.document.encode())
    assert valid_confirmation(mine, mine, source_set([again])) == first


def test_references_are_checked_and_not_only_the_fingerprint(library) -> None:
    """A brief whose quote is not in the documents never counts."""
    brief, documents = library
    rule = brief.requirements[0]
    source = rule.sources[0].model_copy(update={"quote": "Invented."})
    forged = brief.model_copy(
        update={
            "requirements": (rule.model_copy(update={"sources": (source,)}),)
        }
    )
    assert forged.source_fingerprint == documents.fingerprint
    item = stored(forged)
    assert valid_confirmation(item, item, documents) is None


def test_decision_with_an_unknown_section_is_refused_at_once(library) -> None:
    brief, documents = library
    need = {"description": "x", "effect": "read", "section_ids": ["D9-S001"]}
    with pytest.raises(DesignIssues) as caught:
        next_revision(
            brief, [OwnerDecision(text="Also this.", adds_needs=[need])], documents
        )
    (issue,) = caught.value.issues
    assert issue.path == "decisions.0.adds_needs.0.section_ids"


def test_brief_cannot_grow_without_limit(library, monkeypatch) -> None:
    brief, documents = library
    monkeypatch.setattr(tasks, "MAX_BRIEF_CHARS", 100)
    withdraw = OwnerDecision(text="Not ours.", withdraws=["N4"])
    with pytest.raises(DesignIssues, match="too long"):
        next_revision(brief, [withdraw], documents)
