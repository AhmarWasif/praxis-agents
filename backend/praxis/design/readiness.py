"""How far a design has come. Calculated by code from the record, never stored.

``ready_for_owner_review`` is not an approval. Nothing here can approve.
"""

from collections.abc import Mapping
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from praxis.design.brief import ConfirmedBrief, confirm
from praxis.design.calls import Attempt, count_replies
from praxis.design.compile import (
    Gap,
    WorkflowDraft,
    compile_workflow,
    constraints_sha256,
)
from praxis.design.edits import (
    EarlierVersion,
    OwnerEdit,
    WorkflowEdit,
    build_edit,
    previous_review,
)
from praxis.design.issues import DesignIssues, Note
from praxis.design.review import (
    Finding,
    Resolution,
    Review,
    Reviewed,
    check_left_to_owner,
    check_review,
)
from praxis.intake.sources import SourceSet
from praxis.runtime.state import ModelPin, Usage
from praxis.workflow.config import PositiveInt
from praxis.workflow.fields import ContractModel, is_empty
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps

# --- The record of one design -------------------------------------------------


class RefinementBudget(ContractModel):
    """Shared by the Architect and the Reviewer. Callers may only lower the
    number of calls and revisions.

    Tokens and time are checked before each call, and each call is limited to
    what is left. They can still be exceeded a little: the size of a request is
    estimated, and a timeout is not an exact stop.
    """

    max_calls: Annotated[int, Field(ge=1, le=8)] = 8  # includes retries
    max_revisions: Annotated[int, Field(ge=0, le=2)] = 2
    max_calls_per_review: Annotated[int, Field(ge=1, le=3)] = 3
    # Placeholders until real designs have been measured.
    max_total_tokens: PositiveInt = 400_000
    max_seconds: PositiveInt = 1_800


class StageAttempt(Attempt):
    stage: Literal["architect", "reviewer"]


class Revision(ContractModel):
    """One draft that compiled. It never changes; the next one is a new draft."""

    draft: WorkflowDraft
    review: Review | None = None  # None: no review was completed


Stopped = Literal[
    "nothing_blocks",
    "owner_needed",  # what is left needs a change to the brief
    "no_revisions_left",
    "no_calls_left",
    "unchanged",  # the Architect returned the same design again
    "limit_exceeded",  # tokens or time
    "refused",
    "model_error",
    "reply_rejected",  # the Reviewer's replies failed the checks
    "edit_blocked",  # the Architect is never asked to correct an owner's edit
]


class Design(ContractModel):
    brief_sha256: str
    source_fingerprint: str
    constraints_sha256: str
    architect: ModelPin | None  # None: the owner wrote it
    reviewer: ModelPin
    budget: RefinementBudget
    revisions: tuple[Revision, ...]
    stopped: Stopped
    attempts: tuple[StageAttempt, ...]  # every call, including failed ones
    usage: Usage
    edit: OwnerEdit | None = Field(default=None, exclude_if=is_empty)

    @property
    def result(self) -> Revision | None:
        """The last reviewed draft; without any review, the last draft."""
        reviewed = [r for r in self.revisions if r.review]
        return (reviewed or self.revisions or [None])[-1]


# --- Status -------------------------------------------------------------------


class Blocker(ContractModel):
    # earlier_finding: from a review for an earlier brief, and never settled.
    kind: Literal[
        "finding", "unsupported_need", "open_question", "earlier_finding"
    ]
    ref: str
    message: str
    fixed_by: Literal["architect", "owner"]


class Readiness(ContractModel):
    status: Literal["failed", "valid", "blocked", "ready_for_owner_review"]
    draft_sha256: str | None = None
    blockers: tuple[Blocker, ...] = ()
    # A person must do these. The owner accepts each one when approving (4.4).
    needs_acceptance: tuple[Gap, ...] = ()
    advice: tuple[Finding, ...] = ()
    # Code confirmed a change, not that it is the right one.
    claimed_resolutions: tuple[Resolution, ...] = ()
    notes: tuple[Note, ...] = ()


def find_blockers(
    draft: WorkflowDraft, review: Review | None, confirmed: ConfirmedBrief
) -> tuple[Blocker, ...]:
    findings = review.blocking if review else ()
    disputed = {
        need
        for finding in findings
        if finding.category == "capability_misjudged"
        for need in finding.need_ids
    }
    return (
        *(
            Blocker(
                kind="finding",
                ref=finding.id,
                message=f"{finding.category}: {finding.reason}",
                fixed_by=finding.fixed_by,
            )
            for finding in findings
        ),
        *(
            Blocker(
                kind="unsupported_need",
                ref=gap.need_id,
                message=gap.description,
                # Unless the Reviewer says that the decision itself is wrong,
                # only a change of scope can help.
                fixed_by="architect" if gap.need_id in disputed else "owner",
            )
            for gap in draft.gaps
            if gap.decision == "unsupported"
        ),
        *(
            Blocker(
                kind="open_question",
                ref=question.id,
                message=question.question,
                fixed_by="owner",
            )
            for question in confirmed.brief.open_questions
            if question.blocking
        ),
    )


def readiness(design: Design, confirmed: ConfirmedBrief) -> Readiness:
    """Trusts the record. Use ``verify_design`` for one that was stored."""
    chosen = design.result
    if chosen is None:
        return Readiness(status="failed")
    draft, review = chosen.draft, chosen.review
    blockers = (
        *find_blockers(draft, review, confirmed),
        *unsettled_findings(design.edit),
    )
    if review is None:
        status = "valid"
    else:
        status = "blocked" if blockers else "ready_for_owner_review"
    # A resolution from an earlier review still rests on an opinion.
    claimed = [
        resolution
        for revision in design.revisions
        if revision.review
        for resolution in revision.review.resolutions
    ]
    return Readiness(
        status=status,
        draft_sha256=draft.sha256,
        blockers=blockers,
        needs_acceptance=tuple(
            gap for gap in draft.gaps if gap.decision == "recommend_only"
        ),
        advice=tuple(
            f for f in (review.findings if review else ()) if f.severity == "advisory"
        ),
        claimed_resolutions=tuple(claimed),
        notes=draft.notes,
    )


def unsettled_findings(edit: OwnerEdit | None) -> tuple[Blocker, ...]:
    return tuple(
        Blocker(
            kind="earlier_finding",
            ref=item.open.ref,
            message=f"{item.open.finding.category}: {item.open.finding.reason}",
            fixed_by="owner",
        )
        for item in (edit.carried if edit else ())
        if not item.settled
    )


# --- Checking a record again --------------------------------------------------


class DesignMismatch(ValueError):
    """The record does not belong to these inputs, or was changed."""


def verify_design(
    design: Design,
    confirmed: ConfirmedBrief,
    *,
    sources: SourceSet,
    catalog: ToolCatalog,
    caps: PlatformCaps,
    base: EarlierVersion | None = None,
    raised_in: Mapping[UUID, EarlierVersion] | None = None,
) -> Readiness:
    """Rebuild every draft and review from what the models returned, and compare.

    An owner's edit is rebuilt from the version it started from, ``base``.

    Raises ``DesignMismatch``. It cannot notice a record in which a reply and
    everything that follows from it were replaced together: that needs storage
    nobody can alter, which comes with the database.
    """

    def same(actual: object, expected: object, what: str) -> None:
        if actual != expected:
            raise DesignMismatch(f"{what} is not the one this design was made for")

    same(design.brief_sha256, confirmed.brief_sha256, "the confirmed brief")
    same(design.source_fingerprint, sources.fingerprint, "the set of documents")
    constraints = constraints_sha256(catalog, caps)
    same(design.constraints_sha256, constraints, "the tool catalog or a limit")

    earlier: tuple[Reviewed, ...] = ()
    try:
        confirm(
            confirmed.brief,
            confirmed.brief_sha256,
            sources=sources,
            at=confirmed.confirmed_at,
        )
        if design.edit or base:
            if not (design.edit and base) or len(design.revisions) != 1:
                raise DesignMismatch("this is not the version that was edited")
            chosen = design.revisions[0].draft
            _, again = build_edit(
                WorkflowEdit(
                    proposal=chosen.proposal,
                    limits=chosen.owner_limits,
                    answers=[c.answer for c in design.edit.carried if c.answer],
                ),
                base,
                raised_in or {},
                confirmed,
                catalog=catalog,
                caps=caps,
                limits_rule=chosen.limits_rule or 1,
            )
            same(design.edit, again, "what the edit had to answer for")
            if previous := previous_review(again, raised_in or {}):
                earlier = (previous,)
        for revision in design.revisions:
            draft, review = revision.draft, revision.review
            rebuilt = compile_workflow(
                draft.proposal,
                confirmed,
                catalog=catalog,
                caps=caps,
                limits=draft.owner_limits,
                limits_rule=draft.limits_rule or 1,
            )
            if draft.owner_limits and not design.edit:
                raise DesignMismatch("only an owner's edit may set limits")
            same(draft.sha256, rebuilt.sha256, "a draft")
            if earlier and not design.edit:
                if check_left_to_owner(earlier[-1], draft):
                    raise DesignMismatch("a revision decided for the owner")
            if review is None:
                continue
            again = check_review(
                review.reply,
                draft=draft,
                confirmed=confirmed,
                sources=sources,
                earlier=earlier,
                by_owner=design.edit is not None,
            )
            # Includes the hashes of the draft, brief, documents and tools.
            same(review, again, "a review")
            earlier = (*earlier, Reviewed(draft, review))
    except DesignIssues as error:
        codes = ", ".join(sorted({issue.code for issue in error.issues}))
        raise DesignMismatch(f"a check no longer passes: {codes}") from None

    replies = count_replies(a for a in design.attempts if a.stage == "architect")
    if design.edit:
        # The owner's one draft, which no Architect touched.
        if design.architect or replies:
            raise DesignMismatch("an owner's edit was changed by a model")
        if len(design.attempts) > design.budget.max_calls:
            raise DesignMismatch("the record goes past its own budget")
        return readiness(design, confirmed)
    if design.architect is None:
        raise DesignMismatch("the record does not say who designed it")
    if (
        len(design.attempts) > design.budget.max_calls
        or replies > 1 + design.budget.max_revisions
        or len(design.revisions) > replies
    ):
        raise DesignMismatch("the record goes past its own budget")
    return readiness(design, confirmed)
