"""Design tasks: a worker's side, and an operator's.

A task is claimed once. Inside that claim, the healthy worker may repeat a
failed or refused call within the task's budget. After a crash nothing is
repeated or resumed: an operator ends the task, and the owner may ask for a new
one. Migration 0003 refuses any other way.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg

from praxis.db.connection import store_errors
from praxis.db.designs import (
    append_event,
    insert_brief,
    load_brief,
    load_events,
    load_task,
)
from praxis.db.projects import (
    PostgresProjectStore,
    lock_project,
    sources_by_id,
)
from praxis.db.queue import QUIET_FOR
from praxis.db.store import close_job
from praxis.db.versions import insert_version, load_base
from praxis.design.brief import Brief, ConfirmedBrief, confirm
from praxis.design.calls import Attempt
from praxis.design.compile import WorkflowDraft
from praxis.design.edits import OwnerEdit, build_edit, previous_review
from praxis.design.readiness import Design
from praxis.design.review import Reviewed
from praxis.design.tasks import ACTIVE, DesignTask, TaskStatus
from praxis.intake.sources import SourceSet
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.state import ModelPin
from praxis.runtime.store import ClaimLost


@dataclass(frozen=True)
class DesignClaim:
    """A worker's right to write to one task, until the token is revoked."""

    task_id: UUID
    project_id: UUID
    token: UUID


def claim_design(
    conn: psycopg.Connection,
    worker: str,
    pin: ModelPin,
    constraints_sha256: str | None = None,
) -> DesignClaim | None:
    """Take the oldest waiting task with this worker's model settings, if any.

    A workflow design also needs a worker with the same tools and limits, or it
    would pay for a design that could not be approved.

    Works like ``queue.claim_next``. A task that has ended is never waiting.
    """
    with store_errors(), conn.transaction():
        row = conn.execute(
            "update jobs set status = 'claimed', claimed_by = %s, "
            "claim_token = gen_random_uuid(), claimed_at = clock_timestamp() "
            "where id = (select j.id from jobs j "
            "join design_tasks t on t.id = j.design_task_id "
            "where j.status = 'queued' and t.status = 'queued' "
            "and t.model_pin::text = %s "
            "and (t.constraints_sha256 is null "
            "or t.constraints_sha256 = %s::text) "
            "order by j.id limit 1 for update of j skip locked) "
            "returning design_task_id, claim_token",
            (worker, pin.model_dump_json(), constraints_sha256),
        ).fetchone()
        if row is None:
            return None
        task_id, token = row
        (project_id,) = conn.execute(
            "update design_tasks set status = 'running' where id = %s "
            "returning project_id",
            (task_id,),
        ).fetchone()
        append_event(conn, task_id, "started")
    return DesignClaim(task_id, project_id, token)


class ClaimedTask:
    """Everything the owner of a claim may do with its task.

    Every save checks the claim under a lock on the job, and raises
    ``ClaimLost`` if it was revoked. Then nothing was saved.
    """

    def __init__(self, conn: psycopg.Connection, claim: DesignClaim) -> None:
        self._conn = conn
        self._claim = claim

    def load(self) -> tuple[DesignTask, str, SourceSet]:
        """The task, the objective, and exactly the task's own documents."""
        with store_errors():
            task = load_task(self._conn, self._claim.task_id)
            sources = sources_by_id(
                self._conn, task.project_id, task.source_set_id
            )
        project = PostgresProjectStore(self._conn).project(task.project_id)
        return task, project.objective, sources.documents

    def confirmed_brief(
        self, task: DesignTask, sources: SourceSet
    ) -> ConfirmedBrief:
        """The brief a workflow design was asked for, checked again."""
        with store_errors():
            stored = load_brief(self._conn, task.context.brief_id)
        return confirm(
            stored.brief,
            task.context.brief_sha256,
            sources=sources,
            at=stored.confirmed_at,
        )

    def owner_edit(
        self, task: DesignTask, confirmed: ConfirmedBrief
    ) -> tuple[WorkflowDraft, OwnerEdit, Reviewed | None]:
        """The stored edit, built again exactly as when it was sent, and the
        review whose objections it must answer.
        """
        context = task.context
        with store_errors():
            base, raised_in = load_base(self._conn, context.base_version_id)
        draft, edit = build_edit(
            context.edit,
            base,
            raised_in,
            confirmed,
            catalog=context.catalog,
            caps=context.caps,
        )
        return draft, edit, previous_review(edit, raised_in)

    def call_started(self, call: int, details: dict[str, Any]) -> None:
        self._record("call_started", call, details)

    def call_ended(self, call: int, details: dict[str, Any]) -> None:
        self._record("call_ended", call, details)

    def succeed(self, brief: Brief, attempts: Sequence[Attempt]) -> None:
        """Save the brief and end the task, both or neither."""
        with store_errors(), self._conn.transaction():
            lock_project(self._conn, self._claim.project_id)
            job_id = self._own_job()
            task = load_task(self._conn, self._claim.task_id)
            insert_brief(
                self._conn,
                brief,
                project_id=task.project_id,
                source_set_id=task.source_set_id,
                task_id=task.id,
            )
            self._end(job_id, "succeeded", attempts=attempts)

    def succeed_with_version(self, design: Design) -> None:
        """Save the version and its review and end the task, all or nothing.

        A version is not necessarily a good one: see ``readiness``.
        """
        with store_errors(), self._conn.transaction():
            lock_project(self._conn, self._claim.project_id)
            job_id = self._own_job()
            task = load_task(self._conn, self._claim.task_id)
            insert_version(self._conn, design, task)
            self._end(job_id, "succeeded", attempts=design.attempts)

    def fail(self, code: str, attempts: Sequence[Attempt] = ()) -> None:
        with store_errors(), self._conn.transaction():
            self._end(self._own_job(), "failed", code, attempts)

    def _record(self, type_: str, call: int, details: dict[str, Any]) -> None:
        with store_errors(), self._conn.transaction():
            self._own_job()
            append_event(
                self._conn, self._claim.task_id, type_, details, call
            )

    def _own_job(self) -> int:
        """Locked until commit, so the claim cannot be revoked meanwhile."""
        row = self._conn.execute(
            "select id from jobs where design_task_id = %s "
            "and claim_token = %s and status = 'claimed' for update",
            (self._claim.task_id, self._claim.token),
        ).fetchone()
        if row is None:
            raise ClaimLost("this worker no longer owns the design task")
        return row[0]

    def _end(
        self,
        job_id: int,
        status: TaskStatus,
        code: str | None = None,
        attempts: Sequence[Attempt] = (),
    ) -> None:
        details = {"code": code} if code else {}
        text = json.dumps([a.model_dump(mode="json") for a in attempts])
        _end_task(self._conn, self._claim.task_id, status, details, code, text)
        close_job(self._conn, job_id, "done")


def _end_task(
    conn: psycopg.Connection,
    task_id: UUID,
    status: TaskStatus,
    details: dict[str, Any],
    code: str | None = None,
    attempts: str | None = None,
) -> None:
    append_event(conn, task_id, status, details)  # refused once it has ended
    conn.execute(
        "update design_tasks set status = %s, failure_code = %s, "
        "attempts = %s, ended_at = clock_timestamp() where id = %s",
        (status, code, attempts, task_id),
    )


# --- For an operator -----------------------------------------------------------


@dataclass(frozen=True)
class UnfinishedDesign:
    task_id: UUID
    status: str
    worker: str | None
    quiet: timedelta  # since the last thing recorded
    model_pin: ModelPin


def unfinished_designs(conn: psycopg.Connection) -> list[UnfinishedDesign]:
    """Every task that has not ended, oldest first. Changes nothing."""
    with store_errors():
        rows = conn.execute(
            "select t.id, t.status, j.claimed_by, "
            "clock_timestamp() - (select max(e.at) from design_task_events e "
            "where e.task_id = t.id), t.model_pin::text "
            "from design_tasks t join jobs j on j.design_task_id = t.id "
            "where t.status in ('queued', 'running') "
            "order by t.created_at, t.id"
        ).fetchall()
    return [
        UnfinishedDesign(*row[:4], ModelPin.model_validate_json(row[4]))
        for row in rows
    ]


def interrupt_design(
    conn: psycopg.Connection, task_id: str, *, force: bool = False
) -> None:
    """Take a task from its worker, or out of the queue, and end it for good.

    Adds nothing to its usage: a call without a recorded end already counts at
    its estimate. Refused if the worker was active recently, unless forced.
    """
    try:
        key = UUID(task_id)
    except ValueError:
        raise RecoveryRefused("no such design task") from None
    with store_errors(), conn.transaction():
        row = conn.execute(
            "select project_id from design_tasks where id = %s", (key,)
        ).fetchone()
        if row is None:
            raise RecoveryRefused("no such design task")
        lock_project(conn, row[0])
        (job_id,) = conn.execute(
            "select id from jobs where design_task_id = %s for update", (key,)
        ).fetchone()
        # New statements, so they see a save we may just have waited for.
        task, events = load_task(conn, key), load_events(conn, key)
        if task.status not in ACTIVE:
            raise RecoveryRefused(f"the design task has already {_said(task)}")
        details = {"during": "queue"}
        if task.status == "running":
            (quiet,) = conn.execute(
                "select clock_timestamp() - %s", (events[-1].at,)
            ).fetchone()
            if quiet < QUIET_FOR and not force:
                raise RecoveryRefused(
                    f"its worker was active {quiet.total_seconds():.0f} s ago"
                )
            in_call = events[-1].type == "call_started"
            details = {"during": "model_call" if in_call else "between_calls"}
        _end_task(conn, key, "interrupted", details)
        # The queue's own rule: every job that left the queue has a token.
        conn.execute(
            "update jobs set status = 'abandoned', "
            "claim_token = coalesce(claim_token, gen_random_uuid()), "
            "finished_at = clock_timestamp() where id = %s",
            (job_id,),
        )


def _said(task: DesignTask) -> str:
    return {"interrupted": "been interrupted"}.get(task.status, task.status)
