"""Stops a run the way a killed process does.

``Killed`` is not an ``Exception``, so the engine cannot catch it and tidy up:
the store is left exactly as it was last saved.
"""

from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.tools.dispatcher import ToolDispatcher
from tests.tools.scripts import sandbox, triage_replies


class Killed(BaseException):
    pass


def killed(*_):
    raise Killed


class CountingTools(ToolDispatcher):
    """Sandbox tools that record every call that really reaches a handler."""

    def __init__(self, *, die_in: str | None = None) -> None:
        inner = sandbox()
        self.calls: list[str] = []

        def wrap(tool_id, handler):
            def handle(arguments, seconds):
                self.calls.append(tool_id)
                return (
                    killed()
                    if tool_id == die_in
                    else handler(arguments, seconds)
                )

            return handle

        handlers = {k: wrap(k, h) for k, h in inner._handlers.items()}
        super().__init__(inner.catalog, handlers, inner.scope)


def model_dying_at(call: int) -> FakeModel:
    """The sequential triage script, killed during the investigator's Nth
    model call (counted from 1).
    """
    replies = triage_replies()
    replies["investigator"][call - 1] = killed
    return FakeModel(replies)


def model_from(call: int) -> FakeModel:
    """The rest of the script, starting at the investigator's Nth call."""
    replies = triage_replies()
    replies["investigator"] = replies["investigator"][call - 1 :]
    return FakeModel(replies)


def run_until_killed(engine: Engine, run_id: str) -> None:
    try:
        engine.run(run_id)
    except Killed:
        return
    raise AssertionError("the run was not killed")
