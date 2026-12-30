"""The sandbox's effects in PostgreSQL, so that they outlive a worker."""

import json
from uuid import UUID

import psycopg

from praxis.db.connection import store_errors
from praxis.runtime.state import ProposedAction
from praxis.tools.sandbox import Effect


class PostgresEffects:
    """Each write commits by itself, apart from the run's own transactions,
    as a write to a real service would.
    """

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def add(self, action: ProposedAction) -> None:
        content = dict(action.arguments)
        number = content.pop("issue_number")
        with store_errors():
            self._conn.execute(
                "insert into sandbox_effects "
                "(run_id, tool_id, issue_number, content) "
                "values (%s, %s, %s, %s)",
                (
                    UUID(action.run_id),
                    action.tool_id,
                    number,
                    json.dumps(content),
                ),
            )

    def of_run(self, run_id: str) -> tuple[Effect, ...]:
        with store_errors():
            rows = self._conn.execute(
                "select id, tool_id, issue_number, content, created_at "
                "from sandbox_effects where run_id = %s order by id",
                (UUID(run_id),),
            ).fetchall()
        return tuple(Effect(*row[:4], row[4].isoformat()) for row in rows)
