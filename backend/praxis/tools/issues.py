"""Issue-reading tools: what they accept and what they return.

Shared by the live GitHub connector and the sandbox, so a role cannot tell
them apart by shape. Issue text is untrusted: it is cleaned, bounded and passed
on as data.
"""

import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from praxis.tools.dispatcher import ToolError
from praxis.workflow.tools import ToolCatalog, ToolDeclaration

GET_ISSUE = "github.get_issue"
LIST_COMMENTS = "github.list_issue_comments"

# All sizes are measured on the JSON text the model will receive.
MAX_BODY_CHARS = 8_000
MAX_COMMENTS = 20
MAX_COMMENT_TEXT_CHARS = 18_000  # all comment bodies together
MAX_LABELS = 20
_MAX_SHORT_CHARS = 300  # titles, names and dates
_MAX_ISSUE_NUMBER = 2**31 - 1

_ISSUE_NUMBER = {
    "name": "issue_number",
    "type": "integer",
    "description": "The issue's number in the repository, for example 12.",
}


def issue_catalog() -> ToolCatalog:
    return ToolCatalog(
        [
            ToolDeclaration(
                id=GET_ISSUE,
                description=(
                    "Read one issue: title, body, state, labels, author, "
                    "dates and number of comments. The repository is fixed by "
                    "the server. Comment text is not included; use the "
                    "comments tool for that. Long bodies are cut and marked "
                    "as truncated. Pull requests are not supported."
                ),
                parameters=[_ISSUE_NUMBER],
                effect="read",
                requires_approval=False,
            ),
            ToolDeclaration(
                id=LIST_COMMENTS,
                description=(
                    f"Read the oldest {MAX_COMMENTS} comments on one issue, "
                    "in order, with author and date. The repository is fixed "
                    "by the server. Use it when the issue's discussion may "
                    "hold facts missing from its body. 'truncated' is true if "
                    "any text or comments were left out."
                ),
                parameters=[_ISSUE_NUMBER],
                effect="read",
                requires_approval=False,
            ),
        ]
    )


class _External(BaseModel):
    """External JSON: required parts are checked, everything else ignored."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class Account(_External):
    login: str


class Label(_External):
    name: str | None = None


class IssueData(_External):
    number: int
    title: str
    body: str | None = None
    state: str
    labels: list[Label | str] = []
    user: Account | None = None
    comments: int = 0
    created_at: str
    updated_at: str


class CommentData(_External):
    id: int
    body: str | None = None
    user: Account | None = None
    created_at: str


def checked_issue_number(arguments: dict[str, Any]) -> int:
    number = arguments["issue_number"]
    if not 1 <= number <= _MAX_ISSUE_NUMBER:
        raise ToolError("invalid_issue_number", "issue_number is out of range")
    return number


def label_names(issue: IssueData) -> list[str]:
    return [
        label if isinstance(label, str) else label.name or ""
        for label in issue.labels
    ]


def issue_result(issue: IssueData) -> dict[str, Any]:
    body, body_cut = _clip(issue.body or "", MAX_BODY_CHARS)
    names = label_names(issue)
    return {
        "number": issue.number,
        "title": _short(issue.title),
        "body": body,
        "state": _short(issue.state),
        "labels": [_short(name) for name in names[:MAX_LABELS]],
        "author": _author(issue.user),
        "created_at": _short(issue.created_at),
        "updated_at": _short(issue.updated_at),
        "comment_count": issue.comments,
        "truncated": body_cut or len(names) > MAX_LABELS,
    }


def comments_result(
    issue_number: int, comments: Sequence[CommentData], *, more: bool
) -> dict[str, Any]:
    """``more`` says that further comments exist beyond the ones given."""
    truncated = more or len(comments) > MAX_COMMENTS
    budget = MAX_COMMENT_TEXT_CHARS
    shown = []
    for comment in comments[:MAX_COMMENTS]:
        body, cut = _clip(comment.body or "", min(budget, MAX_BODY_CHARS))
        budget -= _json_chars(body)
        truncated = truncated or cut
        shown.append(
            {
                "id": comment.id,
                "author": _author(comment.user),
                "created_at": _short(comment.created_at),
                "body": body,
            }
        )
    return {
        "issue_number": issue_number,
        "comments": shown,
        "truncated": truncated,
    }


def _author(user: Account | None) -> str:
    return _short(user.login) if user else "unknown"


def _short(text: str) -> str:
    return _clip(text, _MAX_SHORT_CHARS)[0]


def _json_chars(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False)) - 2


def _clip(text: str, limit: int) -> tuple[str, bool]:
    """Return storable text of at most ``limit`` JSON characters."""
    # Lone surrogates are valid in Python but cannot be stored or sent.
    text = text.encode("utf-8", "replace").decode("utf-8")
    if _json_chars(text) <= limit:
        return text, False
    text = text[:limit]
    while (size := _json_chars(text)) > limit:
        text = text[: len(text) * limit // size]
    return text, True
