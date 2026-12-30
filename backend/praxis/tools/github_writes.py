"""The only code that can write to GitHub. Not used by the server or worker.

It can add labels to one issue and add a comment to it, in one repository, and
nothing else: no editing, deleting or closing. Each write is one request, never
repeated, and ``allow`` is asked right before it.

A refusal that surely had no effect is a ``ToolError``. In every other case
nobody knows, so it raises ``OutcomeUnknown`` and the caller has to look.
"""

from collections.abc import Callable, Collection
from typing import Any
from urllib.parse import quote

import httpx2
from pydantic import BaseModel

from praxis.runtime.state import ProposedAction
from praxis.tools.actions import (
    ADD_LABELS,
    CREATE_COMMENT,
    action_catalog,
    checked_comment,
    checked_labels,
    marked_comment,
    marker,
)
from praxis.tools.dispatcher import ToolDispatcher, ToolError
from praxis.tools.github import (
    MAX_SECONDS,
    GitHubIssues,
    _check_status,
    _GitHubComment,
    _GitHubIssue,
    _out_of_scope,
    _parse,
)
from praxis.tools.issues import GET_ISSUE, label_names

COMMENTS_PER_PAGE = 100
MAX_PAGES = 10

# GitHub answers these before doing anything. All other answers prove nothing.
_REFUSED = {301, 302, 307, 308, 400, 401, 403, 404, 410, 422, 429}


class OutcomeUnknown(Exception):
    """The request may have been carried out. Never send it again."""


class _GitHubLabel(BaseModel):
    name: str


class _GitHubRepository(BaseModel):
    full_name: str
    private: bool
    archived: bool


# Raises ``ToolError`` if this write may not be sent.
Allow = Callable[[ProposedAction], None]


def writes_disabled() -> ToolError:
    return ToolError("writes_disabled", "live writes are off")


def write_limit(maximum: int) -> ToolError:
    return ToolError(
        "write_limit", f"at most {maximum} live writes are allowed", fatal=True
    )


class WritableIssue(GitHubIssues):
    """One issue. Any other number is refused, for reading and for writing."""

    def __init__(self, *args: Any, issue_number: int, **options: Any) -> None:
        super().__init__(*args, **options)
        self.issue_number = issue_number

    def only_this_issue(self, arguments: dict[str, Any]) -> None:
        if arguments["issue_number"] != self.issue_number:
            raise ToolError(
                "issue_not_allowed", f"only issue {self.issue_number} is allowed"
            )

    def get_issue(
        self, arguments: dict[str, Any], seconds: float
    ) -> dict[str, Any]:
        self.only_this_issue(arguments)
        return super().get_issue(arguments, seconds)

    def repository_facts(self, seconds: float = MAX_SECONDS) -> dict[str, bool]:
        body, _ = self._get(self._path, {}, seconds)
        facts = _parse(_GitHubRepository, body)
        if facts.full_name.lower() != self.repository.lower():
            raise _out_of_scope()
        return {"private": facts.private, "archived": facts.archived}

    def label_exists(self, name: str, seconds: float = MAX_SECONDS) -> bool:
        path = f"{self._path}/labels/{quote(name, safe='')}"
        try:
            body, _ = self._get(path, {}, seconds)
        except ToolError as error:
            if error.code == "not_found":
                return False
            raise
        return _parse(_GitHubLabel, body).name == name

    def labels(self, seconds: float = MAX_SECONDS) -> list[str]:
        """All of the issue's labels, not shortened."""
        path = f"{self._path}/issues/{self.issue_number}"
        body, _ = self._get(path, {}, seconds)
        issue = _parse(_GitHubIssue, body)
        if issue.number != self.issue_number or not self._is_ours(
            issue.repository_url
        ):
            raise _out_of_scope()
        return label_names(issue)

    def all_comments(
        self, seconds: float = MAX_SECONDS
    ) -> list[_GitHubComment]:
        """Every comment, or an error. Never only a part."""
        place = f"/issues/{self.issue_number}"
        deadline, found = self._clock() + seconds, []
        for page in range(1, MAX_PAGES + 1):
            left = deadline - self._clock()
            if left <= 0:
                raise ToolError("timeout", "reading all comments took too long")
            body, more = self._get(
                f"{self._path}{place}/comments",
                {"per_page": COMMENTS_PER_PAGE, "page": page},
                left,
            )
            comments = _parse(list[_GitHubComment], body)
            if not all(self._is_ours(c.issue_url, place) for c in comments):
                raise _out_of_scope()
            found += comments
            if not more:
                return found
        raise ToolError("too_many_comments", "not all comments could be read")

    def post(
        self, part: str, content: dict[str, Any], expected: int, seconds: float
    ) -> None:
        """One POST to ``labels`` or ``comments`` of the issue."""
        if part not in ("labels", "comments"):
            raise ValueError(part)
        path = f"{self._path}/issues/{self.issue_number}/{part}"
        allowed = min(MAX_SECONDS, seconds)
        try:
            # The answer's text is not needed: the effect is read back.
            with self._client.stream(
                "POST", path, json=content, timeout=allowed
            ) as response:
                status = response.status_code
                if status in _REFUSED:
                    _check_status(response)
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            # No connection, so nothing was sent.
            raise ToolError(
                "unavailable", "GitHub could not be reached; nothing was sent"
            ) from None
        except httpx2.HTTPError as error:
            raise OutcomeUnknown(type(error).__name__) from None
        if status != expected:
            raise OutcomeUnknown(f"status {status}")


class _Writer:
    def __init__(self, issue: WritableIssue, allow: Allow) -> None:
        self._issue, self._allow = issue, allow

    def _checked(self, action: ProposedAction) -> dict[str, Any]:
        """The last look at what will be sent, independent of all others."""
        if action.scope != self._issue.scope:
            raise _out_of_scope()
        self._issue.only_this_issue(action.arguments)
        self._allow(action)
        return action.arguments


class LabelWriter(_Writer):
    def __init__(
        self, issue: WritableIssue, allow: Allow, labels: Collection[str]
    ) -> None:
        super().__init__(issue, allow)
        self._labels = frozenset(labels)

    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        arguments = checked_labels(arguments, self._labels)
        self._issue.only_this_issue(arguments)
        for name in arguments["labels"]:
            # GitHub does not document what it does with unknown names.
            if not self._issue.label_exists(name):
                raise ToolError(
                    "label_missing", f"the repository has no label {name!r}"
                )
        return arguments

    def present(
        self, arguments: dict[str, Any], action_id: str
    ) -> dict[str, Any]:
        return arguments

    def write(self, action: ProposedAction, seconds: float) -> None:
        checked_labels(action.arguments, self._labels)
        labels = self._checked(action)["labels"]
        self._issue.post("labels", {"labels": labels}, 200, seconds)

    def find(
        self, action: ProposedAction, seconds: float
    ) -> dict[str, Any] | None:
        """Whether the labels are there. A label does not say who set it."""
        self._issue.only_this_issue(action.arguments)
        wanted = action.arguments["labels"]
        if not set(wanted) <= set(self._issue.labels(seconds)):
            return None
        return {
            "issue_number": self._issue.issue_number,
            "labels_present": wanted,
        }


class CommentWriter(_Writer):
    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        arguments = checked_comment(arguments)
        self._issue.only_this_issue(arguments)
        return arguments

    def present(
        self, arguments: dict[str, Any], action_id: str
    ) -> dict[str, Any]:
        return marked_comment(arguments, action_id)

    def write(self, action: ProposedAction, seconds: float) -> None:
        body = self._checked(action)["body"]
        self._issue.post("comments", {"body": body}, 201, seconds)

    def find(
        self, action: ProposedAction, seconds: float
    ) -> dict[str, Any] | None:
        """The comment that holds the action's random marker."""
        self._issue.only_this_issue(action.arguments)
        mine = [
            comment
            for comment in self._issue.all_comments(seconds)
            if marker(action.action_id) in (comment.body or "")
        ]
        if not mine:
            return None
        return {
            "issue_number": self._issue.issue_number,
            "comment_id": mine[0].id,
            "exact_text": same_text(mine[0].body, action.arguments["body"]),
            "copies": len(mine),  # more than 1 would be a repeated write
        }


def same_text(seen: str | None, sent: str) -> bool:
    return (seen or "").replace("\r\n", "\n").rstrip() == sent.rstrip()


def writing_dispatcher(
    issue: WritableIssue, *, labels: Collection[str], allow: Allow
) -> ToolDispatcher:
    """Tools for one issue. Every write still needs the owner's approval."""
    return ToolDispatcher(
        action_catalog(),
        {GET_ISSUE: issue.get_issue},
        issue.scope,
        {
            ADD_LABELS: LabelWriter(issue, allow, labels),
            CREATE_COMMENT: CommentWriter(issue, allow),
        },
    )
