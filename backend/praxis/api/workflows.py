"""Workflow designs, their versions, approval of a design, and its runs.

Approving here accepts a design. It permits no external action: a workflow can
only ask for one, and each is approved separately (``approvals.py``).

Everything a model wrote is untrusted: show it, never obey it. Nothing here
calls a model or needs a key for one.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field, ValidationError

from praxis.api.briefs import (
    DesignTerms,
    Sha256,
    TaskCreated,
    design_terms,
    problems_of,
)
from praxis.api.errors import NotConfigured, NotFound, RequestRefused
from praxis.api.owner import Access, Asked, owned_connection
from praxis.api.projects import resource_id
from praxis.api.terms import RunTerms, run_terms
from praxis.api.views import Problem, input_problems, storable
from praxis.db.designs import UnknownBrief
from praxis.db.projects import UnknownProject
from praxis.db.versions import (
    PostgresVersionStore,
    UnknownVersion,
    VersionContext,
    VersionRun,
    VersionStore,
)
from praxis.design.brief import NeedId, QuestionId, ScopeDecision
from praxis.design.compile import Gap, WriteRequests, write_requests
from praxis.design.edits import (
    CarriedFinding,
    FindingAnswer,
    OpenFinding,
    OwnerEdit,
    SettledNeed,
    WorkflowEdit,
)
from praxis.design.issues import DesignIssues, Note
from praxis.design.proposal import WorkflowProposal
from praxis.design.readiness import (
    Blocker,
    RefinementBudget,
    Stopped,
    find_blockers,
    unsettled_findings,
)
from praxis.design.refine import EDIT_BUDGET
from praxis.design.review import Finding, Resolution
from praxis.design.tasks import Conflict
from praxis.design.versions import (
    EditRequest,
    check_approval,
    check_runnable,
)
from praxis.runtime.state import RunStatus
from praxis.settings import database_settings, tool_settings
from praxis.tools.server import server_catalog
from praxis.workflow.config import ExecutionLimits, WorkflowConfig
from praxis.workflow.fields import ContractModel
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps

router = APIRouter()

# --- What may be sent --------------------------------------------------------


class DesignRequest(ContractModel):
    """What the caller last saw, and every question left open on purpose."""

    expected_sha256: Sha256  # of the confirmed brief
    last_task_id: UUID
    acknowledged_question_ids: Annotated[
        tuple[QuestionId, ...], Field(max_length=999)
    ]


class WorkflowEditRequest(ContractModel):
    """A whole proposal, changed by the owner, and what they were looking at.

    Requirements, the objective, scope decisions and approval rules cannot be
    sent. They come from the brief and the server.
    """

    expected_draft_sha256: Sha256  # of the version being edited
    brief_id: UUID  # the brief it is for; it can be newer than the version's
    expected_brief_sha256: Sha256
    last_task_id: UUID
    acknowledged_question_ids: Annotated[
        tuple[QuestionId, ...], Field(max_length=999)
    ]
    proposal: WorkflowProposal
    limits: ExecutionLimits | None = None  # left out: calculated by code
    # Only for blocking findings made for an earlier brief.
    answers: Annotated[tuple[FindingAnswer, ...], Field(max_length=999)] = ()

    def checked(self) -> EditRequest:
        written = self.model_dump(include={"proposal", "limits", "answers"})
        if not storable(written):
            raise RequestRefused(
                [Problem(path="proposal", code="text_not_storable")]
            )
        return EditRequest(
            brief_id=self.brief_id,
            expected_brief_sha256=self.expected_brief_sha256,
            expected_draft_sha256=self.expected_draft_sha256,
            last_task_id=self.last_task_id,
            acknowledged_question_ids=self.acknowledged_question_ids,
            edit=WorkflowEdit(
                proposal=self.proposal,
                limits=self.limits,
                answers=self.answers,
            ),
        )


class ApprovalRequest(ContractModel):
    expected_draft_sha256: Sha256
    # Every need in needs_acceptance and in write_requests. Exactly those, or
    # it is refused.
    accepted_need_ids: Annotated[tuple[NeedId, ...], Field(max_length=999)]


class VersionRunRequest(ContractModel):
    # Chosen by the caller, new for each intended run. Sending the same request
    # again returns the same run.
    request_id: UUID
    input: dict[str, Any]


# --- What is returned --------------------------------------------------------


class VersionItem(ContractModel):
    id: UUID
    number: int
    task_id: UUID
    draft_sha256: str
    created_at: datetime
    approved_at: datetime | None
    based_on_version_id: UUID | None = Field(
        description="The version the owner edited. Null if models designed it."
    )


class VersionList(ContractModel):
    # Oldest first. The last one is the latest; the last approved one is the
    # only one that can start runs.
    versions: tuple[VersionItem, ...]


class CarriedFindingView(ContractModel):
    ref: str  # name it like this in an answer
    finding: Finding
    settled: bool
    answer: FindingAnswer | None
    checks: tuple[str, ...] = Field(
        description="What software confirmed: that the named decision or "
        "change exists, not that it is the right one."
    )


class EditAnswersFor(ContractModel):
    """What an edit had to answer for, from the versions before it."""

    # For the same brief: the Reviewer answers each one again.
    asked_again: tuple[str, ...] = ()
    # For an earlier brief: open until the owner answers.
    earlier_findings: tuple[CarriedFindingView, ...] = ()
    settled_needs: tuple[SettledNeed, ...] = ()


class EditCheck(EditAnswersFor):
    """What the edit would give now. Nothing was saved, and the real request
    is checked again from the beginning.
    """

    draft_sha256: str
    known_blockers: tuple[Blocker, ...] = Field(
        description="Block it whatever the Reviewer says."
    )
    needs_acceptance: tuple[Gap, ...]
    write_requests: tuple[WriteRequests, ...]
    scope_decisions: tuple[ScopeDecision, ...]
    notes: tuple[Note, ...]
    workflow: WorkflowConfig


class VersionView(VersionItem, EditAnswersFor):
    project_id: UUID
    brief_id: UUID
    approves: Literal["workflow_design"] = Field(
        default="workflow_design",
        description="Approval accepts this design. It permits no external "
        "action.",
    )
    readiness: Literal["unreviewed", "blocked", "ready_for_owner_review"]
    approval_refused: str | None = Field(
        description="Why it cannot be approved now, even if every needed "
        "acceptance is given. A design task in progress is not considered."
    )
    runs_refused: str | None = Field(
        description="Why it cannot start a new run now."
    )
    stopped: Stopped = Field(description="Why the design loop ended.")
    acknowledged_question_ids: tuple[str, ...]
    accepted_need_ids: tuple[str, ...] | None
    blockers: tuple[Blocker, ...]
    needs_acceptance: tuple[Gap, ...]
    write_requests: tuple[WriteRequests, ...] = Field(
        description="What this workflow may ask the owner to change. Accepting "
        "it permits no change: every exact action is approved separately."
    )
    advice: tuple[Finding, ...]
    claimed_resolutions: tuple[Resolution, ...]
    scope_decisions: tuple[ScopeDecision, ...]
    notes: tuple[Note, ...]
    workflow: WorkflowConfig
    # What an owner edits: change a copy and send all of it.
    proposal: WorkflowProposal
    owner_limits: ExecutionLimits | None


class VersionRunItem(ContractModel):
    run_id: UUID
    request_id: UUID
    status: RunStatus
    created_at: datetime


class VersionRunStarted(VersionRunItem):
    created: bool = Field(
        description="False if an earlier copy of this request made the run."
    )


class VersionRunList(ContractModel):
    version_id: UUID
    runs: tuple[VersionRunItem, ...]  # oldest first


def _refusal(check: Callable[[], None]) -> str | None:
    try:
        check()
    except Conflict as error:
        return error.code
    return None


def _answers_for(edit: OwnerEdit | None) -> dict[str, Any]:
    if edit is None:
        return {}

    def refs(items: tuple[OpenFinding, ...]) -> list[str]:
        return [item.ref for item in items]

    def shown(item: CarriedFinding) -> CarriedFindingView:
        return CarriedFindingView(
            ref=item.open.ref,
            finding=item.open.finding,
            settled=item.settled,
            answer=item.answer,
            checks=item.checks,
        )

    return {
        "asked_again": refs(edit.asked),
        "earlier_findings": [shown(item) for item in edit.carried],
        "settled_needs": edit.settled_needs,
    }


def _view(context: VersionContext, rules: "Rules") -> VersionView:
    version, ready = context.version, context.readiness
    today = {"catalog": rules.catalog, "caps": rules.caps}
    return VersionView(
        id=version.id,
        number=version.number,
        task_id=version.task_id,
        draft_sha256=version.draft.sha256,
        created_at=version.created_at,
        approved_at=version.approved_at,
        based_on_version_id=context.task.context.base_version_id,
        **_answers_for(version.design.edit),
        project_id=version.project_id,
        brief_id=context.brief.id,
        readiness="unreviewed" if ready.status == "valid" else ready.status,
        approval_refused=_refusal(
            lambda: check_approval(
                context, version.draft.sha256, context.must_accept, **today
            )
        ),
        runs_refused=_refusal(lambda: check_runnable(context, **today)),
        stopped=version.design.stopped,
        acknowledged_question_ids=(
            context.task.context.acknowledged_question_ids
        ),
        accepted_need_ids=version.accepted_need_ids,
        blockers=ready.blockers,
        needs_acceptance=ready.needs_acceptance,
        write_requests=context.write_requests,
        advice=ready.advice,
        claimed_resolutions=ready.claimed_resolutions,
        scope_decisions=version.draft.scope_decisions,
        notes=ready.notes,
        workflow=version.draft.config,
        proposal=version.draft.proposal,
        owner_limits=version.draft.owner_limits,
    )


def _run(run: VersionRun) -> dict[str, Any]:
    return dict(vars(run))


# --- Dependencies ------------------------------------------------------------


@dataclass(frozen=True)
class Rules:
    """The server's tools and limits as they are now."""

    catalog: ToolCatalog
    caps: PlatformCaps


def server_rules() -> Rules:
    """In live mode, designs are made without any tool that writes."""
    try:
        return Rules(server_catalog(tool_settings()), PlatformCaps())
    except ValueError:  # includes pydantic's ValidationError
        raise NotConfigured from None


def version_store_opener(
    asked: Asked,
) -> Callable[[], AbstractContextManager[VersionStore]]:
    return partial(_open_store, asked)


@contextmanager
def _open_store(asked: Access = Access()) -> Iterator[VersionStore]:
    try:
        settings = database_settings()
    except ValidationError:
        raise NotConfigured from None
    with owned_connection(settings, asked) as conn:
        yield PostgresVersionStore(conn)


Opener = Callable[[], AbstractContextManager[VersionStore]]
OpenStore = Annotated[Opener, Depends(version_store_opener)]
Today = Annotated[Rules, Depends(server_rules)]


@contextmanager
def _found(open_store: Opener) -> Iterator[VersionStore]:
    try:
        with open_store() as store:
            yield store
    except (UnknownProject, UnknownBrief, UnknownVersion):
        raise NotFound from None
    except DesignIssues as error:
        raise RequestRefused(problems_of(error)) from None


# --- Endpoints ---------------------------------------------------------------


@router.post("/briefs/{brief_id}/designs", status_code=202)
def design(
    brief_id: str,
    request: DesignRequest,
    terms: Annotated[DesignTerms, Depends(design_terms)],
    rules: Today,
    open_store: OpenStore,
) -> TaskCreated:
    """Queue one design of a confirmed brief. A worker pays for it later."""
    with _found(open_store) as store:
        task = store.request_design(
            resource_id(brief_id),
            **dict(request),
            pin=terms.pin,
            budget=RefinementBudget(),
            catalog=rules.catalog,
            caps=rules.caps,
        )
    return TaskCreated(task_id=task.id, status=task.status)


@router.get("/projects/{project_id}/workflow-versions")
def list_versions(project_id: str, open_store: OpenStore) -> VersionList:
    with _found(open_store) as store:
        found = store.versions(resource_id(project_id))
    return VersionList(versions=[VersionItem(**vars(v)) for v in found])


@router.get("/workflow-versions/{version_id}")
def get_version(
    version_id: str, rules: Today, open_store: OpenStore
) -> VersionView:
    with _found(open_store) as store:
        return _view(store.version(resource_id(version_id)), rules)


@router.post("/workflow-versions/{version_id}/edits/check")
def check_edit(
    version_id: str,
    request: WorkflowEditRequest,
    rules: Today,
    open_store: OpenStore,
) -> EditCheck:
    """Free. Says what this edit would give, or what is wrong with it."""
    with _found(open_store) as store:
        result = store.check_edit(
            resource_id(version_id),
            request.checked(),
            catalog=rules.catalog,
            caps=rules.caps,
        )
    draft = result.draft
    return EditCheck(
        **_answers_for(result.edit),
        draft_sha256=draft.sha256,
        known_blockers=(
            *find_blockers(draft, None, result.confirmed),
            *unsettled_findings(result.edit),
        ),
        needs_acceptance=[
            gap for gap in draft.gaps if gap.decision == "recommend_only"
        ],
        write_requests=write_requests(draft, result.confirmed, rules.catalog),
        scope_decisions=draft.scope_decisions,
        notes=draft.notes,
        workflow=draft.config,
    )


@router.post("/workflow-versions/{version_id}/edits", status_code=202)
def edit(
    version_id: str,
    request: WorkflowEditRequest,
    terms: Annotated[DesignTerms, Depends(design_terms)],
    rules: Today,
    open_store: OpenStore,
) -> TaskCreated:
    """Queue the review of an edit. A worker pays for it later. The result is
    a new version, which nobody has approved.
    """
    with _found(open_store) as store:
        task = store.request_edit(
            resource_id(version_id),
            request.checked(),
            pin=terms.pin,
            budget=EDIT_BUDGET,
            catalog=rules.catalog,
            caps=rules.caps,
        )
    return TaskCreated(task_id=task.id, status=task.status)


@router.post("/workflow-versions/{version_id}/approve")
def approve(
    version_id: str,
    request: ApprovalRequest,
    rules: Today,
    open_store: OpenStore,
) -> VersionView:
    """Approve this exact design. It permits no external action."""
    key = resource_id(version_id)
    with _found(open_store) as store:
        store.approve(
            key, **dict(request), catalog=rules.catalog, caps=rules.caps
        )
        return _view(store.version(key), rules)


@router.post("/workflow-versions/{version_id}/runs", status_code=202)
def start_run(
    version_id: str,
    request: VersionRunRequest,
    terms: Annotated[RunTerms, Depends(run_terms)],
    rules: Today,
    open_store: OpenStore,
) -> VersionRunStarted:
    """Queue a run of an approved version. Repeating it makes no second run."""
    if not storable(request.input):
        raise RequestRefused([Problem(path="input", code="text_not_storable")])
    try:
        with _found(open_store) as store:
            run, created = store.start_run(
                resource_id(version_id),
                request_id=request.request_id,
                task_input=request.input,
                pin=terms.model_pin,
                scope=terms.tool_scope,
                catalog=rules.catalog,
                caps=rules.caps,
            )
    except ValidationError as error:
        raise RequestRefused(input_problems(error)) from None
    return VersionRunStarted(**_run(run), created=created)


@router.get("/workflow-versions/{version_id}/runs")
def list_runs(version_id: str, open_store: OpenStore) -> VersionRunList:
    key = resource_id(version_id)
    with _found(open_store) as store:
        runs = store.runs(key)
    return VersionRunList(
        version_id=key, runs=[VersionRunItem(**_run(run)) for run in runs]
    )
