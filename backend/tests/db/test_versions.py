"""Workflow versions, approval and approved runs on the real database, in a
throwaway schema. Free.

Every test uses its own model settings, so it only claims its own work.
"""

import os
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from praxis import worker
from praxis.api import briefs as briefs_api
from praxis.api import projects as projects_api
from praxis.api import routes as routes_api
from praxis.api import workflows as workflows_api
from praxis.api.briefs import DesignTerms, design_terms
from praxis.api.terms import RunTerms, run_terms
from praxis.db import store as store_module
from praxis.db import versions as versions_module
from praxis.db.connection import connect
from praxis.db.design_queue import ClaimedTask, claim_design, interrupt_design
from praxis.db.designs import PostgresDesignStore
from praxis.db.migrate import migrate, read_migrations
from praxis.db.projects import PostgresProjectStore
from praxis.db.queue import claim_next, interrupt, resume
from praxis.db.store import PostgresRunStore
from praxis.db.versions import PostgresVersionStore, pinned_tools
from praxis.design.brief import OwnerDecision
from praxis.design.calls import DesignBudget
from praxis.design.compile import constraints_sha256
from praxis.design.fake_model import FakeDesigner
from praxis.design.readiness import RefinementBudget
from praxis.design.refine import design_workflow
from praxis.design.tasks import DesignTaskActive, SourcesChanged, StaleBrief
from praxis.design.versions import (
    NotApproved,
    NotReady,
    RequestIdReused,
    StaleVersion,
    VersionSuperseded,
)
from praxis.intake.extract import extract_pasted
from praxis.main import create_app
from praxis.runtime.engine import queue_run
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelError
from praxis.runtime.state import ModelPin, ToolScope
from praxis.runtime.store import ClaimLost, StoreError
from praxis.tools.actions import action_catalog
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.issues import issue_catalog
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps
from praxis.worker import StopRequest, work
from tests.db.crash_lab import (
    confirm_lab_brief,
    queue_lab_design,
    queue_lab_run,
    queue_lab_workflow,
)
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.db.test_projects import assert_waiting, in_thread
from tests.design.memory import approve as approve_by_api
from tests.design.memory import design as design_by_api
from tests.design.memory import start as start_by_api
from tests.design.memory import walk
from tests.design.processes import LIBRARY, TRAVEL
from tests.design.reviews import (
    OUT_OF_SCOPE,
    finding,
    review,
    smaller_proposal,
)
from tests.tools.scripts import sandbox

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

TOKEN = "t" * 40
RULES = {"catalog": issue_catalog(), "caps": PlatformCaps()}
GIVEN = LIBRARY.task_input
MISSING = finding("decision_undefined", output_fields=["outcome"])


@pytest.fixture
def pin():
    return ModelPin(provider="fake", model=f"versions-{uuid4()}")


@pytest.fixture
def store(conn):
    return PostgresVersionStore(conn)


@pytest.fixture
def brief(conn, pin):
    task = queue_lab_design(conn, pin)
    return confirm_lab_brief(conn, task)


def last_task(conn, brief):
    return PostgresDesignStore(conn).last_task(brief.project_id).id


def ask(conn, brief, pin, **changes):
    return queue_lab_workflow(
        conn, brief, last_task(conn, brief), pin, **changes
    )


def make(conn, brief, pin, *reviews):
    """Design a workflow with scripted models. Returns its version."""
    task = ask(conn, brief, pin)
    offers = task.context.constraints_sha256
    mine = ClaimedTask(conn, claim_design(conn, "test", pin, offers))
    details, _, sources = mine.load()
    design = design_workflow(
        FakeDesigner(smaller_proposal()),
        FakeDesigner(*(reviews or [review()])),
        mine.confirmed_brief(details, sources),
        sources=sources,
        catalog=details.context.catalog,
        caps=details.context.caps,
        budget=details.budget,
        sleep=lambda _: None,
    )
    mine.succeed_with_version(design)
    key = PostgresDesignStore(conn).task(task.id)[1]
    return PostgresVersionStore(conn).version(key).version


def approve(store, version, needs=("N3",), **changes):
    store.approve(
        version.id,
        expected_draft_sha256=version.draft.sha256,
        accepted_need_ids=needs,
        **RULES | changes,
    )


def start(store, version, pin, request_id=None, given=GIVEN, **changes):
    return store.start_run(
        version.id,
        request_id=request_id or uuid4(),
        task_input=given,
        pin=pin,
        scope=sandbox().scope,
        **RULES | changes,
    )


@pytest.fixture
def version(conn, brief, pin):
    return make(conn, brief, pin)


@pytest.fixture
def approved(store, version):
    approve(store, version)
    return store.version(version.id).version


def refuses(conn, statement, *values, error=psycopg.errors.RaiseException):
    with pytest.raises(error):
        conn.execute(statement, values)


def same_workflow(conn, version, pin):
    """A run of the same workflow, started without the version."""
    return queue_run(
        PostgresRunStore(conn),
        version.draft.config.model_dump(mode="json"),
        GIVEN,
        **RULES,
        model_pin=pin,
        tool_scope=ToolScope(mode="sandbox", resource="x"),
    ).run_id


def count(conn, table):
    return conn.execute(f"select count(*) from {table}").fetchone()[0]


def add_text(conn, brief, text="More."):
    PostgresProjectStore(conn).add_document(
        brief.project_id, extract_pasted(text), text.encode()
    )


# --- Migration ----------------------------------------------------------------


def test_upgrade_keeps_the_brief_and_allows_a_design(database, pin) -> None:
    """Like our development project: a brief exists before the upgrade."""
    settings = database.model_copy(update={"schema_name": new_schema_name()})
    files = read_migrations()[:4]
    with connect(settings) as conn:
        create_test_schema(conn, settings.schema_name)
        try:
            migrate(conn, settings.schema_name, files[:3])
            # Written as 4.4a-2 wrote it: the new code expects new columns.
            projects = PostgresProjectStore(conn)
            project = projects.create("Demo", LIBRARY.objective).id
            conn.execute(
                "insert into source_sets (project_id, revision, fingerprint) "
                "values (%s, 1, repeat('f', 64))",
                (project,),
            )
            conn.execute(
                "insert into design_tasks (project_id, source_set_id, number, "
                "kind, model_pin, budget) select project_id, id, 1, "
                "'extract_brief', %s, %s from source_sets",
                (pin.model_dump_json(), DesignBudget().model_dump_json()),
            )
            before = conn.execute(
                "select id, status, model_pin::text from design_tasks"
            ).fetchall()
            run_id = queue_lab_run(conn)

            done = migrate(conn, settings.schema_name, files)
            assert done == ["0004_workflow_versions.sql"]
            after = conn.execute(
                "select id, status, model_pin::text from design_tasks"
            ).fetchall()
            assert after == before
            # Today's code also needs the later migrations.
            migrate(conn, settings.schema_name)
            old, result = PostgresDesignStore(conn).task(before[0][0])
            assert (old.kind, old.context, result) == (
                *("extract_brief", None, None),
            )
            assert PostgresRunStore(conn).load(run_id).status == "queued"
            assert pinned_tools(conn, run_id) is None
            brief = confirm_lab_brief(conn, queue_lab_design(conn, pin))
            made = make(conn, brief, pin)
            assert made.number == 1
        finally:
            drop_test_schema(conn, settings.schema_name)


# --- A design task and its context --------------------------------------------


def test_context_is_stored_exactly(conn, brief, pin) -> None:
    task = ask(conn, brief, pin)
    kept = task.context
    assert (kept.brief_id, kept.brief_sha256) == (brief.id, brief.brief.sha256)
    assert kept.acknowledged_question_ids == ("Q1",)
    assert sorted(t.id for t in kept.tools) == sorted(
        t.id for t in issue_catalog()
    )
    for tool in issue_catalog():
        assert kept.catalog.get(tool.id) == tool
    assert (kept.caps, task.budget) == (PlatformCaps(), RefinementBudget())
    again = constraints_sha256(kept.catalog, kept.caps)
    assert again == kept.constraints_sha256
    for change in (
        "brief_id = null",
        "brief_sha256 = 'x'",
        "constraints = '[]'",
        "constraints_sha256 = 'x'",
        "acknowledged_question_ids = '{}'",
    ):
        refuses(
            conn,
            f"update design_tasks set status = 'running', {change} "
            "where id = %s",
            task.id,
        )


def test_database_refuses_an_unconfirmed_or_foreign_brief(
    conn, brief, pin
) -> None:
    text = "[]"
    insert = (
        "insert into design_tasks (project_id, source_set_id, number, kind, "
        "model_pin, budget, brief_id, brief_sha256, constraints, "
        "constraints_sha256, acknowledged_question_ids) values "
        "(%s, %s, 90, 'design_workflow', '{}', '{}', %s, %s, %s, "
        "encode(sha256(convert_to(%s, 'UTF8')), 'hex'), '{}')"
    )
    foreign_key = psycopg.errors.ForeignKeyViolation
    first = PostgresDesignStore(conn).briefs(brief.project_id)[0]
    assert first.confirmed_at is None
    other = queue_lab_design(conn, ModelPin(provider="fake", model="x"))
    for project, sources, key, sha256 in (
        (brief.project_id, brief.source_set_id, first.id, first.brief.sha256),
        (brief.project_id, brief.source_set_id, brief.id, "0" * 64),
    ):
        refuses(
            conn,
            insert,
            *(project, sources, key, sha256, text, text),
            error=foreign_key,
        )
    interrupt_design(conn, str(other.id))
    refuses(
        conn,
        insert,
        *(other.project_id, other.source_set_id, brief.id),
        *(brief.brief.sha256, text, text),
        error=foreign_key,
    )
    for tools, hashed in (("[]", "[ ]"), ("{}", "[]")):
        refuses(
            conn,
            insert,
            *(brief.project_id, brief.source_set_id, brief.id),
            *(brief.brief.sha256, tools, hashed),
            error=psycopg.errors.CheckViolation,
        )


def test_kind_and_context_belong_together(conn, brief) -> None:
    for kind in ("design_workflow", "something_else"):
        refuses(
            conn,
            "insert into design_tasks (project_id, source_set_id, number, "
            "kind, model_pin, budget) values (%s, %s, 91, %s, '{}', '{}')",
            *(brief.project_id, brief.source_set_id, kind),
            error=psycopg.errors.CheckViolation,
        )


def test_only_a_worker_with_the_same_tools_claims_a_design(
    conn, brief, pin
) -> None:
    task = ask(conn, brief, pin)
    assert claim_design(conn, "a", pin) is None
    assert claim_design(conn, "a", pin, "0" * 64) is None
    offers = constraints_sha256(**RULES)
    assert claim_design(conn, "a", pin, offers).task_id == task.id


def test_design_after_documents_were_changed_and_restored(
    conn, brief, pin
) -> None:
    projects = PostgresProjectStore(conn)
    first = projects.sources(brief.project_id).document_ids
    add_text(conn, brief)
    with pytest.raises(SourcesChanged):
        ask(conn, brief, pin)
    projects.set_sources(brief.project_id, first, expected_revision=2)
    task = ask(conn, brief, pin)
    assert task.source_set_id == brief.source_set_id
    assert projects.sources(brief.project_id).id != brief.source_set_id


# --- Versions and reviews -----------------------------------------------------


def test_revoked_worker_cannot_save_a_version(conn, brief, pin) -> None:
    task = ask(conn, brief, pin)
    offers = task.context.constraints_sha256
    mine = ClaimedTask(conn, claim_design(conn, "test", pin, offers))
    details, _, sources = mine.load()
    design = design_workflow(
        FakeDesigner(smaller_proposal()),
        FakeDesigner(review()),
        mine.confirmed_brief(details, sources),
        sources=sources,
        **RULES,
    )
    interrupt_design(conn, str(task.id), force=True)
    with pytest.raises(ClaimLost):
        mine.succeed_with_version(design)
    assert PostgresVersionStore(conn).versions(brief.project_id) == ()


def test_version_is_read_back_exactly(conn, store, version) -> None:
    context = store.version(version.id)
    assert context.readiness.status == "ready_for_owner_review"
    assert version.design.result.draft == version.draft
    (sha256,) = conn.execute(
        "select encode(sha256(convert_to(draft::text, 'UTF8')), 'hex') "
        "from workflow_versions where id = %s",
        (version.id,),
    ).fetchone()
    assert sha256 == version.draft.sha256


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("workflow_versions", "design"),
        ("workflow_reviews", "review"),
        ("workflow_approvals", "approved_at"),
        ("workflow_version_runs", "input_sha256"),
    ],
)
def test_records_cannot_be_changed(
    conn, store, approved, pin, table, column
) -> None:
    start(store, approved, pin)
    refuses(conn, f"update {table} set {column} = {column}")
    refuses(conn, f"delete from {table}")
    refuses(conn, f"truncate {table} cascade")
    (secured,) = conn.execute(
        "select relrowsecurity from pg_class where oid = %s::regclass",
        (table,),
    ).fetchone()
    assert secured


def test_database_refuses_altered_or_mixed_up_versions(
    conn, brief, version, pin
) -> None:
    task = ask(conn, brief, pin)
    interrupt_design(conn, str(task.id))
    insert = (
        "insert into workflow_versions (project_id, number, design_task_id, "
        "brief_sha256, constraints_sha256, draft_sha256, draft, "
        "design_sha256, design, config_sha256) select project_id, 90, "
        "{task}, {brief}, constraints_sha256, draft_sha256, {draft}, "
        "design_sha256, design, config_sha256 "
        "from workflow_versions where id = %s"
    )
    good = {"task": f"'{task.id}'", "brief": "brief_sha256", "draft": "draft"}
    for change, error in (
        ({"draft": "'{}'::json"}, psycopg.errors.CheckViolation),
        ({"brief": "'x'"}, psycopg.errors.ForeignKeyViolation),
        ({"task": "design_task_id"}, psycopg.errors.UniqueViolation),
    ):
        statement = insert.format(**good | change)
        refuses(conn, statement, version.id, error=error)


# --- Approval -----------------------------------------------------------------


def test_database_refuses_to_approve_an_unreviewed_draft(
    conn, store, brief, pin
) -> None:
    unreviewed = make(conn, brief, pin, ModelError(kind="Denied"))
    with pytest.raises(NotReady):
        approve(store, unreviewed)
    insert = "insert into workflow_approvals values (%s, %s, '{}')"
    refuses(
        conn,
        insert,
        *(unreviewed.id, unreviewed.draft.sha256),
        error=psycopg.errors.ForeignKeyViolation,
    )
    reviewed = make(conn, brief, pin)
    refuses(
        conn,
        insert,
        *(reviewed.id, "0" * 64),
        error=psycopg.errors.ForeignKeyViolation,
    )


def test_approval_is_recorded_once(conn, store, version) -> None:
    approve(store, version)
    first = store.version(version.id).version
    approve(store, version)
    assert store.version(version.id).version == first
    assert first.accepted_need_ids == ("N3",)


def race(conn, other, change, attempt):
    """``change`` holds the project first; ``attempt`` waits, then runs."""
    with conn.transaction():
        change()
        thread, results = in_thread(attempt)
        assert_waiting(thread)
    thread.join(timeout=30)
    return results


CHANGES = {
    "upload": lambda conn, brief, pin: add_text(conn, brief),
    "decision": lambda conn, brief, pin: PostgresDesignStore(conn).decide(
        brief.id,
        brief.brief.sha256,
        [OwnerDecision(text="Not ours.", withdraws=["N3"])],
    ),
    "design": lambda conn, brief, pin: ask(conn, brief, pin),
}


@pytest.mark.parametrize(
    ("what", "error"),
    [
        ("upload", SourcesChanged),
        ("decision", StaleBrief),
        ("design", DesignTaskActive),
    ],
)
def test_approval_that_races_with_a_change_is_refused(
    conn, other, store, brief, version, pin, what, error
) -> None:
    results = race(
        conn,
        other,
        lambda: CHANGES[what](conn, brief, pin),
        lambda: approve(PostgresVersionStore(other), version),
    )
    assert [type(r) for r in results] == [error]
    assert store.version(version.id).version.approved_at is None


# --- Starting runs ------------------------------------------------------------


@pytest.mark.parametrize(
    ("what", "error"), [("upload", SourcesChanged), ("decision", StaleBrief)]
)
def test_run_that_races_with_a_change_is_refused(
    conn, other, store, brief, approved, pin, what, error
) -> None:
    results = race(
        conn,
        other,
        lambda: CHANGES[what](conn, brief, pin),
        lambda: start(PostgresVersionStore(other), approved, pin),
    )
    assert [type(r) for r in results] == [error]
    assert store.runs(approved.id) == ()


def test_run_that_races_with_a_newer_approval_is_refused(
    conn, other, store, brief, approved, pin
) -> None:
    newer = make(conn, brief, pin)
    results = race(
        conn,
        other,
        lambda: approve(store, newer),
        lambda: start(PostgresVersionStore(other), approved, pin),
    )
    assert [type(r) for r in results] == [VersionSuperseded]


def test_same_request_twice_at_once_makes_one_run(
    conn, other, store, approved, pin
) -> None:
    request, first = uuid4(), []
    results = race(
        conn,
        other,
        lambda: first.append(start(store, approved, pin, request)),
        lambda: start(PostgresVersionStore(other), approved, pin, request),
    )
    ((run, created),), ((again, created_again),) = first, results
    assert (created, created_again) == (True, False)
    assert again == run
    assert store.runs(approved.id) == (run,)
    # Even if our own code were wrong, the database allows one.
    refuses(
        conn,
        "insert into workflow_version_runs (run_id, project_id, version_id, "
        "request_id, input_sha256) values (%s, %s, %s, %s, 'x')",
        *(same_workflow(conn, approved, pin), approved.project_id),
        *(approved.id, request),
        error=psycopg.errors.UniqueViolation,
    )


def test_request_id_reused_at_the_same_time(
    conn, other, store, approved, pin
) -> None:
    request = uuid4()
    results = race(
        conn,
        other,
        lambda: start(store, approved, pin, request),
        lambda: start(
            PostgresVersionStore(other), approved, pin, request,
            {"issue_number": 99},
        ),
    )  # fmt: skip
    assert [type(r) for r in results] == [RequestIdReused]
    assert len(store.runs(approved.id)) == 1


def test_late_repeat_after_everything_changed(
    conn, store, brief, approved, pin
) -> None:
    request = uuid4()
    run, _ = start(store, approved, pin, request)
    add_text(conn, brief)
    with pytest.raises(SourcesChanged):
        start(store, approved, pin)
    nothing = ToolCatalog()
    again, created = start(store, approved, pin, request, catalog=nothing)
    assert (again, created) == (run, False)


def test_request_ids_belong_to_one_project(conn, store, approved, pin) -> None:
    request = uuid4()
    first, _ = start(store, approved, pin, request)
    elsewhere = confirm_lab_brief(conn, queue_lab_design(conn, pin))
    version = make(conn, elsewhere, pin)
    approve(store, version)
    second, created = start(store, version, pin, request)
    assert created and second.run_id != first.run_id


@pytest.mark.parametrize("step", ["snapshot", "event", "job", "link"])
def test_run_is_created_completely_or_not_at_all(
    conn, store, approved, pin, monkeypatch, step
) -> None:
    """Fail right after each step of the one transaction."""
    tables = (
        *("workflow_snapshots", "runs", "run_events", "jobs"),
        "workflow_version_runs",
    )
    before = [count(conn, table) for table in tables]

    def broken(*_, **__):
        raise StoreError("planted")

    if step in ("snapshot", "event", "job"):
        name = {"snapshot": "_checkpoint", "event": "_append", "job": "enqueue"}
        monkeypatch.setattr(store_module, name[step], broken)
        with pytest.raises(StoreError, match="planted"):
            start(store, approved, pin)
    else:
        # The run and its job exist by then; only the link is refused.
        monkeypatch.setattr(versions_module, "input_sha256", lambda *_: None)
        with pytest.raises(StoreError, match="NotNullViolation"):
            start(store, approved, pin)
    monkeypatch.undo()
    assert [count(conn, table) for table in tables] == before
    assert start(store, approved, pin)[1] is True


def test_database_refuses_runs_of_other_workflows(
    conn, store, brief, version, pin
) -> None:
    insert = (
        "insert into workflow_version_runs (run_id, project_id, version_id, "
        "request_id, input_sha256) values (%s, %s, %s, %s, 'x')"
    )
    with pytest.raises(NotApproved):
        start(store, version, pin)
    # Not even a run of the same workflow, while nobody has approved it.
    same = same_workflow(conn, version, pin)
    values = (version.project_id, version.id, uuid4())
    refuses(
        conn, insert, same, *values, error=psycopg.errors.ForeignKeyViolation
    )
    approve(store, version)
    refuses(conn, insert, queue_lab_run(conn), *values)
    foreign = PostgresProjectStore(conn).create("a", "b").id
    refuses(conn, insert, same, foreign, version.id, uuid4())


# --- Versions that replace each other -----------------------------------------


def test_supersession(conn, store, brief, approved, pin) -> None:
    run, _ = start(store, approved, pin)
    blocked = make(conn, brief, pin, review(MISSING))
    assert start(store, approved, pin)[1]
    with pytest.raises(NotReady):
        approve(store, blocked)
    ready = make(conn, brief, pin)
    assert start(store, approved, pin)[1]
    approve(store, ready)
    with pytest.raises(VersionSuperseded):
        start(store, approved, pin)
    with pytest.raises(StaleVersion):
        approve(store, approved)
    assert start(store, ready, pin)[1]
    assert [v.number for v in store.versions(brief.project_id)] == [1, 2, 3]
    assert run in store.runs(approved.id)
    assert PostgresRunStore(conn).load(str(run.run_id)).status == "queued"


# --- The worker's own check ---------------------------------------------------


def run_worker(conn, pin, monkeypatch, catalog=None, caps=PlatformCaps()):
    """Do every run that waits for ``pin``, on a server with these tools."""
    model, library = FakeModel(LIBRARY.replies()), LIBRARY.tools()
    model.pin = pin
    tools = ToolDispatcher(
        catalog or issue_catalog(), library._handlers, library.scope
    )
    stop = StopRequest()

    def idle(_):
        stop.requested = True

    monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=idle))
    work(conn, model, tools, stop, None, caps)


def reworded():
    return ToolCatalog(
        tool.model_copy(update={"description": "New."})
        if tool.id == "github.get_issue"
        else tool
        for tool in issue_catalog()
    )


@pytest.mark.parametrize("resumed", [False, True])
def test_tool_changed_while_queued(
    conn, store, approved, pin, monkeypatch, resumed
) -> None:
    run_id = str(start(store, approved, pin)[0].run_id)
    if resumed:
        assert claim_next(conn, "w", sandbox().scope, pin).run_id == run_id
        interrupt(conn, run_id, force=True)
        resume(conn, run_id)
    runs = PostgresRunStore(conn)
    before = runs.record(run_id)
    run_worker(conn, pin, monkeypatch, reworded())
    after = runs.record(run_id)
    assert after.state.status == "failed"
    assert after.state.failure.code == "tool_changed"
    assert "github.get_issue" in after.state.failure.message
    assert after.state.usage.model_calls == 0
    # The run still has exactly the snapshot it was created with.
    assert after.snapshot_id == before.snapshot_id
    assert after.state.config == before.state.config
    assert runs.events(run_id)[-1].type == "run_failed"
    (job,) = conn.execute(
        "select status from jobs where run_id = %s order by id desc limit 1",
        (run_id,),
    ).fetchone()
    assert job == "done"


def test_limit_lowered_while_queued(
    conn, store, approved, pin, monkeypatch
) -> None:
    run_id = str(start(store, approved, pin)[0].run_id)
    run_worker(conn, pin, monkeypatch, caps=PlatformCaps(max_steps=2))
    failure = PostgresRunStore(conn).load(run_id).failure
    assert (failure.code, failure.limit) == ("limit_lowered", "max_steps")


def test_queued_run_survives_changed_documents_and_versions(
    conn, store, brief, approved, pin, monkeypatch
) -> None:
    run_id = str(start(store, approved, pin)[0].run_id)
    approve(store, make(conn, brief, pin))
    CHANGES["decision"](conn, brief, pin)
    add_text(conn, brief)
    run_worker(conn, pin, monkeypatch)
    state = PostgresRunStore(conn).load(run_id)
    assert (state.status, state.failure) == ("succeeded", None)
    assert state.config == approved.draft.config


# --- Everything together ------------------------------------------------------


@pytest.mark.parametrize(
    "process",
    [
        TRAVEL,
        replace(
            LIBRARY, decisions=(OUT_OF_SCOPE,), proposal=smaller_proposal()
        ),
    ],
    ids=["travel", "library"],
)
def test_from_a_document_to_a_finished_run(
    database, conn, pin, monkeypatch, process
) -> None:
    """The real API, database and worker loop, with scripted models."""
    for key in (
        "ANTHROPIC_API_KEY",
        "PRAXIS_GITHUB_TOKEN",
        "PRAXIS_TOOL_MODE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    for module in (projects_api, briefs_api, workflows_api, routes_api):
        monkeypatch.setattr(module, "database_settings", lambda: database)
    made_up = process.tools() or sandbox()
    # Declared as by the real server: a worker takes only designs made for them.
    tools = ToolDispatcher(action_catalog(), made_up._handlers, made_up.scope)
    app = create_app()
    app.dependency_overrides[design_terms] = lambda: DesignTerms(
        pin, DesignBudget()
    )
    app.dependency_overrides[run_terms] = lambda: RunTerms(
        pin, tools.scope, tools.catalog, PlatformCaps()
    )
    api = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )

    def run(*replies):
        stop = StopRequest()

        def idle(_):
            stop.requested = True

        monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=idle))
        designer, model = FakeDesigner(*replies), FakeModel(process.replies())
        designer.pin = model.pin = pin
        work(conn, model, tools, stop, designer)

    path, brief = walk(api, process, lambda: run(process.draft))
    task, version = design_by_api(
        api, path, brief, run, process.proposal, review()
    )
    assert (task["status"], task["usage"]["model_calls"]) == ("succeeded", 2)
    done = approve_by_api(api, version)
    assert done.status_code == 200, done.text
    queued = start_by_api(api, version, process.task_input)
    assert queued.status_code == 202, queued.text
    # The documents change while the run waits.
    more = api.post(f"{path}/documents/text", json={"text": "More."})
    assert more.status_code == 201
    run()
    finished = api.get(f"/runs/{queued.json()['run_id']}").json()
    assert (finished["status"], finished["failure"]) == ("succeeded", None)
    assert start_by_api(api, version, process.task_input).status_code == 409
