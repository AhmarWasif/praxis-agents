"""Operator commands for runs and design tasks whose worker stopped partway.

Usage, from backend/:
python -m praxis.recover {list,interrupt,resume,reconcile,recheck,fail,interrupt-design}

`reconcile` is for a run that stopped while an approved write was being sent. It
settles the outcome only if the write cannot arrive any more, and continues the
run. `recheck` looks again for writes that stayed unknown, also after their run has
ended. Neither ever sends anything.

A design task has no `resume`: it ends, and the owner may ask for a new one.

Nothing here detects a crash. A dead worker and a slow one look the same in
the database, so a person has to check and decide.
"""

import argparse
import sys
from collections.abc import Callable, Sequence

import psycopg
from pydantic import ValidationError

from praxis.db import design_queue, queue
from praxis.db.connection import connect
from praxis.db.effects import PostgresEffects
from praxis.db.store import PostgresRunStore
from praxis.runtime.recovery import RecoveryRefused, check_resumable
from praxis.runtime.store import StoreError
from praxis.settings import (
    DatabaseSettings,
    database_settings,
    tool_settings,
)
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.server import connect_tools


_OUTCOMES = {
    "performed": "it happened",
    "not_performed": "it was refused and did not happen",
    "not_sent": "it was not sent; the worker recorded that itself",
    "not_observed": "it was not found. That does not prove that it never "
    "happened; `recheck` can look again later",
}


def main(
    argv: Sequence[str] | None = None,
    settings: DatabaseSettings | None = None,
    connect_to: Callable[[psycopg.Connection], ToolDispatcher] | None = None,
) -> int:
    """Returns 0, or 1 if the request was refused or could not be done."""
    arguments = _parser().parse_args(argv)
    try:
        with connect(settings or database_settings()) as conn:
            _run(conn, arguments, connect_to or _server_tools)
    except RecoveryRefused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    except StoreError as error:
        # The change may have been saved if the connection broke at the end.
        print(f"failed: {error}; check with `list`", file=sys.stderr)
        return 1
    except ValidationError:
        print(
            "the database settings or tool settings are missing or invalid",
            file=sys.stderr,
        )
        return 1
    return 0


def _server_tools(conn: psycopg.Connection) -> ToolDispatcher:
    return connect_tools(tool_settings(), PostgresEffects(conn))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m praxis.recover",
        description="Recover runs by hand. Nothing here is automatic.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show everything that has not ended")
    for name, text in (
        ("interrupt", "take a run away from its worker"),
        ("resume", "queue an interrupted run again"),
        ("reconcile", "look whether an uncertain write happened"),
        ("recheck", "look again for writes that stayed unknown"),
        ("fail", "end an interrupted run for good"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("run_id")
        if name == "interrupt":
            command.add_argument(
                "--force",
                action="store_true",
                help="even if the worker was active recently",
            )
    command = commands.add_parser(
        "interrupt-design", help="end a design task for good"
    )
    command.add_argument("task_id")
    command.add_argument(
        "--force",
        action="store_true",
        help="even if the worker was active recently",
    )
    return parser


def _run(
    conn: psycopg.Connection,
    arguments: argparse.Namespace,
    connect_to: Callable[[psycopg.Connection], ToolDispatcher],
) -> None:
    match arguments.command:
        case "list":
            _list(conn)
            _list_designs(conn)
            _list_unknown_writes(conn)
        case "interrupt-design":
            design_queue.interrupt_design(
                conn, arguments.task_id, force=arguments.force
            )
            print("ended; ask for a new one through the API if you want it")
        case "interrupt":
            queue.interrupt(conn, arguments.run_id, force=arguments.force)
            print(f"interrupted; now {_choices(conn, arguments.run_id)}")
        case "resume":
            queue.resume(conn, arguments.run_id)
            print("queued; a worker with matching settings will continue it")
        case "reconcile":
            outcome = queue.reconcile(
                conn, arguments.run_id, connect_to(conn)
            )
            print(_OUTCOMES[outcome])
            print("queued; the run continues with that result")
        case "recheck":
            seen = queue.recheck(conn, arguments.run_id, connect_to(conn))
            for action_id, found in seen.items():
                print(
                    f"{action_id}: "
                    + ("found; recorded" if found else "still not found")
                )
        case "fail":
            queue.fail(conn, arguments.run_id)
            print("marked failed")
            if any(r == arguments.run_id for r, _ in queue.unknown_writes(conn)):
                print("its write stays unknown; `recheck` looks for it again")


def _list(conn: psycopg.Connection) -> None:
    runs = queue.unfinished(conn)
    if not runs:
        print("no unfinished runs")
        return
    for run in runs:
        scope = f"{run.scope.mode}:{run.scope.resource}" if run.scope else "none"
        print(f"{run.run_id}  {run.status}")
        print(f"  model {run.model_pin.model}, tools {scope}")
        if run.job == "claimed":
            seconds = int(run.quiet.total_seconds())
            print(f"  held by {run.worker}, last activity {seconds} s ago")
        elif run.job == "queued":
            print("  waiting for a worker with these settings")
        elif run.status == "awaiting_approval":
            print("  waiting for the owner's decision, through the API")
        else:
            print(f"  waiting for you: {_choices(conn, run.run_id)}")
    print(
        "\nA quiet worker may be slow rather than dead. Check its process "
        "before using `interrupt`."
    )


def _list_designs(conn: psycopg.Connection) -> None:
    for task in design_queue.unfinished_designs(conn):
        print(f"\ndesign task {task.task_id}  {task.status}")
        print(f"  model {task.model_pin.model}")
        if task.status == "running":
            seconds = int(task.quiet.total_seconds())
            print(f"  held by {task.worker}, last activity {seconds} s ago")
            print("  if its worker is dead: use `interrupt-design`")
        else:
            print("  waiting for a worker with these settings")


def _list_unknown_writes(conn: psycopg.Connection) -> None:
    for run_id, number in queue.unknown_writes(conn):
        print(f"\nrun {run_id}: {number} write(s) with unknown outcome")
        print("  they may have happened, or may still; use `recheck`")


def _choices(conn: psycopg.Connection, run_id: str) -> str:
    state = PostgresRunStore(conn).load(run_id)
    if state.pending and state.pending.status == "sending":
        return (
            "use `reconcile`: a write may or may not have happened. `fail` "
            "ends the run and leaves that open"
        )
    try:
        check_resumable(state)
    except RecoveryRefused as error:
        return f"use `fail` ({error})"
    return "use `resume` or `fail`"


if __name__ == "__main__":
    sys.exit(main())
