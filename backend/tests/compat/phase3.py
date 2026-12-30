"""What Phase 3 code produced, so that later code can be compared with it.

``phase3.json`` was recorded at commit 1961acd, before the workflow contract
gained requirements. It is evidence, not a snapshot to refresh: if a test that
uses it fails, saved runs or interrupted conversations may have been broken.

Everything here is scripted. No model is called and nothing is sent.
"""

import json
from pathlib import Path
from typing import Any

from praxis.db.store import _checkpoint, config_sha256
from praxis.runtime.engine import Engine
from praxis.runtime.store import InMemoryRunStore
from praxis.workflow.validation import PlatformCaps
from tests.conftest import FIXTURES, fictional_catalog
from tests.runtime.scripts import (
    REFUND_INPUT,
    VENDOR_INPUT,
    delegate,
    finish,
    handoff,
)
from tests.tools.claude_stub import (
    ClaudeStub,
    decide,
    message,
    tool_use,
    use_tool,
)
from tests.tools.scripts import ERROR_CODE, INCIDENT_CODE, TRIAGE_INPUT, sandbox

BASELINE = Path(__file__).with_name("phase3.json")
RUN_ID = "RUN-ID"


def _cited(findings: dict[str, Any], *references: tuple[str, str]) -> Any:
    evidence = [{"kind": k, "ref": r, "note": "Read."} for k, r in references]
    return decide(handoff(findings, evidence=evidence))


def _comments(call_id: str = "toolu_2") -> Any:
    return use_tool(tool_use("github-list_issue_comments", call_id))


def _triage() -> list[Any]:
    facts = {
        "error_code": ERROR_CODE,
        "incident_code": INCIDENT_CODE,
        "problem": "Export fails.",
        "missing_details": [],
    }
    return [
        use_tool(),
        use_tool(tool_use("github-get_issue", "toolu_9", issue_number="x")),
        _comments(),
        _cited(facts, ("tool_result", "t9")),  # invented, so refused
        _cited(facts, ("tool_result", "t1"), ("task_input", "issue_number")),
        message([{"type": "text", "text": "cut"}], "max_tokens"),
        decide(
            finish(
                {
                    "error_code": ERROR_CODE,
                    "incident_code": INCIDENT_CODE,
                    "priority": "high",
                    "reason": "Exports are blocked.",
                }
            )
        ),
    ]


def _coordinated() -> list[Any]:
    result = {
        "error_code": ERROR_CODE,
        "incident_code": INCIDENT_CODE,
        "severity": "high",
        "decision": "fix_now",
        "reason": "Blocked.",
    }
    return [
        decide(delegate("issue_investigator")),
        use_tool(),
        _cited(
            {"error_code": ERROR_CODE, "problem": "x"}, ("tool_result", "t1")
        ),
        decide(finish(result)),  # too early, so refused
        decide(delegate("impact_assessor")),
        _comments(),
        _cited(
            {
                "assessed_error_code": ERROR_CODE,
                "incident_code": INCIDENT_CODE,
                "severity": "high",
                "impact": "Exports.",
            },
            ("tool_result", "t2"),
        ),
        decide(finish(result)),
    ]


def _vendor() -> list[Any]:
    findings = {"documents_complete": True, "missing_documents": []}
    return [
        _cited(findings, ("document", "sop-1")),  # refused
        _cited(findings, ("task_input", "vendor_id")),
        decide(handoff({"risk_level": "low"})),
        decide(finish({"decision": "approve", "reason": "Fine."})),
    ]


def _refund() -> list[Any]:
    return [
        decide(delegate("evidence_investigator")),
        # An optional field sent as null, as the schema asks.
        decide(handoff({"days_since_purchase": None, "missing_details": []})),
        decide(delegate("policy_analyst")),
        decide(handoff({"within_policy": True, "needs_manager": False})),
        decide(
            finish(
                {
                    "outcome": "eligible",
                    "explanation": "x",
                    "label_applied": None,
                }
            )
        ),
    ]


# workflow -> (task input, scripted replies, whether tools are connected)
RUNS = {
    "issue_triage": (TRIAGE_INPUT, _triage, True),
    "issue_triage_coordinated": (TRIAGE_INPUT, _coordinated, True),
    "vendor_onboarding": (VENDOR_INPUT, _vendor, False),
    "refund_review": (REFUND_INPUT, _refund, False),
}


class _RecordingStore(InMemoryRunStore):
    def __init__(self) -> None:
        super().__init__()
        self.checkpoints: list[str] = []

    def save(self, state, events) -> None:
        super().save(state, events)
        text = _checkpoint(state).replace(state.run_id, RUN_ID)
        self.checkpoints.append(text)


def raw_config(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def record(name: str) -> dict[str, Any]:
    """Run one workflow and return everything that is stored or sent."""
    task_input, replies, connected = RUNS[name]
    tools = sandbox() if connected else None
    stub, store = ClaudeStub(*replies()), _RecordingStore()
    engine = Engine(
        stub.connect(), store, tools=tools, clock=lambda: 0.0, sleep=lambda _: None
    )
    run_id = engine.start(
        raw_config(name),
        task_input,
        catalog=tools.catalog if tools else fictional_catalog(),
        caps=PlatformCaps(),
    ).run_id
    state = engine.run(run_id)
    assert state.status == "succeeded", state.failure
    return {
        "config": state.config.model_dump_json(),
        "config_sha256": config_sha256(state.config),
        "model_pin": state.model_pin.model_dump_json(),
        "tool_scope": state.tool_scope and state.tool_scope.model_dump(),
        # The exact bytes of every request, in order.
        "requests": [request.content.decode() for request in stub.requests],
        # Each save, as the text that PostgreSQL would be given.
        "checkpoints": store.checkpoints,
        "events": [
            event.model_dump(mode="json", exclude={"at"})
            for event in store.events(run_id)
        ],
    }


if __name__ == "__main__":
    if BASELINE.exists():
        raise SystemExit("already recorded; it must not be replaced")
    BASELINE.write_text(
        json.dumps({name: record(name) for name in RUNS}, indent=1) + "\n"
    )
