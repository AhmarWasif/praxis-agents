"""Briefs through the API and the real worker loop, with stores in memory."""

import logging
from contextlib import contextmanager
from types import SimpleNamespace
from typing import get_args
from uuid import uuid4

import pytest

from praxis import worker
from praxis.api.briefs import TASK_EVENT_FIELDS, design_store_opener
from praxis.api.projects import project_store_opener
from praxis.design.fake_model import FakeDesigner
from praxis.design.steps import extract_brief
from praxis.design.tasks import TaskEventType
from praxis.main import create_app
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelError
from praxis.runtime.store import ClaimLost, StoreError
from praxis.settings import design_options, design_settings
from praxis.worker import StopRequest, work
from tests.design.memory import MemoryDesigns, ask, project_with, walk
from tests.design.processes import LIBRARY, PROCESSES, TRAVEL
from tests.design.test_calls import BAD
from tests.test_projects_api import TOKEN, MemoryStore, client
from tests.tools.scripts import sandbox

SECRET = "hunter2-planted"
MODEL_NAMES = ("ANTHROPIC_API_KEY", "PRAXIS_GITHUB_TOKEN")


@pytest.fixture
def lab(monkeypatch):
    """The API and a worker on the same memory. No credentials are set."""
    for name in (
        *MODEL_NAMES,
        *("PRAXIS_DESIGN_MODEL", "PRAXIS_DESIGN_EFFORT"),
        "PRAXIS_DESIGN_MAX_OUTPUT_TOKENS",
        "PRAXIS_DESIGN_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    projects = MemoryStore()
    designs = MemoryDesigns(projects)
    app = create_app()

    def opener(store):
        @contextmanager
        def opened():
            yield store

        return lambda: opened

    app.dependency_overrides[project_store_opener] = opener(projects)
    app.dependency_overrides[design_store_opener] = opener(designs)

    monkeypatch.setattr(worker, "claim_next", lambda *_: None)
    monkeypatch.setattr(worker, "expire_due", lambda conn: [])
    monkeypatch.setattr(worker, "claim_design", designs.claim)
    monkeypatch.setattr(worker, "ClaimedTask", designs.claimed)

    def run(*replies):
        """Let a worker do everything that waits. Returns its fake model."""
        stop, model = StopRequest(), FakeDesigner(*replies)
        model.pin = next(iter(designs.tasks.values())).model_pin

        def idle(_):
            stop.requested = True

        monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=idle))
        work(None, FakeModel({}), sandbox(), stop, model)
        return model

    level = worker.log.level
    worker.log.setLevel(logging.INFO)
    yield SimpleNamespace(api=client(app), designs=designs, run=run)
    worker.log.setLevel(level)


# --- The normal path -----------------------------------------------------------


@pytest.mark.parametrize("name", PROCESSES)
def test_from_a_document_to_a_confirmed_brief(lab, name) -> None:
    process = PROCESSES[name]
    path, brief = walk(lab.api, process, lambda: lab.run(process.draft))
    listed = lab.api.get(f"{path}/briefs").json()
    assert listed["last_task"]["status"] == "succeeded"
    assert listed["briefs"][-1]["sha256"] == brief["sha256"]
    assert listed["briefs"][-1]["confirmed_at"] == brief["confirmed_at"]
    # Again: the same record, not a second one.
    again = lab.api.post(
        f"/briefs/{brief['id']}/confirm",
        json={"expected_sha256": brief["sha256"]},
    )
    assert again.json() == brief


def test_queueing_needs_no_credentials_and_pins_the_server_settings(
    lab, monkeypatch
) -> None:
    monkeypatch.setenv("PRAXIS_DESIGN_EFFORT", "low")
    path = project_with(lab.api, LIBRARY)
    assert ask(lab.api, path).status_code == 202
    (task,) = lab.designs.tasks.values()
    pin = task.model_pin
    assert (pin.model, pin.effort) == ("claude-sonnet-5-6", "low")
    assert (pin.max_output_tokens, pin.timeout_seconds) == (16_000, 300)
    # A worker reads the same variables, so its settings match.
    key = {"ANTHROPIC_API_KEY": "sk-planted", "PRAXIS_DESIGN_EFFORT": "low"}
    options = design_settings(key).model_dump(exclude={"api_key"})
    assert options == design_options(key).model_dump()


@pytest.mark.parametrize("extra", ["model_pin", "budget", "model"])
def test_a_request_cannot_choose_the_model_or_budget(lab, extra) -> None:
    path = project_with(lab.api, LIBRARY)
    assert ask(lab.api, path, **{extra: "x"}).status_code == 422
    assert lab.designs.tasks == {}


# --- One task at a time, and no second bill ------------------------------------------


def test_nothing_changes_while_a_task_is_active(lab) -> None:
    path, brief = walk(lab.api, LIBRARY, lambda: lab.run(LIBRARY.draft))
    last = lab.api.get(f"{path}/briefs").json()["last_task"]["id"]
    active = ask(lab.api, path, last).json()["task_id"]
    refused = {"error": "design_task_active", "task_id": active}
    seen = {"expected_sha256": brief["sha256"]}
    decision = {"text": "Not ours.", "withdraws": ["N4"]}
    for reply in (
        ask(lab.api, path, last),
        ask(lab.api, path, active),
        lab.api.post(f"/briefs/{brief['id']}/confirm", json=seen),
        lab.api.post(
            f"/briefs/{brief['id']}/decisions",
            json={**seen, "decisions": [decision]},
        ),
    ):
        assert (reply.status_code, reply.json()) == (409, refused)


@pytest.mark.parametrize(
    "replies",
    [[LIBRARY.draft], [ModelError(kind="Denied")]],
    ids=["succeeded", "failed"],
)
def test_the_same_request_after_the_task_has_ended(lab, replies) -> None:
    """It must not be paid for twice, however late the copy arrives."""
    path = project_with(lab.api, LIBRARY)
    first = ask(lab.api, path).json()["task_id"]
    lab.run(*replies)
    late = ask(lab.api, path)
    assert late.status_code == 409
    assert late.json() == {"error": "stale_task", "last_task_id": first}
    assert len(lab.designs.tasks) == 1
    # Naming the task that was seen is a new, deliberate request.
    second = ask(lab.api, path, first).json()["task_id"]
    lab.run(LIBRARY.draft)
    assert ask(lab.api, path, first).json()["last_task_id"] == second
    assert len(lab.designs.tasks) == 2


def test_extracting_again_needs_permission_to_discard_decisions(lab) -> None:
    path, old = walk(lab.api, TRAVEL, lambda: lab.run(TRAVEL.draft))
    last = lab.api.get(f"{path}/briefs").json()["last_task"]["id"]
    refused = ask(lab.api, path, last)
    assert refused.status_code == 409
    assert refused.json()["error"] == "decisions_would_be_discarded"
    assert ask(lab.api, path, last, discard_decisions=True).status_code == 202
    lab.run(TRAVEL.draft)
    now = lab.api.get(f"/briefs/{old['id']}").json()
    # Still readable, with its confirmation, which counts no more.
    assert (now["state"], now["confirmation_valid"]) == ("superseded", False)
    assert now["confirmed_at"] == old["confirmed_at"]
    listed = lab.api.get(f"{path}/briefs").json()["briefs"]
    assert [(b["number"], b["revision"]) for b in listed] == [
        *((1, 1), (2, 2), (3, 1)),
    ]


def test_extraction_needs_the_current_sources(lab) -> None:
    path = project_with(lab.api, LIBRARY)
    late = ask(lab.api, path, sources=2)
    assert late.json() == {"error": "stale_sources", "current_revision": 1}
    empty = {"name": "a", "objective": "b"}
    other = lab.api.post("/projects", json=empty).json()["id"]
    assert ask(lab.api, f"/projects/{other}").status_code == 409


# --- Stale briefs ----------------------------------------------------------------


def confirm(lab, brief, sha256=None):
    return lab.api.post(
        f"/briefs/{brief['id']}/confirm",
        json={"expected_sha256": sha256 or brief["sha256"]},
    )


def extracted(lab):
    path = project_with(lab.api, LIBRARY)
    task = ask(lab.api, path).json()["task_id"]
    lab.run(LIBRARY.draft)
    key = lab.api.get(f"/design-tasks/{task}").json()["brief_id"]
    return path, lab.api.get(f"/briefs/{key}").json()


def test_only_the_latest_exact_revision_can_be_confirmed(lab) -> None:
    _, first = extracted(lab)
    wrong = confirm(lab, first, "0" * 64)
    assert (wrong.status_code, wrong.json()["error"]) == (409, "stale_revision")
    decision = {"text": "Not ours.", "withdraws": ["N4"]}
    body = {"expected_sha256": first["sha256"], "decisions": [decision]}
    second = lab.api.post(f"/briefs/{first['id']}/decisions", json=body).json()
    for reply in (
        confirm(lab, first),
        lab.api.post(f"/briefs/{first['id']}/decisions", json=body),
    ):
        assert reply.status_code == 409
        assert reply.json() == {
            "error": "stale_brief",
            "latest_brief_id": second["id"],
        }
    assert confirm(lab, second).status_code == 200


def test_confirmation_while_documents_change_and_return(lab) -> None:
    path, brief = extracted(lab)
    confirmed = confirm(lab, brief).json()
    added = lab.api.post(f"{path}/documents/text", json={"text": "More."}).json()

    changed = lab.api.get(f"/briefs/{brief['id']}").json()
    assert changed["state"] == "sources_changed"
    assert changed["confirmation_valid"] is False
    assert changed["confirmed_at"] == confirmed["confirmed_at"]
    assert confirm(lab, brief).json()["error"] == "sources_changed"

    first, extra = added["sources"]["document_ids"]

    def choose(ids, revision):
        body = {"document_ids": ids, "expected_revision": revision}
        assert lab.api.put(f"{path}/sources", json=body).status_code == 200
        return lab.api.get(f"/briefs/{brief['id']}").json()

    assert choose([extra, first], 2)["confirmation_valid"] is False
    # Exactly the same documents again: the first confirmation counts again.
    assert choose([first], 3) == confirmed


def test_notes_are_about_the_briefs_own_documents(lab) -> None:
    path, brief = extracted(lab)
    lab.api.post(f"{path}/documents/text", json={"text": "More."})
    now = lab.api.get(f"/briefs/{brief['id']}").json()
    assert now["notes"] == brief["notes"]


# --- Refusals --------------------------------------------------------------------


def test_unknown_things(lab) -> None:
    seen = {"expected_sha256": "0" * 64}
    decisions = {**seen, "decisions": [{"text": "a"}]}
    for key in ("x", str(uuid4())):
        for reply in (
            ask(lab.api, f"/projects/{key}"),
            lab.api.get(f"/projects/{key}/briefs"),
            lab.api.get(f"/briefs/{key}"),
            lab.api.post(f"/briefs/{key}/confirm", json=seen),
            lab.api.post(f"/briefs/{key}/decisions", json=decisions),
            lab.api.get(f"/design-tasks/{key}"),
        ):
            assert (reply.status_code, reply.json()["error"]) == (404, "not_found")


@pytest.mark.parametrize(
    ("decision", "code"),
    [
        ({"text": SECRET}, "no_change"),
        ({"text": "x", "withdraws": [SECRET]}, "unknown_id"),
        ({"text": SECRET, "question_id": "Q99"}, "unknown_question"),
        ({"text": "x", SECRET: 1}, "extra_forbidden"),
        ({"text": "x", "question_id": SECRET}, "string_pattern_mismatch"),
    ],
)
def test_refused_decision_is_not_saved_or_quoted(lab, decision, code) -> None:
    _, brief = extracted(lab)
    reply = lab.api.post(
        f"/briefs/{brief['id']}/decisions",
        json={"expected_sha256": brief["sha256"], "decisions": [decision]},
    )
    assert reply.status_code == 422
    assert reply.json()["problems"][0]["code"] == code
    assert SECRET not in reply.text
    assert len(lab.designs.stored) == 1


def test_broken_unicode_is_refused(lab) -> None:
    _, brief = extracted(lab)
    reply = lab.api.post(
        f"/briefs/{brief['id']}/decisions",
        content='{"expected_sha256": "%s", "decisions": [{"text": "\\ud800"}]}'
        % brief["sha256"],
        headers={"Content-Type": "application/json"},
    )
    assert reply.status_code == 422
    assert len(lab.designs.stored) == 1


# --- What a worker does when things go wrong -----------------------------------------


def queued(lab):
    return ask(lab.api, project_with(lab.api, LIBRARY)).json()["task_id"]


def test_failed_task_shows_codes_and_usage_only(lab, caplog) -> None:
    task = queued(lab)
    lab.run(BAD, ModelError(SECRET, kind="Lost", may_be_billed=True))
    view = lab.api.get(f"/design-tasks/{task}").json()
    assert (view["status"], view["failure_code"]) == ("failed", "model_error")
    assert view["brief_id"] is None
    usage = view["usage"]
    assert (usage["model_calls"], usage["unmeasured_calls"]) == (2, 1)
    assert usage["cost_is_complete"] is False
    events = lab.api.get(f"/design-tasks/{task}/events?after=2")
    assert [e["type"] for e in events.json()["events"]] == [
        *("call_started", "call_ended") * 2,
        "failed",
    ]
    for text in (events.text, caplog.text, str(view)):
        assert SECRET not in text and "licence" not in text.casefold()


def test_a_bug_ends_the_task_and_the_worker_goes_on(lab, caplog) -> None:
    first, second = queued(lab), queued(lab)
    lab.run(RuntimeError(SECRET), LIBRARY.draft)
    views = [lab.api.get(f"/design-tasks/{t}").json() for t in (first, second)]
    assert [v["status"] for v in views] == ["failed", "succeeded"]
    assert views[0]["failure_code"] == "internal_error"
    # What became of that call is unknown, so it counts at its estimate.
    assert views[0]["usage"]["assumed_tokens"] == 1_000
    assert SECRET not in caplog.text


def test_a_lost_claim_makes_no_further_call(lab, caplog) -> None:
    task = queued(lab)

    def taken(request):
        lab.designs.tokens.clear()
        return BAD

    model = lab.run(taken, LIBRARY.draft)
    assert len(model.requests) == 1
    assert lab.designs.stored == {}
    assert "was taken from this worker" in caplog.text
    types = [e.type for e in lab.designs.events(lab_key(lab, task))]
    assert types == ["queued", "started", "call_started"]


def lab_key(lab, task):
    return next(key for key in lab.designs.tasks if str(key) == task)


@pytest.mark.parametrize("error", [StoreError("x"), KeyboardInterrupt()])
def test_after_a_crash_nothing_is_tried_again(lab, error) -> None:
    """A new worker leaves the unfinished task alone."""
    task = queued(lab)

    def crash(request):
        raise error

    with pytest.raises(type(error)):
        lab.run(crash)
    assert lab.run(LIBRARY.draft).requests == []
    assert lab.api.get(f"/design-tasks/{task}").json()["status"] == "running"


def test_healthy_worker_retries_within_the_budget(lab, monkeypatch) -> None:
    busy = ModelError(kind="Busy", retryable=True)
    task = queued(lab)
    monkeypatch.setattr(
        worker,
        "extract_brief",
        lambda *a, **k: extract_brief(*a, **k, sleep=lambda _: None),
    )
    lab.run(busy, BAD, LIBRARY.draft)
    view = lab.api.get(f"/design-tasks/{task}").json()
    assert (view["status"], view["usage"]["model_calls"]) == ("succeeded", 3)


def test_every_event_has_an_entry() -> None:
    assert set(TASK_EVENT_FIELDS) == set(get_args(TaskEventType))
