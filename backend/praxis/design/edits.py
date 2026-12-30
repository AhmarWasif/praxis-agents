"""An owner's edit of a workflow: how it is built, and what it must answer for.

Pure: no database, no model. An edit starts from the latest version. Code
builds it like an Architect's proposal, a fresh review follows, and the result
is a new version without any approval.

Nothing that blocked the version before may just disappear:

- An objection of a review for the same brief is put to the Reviewer again, who
  must answer it.
- An objection of a review for an earlier brief is carried along. It blocks
  until the owner says which decision or change settles it, and code can see
  that decision or change. A new brief alone settles nothing.
- A need that nothing covered blocks again, unless it was withdrawn or is
  decided differently.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import StringConstraints

from praxis.design.brief import Brief, ConfirmedBrief, canonical_json
from praxis.design.compile import LIMITS_RULE, WorkflowDraft, compile_workflow
from praxis.design.issues import DesignIssues, Issue
from praxis.design.proposal import WorkflowProposal
from praxis.design.review import (
    Check,
    DesignQuote,
    Finding,
    PreviousAnswer,
    Review,
    Reviewed,
    check_resolved,
    same_design,
)
from praxis.workflow.config import ExecutionLimits, PositiveInt
from praxis.workflow.fields import ContractModel, NonEmptyStr
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps

# A placeholder. The Reviewer reads all of it.
MAX_EDIT_CHARS = 200_000

# "V3-F1" is finding F1 of the review of version 3.
FindingRef = Annotated[
    str, StringConstraints(pattern=r"^V[1-9][0-9]{0,8}-F[1-9][0-9]{0,8}$")
]

# --- What the owner sends -----------------------------------------------------


class FindingAnswer(ContractModel):
    """What settles an objection made for an earlier brief.

    ``decisions`` are positions in the brief's list of decisions, from 1. The
    rest points at what changed in the design, as a Reviewer would.
    """

    finding: FindingRef
    reason: NonEmptyStr
    decisions: tuple[PositiveInt, ...] = ()
    requirement_ids: tuple[str, ...] = ()
    need_ids: tuple[str, ...] = ()
    design_quotes: tuple[DesignQuote, ...] = ()


class WorkflowEdit(ContractModel):
    """A whole proposal. Requirements, the objective, scope decisions and
    approval rules have no place in it.
    """

    proposal: WorkflowProposal
    limits: ExecutionLimits | None = None  # None: calculated by code
    answers: tuple[FindingAnswer, ...] = ()

    @property
    def text(self) -> str:
        """Exactly what is stored and hashed."""
        return canonical_json(self.model_dump(mode="json"))


# --- What is recorded with the reviewed result --------------------------------


class OpenFinding(ContractModel):
    """A blocking finding nobody has settled, and the review it is from."""

    version_id: UUID
    version_number: PositiveInt
    finding: Finding

    @property
    def ref(self) -> str:
        return f"V{self.version_number}-{self.finding.id}"


class CarriedFinding(ContractModel):
    """Raised for an earlier brief.

    ``checks`` is what code confirmed: that the named decision or change
    exists. Whether it really settles the point is the owner's judgement.
    """

    open: OpenFinding
    answer: FindingAnswer | None = None
    checks: tuple[Check | Literal["owner_decision"], ...] = ()

    @property
    def settled(self) -> bool:
        return bool(self.checks)


class SettledNeed(ContractModel):
    """A need nothing covered in the version before, and what became of it."""

    need_id: str
    description: NonEmptyStr
    how: Literal["withdrawn", "decided_differently"]


class OwnerEdit(ContractModel):
    base_version_id: UUID
    base_version_number: PositiveInt
    base_draft_sha256: str
    # The Reviewer must answer these. All are of one review, for this brief.
    asked: tuple[OpenFinding, ...]
    carried: tuple[CarriedFinding, ...]
    settled_needs: tuple[SettledNeed, ...]


# --- Building it --------------------------------------------------------------


@dataclass(frozen=True)
class EarlierVersion:
    """What an edit needs to know about a version made before it."""

    id: UUID
    number: int
    draft: WorkflowDraft
    review: Review | None
    edit: OwnerEdit | None
    brief: Brief  # the one it was made for


def open_findings(version: EarlierVersion) -> tuple[OpenFinding, ...]:
    """Everything a next version must answer for.

    A version without a review settled nothing: it hands on everything it was
    given, even what the owner had answered.
    """
    edit = version.edit
    carried = [
        item.open
        for item in (edit.carried if edit else ())
        if not (item.settled and version.review)
    ]
    if version.review:
        own: Iterable[OpenFinding] = (
            OpenFinding(
                version_id=version.id,
                version_number=version.number,
                finding=finding,
            )
            for finding in version.review.blocking
        )
    else:
        own = edit.asked if edit else ()
    return (*carried, *own)


def build_edit(
    edit: WorkflowEdit,
    base: EarlierVersion,
    raised_in: Mapping[UUID, EarlierVersion],
    confirmed: ConfirmedBrief,
    *,
    catalog: ToolCatalog,
    caps: PlatformCaps,
    limits_rule: int = LIMITS_RULE,
) -> tuple[WorkflowDraft, OwnerEdit]:
    """The checked draft, and what it still has to answer for.

    ``raised_in`` holds every version that ``open_findings(base)`` names.
    Raises ``DesignIssues``. Gives the same result every time, so that approval
    can repeat it.
    """
    draft = compile_workflow(
        edit.proposal,
        confirmed,
        catalog=catalog,
        caps=caps,
        limits=edit.limits,
        limits_rule=limits_rule,
    )
    asked, before = [], []
    for item in open_findings(base):
        made_for = raised_in[item.version_id].draft.brief_sha256
        same_brief = made_for == confirmed.brief_sha256
        (asked if same_brief else before).append(item)

    issues: list[Issue] = []
    answers = {answer.finding: answer for answer in edit.answers}
    known = {item.ref for item in before}
    for index, answer in enumerate(edit.answers):
        if answer.finding not in known:
            message = "not an open finding from before this brief"
            issues.append(_issue("unknown_id", f"answers.{index}", message))
    if len(answers) < len(edit.answers):
        issues.append(_issue("already_answered", "answers", "answered twice"))
    carried = []
    for item in before:
        checks: tuple = ()
        answer = answers.get(item.ref)
        if answer:
            path = f"answers.{edit.answers.index(answer)}"
            problems, checks = _check_answer(
                *(path, answer, item.finding, raised_in[item.version_id]),
                *(draft, confirmed.brief),
            )
            issues += problems
        carried.append(CarriedFinding(open=item, answer=answer, checks=checks))
    if issues:
        raise DesignIssues(issues)
    return draft, OwnerEdit(
        base_version_id=base.id,
        base_version_number=base.number,
        base_draft_sha256=base.draft.sha256,
        asked=asked,
        carried=carried,
        settled_needs=_settled_needs(base.draft, draft, confirmed.brief),
    )


def previous_review(
    edit: OwnerEdit, raised_in: Mapping[UUID, EarlierVersion]
) -> Reviewed | None:
    """The review whose objections the Reviewer is asked about again."""
    if not edit.asked:
        return None
    version = raised_in[edit.asked[0].version_id]
    return Reviewed(version.draft, version.review)


def changes_nothing(
    draft: WorkflowDraft, base: EarlierVersion, edit: WorkflowEdit
) -> bool:
    """Whether a review could only be a second opinion on the same thing."""
    return (
        base.review is not None
        and not edit.answers
        and draft.brief_sha256 == base.draft.brief_sha256
        and draft.constraints_sha256 == base.draft.constraints_sha256
        and same_design(base.draft, draft)
    )


def _issue(code: str, path: str, message: str) -> Issue:
    return Issue(code=code, path=path, message=message)


def _check_answer(
    path: str,
    answer: FindingAnswer,
    finding: Finding,
    raised: EarlierVersion,
    draft: WorkflowDraft,
    brief: Brief,
) -> tuple[list[Issue], tuple]:
    """Code sees that something was decided or changed since. It cannot judge
    whether that settles the point.
    """
    issues, checks = [], ()
    # Within one extraction decisions are only ever added.
    first_new = len(raised.brief.decisions) + 1
    for number in answer.decisions:
        if number > len(brief.decisions):
            message = f"the brief has no decision {number}"
            issues.append(_issue("unknown_id", path, message))
        elif number < first_new:
            message = f"decision {number} was made before the finding"
            issues.append(_issue("not_resolved", path, message))
        elif not _decides(brief, number):
            message = f"decision {number} changes no rule and no need"
            issues.append(_issue("not_resolved", path, message))
        else:
            checks = ("owner_decision",)
    if answer.requirement_ids or answer.need_ids or answer.design_quotes:
        problems, changed = check_resolved(
            path,
            PreviousAnswer(
                finding_id=finding.id,
                reason=answer.reason,
                status="resolved",
                requirement_ids=answer.requirement_ids,
                need_ids=answer.need_ids,
                design_quotes=answer.design_quotes,
            ),
            finding,
            raised.draft,
            draft,
        )
        issues += problems
        checks += changed
    elif not answer.decisions:
        message = "name a decision, or what changed in the design"
        issues.append(_issue("evidence_missing", path, message))
    return issues, () if issues else checks


def _decides(brief: Brief, number: int) -> bool:
    """An answer to a question always becomes a rule or changes one."""
    decision = brief.decisions[number - 1]
    return decision.sets_policy or bool(decision.answers)


def _settled_needs(
    old: WorkflowDraft, new: WorkflowDraft, brief: Brief
) -> tuple[SettledNeed, ...]:
    withdrawn = {need.id for need in brief.withdrawn_needs}
    open_now = {g.need_id for g in new.gaps if g.decision == "unsupported"}
    return tuple(
        SettledNeed(
            need_id=gap.need_id,
            description=gap.description,
            how=(
                "withdrawn"
                if gap.need_id in withdrawn
                else "decided_differently"
            ),
        )
        for gap in old.gaps
        if gap.decision == "unsupported" and gap.need_id not in open_now
    )
