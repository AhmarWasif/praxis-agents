"""GitHub as a mock transport. No request leaves the process."""

import httpx2
from pydantic import SecretStr

from praxis.tools.github import GitHubIssues
from tests.tools.scripts import DATES, ERROR_CODE, INCIDENT_CODE

REPOSITORY = "octo-org/test-repo"
TOKEN = "github_pat_secret"
API = f"https://api.github.com/repos/{REPOSITORY}"


def issue_json(**changes):
    return {
        "number": 12,
        "title": "Export fails",
        "body": f"Export fails with {ERROR_CODE}.",
        "state": "open",
        "labels": [{"name": "bug"}, "old-style"],
        "user": {"login": "reporter"},
        "comments": 1,
        "repository_url": API,
        "unrelated": {"ignored": True},
        **DATES,
        **changes,
    }


def comment_json(**changes):
    return {
        "id": 1,
        "body": f"All exports are blocked, see {INCIDENT_CODE}.",
        "user": None,
        "issue_url": f"{API}/issues/12",
        "html_url": f"https://github.com/{REPOSITORY}/issues/12#c1",
        "created_at": DATES["created_at"],
        **changes,
    }


class GitHubStub:
    """Answers with the given response, or with the sample issue."""

    def __init__(self, reply=None):
        self.reply = reply
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        if self.reply is not None:
            return self.reply
        if request.url.path.endswith("/comments"):
            return httpx2.Response(200, json=[comment_json()])
        return httpx2.Response(200, json=issue_json())

    def connect(self, **options):
        return GitHubIssues(
            SecretStr(TOKEN),
            REPOSITORY,
            transport=httpx2.MockTransport(self),
            **options,
        )
