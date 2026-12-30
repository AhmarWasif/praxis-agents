"""Architect and Reviewer in turn, within one shared budget.

    propose -> compile -> review -> blocked by something the Architect can fix?
       ^                                                       | yes
       +-------------------------------------------------------+

Code decides every step here. The Reviewer cannot change a draft, and the
Architect cannot skip the Reviewer. What only the owner can settle never delays
a correction, and no correction can settle it: it blocks until the brief changes.
"""

import time
from collections.abc import Callable

from praxis.design.brief import ConfirmedBrief, confirm
from praxis.design.calls import (
    DesignBudget,
    DesignFailed,
    DesignModel,
    DesignResult,
    add_usage,
    count_replies,
)
from praxis.design.compile import WorkflowDraft, constraints_sha256
from praxis.design.edits import OwnerEdit
from praxis.design.readiness import (
    Design,
    RefinementBudget,
    Revision,
    StageAttempt,
    Stopped,
    find_blockers,
    readiness,
)
from praxis.design.review import Reviewed, same_design
from praxis.design.steps import propose_workflow, review_workflow
from praxis.intake.sources import SourceSet
from praxis.runtime.state import Usage
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps


def design_workflow(
    architect: DesignModel,
    reviewer: DesignModel,
    confirmed: ConfirmedBrief,
    *,
    sources: SourceSet,
    catalog: ToolCatalog,
    caps: PlatformCaps,
    budget: RefinementBudget = RefinementBudget(),
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Design:
    """Always returns the full record, including usage, however it ends.

    Raises ``DesignIssues`` before any call if the brief is not a confirmed
    brief of these documents.
    """
    confirm(
        confirmed.brief,
        confirmed.brief_sha256,
        sources=sources,
        at=confirmed.confirmed_at,
    )
    usage = Usage()
    attempts: list[StageAttempt] = []
    revisions: list[Revision] = []

    def left(max_calls: int) -> DesignBudget | None:
        """What one step may use of the shared budget; ``None`` if nothing."""
        tokens = budget.max_total_tokens - usage.total_tokens
        # Rounded down: the budget counts whole seconds.
        seconds = int(budget.max_seconds - usage.total_seconds)
        if max_calls < 1 or tokens < 1 or seconds < 1:
            return None
        return DesignBudget(
            max_calls=max_calls, max_total_tokens=tokens, max_seconds=seconds
        )

    def record(stage: str, done: DesignResult | DesignFailed) -> None:
        nonlocal usage
        usage = add_usage(usage, done.usage)
        attempts.extend(
            StageAttempt(stage=stage, **dict(a)) for a in done.attempts
        )

    def finish(stopped: Stopped) -> Design:
        return Design(
            brief_sha256=confirmed.brief_sha256,
            source_fingerprint=confirmed.source_fingerprint,
            constraints_sha256=constraints_sha256(catalog, caps),
            architect=architect.pin,
            reviewer=reviewer.pin,
            budget=budget,
            revisions=revisions,
            stopped=stopped,
            attempts=attempts,
            usage=usage,
        )

    timing = {"clock": clock, "sleep": sleep}
    while True:
        # --- Architect. A reply that does not compile counts as a revision too.
        replies = count_replies(a for a in attempts if a.stage == "architect")
        max_replies = 1 + budget.max_revisions - replies
        if max_replies < 1:
            return finish("no_revisions_left")
        # One call is kept back: a draft nobody reviews is of little use.
        calls = budget.max_calls - len(attempts) - 1
        if calls < 1:
            return finish("no_calls_left")
        if (allowed := left(calls)) is None:
            return finish("limit_exceeded")
        previous = revisions[-1] if revisions else None
        try:
            proposed = propose_workflow(
                architect,
                confirmed,
                catalog=catalog,
                caps=caps,
                previous=previous and Reviewed(previous.draft, previous.review),
                budget=allowed,
                max_replies=max_replies,
                **timing,
            )
        except DesignFailed as error:
            record("architect", error)
            if error.code != "reply_rejected":
                return finish(error.code)
            replies += count_replies(error.attempts)
            used_up = replies > budget.max_revisions
            return finish("no_revisions_left" if used_up else "no_calls_left")
        record("architect", proposed)
        draft = proposed.value
        if previous and same_design(previous.draft, draft):
            return finish("unchanged")  # its review would be the same again
        revisions.append(Revision(draft=draft))

        # --- Reviewer.
        calls = budget.max_calls - len(attempts)
        allowed = left(min(calls, budget.max_calls_per_review))
        if allowed is None:
            return finish("limit_exceeded")
        try:
            reviewed = review_workflow(
                reviewer,
                draft,
                confirmed,
                sources=sources,
                catalog=catalog,
                earlier=tuple(Reviewed(r.draft, r.review) for r in revisions[:-1]),
                budget=allowed,
                **timing,
            )
        except DesignFailed as error:
            record("reviewer", error)
            return finish(error.code)
        record("reviewer", reviewed)
        revisions[-1] = Revision(draft=draft, review=reviewed.value)

        blockers = find_blockers(draft, reviewed.value, confirmed)
        if not blockers:
            return finish("nothing_blocks")
        if all(blocker.fixed_by == "owner" for blocker in blockers):
            return finish("owner_needed")


# One review of one draft. Tokens and time are as for any single step.
EDIT_BUDGET = RefinementBudget(
    max_calls=DesignBudget().max_calls,
    max_revisions=0,
    max_total_tokens=DesignBudget().max_total_tokens,
    max_seconds=DesignBudget().max_seconds,
)


def review_edit(
    reviewer: DesignModel,
    draft: WorkflowDraft,
    edit: OwnerEdit,
    confirmed: ConfirmedBrief,
    *,
    previous: Reviewed | None,
    sources: SourceSet,
    catalog: ToolCatalog,
    budget: RefinementBudget = EDIT_BUDGET,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Design:
    """One review of what the owner wrote. No Architect takes part, so a
    blocked edit goes back to the owner.

    Returns the full record however it ends; without a review, the draft cannot
    be approved. ``previous`` holds the objections to be answered again.
    """

    def record(done: DesignResult | DesignFailed, review, stopped) -> Design:
        return Design(
            brief_sha256=confirmed.brief_sha256,
            source_fingerprint=confirmed.source_fingerprint,
            constraints_sha256=draft.constraints_sha256,
            architect=None,
            reviewer=reviewer.pin,
            budget=budget,
            revisions=(Revision(draft=draft, review=review),),
            stopped=stopped,
            attempts=tuple(
                StageAttempt(stage="reviewer", **dict(a)) for a in done.attempts
            ),
            usage=done.usage,
            edit=edit,
        )

    try:
        reviewed = review_workflow(
            reviewer,
            draft,
            confirmed,
            sources=sources,
            catalog=catalog,
            earlier=(previous,) if previous else (),
            by_owner=True,
            budget=DesignBudget(
                max_calls=min(budget.max_calls, budget.max_calls_per_review),
                max_total_tokens=budget.max_total_tokens,
                max_seconds=budget.max_seconds,
            ),
            clock=clock,
            sleep=sleep,
        )
    except DesignFailed as error:
        return record(error, None, error.code)
    design = record(reviewed, reviewed.value, "nothing_blocks")
    if readiness(design, confirmed).blockers:
        return record(reviewed, reviewed.value, "edit_blocked")
    return design
