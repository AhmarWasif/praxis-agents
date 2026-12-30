"""The process brief: what the documents say, and what the owner decided.

A model's ``BriefDraft`` becomes a ``Brief`` only through ``check_brief``. The
owner changes it with ``decide`` and accepts one exact revision with
``confirm``. Briefs are never edited: each change gives a new revision.
"""

import hashlib
import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from praxis.design.grounding import find_quote, numbers
from praxis.design.issues import DesignIssueCode, DesignIssues, Issue, Note
from praxis.intake.contracts import FLAG_TEXT
from praxis.intake.sources import SourceSet
from praxis.workflow.config import (
    OwnerDecisionSource,
    PositiveInt,
    QuoteSource,
    Requirement,
    RequirementId,
)
from praxis.workflow.fields import ContractModel, NonEmptyStr, is_empty

NeedId = Annotated[str, StringConstraints(pattern=r"^N[1-9][0-9]{0,2}$")]
QuestionId = Annotated[str, StringConstraints(pattern=r"^Q[1-9][0-9]{0,2}$")]


def canonical_json(data: Any) -> str:
    """One exact text for plain data, in ASCII, whatever the order of its keys.

    Migration 0003 hashes this same text, so it must not change.
    """
    return json.dumps(data, sort_keys=True)


def content_sha256(data: Any) -> str:
    """Identifies plain data exactly."""
    return hashlib.sha256(canonical_json(data).encode()).hexdigest()


# --- What the model returns. Every field is required, so none is forgotten. -------


class DraftQuote(ContractModel):
    quote: NonEmptyStr
    section_id: NonEmptyStr


class DraftRequirement(ContractModel):
    id: NonEmptyStr
    statement: NonEmptyStr
    applicability: NonEmptyStr
    quotes: tuple[DraftQuote, ...]


class Step(ContractModel):
    kind: Literal["task", "decision", "exception"]
    description: NonEmptyStr
    section_ids: tuple[str, ...]


class DataItem(ContractModel):
    name: NonEmptyStr
    description: NonEmptyStr
    section_ids: tuple[str, ...]


class Need(ContractModel):
    """Information or an action the process needs from outside."""

    id: NeedId
    description: NonEmptyStr
    # "write" is any change or message outside the workflow.
    effect: Literal["read", "write"]
    section_ids: tuple[str, ...]


class DraftContradiction(ContractModel):
    description: NonEmptyStr
    requirement_ids: tuple[str, ...]


class DraftQuestion(ContractModel):
    question: NonEmptyStr
    why: NonEmptyStr
    requirement_ids: tuple[str, ...]
    blocking: bool


class BriefDraft(ContractModel):
    summary: NonEmptyStr
    steps: tuple[Step, ...]
    inputs: tuple[DataItem, ...]
    outputs: tuple[DataItem, ...]
    requirements: tuple[DraftRequirement, ...]
    needs: tuple[Need, ...]
    contradictions: tuple[DraftContradiction, ...]
    questions: tuple[DraftQuestion, ...]
    assumptions: tuple[NonEmptyStr, ...]


# --- What the owner decides --------------------------------------------------------


class NewRequirement(ContractModel):
    statement: NonEmptyStr
    applicability: NonEmptyStr


class NewNeed(ContractModel):
    """Something the process needs that extraction missed."""

    description: NonEmptyStr
    effect: Literal["read", "write"]
    section_ids: tuple[str, ...] = ()  # where the documents mention it, if so


class AppliesWhen(ContractModel):
    """Narrows when a requirement applies. Its statement is never reworded."""

    requirement_id: RequirementId
    applicability: NonEmptyStr


class BriefCorrection(ContractModel):
    """The descriptive parts, as the owner says they should read.

    A list replaces the whole list; a part left out stays as it is. Rules,
    needs and quotes have no place here: they change only as said below.
    """

    summary: NonEmptyStr | None = None
    steps: tuple[Step, ...] | None = None
    inputs: tuple[DataItem, ...] | None = None
    outputs: tuple[DataItem, ...] | None = None
    assumptions: tuple[NonEmptyStr, ...] | None = None


class OwnerDecision(ContractModel):
    """An answer to a question, or a change of the owner's own.

    An answer to an ordinary question that changes no rule or need becomes a
    requirement in the owner's exact words.
    """

    question_id: QuestionId | None = None
    text: NonEmptyStr
    withdraws: tuple[str, ...] = ()  # requirements or needs
    applies_when: tuple[AppliesWhen, ...] = ()
    adds: tuple[NewRequirement, ...] = ()
    adds_needs: tuple[NewNeed, ...] = ()
    # Fields added later are left out when unused: stored briefs keep their
    # hashes.
    corrects: BriefCorrection | None = Field(default=None, exclude_if=is_empty)
    # Withdrawn requirements or needs that apply again, under their old IDs.
    restores: tuple[str, ...] = Field(default=(), exclude_if=is_empty)
    # Further questions that this same decision settles. Only the owner can say
    # so: code cannot tell a repeated question from another gap in one rule.
    also_answers: tuple[QuestionId, ...] = Field(
        default=(), exclude_if=is_empty
    )

    @property
    def answers(self) -> tuple[str, ...]:
        first = (self.question_id,) if self.question_id else ()
        return (*first, *self.also_answers)

    @property
    def sets_policy(self) -> bool:
        """Whether it changes a rule or the scope, and not only a text."""
        return bool(
            self.withdraws
            or self.applies_when
            or self.adds
            or self.adds_needs
            or self.restores
        )


# --- The checked brief -------------------------------------------------------------


class Question(ContractModel):
    id: QuestionId
    kind: Literal["contradiction", "missing"]
    question: NonEmptyStr
    why: NonEmptyStr
    requirement_ids: tuple[RequirementId, ...]
    blocking: bool


class BriefStep(Step):
    # The owner's words, if the owner wrote or changed this step. Without them
    # it is as extracted from the documents.
    owner_decision: NonEmptyStr | None = Field(
        default=None, exclude_if=is_empty
    )


class BriefDataItem(DataItem):
    owner_decision: NonEmptyStr | None = Field(  # as for a step
        default=None, exclude_if=is_empty
    )


class BriefNeed(Need):
    # The owner's words, if the owner added this need.
    owner_decision: NonEmptyStr | None = None


class ScopeDecision(ContractModel):
    """The owner took this need out of scope, and why.

    ``need.section_ids`` still says where the documents ask for it.
    """

    need: BriefNeed
    decision: NonEmptyStr


class Brief(ContractModel):
    revision: PositiveInt
    previous_sha256: str | None
    source_fingerprint: str
    objective: NonEmptyStr  # the owner's
    summary: NonEmptyStr
    steps: tuple[BriefStep, ...]
    inputs: tuple[BriefDataItem, ...]
    outputs: tuple[BriefDataItem, ...]
    requirements: tuple[Requirement, ...]
    needs: tuple[BriefNeed, ...]
    questions: tuple[Question, ...]
    assumptions: tuple[NonEmptyStr, ...]
    decisions: tuple[OwnerDecision, ...] = ()
    # Kept so that the owner can see what no longer applies.
    withdrawn_requirements: tuple[Requirement, ...] = ()
    withdrawn_needs: tuple[BriefNeed, ...] = ()
    # Why the owner rewrote the summary, if it is not the extracted one.
    summary_owner_decision: NonEmptyStr | None = Field(
        default=None, exclude_if=is_empty
    )
    # Those of ``assumptions`` that the owner wrote.
    owner_assumptions: tuple[NonEmptyStr, ...] = Field(
        default=(), exclude_if=is_empty
    )

    @property
    def sha256(self) -> str:
        return content_sha256(self.model_dump(mode="json"))

    @property
    def open_questions(self) -> tuple[Question, ...]:
        answered = {name for d in self.decisions for name in d.answers}
        return tuple(q for q in self.questions if q.id not in answered)

    @property
    def scope_decisions(self) -> tuple[ScopeDecision, ...]:
        # A need can be restored and withdrawn again: the last time counts.
        last = {
            name: number
            for number, decision in enumerate(self.decisions)
            for name in decision.withdraws
        }
        return tuple(
            ScopeDecision(need=need, decision=decision.text)
            for number, decision in enumerate(self.decisions)
            for need in self.withdrawn_needs
            if last[need.id] == number
        )


class ConfirmedBrief(ContractModel):
    """One exact revision, accepted by the owner. Made only by ``confirm``."""

    brief: Brief
    brief_sha256: str
    source_fingerprint: str
    confirmed_at: datetime

    @model_validator(mode="after")
    def _matches(self) -> Self:
        if self.brief_sha256 != self.brief.sha256:
            raise ValueError("this is not the revision that was confirmed")
        if self.source_fingerprint != self.brief.source_fingerprint:
            raise ValueError("the brief was made from other documents")
        return self


def check_brief(
    draft: BriefDraft, *, objective: str, sources: SourceSet
) -> Brief:
    """Check every reference and quote. Raises ``DesignIssues``.

    A bad quote refuses the whole draft: dropping it would hide the problem.
    """
    sections = {name: section.text for name, section in sources.sections()}
    issues: list[Issue] = []

    issues += _check_ids("requirements", "R", [r.id for r in draft.requirements])
    issues += _check_ids("needs", "N", [need.id for need in draft.needs])
    known = {item.id for item in draft.requirements}

    for name in ("steps", "inputs", "outputs", "needs"):
        for index, item in enumerate(getattr(draft, name)):
            issues += [
                _unknown_section(f"{name}.{index}.section_ids", section)
                for section in item.section_ids
                if section not in sections
            ]
    for name in ("contradictions", "questions"):
        for index, item in enumerate(getattr(draft, name)):
            path = f"{name}.{index}.requirement_ids"
            issues += [
                _issue("unknown_requirement", path, f"no requirement {ref!r}")
                for ref in item.requirement_ids
                if ref not in known
            ]
            if name == "contradictions" and len(set(item.requirement_ids)) < 2:
                message = "name at least two requirements that disagree"
                issues.append(_issue("invalid_structure", path, message))

    requirements = []
    for index, item in enumerate(draft.requirements):
        path = f"requirements.{index}.quotes"
        if not item.quotes:
            message = "at least one quote is needed"
            issues.append(_issue("invalid_structure", path, message))
        quotes = []
        for place, quote in enumerate(item.quotes):
            where = f"{path}.{place}"
            if quote.section_id not in sections:
                issues.append(_unknown_section(where, quote.section_id))
            elif found := find_quote(sections[quote.section_id], quote.quote):
                # The document's own words, not the model's copy of them.
                quotes.append(
                    QuoteSource(
                        kind="quote", section_id=quote.section_id, quote=found
                    )
                )
            else:
                message = (
                    f"not found word for word in {quote.section_id}; copy one "
                    "continuous passage from one section exactly"
                )
                issues.append(_issue("quote_not_found", where, message))
        requirements.append((item, quotes))
    if issues:
        raise DesignIssues(issues)

    return Brief(
        revision=1,
        previous_sha256=None,
        source_fingerprint=sources.fingerprint,
        objective=objective,
        requirements=tuple(
            Requirement(
                id=item.id,
                statement=item.statement,
                applicability=item.applicability,
                sources=quotes,
            )
            for item, quotes in requirements
        ),
        needs=tuple(BriefNeed(**dict(need)) for need in draft.needs),
        questions=_questions(draft),
        summary=draft.summary,
        steps=tuple(BriefStep(**dict(step)) for step in draft.steps),
        inputs=tuple(BriefDataItem(**dict(item)) for item in draft.inputs),
        outputs=tuple(BriefDataItem(**dict(item)) for item in draft.outputs),
        assumptions=draft.assumptions,
    )


def _questions(draft: BriefDraft) -> tuple[Question, ...]:
    """Contradictions first. Each one blocks, whatever the model thinks."""
    asked = [
        {
            "kind": "contradiction",
            "question": item.description,
            "why": "These rules disagree, and only the owner can decide.",
            "requirement_ids": tuple(dict.fromkeys(item.requirement_ids)),
            "blocking": True,
        }
        for item in draft.contradictions
    ] + [{"kind": "missing", **dict(item)} for item in draft.questions]
    return tuple(
        Question(id=f"Q{number}", **item)
        for number, item in enumerate(asked, start=1)
    )


def _check_ids(path: str, letter: str, ids: list[str]) -> list[Issue]:
    if ids == [f"{letter}{n}" for n in range(1, len(ids) + 1)]:
        return []
    message = f"number them {letter}1, {letter}2, ... in order"
    return [_issue("wrong_ids", path, message)]


def _issue(code: DesignIssueCode, path: str, message: str) -> Issue:
    return Issue(code=code, path=path, message=message)


def _unknown_section(path: str, section: str) -> Issue:
    return _issue("unknown_section", path, f"there is no section {section!r}")


# --- Owner decisions -----------------------------------------------------------------


def decide(brief: Brief, decisions: Sequence[OwnerDecision]) -> Brief:
    """The next revision, with all decisions applied in order, or none.

    Raises ``DesignIssues``. The given brief stays as it was.
    """
    if not decisions:
        raise DesignIssues([_issue("no_change", "decisions", "none given")])
    changed = brief
    for index, decision in enumerate(decisions):
        changed = _apply(changed, decision, f"decisions.{index}")
    return changed.model_copy(
        update={
            "revision": brief.revision + 1,
            "previous_sha256": brief.sha256,
        }
    )


def _apply(brief: Brief, decision: OwnerDecision, path: str) -> Brief:
    known = {q.id: q for q in brief.questions}
    questions = []
    for name in decision.answers:
        if name not in known:
            message = f"no question {name}"
            raise DesignIssues([_issue("unknown_question", path, message)])
        if known[name] not in brief.open_questions or known[name] in questions:
            message = f"{name} already has an answer"
            raise DesignIssues([_issue("already_answered", path, message)])
        questions.append(known[name])

    requirements = {item.id: item for item in brief.requirements}
    needs = {item.id: item for item in brief.needs}
    narrowed = [change.requirement_id for change in decision.applies_when]
    unknown = [
        name
        for name in decision.withdraws
        if name not in requirements and name not in needs
    ]
    unknown += [
        name
        for name in narrowed
        if name not in requirements or name in decision.withdraws
    ]
    if unknown or len(set(narrowed)) < len(narrowed):
        message = f"cannot be changed here: {', '.join(unknown or narrowed)}"
        raise DesignIssues([_issue("unknown_id", path, message)])
    old_requirements = {item.id: item for item in brief.withdrawn_requirements}
    old_needs = {item.id: item for item in brief.withdrawn_needs}
    back = set(decision.restores)
    unknown = sorted(back - old_requirements.keys() - old_needs.keys())
    if unknown or len(back) < len(decision.restores):
        message = f"not withdrawn, or named twice: {', '.join(unknown)}"
        raise DesignIssues([_issue("unknown_id", f"{path}.restores", message)])
    corrected = _corrected(brief, decision)
    if decision.corrects is not None and not corrected:
        message = "it reads like this already"
        raise DesignIssues([_issue("no_change", f"{path}.corrects", message)])

    source = OwnerDecisionSource(kind="owner_decision", text=decision.text)
    gone = set(decision.withdraws)
    for change in decision.applies_when:
        old = requirements[change.requirement_id]
        requirements[old.id] = old.model_copy(
            update={
                "applicability": change.applicability,
                "sources": (*old.sources, source),
            }
        )
    # The quotes stay, and the owner's words are added.
    requirements |= {
        name: item.model_copy(update={"sources": (*item.sources, source)})
        for name, item in old_requirements.items()
        if name in back
    }
    needs |= {name: item for name, item in old_needs.items() if name in back}
    adds = decision.adds
    if not decision.sets_policy:
        if not questions and not corrected:
            message = "say what to add, withdraw or narrow"
            raise DesignIssues([_issue("no_change", path, message)])
        if missing := [q.question for q in questions if q.kind == "missing"]:
            adds = (
                NewRequirement(
                    statement=decision.text,
                    applicability=f"Answers: {' '.join(missing)}",
                ),
            )
    # Numbers are never used again, so an ID always means the same rule.
    used = [*brief.requirements, *brief.withdrawn_requirements]
    first = max((int(item.id[1:]) for item in used), default=0) + 1
    for number, new in enumerate(adds, start=first):
        requirements[f"R{number}"] = Requirement(
            id=f"R{number}", sources=(source,), **dict(new)
        )
    used = [*brief.needs, *brief.withdrawn_needs]
    first = max((int(item.id[1:]) for item in used), default=0) + 1
    for number, new in enumerate(decision.adds_needs, start=first):
        needs[f"N{number}"] = BriefNeed(
            id=f"N{number}", owner_decision=decision.text, **dict(new)
        )

    def split(items: Iterable) -> tuple[tuple, tuple]:
        # By number, which is the order they already have unless one came back.
        items = sorted(items, key=lambda item: int(item.id[1:]))
        return (
            tuple(item for item in items if item.id not in gone),
            tuple(item for item in items if item.id in gone),
        )

    kept, withdrawn = split(requirements.values())
    kept_needs, withdrawn_needs = split(needs.values())
    changed = brief.model_copy(
        update={
            "requirements": kept,
            "needs": kept_needs,
            "decisions": (*brief.decisions, decision),
            "withdrawn_requirements": (
                *(r for r in brief.withdrawn_requirements if r.id not in back),
                *withdrawn,
            ),
            "withdrawn_needs": (
                *(n for n in brief.withdrawn_needs if n.id not in back),
                *withdrawn_needs,
            ),
            **corrected,
        }
    )
    for question in questions:
        if question.kind != "contradiction":
            continue
        unsettled = _unsettled(changed, question)
        # "Both apply" has to say when each one does, in this decision.
        left = {item.id for item in kept} & set(question.requirement_ids)
        if unsettled is None and len(left) > 1 and not left & set(narrowed):
            unsettled = _HOW_TO_SETTLE
        if unsettled:
            raise DesignIssues(
                [_issue("contradiction_not_settled", path, unsettled)]
            )
    return changed


def _corrected(brief: Brief, decision: OwnerDecision) -> dict[str, Any]:
    """The parts that change. What the owner wrote or changed is marked with
    the decision; an entry sent back exactly as it was keeps its origin.
    """
    new, changed = decision.corrects, {}
    if new is None:
        return changed
    if new.summary is not None and new.summary != brief.summary:
        changed["summary"] = new.summary
        changed["summary_owner_decision"] = decision.text
    for name, kind in (
        ("steps", BriefStep),
        ("inputs", BriefDataItem),
        ("outputs", BriefDataItem),
    ):
        if (wanted := getattr(new, name)) is None:
            continue
        before = getattr(brief, name)
        known = {_content(item): item for item in before}
        after = tuple(
            known.get(_content(item))
            or kind(**dict(item), owner_decision=decision.text)
            for item in wanted
        )
        if after != before:
            changed[name] = after
    if new.assumptions is not None and new.assumptions != brief.assumptions:
        extracted = set(brief.assumptions) - set(brief.owner_assumptions)
        changed["assumptions"] = new.assumptions
        changed["owner_assumptions"] = tuple(
            text for text in new.assumptions if text not in extracted
        )
    return changed


def _content(item: Step | DataItem) -> str:
    return item.model_dump_json(exclude={"owner_decision"})


_HOW_TO_SETTLE = (
    "withdraw rules until one is left, or use applies_when to say when each "
    "one applies, in different words"
)


def _unsettled(brief: Brief, question: Question) -> str | None:
    """Why the rules in a contradiction still compete, if they do.

    Code can require a written difference. It cannot judge whether that
    difference makes sense: the owner does.
    """
    left = [r for r in brief.requirements if r.id in question.requirement_ids]
    if len(left) < 2:
        return None
    texts = {" ".join(r.applicability.casefold().split()) for r in left}
    if len(texts) < len(left) or any(len(text.split()) < 3 for text in texts):
        return _HOW_TO_SETTLE
    return None


# --- Confirming ----------------------------------------------------------------------


def confirm(
    brief: Brief, expected_sha256: str, *, sources: SourceSet, at: datetime
) -> ConfirmedBrief:
    """Accept exactly the revision the owner looked at.

    Everything is checked again, because a brief can have been stored or
    edited in between. Raises ``DesignIssues``.
    """
    issues = []
    if brief.sha256 != expected_sha256:
        message = "the brief is not the revision being confirmed"
        issues.append(_issue("stale_revision", "brief", message))
    if brief.source_fingerprint != sources.fingerprint:
        message = "the documents are not the ones the brief was made from"
        issues.append(_issue("sources_changed", "sources", message))
    if not brief.steps:
        message = "the documents describe no process"
        issues.append(_issue("nothing_to_build", "steps", message))
    issues += [
        _issue("open_question", f"questions.{q.id}", "needs an answer")
        for q in brief.open_questions
        if q.blocking
    ]
    issues += [
        _issue("contradiction_not_settled", f"questions.{q.id}", problem)
        for q in brief.questions
        if q.kind == "contradiction" and (problem := _unsettled(brief, q))
    ]
    known = {name for name, _ in sources.sections()}
    issues += [
        _unknown_section(place, section)
        for place, item in (
            *((need.id, need) for need in brief.needs),
            *(
                (f"{name}.{index}", item)
                for name in ("steps", "inputs", "outputs")
                for index, item in enumerate(getattr(brief, name))
            ),
        )
        for section in item.section_ids
        if section not in known
    ]
    issues += unverified_quotes(brief.requirements, sources)
    if issues:
        raise DesignIssues(issues)
    return ConfirmedBrief(
        brief=brief,
        brief_sha256=expected_sha256,
        source_fingerprint=brief.source_fingerprint,
        confirmed_at=at,
    )


def unverified_quotes(
    requirements: Sequence[Requirement], sources: SourceSet
) -> list[Issue]:
    """Every quote that is not in its section."""
    sections = {name: section.text for name, section in sources.sections()}
    return [
        _issue("quote_not_found", item.id, f"not in {source.section_id}")
        for item in requirements
        for source in item.sources
        if isinstance(source, QuoteSource)
        and not find_quote(sections.get(source.section_id, ""), source.quote)
    ]


def uncited_sections(brief: Brief, sources: SourceSet) -> tuple[str, ...]:
    """Sections that nothing refers to, not even something withdrawn."""
    everything = (*brief.requirements, *brief.withdrawn_requirements)
    cited = {
        source.section_id
        for item in everything
        for source in item.sources
        if isinstance(source, QuoteSource)
    }
    for group in (
        *(brief.steps, brief.inputs, brief.outputs),
        *(brief.needs, brief.withdrawn_needs),
    ):
        cited.update(section for item in group for section in item.section_ids)
    return tuple(name for name, _ in sources.sections() if name not in cited)


def review_notes(brief: Brief, sources: SourceSet) -> tuple[Note, ...]:
    """What the owner should look at before confirming."""
    notes = [
        Note(
            code="section_not_cited",
            subject=name,
            message="nothing in the brief refers to this section",
        )
        for name in uncited_sections(brief, sources)
    ]
    notes += [
        Note(
            code="content_not_read",
            subject=f"D{position}",
            message=f"{flag.count} {FLAG_TEXT[flag.code]}",
        )
        for position, document in enumerate(sources.documents, start=1)
        for flag in document.flags
    ]
    for item in brief.requirements:
        origin = " ".join(
            source.quote if isinstance(source, QuoteSource) else source.text
            for source in item.sources
        )
        extra = numbers(f"{item.statement} {item.applicability}")
        if extra := extra - numbers(origin):
            message = f"not in its sources: {', '.join(sorted(extra))}"
            notes.append(
                Note(
                    code="number_not_in_source", subject=item.id, message=message
                )
            )
    return (*notes, *open_question_notes(brief))


def open_question_notes(brief: Brief) -> tuple[Note, ...]:
    return tuple(
        Note(
            code="question_left_open", subject=item.id, message=item.question
        )
        for item in brief.open_questions
    )
