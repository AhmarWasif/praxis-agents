"""What the Reviewer may report, and what code makes of it.

The Reviewer names problems and points at them. It has no field for a change, a
tool, a limit, a severity or an approval. Code checks every reference and
decides from the category alone whether a finding blocks and who can fix it.

A verified reference shows that the words exist. It does not show that the
Reviewer's judgement is right.
"""

from collections.abc import Iterable, Mapping
from typing import Any, Literal, NamedTuple

from pydantic import Field

from praxis.design.brief import (
    Brief,
    ConfirmedBrief,
    DraftQuote,
    uncited_sections,
)
from praxis.design.compile import WorkflowDraft
from praxis.design.grounding import find_quote
from praxis.design.issues import DesignIssueCode, DesignIssues, Issue
from praxis.intake.sources import SourceSet
from praxis.workflow.config import QuoteSource
from praxis.workflow.fields import ContractModel, NonEmptyStr

MAX_FINDINGS = 20

# Parts of a design that are not a role. Neither can be a role ID.
INPUT, OUTPUT = "(input)", "(output)"

Category = Literal[
    "policy_altered",
    "requirement_misplaced",
    "capability_misjudged",
    "design_incomplete",
    "policy_omitted",
    "need_omitted",
    "rules_conflict",
    "decision_undefined",
    "needless_complexity",
    "case_undefined",
    "other",
]
Severity = Literal["blocking", "advisory"]


class Rule(NamedTuple):
    severity: Severity
    fixed_by: Literal["architect", "owner"]
    evidence: tuple[str, ...]  # reference lists that may not be empty


RULES: dict[Category, Rule] = {
    "policy_altered": Rule("blocking", "architect", ("design_quotes",)),
    "requirement_misplaced": Rule(
        "blocking", "architect", ("requirement_ids", "role_ids")
    ),
    "capability_misjudged": Rule("blocking", "architect", ("need_ids",)),
    "design_incomplete": Rule("blocking", "architect", ("role_ids",)),
    # The rest of the blocking ones need a change to the confirmed brief.
    "policy_omitted": Rule("blocking", "owner", ("source_quotes",)),
    "need_omitted": Rule("blocking", "owner", ("source_quotes",)),
    "rules_conflict": Rule("blocking", "owner", ("requirement_ids",)),
    # Material: a result depends on it. Otherwise it is a case_undefined.
    "decision_undefined": Rule("blocking", "owner", ("output_fields",)),
    "needless_complexity": Rule("advisory", "architect", ("role_ids",)),
    "case_undefined": Rule("advisory", "owner", ()),
    "other": Rule("advisory", "owner", ()),
}

# --- What the model returns. Every field is required. -------------------------


class DesignQuote(ContractModel):
    quote: NonEmptyStr
    part: NonEmptyStr  # a role ID, "(input)" or "(output)"


class DraftFinding(ContractModel):
    reason: NonEmptyStr
    category: Category
    requirement_ids: tuple[str, ...]
    need_ids: tuple[str, ...]
    role_ids: tuple[str, ...]
    output_fields: tuple[str, ...]  # results that depend on the missing rule
    source_quotes: tuple[DraftQuote, ...]
    design_quotes: tuple[DesignQuote, ...]


class SectionAnswer(ContractModel):
    """About one section that nothing in the brief refers to."""

    section_id: str
    reason: NonEmptyStr
    has_missing_rule: bool


class PreviousAnswer(ContractModel):
    """About one blocking finding of the previous review.

    ``resolved`` must point at what changed: words in the new design that were
    not there before, a requirement whose roles changed, or a need whose
    decision changed.
    """

    finding_id: str
    reason: NonEmptyStr
    status: Literal["resolved", "still_open"]
    requirement_ids: tuple[str, ...]
    need_ids: tuple[str, ...]
    design_quotes: tuple[DesignQuote, ...]


class ReviewReply(ContractModel):
    uncited_sections: tuple[SectionAnswer, ...]
    previous_findings: tuple[PreviousAnswer, ...]
    findings: tuple[DraftFinding, ...] = Field(max_length=MAX_FINDINGS)


# --- The checked review -------------------------------------------------------


class Finding(ContractModel):
    id: str  # F1, F2, ... never used twice in one design
    category: Category
    severity: Severity
    fixed_by: Literal["architect", "owner"]
    reason: NonEmptyStr  # the Reviewer's opinion
    requirement_ids: tuple[str, ...]
    need_ids: tuple[str, ...]
    role_ids: tuple[str, ...]
    output_fields: tuple[str, ...]
    source_quotes: tuple[QuoteSource, ...]  # in the document's own words
    design_quotes: tuple[DesignQuote, ...]


Check = Literal[
    "quoted_words_gone",
    "new_words_found",
    "assignment_changed",
    "need_decision_changed",
    "role_removed",
]


class Resolution(ContractModel):
    """The Reviewer considers a finding resolved.

    ``checks`` is what code confirmed: that the design really changed there.
    Whether the change is right remains the Reviewer's opinion.
    """

    finding: Finding
    reason: NonEmptyStr
    design_quotes: tuple[DesignQuote, ...]
    checks: tuple[Check, ...] = Field(min_length=1)


class Review(ContractModel):
    """Bound to exactly what was reviewed. Code fills in the hashes."""

    draft_sha256: str
    brief_sha256: str
    source_fingerprint: str
    constraints_sha256: str
    reply: ReviewReply  # kept, so that everything below can be checked again
    findings: tuple[Finding, ...]  # new ones, and earlier ones still open
    resolutions: tuple[Resolution, ...]

    @property
    def blocking(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "blocking")


class Reviewed(NamedTuple):
    """An earlier draft with its review."""

    draft: WorkflowDraft
    review: Review


def check_review(
    reply: ReviewReply,
    *,
    draft: WorkflowDraft,
    confirmed: ConfirmedBrief,
    sources: SourceSet,
    earlier: tuple[Reviewed, ...] = (),
    by_owner: bool = False,
) -> Review:
    """Check every reference and answer. Raises ``DesignIssues``.

    One bad reference refuses the whole reply, as for a brief. ``by_owner``:
    the owner wrote the draft, and so may have settled anything in it.
    """
    issues: list[Issue] = []
    first = 1 + max(
        (int(f.id[1:]) for done in earlier for f in done.review.findings),
        default=0,
    )
    new = []
    for index, item in enumerate(reply.findings):
        problems, quotes = _check_finding(
            f"findings.{index}", item, draft, confirmed.brief, sources
        )
        issues += problems
        rule = RULES[item.category]
        new.append(
            Finding(
                id=f"F{first + index}",
                severity=rule.severity,
                fixed_by=rule.fixed_by,
                source_quotes=quotes,
                **item.model_dump(exclude={"source_quotes"}),
            )
        )
    issues += _check_sections(reply, uncited_sections(confirmed.brief, sources))
    problems, still_open, resolutions = _check_previous(
        reply, draft, earlier[-1] if earlier else None, by_owner
    )
    issues += problems
    if issues:
        raise DesignIssues(issues)
    return Review(
        draft_sha256=draft.sha256,
        brief_sha256=confirmed.brief_sha256,
        source_fingerprint=sources.fingerprint,
        constraints_sha256=draft.constraints_sha256,
        reply=reply,
        findings=(*still_open, *new),
        resolutions=tuple(resolutions),
    )


def _issue(code: DesignIssueCode, path: str, message: str) -> Issue:
    return Issue(code=code, path=path, message=message)


# --- One finding --------------------------------------------------------------


def _check_finding(
    path: str,
    item: DraftFinding,
    draft: WorkflowDraft,
    brief: Brief,
    sources: SourceSet,
) -> tuple[list[Issue], tuple[QuoteSource, ...]]:
    config = draft.config
    issues = [
        _issue(
            "evidence_missing", f"{path}.{name}", f"{item.category} needs this"
        )
        for name in RULES[item.category].evidence
        if not getattr(item, name)
    ]
    for name, code, known in (
        (
            "requirement_ids",
            "unknown_requirement",
            {r.id for r in brief.requirements},
        ),
        ("need_ids", "unknown_need", {need.id for need in brief.needs}),
        ("role_ids", "unknown_role", {role.id for role in config.roles}),
        (
            "output_fields",
            "unknown_output_field",
            {field.name for field in config.output_fields},
        ),
    ):
        issues += [
            _issue(code, f"{path}.{name}", f"there is no {ref!r}")
            for ref in getattr(item, name)
            if ref not in known
        ]
    if item.output_fields and item.category != "decision_undefined":
        message = (
            "output_fields is only for decision_undefined; use that category if "
            "a result depends on a missing rule"
        )
        issues.append(_issue("inconsistent_finding", path, message))

    sections = {name: section.text for name, section in sources.sections()}
    quotes = []
    for index, quote in enumerate(item.source_quotes):
        where = f"{path}.source_quotes.{index}"
        if quote.section_id not in sections:
            message = f"there is no section {quote.section_id!r}"
            issues.append(_issue("unknown_section", where, message))
        elif found := find_quote(sections[quote.section_id], quote.quote):
            quotes.append(
                QuoteSource(
                    kind="quote", section_id=quote.section_id, quote=found
                )
            )
        else:
            message = f"not found word for word in {quote.section_id}"
            issues.append(_issue("quote_not_found", where, message))
    issues += _check_design_quotes(path, item.design_quotes, draft)

    if item.category == "rules_conflict":
        named = set(item.requirement_ids)
        if len(named) < 2:
            message = "name at least two requirements that disagree"
            issues.append(_issue("evidence_missing", path, message))
        elif _settled(named, brief):
            message = "the owner has already decided when each of these applies"
            issues.append(_issue("overrules_owner", path, message))
    if item.category == "policy_omitted" and any(
        _withdrawn(quote, brief) for quote in quotes
    ):
        message = "the owner withdrew the rule with these words"
        issues.append(_issue("overrules_owner", path, message))
    return issues, tuple(quotes)


def _settled(named: set[str], brief: Brief) -> bool:
    """A confirmed brief has an owner decision for each contradiction."""
    decided = [
        set(q.requirement_ids)
        for q in brief.questions
        if q.kind == "contradiction"
    ] + [{c.requirement_id for c in d.applies_when} for d in brief.decisions]
    return any(named <= ids for ids in decided)


def _withdrawn(quote: QuoteSource, brief: Brief) -> bool:
    def inside(requirements: Iterable) -> bool:
        return any(
            isinstance(source, QuoteSource)
            and source.section_id == quote.section_id
            and quote.quote in source.quote
            for item in requirements
            for source in item.sources
        )

    return inside(brief.withdrawn_requirements) and not inside(
        brief.requirements
    )


def _check_design_quotes(
    path: str, quotes: tuple[DesignQuote, ...], draft: WorkflowDraft
) -> list[Issue]:
    texts = _texts(draft)
    issues = []
    for index, quote in enumerate(quotes):
        where = f"{path}.design_quotes.{index}"
        if quote.part not in texts:
            message = f"there is no part {quote.part!r}"
            issues.append(_issue("unknown_role", where, message))
        elif not _is_in(quote.quote, texts[quote.part]):
            message = f"not found word for word in {quote.part}"
            issues.append(_issue("quote_not_found", where, message))
    return issues


def _texts(draft: WorkflowDraft) -> dict[str, list[str]]:
    """The free text of each part of a design, which can be quoted."""

    def described(fields: Iterable) -> list[str]:
        return [field.description for field in fields]

    config = draft.config
    return {
        INPUT: described(config.input_fields),
        OUTPUT: described(config.output_fields),
    } | {
        role.id: [
            role.goal,
            *role.responsibilities,
            role.instructions,
            *described(role.handoff_fields),
        ]
        for role in config.roles
    }


def _is_in(quote: str, texts: Iterable[str]) -> bool:
    return any(find_quote(text, quote) for text in texts)


# --- Sections that nothing refers to ------------------------------------------


def _check_sections(
    reply: ReviewReply, uncited: tuple[str, ...]
) -> list[Issue]:
    """Each one is answered once, and the answer agrees with the findings."""
    path = "uncited_sections"
    answered = [answer.section_id for answer in reply.uncited_sections]
    if sorted(answered) != sorted(uncited):
        message = f"answer exactly these, once each: {', '.join(uncited)}"
        return [_issue("section_not_answered", path, message)]
    reported = {
        quote.section_id
        for finding in reply.findings
        if finding.category in ("policy_omitted", "need_omitted")
        for quote in finding.source_quotes
    }
    return [
        _issue(
            "inconsistent_finding",
            f"{path}.{index}",
            "has_missing_rule must be true exactly when a policy_omitted or "
            f"need_omitted finding quotes {answer.section_id}",
        )
        for index, answer in enumerate(reply.uncited_sections)
        if answer.has_missing_rule != (answer.section_id in reported)
    ]


# --- Blocking findings of the previous review ---------------------------------


def waiting_for_owner(review: Review) -> tuple[Finding, ...]:
    """Blocking findings that no change of the design can settle."""
    return tuple(f for f in review.blocking if f.fixed_by == "owner")


def check_left_to_owner(
    previous: Reviewed, draft: WorkflowDraft
) -> list[Issue]:
    """An Architect's revision may not decide a need that nothing covered in
    another way, unless the Reviewer said that the decision was wrong.
    """
    disputed = {
        need
        for finding in previous.review.blocking
        if finding.category == "capability_misjudged"
        for need in finding.need_ids
    }
    now = {need.need_id: need.decision for need in draft.proposal.needs}
    return [
        _issue(
            "overrules_owner",
            "needs",
            f"{gap.need_id} stays unsupported: only the owner can change that",
        )
        for gap in previous.draft.gaps
        if gap.decision == "unsupported"
        and gap.need_id not in disputed
        and now.get(gap.need_id) != "unsupported"
    ]


def _check_previous(
    reply: ReviewReply,
    draft: WorkflowDraft,
    previous: Reviewed | None,
    by_owner: bool,
) -> tuple[list[Issue], list[Finding], list[Resolution]]:
    """No blocking finding may disappear, or be closed without a change.

    The Reviewer is not asked about those that wait for the owner. They stay.
    """
    path = "previous_findings"
    blocking = previous.review.blocking if previous else ()
    waiting = (
        waiting_for_owner(previous.review) if previous and not by_owner else ()
    )
    before = {f.id: f for f in blocking if f not in waiting}
    answered = [answer.finding_id for answer in reply.previous_findings]
    if sorted(answered) != sorted(before):
        message = f"answer exactly these, once each: {', '.join(before)}"
        return [_issue("finding_not_answered", path, message)], [], []

    issues, still_open, resolutions = [], list(waiting), []
    for index, answer in enumerate(reply.previous_findings):
        finding = before[answer.finding_id]
        if answer.status == "still_open":
            still_open.append(finding)
            continue
        problems, checks = check_resolved(
            f"{path}.{index}", answer, finding, previous.draft, draft
        )
        issues += problems
        if not problems:
            resolutions.append(
                Resolution(
                    finding=finding,
                    reason=answer.reason,
                    design_quotes=answer.design_quotes,
                    checks=checks,
                )
            )
    return issues, still_open, resolutions


def check_resolved(
    path: str,
    answer: PreviousAnswer,
    finding: Finding,
    old: WorkflowDraft,
    new: WorkflowDraft,
) -> tuple[list[Issue], tuple[Check, ...]]:
    """That the design really changed where the answer says so."""
    issues = _check_design_quotes(path, answer.design_quotes, new)
    if issues:
        return issues, ()
    checks: list[Check] = []

    def expect(holds: bool, check: Check, message: str) -> None:
        if holds:
            checks.append(check)
        else:
            issues.append(_issue("not_resolved", path, message))

    old_texts, new_texts = _texts(old), _texts(new)
    if finding.category == "policy_altered":
        everything = [text for texts in new_texts.values() for text in texts]
        gone = not any(_is_in(q.quote, everything) for q in finding.design_quotes)
        expect(gone, "quoted_words_gone", "the quoted words are still there")
    for quote in answer.design_quotes:
        expect(
            not _is_in(quote.quote, old_texts.get(quote.part, [])),
            "new_words_found",
            f"the words quoted from {quote.part} were already there before",
        )

    parts = {*finding.role_ids, *(q.part for q in finding.design_quotes)}
    removed = bool(parts - set(new_texts))
    if removed:
        checks.append("role_removed")
    old_roles, new_roles = _assigned(old), _assigned(new)
    required = finding.category == "requirement_misplaced" and not removed
    named = answer.requirement_ids or (finding.requirement_ids if required else ())
    for name in named:
        expect(
            name in finding.requirement_ids
            and old_roles.get(name) != new_roles.get(name),
            "assignment_changed",
            f"{name} is not part of this finding, or has the same roles as before",
        )
    old_needs, new_needs = _decided(old), _decided(new)
    for name in answer.need_ids:
        expect(
            name in finding.need_ids and old_needs.get(name) != new_needs.get(name),
            "need_decision_changed",
            f"{name} is not part of this finding, or is decided as before",
        )
    if not issues and not set(checks) - {"quoted_words_gone"}:
        message = (
            "show what changed: new words in design_quotes, or requirement_ids "
            "or need_ids of the finding that are now handled differently"
        )
        issues.append(_issue("evidence_missing", path, message))
    return issues, tuple(dict.fromkeys(checks))


def _assigned(draft: WorkflowDraft) -> Mapping[str, set[str]]:
    return {
        item.id: {
            role.id
            for role in draft.config.roles
            if item.id in role.requirement_ids
        }
        for item in draft.config.requirements
    }


def _decided(draft: WorkflowDraft) -> Mapping[str, Any]:
    """What was decided for each need, leaving out the wording of the reason."""
    return {
        need.need_id: (need.decision, set(need.tools), set(need.input_fields))
        for need in draft.proposal.needs
    }


def same_design(first: WorkflowDraft, second: WorkflowDraft) -> bool:
    """Equal in everything that has an effect; explanations may differ."""
    return first.config == second.config and _decided(first) == _decided(second)
