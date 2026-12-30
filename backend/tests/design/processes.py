"""Two unrelated, made-up processes, scripted from document to finished run.

No AI: every model reply is written here. They show that the same code turns
different documents into different workflows, not how good a model's design is.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from praxis.design.brief import OwnerDecision, confirm, decide
from praxis.design.fake_model import FakeDesigner
from praxis.design.steps import extract_brief, propose_workflow
from praxis.design.trace import trace_requirement
from praxis.intake.extract import extract_document
from praxis.intake.sources import source_set
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.store import InMemoryRunStore
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.issues import CommentData, IssueData, issue_catalog
from praxis.tools.sandbox import sandbox_dispatcher
from praxis.workflow.validation import PlatformCaps
from tests.runtime.scripts import delegate, findings_from, finish, handoff

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def field(name, type_="string", *allowed, required=True):
    return {
        "name": name,
        "type": type_,
        "description": f"The {name.replace('_', ' ')}.",
        "allowed_values": list(allowed),
        "required": required,
    }


def role(name, position, *requirements, tools=(), fields=(), **changes):
    return {
        "id": name,
        "position": position,
        "must_report": position == "specialist",
        "goal": f"Do the work of the {name.replace('_', ' ')}.",
        "responsibilities": ["Do this part of the process"],
        "instructions": f"Apply {' and '.join(requirements) or 'judgement'}.",
        "requirement_ids": list(requirements),
        "tools": list(tools),
        "handoff_fields": list(fields),
        **changes,
    }


def need(name, effect, description, section):
    return {
        "id": name,
        "description": description,
        "effect": effect,
        "section_ids": [section],
    }


def decision(name, kind, tools=(), input_fields=()):
    return {
        "need_id": name,
        "decision": kind,
        "reason": "See the brief.",
        "tools": list(tools),
        "input_fields": list(input_fields),
    }


def rule(name, statement, applicability, quote, section):
    return {
        "id": name,
        "statement": statement,
        "applicability": applicability,
        "quotes": [{"quote": quote, "section_id": section}],
    }


def cite(action, *requirements):
    evidence = [
        {"kind": "requirement", "ref": name, "note": "Applied."}
        for name in requirements
    ]
    return {**action, "evidence": evidence}


@dataclass(frozen=True)
class Process:
    file_name: str
    document: str
    objective: str
    draft: dict[str, Any]
    decisions: tuple[OwnerDecision, ...]
    proposal: dict[str, Any]
    task_input: dict[str, Any]
    replies: Callable[[], dict[str, list[Any]]]
    tools: Callable[[], ToolDispatcher | None]


# --- 1. Conference travel: fixed order, no tools, a contradiction -------------

TRAVEL_SOP = """\
# Conference travel

## Budget
Requests up to $1,500 are decided by the team lead. Requests above $1,500 need
a written justification and a decision by the department head.

## Deadlines
Requests must arrive at least 30 days before departure.
The travel desk accepts requests until 14 days before departure.

## After the decision
The travel desk books flights and hotel for accepted requests.
"""

TRAVEL_DRAFT = {
    "summary": "Employees ask to attend a conference and someone decides.",
    "steps": [
        {
            "kind": "decision",
            "description": "Find who decides, by cost.",
            "section_ids": ["D1-S002"],
        },
        {
            "kind": "task",
            "description": "Check the deadline.",
            "section_ids": ["D1-S003"],
        },
    ],
    "inputs": [
        {
            "name": "request",
            "description": "Cost, destination and days until departure.",
            "section_ids": ["D1-S002"],
        }
    ],
    "outputs": [
        {
            "name": "routing",
            "description": "Who must decide.",
            "section_ids": ["D1-S002"],
        }
    ],
    "requirements": [
        rule(
            "R1",
            "The team lead decides requests up to $1,500.",
            "Requests costing up to $1,500.",
            "Requests up to $1,500 are decided by the team lead.",
            "D1-S002",
        ),
        rule(
            "R2",
            "Above $1,500, a written justification and a decision by the "
            "department head are needed.",
            "Requests costing more than $1,500.",
            # Written on one line; the document breaks it over two.
            "Requests above $1,500 need a written justification and a "
            "decision by the department head.",
            "D1-S002",
        ),
        rule(
            "R3",
            "Requests must arrive at least 30 days before departure.",
            "Every request.",
            "Requests must arrive at least 30 days before departure.",
            "D1-S003",
        ),
        rule(
            "R4",
            "Requests are accepted until 14 days before departure.",
            "Every request.",
            "accepts requests until 14 days before departure.",
            "D1-S003",
        ),
    ],
    "needs": [
        need("N1", "read", "The details of the request.", "D1-S002"),
        need("N2", "write", "Book flights and hotel.", "D1-S004"),
    ],
    "contradictions": [
        {
            "description": "Is the deadline 30 or 14 days before departure?",
            "requirement_ids": ["R3", "R4"],
        }
    ],
    "questions": [
        {
            "question": "What happens if the justification is missing?",
            "why": "The document does not say.",
            "requirement_ids": ["R2"],
            "blocking": True,
        }
    ],
    "assumptions": [],
}

TRAVEL_DECISIONS = (
    OwnerDecision(
        question_id="Q1",
        text="Trips abroad need more time than trips at home.",
        applies_when=[
            {"requirement_id": "R3", "applicability": "Trips to another country."},
            {"requirement_id": "R4", "applicability": "Trips within the country."},
        ],
    ),
    OwnerDecision(
        question_id="Q2",
        text="Send the request back and ask for the justification.",
    ),
)

TRAVEL_INPUTS = [
    field("cost_usd", "number"),
    field("abroad", "boolean"),
    field("days_until_departure", "integer"),
    field("has_justification", "boolean"),
]

TRAVEL_PROPOSAL = {
    "name": "Conference travel routing",
    "rationale": "The checks always happen in the same order.",
    "pattern": "sequential",
    "input_fields": TRAVEL_INPUTS,
    "output_fields": [
        field("decided_by", "enum", "team_lead", "department_head", "nobody_yet"),
        field("explanation"),
    ],
    "roles": [
        role(
            "deadline_checker",
            "step",
            *("R3", "R4"),
            fields=[field("in_time", "boolean")],
        ),
        role("request_router", "step", "R1", "R2", "R5"),
    ],
    "needs": [
        decision(
            "N1", "task_input", input_fields=[f["name"] for f in TRAVEL_INPUTS]
        ),
        decision("N2", "recommend_only"),
    ],
}


def _travel_replies():
    def check_deadline(request):
        given = request.task_input
        name = "R3" if given["abroad"] else "R4"
        days = {"R3": 30, "R4": 14}[name]
        return cite(
            handoff({"in_time": given["days_until_departure"] >= days}), name
        )

    def route(request):
        given = request.task_input
        assert findings_from(request, "deadline_checker")["in_time"]
        if given["cost_usd"] <= 1_500:
            return cite(finish(_routed("team_lead")), "R1")
        if not given["has_justification"]:
            return cite(finish(_routed("nobody_yet")), "R2", "R5")
        return cite(finish(_routed("department_head")), "R2")

    return {"deadline_checker": [check_deadline], "request_router": [route]}


def _routed(who):
    return {"decided_by": who, "explanation": "By cost and justification."}


TRAVEL = Process(
    file_name="travel.md",
    document=TRAVEL_SOP,
    objective="Decide who must rule on a conference travel request.",
    draft=TRAVEL_DRAFT,
    decisions=TRAVEL_DECISIONS,
    proposal=TRAVEL_PROPOSAL,
    task_input={
        "cost_usd": 2_100.0,
        "abroad": True,
        "days_until_departure": 45,
        "has_justification": False,
    },
    replies=_travel_replies,
    tools=lambda: None,
)

# --- 2. Library requests: a coordinator, two tools, an unavailable system -----

LIBRARY_SOP = """\
# Third-party library requests

Engineers ask for a library by opening an issue.

## Licence
Libraries under the MIT, BSD or Apache licence may be used. Any other licence
must be decided by the legal team.

## Maintenance
A library without a release in the last 24 months must not be used. The date of
the last release is given in the issue's comments.

## Outcome
The reviewer writes the outcome as a comment on the issue. For a library in a
billing system, a support contract is ordered in ProcureHub.
"""

LIBRARY_DRAFT = {
    "summary": "A requested library is checked and the outcome is recorded.",
    "steps": [
        {
            "kind": "task",
            "description": "Check licence and maintenance.",
            "section_ids": ["D1-S002", "D1-S003"],
        }
    ],
    "inputs": [
        {
            "name": "issue",
            "description": "The issue that asks for the library.",
            "section_ids": ["D1-S001"],
        }
    ],
    "outputs": [
        {
            "name": "outcome",
            "description": "Whether the library may be used.",
            "section_ids": ["D1-S004"],
        }
    ],
    "requirements": [
        rule(
            "R1",
            "MIT, BSD and Apache licences are allowed; legal decides others.",
            "Every requested library.",
            "Any other licence must be decided by the legal team.",
            "D1-S002",
        ),
        rule(
            "R2",
            "No library without a release in the last 24 months.",
            "Every requested library.",
            "A library without a release in the last 24 months must not be used.",
            "D1-S003",
        ),
    ],
    "needs": [
        need("N1", "read", "The issue with the request.", "D1-S001"),
        need("N2", "read", "The comments on the issue.", "D1-S003"),
        need("N3", "write", "Comment the outcome on the issue.", "D1-S004"),
        need("N4", "write", "Order a contract in ProcureHub.", "D1-S004"),
    ],
    "contradictions": [],
    "questions": [
        {
            "question": "Who recognises that a library is for billing?",
            "why": "The document does not say.",
            "requirement_ids": [],
            "blocking": False,
        }
    ],
    "assumptions": [],
}

GET_ISSUE, COMMENTS = "github.get_issue", "github.list_issue_comments"

LIBRARY_PROPOSAL = {
    "name": "Library review",
    "rationale": "The lead can stop as soon as a check fails.",
    "pattern": "coordinator",
    "input_fields": [field("issue_number", "integer")],
    "output_fields": [
        field("outcome", "enum", "allowed", "ask_legal", "refused"),
        field("proposed_comment"),
    ],
    "roles": [
        role("review_lead", "coordinator", "R1", "R2"),
        role(
            "licence_reviewer",
            "specialist",
            "R1",
            tools=[GET_ISSUE],
            fields=[field("licence")],
        ),
        role(
            "maintenance_reviewer",
            "specialist",
            "R2",
            tools=[COMMENTS],
            fields=[field("months_since_release", "integer")],
        ),
    ],
    "needs": [
        decision("N1", "tool", [GET_ISSUE]),
        decision("N2", "tool", [COMMENTS]),
        decision("N3", "recommend_only"),
        decision("N4", "unsupported"),
    ],
}


def _library_replies():
    def call(tool):
        return lambda request: {
            "action": "call_tool",
            "tool_id": tool,
            "arguments": {"issue_number": request.task_input["issue_number"]},
        }

    def seen(request, pattern):
        results = [t.tool_call.result for t in request.step_turns if t.tool_call]
        return re.search(pattern, json.dumps(results)).group(1)

    def licence(request):
        return cite(
            handoff({"licence": seen(request, r"Licence: ([\w.-]+)")}), "R1"
        )

    def maintenance(request):
        months = int(seen(request, r"released (\d+) months ago"))
        return cite(handoff({"months_since_release": months}), "R2")

    def conclude(request):
        name = findings_from(request, "licence_reviewer")["licence"]
        months = findings_from(request, "maintenance_reviewer")[
            "months_since_release"
        ]
        outcome = "allowed" if name in ("MIT", "BSD", "Apache") else "ask_legal"
        if months > 24:
            outcome = "refused"
        comment = f"{name}, last release {months} months ago: {outcome}."
        return cite(
            finish({"outcome": outcome, "proposed_comment": comment}), "R1", "R2"
        )

    return {
        "review_lead": [
            delegate("licence_reviewer"),
            delegate("maintenance_reviewer"),
            conclude,
        ],
        "licence_reviewer": [call(GET_ISSUE), licence],
        "maintenance_reviewer": [call(COMMENTS), maintenance],
    }


def _library_tools():
    dates = {
        "created_at": "2026-12-01T10:00:00Z",
        "updated_at": "2026-12-01T10:00:00Z",
    }
    issue = IssueData(
        number=31,
        title="Please allow fastgrid",
        body="We need a grid component. Licence: AGPL-3.0",
        state="open",
        comments=1,
        **dates,
    )
    comment = CommentData(
        id=1, body="It was released 5 months ago.", created_at=dates["created_at"]
    )
    return sandbox_dispatcher([issue], {31: [comment]})


LIBRARY = Process(
    file_name="libraries.md",
    document=LIBRARY_SOP,
    objective="Decide whether a requested library may be used.",
    draft=LIBRARY_DRAFT,
    decisions=(),
    proposal=LIBRARY_PROPOSAL,
    task_input={"issue_number": 31},
    replies=_library_replies,
    tools=_library_tools,
)

PROCESSES = {"travel": TRAVEL, "library": LIBRARY}


# --- Running one from beginning to end. The same few lines for every process. ---


@dataclass(frozen=True)
class Outcome:
    sources: Any
    first_brief: Any  # as extracted, before the owner decided anything
    confirmed: Any
    draft: Any
    state: Any

    def trace(self, requirement_id):
        return trace_requirement(
            requirement_id,
            sources=self.sources,
            confirmed=self.confirmed,
            draft=self.draft,
            state=self.state,
        )


def sources_of(process: Process):
    data = process.document.encode()
    return source_set([extract_document(process.file_name, data)])


def brief_of(process: Process, sources):
    model = FakeDesigner(process.draft)
    return extract_brief(model, sources, process.objective).value


def confirmed_of(process: Process, sources):
    brief = brief_of(process, sources)
    if process.decisions:
        brief = decide(brief, process.decisions)
    return confirm(brief, brief.sha256, sources=sources, at=NOW)


def run_process(process: Process) -> Outcome:
    sources = sources_of(process)
    confirmed = confirmed_of(process, sources)
    tools = process.tools()
    catalog = tools.catalog if tools else issue_catalog()
    draft = propose_workflow(
        FakeDesigner(process.proposal),
        confirmed,
        catalog=catalog,
        caps=PlatformCaps(),
    ).value
    engine = Engine(FakeModel(process.replies()), InMemoryRunStore(), tools=tools)
    # The config passes through JSON, as it will when it is stored.
    run = engine.start(
        json.loads(draft.config.model_dump_json()),
        process.task_input,
        catalog=catalog,
        caps=PlatformCaps(),
    )
    return Outcome(
        sources, brief_of(process, sources), confirmed, draft, engine.run(run.run_id)
    )
