"""Follows one requirement from its document to a finished run.

Every link is looked up again here, not remembered from an earlier step.
"""

from dataclasses import dataclass

from praxis.design.brief import ConfirmedBrief
from praxis.design.compile import WorkflowDraft
from praxis.design.grounding import find_quote
from praxis.intake.contracts import Locator
from praxis.intake.sources import SourceSet
from praxis.runtime.state import RunState
from praxis.workflow.config import QuoteSource, Requirement
from praxis.workflow.messages import EvidenceRef, HandoffAction


class BrokenTrace(ValueError):
    """These records do not belong together, so no trace can be given."""


@dataclass(frozen=True)
class SourceTrace:
    text: str  # the quote, or the owner's words
    section_id: str | None = None  # None: an owner decision
    document: str | None = None
    heading_path: tuple[str, ...] = ()
    locator: Locator | None = None


@dataclass(frozen=True)
class CitationTrace:
    role: str
    where: str  # a handoff ID, or "final result"
    note: str  # written by a model


@dataclass(frozen=True)
class RequirementTrace:
    """``citations`` are valid references. They are NOT proof that the policy
    was followed.
    """

    requirement: Requirement
    sources: tuple[SourceTrace, ...]
    roles: tuple[str, ...]  # that were given the requirement
    citations: tuple[CitationTrace, ...]


def trace_requirement(
    requirement_id: str,
    *,
    sources: SourceSet,
    confirmed: ConfirmedBrief,
    draft: WorkflowDraft,
    state: RunState,
) -> RequirementTrace:
    """Raises ``BrokenTrace`` if any link is missing or does not match."""
    if confirmed.source_fingerprint != sources.fingerprint:
        raise BrokenTrace("the brief was made from other documents")
    if draft.brief_sha256 != confirmed.brief_sha256:
        raise BrokenTrace("the workflow was made from another brief")
    if state.config != draft.config:
        raise BrokenTrace("the run used another workflow")
    in_brief, in_workflow = (
        next((r for r in items if r.id == requirement_id), None)
        for items in (confirmed.brief.requirements, state.config.requirements)
    )
    if in_brief is None:
        raise BrokenTrace(f"the confirmed brief has no {requirement_id}")
    if in_brief != in_workflow:
        raise BrokenTrace(f"{requirement_id} differs in the workflow")

    sections = dict(sources.sections())
    found = []
    for source in in_brief.sources:
        if not isinstance(source, QuoteSource):
            found.append(SourceTrace(text=source.text))
            continue
        section = sections.get(source.section_id)
        if section is None or not find_quote(section.text, source.quote):
            raise BrokenTrace(f"a quote is not in {source.section_id}")
        position = int(source.section_id[1:].split("-")[0])
        found.append(
            SourceTrace(
                text=source.quote,
                section_id=source.section_id,
                document=sources.documents[position - 1].name,
                heading_path=section.heading_path,
                locator=section.locator,
            )
        )

    def cited(evidence: tuple[EvidenceRef, ...]) -> list[str]:
        return [
            item.note
            for item in evidence
            if (item.kind, item.ref) == ("requirement", requirement_id)
        ]

    citations = [
        CitationTrace(handoff.from_role, handoff.handoff_id, note)
        for handoff in state.handoffs
        if isinstance(handoff.body, HandoffAction)
        for note in cited(handoff.body.evidence)
    ]
    citations += [
        CitationTrace(state.current_role, "final result", note)
        for note in cited(state.final_evidence)
    ]
    return RequirementTrace(
        requirement=in_brief,
        sources=tuple(found),
        roles=tuple(
            role.id
            for role in state.config.roles
            if requirement_id in role.requirement_ids
        ),
        citations=tuple(citations),
    )
