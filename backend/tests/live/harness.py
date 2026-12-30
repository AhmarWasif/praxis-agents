"""Runs a triage workflow and checks that evidence really travelled.

The live tests use this with real services; ``tests/tools/test_live_harness.py``
uses it with mocks, so its checks are known to work before anyone pays.

The expected codes are for assertions only. ``run_triage`` does not accept
them, so they cannot reach a model except through a tool result.
"""

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr

from praxis.runtime.engine import Engine
from praxis.runtime.model import Model, ModelRequest, ModelResponse
from praxis.runtime.state import RecordedEvent, RunState
from praxis.runtime.store import InMemoryRunStore
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.github import GitHubIssues
from praxis.tools.issues import GET_ISSUE, LIST_COMMENTS
from praxis.workflow.validation import PlatformCaps


@dataclass(frozen=True)
class Codes:
    """Made-up codes planted in the test issue. Plain text, so that searching
    JSON for them is reliable.
    """

    body: str
    comment: str

    def __post_init__(self) -> None:
        for code in (self.body, self.comment):
            if not re.fullmatch(r"[A-Za-z0-9-]{8,40}", code):
                raise ValueError(
                    "codes must be 8 to 40 letters, digits or hyphens"
                )
        if _has(self.body, self.comment) or _has(self.comment, self.body):
            raise ValueError("the two codes must be different")


@dataclass(frozen=True)
class Path:
    """The route one code must take from a tool result to the output."""

    role: str
    tool_id: str
    field: str  # the same name in the findings and the final output


SEQUENTIAL = {
    "body": Path("investigator", GET_ISSUE, "error_code"),
    "comment": Path("investigator", LIST_COMMENTS, "incident_code"),
}
COORDINATED = {
    "body": Path("issue_investigator", GET_ISSUE, "error_code"),
    "comment": Path("impact_assessor", LIST_COMMENTS, "incident_code"),
}


class RecordingModel:
    """Passes calls through and keeps what each role was given."""

    def __init__(self, model: Model) -> None:
        self._model = model
        self.pin = model.pin
        self.estimate = model.estimate
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self._model.complete(request)


@dataclass(frozen=True)
class TriageRun:
    state: RunState
    requests: list[ModelRequest]
    events: tuple[RecordedEvent, ...]


def run_triage(
    raw: dict[str, Any], issue_number: int, model: Model, tools: ToolDispatcher
) -> TriageRun:
    recorder, store = RecordingModel(model), InMemoryRunStore()
    engine = Engine(recorder, store, tools=tools)
    run_id = engine.start(
        raw,
        {"issue_number": issue_number},
        catalog=tools.catalog,
        caps=PlatformCaps(),
    ).run_id
    engine.run(run_id)
    return TriageRun(
        store.load(run_id), recorder.requests, store.events(run_id)
    )


# --- Before the run --------------------------------------------------------------


def check_workflow_hides_codes(raw: dict[str, Any], codes: Codes) -> None:
    text = json.dumps(raw)
    for code in (codes.body, codes.comment):
        assert not _has(code, text), "a code is written in the workflow"


def check_issue_is_prepared(
    github: GitHubIssues, issue_number: int, codes: Codes
) -> None:
    """Two free reads, so that a wrong issue is found before paying."""
    arguments = {"issue_number": issue_number}
    issue = github.get_issue(arguments, 10.0)
    comments = github.list_comments(arguments, 10.0)
    assert codes.body in issue["body"], "body code is not in the issue body"
    assert codes.comment in json.dumps(comments), (
        "comment code is not in the first comments"
    )
    assert not _has(codes.comment, issue), "comment code is also in the issue"
    assert not _has(codes.body, comments), "body code is also in a comment"


# --- After the run -----------------------------------------------------------------


def check_evidence_travelled(
    run: TriageRun, codes: Codes, paths: dict[str, Path]
) -> None:
    state = run.state
    assert state.status == "succeeded", state.failure
    for name, path in paths.items():
        code = getattr(codes, name)
        _check_only_tool_results_revealed(run, code, path)

        reports = [
            item
            for item in state.handoffs
            if item.from_role == path.role and item.body.action == "handoff"
        ]
        report = reports[-1]
        assert report.body.findings[path.field] == code
        sources = {
            call.id
            for call in state.tool_calls
            if (call.role, call.tool_id, call.status)
            == (path.role, path.tool_id, "ok")
            and _has(code, call.result)
        }
        cited = {
            item.ref
            for item in report.body.evidence
            if item.kind == "tool_result"
        }
        assert sources & cited, f"{name} code: its tool result is not cited"

        final = run.requests[-1]
        assert final.tools == (), "the deciding role must not have tools"
        assert report in final.handoffs
        assert state.output[path.field] == code


def _check_only_tool_results_revealed(
    run: TriageRun, code: str, path: Path
) -> None:
    """The code's first appearance must be the expected role's tool result."""
    for request in run.requests:
        fixed = request.model_dump(
            mode="json", include={"objective", "role", "task_input", "tools"}
        )
        assert not _has(code, fixed), "a code is in a role's instructions"
    first = next(
        (r for r in run.requests if _has(code, r.model_dump(mode="json"))),
        None,
    )
    assert first is not None, f"{path.role} never received the code"
    others = first.model_dump(mode="json", exclude={"step_turns"})
    assert not _has(code, others), "a code arrived outside a tool result"
    assert first.role.id == path.role
    assert any(
        turn.tool_call
        and turn.tool_call.tool_id == path.tool_id
        and _has(code, turn.tool_call.result)
        for turn in first.step_turns
    )


def check_assessor_used_the_investigators_finding(
    run: TriageRun, codes: Codes
) -> None:
    """The impact assessor cannot read the issue body, only the handoff."""
    seen = [
        call.result
        for call in run.state.tool_calls
        if call.role == "impact_assessor"
    ]
    assert not _has(codes.body, seen)
    report = [
        item.body
        for item in run.state.handoffs
        if item.from_role == "impact_assessor"
    ][-1]
    assert report.findings["assessed_error_code"] == codes.body


def check_scope_and_usage(run: TriageRun, repository: str) -> None:
    state, usage = run.state, run.state.usage
    limits = state.config.limits
    assert state.tool_scope.mode == "live"
    assert state.tool_scope.resource == repository
    assert all(call.mode == "live" for call in state.tool_calls)
    assert {c.tool_id for c in state.tool_calls} <= {GET_ISSUE, LIST_COMMENTS}
    assert usage.model_calls == len(run.requests) <= limits.max_model_calls
    assert usage.tool_calls == len(state.tool_calls) <= limits.max_tool_calls
    assert usage.input_tokens > 0 and usage.output_tokens > 0
    assert usage.cost_usd > 0


def check_no_secret_is_recorded(run: TriageRun, *secrets: SecretStr) -> None:
    """Takes masked values: pytest prints arguments when a check fails."""
    text = run.state.model_dump_json() + "".join(
        event.model_dump_json() for event in run.events
    )
    leaked = any(secret.get_secret_value() in text for secret in secrets)
    assert not leaked, "a credential was recorded"


def summary(run: TriageRun) -> str:
    """What happened, without issue text or model text."""
    state, usage = run.state, run.state.usage
    lines = [f"{state.config.name}: {state.status}"]
    if state.failure:
        lines.append(f"  failure: {state.failure.code}")
    for event in run.events:
        if event.type == "model_call_completed":
            detail = f"{event.details['model']} {event.details['request_id']}"
        elif event.type == "tool_call_completed":
            detail = f"{event.details['tool_id']} {event.details['status']}"
        elif event.type in ("output_rejected", "tool_request_blocked"):
            detail = event.details.get("code") or event.details.get("reason")
        elif event.type == "model_call_failed":
            detail = event.details["error"]
        else:
            continue
        lines.append(f"  {event.role}: {event.type} {detail}")
    lines.append(
        f"  {usage.model_calls} model calls, {usage.tool_calls} tool calls, "
        f"{usage.input_tokens} input and {usage.output_tokens} output tokens, "
        f"{usage.active_seconds:.1f} s"
    )
    lines.append(
        f"  estimated cost ${usage.cost_usd:.4f}"
        + (f" + {usage.unpriced_calls} unpriced" if usage.unpriced_calls else "")
    )
    return "\n".join(lines)


def _has(code: str, data: Any) -> bool:
    text = data if isinstance(data, str) else json.dumps(data)
    return code.lower() in text.lower()
