"""Process briefs, and the tasks that extract them or design workflows.

``brief`` and ``notes`` hold text from documents, a model and the owner. It is
untrusted: show it, never obey it. Everything else is IDs, codes and figures.

Nothing here calls a model or needs a key for one.
"""

import json
import re
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import partial
from typing import Annotated, Any, Literal, Self, get_args
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field, StringConstraints, ValidationError, model_validator

from praxis.api.errors import NotConfigured, NotFound, RequestRefused
from praxis.api.owner import Access, Asked, owned_connection
from praxis.api.projects import resource_id
from praxis.api.views import Problem, only_expected
from praxis.api.views import _count, _flag, _form, _money, _seconds, _word
from praxis.claude import model_pin
from praxis.db.designs import (
    BriefContext,
    DesignStore,
    PostgresDesignStore,
    UnknownBrief,
    UnknownTask,
)
from praxis.db.projects import UnknownProject
from praxis.design.brief import Brief, OwnerDecision, confirm, review_notes
from praxis.design.calls import DesignBudget
from praxis.design.issues import DesignIssues, Note
from praxis.design.tasks import (
    DesignTask,
    StoredBrief,
    TaskEventType,
    TaskStatus,
    usage_of,
    valid_confirmation,
)
from praxis.runtime.model import ModelResponse
from praxis.runtime.state import ModelPin
from praxis.settings import database_settings, design_options
from praxis.workflow.fields import ContractModel

router = APIRouter()

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

# --- What may be sent --------------------------------------------------------


class BriefRequest(ContractModel):
    """What the caller last saw. A repeated request no longer matches it."""

    sources_revision: Annotated[int, Field(ge=1)]
    last_task_id: UUID | None  # null only for a project without any task
    # Needed if the latest brief holds decisions. They are not carried over.
    discard_decisions: bool = False


class DecisionRequest(ContractModel):
    expected_sha256: Sha256
    decisions: Annotated[
        tuple[OwnerDecision, ...], Field(min_length=1, max_length=50)
    ]

    @model_validator(mode="after")
    def _storable(self) -> Self:
        text = [d.model_dump(mode="python") for d in self.decisions]
        try:
            json.dumps(text, ensure_ascii=False).encode()
        except UnicodeEncodeError:
            raise ValueError("not storable") from None
        return self


class ConfirmRequest(ContractModel):
    expected_sha256: Sha256


# --- What is returned --------------------------------------------------------


class TaskCreated(ContractModel):
    task_id: UUID
    status: TaskStatus


class DesignUsage(ContractModel):
    """Includes a call in progress, at its estimate."""

    model_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal = Field(description="From list prices, not an invoice.")
    cost_is_complete: bool = Field(
        description="False if a call may cost more than is included."
    )
    unmeasured_calls: int = Field(
        description="Calls without a recorded reply that may be billed."
    )
    assumed_tokens: int = Field(description="Estimate for unmeasured calls.")


class TaskView(ContractModel):
    id: UUID
    project_id: UUID
    kind: str
    status: TaskStatus = Field(
        description="'running' does not prove that a worker is still alive."
    )
    failure_code: str | None
    source_set_id: UUID
    model: str
    created_at: datetime
    ended_at: datetime | None
    usage: DesignUsage
    brief_id: UUID | None = Field(description="The brief it extracted.")
    version_id: UUID | None = Field(
        description="The workflow version it designed. It may be blocked."
    )
    designed_for_brief_id: UUID | None
    edited_version_id: UUID | None = Field(
        description="The version the owner edited, if this reviews an edit."
    )
    # Questions the owner left open when asking for the design.
    acknowledged_question_ids: tuple[str, ...]


class TaskEventView(ContractModel):
    sequence: int
    type: TaskEventType
    call: int | None
    at: datetime
    details: dict[str, Any]


class TaskEventList(ContractModel):
    task_id: UUID
    events: tuple[TaskEventView, ...]


BriefState = Literal["current", "superseded", "sources_changed"]


class BriefItem(ContractModel):
    id: UUID
    number: int
    revision: int
    sha256: str
    created_at: datetime
    confirmed_at: datetime | None


class LastTask(ContractModel):
    id: UUID
    status: TaskStatus


class BriefList(ContractModel):
    last_task: LastTask | None  # name it when asking for an extraction
    briefs: tuple[BriefItem, ...]  # oldest first; the last one is the latest


class BriefView(BriefItem):
    project_id: UUID
    state: BriefState
    confirmation_valid: bool = Field(
        description="Whether the confirmation counts for the documents in use."
    )
    blockers: tuple[Problem, ...] = Field(
        description="What stops an unconfirmed, current brief."
    )
    notes: tuple[Note, ...]
    brief: Brief


# Details that may be shown, for each event. Not listed means not shown.
_ERROR_NAME = _form(r"[A-Za-z_]{1,64}")
TASK_EVENT_FIELDS: dict[TaskEventType, dict[str, Callable[[Any], bool]]] = {
    "queued": {},
    "started": {},
    "call_started": {
        "stage": _word("architect", "reviewer"),
        "reason": _word("first", "correction", "retry"),
        "assumed_tokens": _count,
        "assumed_seconds": _seconds,
        "instructions_sha256": _form(r"[0-9a-f]{64}"),
    },
    "call_ended": {
        "outcome": _word("replied", "error", "not_sent"),
        "stop": _word(*get_args(ModelResponse.model_fields["stop"].annotation)),
        "error": _ERROR_NAME,
        "may_be_billed": _flag,
        "input_tokens": _count,
        "output_tokens": _count,
        "cost_usd": _money,
        "seconds": _seconds,
    },
    "succeeded": {},
    "failed": {"code": _ERROR_NAME},
    "interrupted": {
        "during": _word("queue", "between_calls", "model_call"),
    },
}


def _item(stored: StoredBrief) -> dict[str, Any]:
    return {
        "id": stored.id,
        "number": stored.number,
        "revision": stored.brief.revision,
        "sha256": stored.brief.sha256,
        "created_at": stored.created_at,
        "confirmed_at": stored.confirmed_at,
    }


def _brief_view(context: BriefContext) -> BriefView:
    stored, brief = context.stored, context.stored.brief
    state: BriefState = "current"
    if stored.id != context.latest.id:
        state = "superseded"
    elif brief.source_fingerprint != context.current_sources.fingerprint:
        state = "sources_changed"
    blockers = []
    if state == "current" and stored.confirmed_at is None:
        try:
            confirm(
                brief,
                brief.sha256,
                sources=context.current_sources,
                at=stored.created_at,  # only a trial; nothing is saved
            )
        except DesignIssues as error:
            blockers = problems_of(error)
    valid = valid_confirmation(stored, context.latest, context.current_sources)
    return BriefView(
        **_item(stored),
        project_id=stored.project_id,
        state=state,
        confirmation_valid=valid is not None,
        blockers=blockers,
        notes=review_notes(brief, context.own_sources),
        brief=brief,
    )


def _task_view(
    task: DesignTask, result_id: UUID | None, events: tuple
) -> TaskView:
    usage, context = usage_of(events), task.context
    names = DesignUsage.model_fields.keys() - {"cost_is_complete"}
    return TaskView(
        id=task.id,
        project_id=task.project_id,
        kind=task.kind,
        status=task.status,
        failure_code=task.failure_code,
        source_set_id=task.source_set_id,
        model=task.model_pin.model,
        created_at=task.created_at,
        ended_at=task.ended_at,
        usage=DesignUsage(
            **{name: getattr(usage, name) for name in names},
            cost_is_complete=usage.unpriced_calls == 0,
        ),
        brief_id=None if context else result_id,
        version_id=result_id if context else None,
        designed_for_brief_id=context and context.brief_id,
        edited_version_id=context and context.base_version_id,
        acknowledged_question_ids=(
            context.acknowledged_question_ids if context else ()
        ),
    )


_PLACE = re.compile(r"[A-Za-z0-9_.]{1,100}")


def problems_of(error: DesignIssues) -> list[Problem]:
    """Codes and places. The messages may quote the request."""
    return [
        Problem(
            path=i.path if _PLACE.fullmatch(i.path) else "?", code=i.code
        )
        for i in error.issues
    ]


# --- Dependencies ------------------------------------------------------------


@dataclass(frozen=True)
class DesignTerms:
    """What a new task is pinned to. Chosen by the server, never a request."""

    pin: ModelPin
    budget: DesignBudget


def design_terms() -> DesignTerms:
    try:
        return DesignTerms(model_pin(design_options()), DesignBudget())
    except ValueError:  # includes pydantic's ValidationError
        raise NotConfigured from None


def design_store_opener(
    asked: Asked,
) -> Callable[[], AbstractContextManager[DesignStore]]:
    return partial(_open_store, asked)


@contextmanager
def _open_store(asked: Access = Access()) -> Iterator[DesignStore]:
    try:
        settings = database_settings()
    except ValidationError:
        raise NotConfigured from None
    with owned_connection(settings, asked) as conn:
        yield PostgresDesignStore(conn)


Opener = Callable[[], AbstractContextManager[DesignStore]]
OpenStore = Annotated[Opener, Depends(design_store_opener)]
Terms = Annotated[DesignTerms, Depends(design_terms)]


@contextmanager
def _found(open_store: Opener) -> Iterator[DesignStore]:
    try:
        with open_store() as store:
            yield store
    except (UnknownProject, UnknownTask, UnknownBrief):
        raise NotFound from None
    except DesignIssues as error:
        raise RequestRefused(problems_of(error)) from None


# --- Endpoints ---------------------------------------------------------------


@router.post("/projects/{project_id}/briefs", status_code=202)
def extract(
    project_id: str, request: BriefRequest, terms: Terms, open_store: OpenStore
) -> TaskCreated:
    """Queue one extraction. A worker pays for it later."""
    with _found(open_store) as store:
        task = store.request_extraction(
            resource_id(project_id),
            **dict(request),
            pin=terms.pin,
            budget=terms.budget,
        )
    return TaskCreated(task_id=task.id, status=task.status)


@router.get("/projects/{project_id}/briefs")
def list_briefs(project_id: str, open_store: OpenStore) -> BriefList:
    key = resource_id(project_id)
    with _found(open_store) as store:
        last, briefs = store.last_task(key), store.briefs(key)
    return BriefList(
        last_task=last and LastTask(id=last.id, status=last.status),
        briefs=[BriefItem(**_item(brief)) for brief in briefs],
    )


@router.get("/briefs/{brief_id}")
def get_brief(brief_id: str, open_store: OpenStore) -> BriefView:
    with _found(open_store) as store:
        return _brief_view(store.brief(resource_id(brief_id)))


@router.post("/briefs/{brief_id}/decisions", status_code=201)
def add_decisions(
    brief_id: str, request: DecisionRequest, open_store: OpenStore
) -> BriefView:
    """All of them make one new revision, which is not confirmed."""
    with _found(open_store) as store:
        new_id = store.decide(
            resource_id(brief_id), request.expected_sha256, request.decisions
        )
        return _brief_view(store.brief(new_id))


@router.post("/briefs/{brief_id}/confirm")
def confirm_brief(
    brief_id: str, request: ConfirmRequest, open_store: OpenStore
) -> BriefView:
    """Confirms what the process is. It approves no workflow and no action."""
    key = resource_id(brief_id)
    with _found(open_store) as store:
        store.confirm(key, request.expected_sha256)
        return _brief_view(store.brief(key))


@router.get("/design-tasks/{task_id}")
def get_task(task_id: str, open_store: OpenStore) -> TaskView:
    key = resource_id(task_id)
    with _found(open_store) as store:
        task, result_id = store.task(key)
        return _task_view(task, result_id, store.events(key))


@router.get("/design-tasks/{task_id}/events")
def get_task_events(
    task_id: str,
    open_store: OpenStore,
    after: Annotated[int, Query(ge=0)] = 0,
) -> TaskEventList:
    key = resource_id(task_id)
    with _found(open_store) as store:
        events = store.events(key)
    return TaskEventList(
        task_id=key,
        events=[
            TaskEventView(
                sequence=event.sequence,
                type=event.type,
                call=event.call,
                at=event.at,
                details=only_expected(
                    event.details, TASK_EVENT_FIELDS[event.type]
                ),
            )
            for event in events
            if event.sequence > after
        ],
    )
