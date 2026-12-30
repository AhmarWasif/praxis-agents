"""Briefs and designs stored by 4.4a-3 stay readable, equal and approvable, and
the models are still sent the same data.

Two things changed on purpose after benchmark 01: the words of the three prompts,
and how a token limit is calculated. The record was not replaced. It is compared
under the old rule for limits, which stored drafts still need.
"""

import hashlib
import json
from functools import partial

import pytest

from praxis.design import steps
from praxis.design.brief import Brief, ConfirmedBrief, canonical_json, confirm
from praxis.design.compile import WorkflowDraft, compile_workflow
from praxis.design.readiness import Design, verify_design
from praxis.design.review import Review
from tests.compat.phase4 import BASELINE, DESIGNS, record
from tests.design.processes import sources_of
from tests.design.reviews import CAPS, CATALOG

SAVED = json.loads(BASELINE.read_text())

# Written out, so that replacing the recorded file cannot hide a change.
FILE = "2ad84b3cc5a0ade8342a5dd0f64b433781e9e2df6b175cdd7e5c63bcd8683a75"
RECORDED_PROMPTS = {
    "EXTRACT": "53dbba2d6cdb18d85ac215f0ec5cd1ed"
    "1e2ad1d9b471f958ae41744851b287bb",
    "PROPOSE": "ab93fea561bdff257c814d04ddfb8728"
    "b1966613ea2d013f5267b7706628db5b",
    "REVIEW": "1ed922b8ed059a6d2f35fc461d59c7cc"
    "8650f0db3b028003df25ccd5a664f93f",
}
PROMPTS = {  # as changed after benchmarks 01 and 02
    "EXTRACT": "17451c48a6edb593b208558c6aa2b316"
    "d14d9c99a1ebcbf352f3702bcaaee887",
    "PROPOSE": "2017cc248fb4421e414092539fdb880c"
    "70b90c5557de36355d159930b71bf935",
    "REVIEW": "fa659df33139b5151e03ab4bd1877c50"
    "f4988ce510f8362703e8bfe57326164e",
}
STAGES = {"extract": "EXTRACT", "architect": "PROPOSE", "reviewer": "REVIEW"}
designs = pytest.mark.parametrize("name", DESIGNS)


def test_the_record_itself_was_not_replaced() -> None:
    assert hashlib.sha256(BASELINE.read_bytes()).hexdigest() == FILE


@pytest.mark.parametrize("name", PROMPTS)
def test_prompts_are_unchanged(name) -> None:
    text = getattr(steps, name)
    assert hashlib.sha256(text.encode()).hexdigest() == PROMPTS[name]


@designs
def test_the_same_is_stored_and_sent(name, monkeypatch) -> None:
    """Every stored text, and the data and reply schema of every request."""
    monkeypatch.setattr(
        steps, "compile_workflow", partial(compile_workflow, limits_rule=1)
    )
    now, before = record(name), SAVED[name]
    assert now.keys() == before.keys()
    for stage, requests in now["requests"].items():
        old = before["requests"][stage]
        assert len(requests) == len(old)
        for mine, theirs in zip(requests, old):
            assert mine["instructions"] == getattr(steps, STAGES[stage])
            recorded = hashlib.sha256(theirs["instructions"].encode()).hexdigest()
            assert recorded == RECORDED_PROMPTS[STAGES[stage]]
            for part in ("data", "schema"):
                assert mine[part] == theirs[part], (stage, part)
    for part in before.keys() - {"requests"}:
        assert now[part] == before[part], part


@designs
def test_only_the_token_limit_of_a_new_draft_differs(name) -> None:
    for now, before in zip(record(name)["drafts"], SAVED[name]["drafts"]):
        now, before = json.loads(now), json.loads(before)
        assert now.pop("limits_rule") == 2
        assert now.pop("config_sha256") != before.pop("config_sha256")
        tokens = now["config"]["limits"].pop("max_total_tokens")
        assert tokens > before["config"]["limits"].pop("max_total_tokens")
        assert tokens <= CAPS.max_total_tokens
        assert now == before


@designs
def test_stored_records_are_read_and_written_back_unchanged(name) -> None:
    saved = SAVED[name]
    for model, texts in (
        (Brief, saved["briefs"]),
        (ConfirmedBrief, [saved["confirmed"]]),
        (WorkflowDraft, saved["drafts"]),
        (Review, saved["reviews"]),
        (Design, [saved["design"]]),
    ):
        for text in texts:
            again = model.model_validate_json(text).model_dump(mode="json")
            assert canonical_json(again) == text


@designs
def test_a_stored_design_still_passes_every_check(name) -> None:
    process, *_ = DESIGNS[name]
    saved, sources = SAVED[name], sources_of(process)
    kept = ConfirmedBrief.model_validate_json(saved["confirmed"])
    confirmed = confirm(
        kept.brief, kept.brief_sha256, sources=sources, at=kept.confirmed_at
    )
    result = verify_design(
        Design.model_validate_json(saved["design"]),
        confirmed,
        sources=sources,
        catalog=CATALOG,
        caps=CAPS,
    )
    blocked = name == "blocked_by_a_need"
    assert result.status == ("blocked" if blocked else "ready_for_owner_review")
