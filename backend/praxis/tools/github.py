"""Read-only GitHub issue tools for one repository chosen by the server.

Each tool call makes at most one GET request. Nothing here can write, follow a
redirect, choose another repository or retry.
"""

import json
import re
import time
from collections.abc import Callable
from typing import Any

import httpx2
from pydantic import BaseModel, SecretStr, TypeAdapter, ValidationError

from praxis.runtime.state import ToolScope
from praxis.tools.dispatcher import ToolDispatcher, ToolError
from praxis.tools.issues import (
    GET_ISSUE,
    LIST_COMMENTS,
    MAX_COMMENTS,
    CommentData,
    IssueData,
    checked_issue_number,
    comments_result,
    issue_catalog,
    issue_result,
)

API_URL = "https://api.github.com"
API_VERSION = "2026-03-10"
MAX_SECONDS = 10.0
MAX_RESPONSE_BYTES = 1_000_000

_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


class _GitHubIssue(IssueData):
    repository_url: str
    pull_request: dict[str, Any] | None = None


class _GitHubComment(CommentData):
    issue_url: str
    html_url: str


def live_scope(repository: str) -> ToolScope:
    """The scope of one repository. Needs no token, so the API can use it."""
    name = repository.partition("/")[2]
    if not _REPOSITORY.fullmatch(repository) or name in (".", ".."):
        raise ValueError("repository must look like owner/name")
    return ToolScope(mode="live", resource=repository)


class GitHubIssues:
    def __init__(
        self,
        token: SecretStr,
        repository: str,
        *,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.scope = live_scope(repository)
        self.repository = repository
        self._path = f"/repos/{repository}"
        self._clock = clock
        self._client = httpx2.Client(
            base_url=API_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "Accept-Encoding": "identity",
                "Authorization": f"Bearer {token.get_secret_value()}",
                "User-Agent": "praxis",
                "X-GitHub-Api-Version": API_VERSION,
            },
            follow_redirects=False,
            # Ignore ~/.netrc, which could replace our credentials.
            trust_env=False,
            transport=transport,
        )

    def get_issue(
        self, arguments: dict[str, Any], seconds: float
    ) -> dict[str, Any]:
        number = checked_issue_number(arguments)
        body, _ = self._get(f"{self._path}/issues/{number}", {}, seconds)
        issue = _parse(_GitHubIssue, body)
        if issue.number != number or not self._is_ours(issue.repository_url):
            raise _out_of_scope()
        if issue.pull_request is not None:
            raise _pull_request()
        return issue_result(issue)

    def list_comments(
        self, arguments: dict[str, Any], seconds: float
    ) -> dict[str, Any]:
        number = checked_issue_number(arguments)
        body, more = self._get(
            f"{self._path}/issues/{number}/comments",
            {"per_page": MAX_COMMENTS},
            seconds,
        )
        comments = _parse(list[_GitHubComment], body)
        for comment in comments:
            if not self._is_ours(comment.issue_url, f"/issues/{number}"):
                raise _out_of_scope()
            if "/pull/" in comment.html_url:
                raise _pull_request()
        return comments_result(number, comments, more=more)

    def _is_ours(self, url: str, suffix: str = "") -> bool:
        return url.lower() == f"{API_URL}{self._path}{suffix}".lower()

    def _get(
        self, path: str, params: dict[str, int], seconds: float
    ) -> tuple[bytes, bool]:
        """Return the body, and whether GitHub says there are more pages.

        The time limit is best effort: it is checked as data arrives, and one
        network operation can take up to the whole allowance by itself.
        """
        allowed = min(MAX_SECONDS, seconds)
        deadline = self._clock() + allowed
        body = bytearray()
        try:
            with self._client.stream(
                "GET", path, params=params, timeout=allowed
            ) as response:
                _check_status(response)
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise ToolError(
                            "response_too_large", "GitHub sent too much data"
                        )
                    if self._clock() > deadline:
                        raise _timeout()
                return bytes(body), "next" in response.links
        except httpx2.TimeoutException:
            raise _timeout() from None
        except httpx2.RequestError:
            raise ToolError("unavailable", "GitHub could not be reached") from None


def github_dispatcher(issues: GitHubIssues) -> ToolDispatcher:
    return ToolDispatcher(
        issue_catalog(),
        {GET_ISSUE: issues.get_issue, LIST_COMMENTS: issues.list_comments},
        issues.scope,
    )


def _check_status(response: httpx2.Response) -> None:
    status = response.status_code
    if status == 200:
        return
    if 300 <= status < 400:
        # For example a transferred issue, now in some other repository.
        raise ToolError("moved", "the issue is no longer in this repository")
    if status in (404, 410):
        raise ToolError("not_found", "no such issue is visible")
    limited = status == 403 and (
        response.headers.get("x-ratelimit-remaining") == "0"
        or "retry-after" in response.headers
    )
    if status == 429 or limited:
        raise ToolError("rate_limited", "GitHub is limiting requests for now")
    if status in (401, 403):
        raise ToolError(
            "not_authorized", "GitHub refused the credentials", fatal=True
        )
    if status >= 500:
        raise ToolError("unavailable", "GitHub had an internal error")
    raise ToolError(
        "unexpected_status", f"GitHub answered with {status}", fatal=True
    )


def _parse[T: BaseModel | list](kind: type[T], body: bytes) -> T:
    try:
        return TypeAdapter(kind).validate_python(json.loads(body))
    except (ValidationError, ValueError, RecursionError):
        raise ToolError(
            "bad_response", "GitHub sent data in an unexpected form"
        ) from None


def _timeout() -> ToolError:
    return ToolError("timeout", "GitHub took too long to answer")


def _out_of_scope() -> ToolError:
    return ToolError(
        "out_of_scope", "GitHub returned data from elsewhere", fatal=True
    )


def _pull_request() -> ToolError:
    return ToolError("pull_request", "that number is a pull request")
