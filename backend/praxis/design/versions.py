"""Rules for workflow versions: approving one, and running an approved one.

Pure: no database, no model. The PostgreSQL store applies them while it holds
the project's lock.

Approval here is of a design. It never permits an external action: nothing in
the runtime reads it. A design may only ask for a change, and each exact action
needs its own approval (``praxis/runtime/approval.py``).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from praxis.design.brief import Brief, ConfirmedBrief, content_sha256
from praxis.design.compile import (
    WorkflowDraft,
    WriteRequests,
    constraints_sha256,
    write_requests,
)
from praxis.design.edits import (
    MAX_EDIT_CHARS,
    EarlierVersion,
    OwnerEdit,
    WorkflowEdit,
    build_edit,
    changes_nothing,
)
from praxis.design.issues import DesignIssues, Issue
from praxis.design.readiness import (
    Design,
    DesignMismatch,
    Readiness,
    readiness,
    verify_design,
)
from praxis.design.tasks import (
    Conflict,
    DesignTask,
    SourcesChanged,
    StaleBrief,
    StoredBrief,
    check_current,
    check_last_task,
    valid_confirmation,
)
from praxis.intake.sources import SourceSet
from praxis.workflow.config import ExecutionLimits, WorkflowConfig
from praxis.workflow.fields import validate_payload
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import (
    PlatformCaps,
    WorkflowValidationError,
    load_workflow,
)


@dataclass(frozen=True)
class StoredVersion:
    id: UUID
    project_id: UUID
    number: int  # counts the project's versions; the highest is the latest
    task_id: UUID
    draft: WorkflowDraft
    design: Design
    created_at: datetime
    approved_at: datetime | None
    accepted_need_ids: tuple[str, ...] | None

    def earlier(self, brief: Brief) -> EarlierVersion:
        """As a later edit sees it. ``brief`` is the one it was made for."""
        return EarlierVersion(
            id=self.id,
            number=self.number,
            draft=self.draft,
            review=self.design.result.review,
            edit=self.design.edit,
            brief=brief,
        )


@dataclass(frozen=True)
class VersionContext:
    """A version with what is needed to say what may be done with it."""

    version: StoredVersion
    task: DesignTask
    brief: StoredBrief  # the one it was designed for
    latest_brief: StoredBrief
    own_sources: SourceSet
    current_sources: SourceSet
    latest_version_id: UUID
    # The newest approved version. Only this one can start runs.
    active_version_id: UUID | None
    # Only for an owner's edit: the version it started from, and those whose
    # findings it had to answer for.
    base: EarlierVersion | None = None
    raised_in: Mapping[UUID, EarlierVersion] = field(default_factory=dict)

    @property
    def readiness(self) -> Readiness:
        """As the record says. ``check_approval`` also verifies the record."""
        return readiness(self.version.design, self._confirmed)

    @property
    def write_requests(self) -> tuple[WriteRequests, ...]:
        """What this workflow may ask the owner to change."""
        return write_requests(
            self.version.draft, self._confirmed, self.task.context.tools
        )

    @property
    def must_accept(self) -> list[str]:
        """The needs the owner has to name to approve this design: those that
        a person must carry out, and those it may request a write for.
        """
        gaps = [gap.need_id for gap in self.readiness.needs_acceptance]
        return gaps + [item.need_id for item in self.write_requests]

    @property
    def _confirmed(self) -> ConfirmedBrief:
        brief = self.brief.brief
        return ConfirmedBrief(
            brief=brief,
            brief_sha256=brief.sha256,
            source_fingerprint=brief.source_fingerprint,
            confirmed_at=self.brief.confirmed_at,
        )


# --- Reasons to refuse --------------------------------------------------------


class NotConfirmed(Conflict):
    code = "brief_not_confirmed"


class QuestionsNotAcknowledged(Conflict):
    code = "questions_not_acknowledged"


class StaleVersion(Conflict):
    code = "stale_version"


class BriefExtractedAgain(Conflict):
    """Requirement numbers started again, so R4 may be another rule now."""

    code = "brief_extracted_again"


class StaleDraft(Conflict):
    code = "stale_draft"


class NotReady(Conflict):
    code = "not_ready_for_approval"


class ToolsOrLimitsChanged(Conflict):
    code = "tools_or_limits_changed"


class RecordNotVerified(Conflict):
    code = "design_record_not_verified"


class NeedsNotAccepted(Conflict):
    code = "needs_not_accepted"


class NotApproved(Conflict):
    code = "version_not_approved"


class VersionSuperseded(Conflict):
    code = "version_superseded"


class Incompatible(Conflict):
    code = "workflow_incompatible"


class RequestIdReused(Conflict):
    code = "request_id_reused"


# --- Asking for a design ------------------------------------------------------


def check_new_design(
    last_task: DesignTask | None,
    stored: StoredBrief,
    latest: StoredBrief,
    sources: SourceSet,
    *,
    expected_sha256: str,
    expected_last_task: UUID | None,
    acknowledged: Sequence[str],
) -> tuple[str, ...]:
    """Returns the open questions, in order, that the owner leaves open.

    They must be named exactly. That records a choice; it answers nothing, and
    neither model is told about it.
    """
    check_last_task(last_task, expected_last_task)
    check_current(stored, latest, expected_sha256, sources)
    if valid_confirmation(stored, latest, sources) is None:
        raise NotConfirmed()
    questions = stored.brief.open_questions
    # Confirming refuses these already. Naming one here must never pass it.
    if any(question.blocking for question in questions):
        raise NotConfirmed()
    names = tuple(question.id for question in questions)
    if sorted(names) != sorted(acknowledged):
        raise QuestionsNotAcknowledged(open_question_ids=list(names))
    return names


# --- Asking for the review of an edit -----------------------------------------


@dataclass(frozen=True)
class EditRequest:
    """An edit, and what the owner was looking at when making it."""

    brief_id: UUID  # the one it is for; it can be newer than the version's
    expected_brief_sha256: str
    expected_draft_sha256: str
    last_task_id: UUID | None
    acknowledged_question_ids: tuple[str, ...]
    edit: WorkflowEdit


@dataclass(frozen=True)
class EditContext:
    """Everything the checks read, from one moment."""

    base: StoredVersion
    base_brief: StoredBrief
    latest_version_id: UUID
    raised_in: Mapping[UUID, EarlierVersion]
    last_task: DesignTask | None
    brief: StoredBrief
    latest_brief: StoredBrief
    sources: SourceSet


@dataclass(frozen=True)
class CheckedEdit:
    draft: WorkflowDraft
    edit: OwnerEdit
    confirmed: ConfirmedBrief
    open_question_ids: tuple[str, ...]


def check_new_edit(
    context: EditContext,
    request: EditRequest,
    *,
    catalog: ToolCatalog,
    caps: PlatformCaps,
) -> CheckedEdit:
    """Every check there is, for the free check and again for the real request.

    Raises ``Conflict`` or ``DesignIssues``.
    """
    base = context.base
    questions = check_new_design(
        context.last_task,
        context.brief,
        context.latest_brief,
        context.sources,
        expected_sha256=request.expected_brief_sha256,
        expected_last_task=request.last_task_id,
        acknowledged=request.acknowledged_question_ids,
    )
    # An older version might leave out what a newer review objected to.
    if base.id != context.latest_version_id:
        raise StaleVersion(latest_version_id=str(context.latest_version_id))
    if base.draft.sha256 != request.expected_draft_sha256:
        raise StaleDraft()
    # Briefs are numbered without gaps, so this is where the extraction began.
    first = context.brief.number - context.brief.brief.revision + 1
    if context.base_brief.number < first:
        raise BriefExtractedAgain()
    if len(request.edit.text) > MAX_EDIT_CHARS:
        raise _refused("invalid_structure", "it is too long")
    confirmed = valid_confirmation(
        context.brief, context.latest_brief, context.sources
    )
    before = base.earlier(context.base_brief.brief)
    draft, edit = build_edit(
        request.edit,
        before,
        context.raised_in,
        confirmed,
        catalog=catalog,
        caps=caps,
    )
    if changes_nothing(draft, before, request.edit):
        raise _refused("no_change", "it was already reviewed like this")
    return CheckedEdit(draft, edit, confirmed, questions)


def _refused(code: str, message: str) -> DesignIssues:
    return DesignIssues([Issue(code=code, path="proposal", message=message)])


# --- Approving one version ----------------------------------------------------


def check_brief_counts(context: VersionContext) -> ConfirmedBrief:
    if context.brief.id != context.latest_brief.id:
        raise StaleBrief(latest_brief_id=str(context.latest_brief.id))
    confirmed = valid_confirmation(
        context.brief, context.latest_brief, context.current_sources
    )
    if confirmed is None:
        raise SourcesChanged()
    return confirmed


def check_approval(
    context: VersionContext,
    expected_draft_sha256: str,
    accepted_need_ids: Sequence[str],
    *,
    catalog: ToolCatalog,
    caps: PlatformCaps,
) -> None:
    """Raises ``Conflict`` unless this exact version may be approved now."""
    version, pinned = context.version, context.task.context
    if version.id != context.latest_version_id:
        raise StaleVersion(latest_version_id=str(context.latest_version_id))
    if version.draft.sha256 != expected_draft_sha256:
        raise StaleDraft()
    confirmed = check_brief_counts(context)
    # The whole catalog counts here: a new tool might close a gap that the
    # owner is about to accept.
    if constraints_sha256(catalog, caps) != pinned.constraints_sha256:
        raise ToolsOrLimitsChanged()
    try:
        # Against the stored tools and limits, so that it can be repeated.
        result = verify_design(
            version.design,
            confirmed,
            sources=context.own_sources,
            catalog=pinned.catalog,
            caps=pinned.caps,
            base=context.base,
            raised_in=context.raised_in,
        )
    except DesignMismatch:
        raise RecordNotVerified() from None
    if result.draft_sha256 != version.draft.sha256 or not _is_what_was_asked(
        context
    ):
        raise RecordNotVerified()
    if result.status != "ready_for_owner_review" or result.blockers:
        raise NotReady(
            readiness="unreviewed" if result.status == "valid" else result.status,
            blockers=[blocker.ref for blocker in result.blockers],
        )
    needed = context.must_accept
    if sorted(needed) != sorted(accepted_need_ids):
        raise NeedsNotAccepted(need_ids=needed)


def _is_what_was_asked(context: VersionContext) -> bool:
    """An owner's edit is exactly the one that was sent to be reviewed."""
    wanted, version = context.task.context, context.version
    made = version.design.edit
    if wanted.edit is None or made is None:
        return wanted.edit is None and made is None
    answers = [item.answer for item in made.carried if item.answer]
    return (
        made.base_version_id == wanted.base_version_id
        and version.draft.proposal == wanted.edit.proposal
        and version.draft.owner_limits == wanted.edit.limits
        and sorted(answers, key=lambda a: a.finding)
        == sorted(wanted.edit.answers, key=lambda a: a.finding)
    )


# --- Running an approved version ----------------------------------------------


@dataclass(frozen=True)
class Incompatibility:
    code: Literal["tool_changed", "limit_lowered", "workflow_refused"]
    ref: str  # a tool, a limit, or the code of a validation issue


def incompatibilities(
    config: WorkflowConfig,
    pinned_tools: Iterable[ToolDeclaration],
    *,
    catalog: ToolCatalog,
    caps: PlatformCaps,
) -> tuple[Incompatibility, ...]:
    """What the workflow relies on and the server no longer offers.

    Only the workflow's own tools count, compared by declaration: parameters,
    description, effect and approval rule. The code behind a tool is not seen.
    """
    pinned = {tool.id: tool for tool in pinned_tools}
    found = [
        Incompatibility("tool_changed", name)
        for name in config.allowed_tools
        if name not in catalog
        or name not in pinned
        or catalog.get(name) != pinned[name]
    ]
    found += [
        Incompatibility("limit_lowered", name)
        for name in ExecutionLimits.model_fields
        if getattr(config.limits, name) > getattr(caps, name)
    ]
    if not found:
        try:
            load_workflow(
                config.model_dump(mode="json"), catalog=catalog, caps=caps
            )
        except WorkflowValidationError as error:
            codes = dict.fromkeys(issue.code for issue in error.issues)
            found = [Incompatibility("workflow_refused", c) for c in codes]
    return tuple(found)


def check_runnable(
    context: VersionContext, *, catalog: ToolCatalog, caps: PlatformCaps
) -> None:
    """Raises ``Conflict`` unless this version may start a new run now."""
    version = context.version
    if version.approved_at is None:
        raise NotApproved()
    if version.id != context.active_version_id:
        raise VersionSuperseded(
            active_version_id=str(context.active_version_id)
        )
    check_brief_counts(context)
    found = incompatibilities(
        version.draft.config,
        context.task.context.tools,
        catalog=catalog,
        caps=caps,
    )
    if found:
        raise Incompatible(
            problems=[{"code": p.code, "ref": p.ref} for p in found]
        )


def input_sha256(config: WorkflowConfig, task_input: object) -> str:
    """The same for equal inputs, whatever the order of their keys.

    Raises ``pydantic.ValidationError`` for an input the workflow refuses.
    """
    return content_sha256(validate_payload(config.input_fields, task_input))
