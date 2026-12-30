"""Sandbox issue data and fake-model scripts for the two triage workflows.

The codes exist only in the issue data. Every scripted reply takes them from
its own request, so a run succeeds only if they really travel through it.
"""

import json
import re

from praxis.runtime.model import ModelRequest
from praxis.tools.issues import CommentData, IssueData
from praxis.tools.sandbox import sandbox_dispatcher
from tests.conftest import FIXTURES
from tests.runtime.scripts import delegate, findings_from, finish, handoff

ERROR_CODE = "ERR-QX7731"
INCIDENT_CODE = "INC-ZL2094"
TRIAGE_INPUT = {"issue_number": 12}
DATES = {
    "created_at": "2026-12-01T10:00:00Z",
    "updated_at": "2026-12-02T10:00:00Z",
}


def triage_config(name="issue_triage"):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def issue(body=f"Export fails with {ERROR_CODE}.", number=12):
    return IssueData(
        number=number,
        title="Export fails",
        body=body,
        state="open",
        labels=["bug"],
        user={"login": "reporter"},
        comments=1,
        **DATES,
    )


def comment(body=f"All exports are blocked, see {INCIDENT_CODE}."):
    return CommentData(
        id=1, body=body, user={"login": "ops"}, created_at=DATES["created_at"]
    )


def sandbox(body=None, comment_body=None):
    return sandbox_dispatcher(
        [issue(body) if body else issue()],
        {12: [comment(comment_body) if comment_body else comment()]},
    )


def call(tool_id="github.get_issue", **arguments):
    return {
        "action": "call_tool",
        "tool_id": tool_id,
        "arguments": arguments or {"issue_number": 12},
    }


GET_ISSUE = call()
GET_COMMENTS = call("github.list_issue_comments")


def seen(request: ModelRequest) -> str:
    """Text of the tool results in THIS request."""
    return json.dumps(
        [t.tool_call.result for t in request.step_turns if t.tool_call]
    )


def find(pattern: str, text: str) -> str:
    match = re.search(pattern, text)
    return match.group() if match else "unknown"


def cite(request: ModelRequest) -> list[dict]:
    return [
        {"kind": "tool_result", "ref": t.tool_call.id, "note": "Read."}
        for t in request.step_turns
        if t.tool_call and t.tool_call.status == "ok"
    ]


# --- Sequential ----------------------------------------------------------------


def report_facts(request):
    return handoff(
        {
            "error_code": find(r"ERR-\w+", seen(request)),
            "incident_code": find(r"INC-\w+", seen(request)),
            "problem": "Export fails.",
            "missing_details": [],
        },
        evidence=cite(request),
    )


def write_triage(request):
    facts = findings_from(request, "investigator")
    return finish(
        {
            "error_code": facts["error_code"],
            "incident_code": facts["incident_code"],
            "priority": "high",
            "reason": "Exports are blocked.",
        }
    )


def triage_replies():
    return {
        "investigator": [GET_ISSUE, GET_COMMENTS, report_facts],
        "triage_writer": [write_triage],
    }


# --- Coordinated ---------------------------------------------------------------


def report_issue(request):
    return handoff(
        {
            "error_code": find(r"ERR-\w+", seen(request)),
            "problem": "Export fails.",
        },
        evidence=cite(request),
    )


def report_impact(request):
    blocked = "blocked" in seen(request)
    return handoff(
        {
            # Not in the comments: only the investigator's handoff has it.
            "assessed_error_code": findings_from(
                request, "issue_investigator"
            )["error_code"],
            "incident_code": find(r"INC-\w+", seen(request)),
            "severity": "high" if blocked else "low",
            "impact": "Exports.",
        },
        evidence=cite(request),
    )


def decide_triage(request):
    facts = findings_from(request, "issue_investigator")
    impact = findings_from(request, "impact_assessor")
    codes = (facts["error_code"], impact["incident_code"])
    if "unknown" in codes:
        decision = "needs_information"
    else:
        decision = "fix_now" if impact["severity"] == "high" else "schedule"
    return finish(
        {
            "error_code": codes[0],
            "incident_code": codes[1],
            "severity": impact["severity"],
            "decision": decision,
            "reason": f"{facts['problem']} {impact['impact']}",
        }
    )


def coordinated_replies():
    return {
        "triage_lead": [
            delegate("issue_investigator", "Establish what was reported."),
            delegate("impact_assessor", "Judge the impact."),
            decide_triage,
        ],
        "issue_investigator": [GET_ISSUE, report_issue],
        "impact_assessor": [GET_COMMENTS, report_impact],
    }
