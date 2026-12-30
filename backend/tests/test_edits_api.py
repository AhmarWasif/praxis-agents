"""An owner's edits through the API and the real worker loop, with stores in
memory. The database's own guarantees are tested in ``tests/db/test_edits.py``.
"""

import copy
import json
from dataclasses import replace

import pytest

from praxis.design import calls
from praxis.design.edits import MAX_EDIT_CHARS
from praxis.design.review import ReviewReply
from praxis.runtime.model import ModelError
from praxis.runtime.store import StoreError
from tests.design.memory import (
    approve,
    ask,
    ask_design,
    decide_more,
    design,
    edit,
    edit_body,
    last_task,
    start,
    walk,
)
from tests.design.processes import LIBRARY, TRAVEL
from tests.design.reviews import (
    ALTERED_FINDING,
    FIXED,
    altered_proposal,
    answer,
    finding,
    in_design,
    review,
    smaller_proposal,
)
from tests.test_workflows_api import (
    BAD,
    READY_LIBRARY,
    approved,
    changed_tool,
    confirmed,
    get,
    lab,  # noqa: F401  (a fixture)
    lower,
    ready,
    refusal,
    with_new_tool,
)

UNDEFINED = finding("decision_undefined", output_fields=["outcome"])
WITHDRAW_N4 = {"text": "Purchasing does this itself.", "withdraws": ["N4"]}
POLICY = {
    "text": "Unclear cases go to the lead engineer.",
    "adds": [{"statement": "Ask the lead.", "applicability": "Unclear cases."}],
}
ONLY_WORDS = {"text": "Clearer.", "corrects": {"summary": "Libraries."}}
LOST = ModelError("x", kind="Lost", may_be_billed=True)


def reworded(version, text="Apply R1 and R2 with care.", role=0):
    proposal = copy.deepcopy(version["proposal"])
    proposal["roles"][role]["instructions"] = text
    return proposal


def with_rule(version, name="R3"):
    """Gives a new requirement to the first role."""
    proposal = copy.deepcopy(version["proposal"])
    proposal["roles"][0]["requirement_ids"].append(name)
    return proposal


def blocked(lab, *findings, process=READY_LIBRARY):
    path, brief = confirmed(lab, process)
    _, version = design(
        *(lab.api, path, brief, lab.run),
        *(process.proposal, review(*(findings or [UNDEFINED]))),
    )
    assert version["readiness"] == "blocked"
    return path, brief, version


def change(lab, path, version, brief, *replies, **changes):
    return edit(lab.api, path, version, brief, lab.run, *replies, **changes)


def send(lab, path, version, brief, check=False, **changes):
    body = edit_body(lab.api, path, version, brief, **changes)
    where = f"/workflow-versions/{version['id']}/edits{'/check' * check}"
    return lab.api.post(where, json=body)


def problems(reply):
    assert reply.status_code == 422, reply.text
    return {p["code"] for p in reply.json()["problems"]}


# --- The case from the first real run -----------------------------------------


def test_from_a_blocked_design_to_a_finished_run(lab) -> None:
    """The owner takes a need out of scope and keeps the rest of the design."""
    path, old, version = blocked(lab, process=LIBRARY)
    assert "N4" in {b["ref"] for b in version["blockers"]}
    brief = decide_more(lab.api, old, WITHDRAW_N4, POLICY)
    proposal = with_rule(version)
    proposal["needs"].pop()
    settled = {
        "finding": "V1-F1",
        "reason": "The new rule says who decides.",
        "decisions": [2],
    }
    designer, task, new = change(
        *(lab, path, version, brief, review()),
        proposal=proposal,
        answers=[settled],
    )
    # Only the Reviewer was asked, once, and with nothing about the old review.
    (request,) = designer.requests
    assert request.reply_type is ReviewReply
    assert "previous_findings" not in request.data
    assert task["kind"] == "review_edit"
    assert task["edited_version_id"] == version["id"]
    assert task["usage"]["model_calls"] == 1

    assert new["based_on_version_id"] == version["id"]
    assert (new["number"], new["approved_at"]) == (2, None)
    assert new["brief_id"] == brief["id"]
    assert [(n["need_id"], n["how"]) for n in new["settled_needs"]] == [
        ("N4", "withdrawn")
    ]
    assert [s["need"]["id"] for s in new["scope_decisions"]] == ["N4"]
    (carried,) = new["earlier_findings"]
    assert (carried["ref"], carried["settled"]) == ("V1-F1", True)
    assert carried["checks"] == ["owner_decision"]
    assert new["readiness"] == "ready_for_owner_review"
    assert refusal(start(lab.api, new, LIBRARY.task_input)) == (
        "version_not_approved"
    )
    assert approve(lab.api, new).status_code == 200
    reply = start(lab.api, new, LIBRARY.task_input)
    lab.run(process=LIBRARY)
    run = lab.api.get(f"/runs/{reply.json()['run_id']}").json()
    assert run["status"] == "succeeded"
    # What the models designed is still there, unchanged.
    assert get(lab, version)["workflow"] == version["workflow"]


# --- Objections do not disappear ----------------------------------------------


def test_a_new_brief_alone_settles_nothing(lab) -> None:
    path, brief, version = blocked(lab)
    newer = decide_more(lab.api, brief, POLICY)
    _, _, new = change(
        lab, path, version, newer, review(), proposal=with_rule(version)
    )
    assert (new["readiness"], new["stopped"]) == ("blocked", "edit_blocked")
    (blocker,) = new["blockers"]
    assert (blocker["kind"], blocker["ref"]) == ("earlier_finding", "V1-F1")
    assert UNDEFINED["reason"] in blocker["message"]
    assert refusal(approve(lab.api, new)) == "not_ready_for_approval"

    # It is still open one version later, and can then be answered.
    (item,) = new["earlier_findings"]
    assert (item["ref"], item["settled"]) == ("V1-F1", False)
    settled = {"finding": "V1-F1", "reason": "Decided.", "decisions": [2]}
    _, _, last = change(
        lab, path, new, newer, review(), answers=[settled]
    )
    assert last["readiness"] == "ready_for_owner_review"
    assert approve(lab.api, last).status_code == 200


@pytest.mark.parametrize(
    ("evidence", "code"),
    [
        ({}, "evidence_missing"),
        ({"decisions": [1]}, "not_resolved"),  # made before the finding
        ({"decisions": [3]}, "not_resolved"),  # only rewrote the summary
        ({"decisions": [9]}, "unknown_id"),
        ({"finding": "V1-F2", "decisions": [2]}, "unknown_id"),
        (
            {"design_quotes": [in_design("review_lead", "Apply R1 and R2.")]},
            "not_resolved",  # these words were there before
        ),
        ({"decisions": [2], "need_ids": ["N3"]}, "not_resolved"),
    ],
)
def test_an_answer_needs_a_decision_or_change_code_can_see(
    lab, evidence, code
) -> None:
    path, brief, version = blocked(lab)
    newer = decide_more(lab.api, brief, POLICY, ONLY_WORDS)
    given = {"finding": "V1-F1", "reason": "Settled.", **evidence}
    reply = send(
        *(lab, path, version, newer),
        proposal=with_rule(version),
        answers=[given],
    )
    assert code in problems(reply)


def test_a_change_of_the_design_can_be_the_answer(lab) -> None:
    path, brief, version = blocked(lab)
    newer = decide_more(lab.api, brief, ONLY_WORDS)
    words = "Hand unclear cases to a person."
    given = {
        "finding": "V1-F1",
        "reason": "A person decides now.",
        "design_quotes": [in_design("review_lead", words)],
    }
    _, _, new = change(
        *(lab, path, version, newer, review()),
        proposal=reworded(version, words),
        answers=[given],
    )
    assert new["readiness"] == "ready_for_owner_review"
    assert new["earlier_findings"][0]["checks"] == ["new_words_found"]


def altered(lab):
    process = replace(TRAVEL, proposal=altered_proposal())
    path, brief = walk(lab.api, process, lambda: lab.run(process.draft))
    task = ask_design(lab.api, path, brief).json()["task_id"]
    # The Architect fails to answer, so the blocked draft is what remains.
    lost = [LOST] * 6
    lab.run(process.proposal, review(ALTERED_FINDING), *lost)
    made = lab.api.get(f"/design-tasks/{task}").json()["version_id"]
    version = lab.api.get(f"/workflow-versions/{made}").json()
    assert version["readiness"] == "blocked"
    return path, brief, version


@pytest.fixture
def no_waiting(monkeypatch):
    """Retries wait for real otherwise."""
    monkeypatch.setattr(calls, "MAX_WAIT_SECONDS", 0)


def test_the_reviewer_must_answer_for_the_same_brief(lab, no_waiting) -> None:
    path, brief, version = altered(lab)
    silent = review()  # says nothing about F1, so its reply is refused
    designer, task, new = change(
        *(lab, path, version, brief, silent, review(previous=[FIXED])),
        proposal=TRAVEL.proposal,
    )
    assert [f["id"] for f in designer.requests[0].data["previous_findings"]] == [
        "F1"
    ]
    assert task["usage"]["model_calls"] == 2
    assert (new["asked_again"], new["earlier_findings"]) == (["V1-F1"], [])
    assert len(new["claimed_resolutions"]) == 1
    assert new["readiness"] == "ready_for_owner_review"
    assert approve(lab.api, new).status_code == 200


def test_resolved_without_a_change_is_refused(lab, no_waiting) -> None:
    path, brief, version = altered(lab)
    proposal = copy.deepcopy(version["proposal"])
    proposal["roles"][0]["goal"] = "Check the deadline well."
    _, _, new = change(
        *(lab, path, version, brief, *[review(previous=[FIXED])] * 3),
        proposal=proposal,
    )
    assert (new["readiness"], new["stopped"]) == ("unreviewed", "reply_rejected")
    _, _, still = change(
        *(lab, path, new, brief, review(previous=[answer("F1", "still_open")])),
        proposal=proposal,
    )
    assert [b["ref"] for b in still["blockers"]] == ["F1"]


def test_an_unreviewed_version_in_between_hides_nothing(lab, no_waiting) -> None:
    path, brief, version = altered(lab)
    _, _, between = change(
        *(lab, path, version, brief, LOST), proposal=TRAVEL.proposal
    )
    assert between["readiness"] == "unreviewed"
    assert approve(lab.api, between).json()["readiness"] == "unreviewed"
    # The same edit again is allowed, because nobody reviewed it.
    designer, _, new = change(
        lab, path, between, brief, review(previous=[FIXED])
    )
    assert new["asked_again"] == ["V1-F1"]
    assert designer.requests[0].data["previous_findings"]
    assert new["readiness"] == "ready_for_owner_review"


def test_an_unreviewed_version_settles_nothing_for_a_newer_brief(
    lab, no_waiting
) -> None:
    path, brief, version = blocked(lab)
    newer = decide_more(lab.api, brief, POLICY)
    settled = {"finding": "V1-F1", "reason": "Decided.", "decisions": [2]}
    _, _, between = change(
        *(lab, path, version, newer, LOST),
        proposal=with_rule(version),
        answers=[settled],
    )
    assert between["readiness"] == "unreviewed"
    assert between["earlier_findings"][0]["settled"] is True
    _, _, new = change(lab, path, between, newer, review())
    assert [b["ref"] for b in new["blockers"]] == ["V1-F1"]


def test_open_findings_of_both_kinds_are_carried(lab) -> None:
    path, brief, version = blocked(lab)
    second = decide_more(lab.api, brief, ONLY_WORDS)
    _, _, v2 = change(lab, path, version, second, review(UNDEFINED))
    assert [b["ref"] for b in v2["blockers"]] == ["F1", "V1-F1"]
    third = decide_more(lab.api, second, POLICY)
    _, _, v3 = change(
        lab, path, v2, third, review(), proposal=with_rule(v2)
    )
    assert [b["ref"] for b in v3["blockers"]] == ["V1-F1", "V2-F1"]


def test_an_unsupported_need_blocks_until_it_is_settled(lab) -> None:
    path, brief = confirmed(lab, LIBRARY)
    _, version = design(
        lab.api, path, brief, lab.run, LIBRARY.proposal, review()
    )
    seen = send(
        *(lab, path, version, brief), check=True, proposal=reworded(version)
    ).json()
    assert [b["ref"] for b in seen["known_blockers"]] == ["N4"]
    proposal = copy.deepcopy(version["proposal"])
    proposal["needs"][3]["decision"] = "recommend_only"
    _, _, new = change(
        lab, path, version, brief, review(), proposal=proposal
    )
    assert new["settled_needs"][0]["how"] == "decided_differently"
    # The owner still has to accept that a person does it.
    reply = approve(lab.api, new, accepted_need_ids=["N3"])
    assert refusal(reply) == "needs_not_accepted"
    assert approve(lab.api, new).status_code == 200


# --- What an edit can start from ----------------------------------------------


def test_only_the_latest_version_can_be_edited(lab) -> None:
    path, brief, first = ready(lab)
    _, _, second = change(
        *(lab, path, first, brief, review(UNDEFINED)), proposal=reworded(first)
    )
    assert second["readiness"] == "blocked"
    newer = decide_more(lab.api, brief, POLICY)
    for target in (brief, newer):
        reply = send(lab, path, first, target, proposal=with_rule(first))
        assert reply.status_code == 409
    assert reply.json() == {
        "error": "stale_version",
        "latest_version_id": second["id"],
    }
    assert refusal(approve(lab.api, first)) == "stale_version"


def test_edit_after_another_extraction_is_refused(lab) -> None:
    """R1 could be another rule now."""
    path, brief, version = ready(lab)
    ask(lab.api, path, last_task(lab.api, path), discard_decisions=True)
    lab.run(LIBRARY.draft)
    listed = lab.api.get(f"{path}/briefs").json()["briefs"][-1]
    fresh = lab.api.get(f"/briefs/{listed['id']}").json()
    newer = decide_more(lab.api, fresh, WITHDRAW_N4)
    reply = send(lab, path, version, newer, proposal=reworded(version))
    assert refusal(reply) == "brief_extracted_again"


def test_brief_of_another_project_is_not_found(lab) -> None:
    path, _, version = ready(lab)
    _, other = confirmed(lab)
    reply = send(lab, path, version, other, proposal=reworded(version))
    assert reply.status_code == 404


@pytest.mark.parametrize("where", ["", "/check"])
def test_unknown_version(lab, where) -> None:
    path, brief, version = ready(lab)
    body = edit_body(lab.api, path, version, brief)
    for key in ("nonsense", brief["id"]):
        url = f"/workflow-versions/{key}/edits{where}"
        assert lab.api.post(url, json=body).status_code == 404


# --- Refused before anything is saved or paid ---------------------------------


def broken(**changes):
    def apply(proposal):
        for name, value in changes.items():
            proposal[name] = value

    return apply


def drop_requirement(proposal):
    for role in proposal["roles"]:
        role["requirement_ids"] = [
            r for r in role["requirement_ids"] if r != "R2"
        ]
        role["instructions"] = "Work."


def add_tool(proposal):
    proposal["roles"][0]["tools"] = ["github.get_issue"]
    proposal["needs"][0]["decision"] = "unsupported"
    proposal["needs"][0]["tools"] = []


def unknown_tool(proposal):
    proposal["needs"][0]["tools"] = ["github.delete_everything"]


def forget_need(proposal):
    proposal["needs"].pop()


def broken_text(proposal):
    proposal["needs"][0]["need_id"] = "\ud800"


@pytest.mark.parametrize(
    ("spoil", "code"),
    [
        (drop_requirement, "unassigned_requirement"),
        (add_tool, "unjustified_tool"),
        (unknown_tool, "unregistered_tool"),
        (forget_need, "need_decision_missing"),
        (broken(pattern="sequential"), "wrong_position"),
        (broken(roles=[]), "invalid_structure"),
        (broken(output_fields=[]), "invalid_structure"),
        (broken(rationale="x" * MAX_EDIT_CHARS), "invalid_structure"),
        (broken_text, "text_not_storable"),
        (lambda proposal: None, "no_change"),
        (broken(rationale="Only an explanation."), "no_change"),
    ],
)
@pytest.mark.parametrize("check", [True, False])
def test_invalid_edits_cost_nothing(lab, spoil, code, check) -> None:
    path, brief, version = ready(lab)
    before = last_task(lab.api, path)
    proposal = copy.deepcopy(version["proposal"])
    spoil(proposal)
    body = edit_body(lab.api, path, version, brief, proposal)
    where = f"/workflow-versions/{version['id']}/edits{'/check' * check}"
    reply = lab.api.post(
        where,
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert code in problems(reply)
    assert last_task(lab.api, path) == before
    assert lab.run().requests == []


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        ({"max_steps": 2}, "limit_too_low"),
        ({"max_total_tokens": 10}, "limit_too_low"),
        ({"max_steps": 21}, "limit_exceeds_cap"),
        ({"max_steps": 0}, None),
        ({"max_steps": "9"}, None),
    ],
)
def test_limits_stay_between_the_minimum_and_the_caps(lab, limits, code) -> None:
    path, brief, version = ready(lab)
    wanted = {**version["workflow"]["limits"], **limits}
    reply = send(lab, path, version, brief, limits=wanted)
    assert reply.status_code == 422
    if code:
        assert problems(reply) == {code}


def test_owner_limits_are_used_and_verified(lab) -> None:
    path, brief, version = ready(lab)
    assert version["owner_limits"] is None
    wanted = {**version["workflow"]["limits"], "max_steps": 9}
    _, _, new = change(lab, path, version, brief, review(), limits=wanted)
    assert new["workflow"]["limits"] == new["owner_limits"] == wanted
    assert approve(lab.api, new).status_code == 200


@pytest.mark.parametrize(
    "extra",
    ["requirements", "objective", "extra_approval_tools", "budget", "review"],
)
def test_an_edit_cannot_carry_anything_else(lab, extra) -> None:
    path, brief, version = ready(lab)
    proposal = {**reworded(version), extra: []}
    assert send(lab, path, version, brief, proposal=proposal).status_code == 422
    reply = send(
        *(lab, path, version, brief), proposal=reworded(version), **{extra: []}
    )
    assert reply.status_code == 422


# --- Everything is checked again when it counts -------------------------------


def test_the_free_check_saves_nothing_and_says_what_would_happen(lab) -> None:
    path, brief, version = ready(lab)
    before = last_task(lab.api, path)
    reply = send(
        *(lab, path, version, brief), check=True, proposal=reworded(version)
    )
    assert reply.status_code == 200, reply.text
    seen = reply.json()
    assert seen["known_blockers"] == []
    assert last_task(lab.api, path) == before
    _, _, new = change(
        *(lab, path, version, brief, review()), proposal=reworded(version)
    )
    # Exactly what was announced, down to the hash.
    assert (new["draft_sha256"], new["workflow"]) == (
        seen["draft_sha256"],
        seen["workflow"],
    )


@pytest.mark.parametrize(
    ("happens", "code"),
    [
        ("documents", "sources_changed"),
        ("brief", "stale_brief"),
        ("unconfirmed", "brief_not_confirmed"),
        ("task", "design_task_active"),
        ("version", "stale_task"),
        ("tool", "invalid"),
        ("cap", "invalid"),
    ],
)
def test_passing_the_check_does_not_skip_a_later_one(lab, happens, code) -> None:
    path, brief, version = ready(lab)
    body = edit_body(lab.api, path, version, brief, reworded(version))
    where = f"/workflow-versions/{version['id']}/edits"
    assert lab.api.post(f"{where}/check", json=body).status_code == 200
    match happens:
        case "documents":
            lab.api.post(f"{path}/documents/text", json={"text": "More."})
        case "brief":
            decide_more(lab.api, brief, POLICY)
        case "unconfirmed":
            newer = decide_more(lab.api, brief, POLICY, confirm=False)
            body["brief_id"] = newer["id"]
            body["expected_brief_sha256"] = newer["sha256"]
        case "task":
            ask_design(lab.api, path, brief)
        case "version":
            design(
                *(lab.api, path, brief, lab.run),
                *(smaller_proposal(), review()),
            )
        case "tool":
            lab.server.catalog = changed_tool(requires_approval=True)
        case "cap":
            lab.server.caps = lower(max_steps=2)
    before = last_task(lab.api, path)
    reply = lab.api.post(where, json=body)
    if code == "invalid":
        assert reply.status_code == 422, reply.text
    else:
        assert refusal(reply) == code
    assert last_task(lab.api, path) == before


@pytest.mark.parametrize(
    ("change_", "code"),
    [
        ({"expected_draft_sha256": "0" * 64}, "stale_draft"),
        ({"expected_brief_sha256": "0" * 64}, "stale_revision"),
        ({"acknowledged_question_ids": []}, "questions_not_acknowledged"),
    ],
)
def test_the_owner_must_have_seen_what_is_edited(lab, change_, code) -> None:
    path, brief, version = ready(lab)
    changes = {"proposal": reworded(version), **change_}
    assert refusal(send(lab, path, version, brief, **changes)) == code


def test_a_late_copy_is_not_reviewed_twice(lab) -> None:
    path, brief, version = ready(lab)
    body = edit_body(lab.api, path, version, brief, reworded(version))
    where = f"/workflow-versions/{version['id']}/edits"
    assert lab.api.post(where, json=body).status_code == 202
    assert refusal(lab.api.post(where, json=body)) == "design_task_active"
    lab.run(review())
    assert refusal(lab.api.post(where, json=body)) == "stale_task"


def test_worker_with_other_tools_leaves_the_edit_alone(lab) -> None:
    path, brief, version = ready(lab)
    send(lab, path, version, brief, proposal=reworded(version))
    lab.server.catalog = with_new_tool()
    assert lab.run(review()).requests == []


@pytest.mark.parametrize("error", [StoreError("x"), KeyboardInterrupt()])
def test_after_a_crash_the_edit_can_be_sent_again(lab, error) -> None:
    path, brief, version = ready(lab)

    def crash(request):
        raise error

    reply = send(lab, path, version, brief, proposal=reworded(version))
    with pytest.raises(type(error)):
        lab.run(crash)
    assert lab.run(review()).requests == []  # nothing is repeated by itself
    view = lab.api.get(f"/design-tasks/{reply.json()['task_id']}").json()
    assert (view["status"], view["version_id"]) == ("running", None)
    assert view["usage"]["unmeasured_calls"] == 1


def test_the_budget_allows_three_calls(lab) -> None:
    path, brief, version = ready(lab)
    designer, task, new = change(
        *(lab, path, version, brief, *[BAD] * 9), proposal=reworded(version)
    )
    assert len(designer.requests) == 3
    assert (task["status"], new["stopped"]) == ("succeeded", "reply_rejected")


# --- Approvals and runs of the version before ---------------------------------


@pytest.mark.parametrize("outcome", ["waiting", "blocked", "lost", "ready"])
def test_an_edit_does_not_stop_the_approved_version(lab, outcome) -> None:
    path, brief, version = approved(lab)
    queued = start(lab.api, version, LIBRARY.task_input).json()["run_id"]
    reply = send(lab, path, version, brief, proposal=reworded(version))
    assert reply.status_code == 202
    if outcome != "waiting":
        lab.versions.waiting.clear()
        replies = {
            "blocked": review(UNDEFINED), "lost": LOST, "ready": review()
        }  # fmt: skip
        if outcome == "lost":
            lost = ModelError("x", kind="Lost", retryable=False)
            replies["lost"] = lost
        lab.run(replies[outcome])
        new = lab.api.get(f"{path}/workflow-versions").json()["versions"][-1]
        # No approval came along.
        assert (new["number"], new["approved_at"]) == (2, None)
        assert refusal(start(lab.api, new, LIBRARY.task_input)) == (
            "version_not_approved"
        )
    assert get(lab, version)["approved_at"] == version["approved_at"]
    assert start(lab.api, version, LIBRARY.task_input).status_code == 202
    assert lab.runs.load(queued).status == "queued"


def test_approving_the_edit_replaces_the_older_version(lab) -> None:
    path, brief, version = approved(lab)
    run_id = start(lab.api, version, LIBRARY.task_input).json()["run_id"]
    snapshot = lab.runs.load(run_id).config
    waiting, lab.versions.waiting = lab.versions.waiting, []
    _, _, new = change(
        *(lab, path, version, brief, review()), proposal=reworded(version)
    )
    assert approve(lab.api, new).status_code == 200
    assert refusal(start(lab.api, version, LIBRARY.task_input)) == (
        "version_superseded"
    )
    # The queued run still executes what was approved when it was queued.
    lab.versions.waiting = waiting
    lab.run(process=LIBRARY)
    state = lab.runs.load(run_id)
    assert (state.status, state.config) == ("succeeded", snapshot)


@pytest.mark.parametrize(
    ("happens", "code"),
    [
        ("brief", "stale_brief"),
        ("documents", "sources_changed"),
        ("tool", "workflow_incompatible"),
        ("cap", "workflow_incompatible"),
    ],
)
def test_an_approved_edit_runs_only_while_its_conditions_hold(
    lab, happens, code
) -> None:
    path, brief, version = ready(lab)
    _, _, new = change(
        *(lab, path, version, brief, review()), proposal=reworded(version)
    )
    assert approve(lab.api, new).status_code == 200
    assert get(lab, new)["runs_refused"] is None
    match happens:
        case "brief":
            newer = decide_more(lab.api, brief, POLICY)
            _, _, last = change(
                *(lab, path, new, newer, review()), proposal=with_rule(new)
            )
            assert last["readiness"] == "ready_for_owner_review"
        case "documents":
            lab.api.post(f"{path}/documents/text", json={"text": "More."})
        case "tool":
            lab.server.catalog = changed_tool(description="Other.")
        case "cap":
            lab.server.caps = lower(max_steps=3)
    assert get(lab, new)["runs_refused"] == code
    assert refusal(start(lab.api, new, LIBRARY.task_input)) == code


@pytest.mark.parametrize("part", ["edit", "asked", "base", "limits", "answers"])
def test_a_changed_record_is_not_approved(lab, part) -> None:
    path, brief, old = blocked(lab)
    newer = decide_more(lab.api, brief, POLICY)
    settled = {"finding": "V1-F1", "reason": "Decided.", "decisions": [2]}
    _, _, new = change(
        *(lab, path, old, newer, review()),
        proposal=with_rule(old),
        answers=[settled],
    )
    key = next(k for k in lab.designs.kept if str(k) == new["id"])
    kept = lab.designs.kept[key]
    made, changes = kept.design.edit, {}
    task = lab.designs.tasks[kept.task_id]
    match part:
        case "edit":
            changes = {"edit": None}
        case "asked":  # the open finding is left out
            changes = {"edit": made.model_copy(update={"carried": ()})}
        case "base":
            hash_ = {"base_draft_sha256": "0" * 64}
            changes = {"edit": made.model_copy(update=hash_)}
        case "limits" | "answers":  # not what the owner had sent
            other = {"answers": ()}
            if part == "limits":
                other = {"limits": kept.draft.config.limits}
            context = replace(
                task.context, edit=task.context.edit.model_copy(update=other)
            )
            lab.designs.tasks[task.id] = replace(task, context=context)
    lab.designs.kept[key] = replace(
        kept, design=kept.design.model_copy(update=changes)
    )
    assert refusal(approve(lab.api, new)) == "design_record_not_verified"


def test_owner_text_in_a_brief_is_visible_as_such(lab) -> None:
    _, brief = confirmed(lab)
    newer = decide_more(lab.api, brief, ONLY_WORDS)["brief"]
    assert newer["summary_owner_decision"] == "Clearer."
    assert "summary_owner_decision" not in brief["brief"]
    assert "owner_decision" not in newer["steps"][0]
    # The earlier revision can still be read.
    old = lab.api.get(f"/briefs/{brief['id']}").json()
    assert (old["state"], old["brief"]) == ("superseded", brief["brief"])
