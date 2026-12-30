"""The public demonstration of ``demo/``, and for any other document the general
scripted replies, so that one backend serves all browser tests.
"""

import httpx2

from demo import replies
from demo.replies import (  # noqa: F401
    COMMENTS,
    DEMO,
    DOCUMENT,
    FACTS,
    ISSUES,
    JUDGED,
    LABELS,
)
from tests.scripted_claude import ScriptedClaude


class DemoClaude(replies.DemoClaude):
    def __init__(self) -> None:
        super().__init__()
        self._general = ScriptedClaude()

    @property
    def behaviour(self) -> str:
        return self._general.behaviour

    @behaviour.setter
    def behaviour(self, wanted: str) -> None:
        self._general.behaviour = wanted

    def other(self, request: httpx2.Request) -> httpx2.Response:
        return self._general(request)
