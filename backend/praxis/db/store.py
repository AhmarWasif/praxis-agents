"""``RunStore`` on PostgreSQL.

Every save is one transaction: check ownership, write the state, append the
events. All of it is committed, or none of it.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from praxis.db.actions import settle_record, sync_actions
from praxis.db.connection import store_errors
from praxis.runtime import approval
from praxis.runtime.state import RecordedEvent, RunEvent, RunState
from praxis.runtime.store import ClaimLost
from praxis.workflow.config import config_sha256

# Stored in their own columns, where the database refuses to change them.
_PINNED = {"config", "model_pin", "tool_scope"}


@dataclass(frozen=True)
class Claim:
    """A worker's right to write to one run, until the token is revoked."""

    run_id: str
    token: UUID


@dataclass(frozen=True)
class RunRecord:
    state: RunState
    snapshot_id: UUID
    created_at: datetime
    updated_at: datetime


class PostgresRunStore:
    """Without a claim it can create runs and read. With one, it can also
    save the claimed run, and no other.
    """

    def __init__(
        self, conn: psycopg.Connection, claim: Claim | None = None
    ) -> None:
        self._conn = conn
        self._claim = claim

    def save(self, state: RunState, events: Sequence[RunEvent]) -> None:
        """Raises ``ClaimLost``, ``StoreError`` or ``ApprovalRefused``; then
        nothing was saved, unless the connection broke during the commit
        itself. In that one case the outcome is unknown until the run is
        loaded again.
        """
        if self._claim is None:
            self._create(state, events)
        else:
            self._update(state, events, self._claim)

    def _create(self, state: RunState, events: Sequence[RunEvent]) -> None:
        if state.status != "queued":
            raise ValueError("only a queued run can be saved without a claim")
        scope = state.tool_scope
        with store_errors(), self._conn.transaction():
            self._conn.execute(
                "insert into workflow_snapshots (config_sha256, config) "
                "values (%s, %s) on conflict (config_sha256) do nothing",
                (config_sha256(state.config), state.config.model_dump_json()),
            )
            (snapshot_id,) = self._conn.execute(
                "select id from workflow_snapshots where config_sha256 = %s",
                (config_sha256(state.config),),
            ).fetchone()
            self._conn.execute(
                "insert into runs (id, snapshot_id, model_pin, tool_mode, "
                "tool_resource, status, active_role, checkpoint) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    UUID(state.run_id),
                    snapshot_id,
                    state.model_pin.model_dump_json(),
                    scope and scope.mode,
                    scope and scope.resource,
                    state.status,
                    state.current_role,
                    _checkpoint(state),
                ),
            )
            _append(self._conn, state.run_id, events)
            enqueue(self._conn, state.run_id)

    def _update(
        self, state: RunState, events: Sequence[RunEvent], claim: Claim
    ) -> None:
        if state.run_id != claim.run_id:
            raise ValueError("this claim is for another run")
        with store_errors(), self._conn.transaction():
            job_id = self._lock_job(claim)
            write_state(self._conn, state, events)
            # In every other status this worker is done with the run.
            if state.status not in ("queued", "running"):
                close_job(self._conn, job_id, "done")

    def _lock_job(self, claim: Claim) -> Any:
        """The lock is held until commit. Recovery needs the same lock, so a
        claim cannot be revoked between this check and the writes.
        """
        owned = self._conn.execute(
            "select id from jobs where run_id = %s and claim_token = %s "
            "and status = 'claimed' for update",
            (UUID(claim.run_id), claim.token),
        ).fetchone()
        if owned is None:
            raise ClaimLost("this worker no longer owns the run")
        return owned[0]

    def confirm_send(self, state: RunState) -> bool:
        with store_errors(), self._conn.transaction():
            self._lock_job(self._claim)
            row = self._conn.execute(
                "select clock_timestamp() < started_at + %s "
                "from action_records where action_id = %s "
                "and status = 'sending'",
                (
                    approval.SEND_WITHIN,
                    UUID(state.pending.action.action_id),
                ),
            ).fetchone()
        return row is not None and row[0]

    def report_action(
        self, action_id: str, outcome: str, result: dict[str, Any]
    ) -> None:
        with store_errors(), self._conn.transaction():
            settle_record(self._conn, UUID(action_id), outcome, result)

    def load(self, run_id: str) -> RunState:
        return self.record(run_id).state

    def record(self, run_id: str) -> RunRecord:
        """The state with its database details. ``KeyError`` if unknown."""
        with store_errors():
            row = self._conn.execute(
                "select r.checkpoint::text, s.config::text, "
                "r.model_pin::text, r.tool_mode, r.tool_resource, "
                "s.id, r.created_at, r.updated_at "
                "from runs r join workflow_snapshots s on s.id = r.snapshot_id "
                "where r.id = %s",
                (_key(run_id),),
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return RunRecord(_rebuild(*row[:5]), *row[5:])

    def events(self, run_id: str) -> tuple[RecordedEvent, ...]:
        with store_errors():
            rows = self._conn.execute(
                "select sequence, type, step, role, details, at "
                "from run_events where run_id = %s order by sequence",
                (_key(run_id),),
            ).fetchall()
        if not rows:  # every run has at least its first event
            raise KeyError(run_id)
        names = ("sequence", "type", "step", "role", "details", "at")
        return tuple(RecordedEvent(**dict(zip(names, row))) for row in rows)


# --- Steps of a larger transaction. Callers hold the locks. --------------------


def write_state(
    conn: psycopg.Connection, state: RunState, events: Sequence[RunEvent]
) -> None:
    """Replace the checkpoint and append events.

    The pinned columns are written too, so that the database's trigger refuses
    a state in which any of them changed.
    """
    scope = state.tool_scope
    updated = conn.execute(
        "update runs set checkpoint = %s, status = %s, active_role = %s, "
        "model_pin = %s, tool_mode = %s, tool_resource = %s, "
        "snapshot_id = (select id from workflow_snapshots "
        "where config_sha256 = %s), updated_at = clock_timestamp() "
        "where id = %s",
        (
            _checkpoint(state),
            state.status,
            state.current_role,
            state.model_pin.model_dump_json(),
            scope and scope.mode,
            scope and scope.resource,
            config_sha256(state.config),
            UUID(state.run_id),
        ),
    )
    if updated.rowcount != 1:
        raise KeyError(state.run_id)
    sync_actions(conn, state)
    _append(conn, state.run_id, events)


def enqueue(conn: psycopg.Connection, run_id: str) -> None:
    conn.execute("insert into jobs (run_id) values (%s)", (UUID(run_id),))


def close_job(conn: psycopg.Connection, job_id: int, status: str) -> None:
    conn.execute(
        "update jobs set status = %s, finished_at = clock_timestamp() "
        "where id = %s",
        (status, job_id),
    )


def _append(
    conn: psycopg.Connection, run_id: str, events: Sequence[RunEvent]
) -> None:
    """Numbers follow on without gaps. The caller's lock on the run row stops
    two writers from choosing the same number.
    """
    key = UUID(run_id)
    (last,) = conn.execute(
        "select coalesce(max(sequence), 0) from run_events where run_id = %s",
        (key,),
    ).fetchone()
    for number, event in enumerate(events, start=last + 1):
        details = json.dumps(event.model_dump(mode="json")["details"])
        conn.execute(
            "insert into run_events "
            "(run_id, sequence, type, step, role, details, at) "
            "values (%s, %s, %s, %s, %s, %s, %s)",
            (
                key,
                number,
                event.type,
                event.step,
                event.role,
                details,
                event.at,
            ),
        )


def _checkpoint(state: RunState) -> str:
    return state.model_dump_json(exclude=_PINNED)


def _rebuild(
    checkpoint: str,
    config: str,
    model_pin: str,
    mode: str | None,
    resource: str | None,
) -> RunState:
    """Put the pinned columns back around the checkpoint."""
    parts = {
        **json.loads(checkpoint),
        "config": json.loads(config),
        "model_pin": json.loads(model_pin),
        "tool_scope": {"mode": mode, "resource": resource} if mode else None,
    }
    return RunState.model_validate_json(json.dumps(parts))


def _key(run_id: str) -> UUID:
    try:
        return UUID(run_id)
    except ValueError:
        raise KeyError(run_id) from None
