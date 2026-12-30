"""Design tasks and briefs on PostgreSQL: what the API asks for and reads.

Changes lock the project first, like those in ``projects.py``. Locks are always
taken in this order: project, job, task.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

import psycopg

from praxis.db.connection import store_errors
from praxis.db.projects import (
    StaleSources,
    UnknownProject,
    current_sources,
    lock_project,
    refuse_during_design,
    sources_by_id,
)
from praxis.design.brief import (
    Brief,
    OwnerDecision,
    canonical_json,
    confirm,
    content_sha256,
)
from praxis.design.calls import DesignBudget
from praxis.design.compile import constraints_data
from praxis.design.edits import WorkflowEdit
from praxis.design.readiness import RefinementBudget
from praxis.design.tasks import (
    DesignContext,
    DesignTask,
    StoredBrief,
    TaskEvent,
    TaskEventType,
    TaskKind,
    check_current,
    check_new_extraction,
    next_revision,
)
from praxis.intake.sources import SourceSet
from praxis.runtime.state import ModelPin
from praxis.runtime.store import StoreError
from praxis.workflow.tools import ToolDeclaration
from praxis.workflow.validation import PlatformCaps


class UnknownTask(KeyError):
    pass


class UnknownBrief(KeyError):
    pass


@dataclass(frozen=True)
class BriefContext:
    """A brief with what is needed to say whether it still counts."""

    stored: StoredBrief
    latest: StoredBrief
    own_sources: SourceSet  # that it was made from
    current_sources: SourceSet


class DesignStore(Protocol):
    def request_extraction(
        self,
        project_id: UUID,
        *,
        sources_revision: int,
        last_task_id: UUID | None,
        discard_decisions: bool,
        pin: ModelPin,
        budget: DesignBudget,
    ) -> DesignTask: ...

    def task(self, task_id: UUID) -> tuple[DesignTask, UUID | None]: ...

    def last_task(self, project_id: UUID) -> DesignTask | None: ...

    def events(self, task_id: UUID) -> tuple[TaskEvent, ...]: ...

    def briefs(self, project_id: UUID) -> tuple[StoredBrief, ...]: ...

    def brief(self, brief_id: UUID) -> BriefContext: ...

    def decide(
        self,
        brief_id: UUID,
        expected_sha256: str,
        decisions: Sequence[OwnerDecision],
    ) -> UUID: ...

    def confirm(self, brief_id: UUID, expected_sha256: str) -> None: ...


class PostgresDesignStore:
    """Holds no claim: it can queue a task and read it, never change one."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def request_extraction(
        self,
        project_id: UUID,
        *,
        sources_revision: int,
        last_task_id: UUID | None,
        discard_decisions: bool,
        pin: ModelPin,
        budget: DesignBudget,
    ) -> DesignTask:
        """Queue one task with its job. Raises ``Conflict``, ``StaleSources``
        or ``UnknownProject``; then nothing was saved.
        """
        with store_errors(), self._conn.transaction():
            lock_project(self._conn, project_id)
            last = load_last_task(self._conn, project_id)
            check_new_extraction(
                last,
                latest_brief(self._conn, project_id),
                expected_last_task=last_task_id,
                discard_decisions=discard_decisions,
            )
            sources = current_sources(self._conn, project_id)
            revision = sources.revision if sources else 0
            if sources is None or revision != sources_revision:
                raise StaleSources(revision)
            return queue_task(
                self._conn,
                "extract_brief",
                project_id=project_id,
                source_set_id=sources.id,
                number=(last.number if last else 0) + 1,
                pin=pin,
                budget=budget,
            )

    def task(self, task_id: UUID) -> tuple[DesignTask, UUID | None]:
        """The task and what it gave, if it has succeeded: a brief, or a
        workflow version, depending on its kind.
        """
        with store_errors():
            task = load_task(self._conn, task_id)
            table = (
                "process_briefs"
                if task.kind == "extract_brief"
                else "workflow_versions"
            )
            row = self._conn.execute(
                f"select id from {table} where design_task_id = %s",
                (task_id,),
            ).fetchone()
        return task, row[0] if row else None

    def last_task(self, project_id: UUID) -> DesignTask | None:
        with store_errors():
            known = self._conn.execute(
                "select 1 from projects where id = %s", (project_id,)
            ).fetchone()
            if known is None:
                raise UnknownProject(project_id)
            return load_last_task(self._conn, project_id)

    def events(self, task_id: UUID) -> tuple[TaskEvent, ...]:
        with store_errors():
            return load_events(self._conn, task_id)

    def briefs(self, project_id: UUID) -> tuple[StoredBrief, ...]:
        """Every revision, oldest first."""
        with store_errors():
            rows = self._conn.execute(
                f"{_BRIEFS} where b.project_id = %s order by b.number",
                (project_id,),
            ).fetchall()
        return tuple(map(_brief, rows))

    def brief(self, brief_id: UUID) -> BriefContext:
        with store_errors():
            stored = load_brief(self._conn, brief_id)
            own = sources_by_id(
                self._conn, stored.project_id, stored.source_set_id
            )
            now = current_sources(self._conn, stored.project_id)
            latest = latest_brief(self._conn, stored.project_id)
        return BriefContext(stored, latest, own.documents, now.documents)

    def decide(
        self,
        brief_id: UUID,
        expected_sha256: str,
        decisions: Sequence[OwnerDecision],
    ) -> UUID:
        """Save the next revision and return its ID.

        Raises ``Conflict``, ``DesignIssues`` or ``UnknownBrief``.
        """
        with store_errors(), self._conn.transaction():
            stored, sources = self._lock_current(brief_id, expected_sha256)
            changed = next_revision(stored.brief, decisions, sources)
            return insert_brief(
                self._conn,
                changed,
                project_id=stored.project_id,
                source_set_id=stored.source_set_id,
                previous_id=stored.id,
            )

    def confirm(self, brief_id: UUID, expected_sha256: str) -> None:
        """Record the owner's confirmation of one exact revision.

        Doing it again changes nothing. Raises like ``decide``.
        """
        with store_errors(), self._conn.transaction():
            stored, sources = self._lock_current(brief_id, expected_sha256)
            confirmed = confirm(
                stored.brief,
                expected_sha256,
                sources=sources,
                at=stored.confirmed_at or datetime.now(UTC),
            )
            if stored.confirmed_at is None:
                self._conn.execute(
                    "insert into brief_confirmations "
                    "(brief_id, brief_sha256, confirmed_at) "
                    "values (%s, %s, %s)",
                    (stored.id, confirmed.brief_sha256, confirmed.confirmed_at),
                )

    def _lock_current(
        self, brief_id: UUID, expected_sha256: str
    ) -> tuple[StoredBrief, SourceSet]:
        """Until commit, neither documents, briefs nor tasks can change."""
        row = self._conn.execute(
            "select project_id from process_briefs where id = %s", (brief_id,)
        ).fetchone()
        if row is None:
            raise UnknownBrief(brief_id)
        lock_project(self._conn, row[0])
        refuse_during_design(self._conn, row[0])
        # Read after the lock, so that nothing here can be out of date.
        stored = load_brief(self._conn, brief_id)
        latest = latest_brief(self._conn, row[0])
        sources = current_sources(self._conn, row[0]).documents
        check_current(stored, latest, expected_sha256, sources)
        return stored, sources


# --- Shared with ``design_queue.py`` and ``versions.py`` --------------------------


def queue_task(
    conn: psycopg.Connection,
    kind: TaskKind,
    *,
    project_id: UUID,
    source_set_id: UUID,
    number: int,
    pin: ModelPin,
    budget: DesignBudget | RefinementBudget,
    context: DesignContext | None = None,
) -> DesignTask:
    """Add a task with its one job. The caller holds the project's lock.

    The unique index refuses a second active task even if a check before this
    were wrong.
    """
    pinned: tuple[Any, ...] = (None,) * 8
    if context:
        pinned = (
            context.brief_id,
            context.brief_sha256,
            # The very text that was hashed: the database hashes it again.
            canonical_json(constraints_data(context.catalog, context.caps)),
            context.constraints_sha256,
            list(context.acknowledged_question_ids),
            context.base_version_id,
            *(
                (edit.text, content_sha256(edit.model_dump(mode="json")))
                if (edit := context.edit)
                else (None, None)
            ),
        )
    (task_id,) = conn.execute(
        "insert into design_tasks (project_id, source_set_id, number, kind, "
        "model_pin, budget, brief_id, brief_sha256, constraints, "
        "constraints_sha256, acknowledged_question_ids, base_version_id, "
        "edit, edit_sha256) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
        "%s::text[], %s, %s, %s) "
        "returning id",
        (
            *(project_id, source_set_id, number, kind),
            *(pin.model_dump_json(), budget.model_dump_json()),
            *pinned,
        ),
    ).fetchone()
    append_event(conn, task_id, "queued")
    conn.execute("insert into jobs (design_task_id) values (%s)", (task_id,))
    return load_task(conn, task_id)


def load_task(conn: psycopg.Connection, task_id: UUID) -> DesignTask:
    row = conn.execute(f"{_TASKS} where id = %s", (task_id,)).fetchone()
    if row is None:
        raise UnknownTask(task_id)
    return _task(row)


def load_events(
    conn: psycopg.Connection, task_id: UUID
) -> tuple[TaskEvent, ...]:
    rows = conn.execute(
        "select sequence, type, call_number, details, at "
        "from design_task_events where task_id = %s order by sequence",
        (task_id,),
    ).fetchall()
    if not rows:  # every task has at least its first event
        raise UnknownTask(task_id)
    return tuple(TaskEvent(*row) for row in rows)


def append_event(
    conn: psycopg.Connection,
    task_id: UUID,
    type_: TaskEventType,
    details: dict[str, Any] | None = None,
    call: int | None = None,
) -> None:
    """The caller holds the task's job, or has just created the task."""
    conn.execute(
        "insert into design_task_events "
        "(task_id, sequence, type, call_number, details) "
        "select %s::uuid, coalesce(max(sequence), 0) + 1, %s::text, "
        "%s::integer, %s::json "
        "from design_task_events where task_id = %s",
        (task_id, type_, call, json.dumps(details or {}), task_id),
    )


def insert_brief(
    conn: psycopg.Connection,
    brief: Brief,
    *,
    project_id: UUID,
    source_set_id: UUID,
    task_id: UUID | None = None,
    previous_id: UUID | None = None,
) -> UUID:
    """The caller holds the project's lock."""
    (brief_id,) = conn.execute(
        "insert into process_briefs (project_id, source_set_id, number, "
        "revision, design_task_id, previous_id, brief_sha256, brief) "
        "select %s::uuid, %s::uuid, coalesce(max(number), 0) + 1, "
        "%s::integer, %s::uuid, %s::uuid, %s::text, %s::json "
        "from process_briefs where project_id = %s returning id",
        (
            project_id,
            source_set_id,
            brief.revision,
            task_id,
            previous_id,
            brief.sha256,
            # The very text that was hashed: the database hashes it again.
            canonical_json(brief.model_dump(mode="json")),
            project_id,
        ),
    ).fetchone()
    return brief_id


# --- Reading rows ------------------------------------------------------------------

_TASKS = (
    "select id, project_id, source_set_id, number, kind, model_pin::text, "
    "budget::text, status, failure_code, created_at, ended_at, "
    "brief_id, brief_sha256, constraints::text, constraints_sha256, "
    "acknowledged_question_ids, base_version_id, edit::text, edit_sha256 "
    "from design_tasks"
)
_BRIEFS = (
    "select b.id, b.project_id, b.source_set_id, b.number, b.brief::text, "
    "b.brief_sha256, b.created_at, c.confirmed_at from process_briefs b "
    "left join brief_confirmations c on c.brief_id = b.id"
)


def _task(row: Sequence[Any]) -> DesignTask:
    pin = ModelPin.model_validate_json(row[5])
    context, budget_type = None, DesignBudget
    if row[4] != "extract_brief":
        budget_type = RefinementBudget
        brief_id, brief_sha256, constraints, sha256, questions = row[11:16]
        base_version_id, text, edit_sha256 = row[16:]
        tools, caps = read_constraints(constraints)
        edit = text and WorkflowEdit.model_validate_json(text)
        if edit and content_sha256(edit.model_dump(mode="json")) != edit_sha256:
            raise StoreError("a stored edit does not match its hash")
        context = DesignContext(
            *(brief_id, brief_sha256, tools, caps, sha256, tuple(questions)),
            *(base_version_id, edit),
        )
    budget = budget_type.model_validate_json(row[6])
    return DesignTask(*row[:5], pin, budget, *row[7:11], context)


def read_constraints(
    constraints: str,
) -> tuple[tuple[ToolDeclaration, ...], PlatformCaps]:
    """The tools and limits as they were when the design was asked for."""
    tools, caps = json.loads(constraints)
    return (
        tuple(
            ToolDeclaration.model_validate_json(json.dumps(tool))
            for tool in tools.values()
        ),
        PlatformCaps.model_validate_json(json.dumps(caps)),
    )


def _brief(row: Sequence[Any]) -> StoredBrief:
    *head, text, sha256, created_at, confirmed_at = row
    brief = Brief.model_validate_json(text)
    if brief.sha256 != sha256:
        raise StoreError("a stored brief does not match its hash")
    return StoredBrief(*head, brief, created_at, confirmed_at)


def load_brief(conn: psycopg.Connection, brief_id: UUID) -> StoredBrief:
    row = conn.execute(f"{_BRIEFS} where b.id = %s", (brief_id,)).fetchone()
    if row is None:
        raise UnknownBrief(brief_id)
    return _brief(row)


def latest_brief(
    conn: psycopg.Connection, project_id: UUID
) -> StoredBrief | None:
    row = conn.execute(
        f"{_BRIEFS} where b.project_id = %s order by b.number desc limit 1",
        (project_id,),
    ).fetchone()
    return _brief(row) if row else None


def load_last_task(
    conn: psycopg.Connection, project_id: UUID
) -> DesignTask | None:
    row = conn.execute(
        f"{_TASKS} where project_id = %s order by number desc limit 1",
        (project_id,),
    ).fetchone()
    return _task(row) if row else None
