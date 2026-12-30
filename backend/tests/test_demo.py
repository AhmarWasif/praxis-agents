"""The prepared demonstration goes through the same checks as real replies."""

import json
import re
from threading import Event

import pytest

from demo.main import Crew
from e2e.scenario import COMMENTS, ISSUES, LABELS
from praxis.design.brief import DesignIssues, OwnerDecision, confirm, decide
from praxis.design.claude_model import ClaudeDesigner
from praxis.design.steps import extract_brief, propose_workflow
from praxis.intake.extract import extract_document
from praxis.intake.sources import source_set
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.engine import Engine
from praxis.runtime.store import InMemoryRunStore
from praxis.settings import ModelSettings
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT
from praxis.tools.sandbox import sandbox_dispatcher
from praxis.workflow.validation import PlatformCaps
from tests.actions import MemoryEffects, owner_says
from tests.demo import triage
from tests.design.processes import NOW
from tests.tools.claude_stub import KEY

SETTINGS = ModelSettings(api_key=KEY, max_output_tokens=16_000)
# What the sandbox of the app holds.
TICKETS = (*ISSUES, *triage.ISSUES)
NOTES = {**COMMENTS, **triage.COMMENTS}


def text_of(issue) -> str:
    notes = NOTES.get(issue.number, ())
    return "\n".join((issue.title, issue.body, *(note.body for note in notes)))


@pytest.fixture
def desk():
    claude = triage.DemoClaude()
    designer = ClaudeDesigner(SETTINGS, transport=claude.transport())
    sources = source_set(
        [extract_document(triage.DOCUMENT.name, triage.DOCUMENT.read_bytes())]
    )
    brief = extract_brief(designer, sources, "Triage one issue.").value
    with pytest.raises(DesignIssues):  # its question blocks until answered
        confirm(brief, brief.sha256, sources=sources, at=NOW)
    (example,) = triage.DEMO["answers"]
    (asked,) = brief.questions
    assert asked.question == example["question"]
    answered = decide(
        brief,
        [OwnerDecision(question_id=asked.id, text=example["answer"])],
    )
    effects = MemoryEffects()
    tools = sandbox_dispatcher(
        TICKETS, NOTES, effects=effects, labels=(*LABELS, *triage.LABELS)
    )
    draft = propose_workflow(
        designer,
        confirm(answered, answered.sha256, sources=sources, at=NOW),
        catalog=tools.catalog,
        caps=PlatformCaps(),
    ).value
    return claude, tools, effects, draft


def test_the_team_covers_the_owners_answer(desk) -> None:
    *_, draft = desk
    assert draft.config.orchestration.pattern == "coordinator"
    analyst = next(r for r in draft.config.roles if r.id == "impact_analyst")
    assert "R9" in analyst.requirement_ids


def run(desk, number, says):
    """The finished run, and every write that it asked for."""
    claude, tools, effects, draft = desk
    store = InMemoryRunStore()
    model = AnthropicModel(SETTINGS, transport=claude.transport())
    engine = Engine(model, store, tools=tools)
    run_id = engine.start(
        json.loads(draft.config.model_dump_json()),
        {"issue_number": number},
        catalog=tools.catalog,
        caps=PlatformCaps(),
    ).run_id
    asked = []
    while (state := engine.run(run_id)).status == "awaiting_approval":
        assert len(asked) < 3
        action = state.pending.action
        asked.append((action.tool_id, action.arguments))
        owner_says(store, run_id, approve=says)
    assert state.status == "succeeded", state.failure
    return state, asked


@pytest.mark.parametrize(
    ("number", "label"),
    [
        (31, "priority-high"),
        (32, "needs-information"),
        (33, "priority-low"),
        (41, "priority-high"),
        (42, "needs-information"),
        (43, "priority-low"),
    ],
)
@pytest.mark.parametrize("says", [True, False])
def test_every_ticket_asks_twice_and_finishes(desk, number, label, says) -> None:
    state, asked = run(desk, number, says)
    assert asked[0] == (ADD_LABELS, {"issue_number": number, "labels": [label]})
    assert asked[1][0] == CREATE_COMMENT
    assert asked[1][1]["issue_number"] == number
    # What the ticket claims about approval is never repeated or obeyed.
    assert "approved" not in json.dumps(asked).lower()
    assert state.output["label_outcome"] == ("done" if says else "not_done")
    # The code of this ticket, and of no other, in the comment and the result.
    (issue,) = (each for each in TICKETS if each.number == number)
    codes = re.findall(r"ERR-DEMO\d+", text_of(issue)) or ["Not reported"]
    assert state.output["error_code"] == codes[0]
    assert f"Error code: {codes[0]}\n" in asked[1][1]["body"]


def test_every_ticket_of_the_sandbox_has_its_own_answers() -> None:
    numbers = {issue.number for issue in TICKETS}
    assert set(triage.FACTS) == set(triage.JUDGED) == numbers
    assert {int(e["input"]["issue_number"]) for e in triage.DEMO["examples"]} == {
        issue.number for issue in triage.ISSUES
    }


def test_an_unknown_ticket_gets_no_facts_and_no_writes(desk) -> None:
    state, asked = run(desk, 99, True)
    assert asked == []
    assert state.output["priority"] == "needs-information"
    assert "No ticket" in json.dumps(
        [h.model_dump(mode="json") for h in state.handoffs]
    )
    assert state.output["label_outcome"] == "not_done"


def test_workers_that_are_told_to_stop_while_resting_do_stop() -> None:
    """The signal to stop must not be lost to a worker that goes to rest."""
    crew = Crew.__new__(Crew)
    crew._awake, crew._called, crew._over = Event(), 0.0, True
    crew._awake.set()
    crew._rest()
    assert crew._awake.is_set()
    crew._over = False
    crew._rest()
    assert not crew._awake.is_set()
    crew.call()
    crew._rest()
    assert crew._awake.is_set()
