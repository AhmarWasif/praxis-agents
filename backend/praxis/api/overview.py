"""What the app needs besides the single resources: lists, the server's own
settings, and what the roles of a run did. Nothing here changes anything.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from decimal import Decimal
from functools import partial
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field, ValidationError

from praxis.api.briefs import DesignTerms, design_terms
from praxis.api.errors import NotConfigured, NotFound
from praxis.api.owner import Access, Asked, owned_connection
from praxis.api.projects import resource_id
from praxis.api.terms import RunTerms, run_terms
from praxis.api.workflows import Rules, server_rules
from praxis.db.overview import PostgresOverview, ProjectSummary, RunSummary
from praxis.db.projects import UnknownProject
from praxis.design.readiness import RefinementBudget
from praxis.runtime.state import RunState, RunStatus
from praxis.settings import database_settings
from praxis.workflow.config import ExecutionLimits, WorkflowConfig
from praxis.workflow.fields import ContractModel

router = APIRouter()


class Overview(Protocol):
    def projects(self) -> tuple[ProjectSummary, ...]: ...

    def runs(self, project_id: UUID) -> tuple[RunSummary, ...]: ...


# --- Lists --------------------------------------------------------------------


class ProjectListItem(ContractModel):
    id: UUID
    name: str
    objective: str
    created_at: datetime
    documents: int
    brief_confirmed: bool | None = Field(
        description="Of the latest brief. Null without one. The confirmation "
        "may no longer count, for example after the documents changed."
    )
    latest_version: int | None
    approved_version: int | None
    design_active: bool
    runs: int
    waiting_approvals: int
    last_activity: datetime


class ProjectList(ContractModel):
    projects: list[ProjectListItem]


class RunListItem(ContractModel):
    run_id: UUID
    version_id: UUID
    version_number: int
    status: RunStatus
    tool_mode: str | None
    model_calls: int
    tool_calls: int
    cost_usd: Decimal
    waiting_approvals: int
    created_at: datetime
    updated_at: datetime


class RunList(ContractModel):
    project_id: UUID
    runs: list[RunListItem]


# --- The server ---------------------------------------------------------------


class ToolItem(ContractModel):
    id: str
    description: str
    effect: Literal["read", "write"]
    requires_approval: bool


class TaskLimits(ContractModel):
    max_calls: int
    max_total_tokens: int
    max_seconds: int


class ServerView(ContractModel):
    """Settings that a request cannot change. Never a key or a token."""

    tool_mode: Literal["sandbox", "live"]
    resource: str
    run_model: str
    design_model: str
    tools: list[ToolItem]
    caps: ExecutionLimits
    brief_limits: TaskLimits
    design_limits: TaskLimits


# --- What the roles did -------------------------------------------------------

# Text from tickets, tools and models can be long. This much of it is shown.
MAX_TEXT = 4_000
MAX_ITEMS = 50
MAX_DEPTH = 6
MAX_TOTAL = 200_000


class Shown(ContractModel):
    """Untrusted: written by a model, a tool or somebody outside."""

    value: Any
    cut: bool = Field(description="True if part of it is left out.")


class ToolCallView(ContractModel):
    id: str
    role: str
    step: int
    tool_id: str
    mode: Literal["sandbox", "live"]
    status: str
    action_id: str | None
    arguments: Shown
    result: Shown | None


class HandoffView(ContractModel):
    id: str
    kind: Literal["delegate", "handoff"]
    from_role: str
    to_role: str
    body: Shown


class TraceView(ContractModel):
    run_id: str
    status: RunStatus
    current_role: str | None
    workflow: WorkflowConfig = Field(description="Exactly what this run uses.")
    task_input: Shown
    tool_calls: list[ToolCallView]
    handoffs: list[HandoffView]


class _Reader:
    """Copies JSON up to a size. What is left out is never silent."""

    def __init__(self) -> None:
        self._left = MAX_TOTAL

    def show(self, value: Any) -> Shown:
        self._cut = False
        return Shown(value=self._copy(value, 0), cut=self._cut)

    def _copy(self, value: Any, depth: int) -> Any:
        if isinstance(value, str):
            return self._text(value)
        if not isinstance(value, dict | list | tuple):
            return value
        if depth >= MAX_DEPTH:
            self._cut = True
            return None
        if len(value) > MAX_ITEMS:
            self._cut = True
        if isinstance(value, dict):
            return {
                self._text(str(name)): self._copy(item, depth + 1)
                for name, item in list(value.items())[:MAX_ITEMS]
            }
        return [self._copy(item, depth + 1) for item in value[:MAX_ITEMS]]

    def _text(self, text: str) -> str:
        shown = text[: min(MAX_TEXT, self._left)]
        self._left -= len(shown)
        self._cut = self._cut or len(shown) < len(text)
        return shown


def trace_view(state: RunState) -> TraceView:
    """Built field by field. Left out on purpose: what the provider sent back
    for its own use, refused replies, and the text of internal errors.
    """
    show = _Reader().show
    return TraceView(
        run_id=state.run_id,
        status=state.status,
        current_role=state.current_role,
        workflow=state.config,
        task_input=show(state.task_input),
        tool_calls=[
            ToolCallView(
                id=call.id,
                role=call.role,
                step=call.step,
                tool_id=call.tool_id,
                mode=call.mode,
                status=call.status,
                action_id=call.action_id,
                arguments=show(call.arguments),
                result=None if call.result is None else show(call.result),
            )
            for call in state.tool_calls
        ],
        handoffs=[
            HandoffView(
                id=handoff.handoff_id,
                kind=handoff.body.action,
                from_role=handoff.from_role,
                to_role=handoff.to_role,
                body=show(
                    handoff.body.model_dump(
                        mode="json", exclude={"action", "to_role"}
                    )
                ),
            )
            for handoff in state.handoffs
        ],
    )


# --- Endpoints ----------------------------------------------------------------

Opener = Callable[[], AbstractContextManager[Overview]]


def overview_opener(asked: Asked) -> Opener:
    return partial(_open, asked)


@contextmanager
def _open(asked: Access = Access()) -> Iterator[Overview]:
    try:
        settings = database_settings()
    except ValidationError:
        raise NotConfigured from None
    with owned_connection(settings, asked) as conn:
        yield PostgresOverview(conn)


Open = Annotated[Opener, Depends(overview_opener)]


@router.get("/projects")
def list_projects(open_overview: Open) -> ProjectList:
    """The most recently used first, at most 200."""
    with open_overview() as overview:
        found = overview.projects()
    return ProjectList(projects=[ProjectListItem(**vars(p)) for p in found])


@router.get("/projects/{project_id}/runs")
def list_project_runs(project_id: str, open_overview: Open) -> RunList:
    """Runs of all versions, newest first, at most 200."""
    key = resource_id(project_id)
    try:
        with open_overview() as overview:
            found = overview.runs(key)
    except UnknownProject:
        raise NotFound from None
    return RunList(
        project_id=key, runs=[RunListItem(**vars(run)) for run in found]
    )


@router.get("/server")
def get_server(
    run: Annotated[RunTerms, Depends(run_terms)],
    design: Annotated[DesignTerms, Depends(design_terms)],
    rules: Annotated[Rules, Depends(server_rules)],
) -> ServerView:
    def limits(budget: Any) -> TaskLimits:
        return TaskLimits(
            **{name: getattr(budget, name) for name in TaskLimits.model_fields}
        )

    return ServerView(
        tool_mode=run.tool_scope.mode,
        resource=run.tool_scope.resource,
        run_model=run.model_pin.model,
        design_model=design.pin.model,
        tools=[
            ToolItem(**{n: getattr(tool, n) for n in ToolItem.model_fields})
            for tool in rules.catalog
        ],
        caps=ExecutionLimits(
            **{n: getattr(rules.caps, n) for n in ExecutionLimits.model_fields}
        ),
        brief_limits=limits(design.budget),
        design_limits=limits(RefinementBudget()),
    )
