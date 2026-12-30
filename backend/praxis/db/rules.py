"""What each restricted database role may do, and which rows it may see.

Usage, from backend/, with the administrator's login and never in hosting:

    python -m praxis.db.rules praxis_api praxis_worker

The roles must exist. They are created by hand, so that no program ever holds
their passwords and the right to create roles at once.

Two separate things: a *grant* says which tables and columns a role may touch, a
*policy* says which rows. The API's policies compare the owner named by the
connection, so that even a forgotten check in our code shows nobody else's rows.
"""

import argparse
import re
from typing import Literal

import psycopg
from psycopg import sql

from praxis.db.connection import connect, store_errors
from praxis.settings import database_settings

Kind = Literal["api", "worker", "demo"]

_ME = "nullif(current_setting('praxis.owner', true), '')"
_IS_WORKER = "current_setting('praxis.scope', true) = 'worker'"
_MINE: dict[Kind, str] = {
    "api": f"owner_id = {_ME}",
    "worker": "true",
    # One program is both, and says for each connection which it is.
    "demo": f"(owner_id = {_ME} or {_IS_WORKER})",
}

# A row can be seen if the row it belongs to can. The inner table has its own
# policy, so this always ends at the owner of a project or a run.
_THROUGH = {
    "documents": "project_id in (select id from projects)",
    "document_files": "document_id in (select id from documents)",
    "source_sets": "project_id in (select id from projects)",
    "source_set_documents": "project_id in (select id from projects)",
    "design_tasks": "project_id in (select id from projects)",
    "design_task_events": "task_id in (select id from design_tasks)",
    "process_briefs": "project_id in (select id from projects)",
    "brief_confirmations": "brief_id in (select id from process_briefs)",
    "workflow_versions": "project_id in (select id from projects)",
    "workflow_reviews": "version_id in (select id from workflow_versions)",
    "workflow_approvals": "version_id in (select id from workflow_versions)",
    "workflow_version_runs": "project_id in (select id from projects)",
    "run_events": "run_id in (select id from runs)",
    "jobs": "(run_id in (select id from runs) "
    "or design_task_id in (select id from design_tasks))",
    "approvals": "run_id in (select id from runs)",
    "action_records": "action_id in (select action_id from approvals)",
    "action_history": "action_id in (select action_id from action_records)",
    "sandbox_effects": "run_id in (select id from runs)",
    # Found by the hash of its whole content, so only by who already has it.
    "workflow_snapshots": "true",
    "model_spending": "true",
    "spending_switch": "true",
    "guest_sessions": "true",
}
TABLES = ("projects", "runs", *_THROUGH)

_RUN_STATE = (
    "checkpoint, status, active_role, model_pin, tool_mode, tool_resource, "
    "snapshot_id, updated_at"
)
_ACTION = "status, result, settled_at"
# `select ... for update` needs the right to update one column. The table's own
# trigger refuses every real change to a project.
_LOCK_PROJECT = {"projects": "id"}

_READS: dict[str, tuple[str, ...]] = {
    "api": tuple(
        t
        for t in TABLES
        if t not in ("document_files", "sandbox_effects", "guest_sessions")
    ),
    "worker": tuple(
        t for t in TABLES if t not in ("document_files", "guest_sessions")
    ),
}
_ADDS: dict[str, tuple[str, ...]] = {
    "api": (
        *("projects", "documents", "document_files", "source_sets"),
        *("source_set_documents", "design_tasks", "design_task_events"),
        *("jobs", "process_briefs", "brief_confirmations"),
        *("workflow_approvals", "workflow_version_runs"),
        *("workflow_snapshots", "runs", "run_events", "action_history"),
    ),
    "worker": (
        *("design_task_events", "process_briefs", "workflow_versions"),
        *("workflow_reviews", "run_events", "approvals", "action_records"),
        *("action_history", "sandbox_effects", "model_spending"),
    ),
}
_CHANGES: dict[str, dict[str, str]] = {
    "api": {
        **_LOCK_PROJECT,
        "runs": _RUN_STATE,
        "approvals": "status, decided_by, decided_at",
        "action_records": _ACTION,
    },
    "worker": {
        **_LOCK_PROJECT,
        "runs": _RUN_STATE,
        "approvals": "status, used_at",
        "action_records": _ACTION,
        "jobs": "status, claim_token, claimed_by, claimed_at, finished_at",
        "design_tasks": "status, failure_code, attempts, ended_at",
        "model_spending": "actual_usd, settled_at",
    },
}


def apply_rules(
    conn: psycopg.Connection, schema: str, roles: dict[str, Kind]
) -> None:
    """Replace all rules for these roles, all or nothing. Run it again after
    every migration: a new table is closed until it is named here.
    """
    with store_errors(), conn.transaction():
        for role, kind in roles.items():
            _apply(conn, schema, role, kind)


def _apply(
    conn: psycopg.Connection, schema: str, role: str, kind: Kind
) -> None:
    def run(text: str, **names: str) -> None:
        conn.execute(
            sql.SQL(text).format(
                schema=sql.Identifier(schema),
                role=sql.Identifier(role),
                **{name: sql.Identifier(value) for name, value in names.items()},
            )
        )

    owns_the_tables = kind == "demo"
    if not owns_the_tables:
        run("revoke all on all tables in schema {schema} from {role}")
        run("grant usage on schema {schema} to {role}")
        for table in _READS[kind]:
            run("grant select on {schema}.{table} to {role}", table=table)
        for table in _ADDS[kind]:
            run("grant insert on {schema}.{table} to {role}", table=table)
        for table, columns in _CHANGES[kind].items():
            run(
                f"grant update ({columns}) on {{schema}}.{{table}} to {{role}}",
                table=table,
            )
    for table in TABLES:
        rows = _MINE[kind] if table in ("projects", "runs") else _THROUGH[table]
        if owns_the_tables:  # otherwise the rules would not apply to it
            run(
                "alter table {schema}.{table} force row level security",
                table=table,
            )
        run(
            "drop policy if exists {policy} on {schema}.{table}",
            policy=f"{role}_rows",
            table=table,
        )
        run(
            "create policy {policy} on {schema}.{table} for all to {role} "
            f"using ({rows}) with check ({rows})",
            policy=f"{role}_rows",
            table=table,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("api_role")
    parser.add_argument("worker_role")
    names = parser.parse_args()
    for name in (names.api_role, names.worker_role):
        if not re.fullmatch(r"praxis_[a-z_]{1,40}", name):
            parser.error("role names start with praxis_")
    settings = database_settings()
    with connect(settings) as conn:
        apply_rules(
            conn,
            settings.schema_name,
            {names.api_role: "api", names.worker_role: "worker"},
        )
    print("rules applied")


if __name__ == "__main__":
    main()
