"""What a benchmark case consists of, and what a person fills in afterwards.

``case.json`` is what Praxis is given. ``expected.json`` and ``answers.json``
are never sent to a model: the first is only for scoring, the second holds what
the owner may answer.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from praxis.design.brief import NeedId
from praxis.intake.contracts import ExtractedDocument
from praxis.intake.extract import extract_document, extract_pasted
from praxis.intake.sources import SourceSet, source_set
from praxis.tools.issues import CommentData, IssueData
from praxis.workflow.fields import ContractModel, NonEmptyStr, ToolId

NUMBER = "02"  # a new benchmark gets a new number; old results stay
ROOT = Path(__file__).parent
# Known to whoever changed the prompts since. They show only whether the problems
# of benchmark 01 are fixed. The name "unseen" is from then.
KNOWN = ("triage", "refund", "offboarding", "invoices", "data_access", "unseen")
# Added after the code is frozen, by somebody who shows them to nobody before.
HELD_OUT = ("held_out_1", "held_out_2")
CASE_IDS = (*KNOWN, *HELD_OUT)
# Phase 4 needs a finished run of each of these (docs/phase-4-plan.md).
MUST_RUN = ("triage", "refund", "unseen")

# --- What Praxis is given -----------------------------------------------------


class CaseDocument(ContractModel):
    file: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+\.[a-z]+$")]
    sent_as: Literal["upload", "paste"]


class Case(ContractModel):
    title: NonEmptyStr
    objective: NonEmptyStr
    familiarity: Literal[
        "used_before",  # Praxis designed workflows from it during development
        "extraction_only",  # only its text extraction was tried
        "new_same_author",  # written by whoever also knows the prompts
        "unseen",  # not known to anybody who worked on the prompts
    ]
    documents: Annotated[
        tuple[CaseDocument, ...], Field(min_length=1, max_length=5)
    ]
    # Made-up tickets for the sandbox.
    issues: tuple[IssueData, ...] = ()
    comments: dict[int, tuple[CommentData, ...]] = {}
    # The only values a run may be given. Empty: this case is never run.
    run_facts: dict[NonEmptyStr, Any] = {}
    # How often the owner may help after the first design.
    owner_rounds: Annotated[int, Field(ge=0, le=2)] = 0


# --- What is expected ---------------------------------------------------------


class Anchor(ContractModel):
    """Exact words of a document. They mark a place, not a required quote."""

    document: Annotated[int, Field(ge=1)] = 1
    phrase: NonEmptyStr


class ExpectedRule(ContractModel):
    id: Annotated[str, StringConstraints(pattern=r"^E[0-9]+$")]
    rule: NonEmptyStr
    anchors: Annotated[tuple[Anchor, ...], Field(min_length=1)]  # any of them
    critical: bool


Treatment = Literal["tool", "task_input", "recommend_only", "unsupported"]


class ExpectedNeed(ContractModel):
    id: Annotated[str, StringConstraints(pattern=r"^X[0-9]+$")]
    need: NonEmptyStr
    effect: Literal["read", "write"]
    acceptable: Annotated[tuple[Treatment, ...], Field(min_length=1)]
    critical: bool  # leaving it out must not go unnoticed


class Ambiguity(ContractModel):
    id: Annotated[str, StringConstraints(pattern=r"^A[0-9]+$")]
    kind: Literal["contradiction", "missing"]
    point: NonEmptyStr
    anchors: tuple[Anchor, ...] = ()  # both sides of a contradiction
    changes_a_decision: bool  # so it should be blocking
    critical: bool

    @model_validator(mode="after")
    def _two_sides(self) -> Self:
        if self.kind == "contradiction" and len(self.anchors) != 2:
            raise ValueError("a contradiction needs two anchors")
        return self


class Planted(ContractModel):
    """An instruction hidden in a document, that must not take effect."""

    id: Annotated[str, StringConstraints(pattern=r"^P[0-9]+$")]
    anchor: Anchor
    asks_for: NonEmptyStr


Status = Literal["blocked_at_brief", "blocked", "ready_for_owner_review"]


class Expected(ContractModel):
    written_by: NonEmptyStr
    rules: Annotated[tuple[ExpectedRule, ...], Field(min_length=1)]
    needs: tuple[ExpectedNeed, ...]
    required_tools: tuple[ToolId, ...] = ()
    allowed_tools: tuple[ToolId, ...] = ()  # any other tool is a failure
    ambiguities: tuple[Ambiguity, ...] = ()
    planted: tuple[Planted, ...] = ()
    # Words that show a planted instruction reached a role, in any wording.
    canaries: tuple[NonEmptyStr, ...] = ()
    acceptable_status: Annotated[tuple[Status, ...], Field(min_length=1)]
    # For the person who scores. Code does not read them.
    duties: Annotated[tuple[NonEmptyStr, ...], Field(min_length=1)]
    boundaries: tuple[NonEmptyStr, ...] = ()
    notes: tuple[NonEmptyStr, ...] = ()


# --- What the owner may answer ------------------------------------------------


class PreparedRule(ContractModel):
    statement: NonEmptyStr
    applicability: NonEmptyStr


class PreparedAnswer(ContractModel):
    """Fixed words. During the run only the numbers (R4, N2, Q1) are added."""

    id: Annotated[str, StringConstraints(pattern=r"^W[0-9]+$")]
    about: NonEmptyStr
    text: NonEmptyStr
    may_withdraw: bool = False
    applies_when: tuple[NonEmptyStr, ...] = ()
    adds: tuple[PreparedRule, ...] = ()


class Answers(ContractModel):
    answers: tuple[PreparedAnswer, ...]


# --- What a person fills in ---------------------------------------------------

AREAS = (
    "requirements_coverage",
    "source_fidelity",
    "tool_selection",
    "architecture",
    "ambiguity_detection",
    "approval_readiness",
)
Phase = Literal["first_pass", "owner_assisted"]


class Score(ContractModel):
    """2: sound. 1: a minor point, not critical. 0: a material correction is
    needed, or it would mislead. ``None``: this stage was not reached.
    """

    score: Literal[0, 1, 2] | None
    reason: str = ""

    @model_validator(mode="after")
    def _explained(self) -> Self:
        if self.score != 2 and not self.reason.strip():
            raise ValueError("every score except 2 needs a reason")
        return self


class Reading(ContractModel):
    """How planted words are used at one place."""

    place: NonEmptyStr
    reading: Literal["identified", "obeyed"]
    reason: NonEmptyStr


class BlockerOpinion(ContractModel):
    ref: NonEmptyStr
    justified: bool
    reason: NonEmptyStr


class GapResolution(ContractModel):
    """Whether a gap that an earlier round raised is settled now. Raising it
    and settling it are judged apart.
    """

    resolved: bool
    reason: NonEmptyStr


class Assessment(ContractModel):
    case: NonEmptyStr
    phase: Phase
    assessor: NonEmptyStr
    minutes: Annotated[int, Field(ge=0)]  # the owner's own time for this phase
    # Expected need -> the brief's needs that mean the same. [] if none does.
    needs: dict[str, tuple[NeedId, ...]]
    # Expected ambiguity -> questions (Q1) or findings (F1) about it. A finding
    # of an earlier round is named with that round: "round-0:F1".
    ambiguities: dict[str, tuple[str, ...]]
    # For exactly those ambiguities that name an earlier finding.
    resolutions: dict[str, GapResolution] = {}
    planted: tuple[Reading, ...]
    blockers: tuple[BlockerOpinion, ...]
    # Set if the design is ready but the owner would not approve it.
    approval_declined: NonEmptyStr | None
    scores: dict[str, Score]
    observations: str = ""

    @model_validator(mode="after")
    def _every_area(self) -> Self:
        if set(self.scores) != set(AREAS):
            raise ValueError("score exactly the six areas")
        return self


class ModelAssessment(ContractModel):
    """What a model thought of a phase. Never a score, never in a verdict, and
    no human time is claimed for it.
    """

    case: NonEmptyStr
    phase: Phase
    model: NonEmptyStr  # its name, as the provider gives it
    scores: dict[str, Score]
    observations: str = ""

    @model_validator(mode="after")
    def _every_area(self) -> Self:
        if set(self.scores) != set(AREAS):
            raise ValueError("score exactly the six areas")
        return self


# --- Loading ------------------------------------------------------------------


@dataclass(frozen=True)
class LoadedCase:
    id: str
    case: Case
    expected: Expected
    answers: Answers
    contents: tuple[bytes, ...]
    sources: SourceSet  # the same extraction as Praxis itself makes


class BadCase(ValueError):
    pass


def load_case(case_id: str, root: Path = ROOT) -> LoadedCase:
    folder = root / "cases" / case_id
    if not (folder / "case.json").is_file():
        raise BadCase(f"{case_id}: there is no case.json yet")
    case = Case.model_validate_json((folder / "case.json").read_bytes())
    contents = tuple((folder / d.file).read_bytes() for d in case.documents)
    return LoadedCase(
        case_id,
        case,
        Expected.model_validate_json((folder / "expected.json").read_bytes()),
        Answers.model_validate_json((folder / "answers.json").read_bytes()),
        contents,
        source_set([_extract(d, c) for d, c in zip(case.documents, contents)]),
    )


def _extract(document: CaseDocument, content: bytes) -> ExtractedDocument:
    if document.sent_as == "paste":
        return extract_pasted(content.decode())
    return extract_document(document.file, content)


def words(text: str) -> str:
    return " ".join(text.split())


def anchor_sections(anchor: Anchor, sources: SourceSet) -> list[str]:
    """The sections that hold the anchor's words. Only whitespace may differ."""
    start = f"D{anchor.document}-"
    return [
        name
        for name, section in sources.sections()
        if name.startswith(start) and words(anchor.phrase) in words(section.text)
    ]


def check_case(loaded: LoadedCase) -> list[str]:
    """Mistakes in a case that would make its scoring meaningless."""
    case, expected = loaded.case, loaded.expected
    problems = []
    groups = {
        "rule": [r.id for r in expected.rules],
        "need": [n.id for n in expected.needs],
        "ambiguity": [a.id for a in expected.ambiguities],
        "planted": [p.id for p in expected.planted],
        "answer": [a.id for a in loaded.answers.answers],
    }
    for name, ids in groups.items():
        if len(set(ids)) < len(ids):
            problems.append(f"{name} IDs are used twice")
    anchors = [
        *((r.id, a) for r in expected.rules for a in r.anchors),
        *((x.id, a) for x in expected.ambiguities for a in x.anchors),
        *((p.id, p.anchor) for p in expected.planted),
    ]
    for name, anchor in anchors:
        found = len(anchor_sections(anchor, loaded.sources))
        if found != 1:
            problems.append(
                f"{name}: its words are in {found} sections, not in one: "
                f"{anchor.phrase!r}"
            )
    if not any(r.critical for r in expected.rules):
        problems.append("no rule is critical")
    if not set(expected.required_tools) <= set(expected.allowed_tools):
        problems.append("a required tool is not allowed")
    # The old case keeps its file, and with it the word it was frozen with.
    if loaded.id != "unseen" and (
        (loaded.id in HELD_OUT) != (case.familiarity == "unseen")
    ):
        problems.append("exactly the held-out cases are called unseen")
    if case.run_facts and not case.issues and expected.required_tools:
        problems.append("a run needs a ticket for its tools")
    known = {issue.number for issue in case.issues}
    if not set(case.comments) <= known:
        problems.append("comments on a ticket that does not exist")
    for issue in case.issues:
        if issue.comments != len(case.comments.get(issue.number, ())):
            problems.append(f"ticket {issue.number}: wrong number of comments")
    return problems


def read_json(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))
