"""Rules for design tasks and stored briefs. Pure: no database, no model.

The PostgreSQL store applies them while it holds the project's lock.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from praxis.design.brief import (
    Brief,
    ConfirmedBrief,
    OwnerDecision,
    confirm,
    decide,
)
from praxis.design.calls import DesignBudget
from praxis.design.edits import WorkflowEdit
from praxis.design.issues import DesignIssues, Issue
from praxis.design.readiness import RefinementBudget
from praxis.intake.sources import SourceSet
from praxis.runtime.state import ModelPin, Usage
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from praxis.workflow.validation import PlatformCaps

TaskStatus = Literal["queued", "running", "succeeded", "failed", "interrupted"]
TaskEventType = Literal[
    "queued",
    "started",
    "call_started",
    "call_ended",
    "succeeded",
    "failed",
    "interrupted",
]
ACTIVE = ("queued", "running")
TaskKind = Literal["extract_brief", "design_workflow", "review_edit"]

# A placeholder. The whole brief is sent to a model later.
MAX_BRIEF_CHARS = 300_000


@dataclass(frozen=True)
class DesignContext:
    """What a workflow design is made from. Fixed when it is asked for."""

    brief_id: UUID
    brief_sha256: str
    tools: tuple[ToolDeclaration, ...]  # every tool of the server, exactly
    caps: PlatformCaps
    constraints_sha256: str  # of the tools and limits, as they were stored
    # Left open by the owner on purpose. An acknowledgement, not an answer.
    acknowledged_question_ids: tuple[str, ...]
    # Only for the review of an owner's edit: what was edited, and the edit.
    base_version_id: UUID | None = None
    edit: WorkflowEdit | None = None

    @property
    def catalog(self) -> ToolCatalog:
        return ToolCatalog(self.tools)


@dataclass(frozen=True)
class DesignTask:
    id: UUID
    project_id: UUID
    source_set_id: UUID
    number: int  # counts the project's tasks
    kind: TaskKind
    model_pin: ModelPin
    budget: DesignBudget | RefinementBudget
    status: TaskStatus
    failure_code: str | None
    created_at: datetime
    ended_at: datetime | None
    context: DesignContext | None = None  # not for an extraction


@dataclass(frozen=True)
class TaskEvent:
    sequence: int
    type: TaskEventType
    call: int | None
    details: dict[str, Any]
    at: datetime


@dataclass(frozen=True)
class StoredBrief:
    id: UUID
    project_id: UUID
    source_set_id: UUID
    number: int  # counts the project's briefs; ``brief.revision`` starts again
    brief: Brief
    created_at: datetime
    confirmed_at: datetime | None


# --- Reasons to refuse a change ------------------------------------------------


class Conflict(Exception):
    """The caller looked at something that is no longer so. ``details`` hold
    IDs and numbers only.
    """

    code: str

    def __init__(self, **details: Any) -> None:
        self.details = details
        super().__init__(self.code)


class DesignTaskActive(Conflict):
    code = "design_task_active"


class StaleTask(Conflict):
    """Another task was made since. Most likely the same request came twice."""

    code = "stale_task"


class DecisionsWouldBeDiscarded(Conflict):
    code = "decisions_would_be_discarded"


class StaleBrief(Conflict):
    code = "stale_brief"


class StaleRevision(Conflict):
    code = "stale_revision"


class SourcesChanged(Conflict):
    code = "sources_changed"


def check_last_task(
    last_task: DesignTask | None, expected_last_task: UUID | None
) -> None:
    """Every request makes a task, so naming the last one makes a repeated
    request fail, whether its first copy is still running or long finished.
    """
    if last_task and last_task.status in ACTIVE:
        raise DesignTaskActive(task_id=str(last_task.id))
    current = last_task.id if last_task else None
    if current != expected_last_task:
        raise StaleTask(last_task_id=str(current) if current else None)


def check_new_extraction(
    last_task: DesignTask | None,
    latest: StoredBrief | None,
    *,
    expected_last_task: UUID | None,
    discard_decisions: bool,
) -> None:
    check_last_task(last_task, expected_last_task)
    if latest and latest.brief.decisions and not discard_decisions:
        raise DecisionsWouldBeDiscarded(brief_id=str(latest.id))


def check_current(
    stored: StoredBrief,
    latest: StoredBrief,
    expected_sha256: str,
    sources: SourceSet,
) -> None:
    """Only the latest brief, exactly as seen, for the documents in use now."""
    if stored.id != latest.id:
        raise StaleBrief(latest_brief_id=str(latest.id))
    if stored.brief.sha256 != expected_sha256:
        raise StaleRevision()
    if stored.brief.source_fingerprint != sources.fingerprint:
        raise SourcesChanged()


def next_revision(
    brief: Brief, decisions: Sequence[OwnerDecision], sources: SourceSet
) -> Brief:
    """Raises ``DesignIssues``. Checks here what could only be found when
    confirming otherwise, because a saved revision cannot be corrected.
    """
    changed = decide(brief, decisions)
    known = {name for name, _ in sources.sections()}
    issues = [
        Issue(
            code="unknown_section",
            path=f"decisions.{index}.{part}.{place}.section_ids",
            message="there is no such section",
        )
        for index, decision in enumerate(decisions)
        for part, items in (
            ("adds_needs", decision.adds_needs),
            *(
                (f"corrects.{name}", getattr(decision.corrects, name, None))
                for name in ("steps", "inputs", "outputs")
            ),
        )
        for place, item in enumerate(items or ())
        if not known.issuperset(item.section_ids)
    ]
    if len(changed.model_dump_json()) > MAX_BRIEF_CHARS:
        issues.append(
            Issue(
                code="invalid_structure",
                path="decisions",
                message="the brief would become too long",
            )
        )
    if issues:
        raise DesignIssues(issues)
    return changed


def valid_confirmation(
    stored: StoredBrief, latest: StoredBrief, sources: SourceSet
) -> ConfirmedBrief | None:
    """The confirmation, if it counts now.

    It counts while three things hold: no newer brief exists, the documents in
    use have the brief's fingerprint, and every quote and section it refers to
    is still found in them. So it stops counting when the documents change, and
    counts again, with its first date, when exactly the same ones are restored
    in the same order. A newer brief ends it for good.
    """
    if stored.confirmed_at is None or stored.id != latest.id:
        return None
    try:
        return confirm(
            stored.brief,
            stored.brief.sha256,
            sources=sources,
            at=stored.confirmed_at,
        )
    except DesignIssues:
        return None


# --- What a task used ------------------------------------------------------------


def usage_of(events: Iterable[TaskEvent]) -> Usage:
    """Calculated from the call records, so there is no total to add to twice.

    Each call counts once: as measured if its reply was recorded, otherwise at
    the estimate made before it was sent. That includes a call in progress and
    one lost with its worker. A call that was never sent does not count.
    """
    started, ended = {}, {}
    for event in events:
        if event.type == "call_started":
            started[event.call] = event.details
        elif event.type == "call_ended":
            ended[event.call] = event.details

    total = {name: 0 for name in Usage.model_fields} | {"cost_usd": Decimal(0)}
    for call, estimate in started.items():
        end = ended.get(call)
        if end and end["outcome"] == "not_sent":
            continue
        total["model_calls"] += 1
        if end:
            total["active_seconds"] += end["seconds"]
        else:
            total["assumed_seconds"] += estimate["assumed_seconds"]
        if end and end["outcome"] == "replied":
            total["input_tokens"] += end["input_tokens"]
            total["output_tokens"] += end["output_tokens"]
            if end["cost_usd"] is None:
                total["unpriced_calls"] += 1
            else:
                total["cost_usd"] += Decimal(end["cost_usd"])
        elif not end or end["may_be_billed"]:
            total["unmeasured_calls"] += 1
            total["unpriced_calls"] += 1
            total["assumed_tokens"] += estimate["assumed_tokens"]
    return Usage(**total)
