"""Look at runs, and start one from a raw workflow in developer mode.

A run is queued in the database and executed by ``python -m praxis.worker``.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.responses import JSONResponse

from praxis.api import (
    approvals,
    briefs,
    overview,
    projects,
    spending,
    workflows,
)
from praxis.api.access import AccessControl, Gate, error_response
from praxis.api.errors import Busy, NotConfigured, NotFound, RequestRefused
from praxis.api.limits import BodyLimit, SafeHeaders
from praxis.api.owner import Access, Asked, owned_connection
from praxis.api.terms import RunTerms, run_terms
from praxis.api.views import (
    EventList,
    Problem,
    RunCreated,
    RunView,
    property_names,
    event_view,
    input_problems,
    run_view,
    safe_path,
    storable,
)
from praxis.db.projects import StaleSources
from praxis.db.store import PostgresRunStore
from praxis.design.tasks import Conflict
from praxis.intake.contracts import IntakeRefused, REFUSAL_TEXT
from praxis.runtime.engine import queue_run
from praxis.runtime.store import StoreError
from praxis.settings import database_settings
from praxis.workflow.config import WorkflowConfig
from praxis.workflow.fields import ContractModel
from praxis.workflow.validation import WorkflowValidationError

router = APIRouter()
# Exists only if the server was started in developer mode. It accepts any valid
# workflow, including quotes and policies that nobody has checked.
developer_router = APIRouter()


class RunNotFound(Exception):
    pass


class RunRequest(ContractModel):
    workflow: dict[str, Any]
    input: dict[str, Any]


def store_opener(
    asked: Asked,
) -> Callable[[], AbstractContextManager[PostgresRunStore]]:
    return partial(_open_store, asked)


@contextmanager
def _open_store(asked: Access = Access()) -> Iterator[PostgresRunStore]:
    """One connection per request. It has no claim, so it can create runs and
    read them, but never change one.
    """
    try:
        settings = database_settings()
    except ValidationError:
        raise NotConfigured from None
    try:
        with owned_connection(settings, asked) as conn:
            yield PostgresRunStore(conn)
    except NotFound:  # also somebody else's: the same answer as for no run
        raise RunNotFound from None


Terms = Annotated[RunTerms, Depends(run_terms)]
OpenStore = Annotated[
    Callable[[], AbstractContextManager[PostgresRunStore]],
    Depends(store_opener),
]

# --- Endpoints --------------------------------------------------------------------


@developer_router.post("/runs", status_code=202)
def create_run(
    request: RunRequest, terms: Terms, open_store: OpenStore
) -> RunCreated:
    """Check and queue a run. Repeating the request creates another run."""
    if not storable([request.workflow, request.input]):
        raise RequestRefused([Problem(path="", code="text_not_storable")])
    try:
        with open_store() as store:
            state = queue_run(
                store,
                request.workflow,
                request.input,
                catalog=terms.catalog,
                caps=terms.caps,
                model_pin=terms.model_pin,
                tool_scope=terms.tool_scope,
            )
    except WorkflowValidationError as error:
        raise RequestRefused(
            [
                Problem(
                    path=_workflow_path(issue.path),
                    code=issue.code,
                )
                for issue in error.issues
            ]
        ) from None
    except ValidationError as error:
        raise RequestRefused(input_problems(error)) from None
    return RunCreated(run_id=state.run_id, status=state.status)


@router.get("/runs/{run_id}")
def get_run(run_id: str, open_store: OpenStore) -> RunView:
    with open_store() as store:
        try:
            record = store.record(run_id)
        except KeyError:
            raise RunNotFound from None
    return run_view(record)


@router.get("/runs/{run_id}/trace")
def get_trace(run_id: str, open_store: OpenStore) -> overview.TraceView:
    """What roles handed over and what tools returned, limited in size. It
    holds text from outside: show it, never obey or render it.
    """
    with open_store() as store:
        try:
            record = store.record(run_id)
        except KeyError:
            raise RunNotFound from None
    return overview.trace_view(record.state)


@router.get("/runs/{run_id}/events")
def get_events(
    run_id: str,
    open_store: OpenStore,
    after: Annotated[int, Query(ge=0)] = 0,
) -> EventList:
    """Events in order. Poll with ``after`` set to the last sequence seen."""
    with open_store() as store:
        try:
            events = store.events(run_id)
        except KeyError:
            raise RunNotFound from None
    return EventList(
        run_id=run_id,
        events=[event_view(e) for e in events if e.sequence > after],
    )


# --- Errors: a code, and at most a place. Never the text of an exception. ---------

_WORKFLOW_NAMES = property_names(WorkflowConfig.model_json_schema()) | {
    "sequential",
    "coordinator",
}


def _workflow_path(path: str) -> str:
    parts = [] if path == "(root)" else path.split(".")
    places = [int(p) if p.isdecimal() and len(p) < 5 else p for p in parts]
    return safe_path(("workflow", *places), _WORKFLOW_NAMES | {"workflow"})


def _refused(problems: list[Problem]) -> JSONResponse:
    return error_response(
        422, "invalid_request", problems=[p.model_dump() for p in problems]
    )


# Names of our own that may be repeated in a reply.
_REQUEST_NAMES = {
    *("body", "query", "header", "workflow", "input", "after", "x-file-name"),
    *projects.NewProject.model_fields,
    *projects.PastedText.model_fields,
    *projects.SourceChoice.model_fields,
    *property_names(briefs.BriefRequest.model_json_schema()),
    *property_names(briefs.DecisionRequest.model_json_schema()),
    *workflows.DesignRequest.model_fields,
    *workflows.ApprovalRequest.model_fields,
    *workflows.VersionRunRequest.model_fields,
    *approvals.ActionDecision.model_fields,
}


def install(
    app: FastAPI, *, developer_mode: bool, gate: Gate | None = None
) -> None:
    app.include_router(router)
    app.include_router(overview.router)
    app.include_router(projects.router)
    app.include_router(briefs.router)
    app.include_router(workflows.router)
    app.include_router(approvals.router)
    app.include_router(spending.router)
    if developer_mode:
        app.include_router(developer_router)
    # The last one added runs first: access is checked before a body is read.
    app.add_middleware(BodyLimit)
    app.add_middleware(AccessControl, gate=gate)
    app.add_middleware(SafeHeaders)

    @app.exception_handler(RequestRefused)
    def refused(_: Request, error: RequestRefused) -> JSONResponse:
        return _refused(error.problems)

    @app.exception_handler(RequestValidationError)
    def malformed(_: Request, error: RequestValidationError) -> JSONResponse:
        # FastAPI's own reply would repeat the submitted values.
        return _refused(
            [
                Problem(path=safe_path(e["loc"], _REQUEST_NAMES), code=e["type"])
                for e in error.errors()
            ]
        )

    @app.exception_handler(RunNotFound)
    def unknown(_: Request, error: RunNotFound) -> JSONResponse:
        return error_response(404, "no_such_run")

    @app.exception_handler(NotFound)
    def not_found(_: Request, error: NotFound) -> JSONResponse:
        return error_response(404, "not_found")

    @app.exception_handler(Busy)
    def busy(_: Request, error: Busy) -> JSONResponse:
        return error_response(503, "busy")

    @app.exception_handler(StaleSources)
    def stale(_: Request, error: StaleSources) -> JSONResponse:
        return error_response(
            409, "stale_sources", current_revision=error.current
        )

    @app.exception_handler(Conflict)
    def conflict(_: Request, error: Conflict) -> JSONResponse:
        return error_response(409, error.code, **error.details)

    @app.exception_handler(IntakeRefused)
    def unreadable(_: Request, error: IntakeRefused) -> JSONResponse:
        # The explanation is one of our own fixed sentences.
        return error_response(
            413 if error.code == "file_too_large" else 422,
            "document_refused",
            reason=error.code,
            explanation=REFUSAL_TEXT[error.code],
        )

    @app.exception_handler(StoreError)
    def database(_: Request, error: StoreError) -> JSONResponse:
        return error_response(503, "database_unavailable")

    @app.exception_handler(NotConfigured)
    def not_configured(_: Request, error: NotConfigured) -> JSONResponse:
        return error_response(503, "server_not_configured")
