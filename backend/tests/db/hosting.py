"""Both hosted environments on throwaway schemas, for tests.

Roles belong to the whole database, so nothing here creates one. Two that
Supabase always has, which may bypass nothing and see nothing of ours, are lent
rights inside a throwaway schema only: ``anon`` stands for the API or the demo,
``authenticated`` for the worker.
"""

import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from psycopg import sql

from demo.main import Crew, build
from demo.replies import COMMENTS, ISSUES, LABELS, DemoClaude
from demo.stage import Stage
from praxis.api import (
    approvals,
    briefs,
    overview,
    projects,
    routes,
    spending,
    workflows,
)
from praxis.db.connection import connect
from praxis.db.effects import PostgresEffects
from praxis.db.rules import apply_rules
from praxis.db.spending import PostgresSpending
from praxis.design.claude_model import ClaudeDesigner
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.settings import (
    DatabaseSettings,
    ModelSettings,
    SpendingLimits,
    database_settings,
    design_options,
    model_options,
)
from praxis.spending import Metered
from praxis.tools.sandbox import DEMO_SCOPE, sandbox_dispatcher
from praxis.worker import StopRequest, work
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)

API, WORKER = "anon", "authenticated"


def restrict(
    database: DatabaseSettings,
) -> tuple[DatabaseSettings, DatabaseSettings]:
    """Settings of the API and of the worker, each with its own role."""
    with connect(database) as conn:
        apply_rules(
            conn, database.schema_name, {API: "api", WORKER: "worker"}
        )
    return (
        database.model_copy(update={"role_name": API}),
        database.model_copy(update={"role_name": WORKER}),
    )


@contextmanager
def api_uses(settings: DatabaseSettings) -> Iterator[None]:
    """The API as it is, with these settings instead of the environment's."""
    with pytest.MonkeyPatch.context() as patch:
        for module in (
            *(approvals, briefs, overview, projects),
            *(routes, spending, workflows),
        ):
            patch.setattr(module, "database_settings", lambda: settings)
        for name in list(os.environ):
            if name.startswith(("PRAXIS_MODEL", "PRAXIS_DESIGN", "PRAXIS_TOOL")):
                patch.delenv(name)
        yield


@contextmanager
def working(settings, limits=SpendingLimits()):
    """The real worker loop, metered, with prepared replies."""
    stop, broken = StopRequest(), []

    def loop():
        claude = DemoClaude()

        def scripted(options):
            return ModelSettings(api_key="no-key", **dict(options))

        try:
            with connect(settings) as conn:
                book = PostgresSpending(conn)
                run = AnthropicModel(
                    scripted(model_options({})), transport=claude.transport()
                )
                design = ClaudeDesigner(
                    scripted(design_options({})), transport=claude.transport()
                )
                tools = sandbox_dispatcher(
                    ISSUES,
                    COMMENTS,
                    name=DEMO_SCOPE.resource,
                    effects=PostgresEffects(conn),
                    labels=LABELS,
                )
                work(
                    conn,
                    Metered(run, book, "run", limits),
                    tools,
                    stop,
                    Metered(design, book, "design", limits),
                )
        except BaseException as error:
            broken.append(error)

    thread = threading.Thread(target=loop)
    thread.start()
    try:
        yield
    finally:
        stop.requested = True
        thread.join(timeout=30)
        assert not broken, broken


@contextmanager
def demo_program(
    keys: tuple[str, ...], claude: Callable[[], DemoClaude]
) -> Iterator[tuple[FastAPI, Stage]]:
    """The demo's own program in a schema that its role owns the tables of."""
    admin = database_settings().model_copy(
        update={"schema_name": new_schema_name()}
    )
    with connect(admin) as conn:
        create_test_schema(conn, admin.schema_name)
        try:
            conn.execute(
                sql.SQL("grant usage, create on schema {} to {}").format(
                    sql.Identifier(admin.schema_name), sql.Identifier(API)
                )
            )
            stage = Stage(admin.model_copy(update={"role_name": API}))
            assert stage.clean_if_due()
            # Or a test at 04:00 UTC would lose its guests.
            stage._clean_until = datetime.now(UTC) + timedelta(days=1)
            crew = Crew(stage, claude)
            app = build(stage, crew, keys)
            crew.start()
            try:
                yield app, stage
            finally:
                crew.stop()
        finally:
            drop_test_schema(conn, admin.schema_name)
