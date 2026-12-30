"""Lists for the app: projects, and the runs of one project. Only reads."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

import psycopg

from praxis.db.connection import store_errors
from praxis.db.projects import UnknownProject

MAX_LISTED = 200  # the newest


@dataclass(frozen=True)
class ProjectSummary:
    id: UUID
    name: str
    objective: str
    created_at: datetime
    documents: int  # in use
    brief_confirmed: bool | None  # of the latest brief; None without one
    latest_version: int | None
    approved_version: int | None  # the newest approved one
    design_active: bool  # a brief or a design is being made
    runs: int
    waiting_approvals: int
    last_activity: datetime


@dataclass(frozen=True)
class RunSummary:
    run_id: UUID
    version_id: UUID
    version_number: int
    status: str
    tool_mode: str | None
    model_calls: int
    tool_calls: int
    cost_usd: Decimal
    waiting_approvals: int
    created_at: datetime
    updated_at: datetime


_WAITING = (
    "(select count(*) from approvals a where a.run_id = r.id "
    "and a.status = 'pending' and a.expires_at > clock_timestamp())"
)


class PostgresOverview:
    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def projects(self) -> tuple[ProjectSummary, ...]:
        with store_errors():
            rows = self._conn.execute(
                "select p.id, p.name, p.objective, p.created_at, "
                "(select count(*) from source_set_documents d "
                " where d.source_set_id = (select s.id from source_sets s "
                "  where s.project_id = p.id order by s.revision desc limit 1)), "
                "(select c.brief_id is not null from process_briefs b "
                " left join brief_confirmations c on c.brief_id = b.id "
                " where b.project_id = p.id order by b.number desc limit 1), "
                "(select max(v.number) from workflow_versions v "
                " where v.project_id = p.id), "
                "(select max(v.number) from workflow_versions v "
                " join workflow_approvals w on w.version_id = v.id "
                " where v.project_id = p.id), "
                "exists (select 1 from design_tasks t where t.project_id = p.id "
                " and t.status in ('queued', 'running')), "
                "coalesce(n.runs, 0), coalesce(n.waiting, 0), "
                "greatest(p.created_at, n.updated_at, "
                " (select max(created_at) from documents where project_id = p.id), "
                " (select max(created_at) from process_briefs "
                "  where project_id = p.id), "
                " (select max(created_at) from workflow_versions "
                "  where project_id = p.id)) as active "
                "from projects p left join lateral ("
                " select count(*) as runs, max(r.updated_at) as updated_at, "
                f" sum({_WAITING}) as waiting "
                " from workflow_version_runs l join runs r on r.id = l.run_id "
                " where l.project_id = p.id) n on true "
                "where p.owner_id = current_owner() "
                "order by active desc, p.id limit %s",
                (MAX_LISTED,),
            ).fetchall()
        return tuple(ProjectSummary(*row) for row in rows)

    def runs(self, project_id: UUID) -> tuple[RunSummary, ...]:
        """Newest first. Raises ``UnknownProject``."""
        with store_errors():
            known = self._conn.execute(
                "select 1 from projects where id = %s", (project_id,)
            ).fetchone()
            if known is None:
                raise UnknownProject(project_id)
            rows = self._conn.execute(
                "select r.id, v.id, v.number, r.status, r.tool_mode, "
                "(r.checkpoint #>> '{usage,model_calls}')::int, "
                "(r.checkpoint #>> '{usage,tool_calls}')::int, "
                "(r.checkpoint #>> '{usage,cost_usd}')::numeric, "
                f"{_WAITING}, r.created_at, r.updated_at "
                "from workflow_version_runs l join runs r on r.id = l.run_id "
                "join workflow_versions v on v.id = l.version_id "
                "where l.project_id = %s "
                "order by l.created_at desc, r.id limit %s",
                (project_id, MAX_LISTED),
            ).fetchall()
        return tuple(RunSummary(*row) for row in rows)
