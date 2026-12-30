"""Where the benchmark runs: the real API and the real worker loop in one
process, apart from every other Praxis project.

- Its own schema, ``praxis_benchmark_<number>``. The ``praxis`` schema is never
  selected, and no other worker looks for work in this one.
- Tools come from the case's made-up tickets. The GitHub connector is never
  built, no GitHub token is read, and live mode is refused.
- The worker does one named job and stops. Any other waiting job stops it first.
"""

import os
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, Protocol

import psycopg
from fastapi import FastAPI
from fastapi.testclient import TestClient

from benchmarks.design.contracts import NUMBER, Case
from benchmarks.design.freeze import DESIGN_MODEL, RUN_MODEL
from praxis.api.briefs import DesignTerms, design_store_opener, design_terms
from praxis.api.projects import project_store_opener
from praxis.api.routes import store_opener
from praxis.api.terms import RunTerms, run_terms
from praxis.api.workflows import Rules, server_rules, version_store_opener
from praxis.claude import model_pin
from praxis.db import queue
from praxis.db.connection import connect, store_errors
from praxis.db.design_queue import interrupt_design
from praxis.db.designs import PostgresDesignStore
from praxis.db.migrate import migrate
from praxis.db.projects import PostgresProjectStore
from praxis.db.store import PostgresRunStore
from praxis.db.versions import PostgresVersionStore
from praxis.design.calls import DesignBudget, DesignModel
from praxis.design.claude_model import ClaudeDesigner
from praxis.main import create_app
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.model import Model
from praxis.runtime.state import ToolScope
from praxis.settings import (
    DatabaseSettings,
    ModelOptions,
    database_settings,
    design_settings,
    model_settings,
    tool_settings,
)
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.issues import issue_catalog
from praxis.tools.sandbox import sandbox_dispatcher
from praxis.workflow.validation import PlatformCaps
from praxis.worker import work

SCHEMA = f"praxis_benchmark_{NUMBER}"
SCOPE = ToolScope(mode="sandbox", resource="benchmark")


class LabError(RuntimeError):
    pass


@dataclass(frozen=True)
class Job:
    kind: Literal["task", "run"]
    id: str
    status: str

    @property
    def ended(self) -> bool:
        return self.status in ("succeeded", "failed") or (
            # A design task ends when interrupted. A run waits for an operator.
            self.kind == "task" and self.status == "interrupted"
        )


class Lab(Protocol):
    api: TestClient

    def jobs(self) -> tuple[Job, ...]:
        """Every design task and run there is, whatever its status."""
        ...

    def work(self, job_id: str, case: Case) -> None:
        """Do exactly this job."""
        ...

    def end(self, job: Job) -> None:
        """End a job whose worker died. Never repeats anything."""
        ...


def sandbox_tools(case: Case) -> ToolDispatcher:
    """The case's tickets, read-only. The scope is one no server uses."""
    tools = sandbox_dispatcher(
        case.issues, case.comments, name=SCOPE.resource
    )
    assert_harmless(tools)
    return tools


def assert_harmless(tools: ToolDispatcher) -> None:
    if tools.scope != SCOPE:
        raise LabError("the benchmark uses its own sandbox and nothing else")
    if any(tool.effect != "read" for tool in tools.catalog):
        raise LabError("the benchmark allows no tool that writes")


class _UntilEnded:
    """Passed to the worker as its stop signal: true once the job has ended."""

    def __init__(self, status: Callable[[], Job]) -> None:
        self._status, self._waited = status, 0

    @property
    def requested(self) -> bool:
        if self._status().ended:
            return True
        self._waited += 1
        # The first look comes before the claim. After that the job has ended,
        # or this worker cannot do it.
        if self._waited > 3:
            raise LabError("the worker did not finish the job; use `recover`")
        return False


def build_app(openers: dict[Callable, Callable]) -> FastAPI:
    """The product's API with other stores and fixed settings."""
    app = create_app(developer=False)
    app.dependency_overrides.update(openers)
    app.dependency_overrides[run_terms] = lambda: RunTerms(
        model_pin(RUN_MODEL), SCOPE, issue_catalog(), PlatformCaps()
    )
    app.dependency_overrides[server_rules] = lambda: Rules(
        issue_catalog(), PlatformCaps()
    )
    app.dependency_overrides[design_terms] = lambda: DesignTerms(
        model_pin(DESIGN_MODEL), DesignBudget()
    )
    return app


def local_client(app: FastAPI) -> TestClient:
    """No port is opened. The token exists only inside this process."""
    token = secrets.token_hex(32)
    os.environ["PRAXIS_API_TOKEN"] = token
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
        headers={"Authorization": f"Bearer {token}"},
    )


class PostgresLab:
    def __init__(
        self, settings: DatabaseSettings, model: Model, designer: DesignModel
    ) -> None:
        if settings.schema_name != SCHEMA:
            raise LabError("not the benchmark's schema")
        self._settings, self._model, self._designer = settings, model, designer
        self.api = local_client(
            build_app(
                {
                    project_store_opener: self._opener(PostgresProjectStore),
                    design_store_opener: self._opener(PostgresDesignStore),
                    version_store_opener: self._opener(PostgresVersionStore),
                    store_opener: self._opener(PostgresRunStore),
                }
            )
        )

    def _opener(self, store: Callable) -> Callable:
        @contextmanager
        def opened() -> Iterator[object]:
            with connect(self._settings) as conn:
                yield store(conn)

        return lambda: opened

    def jobs(self) -> tuple[Job, ...]:
        with connect(self._settings) as conn:
            return _jobs(conn)

    def work(self, job_id: str, case: Case) -> None:
        tools = sandbox_tools(case)
        with connect(self._settings) as conn:
            check_only_job(_jobs(conn), job_id)

            def status() -> Job:
                return next(job for job in _jobs(conn) if job.id == job_id)

            work(conn, self._model, tools, _UntilEnded(status), self._designer)

    def end(self, job: Job) -> None:
        with connect(self._settings) as conn:
            if job.kind == "task":
                interrupt_design(conn, job.id, force=True)
                return
            if job.status != "interrupted":
                queue.interrupt(conn, job.id, force=True)
            queue.fail(conn, job.id)


def check_only_job(jobs: tuple[Job, ...], job_id: str) -> None:
    open_ones = [job.id for job in jobs if not job.ended]
    if open_ones != [job_id]:
        raise LabError(
            f"expected only job {job_id} to be open, found {len(open_ones)}"
        )


def _jobs(conn: psycopg.Connection) -> tuple[Job, ...]:
    with store_errors():
        (schema,) = conn.execute("select current_schema()").fetchone()
        if schema != SCHEMA:
            raise LabError("the benchmark's schema does not exist; run `setup`")
        rows = conn.execute(
            "select 'task', id::text, status from design_tasks "
            "union all select 'run', id::text, status from runs"
        ).fetchall()
    return tuple(Job(*row) for row in rows)


# --- With real credentials. Never used by the tests. -------------------------------


def check_settings(design: ModelOptions, run: ModelOptions, mode: str) -> None:
    """The environment must agree with what was frozen."""
    if mode != "sandbox":
        raise LabError("PRAXIS_TOOL_MODE is live; the benchmark refuses that")
    for name, given, frozen in (
        ("PRAXIS_DESIGN_...", design, DESIGN_MODEL),
        ("PRAXIS_MODEL...", run, RUN_MODEL),
    ):
        same = {f: getattr(given, f) for f in ModelOptions.model_fields}
        if same != dict(frozen):
            raise LabError(f"the {name} settings are not the frozen ones")


def benchmark_database() -> DatabaseSettings:
    return database_settings().model_copy(update={"schema_name": SCHEMA})


def create_schema() -> list[str]:
    """A new schema with every migration. Refuses one that already exists."""
    settings = benchmark_database()
    with connect(settings) as conn:
        with store_errors():
            found = conn.execute(
                "select 1 from pg_namespace where nspname = %s", (SCHEMA,)
            ).fetchone()
        if found:
            raise LabError(f"the schema {SCHEMA} already exists")
        return migrate(conn, SCHEMA)


def open_lab() -> PostgresLab:
    design, run = design_settings(), model_settings()
    check_settings(design, run, tool_settings().mode)
    return PostgresLab(
        benchmark_database(), AnthropicModel(run), ClaudeDesigner(design)
    )


