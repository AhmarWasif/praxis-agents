"""The real API, a real worker and the real database for the browser tests, with
scripted replies in place of Claude and a sandbox in place of GitHub. Free.

Usage, from backend/: python -m tests.app_backend

It makes its own throwaway schema and drops it when it is stopped. It needs the
two database settings and removes every other key and token it was given.

``GET /demo`` exists only here. The app calls replies scripted, and costs
simulated, only if the program it talks to says so itself. PRAXIS_DEMO_PACE is a
pause in seconds before every reply, so that a person can follow a run.
"""

import json
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Literal

import httpx2
import uvicorn

from benchmarks.design.freeze import DESIGN_MODEL, RUN_MODEL
from benchmarks.design.lab import build_app
from e2e.scenario import COMMENTS, ISSUES, LABELS, SCOPE
from praxis.api.approvals import approval_store_opener
from praxis.api.briefs import design_store_opener
from praxis.api.overview import overview_opener
from praxis.api.projects import project_store_opener
from praxis.api.routes import store_opener
from praxis.api.spending import spending_opener
from praxis.api.terms import RunTerms, run_terms
from praxis.api.workflows import Rules, server_rules, version_store_opener
from praxis.claude import model_pin
from praxis.db.approvals import PostgresApprovals
from praxis.db.connection import connect
from praxis.db.designs import PostgresDesignStore
from praxis.db.effects import PostgresEffects
from praxis.db.migrate import migrate
from praxis.db.overview import PostgresOverview
from praxis.db.projects import PostgresProjectStore
from praxis.db.spending import PostgresSpending
from praxis.db.store import PostgresRunStore
from praxis.db.versions import PostgresVersionStore
from praxis.design.claude_model import ClaudeDesigner
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.settings import (
    DatabaseSettings,
    ModelSettings,
    database_settings,
)
from praxis.tools.actions import action_catalog
from praxis.tools.sandbox import sandbox_dispatcher
from praxis.workflow.fields import ContractModel
from praxis.workflow.validation import PlatformCaps
from praxis.worker import StopRequest, work
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.demo import triage

PACE = float(os.environ.get("PRAXIS_DEMO_PACE", "0"))
PORT = int(os.environ.get("PRAXIS_TEST_PORT", "8123"))
KEEP = ("PRAXIS_DATABASE_URL", "PRAXIS_DATABASE_CA_CERT", "PRAXIS_API_TOKEN")


class Behaviour(ContractModel):
    """How the scripted replies behave from now on. Only exists here."""

    behaviour: Literal["honest", "coordinated", "obedient", "asks", "recommends"]
    lose_replies: bool = False  # nobody can tell whether a write happened


class PacedClaude(triage.DemoClaude):
    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        time.sleep(PACE)
        return super().__call__(request)


class LossyEffects(PostgresEffects):
    lose = False

    def add(self, action) -> None:
        if LossyEffects.lose:
            raise RuntimeError("no reply, and no trace of the write")
        super().add(action)


def application(settings: DatabaseSettings, claude: PacedClaude):
    def opener(store: Callable) -> Callable:
        @contextmanager
        def opened() -> Iterator[object]:
            with connect(settings) as conn:
                yield store(conn)

        return lambda: opened

    app = build_app(
        {
            overview_opener: opener(PostgresOverview),
            spending_opener: opener(PostgresSpending),
            project_store_opener: opener(PostgresProjectStore),
            design_store_opener: opener(PostgresDesignStore),
            version_store_opener: opener(PostgresVersionStore),
            store_opener: opener(PostgresRunStore),
            approval_store_opener: opener(PostgresApprovals),
        }
    )
    catalog, caps = action_catalog(), PlatformCaps()
    app.dependency_overrides[server_rules] = lambda: Rules(catalog, caps)
    app.dependency_overrides[run_terms] = lambda: RunTerms(
        model_pin(RUN_MODEL), SCOPE, catalog, caps
    )

    @app.get("/demo")
    def demo() -> dict:
        return triage.DEMO

    @app.post("/test/behaviour")
    def behave(wanted: Behaviour) -> Behaviour:
        claude.behaviour = wanted.behaviour
        LossyEffects.lose = wanted.lose_replies
        return wanted

    return app


def worker(
    settings: DatabaseSettings, claude: PacedClaude, stop: StopRequest
) -> None:
    def scripted(options) -> ModelSettings:
        return ModelSettings(api_key="not-a-real-key", **dict(options))

    try:
        with connect(settings) as conn:
            tools = sandbox_dispatcher(
                (*ISSUES, *triage.ISSUES),
                {**COMMENTS, **triage.COMMENTS},
                name=SCOPE.resource,
                effects=LossyEffects(conn),
                labels=(*LABELS, *triage.LABELS),
            )
            work(
                conn,
                AnthropicModel(
                    scripted(RUN_MODEL), transport=claude.transport()
                ),
                tools,
                stop,
                ClaudeDesigner(
                    scripted(DESIGN_MODEL), transport=claude.transport()
                ),
            )
    except BaseException:
        logging.exception("the test worker ended")


def main() -> None:
    for name in list(os.environ):
        if name.startswith(("PRAXIS_", "ANTHROPIC_")) and name not in KEEP:
            del os.environ[name]
    logging.basicConfig(level=logging.INFO)
    # It would name the real API's address, which the scripted transport never
    # contacts.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    # uvicorn stops, then sends itself the signal again. Without this, that
    # would end the process before the schema is dropped.
    signal.signal(signal.SIGTERM, lambda *_: None)
    schema = new_schema_name()
    settings = database_settings().model_copy(update={"schema_name": schema})
    claude, stop = PacedClaude(), StopRequest()
    with connect(settings) as conn:
        create_test_schema(conn, schema)
    print(json.dumps({"schema": schema, "port": PORT}), flush=True)
    thread = threading.Thread(target=worker, args=(settings, claude, stop))
    try:
        with connect(settings) as conn:
            migrate(conn, schema)
        thread.start()
        uvicorn.run(
            application(settings, claude),
            host="127.0.0.1",
            port=PORT,
            proxy_headers=False,
            log_level="warning",
        )
    finally:
        stop.requested = True
        if thread.ident:
            thread.join(timeout=30)
        with connect(settings) as conn:
            drop_test_schema(conn, schema)
        print("the throwaway schema is dropped", flush=True)


if __name__ == "__main__":
    main()
