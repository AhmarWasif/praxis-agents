"""The real database, in a throwaway schema. No model or tool costs.

Runs only with ``-m database`` and PRAXIS_RUN_DATABASE_TESTS=1.
"""

import os
import threading
from datetime import timedelta

import psycopg
import pytest

from praxis.db.connection import connect
from praxis.db.migrate import Migration, MigrationError, migrate, read_migrations
from praxis.db.queue import (
    claim_next,
    fail,
    interrupt,
    resume,
    unfinished,
)
from praxis.db.store import PostgresRunStore
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.state import RunEvent, event_for, transition
from praxis.runtime.store import ClaimLost, InMemoryRunStore, StoreError
from tests.crash import (
    CountingTools,
    model_dying_at,
    model_from,
    run_until_killed,
)
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.tools.scripts import (
    TRIAGE_INPUT,
    coordinated_replies,
    sandbox,
    triage_config,
    triage_replies,
)

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]


PIN = FakeModel({}).pin


def start(store, caps, name="issue_triage"):
    tools = sandbox()
    return (
        Engine(FakeModel({}), store, tools=tools)
        .start(
            triage_config(name), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
        )
        .run_id
    )


@pytest.fixture
def run_id(conn, caps):
    return start(PostgresRunStore(conn), caps)


def job_statuses(conn, run_id):
    rows = conn.execute(
        "select status from jobs where run_id = %s order by id", (run_id,)
    )
    return [status for (status,) in rows]


def rejects(conn, statement):
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute(statement)


# --- Migrations ----------------------------------------------------------------


def test_migrating_again_does_nothing(conn, database) -> None:
    assert migrate(conn, database.schema_name) == []


def test_edited_migration_is_refused(conn, database) -> None:
    first, *rest = read_migrations()
    edited = [Migration(first.name, first.text + "\n-- edited"), *rest]
    with pytest.raises(MigrationError):
        migrate(conn, database.schema_name, edited)


def test_failed_migration_leaves_nothing_behind(conn, database) -> None:
    # Fails while running, after the table was created.
    text = "create table half (x int); select 1 / 0;"
    broken = Migration("0099_broken.sql", text)
    with pytest.raises(StoreError):
        migrate(conn, database.schema_name, [*read_migrations(), broken])
    assert conn.execute("select to_regclass('half')").fetchone() == (None,)


def test_dropping_a_test_schema_leaves_the_others(conn, database) -> None:
    def schemas():
        rows = conn.execute("select nspname from pg_namespace")
        # Other sessions' temporary schemas come and go on their own.
        return {n for (n,) in rows if not n.startswith("pg_")}

    before, name = schemas(), new_schema_name()
    create_test_schema(conn, name)
    assert name in schemas()
    drop_test_schema(conn, name)
    assert name not in schemas()
    assert database.schema_name in schemas() and before <= schemas()


# --- What the database itself refuses ---------------------------------------------


def test_snapshots_events_and_pins_cannot_be_changed(conn, run_id) -> None:
    rejects(conn, "update workflow_snapshots set config = '{}'")
    rejects(conn, "delete from workflow_snapshots")
    rejects(conn, "update run_events set type = 'x'")
    rejects(conn, "delete from run_events")
    rejects(conn, "truncate run_events")
    rejects(conn, "update runs set model_pin = '{}'")
    rejects(conn, "update runs set tool_resource = 'elsewhere'")


def test_run_cannot_have_two_active_jobs(conn, run_id) -> None:
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("insert into jobs (run_id) values (%s)", (run_id,))


# --- Store -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "replies"),
    [
        ("issue_triage", triage_replies),
        ("issue_triage_coordinated", coordinated_replies),
    ],
)
def test_run_matches_the_in_memory_store(
    name, replies, conn, other, caps, claim
) -> None:
    def execute(store, run_id):
        engine = Engine(
            FakeModel(replies()), store, tools=sandbox(), clock=lambda: 0.0
        )
        return engine.run(run_id)

    memory = InMemoryRunStore()
    expected_id = start(memory, caps, name)
    expected = execute(memory, expected_id)
    run_id = start(PostgresRunStore(conn), caps, name)
    state = execute(claim(run_id), run_id)

    assert state.status == "succeeded", state.failure
    assert state.model_copy(update={"run_id": expected_id}) == expected
    # Another connection, standing in for another process, sees the same.
    reader = PostgresRunStore(other)
    assert reader.load(run_id) == state
    stable = {"sequence", "type", "step", "role", "details"}
    assert [e.model_dump(include=stable) for e in reader.events(run_id)] == [
        e.model_dump(include=stable) for e in memory.events(expected_id)
    ]
    assert job_statuses(other, run_id) == ["done"]


def test_identical_workflows_share_a_snapshot(conn, caps) -> None:
    ids = [start(PostgresRunStore(conn), caps) for _ in range(2)]
    rows = conn.execute(
        "select distinct snapshot_id from runs where id = any(%s::uuid[])",
        (ids,),
    ).fetchall()
    assert len(rows) == 1


def test_awkward_text_and_numbers_survive(run_id, claim) -> None:
    store = claim(run_id)
    odd = {"b": "nul \x00, quote ', percent %s, 日本", "a": [1.0, 10**20, None]}
    state = transition(store.load(run_id), "running").evolve(output=odd)
    event = RunEvent(type="run_started", step=0, role=None, details=odd)
    store.save(state, [event])
    loaded = store.load(run_id)
    assert loaded == state
    assert list(loaded.output) == ["b", "a"]
    recorded = store.events(run_id)[-1]
    assert (recorded.details, recorded.at) == (odd, event.at)


def test_failed_save_changes_nothing(conn, run_id, claim) -> None:
    store = claim(run_id)
    before, events = store.load(run_id), store.events(run_id)
    running = transition(before, "running")
    good = event_for(running, "run_started")
    # Fails on the last statement, after the state and one event were written.
    bad = good.model_copy(update={"step": 2**40})
    with pytest.raises(StoreError):
        store.save(running, [good, bad])
    assert (store.load(run_id), store.events(run_id)) == (before, events)


def test_pinned_values_cannot_be_changed_by_a_save(run_id, claim) -> None:
    store = claim(run_id)
    state = store.load(run_id)
    for changes in (
        {"model_pin": state.model_pin.model_copy(update={"model": "other"})},
        {"tool_scope": None},
        {"config": state.config.model_copy(update={"name": "other"})},
    ):
        with pytest.raises(StoreError):
            store.save(state.evolve(**changes), [])
    assert store.load(run_id) == state


def test_unknown_run(conn) -> None:
    store = PostgresRunStore(conn)
    for missing in ("nope", "00000000-0000-0000-0000-000000000000"):
        for read in (store.load, store.events):
            with pytest.raises(KeyError):
                read(missing)


# --- Claims and races --------------------------------------------------------------


def test_only_one_of_two_workers_gets_a_job(conn, other, caps, run_id) -> None:
    second = start(PostgresRunStore(conn), caps)
    scope = sandbox().scope
    while (claim_ := claim_next(conn, "a", scope, PIN)).run_id != run_id:
        pass  # leftovers of other tests in this schema
    assert claim_next(other, "b", scope, PIN).run_id == second
    assert claim_next(other, "b", scope, PIN) is None


def test_job_being_claimed_is_skipped_not_waited_for(
    conn, other, run_id
) -> None:
    scope = sandbox().scope
    other.execute("set statement_timeout = '5s'")
    with conn.transaction():
        taken = []
        while claim_ := claim_next(conn, "a", scope, PIN):
            taken.append(claim_.run_id)
        assert run_id in taken
        assert claim_next(other, "b", scope, PIN) is None  # not yet committed


def test_worker_takes_only_runs_of_its_own_scope(conn, run_id) -> None:
    scope = sandbox().scope
    live = scope.model_copy(update={"mode": "live"})
    elsewhere = scope.model_copy(update={"resource": "elsewhere"})
    for wrong in (live, elsewhere):
        assert claim_next(conn, "a", wrong, PIN) is None
    assert_untouched(conn, run_id)


def test_worker_takes_only_runs_with_its_own_model_settings(
    conn, run_id
) -> None:
    scope = sandbox().scope
    for change in (
        {"provider": "anthropic"},
        {"model": "other"},
        {"effort": "high"},
        {"max_output_tokens": 1_024},
        {"timeout_seconds": 30.0},
    ):
        wrong = PIN.model_copy(update=change)
        assert claim_next(conn, "a", scope, wrong) is None
    assert_untouched(conn, run_id)


def assert_untouched(conn, run_id):
    """Refused before claiming: no token, no worker name, no new event."""
    row = conn.execute(
        "select status, claim_token, claimed_by, claimed_at from jobs "
        "where run_id = %s",
        (run_id,),
    ).fetchall()
    assert row == [("queued", None, None, None)]
    store = PostgresRunStore(conn)
    assert store.load(run_id).status == "queued"
    assert [e.type for e in store.events(run_id)] == ["run_queued"]


def test_list_shows_every_unfinished_run(conn, run_id, claim) -> None:
    def entry():
        found = [r for r in unfinished(conn) if r.run_id == run_id]
        return found[0] if found else None

    assert (entry().status, entry().job, entry().worker) == (
        "queued",
        "queued",
        None,
    )
    assert (entry().model_pin, entry().scope) == (PIN, sandbox().scope)
    claim(run_id)
    assert (entry().job, entry().worker) == ("claimed", "test")
    assert entry().quiet < timedelta(minutes=1)
    interrupt(conn, run_id, force=True)
    assert (entry().status, entry().job) == ("interrupted", None)
    fail(conn, run_id)
    assert entry() is None


def test_saving_needs_a_claim_on_that_run(conn, caps, run_id, claim) -> None:
    unclaimed = PostgresRunStore(conn)
    second = start(unclaimed, caps)
    running = transition(unclaimed.load(second), "running")
    with pytest.raises(ValueError, match="claim"):
        unclaimed.save(running, [])
    with pytest.raises(ValueError, match="another run"):
        claim(run_id).save(running, [])


def test_active_worker_is_not_interrupted_by_mistake(
    conn, other, run_id, claim
) -> None:
    with pytest.raises(RecoveryRefused, match="no worker"):
        interrupt(other, run_id)
    claim(run_id)
    with pytest.raises(RecoveryRefused, match="active"):
        interrupt(other, run_id)
    assert job_statuses(conn, run_id) == ["claimed"]


def test_stale_worker_cannot_write_after_recovery(
    conn, other, run_id, claim
) -> None:
    stale = claim(run_id)
    interrupt(other, run_id, force=True)

    def assert_locked_out():
        before = (stale.load(run_id), stale.events(run_id))
        running = before[0].model_copy(update={"status": "running"})
        with pytest.raises(ClaimLost):
            stale.save(running, [event_for(running, "run_started")])
        assert (stale.load(run_id), stale.events(run_id)) == before

    assert_locked_out()
    resume(other, run_id)
    assert_locked_out()
    fresh = claim(run_id)  # the same run, now with a new token
    assert_locked_out()
    state = transition(fresh.load(run_id), "running")
    fresh.save(state, [])
    assert fresh.load(run_id).status == "running"


def _in_thread(action):
    """Run in the background; returns (thread, results)."""
    results = []

    def call():
        try:
            results.append(action())
        except Exception as error:
            results.append(error)

    thread = threading.Thread(target=call)
    thread.start()
    return thread, results


def _assert_waiting(thread) -> None:
    thread.join(timeout=1.5)
    assert thread.is_alive(), "it did not wait for the lock"


def test_save_that_races_with_recovery_is_refused(
    conn, other, run_id, claim
) -> None:
    """Recovery holds the lock first: the worker waits, then loses."""
    store = claim(run_id)
    running = transition(store.load(run_id), "running")
    with other.transaction():
        interrupt(other, run_id, force=True)
        thread, results = _in_thread(
            lambda: store.save(running, [event_for(running, "run_started")])
        )
        _assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(r) for r in results] == [ClaimLost]
    reader = PostgresRunStore(other)
    assert reader.load(run_id).status == "interrupted"
    assert [e.type for e in reader.events(run_id)] == [
        "run_queued",
        "run_interrupted",
    ]


def test_recovery_that_races_with_a_save_sees_it(
    conn, other, run_id, claim
) -> None:
    """The worker holds the lock first: recovery waits, then notices that the
    worker is alive, although the run looked quiet when recovery began.
    """
    store = claim(run_id)
    old = timedelta(hours=1)
    conn.execute("update runs set updated_at = now() - %s", (old,))
    conn.execute("update jobs set claimed_at = now() - %s", (old,))
    running = transition(store.load(run_id), "running")
    with conn.transaction():
        store.save(running, [event_for(running, "run_started")])
        thread, results = _in_thread(lambda: interrupt(other, run_id))
        _assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(r) for r in results] == [RecoveryRefused]
    assert store.load(run_id).status == "running"
    store.save(running, [])  # the claim still holds


def test_two_operators_cannot_both_resume(
    conn, other, run_id, claim
) -> None:
    claim(run_id)
    interrupt(conn, run_id, force=True)
    with conn.transaction():
        resume(conn, run_id)
        thread, results = _in_thread(lambda: resume(other, run_id))
        _assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(r) for r in results] == [RecoveryRefused]
    assert job_statuses(conn, run_id) == ["abandoned", "queued"]


# --- Recovery from start to finish ---------------------------------------------------


def test_recovery_after_a_saved_tool_result(
    conn, database, run_id, claim
) -> None:
    before = CountingTools()
    engine = Engine(model_dying_at(2), claim(run_id), tools=before)
    run_until_killed(engine, run_id)

    # Everything below uses a new connection: nothing is left in memory.
    with connect(database) as later:
        interrupt(later, run_id, force=True)
        resume(later, run_id)
        after, model = CountingTools(), model_from(2)
        state = Engine(model, claim(run_id), tools=after).run(run_id)
        assert state.status == "succeeded", state.failure
        assert before.calls == ["github.get_issue"]
        assert after.calls == ["github.list_issue_comments"]
        assert state.usage.unmeasured_calls == 1
        assert job_statuses(later, run_id) == ["abandoned", "done"]
        numbers = [e.sequence for e in PostgresRunStore(later).events(run_id)]
        assert numbers == list(range(1, len(numbers) + 1))


def test_uncertain_tool_call_cannot_be_resumed(conn, run_id, claim) -> None:
    tools = CountingTools(die_in="github.get_issue")
    engine = Engine(FakeModel(triage_replies()), claim(run_id), tools=tools)
    run_until_killed(engine, run_id)
    interrupt(conn, run_id, force=True)
    with pytest.raises(RecoveryRefused, match="t1"):
        resume(conn, run_id)
    assert job_statuses(conn, run_id) == ["abandoned"]
    assert fail(conn, run_id).failure.code == "interrupted"
    with pytest.raises(RecoveryRefused, match="failed"):
        resume(conn, run_id)
