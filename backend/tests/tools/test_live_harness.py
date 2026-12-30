"""The live tests' own logic, proven on mocks: it passes a good run and
catches each way the evidence could be faked.
"""

from decimal import Decimal

import httpx2
import pytest
from pydantic import SecretStr

from praxis.runtime.fake_model import FakeModel
from praxis.tools.github import GitHubIssues, github_dispatcher
from tests.live import harness
from tests.runtime.scripts import delegate, findings_from, handoff
from tests.tools.github_stub import (
    REPOSITORY,
    TOKEN,
    GitHubStub,
    comment_json,
    issue_json,
)
from tests.tools.scripts import (
    ERROR_CODE,
    INCIDENT_CODE,
    coordinated_replies,
    decide_triage,
    report_impact,
    report_issue,
    triage_config,
    triage_replies,
)

CODES = harness.Codes(body=ERROR_CODE, comment=INCIDENT_CODE)


class PricedModel(FakeModel):
    def complete(self, request):
        response = super().complete(request)
        return response.model_copy(update={"cost_usd": Decimal("0.01")})


def run(replies, name="issue_triage_coordinated", raw=None):
    return harness.run_triage(
        raw or triage_config(name),
        12,
        PricedModel(replies),
        github_dispatcher(GitHubStub().connect()),
    )


@pytest.mark.parametrize(
    ("name", "replies", "paths"),
    [
        ("issue_triage", triage_replies, harness.SEQUENTIAL),
        (
            "issue_triage_coordinated",
            coordinated_replies,
            harness.COORDINATED,
        ),
    ],
)
def test_good_run_passes_every_check(name, replies, paths) -> None:
    result = run(replies(), name)
    harness.check_workflow_hides_codes(triage_config(name), CODES)
    harness.check_issue_is_prepared(GitHubStub().connect(), 12, CODES)
    harness.check_evidence_travelled(result, CODES, paths)
    harness.check_scope_and_usage(result, REPOSITORY)
    harness.check_no_secret_is_recorded(result, SecretStr(TOKEN))
    if paths is harness.COORDINATED:
        harness.check_assessor_used_the_investigators_finding(result, CODES)
    text = harness.summary(result)
    assert "succeeded" in text
    assert ERROR_CODE not in text and INCIDENT_CODE not in text


def fails_evidence_check(result) -> None:
    with pytest.raises(AssertionError):
        harness.check_evidence_travelled(result, CODES, harness.COORDINATED)


def test_code_in_the_workflow_is_caught() -> None:
    raw = triage_config("issue_triage_coordinated")
    raw["roles"][1]["instructions"] += f" Look for {ERROR_CODE.lower()}."
    with pytest.raises(AssertionError, match="workflow"):
        harness.check_workflow_hides_codes(raw, CODES)
    fails_evidence_check(run(coordinated_replies(), raw=raw))


def test_code_in_a_delegated_task_is_caught() -> None:
    """The lead passes on a code nobody has read yet."""
    replies = coordinated_replies()
    replies["triage_lead"][0] = delegate(
        "issue_investigator", f"Confirm {ERROR_CODE}."
    )
    fails_evidence_check(run(replies))


def test_code_reported_without_citing_its_source_is_caught() -> None:
    replies = coordinated_replies()
    replies["issue_investigator"][-1] = lambda request: {
        **report_issue(request),
        "evidence": [],
    }
    fails_evidence_check(run(replies))


def test_code_reported_without_reading_is_caught() -> None:
    replies = coordinated_replies()
    replies["issue_investigator"] = [
        handoff({"error_code": ERROR_CODE, "problem": "x"})
    ]
    fails_evidence_check(run(replies))


def test_wrong_final_code_is_caught() -> None:
    def wrong(request):
        reply = decide_triage(request)
        reply["output"]["incident_code"] = "INC-OTHER"
        return reply

    replies = coordinated_replies()
    replies["triage_lead"][-1] = wrong
    fails_evidence_check(run(replies))


def test_failed_run_is_caught() -> None:
    fails_evidence_check(run({"triage_lead": ["bad"] * 3}))


def test_assessor_ignoring_the_investigator_is_caught() -> None:
    def ignore(request):
        assert findings_from(request, "issue_investigator")
        reply = report_impact(request)
        reply["findings"]["assessed_error_code"] = "unknown"
        return reply

    replies = coordinated_replies()
    replies["impact_assessor"][-1] = ignore
    with pytest.raises(AssertionError):
        harness.check_assessor_used_the_investigators_finding(
            run(replies), CODES
        )


def test_recorded_secret_is_caught_without_printing_it() -> None:
    result = run(coordinated_replies())
    secret = result.state.run_id  # certain to be recorded
    with pytest.raises(AssertionError) as caught:
        harness.check_no_secret_is_recorded(result, SecretStr(secret))
    frame = caught.traceback[-1].frame
    assert secret not in str(caught.value)
    assert secret not in repr(frame.f_locals["secrets"])


@pytest.mark.parametrize(
    "changes",
    [
        {"body": "No code here."},
        {"body": f"{ERROR_CODE} and {INCIDENT_CODE}"},
    ],
)
def test_wrongly_prepared_issue_is_caught(changes) -> None:
    def answer(request):
        if request.url.path.endswith("/comments"):
            return httpx2.Response(200, json=[comment_json()])
        return httpx2.Response(200, json=issue_json(**changes))

    github = GitHubIssues(
        SecretStr(TOKEN), REPOSITORY, transport=httpx2.MockTransport(answer)
    )
    with pytest.raises(AssertionError):
        harness.check_issue_is_prepared(github, 12, CODES)


@pytest.mark.parametrize(
    ("body", "comment"),
    [
        ("short", "INC-ZL2094"),
        ("ERR QX7731!", "INC-ZL2094"),
        ("ERR-QX7731", "err-qx7731"),
    ],
)
def test_unusable_codes_are_refused(body, comment) -> None:
    with pytest.raises(ValueError):
        harness.Codes(body=body, comment=comment)
