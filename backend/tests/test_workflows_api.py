"""Designs, approval and approved runs through the API and the real worker
loop, with stores in memory. The database's own guarantees are tested in
``tests/db/test_versions.py``.
"""

import json
import logging
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from praxis import worker
from praxis.api.briefs import design_store_opener
from praxis.api.projects import project_store_opener
from praxis.api.routes import store_opener
from praxis.api.terms import RunTerms, run_terms
from praxis.api.workflows import Rules, server_rules, version_store_opener
from praxis.design.compile import constraints_sha256
from praxis.design.fake_model import FakeDesigner
from praxis.design.tasks import usage_of
from praxis.main import create_app
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelError
from praxis.runtime.state import ModelPin, transition
from praxis.runtime.store import StoreError
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.issues import issue_catalog
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import PlatformCaps
from praxis.worker import StopRequest, work
from tests.design.memory import (
    MemoryDesigns,
    MemoryVersions,
    approve,
    ask,
    ask_design,
    design,
    last_task,
    start,
    walk,
)
from tests.design.processes import LIBRARY, TRAVEL
from tests.design.reviews import (
    ALTERED_FINDING,
    FIXED,
    OUT_OF_SCOPE,
    altered_proposal,
    finding,
    review,
    smaller_proposal,
)
from tests.test_api import Store
from tests.test_projects_api import TOKEN, MemoryStore, client
from tests.tools.scripts import sandbox

SECRET = "hunter2-planted"
PIN = FakeModel({}).pin
SCOPE = sandbox().scope
READY_LIBRARY = replace(
    LIBRARY, decisions=(OUT_OF_SCOPE,), proposal=smaller_proposal()
)
READY = {"travel": TRAVEL, "library": READY_LIBRARY}
BAD = {"nonsense": True}


def changed_tool(name="github.get_issue", **changes):
    """Today's tools, with one declaration changed."""
    return ToolCatalog(
        ToolDeclaration(**{**dict(tool), **changes})
        if tool.id == name
        else tool
        for tool in issue_catalog()
    )


def with_new_tool():
    new = ToolDeclaration(
        id="github.search",
        description="Search.",
        effect="read",
        requires_approval=False,
    )
    return ToolCatalog([*issue_catalog(), new])


def without(name):
    return ToolCatalog(t for t in issue_catalog() if t.id != name)


def lower(**caps):
    return PlatformCaps(**caps)


@pytest.fixture
def lab(monkeypatch):
    """No credentials are set: nothing here may need them."""
    for name in ("ANTHROPIC_API_KEY", "PRAXIS_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    projects, runs = MemoryStore(), Store()
    designs = MemoryDesigns(projects)
    versions = MemoryVersions(designs, runs)
    server = SimpleNamespace(catalog=issue_catalog(), caps=PlatformCaps())
    app = create_app()

    def opener(store):
        @contextmanager
        def opened():
            yield store

        return lambda: opened

    for dependency, store in (
        (project_store_opener, projects),
        (design_store_opener, designs),
        (version_store_opener, versions),
        (store_opener, runs),
    ):
        app.dependency_overrides[dependency] = opener(store)
    app.dependency_overrides[server_rules] = lambda: Rules(
        server.catalog, server.caps
    )
    app.dependency_overrides[run_terms] = lambda: RunTerms(
        PIN, SCOPE, server.catalog, server.caps
    )
    for name, stand_in in (
        ("claim_next", versions.claim_next),
        ("expire_due", lambda conn: []),
        ("pinned_tools", versions.pinned_tools),
        ("PostgresRunStore", lambda conn, claim: runs),
        ("claim_design", designs.claim),
        ("ClaimedTask", designs.claimed),
    ):
        monkeypatch.setattr(worker, name, stand_in)

    def run(*replies, process=None, model=None):
        """Let a worker do everything that waits. Returns its designer."""
        stop, designer = StopRequest(), FakeDesigner(*replies)
        for task in designs.tasks.values():
            designer.pin = task.model_pin

        def idle(_):
            stop.requested = True

        monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=idle))
        model = model or FakeModel(process.replies() if process else {})
        tools = process and process.tools() or sandbox()
        # The same handlers, declared as this server declares them today.
        declared = {t.id for t in server.catalog if not t.requires_approval}
        tools = ToolDispatcher(
            server.catalog,
            {k: h for k, h in tools._handlers.items() if k in declared},
            tools.scope,
        )
        work(None, model, tools, stop, designer, server.caps)
        return designer

    level = worker.log.level
    worker.log.setLevel(logging.INFO)
    yield SimpleNamespace(
        api=client(app),
        designs=designs,
        versions=versions,
        runs=runs,
        run=run,
        server=server,
    )
    worker.log.setLevel(level)


def confirmed(lab, process=READY_LIBRARY):
    return walk(lab.api, process, lambda: lab.run(process.draft))


def ready(lab, process=READY_LIBRARY):
    path, brief = confirmed(lab, process)
    _, version = design(
        lab.api, path, brief, lab.run, process.proposal, review()
    )
    assert version["readiness"] == "ready_for_owner_review"
    return path, brief, version


def approved(lab, process=READY_LIBRARY):
    path, brief, version = ready(lab, process)
    reply = approve(lab.api, version)
    assert reply.status_code == 200, reply.text
    return path, brief, reply.json()


def get(lab, version):
    return lab.api.get(f"/workflow-versions/{version['id']}").json()


def refusal(reply, status=409):
    assert reply.status_code == status, reply.text
    return reply.json()["error"]


# --- Everything together ------------------------------------------------------


@pytest.mark.parametrize("name", READY)
def test_from_a_document_to_a_finished_run(lab, name) -> None:
    process = READY[name]
    path, _, version = approved(lab, process)
    assert version["approves"] == "workflow_design"
    assert (version["approval_refused"], version["runs_refused"]) == (None, None)
    reply = start(lab.api, version, process.task_input)
    assert reply.status_code == 202, reply.text
    assert (reply.json()["status"], reply.json()["created"]) == ("queued", True)
    lab.run(process=process)
    run = lab.api.get(f"/runs/{reply.json()['run_id']}").json()
    assert (run["status"], run["failure"]) == ("succeeded", None)
    listed = lab.api.get(f"/workflow-versions/{version['id']}/runs").json()
    assert [r["status"] for r in listed["runs"]] == ["succeeded"]
    (item,) = lab.api.get(f"{path}/workflow-versions").json()["versions"]
    assert item["approved_at"] == version["approved_at"]


# --- Asking for a design ------------------------------------------------------


def test_design_needs_the_confirmed_current_brief(lab) -> None:
    path, brief = confirmed(lab)
    wrong = ask_design(lab.api, path, brief, expected_sha256="0" * 64)
    assert refusal(wrong) == "stale_revision"
    decision = {"text": "Also this.", "adds": [
        {"statement": "Be kind.", "applicability": "Always."}
    ]}  # fmt: skip
    newer = lab.api.post(
        f"/briefs/{brief['id']}/decisions",
        json={"expected_sha256": brief["sha256"], "decisions": [decision]},
    ).json()
    assert refusal(ask_design(lab.api, path, brief)) == "stale_brief"
    assert refusal(ask_design(lab.api, path, newer)) == "brief_not_confirmed"


def test_design_is_refused_after_the_documents_changed(lab) -> None:
    path, brief = confirmed(lab)
    lab.api.post(f"{path}/documents/text", json={"text": "More."})
    assert refusal(ask_design(lab.api, path, brief)) == "sources_changed"


@pytest.mark.parametrize("named", [[], ["Q2"], ["Q1", "Q2"], ["Q1", "Q1"]])
def test_open_questions_must_be_named_exactly(lab, named) -> None:
    path, brief = confirmed(lab)
    reply = ask_design(lab.api, path, brief, acknowledged_question_ids=named)
    assert reply.status_code == 409
    assert reply.json() == {
        "error": "questions_not_acknowledged",
        "open_question_ids": ["Q1"],
    }


def test_a_late_copy_of_a_design_request_is_not_paid_for(lab) -> None:
    path, brief = confirmed(lab)
    before = last_task(lab.api, path)
    task, _ = design(
        lab.api, path, brief, lab.run, READY_LIBRARY.proposal, review()
    )
    late = ask_design(lab.api, path, brief, last_task_id=before)
    assert late.json() == {"error": "stale_task", "last_task_id": task["id"]}


@pytest.mark.parametrize("extra", ["model_pin", "budget", "caps", "catalog"])
def test_request_cannot_choose_the_terms(lab, extra) -> None:
    path, brief = confirmed(lab)
    assert ask_design(lab.api, path, brief, **{extra: 1}).status_code == 422


def test_acknowledgement_is_kept_but_settles_nothing(lab) -> None:
    """The Reviewer may still find that the open question matters."""
    path, brief = confirmed(lab)
    seen = []

    def objecting(request):
        seen.append(request.data)
        missing = finding("decision_undefined", output_fields=["outcome"])
        return review(missing)(request)

    task, version = design(
        lab.api, path, brief, lab.run, READY_LIBRARY.proposal, objecting
    )
    assert task["acknowledged_question_ids"] == ["Q1"]
    assert version["acknowledged_question_ids"] == ["Q1"]
    assert version["readiness"] == "blocked"
    assert version["stopped"] == "owner_needed"
    reply = approve(lab.api, version)
    assert reply.json() == {
        "error": "not_ready_for_approval",
        "readiness": "blocked",
        "blockers": ["F1"],
    }
    # It saw the open question, and nothing about the acknowledgement.
    question = brief["brief"]["questions"][0]["question"]
    assert question in seen[0]["open_questions"]
    assert "acknowledg" not in json.dumps(seen[0]).casefold()
    # The brief itself still says that the question is open.
    assert "question_left_open" in {n["code"] for n in version["notes"]}


# --- What a worker does with a design -----------------------------------------


def events(lab, task):
    return lab.api.get(f"/design-tasks/{task['id']}/events").json()["events"]


def test_every_call_is_recorded_with_its_stage(lab) -> None:
    path, brief = confirmed(lab, TRAVEL)
    task, version = design(
        *(lab.api, path, brief, lab.run),
        *(altered_proposal(), BAD, review(ALTERED_FINDING)),
        *(TRAVEL.proposal, review(previous=[FIXED])),
    )
    started = [e for e in events(lab, task) if e["type"] == "call_started"]
    assert [
        (e["call"], e["details"]["stage"], e["details"]["reason"])
        for e in started
    ] == [
        (1, "architect", "first"),
        (2, "reviewer", "first"),
        (3, "reviewer", "correction"),
        (4, "architect", "first"),
        (5, "reviewer", "first"),
    ]
    # Two independent counts agree: the call records and the design's own.
    key = next(k for k in lab.designs.tasks if str(k) == task["id"])
    recorded = usage_of(lab.designs.events(key))
    counted = next(iter(lab.designs.kept.values())).design.usage
    assert recorded.model_calls == counted.model_calls == 5
    assert recorded.total_tokens == counted.total_tokens
    assert task["usage"]["input_tokens"] == counted.input_tokens
    assert version["readiness"] == "ready_for_owner_review"
    assert len(version["claimed_resolutions"]) == 1


def test_design_without_a_review_cannot_be_approved(lab) -> None:
    path, brief = confirmed(lab)
    lost = ModelError(SECRET, kind="Lost", may_be_billed=True)
    task, version = design(
        lab.api, path, brief, lab.run, READY_LIBRARY.proposal, lost
    )
    assert (task["status"], version["readiness"]) == ("succeeded", "unreviewed")
    assert version["stopped"] == "model_error"
    assert task["usage"]["unmeasured_calls"] == 1
    assert version["approval_refused"] == "not_ready_for_approval"
    assert approve(lab.api, version).json()["readiness"] == "unreviewed"
    assert refusal(start(lab.api, version, LIBRARY.task_input)) == (
        "version_not_approved"
    )


def test_design_with_an_unsupported_need_is_blocked(lab) -> None:
    path, brief = confirmed(lab, LIBRARY)
    _, version = design(
        lab.api, path, brief, lab.run, LIBRARY.proposal, review()
    )
    assert version["readiness"] == "blocked"
    assert {b["ref"] for b in version["blockers"]} == {"N4"}
    assert refusal(approve(lab.api, version)) == "not_ready_for_approval"


def test_no_valid_design_fails_the_task_and_makes_no_version(lab) -> None:
    path, brief = confirmed(lab)
    task, version = design(lab.api, path, brief, lab.run, BAD, BAD, BAD)
    assert (task["status"], version) == ("failed", None)
    assert task["failure_code"] == "no_revisions_left"
    assert task["usage"]["model_calls"] == 3
    assert lab.api.get(f"{path}/workflow-versions").json()["versions"] == []


@pytest.mark.parametrize("error", [StoreError("x"), KeyboardInterrupt()])
def test_after_a_crash_during_a_review_nothing_is_repeated(lab, error) -> None:
    path, brief = confirmed(lab)

    def crash(request):
        raise error

    task = ask_design(lab.api, path, brief).json()["task_id"]
    with pytest.raises(type(error)):
        lab.run(READY_LIBRARY.proposal, crash)
    assert lab.run(READY_LIBRARY.proposal, review()).requests == []
    view = lab.api.get(f"/design-tasks/{task}").json()
    assert (view["status"], view["version_id"]) == ("running", None)
    # One measured call, and the lost one at its estimate.
    assert view["usage"]["model_calls"] == 2
    assert view["usage"]["assumed_tokens"] == 1_000


def test_worker_with_other_tools_leaves_the_design_alone(lab) -> None:
    path, brief = confirmed(lab)
    task = ask_design(lab.api, path, brief).json()["task_id"]
    lab.server.catalog = with_new_tool()
    assert lab.run(READY_LIBRARY.proposal, review()).requests == []
    assert lab.api.get(f"/design-tasks/{task}").json()["status"] == "queued"


def test_exact_tools_and_limits_are_kept(lab) -> None:
    ready(lab)
    lab.server.catalog, lab.server.caps = with_new_tool(), lower(max_steps=9)
    (task,) = [t for t in lab.designs.tasks.values() if t.context]
    kept = task.context
    assert kept.tools == tuple(issue_catalog())
    assert kept.caps == PlatformCaps()
    assert (
        constraints_sha256(kept.catalog, kept.caps) == kept.constraints_sha256
    )


# --- Approval -----------------------------------------------------------------


def test_approval_names_the_exact_draft_and_every_need(lab) -> None:
    _, _, version = ready(lab)
    assert [g["need_id"] for g in version["needs_acceptance"]] == ["N3"]
    wrong = approve(lab.api, version, expected_draft_sha256="0" * 64)
    assert refusal(wrong) == "stale_draft"
    for named in ([], ["N1"], ["N3", "N1"], ["N3", "N3"]):
        reply = approve(lab.api, version, accepted_need_ids=named)
        assert reply.json() == {
            "error": "needs_not_accepted",
            "need_ids": ["N3"],
        }
    assert get(lab, version)["approved_at"] is None
    done = approve(lab.api, version).json()
    assert done["accepted_need_ids"] == ["N3"]
    assert approve(lab.api, version).json() == done  # changes nothing


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("tool added", "tools_or_limits_changed"),
        ("limit raised", "tools_or_limits_changed"),
        ("documents", "sources_changed"),
        ("brief", "stale_brief"),
        ("active task", "design_task_active"),
    ],
)
def test_approval_after_a_change_is_refused(lab, change, code) -> None:
    path, brief, version = ready(lab)
    match change:
        case "tool added":
            lab.server.catalog = with_new_tool()
        case "limit raised":
            lab.server.caps = lower(max_steps=21)
        case "documents":
            lab.api.post(f"{path}/documents/text", json={"text": "More."})
        case "brief":
            withdraw(lab, brief)
        case "active task":
            assert ask_design(lab.api, path, brief).status_code == 202
    assert refusal(approve(lab.api, version)) == code
    if change != "active task":
        assert get(lab, version)["approval_refused"] == code


def withdraw(lab, brief):
    decision = {"text": "Not ours either.", "withdraws": ["N3"]}
    body = {"expected_sha256": brief["sha256"], "decisions": [decision]}
    reply = lab.api.post(f"/briefs/{brief['id']}/decisions", json=body)
    assert reply.status_code == 201, reply.text


def test_changed_record_is_not_approved(lab) -> None:
    """As if the stored design had been altered behind our back."""
    _, _, version = ready(lab)
    key, kept = next(iter(lab.designs.kept.items()))
    last = kept.design.revisions[-1]
    forged = last.review.model_copy(update={"draft_sha256": "0" * 64})
    record = kept.design.model_copy(
        update={"revisions": (last.model_copy(update={"review": forged}),)}
    )
    lab.designs.kept[key] = replace(kept, design=record)
    assert refusal(approve(lab.api, version)) == "design_record_not_verified"


def test_approving_a_design_makes_no_tool_available(lab) -> None:
    """N3, a comment on the issue, was accepted as work for a person."""
    _, _, version = approved(lab)
    assert version["accepted_need_ids"] == ["N3"]
    offered = []

    class Watching(FakeModel):
        def complete(self, request):
            offered.extend(request.tools)
            return super().complete(request)

    run = start(lab.api, version, LIBRARY.task_input).json()["run_id"]
    lab.run(process=LIBRARY, model=Watching(LIBRARY.replies()))
    assert lab.runs.load(run).status == "succeeded"
    assert offered and {t.effect for t in offered} == {"read"}
    assert not any(t.requires_approval for t in offered)


# --- Starting a run -----------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda s: setattr(s, "catalog", with_new_tool()), None),
        (lambda s: setattr(s, "caps", lower(max_steps=21)), None),
        (
            lambda s: setattr(s, "catalog", changed_tool(description="New.")),
            {"code": "tool_changed", "ref": "github.get_issue"},
        ),
        (
            lambda s: setattr(s, "catalog", changed_tool(requires_approval=True)),
            {"code": "tool_changed", "ref": "github.get_issue"},
        ),
        (
            lambda s: setattr(s, "catalog", without("github.list_issue_comments")),
            {"code": "tool_changed", "ref": "github.list_issue_comments"},
        ),
        (
            lambda s: setattr(s, "caps", lower(max_steps=2)),
            {"code": "limit_lowered", "ref": "max_steps"},
        ),
    ],
    ids=[
        *("unrelated tool", "limit raised", "tool reworded"),
        *("tool needs approval", "tool removed", "limit lowered"),
    ],
)
def test_server_change_before_and_after_queueing(lab, change, problem) -> None:
    """The same rule when a run is asked for and when a worker begins it."""
    _, _, version = approved(lab)
    waiting = start(lab.api, version, LIBRARY.task_input).json()["run_id"]
    before = lab.runs.load(waiting)
    change(lab.server)
    now = start(lab.api, version, LIBRARY.task_input)
    lab.run(process=LIBRARY)
    state, view = lab.runs.load(waiting), lab.api.get(f"/runs/{waiting}").json()
    assert state.config == before.config  # the snapshot is never adjusted
    if problem is None:
        assert (now.status_code, state.status) == (202, "succeeded")
        return
    assert now.status_code == 409
    assert now.json() == {
        "error": "workflow_incompatible",
        "problems": [problem],
    }
    assert get(lab, version)["runs_refused"] == "workflow_incompatible"
    assert (state.status, state.usage.model_calls) == ("failed", 0)
    assert view["failure"]["code"] == problem["code"]
    if problem["code"] == "limit_lowered":
        assert view["failure"]["limit"] == problem["ref"]
    seen = lab.api.get(f"/runs/{waiting}/events").json()["events"]
    assert [e["type"] for e in seen] == ["run_queued", "run_failed"]
    if problem["code"] == "tool_changed":
        assert seen[-1]["details"]["tool_id"] == problem["ref"]


def test_resumed_run_is_checked_again(lab) -> None:
    _, _, version = approved(lab)
    key = start(lab.api, version, LIBRARY.task_input).json()["run_id"]
    state = lab.runs.load(key)
    lab.runs.save(transition(state, "interrupted"), [])
    lab.server.catalog = changed_tool(description="New.")
    lab.run(process=LIBRARY)
    assert lab.runs.load(key).failure.code == "tool_changed"


def test_documents_and_briefs_do_not_stop_a_queued_run(lab) -> None:
    path, brief, version = approved(lab)
    run = start(lab.api, version, LIBRARY.task_input).json()["run_id"]
    before = lab.runs.load(run)
    withdraw(lab, brief)
    assert refusal(start(lab.api, version, LIBRARY.task_input)) == "stale_brief"
    lab.api.post(f"{path}/documents/text", json={"text": "More."})
    lab.run(process=LIBRARY)
    after = lab.runs.load(run)
    assert (after.status, after.config) == ("succeeded", before.config)


def test_restored_documents_allow_new_runs_again(lab) -> None:
    path, _, version = approved(lab)
    added = lab.api.post(f"{path}/documents/text", json={"text": "More."})
    refused = start(lab.api, version, LIBRARY.task_input)
    assert refusal(refused) == "sources_changed"
    first = added.json()["sources"]["document_ids"][0]
    lab.api.put(
        f"{path}/sources",
        json={"document_ids": [first], "expected_revision": 2},
    )
    assert start(lab.api, version, LIBRARY.task_input).status_code == 202


def test_a_run_needs_an_approved_version(lab) -> None:
    _, _, version = ready(lab)
    reply = start(lab.api, version, LIBRARY.task_input)
    assert refusal(reply) == "version_not_approved"
    assert lab.versions.links == {}


# --- One request, one run -----------------------------------------------------


def test_repeated_request_returns_the_same_run(lab) -> None:
    _, _, version = approved(lab, TRAVEL)
    request, given = uuid4(), TRAVEL.task_input
    first = start(lab.api, version, given, request).json()
    # The same input: other order of keys, and 2100 for 2100.0.
    same = dict(reversed(given.items())) | {"cost_usd": 2_100}
    again = start(lab.api, version, same, request).json()
    assert again == first | {"created": False, "created_at": again["created_at"]}
    assert start(lab.api, version, given).json()["run_id"] != first["run_id"]
    assert len(lab.versions.links) == 2


@pytest.mark.parametrize(
    "change", ["documents", "brief", "tool", "newer version", "finished"]
)
def test_late_repeat_gets_its_run_whatever_happened(lab, change) -> None:
    path, brief, version = approved(lab)
    request, given = uuid4(), LIBRARY.task_input
    first = start(lab.api, version, given, request).json()["run_id"]
    match change:
        case "documents":
            lab.api.post(f"{path}/documents/text", json={"text": "More."})
        case "brief":
            withdraw(lab, brief)
        case "tool":
            lab.server.catalog = changed_tool(description="New.")
        case "newer version":
            newer = redesign(lab, path, brief, process=LIBRARY)
            assert approve(lab.api, newer).status_code == 200
        case "finished":
            lab.run(process=LIBRARY)
    if change != "finished":  # a new request would be refused
        assert start(lab.api, version, given).status_code == 409
    late = start(lab.api, version, given, request)
    assert late.status_code == 202
    assert (late.json()["run_id"], late.json()["created"]) == (first, False)
    assert len(lab.versions.links) == 1


def test_request_id_cannot_be_used_for_something_else(lab) -> None:
    path, brief, version = approved(lab)
    request, given = uuid4(), LIBRARY.task_input
    run = start(lab.api, version, given, request).json()["run_id"]
    newer = redesign(lab, path, brief, process=LIBRARY)
    approve(lab.api, newer)
    for reply in (
        start(lab.api, version, {"issue_number": 32}, request),
        start(lab.api, version, {"issue_number": SECRET}, request),
        start(lab.api, version, {}, request),
        start(lab.api, newer, given, request),
    ):
        assert reply.status_code == 409
        assert reply.json() == {"error": "request_id_reused", "run_id": run}


def test_refused_input_is_not_repeated(lab) -> None:
    _, _, version = approved(lab)
    for given, path, code in (
        ({"issue_number": SECRET}, "input.issue_number", "int_type"),
        ({**LIBRARY.task_input, SECRET: 1}, "input.?", "extra_forbidden"),
        ({"issue_number": "\ud800"}, "input", "text_not_storable"),
    ):
        body = json.dumps({"request_id": str(uuid4()), "input": given})
        reply = lab.api.post(
            f"/workflow-versions/{version['id']}/runs",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        assert reply.status_code == 422
        assert reply.json()["problems"] == [{"path": path, "code": code}]
        assert SECRET not in reply.text
    assert lab.versions.links == {}


# --- Several versions ---------------------------------------------------------


def redesign(lab, path, brief, *replies, process=None):
    replies = replies or (READY_LIBRARY.proposal, review())
    _, version = design(
        *(lab.api, path, brief),
        lambda *r: lab.run(*r, process=process),
        *replies,
    )
    return version


@pytest.mark.parametrize("outcome", ["failed", "blocked", "ready", "active"])
def test_redesign_does_not_stop_the_approved_version(lab, outcome) -> None:
    path, brief, old = approved(lab)
    match outcome:
        case "failed":
            assert redesign(lab, path, brief, BAD, BAD, BAD) is None
        case "blocked":
            missing = finding("decision_undefined", output_fields=["outcome"])
            newer = redesign(
                lab, path, brief, READY_LIBRARY.proposal, review(missing)
            )
            assert newer["readiness"] == "blocked"
        case "ready":
            assert redesign(lab, path, brief)["number"] == 2
        case "active":
            assert ask_design(lab.api, path, brief).status_code == 202
    assert get(lab, old)["runs_refused"] is None
    assert start(lab.api, old, LIBRARY.task_input).status_code == 202


def test_approving_a_newer_version_replaces_the_older_one(lab) -> None:
    path, brief, old = approved(lab)
    given = LIBRARY.task_input
    done = start(lab.api, old, given).json()["run_id"]
    lab.run(process=LIBRARY)
    finished = lab.api.get(f"/runs/{done}").json()
    newer = redesign(lab, path, brief)
    waiting = start(lab.api, old, given).json()["run_id"]
    assert approve(lab.api, newer).status_code == 200

    refused = start(lab.api, old, given)
    assert refused.json() == {
        "error": "version_superseded",
        "active_version_id": newer["id"],
    }
    assert refusal(approve(lab.api, old)) == "stale_version"
    assert start(lab.api, newer, given).status_code == 202
    # What was queued goes on, and everything stays readable.
    lab.run(process=LIBRARY)
    assert lab.api.get(f"/runs/{waiting}").json()["status"] == "succeeded"
    assert lab.api.get(f"/runs/{done}").json() == finished
    listed = lab.api.get(f"/workflow-versions/{old['id']}/runs").json()["runs"]
    assert [r["run_id"] for r in listed] == [done, waiting]
    assert get(lab, old)["approved_at"] == old["approved_at"]


def test_older_ready_version_cannot_be_approved(lab) -> None:
    path, brief, old = ready(lab)
    newer = redesign(lab, path, brief)
    reply = approve(lab.api, old)
    assert reply.json() == {
        "error": "stale_version",
        "latest_version_id": newer["id"],
    }


def test_another_extraction_ends_the_approved_version(lab) -> None:
    path, _, old = approved(lab)
    last = last_task(lab.api, path)
    ask(lab.api, path, last, discard_decisions=True)
    # Until it succeeds, nothing has changed.
    assert start(lab.api, old, LIBRARY.task_input).status_code == 202
    lab.run(LIBRARY.draft, process=LIBRARY)
    refused = start(lab.api, old, LIBRARY.task_input)
    assert refusal(refused) == "stale_brief"


# --- Unknown things, and what is shown ----------------------------------------


def test_unknown_things(lab) -> None:
    approval = {"expected_draft_sha256": "0" * 64, "accepted_need_ids": []}
    asked = {
        "expected_sha256": "0" * 64,
        "last_task_id": str(uuid4()),
        "acknowledged_question_ids": [],
    }
    run = {"request_id": str(uuid4()), "input": {}}
    for key in ("x", str(uuid4())):
        version = f"/workflow-versions/{key}"
        for reply in (
            lab.api.post(f"/briefs/{key}/designs", json=asked),
            lab.api.get(f"/projects/{key}/workflow-versions"),
            lab.api.get(version),
            lab.api.post(f"{version}/approve", json=approval),
            lab.api.post(f"{version}/runs", json=run),
            lab.api.get(f"{version}/runs"),
        ):
            assert refusal(reply, 404) == "not_found"


def test_design_pin_comes_from_the_design_settings(lab, monkeypatch) -> None:
    monkeypatch.setenv("PRAXIS_DESIGN_EFFORT", "low")
    path, brief = confirmed(lab)
    ask_design(lab.api, path, brief)
    pin = list(lab.designs.tasks.values())[-1].model_pin
    assert isinstance(pin, ModelPin)
    assert (pin.effort, pin.max_output_tokens) == ("low", 16_000)
