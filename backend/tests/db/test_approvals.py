"""Approvals on the real database: one decision, one use, no blind repeats.

Free: scripted model, sandbox writes, a throwaway schema.
"""

import json
import os
import signal
import subprocess
import threading
import time
from datetime import timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from praxis import recover
from praxis.api import approvals as approvals_api
from praxis.api import routes
from praxis.db import approvals as approvals_db
from praxis.db.approvals import (
    ActionChanged,
    AlreadyDecided,
    ApprovalExpired,
    PostgresApprovals,
    expire_due,
)
from praxis.db.connection import connect
from praxis.db.effects import PostgresEffects
from praxis.db.migrate import migrate, read_migrations
from praxis.db.queue import (
    claim_next,
    interrupt,
    recheck,
    reconcile,
    resume,
    unfinished,
    unknown_writes,
)
from praxis.db.store import PostgresRunStore
from praxis.main import create_app
from praxis.runtime import approval as approval_rules
from praxis.runtime import engine as engine_module
from praxis.runtime import recovery
from praxis.runtime.engine import Engine
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.store import ApprovalRefused, ClaimLost, StoreError
from praxis.worker import StopRequest, work
from tests.db.crash_lab import (
    PIN,
    SCOPE,
    ScriptedModel,
    action_tools,
    queue_lab_action,
    queue_lab_run,
    scripted_tools,
)
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.db.test_processes import worker  # noqa: F401  (a fixture)

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

TOKEN = "t" * 40


def step(conn, run_id):
    """What a worker does with the run's next job, on this connection."""
    while claim := claim_next(conn, "test", SCOPE, PIN):
        store = PostgresRunStore(conn, claim)
        state = Engine(ScriptedModel(), store, tools=action_tools(conn)).run(
            claim.run_id
        )
        if claim.run_id == run_id:
            return state
    raise AssertionError("the run is not in the queue")


@pytest.fixture
def paused(conn):
    """A run that waits for the owner, and its approval."""
    run_id = queue_lab_action(conn)
    state = step(conn, run_id)
    assert state.status == "awaiting_approval"
    return run_id, UUID(state.pending.action.action_id)


def approve(conn, action_id, decision=True):
    record = PostgresApprovals(conn).get(action_id)
    PostgresApprovals(conn).decide(
        action_id, approve=decision, expected_sha256=record.action_sha256
    )


def status(conn, action_id):
    record = PostgresApprovals(conn).get(action_id)
    return record.status, record.outcome


def written(conn, run_id):
    (number,) = conn.execute(
        "select count(*) from sandbox_effects where run_id = %s", (run_id,)
    ).fetchone()
    return number


def jobs(conn, run_id):
    rows = conn.execute(
        "select status from jobs where run_id = %s order by id", (run_id,)
    )
    return [row[0] for row in rows]


# --- The normal course ------------------------------------------------------------


def test_pause_approve_write_finish(conn, paused) -> None:
    run_id, action_id = paused
    assert jobs(conn, run_id) == ["done"]  # no worker is kept busy
    record = PostgresApprovals(conn).get(action_id)
    assert (record.status, record.outcome) == ("pending", None)
    assert record.action == PostgresRunStore(conn).load(run_id).pending.action
    assert record.action.sha256 == record.action_sha256

    approve(conn, action_id)
    assert status(conn, action_id) == ("approved", None)
    assert written(conn, run_id) == 0
    assert step(conn, run_id).status == "succeeded"
    assert status(conn, action_id) == ("used", "performed")
    assert written(conn, run_id) == 1
    assert jobs(conn, run_id) == ["done", "done"]


def test_a_rejected_action_never_happens(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id, False)
    state = step(conn, run_id)
    assert state.status == "succeeded"
    assert "rejected_by_owner" in state.output["done"]
    assert status(conn, action_id) == ("rejected", None)
    assert written(conn, run_id) == 0


def test_the_real_worker_loop_leaves_a_waiting_run_alone(conn) -> None:
    run_id = queue_lab_action(conn)
    stop = StopRequest()

    class Last(ScriptedModel):
        def complete(self, request):
            stop.requested = True
            return super().complete(request)

    work(conn, Last(), action_tools(conn), stop)
    (waiting,) = [r for r in unfinished(conn) if r.run_id == run_id]
    assert (waiting.status, waiting.job) == ("awaiting_approval", None)
    with pytest.raises(RecoveryRefused):
        interrupt(conn, run_id, force=True)
    with pytest.raises(RecoveryRefused):
        resume(conn, run_id)


# --- Decisions --------------------------------------------------------------------


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("second", [True, False])
def test_only_the_first_decision_counts(conn, paused, first, second) -> None:
    run_id, action_id = paused
    approve(conn, action_id, first)
    with pytest.raises(AlreadyDecided):
        approve(conn, action_id, second)
    assert jobs(conn, run_id) == ["done", "queued"]
    step(conn, run_id)
    with pytest.raises(AlreadyDecided):
        approve(conn, action_id, second)
    assert written(conn, run_id) == int(first)


@pytest.mark.parametrize("mixed", [True, False], ids=["mixed", "all approve"])
def test_decisions_at_the_same_moment(database, conn, paused, mixed) -> None:
    run_id, action_id = paused
    record = PostgresApprovals(conn).get(action_id)
    together, results = threading.Barrier(4), []

    def decide(number):
        with connect(database) as mine:
            together.wait()
            choice = not (mixed and number % 2)
            try:
                PostgresApprovals(mine).decide(
                    action_id,
                    approve=choice,
                    expected_sha256=record.action_sha256,
                )
                results.append(choice)
            except AlreadyDecided:
                results.append(None)

    threads = [threading.Thread(target=decide, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    (choice,) = [r for r in results if r is not None]
    assert len(results) == 4
    assert jobs(conn, run_id) == ["done", "queued"]
    step(conn, run_id)
    assert written(conn, run_id) == int(choice)


def test_a_decision_is_about_the_action_that_was_seen(conn, paused) -> None:
    run_id, action_id = paused
    with pytest.raises(ActionChanged):
        PostgresApprovals(conn).decide(
            action_id, approve=True, expected_sha256="0" * 64
        )
    assert status(conn, action_id) == ("pending", None)
    with pytest.raises(KeyError):
        PostgresApprovals(conn).decide(
            uuid4(), approve=True, expected_sha256="0" * 64
        )


def test_a_failed_save_undoes_the_decision(conn, paused, monkeypatch) -> None:
    run_id, action_id = paused

    def broken(*_):
        raise psycopg.OperationalError

    monkeypatch.setattr(approvals_db, "enqueue", broken)
    with pytest.raises(StoreError):
        approve(conn, action_id)
    assert status(conn, action_id) == ("pending", None)
    assert PostgresRunStore(conn).load(run_id).status == "awaiting_approval"


# --- Expiry -----------------------------------------------------------------------


@pytest.fixture
def short(monkeypatch, conn):
    """Approvals that last a moment. Returns a wait until they are over."""
    monkeypatch.setattr(
        engine_module, "APPROVAL_LIFETIME", timedelta(seconds=3)
    )
    return lambda: conn.execute("select pg_sleep(3.2)")


def test_a_late_decision_is_refused_and_ends_the_run(conn, short) -> None:
    run_id = queue_lab_action(conn)
    action_id = UUID(step(conn, run_id).pending.action.action_id)
    short()
    assert status(conn, action_id) == ("expired", None)
    with pytest.raises(ApprovalExpired):
        approve(conn, action_id)
    state = PostgresRunStore(conn).load(run_id)
    assert (state.status, state.failure.code) == ("failed", "approval_expired")
    assert written(conn, run_id) == 0
    assert jobs(conn, run_id) == ["done"]


def test_the_worker_ends_runs_nobody_answered(conn, short) -> None:
    run_id = queue_lab_action(conn)
    step(conn, run_id)
    assert run_id not in expire_due(conn)
    short()
    assert run_id in expire_due(conn)
    assert expire_due(conn) == []
    assert PostgresRunStore(conn).load(run_id).status == "failed"


@pytest.mark.parametrize("engine_clock_is_wrong", [False, True])
def test_an_approval_that_ran_out_is_not_used(
    conn, short, engine_clock_is_wrong
) -> None:
    """The database decides by its own clock, also if the worker's is slow."""
    run_id = queue_lab_action(conn)
    state = step(conn, run_id)
    action = state.pending.action
    approve(conn, UUID(action.action_id))
    short()
    claim = claim_next(conn, "test", SCOPE, PIN)
    assert claim.run_id == run_id
    options = {}
    if engine_clock_is_wrong:
        options["now"] = lambda: action.expires_at - timedelta(seconds=1)
    state = Engine(
        ScriptedModel(),
        PostgresRunStore(conn, claim),
        tools=action_tools(conn),
        **options,
    ).run(run_id)
    assert state.failure.code == "approval_expired"
    assert written(conn, run_id) == 0
    assert status(conn, UUID(action.action_id)) == ("expired", None)


# --- Single use, and rules the database keeps by itself ---------------------------


def sending_state(conn, run_id):
    state = PostgresRunStore(conn).load(run_id)
    pending = state.pending.model_copy(update={"status": "sending"})
    return recovery.transition(state, "running").evolve(pending=pending)


def test_an_approval_can_be_used_once(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    claim = claim_next(conn, "test", SCOPE, PIN)
    store = PostgresRunStore(conn, claim)
    state = sending_state(conn, run_id)
    store.save(state, [])
    with pytest.raises(ApprovalRefused, match="approval_invalid"):
        store.save(state, [])
    assert status(conn, action_id) == ("used", "sending")


def test_an_undecided_or_changed_action_cannot_be_sent(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    claim = claim_next(conn, "test", SCOPE, PIN)
    store = PostgresRunStore(conn, claim)
    state = sending_state(conn, run_id)
    action = state.pending.action
    for changes in (
        {"arguments": {**action.arguments, "issue_number": 13}},
        {"action_id": str(uuid4())},
    ):
        changed = state.pending.model_copy(
            update={"action": action.model_copy(update=changes)}
        )
        with pytest.raises(ApprovalRefused, match="approval_invalid"):
            store.save(state.evolve(pending=changed), [])
    assert status(conn, action_id) == ("approved", None)
    assert PostgresRunStore(conn).load(run_id).status == "queued"


@pytest.mark.parametrize(
    "statement",
    [
        "update approvals set status = 'used', used_at = now()",
        "update approvals set status = 'approved'",
        "update approvals set action = '{}'",
        "update approvals set action_sha256 = repeat('0', 64)",
        "update approvals set expires_at = now() + interval '9 days'",
        "update approvals set run_id = gen_random_uuid()",
        "delete from approvals",
        "insert into action_records (action_id) select action_id from approvals",
    ],
)
def test_the_database_refuses_shortcuts(conn, paused, statement) -> None:
    _, action_id = paused
    if not statement.startswith("delete"):
        statement += " where action_id = %s"
    with pytest.raises(psycopg.Error):
        conn.execute(
            statement, (action_id,) if "%s" in statement else None
        )
    assert status(conn, action_id) == ("pending", None)


def test_the_database_keeps_decisions_and_outcomes(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    step(conn, run_id)
    for statement in (
        "update approvals set status = 'approved', used_at = null",
        "update approvals set status = 'pending'",
        "update action_records set status = 'sending', result = null, "
        "settled_at = null",
        "update action_records set result = '{}'",
    ):
        with pytest.raises(psycopg.Error):
            conn.execute(statement + " where action_id = %s", (action_id,))
    with pytest.raises(psycopg.Error):
        conn.execute("delete from action_records")
    assert status(conn, action_id) == ("used", "performed")


def test_a_run_that_ends_takes_its_approval_with_it(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    claim_next(conn, "test", SCOPE, PIN)
    interrupt(conn, run_id, force=True)
    assert recover.queue.fail(conn, run_id).status == "failed"
    assert status(conn, action_id) == ("void", None)
    assert written(conn, run_id) == 0


# --- Unknown outcomes -------------------------------------------------------------


def uncertain(conn, run_id, *, sent):
    """A write whose reply is lost while nobody can look either."""
    tools = action_tools(conn)
    for writer in tools._writers.values():
        send = writer.write

        def write(action, seconds, send=send):
            if sent:
                send(action, seconds)
            raise TimeoutError

        def find(action, seconds):
            raise TimeoutError

        writer.write, writer.find = write, find
    claim = claim_next(conn, "test", SCOPE, PIN)
    assert claim.run_id == run_id
    store = PostgresRunStore(conn, claim)
    return Engine(ScriptedModel(), store, tools=tools).run(run_id)


def sender_left(conn, action_id, minutes):
    """As if its process had been found gone some time ago. The database does
    not allow this, so its rule is switched off for a moment.
    """
    name = "action_records_change_by_the_rules"
    conn.execute(f"alter table action_records disable trigger {name}")
    conn.execute(
        "update action_records set sender_gone_at = "
        "clock_timestamp() - make_interval(mins => %s) where action_id = %s",
        (minutes, action_id),
    )
    conn.execute(f"alter table action_records enable trigger {name}")


def history(conn, action_id):
    record = PostgresApprovals(conn).get(action_id)
    return [(each["event"], each["run_status"]) for each in record.history]


@pytest.mark.parametrize("sent", [True, False])
def test_an_unknown_outcome_is_looked_up_not_repeated(
    conn, paused, sent
) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    state = uncertain(conn, run_id, sent=sent)
    assert state.status == "interrupted"
    assert status(conn, action_id) == ("used", "uncertain")
    assert jobs(conn, run_id) == ["done", "done"]
    with pytest.raises(RecoveryRefused):
        resume(conn, run_id)
    outcome = "performed" if sent else "not_observed"
    if not sent:
        # This very process was the sender, and it still exists.
        with pytest.raises(RecoveryRefused, match="still exists"):
            reconcile(conn, run_id, action_tools(conn))
        sender_left(conn, action_id, 14)
        with pytest.raises(RecoveryRefused, match="in 1 minutes"):
            reconcile(conn, run_id, action_tools(conn))
        assert status(conn, action_id) == ("used", "uncertain")
        sender_left(conn, action_id, 15)
    assert reconcile(conn, run_id, action_tools(conn)) == outcome
    with pytest.raises(RecoveryRefused):
        reconcile(conn, run_id, action_tools(conn))
    assert status(conn, action_id) == ("used", outcome)
    state = step(conn, run_id)
    assert state.status == "succeeded"
    assert ("comment_id" in state.output["done"]) is sent
    assert written(conn, run_id) == int(sent)


def test_a_write_found_after_its_run_ended_is_recorded(conn, paused) -> None:
    """Not observed, the run went on and ended, and then it arrived."""
    run_id, action_id = paused
    approve(conn, action_id)
    action = uncertain(conn, run_id, sent=False).pending.action
    sender_left(conn, action_id, 15)
    assert reconcile(conn, run_id, action_tools(conn)) == "not_observed"
    ended = step(conn, run_id)
    assert ended.status == "succeeded"
    assert run_id in dict(unknown_writes(conn))
    key = str(action_id)
    assert recheck(conn, run_id, action_tools(conn)) == {key: False}
    assert status(conn, action_id) == ("used", "not_observed")

    PostgresEffects(conn).add(action)  # it arrives late
    assert recheck(conn, run_id, action_tools(conn)) == {key: True}
    assert status(conn, action_id) == ("used", "performed")
    assert history(conn, action_id) == [
        ("sending", "running"),
        ("uncertain", "interrupted"),
        ("sender_gone", "interrupted"),
        ("not_seen", "interrupted"),
        ("not_observed", "interrupted"),
        ("not_seen", "succeeded"),
        ("performed", "succeeded"),
    ]
    # What the run itself knew and did is not rewritten.
    assert PostgresRunStore(conn).load(run_id) == ended
    assert run_id not in dict(unknown_writes(conn))
    with pytest.raises(RecoveryRefused, match="no write"):
        recheck(conn, run_id, action_tools(conn))
    with pytest.raises(psycopg.Error):
        conn.execute("delete from action_history")
    with pytest.raises(psycopg.Error):
        conn.execute("update action_history set event = 'not_seen'")


def test_a_run_ended_while_unknown_can_be_checked_later(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    uncertain(conn, run_id, sent=True)
    with pytest.raises(RecoveryRefused, match="reconcile"):
        recheck(conn, run_id, action_tools(conn))
    recover.queue.fail(conn, run_id)
    assert status(conn, action_id) == ("used", "uncertain")
    assert all(recheck(conn, run_id, action_tools(conn)).values())
    assert history(conn, action_id)[-1] == ("performed", "failed")


def test_an_error_while_sending_leaves_the_write_unknown(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    claim = claim_next(conn, "test", SCOPE, PIN)
    store = PostgresRunStore(conn, claim)

    def broken(state):
        raise RuntimeError("a bug")

    store.confirm_send = broken
    with pytest.raises(RuntimeError):
        Engine(ScriptedModel(), store, tools=action_tools(conn)).run(run_id)
    assert PostgresRunStore(conn).load(run_id).status == "failed"
    assert status(conn, action_id) == ("used", "uncertain")


def test_permission_to_send_lapses_by_the_database_clock(
    conn, paused, monkeypatch
) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    monkeypatch.setattr(approval_rules, "SEND_WITHIN", timedelta(0))
    state = step(conn, run_id)
    assert "not_sent" in state.output["done"]
    assert status(conn, action_id) == ("used", "not_sent")
    assert written(conn, run_id) == 0


def test_the_database_refuses_to_settle_too_early(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    uncertain(conn, run_id, sent=False)
    settle = (
        "update action_records set status = 'not_observed', result = '{}', "
        "settled_at = now() where action_id = %s"
    )
    for minutes in (None, 14):
        if minutes:
            sender_left(conn, action_id, minutes)
        with pytest.raises(psycopg.Error, match="could still arrive"):
            conn.execute(settle, (action_id,))
    for change in (
        "sender = null",
        "sender_gone_at = now() - interval '1 day'",
        "sender_gone_at = null",
    ):
        with pytest.raises(psycopg.Error):
            conn.execute(
                f"update action_records set {change} where action_id = %s",
                (action_id,),
            )
    assert status(conn, action_id) == ("used", "uncertain")


def test_reconcile_needs_tools_of_the_same_place(conn, paused) -> None:
    run_id, action_id = paused
    approve(conn, action_id)
    uncertain(conn, run_id, sent=True)
    with pytest.raises(RecoveryRefused, match="do not reach"):
        reconcile(conn, run_id, scripted_tools())
    assert reconcile(conn, run_id, action_tools(conn)) == "performed"
    step(conn, run_id)


# --- Real processes, really killed ------------------------------------------------


@pytest.fixture
def approved_run(conn, paused):
    run_id, action_id = paused
    approve(conn, action_id)
    return run_id, action_id


@pytest.mark.parametrize("moment", ["before-write", "after-write"])
def test_killed_around_the_write(
    worker,  # noqa: F811
    database,
    conn,
    approved_run,
    moment,
    capsys,
) -> None:
    run_id, action_id = approved_run
    sent = moment == "after-write"
    first = worker("--actions", moment)
    first.wait_for("PAUSED during a write")
    assert status(conn, action_id) == ("used", "sending")
    assert first.stop(signal.SIGKILL) == -signal.SIGKILL
    assert written(conn, run_id) == int(sent)

    # A restarted worker does not touch it.
    second = worker("--actions", "run")
    other = queue_lab_action(conn)
    second.wait_for("MODEL clerk 0")
    assert second.stop(signal.SIGTERM) == 0, second.log()
    assert "WRITE" not in second.said
    assert PostgresRunStore(conn).load(other).status == "awaiting_approval"

    def command(*arguments):
        code = recover.main(arguments, database, action_tools)
        return code, "".join(capsys.readouterr())

    assert command("reconcile", run_id)[0] == 1  # still held by its worker
    assert command("interrupt", run_id, "--force")[0] == 0
    assert "use `reconcile`" in command("list")[1]
    assert command("resume", run_id)[0] == 1
    if not sent:
        code, text = command("reconcile", run_id)
        assert (code, "its process is gone" in text) == (1, True)
        assert history(conn, action_id)[-2:] == [
            ("sender_gone", "interrupted"),
            ("not_seen", "interrupted"),
        ]
        assert command("reconcile", run_id)[0] == 1
        sender_left(conn, action_id, 15)
    code, text = command("reconcile", run_id)
    assert (code, "it happened" in text) == (0, sent)
    assert ("does not prove" in text) is not sent

    third = worker("--actions", "run")
    third.wait_for("MODEL clerk 1")
    assert third.stop(signal.SIGTERM) == 0, third.log()
    assert "WRITE" not in third.said
    state = PostgresRunStore(conn).load(run_id)
    assert (state.status, written(conn, run_id)) == ("succeeded", int(sent))


def suspended(worker, moment):  # noqa: F811
    """A real worker process, really stopped."""
    asleep = worker("--actions", moment)
    asleep.wait_for("SUSPENDED")
    until = time.monotonic() + 10
    while time.monotonic() < until:
        state = subprocess.run(
            ["/bin/ps", "-o", "state=", "-p", str(asleep.process.pid)],
            capture_output=True,
            text=True,
        ).stdout
        if state.startswith("T"):
            return asleep
        time.sleep(0.05)
    raise AssertionError("the worker was not suspended")


def wake(asleep):
    asleep.process.send_signal(signal.SIGCONT)
    assert asleep.stop(signal.SIGTERM) == 0, asleep.log()
    assert "was taken from this worker" in asleep.log()


def test_suspended_before_the_last_check(
    worker,  # noqa: F811
    conn,
    approved_run,
) -> None:
    run_id, action_id = approved_run
    asleep = suspended(worker, "suspend-before-check")
    interrupt(conn, run_id, force=True)
    for _ in range(2):
        with pytest.raises(RecoveryRefused, match="still exists"):
            reconcile(conn, run_id, action_tools(conn))
    assert status(conn, action_id) == ("used", "uncertain")

    wake(asleep)
    assert written(conn, run_id) == 0  # it woke up and did not send
    assert status(conn, action_id) == ("used", "not_sent")
    assert reconcile(conn, run_id, action_tools(conn)) == "not_sent"
    state = step(conn, run_id)
    assert "not_sent" in state.output["done"]
    assert written(conn, run_id) == 0


@pytest.mark.parametrize("ended", [False, True], ids=["open", "ended"])
def test_suspended_after_the_last_check(
    worker,  # noqa: F811
    conn,
    approved_run,
    ended,
) -> None:
    """The one gap that cannot be closed: it still sends when it wakes up. But
    nobody could settle the write before, and it is recorded.
    """
    run_id, action_id = approved_run
    asleep = suspended(worker, "suspend-after-check")
    interrupt(conn, run_id, force=True)
    with pytest.raises(RecoveryRefused, match="still exists"):
        reconcile(conn, run_id, action_tools(conn))
    if ended:
        recover.queue.fail(conn, run_id)
    assert (status(conn, action_id), written(conn, run_id)) == (
        ("used", "uncertain"),
        0,
    )

    wake(asleep)
    assert written(conn, run_id) == 1
    assert status(conn, action_id) == ("used", "performed")
    run_status = "failed" if ended else "interrupted"
    assert history(conn, action_id)[-1] == ("performed", run_status)
    if ended:
        assert PostgresRunStore(conn).load(run_id).status == "failed"
    else:
        assert reconcile(conn, run_id, action_tools(conn)) == "performed"
        assert step(conn, run_id).status == "succeeded"
    assert written(conn, run_id) == 1


def test_a_worker_that_lost_the_run_still_records_its_write(
    conn, other, approved_run
) -> None:
    """It was slow, not dead. It cannot save the run, only what it knows."""
    run_id, action_id = approved_run
    tools = action_tools(conn)
    for writer in tools._writers.values():
        send = writer.write

        def write(action, seconds, send=send):
            send(action, seconds)
            interrupt(other, run_id, force=True)

        writer.write = write
    claim = claim_next(conn, "test", SCOPE, PIN)
    store = PostgresRunStore(conn, claim)
    with pytest.raises(ClaimLost):
        Engine(ScriptedModel(), store, tools=tools).run(run_id)
    assert status(conn, action_id) == ("used", "performed")
    assert reconcile(conn, run_id, action_tools(conn)) == "performed"
    assert step(conn, run_id).status == "succeeded"
    assert written(conn, run_id) == 1


# --- Through the API --------------------------------------------------------------


@pytest.fixture
def api(database, monkeypatch):
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    for module in (routes, approvals_api):
        monkeypatch.setattr(module, "database_settings", lambda: database)
    return TestClient(
        create_app(developer=False),
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


def test_the_owner_decides_through_the_api(api, conn, paused) -> None:
    run_id, action_id = paused
    assert api.get(f"/runs/{run_id}").json()["status"] == "awaiting_approval"
    (seen,) = api.get(f"/runs/{run_id}/approvals").json()["approvals"]
    assert seen == api.get(f"/approvals/{action_id}").json()
    assert (seen["status"], seen["mode"], seen["repository"]) == (
        "pending",
        "sandbox",
        SCOPE.resource,
    )
    assert f"praxis-action:{action_id}" in seen["arguments"]["body"]
    path = f"/approvals/{action_id}/decision"
    good = {
        "decision": "approve",
        "expected_action_sha256": seen["action_sha256"],
    }
    wrong = api.post(path, json={**good, "expected_action_sha256": "0" * 64})
    assert (wrong.status_code, wrong.json()["error"]) == (
        409,
        "action_does_not_match",
    )
    for bad in ({**good, "decision": "maybe"}, {**good, "x": 1}, {}):
        assert api.post(path, json=bad).status_code == 422
    assert api.post(path, json=good).json()["status"] == "approved"
    again = api.post(path, json=good)
    assert (again.status_code, again.json()) == (
        409,
        {"error": "already_decided", "approval_status": "approved"},
    )
    step(conn, run_id)
    done = api.get(f"/approvals/{action_id}").json()
    assert (done["status"], done["outcome"]) == ("used", "performed")
    assert [h["event"] for h in done["history"]] == ["sending", "performed"]
    assert "pid" not in json.dumps(done)
    events = api.get(f"/runs/{run_id}/events").json()["events"]
    requested = next(e for e in events if e["type"] == "approval_requested")
    assert requested["details"]["action_id"] == str(action_id)
    assert "blocked" not in json.dumps(events)


def test_unknown_approvals_and_no_token(api, conn) -> None:
    for path in (
        f"/approvals/{uuid4()}",
        "/approvals/x",
        f"/runs/{uuid4()}/approvals",
    ):
        assert api.get(path).status_code == 404
    plain = queue_lab_run(conn)
    assert api.get(f"/runs/{plain}/approvals").json()["approvals"] == []
    api.headers.pop("Authorization")
    refused = api.post(f"/approvals/{uuid4()}/decision", json={})
    assert refused.status_code == 401


# --- The migration ----------------------------------------------------------------


def test_upgrade_keeps_existing_runs(database) -> None:
    """From 0005, with a finished and an interrupted run already saved."""
    files = read_migrations()
    settings = database.model_copy(update={"schema_name": new_schema_name()})
    with connect(settings) as conn:
        create_test_schema(conn, settings.schema_name)
        try:
            migrate(conn, settings.schema_name, files[:5])
            finished, stopped = queue_lab_run(conn), queue_lab_run(conn)
            claim = claim_next(conn, "old", SCOPE, PIN)
            store = PostgresRunStore(conn, claim)
            Engine(ScriptedModel(), store, tools=scripted_tools()).run(finished)
            claim_next(conn, "old", SCOPE, PIN)
            interrupt(conn, stopped, force=True)

            def saved():
                return conn.execute(
                    "select r::text, (select string_agg(e::text, '|' order "
                    "by e.sequence) from run_events e where e.run_id = r.id) "
                    "from runs r order by r.id"
                ).fetchall()

            before = saved()
            assert migrate(conn, settings.schema_name) == [
                file.name for file in files[5:]
            ]
            assert migrate(conn, settings.schema_name) == []
            # Nothing changed; 0008 adds the owner as the last column.
            assert saved() == [
                (row.removesuffix(")") + ",local-api-token)", events)
                for row, events in before
            ]
            resume(conn, stopped)
            claim = claim_next(conn, "new", SCOPE, PIN)
            store = PostgresRunStore(conn, claim)
            state = Engine(
                ScriptedModel(), store, tools=scripted_tools()
            ).run(stopped)
            assert state.status == "succeeded"
        finally:
            drop_test_schema(conn, settings.schema_name)


def test_upgrade_keeps_known_and_unknown_outcomes(database) -> None:
    """From 0006, with two writes recorded there."""
    files = read_migrations()
    settings = database.model_copy(update={"schema_name": new_schema_name()})
    with connect(settings) as conn:
        create_test_schema(conn, settings.schema_name)
        try:
            migrate(conn, settings.schema_name, files[:6])
            keys = []
            for outcome in ("performed", "uncertain"):
                run_id, key = UUID(queue_lab_action(conn)), uuid4()
                conn.execute(
                    "with a as (select json_build_object('action_id', %s::text, "
                    "'run_id', %s::text, 'expires_at', now() + interval '1 day')"
                    "::text as text) insert into approvals "
                    "(action_id, run_id, action, action_sha256, expires_at) "
                    "select %s, %s, text::json, "
                    "encode(sha256(convert_to(text, 'UTF8')), 'hex'), "
                    "(text::json ->> 'expires_at')::timestamptz from a",
                    (str(key), str(run_id), key, run_id),
                )
                for change in (
                    "status = 'approved', decided_at = now(), decided_by = 'x'",
                    "status = 'used', used_at = now()",
                ):
                    conn.execute(
                        f"update approvals set {change} where action_id = %s",
                        (key,),
                    )
                conn.execute(
                    "insert into action_records (action_id) values (%s)", (key,)
                )
                settled = (
                    ", result = '{}', settled_at = now()"
                    if outcome == "performed"
                    else ""
                )
                conn.execute(
                    f"update action_records set status = %s{settled} "
                    "where action_id = %s",
                    (outcome, key),
                )
                keys.append(key)
            query = (
                "select status, result::text, settled_at, started_at "
                "from action_records where action_id = any(%s) order by 1"
            )
            before = conn.execute(query, (keys,)).fetchall()
            assert migrate(conn, settings.schema_name) == [
                file.name for file in files[6:]
            ]
            assert conn.execute(query, (keys,)).fetchall() == before
            events = conn.execute(
                "select event from action_history order by event"
            ).fetchall()
            assert events == [("performed",), ("uncertain",)]
            # Its sender is not known, so it can never count as gone.
            with pytest.raises(psycopg.Error, match="marked as gone"):
                conn.execute(
                    "update action_records set sender_gone_at = now() "
                    "where status = 'uncertain'"
                )
        finally:
            drop_test_schema(conn, settings.schema_name)
