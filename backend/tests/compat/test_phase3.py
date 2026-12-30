"""Workflows without requirements behave exactly as in Phase 3."""

import json

import pytest

from praxis.db.store import _checkpoint, _rebuild, config_sha256
from praxis.runtime import recovery
from praxis.runtime.engine import Engine
from praxis.runtime.rules import limit_blocking_call, role_definition
from praxis.runtime.store import InMemoryRunStore
from praxis.workflow.config import WorkflowConfig
from tests.compat.phase3 import BASELINE, RUNS, raw_config, record
from tests.tools.claude_stub import ClaudeStub, message
from tests.tools.scripts import sandbox

SAVED = json.loads(BASELINE.read_text())

# Written out, so that replacing the recorded file cannot hide a change.
HASHES = {
    "issue_triage": "fbc940dfc1258a83177818ee4f978b29"
    "d10c6b3164d030379bf69240a83bc198",
    "issue_triage_coordinated": "59122f65be7d0cba4edc7ddc661eabdc"
    "439b592a8c39bd8f29d14c5c1954f53a",
    "vendor_onboarding": "1a3df27626d16cda1c243445d802de44"
    "fb667e0ce99910d19ebaf2753f4f8473",
    "refund_review": "f56c3d4e0e4e0f04322cf373324493f1"
    "a3506301a9b8b4a844e45cb2a05356fa",
}
workflows = pytest.mark.parametrize("name", RUNS)


def rebuilt(saved, checkpoint):
    scope = saved["tool_scope"] or {}
    return _rebuild(
        checkpoint,
        saved["config"],
        saved["model_pin"],
        scope.get("mode"),
        scope.get("resource"),
    )


@workflows
def test_snapshot_hash_is_unchanged(name) -> None:
    config = WorkflowConfig.model_validate(raw_config(name))
    assert config_sha256(config) == HASHES[name]


@workflows
def test_a_run_stores_and_sends_exactly_the_same(name) -> None:
    """Config text, hash, checkpoints, events and every request, by the byte.

    The requests include the schemas for the model's replies.
    """
    now, before = json.loads(json.dumps(record(name))), SAVED[name]
    assert now.keys() == before.keys()
    for part in before:
        assert now[part] == before[part], part


@workflows
def test_saved_state_is_read_and_written_back_unchanged(name) -> None:
    saved = SAVED[name]
    config = WorkflowConfig.model_validate_json(saved["config"])
    assert config.model_dump_json() == saved["config"]
    for checkpoint in saved["checkpoints"]:
        assert _checkpoint(rebuilt(saved, checkpoint)) == checkpoint


@workflows
def test_an_interrupted_phase_3_run_continues_its_conversation(name) -> None:
    """The API refuses a conversation whose earlier part has changed."""
    saved, compared = SAVED[name], 0
    for checkpoint in saved["checkpoints"]:
        state = rebuilt(saved, checkpoint)
        if state.status != "running":
            continue
        if state.open_model_call:
            number = state.usage.model_calls  # lost, so it is sent again
        elif state.calls_this_step == 0:
            number = state.usage.model_calls + 1  # not sent yet
        else:
            continue
        interrupted, event = recovery.interrupt(state)
        role = role_definition(state.config, state.current_role)
        if state.calls_this_step >= role.max_model_calls_per_step or (
            limit_blocking_call(interrupted.usage, state.config.limits)
        ):
            continue  # Phase 3 rules allow no further call here
        store = InMemoryRunStore()
        store.save(interrupted, [event])
        stub = ClaudeStub(message([], "refusal"))  # end the run at once
        Engine(
            stub.connect(),
            store,
            tools=sandbox() if saved["tool_scope"] else None,
        ).run(state.run_id)

        lost = json.loads(saved["requests"][number - 1])
        (repeated,) = stub.bodies
        # Smaller if the lost call has used up the budget.
        assert repeated.pop("max_tokens") <= lost.pop("max_tokens")
        assert json.dumps(repeated) == json.dumps(lost)
        compared += 1
    assert compared >= 3
