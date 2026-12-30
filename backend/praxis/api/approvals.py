"""See what a run wants to write, and approve or reject exactly that.

The decision is about the action with the given hash. It permits one attempt
of this one action and nothing else.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from functools import partial
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field, StringConstraints, ValidationError

from praxis.api.errors import NotConfigured, NotFound
from praxis.api.owner import Access, Asked, owned_connection
from praxis.api.projects import resource_id
from praxis.db.approvals import ApprovalRecord, PostgresApprovals
from praxis.runtime.state import RunStatus
from praxis.settings import database_settings
from praxis.workflow.fields import ContractModel

router = APIRouter()


class ApprovalStore(Protocol):
    def get(self, action_id: UUID) -> ApprovalRecord: ...

    def of_run(self, run_id: UUID) -> list[ApprovalRecord]: ...

    def decide(
        self, action_id: UUID, *, approve: bool, expected_sha256: str
    ) -> None: ...


class ActionDecision(ContractModel):
    decision: Literal["approve", "reject"]
    # From the approval as it was read: proves which action was looked at.
    expected_action_sha256: Annotated[
        str, StringConstraints(pattern=r"^[0-9a-f]{64}$")
    ]


Outcome = Literal[
    "sending",
    "uncertain",
    "performed",
    "not_performed",
    "not_sent",
    "not_observed",
]


class ActionEvent(ContractModel):
    event: Outcome | Literal["sender_gone", "not_seen"]
    run_status: RunStatus | None
    result: dict[str, Any] | None
    at: datetime


class ApprovalView(ContractModel):
    action_id: UUID
    action_sha256: str
    status: Literal[
        "pending", "approved", "rejected", "used", "expired", "void"
    ] = Field(description="'used' means that sending began, not that it worked.")
    run_id: UUID
    workflow_version_id: UUID | None
    workflow_snapshot_id: UUID
    role: str
    tool_id: str
    mode: str = Field(description="'sandbox' has no effect outside Praxis.")
    repository: str
    arguments: dict[str, Any] = Field(
        description="Exactly what will be sent. Written by a model: untrusted."
    )
    requested_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    decided_by: str | None
    outcome: Outcome | None = Field(
        description="'not_sent': the worker knows that it did not send. "
        "'uncertain' and 'not_observed': it may have happened."
    )
    result: dict[str, Any] | None = Field(
        description="What was read back afterwards, or why it was refused."
    )
    settled_at: datetime | None
    history: list[ActionEvent] = Field(
        description="Everything known about the write, oldest first. A write "
        "found after its run ended has 'performed' with that run status."
    )


class ApprovalList(ContractModel):
    run_id: UUID
    approvals: list[ApprovalView]


Opener = Callable[[], AbstractContextManager[ApprovalStore]]


def approval_store_opener(asked: Asked) -> Opener:
    return partial(_open_store, asked)


@contextmanager
def _open_store(asked: Access = Access()) -> Iterator[ApprovalStore]:
    try:
        settings = database_settings()
    except ValidationError:
        raise NotConfigured from None
    with owned_connection(settings, asked) as conn:
        yield PostgresApprovals(conn, decided_by=asked.owner)


OpenStore = Annotated[Opener, Depends(approval_store_opener)]


@contextmanager
def _found(open_store: Opener) -> Iterator[ApprovalStore]:
    with open_store() as store:
        try:
            yield store
        except KeyError:
            raise NotFound from None


@router.get("/runs/{run_id}/approvals")
def list_approvals(run_id: str, open_store: OpenStore) -> ApprovalList:
    key = resource_id(run_id)
    with _found(open_store) as store:
        return ApprovalList(
            run_id=key, approvals=[_view(r) for r in store.of_run(key)]
        )


@router.get("/approvals/{action_id}")
def get_approval(action_id: str, open_store: OpenStore) -> ApprovalView:
    with _found(open_store) as store:
        return _view(store.get(resource_id(action_id)))


@router.post("/approvals/{action_id}/decision")
def decide(
    action_id: str, request: ActionDecision, open_store: OpenStore
) -> ApprovalView:
    """Final. A second decision, even the same one, is refused with 409."""
    key = resource_id(action_id)
    with _found(open_store) as store:
        store.decide(
            key,
            approve=request.decision == "approve",
            expected_sha256=request.expected_action_sha256,
        )
        return _view(store.get(key))


def _view(record: ApprovalRecord) -> ApprovalView:
    action = record.action
    return ApprovalView(
        action_id=UUID(action.action_id),
        action_sha256=record.action_sha256,
        status=record.status,
        run_id=UUID(action.run_id),
        workflow_version_id=record.version_id,
        workflow_snapshot_id=record.snapshot_id,
        role=action.role,
        tool_id=action.tool_id,
        mode=action.scope.mode,
        repository=action.scope.resource,
        arguments=action.arguments,
        requested_at=record.requested_at,
        expires_at=action.expires_at,
        decided_at=record.decided_at,
        decided_by=record.decided_by,
        outcome=record.outcome,
        result=record.result,
        settled_at=record.settled_at,
        history=[
            ActionEvent(
                **{**each, "at": datetime.fromisoformat(each["at"])}
            )
            for each in record.history
        ],
    )
