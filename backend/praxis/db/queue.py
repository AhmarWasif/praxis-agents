"""The job queue: claiming work, and an operator's recovery of stuck runs.

Locks are always taken on the job first and the run second.
"""

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg

from praxis import processes
from praxis.db.actions import settle_record
from praxis.db.connection import store_errors
from praxis.db.store import (
    Claim,
    PostgresRunStore,
    close_job,
    enqueue,
    write_state,
)
from praxis.runtime import recovery
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.state import (
    ModelPin,
    ProposedAction,
    RunState,
    ToolScope,
)
from praxis.tools.dispatcher import ToolDispatcher

# Longer than one model call or wait may take, so a healthy worker is not
# mistaken for a dead one.
QUIET_FOR = timedelta(minutes=15)
LOOK_SECONDS = 10.0


def claim_next(
    conn: psycopg.Connection, worker: str, scope: ToolScope, pin: ModelPin
) -> Claim | None:
    """Take the oldest waiting job this worker is able to run, if any.

    A run pinned to another tool scope or other model settings is left in the
    queue, untouched, for a worker that matches it.

    One statement, committed at once. ``skip locked`` makes a second worker
    take the next job rather than wait for this one.
    """
    with store_errors():
        row = conn.execute(
            "update jobs set status = 'claimed', claimed_by = %s, "
            "claim_token = gen_random_uuid(), claimed_at = clock_timestamp() "
            "where id = (select j.id from jobs j join runs r on r.id = j.run_id "
            "where j.status = 'queued' "
            "and r.tool_mode = %s and r.tool_resource = %s "
            # Both sides are ModelPin JSON, and `json` keeps text exactly.
            "and r.model_pin::text = %s "
            "order by j.id limit 1 for update of j skip locked) "
            "returning run_id, claim_token",
            (worker, scope.mode, scope.resource, pin.model_dump_json()),
        ).fetchone()
    return Claim(str(row[0]), row[1]) if row else None


@dataclass(frozen=True)
class UnfinishedRun:
    run_id: str
    status: str
    job: str | None  # "queued", "claimed", or None: waiting for an operator
    worker: str | None
    quiet: timedelta  # since the last save or claim
    model_pin: ModelPin
    scope: ToolScope | None


def unfinished(conn: psycopg.Connection) -> list[UnfinishedRun]:
    """Every run that has not ended, oldest first. Changes nothing."""
    with store_errors():
        rows = conn.execute(
            "select r.id, r.status, j.status, j.claimed_by, "
            "clock_timestamp() - greatest(r.updated_at, j.claimed_at), "
            "r.model_pin::text, r.tool_mode, r.tool_resource "
            "from runs r left join jobs j on j.run_id = r.id "
            "and j.status in ('queued', 'claimed') "
            "where r.status not in ('succeeded', 'failed') "
            "order by r.created_at, r.id"
        ).fetchall()
    return [
        UnfinishedRun(
            str(run_id),
            status,
            job,
            worker,
            quiet,
            ModelPin.model_validate_json(pin),
            ToolScope(mode=mode, resource=resource) if mode else None,
        )
        for run_id, status, job, worker, quiet, pin, mode, resource in rows
    ]


def interrupt(
    conn: psycopg.Connection, run_id: str, *, force: bool = False
) -> RunState:
    """Revoke the worker's claim and mark the run interrupted.

    Refused if the worker saved or claimed recently, unless forced. A worker
    that is alive after all can no longer save anything.
    """
    key = _uuid(run_id)
    with store_errors(), conn.transaction():
        job = conn.execute(
            "select id from jobs where run_id = %s and status = 'claimed' "
            "for update",
            (key,),
        ).fetchone()
        if job is None:
            raise RecoveryRefused("no worker holds this run")
        # A new statement, so it sees a save we may just have waited for.
        (quiet,) = conn.execute(
            "select clock_timestamp() - greatest(r.updated_at, j.claimed_at) "
            "from jobs j join runs r on r.id = j.run_id "
            "where j.id = %s for update of r",
            (job[0],),
        ).fetchone()
        if quiet < QUIET_FOR and not force:
            raise RecoveryRefused(
                f"its worker was active {quiet.total_seconds():.0f} s ago"
            )
        state, event = recovery.interrupt(PostgresRunStore(conn).load(run_id))
        write_state(conn, state, [event])
        close_job(conn, job[0], "abandoned")
    return state


def resume(conn: psycopg.Connection, run_id: str) -> None:
    """Queue an interrupted run again. A worker continues it later."""
    with store_errors(), conn.transaction():
        recovery.check_resumable(_lock_idle_run(conn, run_id))
        enqueue(conn, run_id)


def reconcile(
    conn: psycopg.Connection, run_id: str, tools: ToolDispatcher
) -> str:
    """Settle an uncertain write, if that is possible, and queue the run again.

    Returns the outcome. Nothing is ever sent. Raises ``RecoveryRefused`` while
    the write is absent but could still arrive; there is no way around that.
    """
    key = _uuid(run_id)
    try:
        seen = PostgresRunStore(conn).load(run_id)
    except KeyError:
        raise RecoveryRefused("no such run") from None
    action = recovery.uncertain_action(seen).action
    # In this order: absent only counts if we looked after the waiting time.
    doubt = _why_it_could_arrive(conn, UUID(action.action_id))
    found = None
    if _report(conn, action) is None:
        found = _look(conn, action, tools)
    with store_errors(), conn.transaction():
        state = _lock_idle_run(conn, run_id)
        if recovery.uncertain_action(state).action != action:
            raise RecoveryRefused("the run changed meanwhile; look again")
        report = _report(conn, action)
        if report or found is not None or doubt is None:
            state, event = recovery.reconcile(
                state,
                report=report,
                found=found,
                sender_gone_for=None if doubt else recovery.SETTLED_AFTER,
            )
            write_state(conn, state, [event])
            enqueue(conn, str(key))
            return event.details["outcome"]
    raise RecoveryRefused(
        f"the write is not there, but it could still arrive: {doubt}. "
        "Nothing was settled"
    )


def recheck(
    conn: psycopg.Connection, run_id: str, tools: ToolDispatcher
) -> dict[str, bool]:
    """Look again for writes that this run left unknown. Changes only their
    records, never the run. Returns for each action whether it was found.
    """
    key = _uuid(run_id)
    try:
        state = PostgresRunStore(conn).load(run_id)
    except KeyError:
        raise RecoveryRefused("no such run") from None
    if state.pending and state.pending.status == "sending":
        raise RecoveryRefused("this run has not ended; use `reconcile`")
    with store_errors():
        rows = conn.execute(
            "select a.action::text from approvals a "
            "join action_records x on x.action_id = a.action_id "
            "where a.run_id = %s and x.status in ('uncertain', 'not_observed') "
            "order by x.started_at",
            (key,),
        ).fetchall()
    if not rows:
        raise RecoveryRefused("this run has no write with an unknown outcome")
    seen = {}
    for (text,) in rows:
        action = ProposedAction.model_validate_json(text)
        found = _look(conn, action, tools)
        if found is not None:
            with store_errors(), conn.transaction():
                settle_record(
                    conn, UUID(action.action_id), "performed", found
                )
        seen[action.action_id] = found is not None
    return seen


def unknown_writes(conn: psycopg.Connection) -> list[tuple[str, int]]:
    """Runs without a pending write that left some with unknown outcome."""
    with store_errors():
        rows = conn.execute(
            "select r.id::text, count(*) from runs r "
            "join approvals a on a.run_id = r.id "
            "join action_records x on x.action_id = a.action_id "
            "where x.status = 'not_observed' "
            "or (x.status = 'uncertain' and r.status = 'failed') "
            "group by r.id order by min(x.started_at)"
        ).fetchall()
    return [(row[0], row[1]) for row in rows]


def _look(
    conn: psycopg.Connection, action: ProposedAction, tools: ToolDispatcher
) -> dict[str, Any] | None:
    """Read only. That nothing was seen is kept in the action's history."""
    writer = tools.writer_for(action)
    if writer is None:
        raise RecoveryRefused(
            "this server's tools do not reach the place the run wrote to"
        )
    try:
        found = writer.find(action, LOOK_SECONDS)
    except Exception as error:
        raise RecoveryRefused(
            f"could not look ({type(error).__name__}); nothing was changed"
        ) from None
    if found is None:
        with store_errors():
            conn.execute(
                "insert into action_history (action_id, event, run_status) "
                "select a.action_id, 'not_seen', r.status from approvals a "
                "join runs r on r.id = a.run_id where a.action_id = %s",
                (UUID(action.action_id),),
            )
    return found


def _report(
    conn: psycopg.Connection, action: ProposedAction
) -> tuple[str, dict[str, Any]] | None:
    """What the worker itself recorded about its write, if anything."""
    with store_errors():
        row = conn.execute(
            "select status, result from action_records where action_id = %s "
            "and settled_at is not null",
            (UUID(action.action_id),),
        ).fetchone()
    return row and (row[0], row[1])


def _why_it_could_arrive(
    conn: psycopg.Connection, action_id: UUID
) -> str | None:
    """``None`` once the sending process has been gone for long enough."""
    with store_errors(), conn.transaction():
        sender, gone_for = conn.execute(
            "select sender, clock_timestamp() - sender_gone_at "
            "from action_records where action_id = %s for update",
            (action_id,),
        ).fetchone()
        if gone_for is None:
            gone = processes.is_gone(sender)
            if gone is None:
                return (
                    "it cannot be checked from here whether the process that "
                    "was sending is gone (another computer, or not macOS)"
                )
            if not gone:
                return (
                    f"the process that was sending (pid {sender['pid']}) still "
                    "exists, perhaps suspended. End it, or let it go on"
                )
            conn.execute(
                "update action_records set sender_gone_at = clock_timestamp() "
                "where action_id = %s and status = 'uncertain'",
                (action_id,),
            )
            gone_for = timedelta(0)
    if gone_for < recovery.SETTLED_AFTER:
        left = (recovery.SETTLED_AFTER - gone_for).total_seconds()
        return (
            "its process is gone, but a request may still be on its way. Look "
            f"again in {math.ceil(left / 60)} minutes"
        )
    return None


def fail(conn: psycopg.Connection, run_id: str) -> RunState:
    """End an interrupted run."""
    with store_errors(), conn.transaction():
        state, event = recovery.abandon(_lock_idle_run(conn, run_id))
        write_state(conn, state, [event])
    return state


def _lock_idle_run(conn: psycopg.Connection, run_id: str) -> RunState:
    """Lock a run that has no active job, so only one operator acts on it."""
    key = _uuid(run_id)
    conn.execute("select 1 from runs where id = %s for update", (key,))
    active = conn.execute(
        "select status from jobs where run_id = %s "
        "and status in ('queued', 'claimed')",
        (key,),
    ).fetchone()
    if active:
        raise RecoveryRefused(f"the run already has a {active[0]} job")
    try:
        return PostgresRunStore(conn).load(run_id)
    except KeyError:
        raise RecoveryRefused("no such run") from None


def _uuid(run_id: str) -> UUID:
    try:
        return UUID(run_id)
    except ValueError:
        raise RecoveryRefused("no such run") from None
