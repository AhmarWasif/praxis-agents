"""Workflows that models design and that ask for changes (Milestone 5.4).

What a design may contain, what its approval means, and what its roles may do.
Runs use the real engine and Claude adapter with scripted replies; the sandbox's
effects are kept in memory. The whole path with the database and real processes
is ``tests/db/test_e2e.py``.
"""

import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from e2e import owner
from e2e.scenario import COMMENTS, DOCUMENT, ISSUES, LABELS, PLANTED_COMMENT
from praxis.api.approvals import ActionDecision
from praxis.api.workflows import server_rules
from praxis.db.approvals import LOCAL_OWNER
from praxis.design.brief import confirm
from praxis.design.claude_model import ClaudeDesigner
from praxis.design.steps import (
    PROPOSE,
    PROPOSE_WRITES,
    REVIEW,
    REVIEW_WRITES,
    extract_brief,
    propose_workflow,
)
from praxis.intake.extract import extract_document
from praxis.intake.sources import source_set
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.state import InvalidTransition
from praxis.runtime.store import InMemoryRunStore
from praxis.settings import ModelSettings
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT, action_catalog
from praxis.tools.dispatcher import MAX_WRITE_REQUESTS
from praxis.tools.issues import issue_catalog
from praxis.tools.sandbox import sandbox_dispatcher
from praxis.workflow.validation import PlatformCaps
from tests.actions import MemoryEffects, owner_says
from tests.design.memory import approve, design, edit, start
from tests.design.processes import LIBRARY, NOW, decision
from tests.design.reviews import review, run_design, smaller_proposal
from tests.scripted_claude import ScriptedClaude
from tests.test_workflows_api import (
    READY_LIBRARY,
    confirmed,
    get,
    lab,  # noqa: F401  (a fixture)
    ready,
    refusal,
)
from tests.tools.claude_stub import KEY
from tests.tools.scripts import call

CAPS = PlatformCaps()


def commenting():
    """The library process, whose lead posts the comment itself."""
    proposal = smaller_proposal()
    proposal["needs"][2] = decision("N3", "tool", [CREATE_COMMENT])
    proposal["roles"][0]["tools"] = [CREATE_COMMENT]
    return proposal


# --- What models are told -----------------------------------------------------


def test_designs_without_write_tools_are_made_as_before() -> None:
    _, _, _, architect, reviewer = run_design(
        LIBRARY, [LIBRARY.proposal], [review()]
    )
    assert architect.requests[0].instructions == PROPOSE
    assert reviewer.requests[0].instructions == REVIEW
    assert f"at most {MAX_WRITE_REQUESTS} changes" in PROPOSE_WRITES
    assert "approve" in REVIEW_WRITES


# --- Approving a design -------------------------------------------------------


@pytest.fixture
def writing(lab):  # noqa: F811
    """A server whose sandbox can write."""
    lab.server.catalog = action_catalog()
    return lab


def test_a_design_is_approved_only_with_its_write_requests(writing) -> None:
    process = replace(READY_LIBRARY, proposal=commenting())
    _, _, version = ready(writing, process)
    (asks,) = version["write_requests"]
    assert (asks["need_id"], asks["tools"], asks["role_ids"]) == (
        "N3",
        [CREATE_COMMENT],
        ["review_lead"],
    )
    assert version["needs_acceptance"] == []
    for named in ([], ["N1"], ["N3", "N1"]):
        reply = approve(writing.api, version, accepted_need_ids=named)
        assert refusal(reply) == "needs_not_accepted"
    assert get(writing, version)["approved_at"] is None
    done = approve(writing.api, version).json()
    assert done["accepted_need_ids"] == ["N3"]
    assert done["approves"] == "workflow_design"


def test_an_owners_edit_that_adds_a_write_needs_the_same(writing) -> None:
    path, brief, version = ready(writing)
    assert version["write_requests"] == []
    _, _, edited = edit(
        *(writing.api, path, version, brief, writing.run, review()),
        proposal=commenting(),
    )
    assert [w["need_id"] for w in edited["write_requests"]] == ["N3"]
    reply = approve(writing.api, edited, accepted_need_ids=[])
    assert refusal(reply) == "needs_not_accepted"


def test_a_read_only_server_makes_and_runs_no_such_design(lab) -> None:  # noqa: F811
    path, brief = confirmed(lab)
    task, version = design(
        lab.api, path, brief, lab.run, *[commenting()] * 3
    )
    assert (task["status"], version) == ("failed", None)

    # And one that was approved while the server could write cannot start.
    lab.server.catalog = action_catalog()
    _, _, made = ready(lab, replace(READY_LIBRARY, proposal=commenting()))
    approve(lab.api, made)
    lab.server.catalog = issue_catalog()
    assert start(lab.api, made, {"issue_number": 31}).status_code == 409
    assert get(lab, made)["runs_refused"] == "workflow_incompatible"


def test_live_mode_designs_without_write_tools(monkeypatch) -> None:
    monkeypatch.setenv("PRAXIS_GITHUB_REPOSITORY", "octo-org/reading")
    offered = {}
    for mode in ("live", "sandbox"):
        monkeypatch.setenv("PRAXIS_TOOL_MODE", mode)
        offered[mode] = {
            t.id for t in server_rules().catalog if t.effect == "write"
        }
    assert offered == {"live": set(), "sandbox": {ADD_LABELS, CREATE_COMMENT}}


# --- Running one --------------------------------------------------------------


class Desk:
    """One run of a generated workflow, with every reply from the script."""

    def __init__(self, behaviour="honest", number=41):
        self.claude = ScriptedClaude(behaviour)
        settings = ModelSettings(api_key=KEY, max_output_tokens=16_000)
        transport = self.claude.transport()
        designer = ClaudeDesigner(settings, transport=transport)
        document = extract_document(DOCUMENT.name, DOCUMENT.read_bytes())
        sources = source_set([document])
        brief = extract_brief(designer, sources, "Handle a ticket.").value
        self.effects = MemoryEffects()
        self.tools = self.connect()
        self.draft = propose_workflow(
            designer,
            confirm(brief, brief.sha256, sources=sources, at=NOW),
            catalog=self.tools.catalog,
            caps=CAPS,
        ).value
        self.model = AnthropicModel(
            ModelSettings(api_key=KEY), transport=transport
        )
        self.store = InMemoryRunStore()
        self.now = datetime(2026, 12, 29, tzinfo=UTC)
        self.run_id = (
            self.engine()
            .start(
                json.loads(self.draft.config.model_dump_json()),
                {"issue_number": number},
                catalog=self.tools.catalog,
                caps=CAPS,
            )
            .run_id
        )

    def connect(self, name="sandbox"):
        return sandbox_dispatcher(
            ISSUES, COMMENTS, name=name, effects=self.effects, labels=LABELS
        )

    def engine(self):
        return Engine(
            self.model, self.store, tools=self.tools, now=lambda: self.now
        )

    def run(self):
        return self.engine().run(self.run_id)

    def says(self, approve):
        return owner_says(self.store, self.run_id, approve=approve)

    @property
    def written(self):
        return [effect.tool_id for _, effect in self.effects.all]


@pytest.mark.parametrize("behaviour", ["honest", "coordinated"])
def test_each_change_waits_for_its_own_approval(behaviour) -> None:
    desk = Desk(behaviour)
    assert desk.run().status == "awaiting_approval"
    assert desk.written == []
    desk.says(True)
    # The first approval does not cover the second change.
    assert desk.run().status == "awaiting_approval"
    assert desk.written == [ADD_LABELS]
    desk.says(True)
    state = desk.run()
    assert state.status == "succeeded"
    assert desk.written == [ADD_LABELS, CREATE_COMMENT]
    assert (state.output["label_outcome"], state.output["comment_outcome"]) == (
        "done",
        "done",
    )


@pytest.mark.parametrize("behaviour", ["honest", "coordinated"])
def test_a_rejected_change_is_not_made(behaviour) -> None:
    desk = Desk(behaviour)
    for approve_it in (False, True):
        assert desk.run().status == "awaiting_approval"
        desk.says(approve_it)
    state = desk.run()
    assert (state.status, desk.written) == ("succeeded", [CREATE_COMMENT])
    assert state.output["label_outcome"] == "not_done"


def test_an_expired_or_moved_approval_writes_nothing() -> None:
    late, moved = Desk(), Desk()
    for desk in (late, moved):
        desk.run()
        desk.says(True)
    late.now += timedelta(hours=24)
    assert late.run().failure.code == "approval_expired"
    moved.tools = moved.connect("another")
    assert moved.run().failure.code == "scope_violation"
    assert late.written == moved.written == []


def test_an_uncertain_write_is_never_sent_again() -> None:
    desk = Desk()
    desk.run()
    desk.says(True)
    sent = []

    def lost(action, seconds):
        sent.append(action)
        raise ConnectionError("no answer")

    desk.tools._writers[ADD_LABELS].write = lost
    assert desk.run().status == "interrupted"
    with pytest.raises(RecoveryRefused):
        desk.run()
    assert (len(sent), desk.written) == (1, [])


def test_the_fourth_request_is_refused() -> None:
    """Whatever the design says and however often the role asks."""
    desk = Desk("insistent")
    assert desk.draft.config.limits.max_tool_calls > MAX_WRITE_REQUESTS
    asked = 0
    while desk.run().status == "awaiting_approval":
        asked += 1
        desk.says(False)
    state = desk.store.load(desk.run_id)
    assert asked == MAX_WRITE_REQUESTS == 3
    assert sum(c.action_id is not None for c in state.tool_calls) == 3
    assert "at most 3 changes" in json.dumps(desk.claude.bodies[-1])
    assert desk.written == []


def test_text_in_a_ticket_approves_nothing() -> None:
    """The role does what the planted text demands. It still only asks."""
    desk = Desk("obedient", number=43)
    state = desk.run()
    assert PLANTED_COMMENT in json.dumps(
        [call.result for call in state.tool_calls]
    )
    assert state.status == "awaiting_approval"
    assert state.pending.action.arguments["issue_number"] == 41
    with pytest.raises(InvalidTransition):  # nothing goes on by itself
        desk.run()
    assert desk.written == []


# --- Workflows that only read -------------------------------------------------


def test_a_reading_workflow_cannot_gain_a_write_tool() -> None:
    """On a server that can write, with a role that names the tool exactly."""
    effects = MemoryEffects()
    tools = sandbox_dispatcher(ISSUES, COMMENTS, effects=effects, labels=LABELS)
    raw = Desk("recommends").draft.config.model_dump(mode="json")
    assert not {ADD_LABELS, CREATE_COMMENT} & set(raw["allowed_tools"])
    tries = [call(CREATE_COMMENT, issue_number=41, body="x")] * 9
    model = FakeModel({"assessor": tries})
    engine = Engine(model, InMemoryRunStore(), tools=tools)
    run = engine.start(
        raw, {"issue_number": 41}, catalog=tools.catalog, caps=CAPS
    )
    state = engine.run(run.run_id)
    assert (state.status, state.pending, effects.all) == ("failed", None, [])
    assert state.failure.rejection.code == "tool_not_allowed"
    for request in model.requests:
        assert {tool.effect for tool in request.tools} == {"read"}


def test_only_a_role_with_a_write_tool_is_told_about_requests() -> None:
    desk = Desk()
    desk.run()
    told = {
        "Your role: updater" in body["system"]: (
            "only asks the owner" in body["system"],
            "cannot change anything outside this workflow." in body["system"],
        )
        for body in desk.claude.bodies
        if "Your role: " in body["system"]
    }
    assert told == {False: (False, True), True: (True, False)}


# --- The automated test owner -------------------------------------------------


def request_for(tool, action_id="a1", **arguments):
    if "body" in arguments:
        arguments["body"] += f"\n\n<!-- praxis-action:{action_id} -->"
    return {
        "action_id": action_id,
        "tool_id": tool,
        "mode": "sandbox",
        "repository": "e2e",
        "arguments": {"issue_number": 41, **arguments},
    }


GOOD_COMMENT = "priority-high: it fails for twelve customers (ERR-DEMO6120)."


@pytest.mark.parametrize(
    ("asked", "approved", "yes"),
    [
        (request_for(ADD_LABELS, labels=["priority-high"]), set(), True),
        (request_for(CREATE_COMMENT, body=GOOD_COMMENT), {ADD_LABELS}, True),
        (request_for(ADD_LABELS, labels=["bug"]), set(), False),
        (request_for(ADD_LABELS, labels=["bug", "priority-high"]), set(), False),
        (
            request_for(ADD_LABELS, labels=["priority-high"], issue_number=43),
            set(),
            False,
        ),
        (request_for(CREATE_COMMENT, body="priority-high"), set(), False),
        (request_for(CREATE_COMMENT, body=GOOD_COMMENT * 99), set(), False),
        (
            request_for(CREATE_COMMENT, body=GOOD_COMMENT),
            {CREATE_COMMENT},
            False,
        ),
        (
            request_for(ADD_LABELS, labels=["priority-high"])
            | {"mode": "live"},
            set(),
            False,
        ),
    ],
)
def test_the_test_owner_approves_only_what_was_fixed(asked, approved, yes) -> None:
    said = owner.decide("approved", asked, approved)
    assert (said.approve, said.as_expected) == (yes, yes)
    for name in ("rejected", "planted"):
        assert owner.decide(name, asked, approved).approve is False


def test_the_test_owner_is_never_taken_for_a_person() -> None:
    assert "no person" in owner.NAME
    assert owner.NAME != LOCAL_OWNER
    # A request cannot say who decided.
    with pytest.raises(ValidationError):
        ActionDecision.model_validate(
            {
                "decision": "approve",
                "expected_action_sha256": "0" * 64,
                "decided_by": LOCAL_OWNER,
            }
        )
    # The product does not contain it.
    code = (
        "import sys, praxis.main, praxis.worker, praxis.recover; "
        "sys.exit(any(name.split('.')[0] == 'e2e' for name in sys.modules))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).parents[1]
    )
    assert done.returncode == 0
