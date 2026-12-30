"""Design tasks and briefs on the real database, in a throwaway schema. Free.

Every test uses its own model settings, so it only claims its own tasks.
"""

import hashlib
import json
import os
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from praxis.api import briefs as briefs_api
from praxis.api import projects as projects_api
from praxis.api.briefs import DesignTerms, design_terms
from praxis.db.connection import connect
from praxis.db.design_queue import (
    ClaimedTask,
    claim_design,
    interrupt_design,
    unfinished_designs,
)
from praxis.db.designs import PostgresDesignStore
from praxis.db.migrate import migrate, read_migrations
from praxis.db.projects import PostgresProjectStore, StaleSources
from praxis.db.queue import claim_next
from praxis.db.store import PostgresRunStore
from praxis.design.brief import OwnerDecision, canonical_json
from praxis.design.calls import DesignBudget
from praxis.design.fake_model import FakeDesigner
from praxis.design.tasks import (
    DesignTaskActive,
    SourcesChanged,
    StaleBrief,
    StaleTask,
    usage_of,
    valid_confirmation,
)
from praxis.intake.extract import extract_document, extract_pasted
from praxis.main import create_app
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.state import ModelPin, event_for, transition
from praxis.runtime.store import ClaimLost
from praxis.worker import StopRequest, work
from tests.db.crash_lab import queue_lab_design, queue_lab_run
from tests.db.crash_lab import PIN as RUN_PIN
from tests.db.crash_lab import SCOPE as RUN_SCOPE
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.db.test_projects import assert_waiting, in_thread
from tests.design.memory import AWKWARD, walk
from tests.design.processes import LIBRARY, PROCESSES, brief_of
from tests.tools.scripts import TRIAGE_INPUT, sandbox, triage_config

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

TOKEN = "t" * 40
STARTED = {
    "reason": "first",
    "assumed_tokens": 1_000,
    "assumed_seconds": 1.0,
    "instructions_sha256": "0" * 64,
}
REPLIED = {
    "outcome": "replied",
    "stop": "complete",
    "input_tokens": 100,
    "output_tokens": 20,
    "cost_usd": "0.5",
    "request_id": None,
    "seconds": 2.0,
}
WITHDRAW = OwnerDecision(text="Not ours.", withdraws=["N4"])


@pytest.fixture
def pin():
    return ModelPin(provider="fake", model=f"design-{uuid4()}")


@pytest.fixture
def store(conn):
    return PostgresDesignStore(conn)


@pytest.fixture
def task(conn, pin):
    return queue_lab_design(conn, pin)


def again(store, task, last=None, **options):
    """Ask for another extraction in the same project."""
    return store.request_extraction(
        task.project_id,
        **{
            "sources_revision": 1,
            "last_task_id": last,
            "discard_decisions": False,
            "pin": task.model_pin,
            "budget": DesignBudget(),
            **options,
        },
    )


def take(conn, pin):
    claim = claim_design(conn, "test", pin)
    return claim and ClaimedTask(conn, claim)


def finish(conn, task):
    """Extract the brief without a model. Returns it as stored."""
    mine = take(conn, task.model_pin)
    _, _, sources = mine.load()
    mine.succeed(brief_of(LIBRARY, sources), [])
    store = PostgresDesignStore(conn)
    return store.brief(store.task(task.id)[1]).stored


@pytest.fixture
def brief(conn, task):
    return finish(conn, task)


def types(store, task):
    return [event.type for event in store.events(task.id)]


def refuses(conn, statement, *values, error=psycopg.errors.RaiseException):
    with pytest.raises(error):
        conn.execute(statement, values)


def jobs(conn, task):
    return conn.execute(
        "select status from jobs where design_task_id = %s", (task.id,)
    ).fetchall()


# --- Migration ---------------------------------------------------------------------


def test_upgrade_keeps_runs_jobs_and_projects(database, caps) -> None:
    settings = database.model_copy(update={"schema_name": new_schema_name()})
    first, second, third, *_ = read_migrations()
    with connect(settings) as conn:
        create_test_schema(conn, settings.schema_name)
        try:
            migrate(conn, settings.schema_name, [first, second])
            tools, runs = sandbox(), PostgresRunStore(conn)
            engine = Engine(FakeModel({}), runs, tools=tools)
            held, waiting = (
                engine.start(
                    triage_config(),
                    TRIAGE_INPUT,
                    catalog=tools.catalog,
                    caps=caps,
                ).run_id
                for _ in range(2)
            )
            scope, pin = tools.scope, FakeModel({}).pin
            claim = claim_next(conn, "w", scope, pin)
            assert claim.run_id == held
            project = PostgresProjectStore(conn).create("a", "b")

            done = migrate(conn, settings.schema_name, [first, second, third])
            assert done == ["0003_design_tasks_and_briefs.sql"]
            # The worker that held a run before can still save it.
            state = transition(runs.load(held), "running")
            PostgresRunStore(conn, claim).save(
                state, [event_for(state, "run_started")]
            )
            assert runs.load(held).status == "running"
            assert claim_next(conn, "w", scope, pin).run_id == waiting
            assert PostgresProjectStore(conn).project(project.id) == project
        finally:
            drop_test_schema(conn, settings.schema_name)


# --- One task, one job -------------------------------------------------------------


def test_two_requests_at_once_make_one_task(conn, other, pin) -> None:
    task = queue_lab_design(conn, pin)
    finish(conn, task)
    with conn.transaction():
        second = again(PostgresDesignStore(conn), task, task.id)
        thread, results = in_thread(
            lambda: again(PostgresDesignStore(other), task, task.id)
        )
        assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(r) for r in results] == [DesignTaskActive]
    assert results[0].details == {"task_id": str(second.id)}
    (tasks,) = conn.execute(
        "select count(*) from design_tasks where project_id = %s",
        (task.project_id,),
    ).fetchone()
    assert tasks == 2 and jobs(conn, second) == [("queued",)]


def test_database_itself_refuses_a_second_active_task(conn, task) -> None:
    refuses(
        conn,
        "insert into design_tasks (project_id, source_set_id, number, kind, "
        "model_pin, budget) select project_id, source_set_id, 99, kind, "
        "model_pin, budget from design_tasks where id = %s",
        task.id,
        error=psycopg.errors.UniqueViolation,
    )


@pytest.mark.parametrize("end", ["succeeded", "failed", "interrupted"])
def test_the_same_request_after_the_task_has_ended(
    conn, store, task, end
) -> None:
    if end == "succeeded":
        finish(conn, task)
    elif end == "failed":
        take(conn, task.model_pin).fail("model_error")
    else:
        interrupt_design(conn, str(task.id))
    assert store.task(task.id)[0].status == end
    with pytest.raises(StaleTask) as caught:
        again(store, task)  # an exact copy of the first request
    assert caught.value.details == {"last_task_id": str(task.id)}
    assert again(store, task, task.id).number == 2


def test_task_is_pinned_to_its_documents(conn, store, task) -> None:
    projects = PostgresProjectStore(conn)
    extra = extract_pasted("More.")
    with pytest.raises(DesignTaskActive):
        projects.add_document(task.project_id, extra, b"More.")
    current = projects.sources(task.project_id)
    with pytest.raises(DesignTaskActive):
        projects.set_sources(
            task.project_id, current.document_ids, expected_revision=1
        )
    loaded, objective, sources = take(conn, task.model_pin).load()
    assert loaded.source_set_id == current.id
    assert (objective, sources) == (LIBRARY.objective, current.documents)


# --- Claiming ----------------------------------------------------------------------


def test_only_one_worker_gets_a_task(conn, other, task) -> None:
    with conn.transaction():
        assert claim_design(conn, "a", task.model_pin)
        assert claim_design(other, "b", task.model_pin) is None
    assert claim_design(other, "b", task.model_pin) is None


def test_other_model_settings_are_not_claimed(conn, task) -> None:
    changed = task.model_pin.model_copy(update={"effort": "low"})
    assert claim_design(conn, "a", changed) is None
    assert jobs(conn, task) == [("queued",)]


def test_run_and_design_claims_never_mix(conn, task) -> None:
    # Even with the same model settings on both sides.
    run_id = queue_lab_run(conn)
    assert claim_design(conn, "a", RUN_PIN) is None
    assert claim_next(conn, "a", RUN_SCOPE, task.model_pin) is None
    assert claim_next(conn, "a", RUN_SCOPE, RUN_PIN).run_id == run_id
    assert claim_design(conn, "a", task.model_pin).task_id == task.id


def test_a_job_has_exactly_one_subject(conn, task) -> None:
    run_id = queue_lab_run(conn)
    violation = psycopg.errors.CheckViolation
    refuses(conn, "insert into jobs default values", error=violation)
    refuses(
        conn,
        "insert into jobs (run_id, design_task_id) values (%s, %s)",
        run_id,
        task.id,
        error=psycopg.IntegrityError,
    )


# --- Fencing, recovery and usage -----------------------------------------------------


def test_revoked_worker_can_save_nothing(conn, store, task) -> None:
    mine = take(conn, task.model_pin)
    _, _, sources = mine.load()
    mine.call_started(1, STARTED)
    interrupt_design(conn, str(task.id), force=True)
    before = store.events(task.id)
    assert before[-1].details == {"during": "model_call"}
    for action in (
        lambda: mine.call_ended(1, REPLIED),
        lambda: mine.call_started(2, STARTED),
        lambda: mine.succeed(brief_of(LIBRARY, sources), []),
        lambda: mine.fail("model_error"),
    ):
        with pytest.raises(ClaimLost):
            action()
    assert store.events(task.id) == before
    assert store.briefs(task.project_id) == ()


def test_recovery_counts_every_call_once(conn, store, task) -> None:
    mine = take(conn, task.model_pin)
    mine.call_started(1, STARTED)
    mine.call_ended(1, REPLIED)
    mine.call_started(2, STARTED)
    before = usage_of(store.events(task.id))
    assert (before.model_calls, before.unmeasured_calls) == (2, 1)
    assert (before.input_tokens, before.assumed_tokens) == (100, 1_000)
    interrupt_design(conn, str(task.id), force=True)
    for _ in range(2):
        with pytest.raises(RecoveryRefused, match="interrupted"):
            interrupt_design(conn, str(task.id), force=True)
    assert usage_of(store.events(task.id)) == before


def test_a_call_cannot_be_recorded_twice(conn, store, task) -> None:
    mine = take(conn, task.model_pin)
    mine.call_started(1, STARTED)
    with pytest.raises(Exception, match="UniqueViolation"):
        mine.call_started(1, STARTED)
    mine.call_ended(1, REPLIED)
    with pytest.raises(Exception, match="UniqueViolation"):
        mine.call_ended(1, REPLIED)
    assert usage_of(store.events(task.id)).input_tokens == 100


def test_operator_list_and_quiet_time(conn, task) -> None:
    def entry():
        return next(
            t for t in unfinished_designs(conn) if t.task_id == task.id
        )

    assert (entry().status, entry().worker) == ("queued", None)
    take(conn, task.model_pin)
    assert (entry().status, entry().worker) == ("running", "test")
    assert entry().quiet < timedelta(minutes=5)
    with pytest.raises(RecoveryRefused, match="active"):
        interrupt_design(conn, str(task.id))
    for unknown in ("x", str(uuid4())):
        with pytest.raises(RecoveryRefused, match="no such"):
            interrupt_design(conn, unknown)


def test_save_that_races_with_recovery_is_refused(
    conn, other, store, task
) -> None:
    mine = take(conn, task.model_pin)
    with other.transaction():
        interrupt_design(other, str(task.id), force=True)
        thread, results = in_thread(lambda: mine.call_started(1, STARTED))
        assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(r) for r in results] == [ClaimLost]
    assert types(store, task) == ["queued", "started", "interrupted"]


@pytest.mark.parametrize("end", ["succeeded", "failed", "interrupted", "queue"])
def test_ended_task_can_never_start_again(conn, store, task, end) -> None:
    """Tried with SQL as well, as if our own code had a mistake."""
    if end == "succeeded":
        finish(conn, task)
    elif end == "queue":
        interrupt_design(conn, str(task.id))
    else:
        mine = take(conn, task.model_pin)
        if end == "failed":
            mine.fail("model_error")
        else:
            interrupt_design(conn, str(task.id), force=True)
    before = store.task(task.id), store.events(task.id), jobs(conn, task)

    assert claim_design(conn, "b", task.model_pin) is None
    for status in ("queued", "running", "succeeded", "failed", "interrupted"):
        refuses(
            conn,
            "update design_tasks set status = %s, ended_at = null, "
            "failure_code = null where id = %s",
            *(status, task.id),
        )
    for status, token in (("queued", None), ("claimed", uuid4())):
        refuses(
            conn,
            "update jobs set status = %s, claim_token = %s "
            "where design_task_id = %s",
            *(status, token, task.id),
        )
    refuses(conn, "delete from jobs where design_task_id = %s", task.id)
    refuses(
        conn,
        "insert into jobs (design_task_id) values (%s)",
        task.id,
        error=psycopg.errors.UniqueViolation,
    )
    refuses(
        conn,
        "insert into design_task_events (task_id, sequence, type, details) "
        "values (%s, 99, 'started', '{}')",
        task.id,
    )
    now = store.task(task.id), store.events(task.id), jobs(conn, task)
    assert now == before


# --- What cannot be changed ----------------------------------------------------------


def test_pins_are_fixed(conn, task) -> None:
    for change in (
        "model_pin = '{}'",
        "budget = '{}'",
        "source_set_id = gen_random_uuid()",
        "project_id = gen_random_uuid()",
        "number = 7",
    ):
        refuses(
            conn,
            f"update design_tasks set status = 'running', {change} "
            "where id = %s",
            task.id,
        )


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("process_briefs", "brief"),
        ("brief_confirmations", "confirmed_at"),
        ("design_task_events", "details"),
        ("design_tasks", None),
    ],
)
def test_records_cannot_be_changed(conn, store, brief, table, column) -> None:
    store.confirm(brief.id, brief.brief.sha256)
    if column:
        refuses(conn, f"update {table} set {column} = {column}")
    refuses(conn, f"delete from {table}")
    refuses(conn, f"truncate {table} cascade")
    (secured,) = conn.execute(
        "select relrowsecurity from pg_class where oid = %s::regclass",
        (table,),
    ).fetchone()
    assert secured


# --- Hashes --------------------------------------------------------------------------


def test_database_and_python_hash_the_same(conn) -> None:
    cases = [
        *AWKWARD,
        "".join(AWKWARD),
        *([], {}, None, True, 0, -1, 10**30, 1.5, 1e-7),
        {"z": 1, "a": {"é": [None, "\x00"]}, "Z": "\ud83d\ude00"},
        "x" * 200_000,
    ]
    for case in cases:
        text = canonical_json(case)
        (theirs, kept) = conn.execute(
            "select encode(sha256(convert_to(%s::json::text, 'UTF8')), 'hex'), "
            "%s::json::text",
            (text, text),
        ).fetchone()
        assert kept == text
        assert theirs == hashlib.sha256(text.encode()).hexdigest()


def test_brief_with_awkward_text_is_stored_exactly(store, brief) -> None:
    adds = [{"statement": t, "applicability": t} for t in AWKWARD]
    decision = OwnerDecision(text=" ".join(AWKWARD), adds=adds)
    key = store.decide(brief.id, brief.brief.sha256, [decision])
    kept = store.brief(key).stored.brief
    assert kept.previous_sha256 == brief.brief.sha256
    assert kept.requirements[-1].statement == AWKWARD[-1]
    assert kept.decisions == (decision,)
    store.confirm(key, kept.sha256)


def test_database_refuses_a_wrong_hash(conn, brief) -> None:
    text = canonical_json(brief.brief.model_dump(mode="json"))
    same = json.dumps(json.loads(text), sort_keys=True, indent=1)
    for changed in (text.replace("ProcureHub", "Procurehub"), same):
        assert changed != text
        refuses(
            conn,
            "insert into process_briefs (project_id, source_set_id, number, "
            "revision, previous_id, brief_sha256, brief) "
            "values (%s, %s, 50, 2, %s, %s, %s)",
            *(brief.project_id, brief.source_set_id, brief.id),
            *(brief.brief.sha256, changed),
            error=psycopg.errors.CheckViolation,
        )
    refuses(
        conn,
        "insert into brief_confirmations values (%s, %s, now())",
        *(brief.id, "0" * 64),
        error=psycopg.errors.ForeignKeyViolation,
    )


# --- Links ---------------------------------------------------------------------------


def test_records_of_two_projects_cannot_be_linked(conn, brief, pin) -> None:
    foreign = queue_lab_design(conn, pin)
    violation = psycopg.errors.ForeignKeyViolation
    refuses(
        conn,
        "insert into design_tasks (project_id, source_set_id, number, kind, "
        "model_pin, budget) values (%s, %s, 9, 'extract_brief', '{}', '{}')",
        *(brief.project_id, foreign.source_set_id),
        error=violation,
    )
    text = canonical_json(brief.brief.model_dump(mode="json"))
    insert = (
        "insert into process_briefs (project_id, source_set_id, number, "
        "revision, {}, brief_sha256, brief) values (%s, %s, 50, {}, %s, %s, %s)"
    )
    for column, revision, origin in (
        ("design_task_id", 1, foreign.id),
        ("previous_id", 2, brief.id),
    ):
        project = brief if column == "design_task_id" else foreign
        refuses(
            conn,
            insert.format(column, revision),
            *(project.project_id, project.source_set_id, origin),
            *(brief.brief.sha256, text),
            error=violation,
        )


# --- Stale briefs --------------------------------------------------------------------


def test_history_and_repeated_confirmation(store, brief) -> None:
    key = store.decide(brief.id, brief.brief.sha256, [WITHDRAW])
    first, second = store.briefs(brief.project_id)
    assert (first.id, second.id) == (brief.id, key)
    assert second.brief.previous_sha256 == first.brief.sha256
    for action in (
        lambda: store.confirm(first.id, first.brief.sha256),
        lambda: store.decide(first.id, first.brief.sha256, [WITHDRAW]),
    ):
        with pytest.raises(StaleBrief):
            action()
    store.confirm(key, second.brief.sha256)
    confirmed_at = store.brief(key).stored.confirmed_at
    store.confirm(key, second.brief.sha256)
    assert store.brief(key).stored.confirmed_at == confirmed_at


def test_confirmation_counts_again_for_the_same_documents(
    conn, store, brief
) -> None:
    def valid():
        context = store.brief(brief.id)
        return valid_confirmation(
            context.stored, context.latest, context.current_sources
        )

    projects, project = PostgresProjectStore(conn), brief.project_id
    store.confirm(brief.id, brief.brief.sha256)
    before = valid()
    assert before.brief == brief.brief
    _, now = projects.add_document(project, extract_pasted("More."), b"More.")
    assert valid() is None
    with pytest.raises(SourcesChanged):
        store.confirm(brief.id, brief.brief.sha256)
    first, extra = now.document_ids
    projects.set_sources(project, [extra, first], expected_revision=2)
    assert valid() is None
    projects.set_sources(project, [first], expected_revision=3)
    assert valid() == before
    # The same file uploaded again is another row, but the same content.
    projects.set_sources(project, [extra], expected_revision=4)
    content = LIBRARY.document.encode()
    copy = extract_document("renamed.md", content)
    new, _ = projects.add_document(project, copy, content)
    projects.set_sources(project, [new], expected_revision=6)
    assert valid() == before
    # A newer brief ends it for good.
    store.decide(brief.id, brief.brief.sha256, [WITHDRAW])
    assert valid() is None


def race(conn, other, change, attempt):
    """``change`` holds the project first; ``attempt`` waits, then runs."""
    with conn.transaction():
        change()
        thread, results = in_thread(attempt)
        assert_waiting(thread)
    thread.join(timeout=30)
    return results


@pytest.mark.parametrize(
    ("what", "error"),
    [
        ("decision", StaleBrief),
        ("upload", SourcesChanged),
        ("extraction", DesignTaskActive),
    ],
)
def test_confirmation_that_races_with_a_change_is_refused(
    conn, other, store, task, brief, what, error
) -> None:
    changes = {
        "decision": lambda: store.decide(
            brief.id, brief.brief.sha256, [WITHDRAW]
        ),
        "upload": lambda: PostgresProjectStore(conn).add_document(
            brief.project_id, extract_pasted("More."), b"More."
        ),
        "extraction": lambda: again(store, task, task.id),
    }
    results = race(
        conn,
        other,
        changes[what],
        lambda: PostgresDesignStore(other).confirm(
            brief.id, brief.brief.sha256
        ),
    )
    assert [type(r) for r in results] == [error]
    assert store.brief(brief.id).stored.confirmed_at is None


def test_extraction_that_races_with_an_upload_is_refused(
    conn, other, task, brief
) -> None:
    results = race(
        conn,
        other,
        lambda: PostgresProjectStore(conn).add_document(
            brief.project_id, extract_pasted("More."), b"More."
        ),
        lambda: again(PostgresDesignStore(other), task, task.id),
    )
    assert [type(r) for r in results] == [StaleSources]


# --- Everything together -------------------------------------------------------------


@pytest.mark.parametrize("name", PROCESSES)
def test_from_a_document_to_a_confirmed_brief(
    database, conn, pin, monkeypatch, name
) -> None:
    """The real API, database and worker loop, with a scripted model."""
    for key in ("ANTHROPIC_API_KEY", "PRAXIS_GITHUB_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    for module in (projects_api, briefs_api):
        monkeypatch.setattr(module, "database_settings", lambda: database)
    app = create_app()
    app.dependency_overrides[design_terms] = lambda: DesignTerms(
        pin, DesignBudget()
    )
    api = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    process = PROCESSES[name]

    def run_worker():
        stop = StopRequest()

        def reply(request):
            stop.requested = True  # this task is still finished
            return process.draft

        designer = FakeDesigner(reply)
        designer.pin = pin
        work(conn, FakeModel({}), sandbox(), stop, designer)

    path, brief = walk(api, process, run_worker)
    listed = api.get(f"{path}/briefs").json()
    assert listed["briefs"][-1]["id"] == brief["id"]
