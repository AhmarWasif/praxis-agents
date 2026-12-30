"""Issue tools over made-up data. No network and no credentials.

Given an ``EffectLog``, the sandbox can also write: an approved label or comment
is added to the log and seen by later reads of the same run, and no other.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol

from praxis.runtime.state import ProposedAction, RunState, ToolScope
from praxis.tools.actions import (
    ADD_LABELS,
    CREATE_COMMENT,
    action_catalog,
    checked_comment,
    checked_labels,
    marked_comment,
)
from praxis.tools.dispatcher import (
    ToolDispatcher,
    ToolError,
    ToolHandler,
)
from praxis.tools.issues import (
    GET_ISSUE,
    LIST_COMMENTS,
    CommentData,
    IssueData,
    checked_issue_number,
    comments_result,
    issue_catalog,
    issue_result,
    label_names,
)


DEMO_SCOPE = ToolScope(mode="sandbox", resource="demo")
DEMO_LABELS = ("bug", "docs", "needs-information", "priority-high")


@dataclass(frozen=True)
class Effect:
    """One write that reached the sandbox."""

    number: int  # its place among all effects; also a new comment's ID
    tool_id: str
    issue_number: int
    content: dict[str, Any]
    created_at: str


class EffectLog(Protocol):
    """The sandbox's outside world. Like a real one, it keeps every write it
    is sent, also a repeated one, and it does not share our transactions.
    """

    def add(self, action: ProposedAction) -> None: ...

    def of_run(self, run_id: str) -> Sequence[Effect]: ...


def sandbox_dispatcher(
    issues: Sequence[IssueData],
    comments: Mapping[int, Sequence[CommentData]] | None = None,
    *,
    name: str = "sandbox",
    effects: EffectLog | None = None,
    labels: Sequence[str] = DEMO_LABELS,
) -> ToolDispatcher:
    """Without ``effects`` it can only read."""
    by_number = {issue.number: issue for issue in issues}
    by_issue = dict(comments or {})

    def find(arguments: dict[str, Any]) -> IssueData:
        issue = by_number.get(checked_issue_number(arguments))
        if issue is None:
            raise ToolError("not_found", "no such issue")
        return issue

    def get_issue(arguments: dict[str, Any], seconds: float) -> dict[str, Any]:
        return issue_result(find(arguments))

    def list_comments(
        arguments: dict[str, Any], seconds: float
    ) -> dict[str, Any]:
        number = find(arguments).number
        return comments_result(number, by_issue.get(number, ()), more=False)

    scope = ToolScope(mode="sandbox", resource=name)
    if effects is None:
        return ToolDispatcher(
            issue_catalog(),
            {GET_ISSUE: get_issue, LIST_COMMENTS: list_comments},
            scope,
        )

    def changed_issue(
        run_id: str, arguments: dict[str, Any], seconds: float
    ) -> dict[str, Any]:
        issue = find(arguments)
        mine = _on_issue(effects.of_run(run_id), issue.number)
        added = [n for e in mine for n in e.content.get("labels", ())]
        return issue_result(
            issue.model_copy(
                update={
                    "labels": list(dict.fromkeys([*label_names(issue), *added])),
                    "comments": issue.comments
                    + sum(e.tool_id == CREATE_COMMENT for e in mine),
                }
            )
        )

    def changed_comments(
        run_id: str, arguments: dict[str, Any], seconds: float
    ) -> dict[str, Any]:
        number = find(arguments).number
        added = [
            _as_comment(effect)
            for effect in _on_issue(effects.of_run(run_id), number)
            if effect.tool_id == CREATE_COMMENT
        ]
        shown = [*by_issue.get(number, ()), *added]
        return comments_result(number, shown, more=False)

    return _SandboxWithEffects(
        action_catalog(),
        {GET_ISSUE: changed_issue, LIST_COMMENTS: changed_comments},
        scope,
        {
            ADD_LABELS: _LabelWriter(effects, find, tuple(labels)),
            CREATE_COMMENT: _CommentWriter(effects, find),
        },
    )


class _SandboxWithEffects(ToolDispatcher):
    """Its reading tools are also told which run is asking."""

    def _handler(self, state: RunState, tool_id: str) -> ToolHandler:
        return partial(self._handlers[tool_id], state.run_id)


class _LabelWriter:
    def __init__(self, effects: EffectLog, issue: Any, allowed: tuple) -> None:
        self._effects, self._issue, self._allowed = effects, issue, allowed

    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return checked_labels(arguments, self._allowed)

    def present(
        self, arguments: dict[str, Any], action_id: str
    ) -> dict[str, Any]:
        return arguments

    def write(self, action: ProposedAction, seconds: float) -> None:
        self._issue(action.arguments)
        self._effects.add(action)

    def find(
        self, action: ProposedAction, seconds: float
    ) -> dict[str, Any] | None:
        """Whether the labels are there. A label does not say who set it."""
        issue = self._issue(action.arguments)
        added = _on_issue(self._effects.of_run(action.run_id), issue.number)
        present = {*label_names(issue)}
        for effect in added:
            present.update(effect.content.get("labels", ()))
        wanted = action.arguments["labels"]
        if not set(wanted) <= present:
            return None
        return {"issue_number": issue.number, "labels_present": wanted}


class _CommentWriter:
    def __init__(self, effects: EffectLog, issue: Any) -> None:
        self._effects, self._issue = effects, issue

    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return checked_comment(arguments)

    def present(
        self, arguments: dict[str, Any], action_id: str
    ) -> dict[str, Any]:
        return marked_comment(arguments, action_id)

    def write(self, action: ProposedAction, seconds: float) -> None:
        self._issue(action.arguments)
        self._effects.add(action)

    def find(
        self, action: ProposedAction, seconds: float
    ) -> dict[str, Any] | None:
        """The comment with this exact text, which holds the action's ID."""
        number = action.arguments["issue_number"]
        for effect in _on_issue(self._effects.of_run(action.run_id), number):
            if effect.content.get("body") == action.arguments["body"]:
                return {"issue_number": number, "comment_id": effect.number}
        return None


def _on_issue(effects: Sequence[Effect], number: int) -> list[Effect]:
    return [effect for effect in effects if effect.issue_number == number]


def _as_comment(effect: Effect) -> CommentData:
    return CommentData(
        id=effect.number,
        body=effect.content["body"],
        user={"login": "praxis-sandbox"},
        created_at=effect.created_at,
    )


def demo_dispatcher(effects: EffectLog | None = None) -> ToolDispatcher:
    """Made-up issues, so the worker can run without any real repository."""
    dates = {
        "created_at": "2026-12-01T10:00:00Z",
        "updated_at": "2026-12-02T10:00:00Z",
    }
    issues = [
        IssueData(
            number=12,
            title="CSV export fails for every user",
            body="Since this morning every CSV export stops with ERR-DEMO4417.",
            state="open",
            labels=["bug"],
            user={"login": "demo-reporter"},
            comments=1,
            **dates,
        ),
        IssueData(
            number=13,
            title="Typo on the settings page",
            body="The heading says 'Notifcations'. No error is shown.",
            state="open",
            labels=["docs"],
            user={"login": "demo-reporter"},
            **dates,
        ),
    ]
    blocked = CommentData(
        id=1,
        body="Month-end reports are blocked. Tracked as INC-DEMO2086.",
        user={"login": "demo-support"},
        created_at=dates["updated_at"],
    )
    return sandbox_dispatcher(
        issues, {12: [blocked]}, name=DEMO_SCOPE.resource, effects=effects
    )
