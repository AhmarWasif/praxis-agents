"""The public demo: the product's own API and worker, with prepared replies in
place of Claude and made-up tickets in place of GitHub.

Usage, from backend/: python -m demo.main

It holds no key for Claude and none for GitHub, and its database login reaches
one schema only. A guest can do no more than play with their own session.

When nobody has changed anything for a while the workers close their database
connections, so that the host can put this program to sleep.
"""

import asyncio
import logging
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from typing import Any

import anyio.to_thread
from fastapi import FastAPI, Request
from pydantic import ValidationError
from starlette.responses import JSONResponse

from demo import replies
from demo.stage import (
    MAX_DESIGN_TASKS,
    MAX_PROJECTS,
    MAX_RUNS,
    Stage,
)
from e2e import scenario
from praxis.api import (
    approvals,
    briefs,
    overview,
    projects,
    routes,
    spending,
    workflows,
)
from praxis.api.access import HostedGate, Refused, error_response
from praxis.api.owner import Asked, owned_connection
from praxis.api.terms import RunTerms, run_terms
from praxis.claude import model_pin
from praxis.db.approvals import PostgresApprovals
from praxis.db.connection import connect
from praxis.db.designs import PostgresDesignStore
from praxis.db.effects import PostgresEffects
from praxis.db.overview import PostgresOverview
from praxis.db.projects import PostgresProjectStore
from praxis.db.spending import PostgresSpending
from praxis.db.store import PostgresRunStore
from praxis.db.versions import PostgresVersionStore
from praxis.design.claude_model import ClaudeDesigner
from praxis.design.tasks import Conflict
from praxis.hosting import WrongSetup, prepare
from praxis.main import create_app, serve_hosted
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.state import ToolScope
from praxis.settings import (
    DatabaseSettings,
    ModelOptions,
    ModelSettings,
    database_settings,
    gateway_settings,
)
from praxis.tools.actions import action_catalog
from praxis.tools.sandbox import sandbox_dispatcher
from praxis.worker import work
from praxis.workflow.validation import PlatformCaps

SCHEMA = "praxis_demo"
SAMPLE = replies.DEMO["document"]["text"].encode()
SCOPE = ToolScope(mode="sandbox", resource="demo")
RUN_MODEL = ModelOptions()
DESIGN_MODEL = ModelOptions(max_output_tokens=16_000, timeout_seconds=300)
WORKERS = 2
AWAKE_SECONDS = 60.0
CHECK_SECONDS = 60.0

NEW_SESSION = "/guest-sessions"
# What makes one more of something that is limited for each session.
_LIMITED = {
    "/projects": ("projects", MAX_PROJECTS),
    "/projects/{project_id}/briefs": ("design_tasks", MAX_DESIGN_TASKS),
    "/briefs/{brief_id}/designs": ("design_tasks", MAX_DESIGN_TASKS),
    "/workflow-versions/{version_id}/edits": (
        "design_tasks",
        MAX_DESIGN_TASKS,
    ),
    "/workflow-versions/{version_id}/runs": ("runs", MAX_RUNS),
}

log = logging.getLogger("praxis.demo")


class DemoLimit(Conflict):
    code = "demo_limit"


class SampleOnly(Conflict):
    """The prepared replies fit one document."""

    code = "demo_sample_only"


class Crew:
    """The workers. They sleep until a request may have made work for them."""

    def __init__(
        self,
        stage: Stage,
        claude: Callable[[], replies.DemoClaude],
        effects: type[PostgresEffects] = PostgresEffects,
    ) -> None:
        self._stage, self._claude, self._effects = stage, claude, effects
        self._awake = threading.Event()
        self._called = 0.0
        self._over = False
        self._threads = [
            threading.Thread(target=self._loop, name=f"demo-{n}")
            for n in range(WORKERS)
        ]

    def start(self) -> None:
        self.call()  # something may be left from before a restart
        for thread in self._threads:
            thread.start()

    def call(self) -> None:
        self._called = time.monotonic()
        self._awake.set()

    def stop(self) -> None:
        self._over = True
        self._awake.set()
        for thread in self._threads:
            if thread.ident:
                thread.join(timeout=20)

    @property
    def requested(self) -> bool:
        """Asked by ``work`` before each job: whether to leave."""
        return (
            self._over
            or self._stage.door.closing
            or time.monotonic() - self._called > AWAKE_SECONDS
        )

    def _loop(self) -> None:
        while True:
            self._awake.wait()
            if self._over:
                return
            try:
                with self._stage.door.enter():
                    self._work()
                if self._stage.door.closing:
                    continue
                if self._stage.waiting():
                    self.call()
            except Exception as error:
                log.error("a worker stopped: %s", type(error).__name__)
                time.sleep(2)
                continue
            self._rest()

    def _rest(self) -> None:
        """Wait for the next call, unless one came at this very moment."""
        self._awake.clear()
        if self._over or time.monotonic() - self._called <= AWAKE_SECONDS:
            self._awake.set()

    def _work(self) -> None:
        claude = self._claude()

        def scripted(options: ModelOptions) -> ModelSettings:
            return ModelSettings(api_key="there-is-no-key", **dict(options))

        with connect(self._stage.settings, scope="worker") as conn:
            tools = sandbox_dispatcher(
                (*scenario.ISSUES, *replies.ISSUES),
                {**scenario.COMMENTS, **replies.COMMENTS},
                name=SCOPE.resource,
                effects=self._effects(conn),
                labels=(*scenario.LABELS, *replies.LABELS),
            )
            work(
                conn,
                AnthropicModel(
                    scripted(RUN_MODEL), transport=claude.transport()
                ),
                tools,
                self,
                ClaudeDesigner(
                    scripted(DESIGN_MODEL), transport=claude.transport()
                ),
            )


class PacedClaude(replies.DemoClaude):
    """A pause before every reply, so that a person can follow a run."""

    seconds = 1.4

    def __call__(self, request: Any) -> Any:
        time.sleep(self.seconds)
        return super().__call__(request)


def build(stage: Stage, crew: Crew, keys: tuple[str, ...]) -> FastAPI:
    gate = HostedGate(keys, stage.identify, unnamed=frozenset({NEW_SESSION}))
    one_at_a_time = asyncio.Lock()

    async def limited(request: Request) -> AsyncIterator[None]:
        """Counting and adding must not mix with those of another request."""
        if request.method == "GET":
            yield
            return
        guest = request.scope["praxis.owner"]
        path = request.scope["route"].path
        if path != NEW_SESSION and not stage.count_change(guest):
            raise DemoLimit(what="changes")
        if path not in _LIMITED:
            yield
        else:
            table, most = _LIMITED[path]
            async with one_at_a_time:
                if not await anyio.to_thread.run_sync(
                    stage.room_for, guest, table, most
                ):
                    raise DemoLimit(what=table, most=most)
                yield
        crew.call()

    async def sample_only(request: Request) -> None:
        path = request.scope["route"].path
        if request.method != "POST" or "/documents" not in path:
            return
        # Pasted text has no headings, which the prepared replies refer to.
        if (
            path.endswith("/text")
            or request.headers.get("x-file-name") != replies.DOCUMENT.name
            or await request.body() != SAMPLE
        ):
            raise SampleOnly()

    app = create_app(hosted_gate=gate, checks=(sample_only, limited))

    def opener(store: Callable) -> Callable:
        def opener_for(asked: Asked) -> Callable:
            @contextmanager
            def opened() -> Iterator[Any]:
                with (
                    stage.door.enter(10),
                    owned_connection(stage.settings, asked) as conn,
                ):
                    yield store(conn, asked)

            return opened

        return opener_for

    def plain(store: Callable) -> Callable:
        return opener(lambda conn, _: store(conn))

    catalog, caps = action_catalog(), PlatformCaps()
    app.dependency_overrides.update(
        {
            overview.overview_opener: plain(PostgresOverview),
            projects.project_store_opener: plain(PostgresProjectStore),
            briefs.design_store_opener: plain(PostgresDesignStore),
            workflows.version_store_opener: plain(PostgresVersionStore),
            routes.store_opener: plain(PostgresRunStore),
            spending.spending_opener: plain(PostgresSpending),
            approvals.approval_store_opener: opener(
                lambda conn, asked: PostgresApprovals(
                    conn, decided_by=asked.owner
                )
            ),
            workflows.server_rules: lambda: workflows.Rules(catalog, caps),
            run_terms: lambda: RunTerms(
                model_pin(RUN_MODEL), SCOPE, catalog, caps
            ),
            briefs.design_terms: lambda: briefs.DesignTerms(
                model_pin(DESIGN_MODEL), briefs.DesignBudget()
            ),
        }
    )

    @app.exception_handler(Refused)
    def refused(_: Request, error: Refused) -> JSONResponse:
        return error_response(error.status, error.code)

    @app.get("/demo")
    def demo() -> dict[str, Any]:
        return replies.DEMO

    @app.post(NEW_SESSION, status_code=201)
    def new_session() -> dict[str, str]:
        return {"session": stage.new_guest()}

    return app


def serve(
    settings: DatabaseSettings, keys: tuple[str, ...], pace: float
) -> None:
    stage = Stage(settings)
    stage.clean_if_due()
    PacedClaude.seconds = pace
    crew = Crew(stage, PacedClaude)
    crew.start()
    try:
        serve_hosted(build(stage, crew, keys))
    finally:
        crew.stop()


def main() -> int:
    logging.basicConfig(
        stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s"
    )
    try:
        prepare("demo")
        settings = database_settings().model_copy(
            update={"schema_name": SCHEMA}
        )
        keys = tuple(k.get_secret_value() for k in gateway_settings().keys)
        serve(settings, keys, PacedClaude.seconds)
    except WrongSetup as error:
        log.error("not started: %s", error)
        return 1
    except ValidationError as error:
        fields = [".".join(map(str, e["loc"])) for e in error.errors()]
        log.error("not started: invalid %s", ", ".join(fields))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
