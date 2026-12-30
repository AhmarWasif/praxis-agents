"""The two issue tools that write: what they accept and what the owner sees.

As in ``issues.py``, the rules here are shared by every connector.
"""

from collections.abc import Collection
from typing import Any

from praxis.tools.dispatcher import ToolError
from praxis.tools.issues import checked_issue_number, issue_catalog
from praxis.workflow.tools import ToolCatalog, ToolDeclaration

ADD_LABELS = "github.add_labels"
CREATE_COMMENT = "github.create_comment"

MAX_NEW_LABELS = 5
MAX_NEW_COMMENT_CHARS = 4_000

_ISSUE_NUMBER = {
    "name": "issue_number",
    "type": "integer",
    "description": "The issue's number in the repository, for example 12.",
}
_APPROVAL = (
    "This is only a proposal: the run pauses until the owner approves or "
    "rejects this exact action. The result says whether it was performed."
)


def action_catalog() -> ToolCatalog:
    """The reading tools and the writing ones."""
    return ToolCatalog(
        [
            *issue_catalog(),
            ToolDeclaration(
                id=ADD_LABELS,
                description=(
                    "Propose adding labels to one issue. Existing labels stay. "
                    "Only labels on the server's list are allowed; a refusal "
                    f"names them. {_APPROVAL}"
                ),
                parameters=[
                    _ISSUE_NUMBER,
                    {
                        "name": "labels",
                        "type": "string_list",
                        "description": f"1 to {MAX_NEW_LABELS} label names.",
                    },
                ],
                effect="write",
                requires_approval=True,
            ),
            ToolDeclaration(
                id=CREATE_COMMENT,
                description=(
                    "Propose one new comment on one issue. A line that "
                    f"identifies the action is added to the text. {_APPROVAL}"
                ),
                parameters=[
                    _ISSUE_NUMBER,
                    {
                        "name": "body",
                        "type": "string",
                        "description": "The comment, at most "
                        f"{MAX_NEW_COMMENT_CHARS} characters. No HTML comments.",
                    },
                ],
                effect="write",
                requires_approval=True,
            ),
        ]
    )


def checked_labels(
    arguments: dict[str, Any], allowed: Collection[str]
) -> dict[str, Any]:
    number = checked_issue_number(arguments)
    labels = sorted(set(arguments["labels"]))
    if not 1 <= len(labels) <= MAX_NEW_LABELS:
        raise ToolError(
            "invalid_labels", f"give 1 to {MAX_NEW_LABELS} different labels"
        )
    if not set(labels) <= set(allowed):
        raise ToolError(
            "label_not_allowed",
            f"allowed labels: {', '.join(sorted(allowed)) or 'none'}",
        )
    return {"issue_number": number, "labels": labels}


def checked_comment(arguments: dict[str, Any]) -> dict[str, Any]:
    number = checked_issue_number(arguments)
    body = arguments["body"].strip()
    if not 1 <= len(body) <= MAX_NEW_COMMENT_CHARS:
        raise ToolError(
            "invalid_comment",
            f"the comment needs 1 to {MAX_NEW_COMMENT_CHARS} characters",
        )
    # Such text is invisible on the page, and could imitate our own marker.
    if "<!--" in body or "\x00" in body:
        raise ToolError(
            "invalid_comment", "the comment may not contain hidden text"
        )
    return {"issue_number": number, "body": body}


def marked_comment(arguments: dict[str, Any], action_id: str) -> dict[str, Any]:
    """With a marker, so that we can find this comment again.

    The ID is random and means nothing outside Praxis. The owner approves the
    text with the marker in it.
    """
    return {**arguments, "body": f"{arguments['body']}\n\n{marker(action_id)}"}


def marker(action_id: str) -> str:
    return f"<!-- praxis-action:{action_id} -->"
