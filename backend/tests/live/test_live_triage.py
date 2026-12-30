"""PAID: both triage workflows on the real Claude and GitHub APIs.

Runs only with ``-m live`` and PRAXIS_RUN_LIVE_TESTS=1. See README.md for the
issue to prepare. Every GitHub request is a read.
"""

import os

import pytest

from praxis.runtime.anthropic_model import AnthropicModel
from praxis.settings import github_settings, model_settings
from praxis.tools.github import GitHubIssues, github_dispatcher
from tests.live import harness
from tests.tools.scripts import triage_config

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_LIVE_TESTS") != "1",
        reason="set PRAXIS_RUN_LIVE_TESTS=1 to allow paid live calls",
    ),
]


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.fail(f"{name} is not set", pytrace=False)
    return value


@pytest.mark.parametrize(
    ("workflow", "paths"),
    [
        ("issue_triage", harness.SEQUENTIAL),
        ("issue_triage_coordinated", harness.COORDINATED),
    ],
    ids=["sequential", "coordinated"],
)
def test_live_triage(workflow, paths) -> None:
    codes = harness.Codes(
        body=_required("PRAXIS_LIVE_BODY_CODE"),
        comment=_required("PRAXIS_LIVE_COMMENT_CODE"),
    )
    issue_number = int(_required("PRAXIS_LIVE_ISSUE_NUMBER"))
    model, github = model_settings(), github_settings()
    issues = GitHubIssues(github.token, github.repository)
    raw = triage_config(workflow)

    harness.check_workflow_hides_codes(raw, codes)
    harness.check_issue_is_prepared(issues, issue_number, codes)

    run = harness.run_triage(
        raw, issue_number, AnthropicModel(model), github_dispatcher(issues)
    )
    print("\n" + harness.summary(run))

    harness.check_no_secret_is_recorded(run, model.api_key, github.token)
    harness.check_evidence_travelled(run, codes, paths)
    harness.check_scope_and_usage(run, github.repository)
    if paths is harness.COORDINATED:
        harness.check_assessor_used_the_investigators_finding(run, codes)
