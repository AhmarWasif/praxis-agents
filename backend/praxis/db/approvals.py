"""The owner's side of approvals: look, decide, and let them run out.

Locks are taken on the run first and the approval second, as in every save.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from praxis.db.connection import store_errors
from praxis.db.store import PostgresRunStore, enqueue, write_state
from praxis.design.tasks import Conflict
from praxis.runtime import approval
from praxis.runtime.state import ProposedAction

# There are no users yet: whoever holds the local API token is the owner.
LOCAL_OWNER = "local-api-token"


class AlreadyDecided(Conflict):
    code = "already_decided"


class ApprovalExpired(Conflict):
    code = "approval_expired"


class ActionChanged(Conflict):
    """The caller did not look at this exact action."""

    code = "action_does_not_match"


@dataclass(frozen=True)
class ApprovalRecord:
    action: ProposedAction
    action_sha256: str
    status: str  # "expired" as soon as the time is over
    snapshot_id: UUID
    version_id: UUID | None  # None for a run of a raw workflow
    requested_at: datetime
    decided_at: datetime | None
    decided_by: str | None
    outcome: str | None  # of the write, once it was about to be sent
    result: dict[str, Any] | None
    settled_at: datetime | None
    history: list[dict[str, Any]]  # of the write, oldest first


_SELECT = (
    "select a.action::text, a.action_sha256, "
    "case when a.status in ('pending', 'approved') "
    "and a.expires_at <= clock_timestamp() then 'expired' else a.status end, "
    "r.snapshot_id, l.version_id, a.requested_at, a.decided_at, a.decided_by, "
    "x.status, x.result, x.settled_at, "
    "(select coalesce(json_agg(json_build_object('event', h.event, "
    "'run_status', h.run_status, 'result', h.result, 'at', h.at) "
    "order by h.id), '[]') "
    "from action_history h where h.action_id = a.action_id) "
    "from approvals a join runs r on r.id = a.run_id "
    "left join workflow_version_runs l on l.run_id = a.run_id "
    "left join action_records x on x.action_id = a.action_id "
)


class PostgresApprovals:
    def __init__(
        self, conn: psycopg.Connection, decided_by: str = LOCAL_OWNER
    ) -> None:
        """``decided_by`` is recorded with a decision. Never from a request."""
        self._conn, self._decided_by = conn, decided_by

    def get(self, action_id: UUID) -> ApprovalRecord:
        """Raises ``KeyError`` if unknown."""
        with store_errors():
            row = self._conn.execute(
                _SELECT + "where a.action_id = %s", (action_id,)
            ).fetchone()
        if row is None:
            raise KeyError(action_id)
        return _record(row)

    def of_run(self, run_id: UUID) -> list[ApprovalRecord]:
        """Oldest first. Raises ``KeyError`` if there is no such run."""
        with store_errors():
            rows = self._conn.execute(
                _SELECT + "where a.run_id = %s order by a.requested_at",
                (run_id,),
            ).fetchall()
        if not rows:
            PostgresRunStore(self._conn).load(str(run_id))
        return [_record(row) for row in rows]

    def decide(
        self, action_id: UUID, *, approve: bool, expected_sha256: str
    ) -> None:
        """Save one final decision and queue the run, both or neither.

        Of several decisions at once, the first counts and the others are told
        so. Raises ``KeyError`` or a ``Conflict``.
        """
        conn = self._conn
        with store_errors(), conn.transaction():
            status, sha256, expired, run_id = self._lock(action_id)
            if sha256 != expected_sha256:
                raise ActionChanged()
            if status != "pending":
                raise AlreadyDecided(approval_status=status)
            if not expired:
                conn.execute(
                    "update approvals set status = %s, decided_by = %s, "
                    "decided_at = clock_timestamp() where action_id = %s",
                    (
                        "approved" if approve else "rejected",
                        self._decided_by,
                        action_id,
                    ),
                )
                state = PostgresRunStore(conn).load(str(run_id))
                state, event = approval.decide(
                    state, str(action_id), approve=approve
                )
                write_state(conn, state, [event])
                enqueue(conn, str(run_id))
        if expired:
            expire_due(conn)
            raise ApprovalExpired()

    def _lock(self, action_id: UUID) -> tuple[str, str, bool, UUID]:
        found = self._conn.execute(
            "select r.id from runs r join approvals a on a.run_id = r.id "
            "where a.action_id = %s for update of r",
            (action_id,),
        ).fetchone()
        if found is None:
            raise KeyError(action_id)
        # A new statement, so it sees a decision we may just have waited for.
        return self._conn.execute(
            "select status, action_sha256, expires_at <= clock_timestamp(), "
            "run_id from approvals where action_id = %s for update",
            (action_id,),
        ).fetchone()


def expire_due(conn: psycopg.Connection) -> list[str]:
    """End every run whose owner did not decide in time. Returns their IDs.

    An approved action that ran out before it was sent is not handled here: its
    run is queued, and the worker that takes it refuses to send.
    """
    ended = []
    with store_errors():
        due = conn.execute(
            "select action_id from approvals "
            "where status = 'pending' and expires_at <= clock_timestamp() "
            "order by expires_at"
        ).fetchall()
        for (action_id,) in due:
            with conn.transaction():
                status, _, expired, run_id = PostgresApprovals(conn)._lock(
                    action_id
                )
                if status != "pending" or not expired:
                    continue  # another process was first
                state = PostgresRunStore(conn).load(str(run_id))
                state, events = approval.expire(state, str(action_id))
                write_state(conn, state, events)
            ended.append(str(run_id))
    return ended


def _record(row: tuple) -> ApprovalRecord:
    return ApprovalRecord(ProposedAction.model_validate_json(row[0]), *row[1:])
