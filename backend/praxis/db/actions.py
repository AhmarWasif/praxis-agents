"""Keeps approvals and action records in step with a run's saved state.

Called inside the transaction that saves the state, after the run's row is
locked. If a rule here is broken, nothing of that save is kept.
"""

import json
from typing import Any
from uuid import UUID

import psycopg

from praxis.processes import this_process
from praxis.runtime.approval import NOT_SENT
from praxis.runtime.state import ProposedAction, RunState, ToolCallRecord
from praxis.runtime.store import ApprovalRefused


def _outcome(call: ToolCallRecord) -> str | None:
    if call.status == "ok":
        return "performed"
    if call.status == "error":
        sent = call.result != NOT_SENT
        return "not_performed" if sent else "not_sent"
    return "not_observed" if call.status == "not_observed" else None


def settle_record(
    conn: psycopg.Connection,
    action_id: UUID,
    outcome: str,
    result: dict[str, Any],
) -> bool:
    """Close an open record. Only a write that was found may also replace "not
    observed". Returns whether anything changed.
    """
    before = ["sending", "uncertain"]
    if outcome == "performed":
        before.append("not_observed")
    changed = conn.execute(
        "update action_records set status = %s, result = %s, "
        "settled_at = clock_timestamp() "
        "where action_id = %s and status = any(%s)",
        (outcome, json.dumps(result), action_id, before),
    )
    return changed.rowcount == 1



def sync_actions(conn: psycopg.Connection, state: RunState) -> None:
    calls = [call for call in state.tool_calls if call.action_id]
    if not calls:
        return
    if pending := state.pending:
        action = pending.action
        key = UUID(action.action_id)
        match pending.status, state.status:
            case "requested", "awaiting_approval":
                conn.execute(
                    "insert into approvals "
                    "(action_id, run_id, action, action_sha256, expires_at) "
                    "values (%s, %s, %s, %s, %s)",
                    (
                        key,
                        UUID(state.run_id),
                        action.text,
                        action.sha256,
                        action.expires_at,
                    ),
                )
            case "sending", "running":
                _use_approval(conn, state.run_id, action)
            case "sending", "interrupted":
                conn.execute(
                    "update action_records set status = 'uncertain' "
                    "where action_id = %s and status = 'sending'",
                    (key,),
                )
    for call in calls:
        if outcome := _outcome(call):
            settle_record(conn, UUID(call.action_id), outcome, call.result)
    if state.status == "failed":
        # Ended by an error in the middle of sending: nobody knows.
        conn.execute(
            "update action_records set status = 'uncertain' "
            "where status = 'sending' and action_id = any(%s)",
            ([UUID(call.action_id) for call in calls],),
        )
        conn.execute(
            "update approvals set status = case "
            "when expires_at <= clock_timestamp() then 'expired' "
            "else 'void' end "
            "where run_id = %s and status in ('pending', 'approved')",
            (UUID(state.run_id),),
        )


def _use_approval(
    conn: psycopg.Connection, run_id: str, action: ProposedAction
) -> None:
    """Once, for exactly this action, and only before it expires."""
    key = UUID(action.action_id)
    row = conn.execute(
        "select status, action_sha256, run_id, "
        "expires_at <= clock_timestamp() "
        "from approvals where action_id = %s for update",
        (key,),
    ).fetchone()
    if row is None or row[:3] != ("approved", action.sha256, UUID(run_id)):
        raise ApprovalRefused("approval_invalid")
    if row[3]:
        raise ApprovalRefused("approval_expired")
    conn.execute(
        "update approvals set status = 'used', used_at = clock_timestamp() "
        "where action_id = %s",
        (key,),
    )
    sender = this_process()
    conn.execute(
        "insert into action_records (action_id, sender) values (%s, %s)",
        (key, sender and json.dumps(sender)),
    )
