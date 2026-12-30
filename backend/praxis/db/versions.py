"""Workflow designs, versions, approvals and their runs on PostgreSQL.

Every change locks the project first, then reads again what it depends on, so
a decision and a change of the project always happen one after the other.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

import psycopg
from pydantic import ValidationError

from praxis.db.connection import store_errors
from praxis.db.designs import (
    UnknownBrief,
    latest_brief,
    load_brief,
    load_last_task,
    load_task,
    queue_task,
    read_constraints,
)
from praxis.db.projects import (
    UnknownProject,
    current_sources,
    lock_project,
    refuse_during_design,
    sources_by_id,
)
from praxis.db.store import PostgresRunStore
from praxis.design.brief import canonical_json, content_sha256
from praxis.design.compile import WorkflowDraft, constraints_sha256
from praxis.design.edits import EarlierVersion, open_findings
from praxis.design.readiness import Design, RefinementBudget
from praxis.design.review import Review
from praxis.design.tasks import DesignContext, DesignTask
from praxis.design.versions import (
    CheckedEdit,
    EditContext,
    EditRequest,
    RequestIdReused,
    StoredVersion,
    VersionContext,
    check_approval,
    check_new_design,
    check_new_edit,
    check_runnable,
    input_sha256,
)
from praxis.runtime.engine import queue_run
from praxis.runtime.state import ModelPin, ToolScope
from praxis.runtime.store import StoreError
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import PlatformCaps


class UnknownVersion(KeyError):
    pass


@dataclass(frozen=True)
class VersionSummary:
    """A version without its content."""

    id: UUID
    number: int
    task_id: UUID
    draft_sha256: str
    created_at: datetime
    approved_at: datetime | None
    based_on_version_id: UUID | None  # the one the owner edited, if so


@dataclass(frozen=True)
class VersionRun:
    run_id: UUID
    request_id: UUID
    status: str
    created_at: datetime


class VersionStore(Protocol):
    def request_design(
        self,
        brief_id: UUID,
        *,
        expected_sha256: str,
        last_task_id: UUID | None,
        acknowledged_question_ids: Sequence[str],
        pin: ModelPin,
        budget: RefinementBudget,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> DesignTask: ...

    def check_edit(
        self,
        version_id: UUID,
        request: EditRequest,
        *,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> CheckedEdit: ...

    def request_edit(
        self,
        version_id: UUID,
        request: EditRequest,
        *,
        pin: ModelPin,
        budget: RefinementBudget,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> DesignTask: ...

    def versions(self, project_id: UUID) -> tuple[VersionSummary, ...]: ...

    def version(self, version_id: UUID) -> VersionContext: ...

    def approve(
        self,
        version_id: UUID,
        *,
        expected_draft_sha256: str,
        accepted_need_ids: Sequence[str],
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> None: ...

    def start_run(
        self,
        version_id: UUID,
        *,
        request_id: UUID,
        task_input: object,
        pin: ModelPin,
        scope: ToolScope,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> tuple[VersionRun, bool]: ...

    def runs(self, version_id: UUID) -> tuple[VersionRun, ...]: ...


class PostgresVersionStore:
    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def request_design(
        self,
        brief_id: UUID,
        *,
        expected_sha256: str,
        last_task_id: UUID | None,
        acknowledged_question_ids: Sequence[str],
        pin: ModelPin,
        budget: RefinementBudget,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> DesignTask:
        """Queue one design with its job. Raises ``Conflict`` or
        ``UnknownBrief``; then nothing was saved.
        """
        with store_errors(), self._conn.transaction():
            project_id = _project_of(self._conn, "process_briefs", brief_id)
            if project_id is None:
                raise UnknownBrief(brief_id)
            lock_project(self._conn, project_id)
            last = load_last_task(self._conn, project_id)
            brief = load_brief(self._conn, brief_id)
            questions = check_new_design(
                last,
                brief,
                latest_brief(self._conn, project_id),
                current_sources(self._conn, project_id).documents,
                expected_sha256=expected_sha256,
                expected_last_task=last_task_id,
                acknowledged=acknowledged_question_ids,
            )
            return queue_task(
                self._conn,
                "design_workflow",
                project_id=project_id,
                # The brief's own set. The current one holds the same content,
                # but is another row if documents were changed and restored.
                source_set_id=brief.source_set_id,
                number=last.number + 1,
                pin=pin,
                budget=budget,
                context=DesignContext(
                    brief_id=brief.id,
                    brief_sha256=brief.brief.sha256,
                    tools=tuple(catalog),
                    caps=caps,
                    constraints_sha256=constraints_sha256(catalog, caps),
                    acknowledged_question_ids=questions,
                ),
            )

    def check_edit(
        self,
        version_id: UUID,
        request: EditRequest,
        *,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> CheckedEdit:
        """Say what an edit would give. Saves nothing and promises nothing:
        ``request_edit`` checks everything again.
        """
        with store_errors(), self._conn.transaction():
            self._conn.execute(
                "set transaction isolation level repeatable read, read only"
            )
            return check_new_edit(
                _edit_context(self._conn, version_id, request),
                request,
                catalog=catalog,
                caps=caps,
            )

    def request_edit(
        self,
        version_id: UUID,
        request: EditRequest,
        *,
        pin: ModelPin,
        budget: RefinementBudget,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> DesignTask:
        """Queue the review of an owner's edit. Raises ``Conflict``,
        ``DesignIssues``, ``UnknownVersion`` or ``UnknownBrief``; then nothing
        was saved.
        """
        with store_errors(), self._conn.transaction():
            self._lock_project_of(version_id)
            # Read after the lock, so that nothing here can be out of date.
            context = _edit_context(self._conn, version_id, request)
            checked = check_new_edit(
                context, request, catalog=catalog, caps=caps
            )
            brief = context.brief
            return queue_task(
                self._conn,
                "review_edit",
                project_id=brief.project_id,
                source_set_id=brief.source_set_id,
                number=context.last_task.number + 1,
                pin=pin,
                budget=budget,
                context=DesignContext(
                    brief_id=brief.id,
                    brief_sha256=brief.brief.sha256,
                    tools=tuple(catalog),
                    caps=caps,
                    constraints_sha256=checked.draft.constraints_sha256,
                    acknowledged_question_ids=checked.open_question_ids,
                    base_version_id=version_id,
                    edit=request.edit,
                ),
            )

    def versions(self, project_id: UUID) -> tuple[VersionSummary, ...]:
        """Oldest first."""
        with store_errors():
            known = self._conn.execute(
                "select 1 from projects where id = %s", (project_id,)
            ).fetchone()
            if known is None:
                raise UnknownProject(project_id)
            rows = self._conn.execute(
                "select v.id, v.number, v.design_task_id, v.draft_sha256, "
                "v.created_at, a.approved_at, t.base_version_id "
                "from workflow_versions v "
                "join design_tasks t on t.id = v.design_task_id "
                "left join workflow_approvals a on a.version_id = v.id "
                "where v.project_id = %s order by v.number",
                (project_id,),
            ).fetchall()
        return tuple(VersionSummary(*row) for row in rows)

    def version(self, version_id: UUID) -> VersionContext:
        # One transaction, so that all parts are from the same moment.
        with store_errors(), self._conn.transaction():
            self._conn.execute(
                "set transaction isolation level repeatable read, read only"
            )
            return _load_context(self._conn, version_id)

    def approve(
        self,
        version_id: UUID,
        *,
        expected_draft_sha256: str,
        accepted_need_ids: Sequence[str],
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> None:
        """Approve one exact design. Doing it again changes nothing.

        Raises ``Conflict`` or ``UnknownVersion``.
        """
        with store_errors(), self._conn.transaction():
            context = self._lock(version_id)
            refuse_during_design(self._conn, context.version.project_id)
            check_approval(
                context,
                expected_draft_sha256,
                accepted_need_ids,
                catalog=catalog,
                caps=caps,
            )
            if context.version.approved_at is None:
                self._conn.execute(
                    "insert into workflow_approvals "
                    "(version_id, draft_sha256, accepted_need_ids) "
                    "values (%s, %s, %s)",
                    (
                        version_id,
                        expected_draft_sha256,
                        sorted(accepted_need_ids),
                    ),
                )

    def start_run(
        self,
        version_id: UUID,
        *,
        request_id: UUID,
        task_input: object,
        pin: ModelPin,
        scope: ToolScope,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> tuple[VersionRun, bool]:
        """Returns the run, and whether this request created it.

        The run, its first event, its job and its link to the version are saved
        together or not at all. Raises ``Conflict``, ``UnknownVersion`` or
        ``pydantic.ValidationError``.
        """
        with store_errors(), self._conn.transaction():
            context = self._lock(version_id)
            version, config = context.version, context.version.draft.config
            # First of all: a repeated request gets its run, whatever has
            # happened to the version, the documents or the server since.
            row = self._conn.execute(
                f"{_RUNS} where l.project_id = %s and l.request_id = %s",
                (version.project_id, request_id),
            ).fetchone()
            if row:
                *known, known_version, known_input = row
                run = VersionRun(*known)
                if known_version != version_id or not _same_input(
                    config, task_input, known_input
                ):
                    raise RequestIdReused(run_id=str(run.run_id))
                return run, False

            check_runnable(context, catalog=catalog, caps=caps)
            sha256 = input_sha256(config, task_input)
            state = queue_run(
                PostgresRunStore(self._conn),
                config.model_dump(mode="json"),
                task_input,
                catalog=catalog,
                caps=caps,
                model_pin=pin,
                tool_scope=scope,
            )
            (created_at,) = self._conn.execute(
                "insert into workflow_version_runs "
                "(run_id, project_id, version_id, request_id, input_sha256) "
                "values (%s, %s, %s, %s, %s) returning created_at",
                (
                    UUID(state.run_id),
                    version.project_id,
                    version_id,
                    request_id,
                    sha256,
                ),
            ).fetchone()
            run = VersionRun(
                UUID(state.run_id), request_id, state.status, created_at
            )
            return run, True

    def runs(self, version_id: UUID) -> tuple[VersionRun, ...]:
        """Oldest first. They stay readable whatever becomes of the version."""
        with store_errors():
            if _project_of(self._conn, "workflow_versions", version_id) is None:
                raise UnknownVersion(version_id)
            rows = self._conn.execute(
                f"{_RUNS} where l.version_id = %s "
                "order by l.created_at, l.run_id",
                (version_id,),
            ).fetchall()
        return tuple(VersionRun(*row[:4]) for row in rows)

    def _lock(self, version_id: UUID) -> VersionContext:
        self._lock_project_of(version_id)
        return _load_context(self._conn, version_id)

    def _lock_project_of(self, version_id: UUID) -> None:
        project_id = _project_of(self._conn, "workflow_versions", version_id)
        if project_id is None:
            raise UnknownVersion(version_id)
        lock_project(self._conn, project_id)


def _same_input(config: Any, task_input: object, known: str) -> bool:
    try:
        return input_sha256(config, task_input) == known
    except ValidationError:
        return False  # the known one was valid


# --- Shared with the worker --------------------------------------------------------


def insert_version(
    conn: psycopg.Connection, design: Design, task: DesignTask
) -> UUID:
    """Save the chosen draft and its review. The caller holds the project's
    lock and the task's job.
    """
    chosen = design.result
    draft = chosen.draft
    (version_id,) = conn.execute(
        "insert into workflow_versions (project_id, number, design_task_id, "
        "brief_sha256, constraints_sha256, draft_sha256, draft, "
        "design_sha256, design, config_sha256) "
        "select %s::uuid, coalesce(max(number), 0) + 1, %s::uuid, %s::text, "
        "%s::text, %s::text, %s::json, %s::text, %s::json, %s::text "
        "from workflow_versions where project_id = %s returning id",
        (
            task.project_id,
            task.id,
            design.brief_sha256,
            design.constraints_sha256,
            draft.sha256,
            _text(draft),
            content_sha256(design.model_dump(mode="json")),
            _text(design),
            draft.config_sha256,
            task.project_id,
        ),
    ).fetchone()
    if review := chosen.review:
        conn.execute(
            "insert into workflow_reviews "
            "(version_id, draft_sha256, review_sha256, review) "
            "values (%s, %s, %s, %s)",
            (
                version_id,
                review.draft_sha256,
                content_sha256(review.model_dump(mode="json")),
                _text(review),
            ),
        )
    return version_id


def load_base(
    conn: psycopg.Connection, version_id: UUID
) -> tuple[EarlierVersion, Mapping[UUID, EarlierVersion]]:
    """A version that was edited, and those whose findings are still open."""
    try:
        base = _load_earlier(conn, version_id)
        names = {item.version_id for item in open_findings(base)}
        return base, {name: _load_earlier(conn, name) for name in names}
    except ValidationError:
        raise StoreError("a stored workflow version is unreadable") from None


def pinned_tools(
    conn: psycopg.Connection, run_id: str
) -> tuple[ToolDeclaration, ...] | None:
    """The tools an approved workflow was designed with, exactly as declared
    then. ``None`` for a run that was not started from an approved version.
    """
    with store_errors():
        row = conn.execute(
            "select t.constraints::text from workflow_version_runs l "
            "join workflow_versions v on v.id = l.version_id "
            "join design_tasks t on t.id = v.design_task_id "
            "where l.run_id = %s",
            (UUID(run_id),),
        ).fetchone()
    return read_constraints(row[0])[0] if row else None


# --- Reading rows ------------------------------------------------------------------

_RUNS = (
    "select l.run_id, l.request_id, r.status, l.created_at, l.version_id, "
    "l.input_sha256 from workflow_version_runs l join runs r on r.id = l.run_id"
)


def _text(model: Any) -> str:
    return canonical_json(model.model_dump(mode="json"))


def _project_of(
    conn: psycopg.Connection, table: str, key: UUID
) -> UUID | None:
    """``table`` is always one of our own names, never input."""
    row = conn.execute(
        f"select project_id from {table} where id = %s", (key,)
    ).fetchone()
    return row[0] if row else None


def _load_context(
    conn: psycopg.Connection, version_id: UUID
) -> VersionContext:
    try:
        return _read_context(conn, version_id)
    except ValidationError:
        # Not to be mistaken for something wrong with a request.
        raise StoreError("a stored workflow version is unreadable") from None


def _load_earlier(conn: psycopg.Connection, version_id: UUID) -> EarlierVersion:
    version = _load_version(conn, version_id)
    task = load_task(conn, version.task_id)
    return version.earlier(load_brief(conn, task.context.brief_id).brief)


def _edit_context(
    conn: psycopg.Connection, version_id: UUID, request: EditRequest
) -> EditContext:
    context = _load_context(conn, version_id)
    project_id = context.version.project_id
    brief = load_brief(conn, request.brief_id)
    if brief.project_id != project_id:
        raise UnknownBrief(request.brief_id)
    return EditContext(
        base=context.version,
        base_brief=context.brief,
        latest_version_id=context.latest_version_id,
        raised_in=load_base(conn, version_id)[1],
        last_task=load_last_task(conn, project_id),
        brief=brief,
        latest_brief=context.latest_brief,
        sources=context.current_sources,
    )


def _read_context(
    conn: psycopg.Connection, version_id: UUID
) -> VersionContext:
    version = _load_version(conn, version_id)
    project_id = version.project_id
    task = load_task(conn, version.task_id)
    latest, active = conn.execute(
        "select (array_agg(v.id order by v.number desc))[1], "
        "(array_agg(v.id order by v.number desc) "
        "filter (where a.version_id is not null))[1] "
        "from workflow_versions v "
        "left join workflow_approvals a on a.version_id = v.id "
        "where v.project_id = %s",
        (project_id,),
    ).fetchone()
    base, raised_in = None, {}
    if task.context.base_version_id:
        base, raised_in = load_base(conn, task.context.base_version_id)
    return VersionContext(
        version=version,
        task=task,
        brief=load_brief(conn, task.context.brief_id),
        latest_brief=latest_brief(conn, project_id),
        own_sources=sources_by_id(
            conn, project_id, task.source_set_id
        ).documents,
        current_sources=current_sources(conn, project_id).documents,
        latest_version_id=latest,
        active_version_id=active,
        base=base,
        raised_in=raised_in,
    )


def _load_version(conn: psycopg.Connection, version_id: UUID) -> StoredVersion:
    row = conn.execute(
        "select v.id, v.project_id, v.number, v.design_task_id, "
        "v.draft::text, v.design::text, v.created_at, a.approved_at, "
        "a.accepted_need_ids, v.draft_sha256, v.config_sha256, "
        "w.review::text from workflow_versions v "
        "left join workflow_reviews w on w.version_id = v.id "
        "left join workflow_approvals a on a.version_id = v.id "
        "where v.id = %s",
        (version_id,),
    ).fetchone()
    if row is None:
        raise UnknownVersion(version_id)
    *head, draft, design, created_at, approved_at, needs = row[:9]
    draft_sha256, config_sha256, review = row[9:]
    version = StoredVersion(
        *head,
        WorkflowDraft.model_validate_json(draft),
        Design.model_validate_json(design),
        created_at,
        approved_at,
        None if needs is None else tuple(needs),
    )
    chosen = version.design.result
    if (
        version.draft.sha256 != draft_sha256
        or content_sha256(version.draft.config.model_dump(mode="json"))
        != config_sha256
        or chosen.draft != version.draft
        or chosen.review
        != (review and Review.model_validate_json(review))
    ):
        raise StoreError("a stored workflow version does not match its record")
    return version
