"""The only route from a model's tool request to code that runs.

A request must pass every check before anything runs. Reads run at once. A
write is only turned into a proposal: it is sent by its ``ToolWriter``, which
``approved_writer`` hands out for one exact action that the owner approved.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import ValidationError

from praxis.runtime.rules import (
    ActionRejected,
    describe_errors,
    role_definition,
)
from praxis.runtime.state import (
    ProposedAction,
    RunFailure,
    RunState,
    ToolScope,
)
from praxis.workflow.config import (
    WorkflowConfig,
    config_sha256,
    requires_owner_approval,
)
from praxis.workflow.fields import validate_payload
from praxis.workflow.messages import CallToolAction
from praxis.workflow.tools import ToolCatalog, ToolDeclaration

MAX_RESULT_CHARS = 24_000
# In one run, whatever became of them. No workflow or model can raise it.
MAX_WRITE_REQUESTS = 3

# Receives validated arguments and the seconds it may take. Returns JSON data.
ToolHandler = Callable[[dict[str, Any], float], dict[str, Any]]


class ToolError(Exception):
    """A handler could not produce a result.

    ``code`` and ``message`` are shown to the model and stored, so they must
    be written by us, never copied from an external response. ``fatal`` means
    the model cannot do anything about it, so the run ends.
    """

    def __init__(self, code: str, message: str, *, fatal: bool = False) -> None:
        self.code = code
        self.message = message
        self.fatal = fatal
        super().__init__(f"{code}: {message}")


class ToolBlocked(Exception):
    """The request must end the run. Nothing was executed."""

    def __init__(self, failure: RunFailure) -> None:
        self.failure = failure
        super().__init__(failure.message)


class ToolWriter(Protocol):
    """The code behind one write tool."""

    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """The arguments in one fixed form. ``ToolError`` if not allowed."""
        ...

    def present(
        self, arguments: dict[str, Any], action_id: str
    ) -> dict[str, Any]:
        """Exactly what will be sent, for the owner to see."""
        ...

    def write(self, action: ProposedAction, seconds: float) -> None:
        """Send it, once. ``ToolError`` means it certainly had no effect. Any
        other exception means that nobody knows.
        """
        ...

    def find(
        self, action: ProposedAction, seconds: float
    ) -> dict[str, Any] | None:
        """Read the effect back, or ``None`` if it is not there. Only reads."""
        ...


@dataclass(frozen=True)
class ProposedWrite:
    """A permitted request for a write. It cannot be executed."""

    tool_id: str
    arguments: dict[str, Any]
    _writer: ToolWriter = field(repr=False)

    def present(self, action_id: str) -> dict[str, Any]:
        return self._writer.present(self.arguments, action_id)


@dataclass(frozen=True)
class AuthorizedCall:
    """A request that passed every check. Made only by the dispatcher."""

    tool_id: str
    arguments: dict[str, Any]
    _handler: ToolHandler = field(repr=False)

    def execute(self, seconds: float) -> dict[str, Any]:
        """Run the handler. Raises ``ToolError``."""
        result = self._handler(dict(self.arguments), seconds)
        # A backstop: handlers bound and clean their own results.
        try:
            text = json.dumps(result, ensure_ascii=False, allow_nan=False)
            text.encode()  # lone surrogates cannot be stored or sent
        except (TypeError, ValueError):
            raise ToolError(
                "unusable_result", "the tool returned unusable data"
            ) from None
        if len(text) > MAX_RESULT_CHARS:
            raise ToolError(
                "result_too_large", "the tool returned too much data"
            )
        return result


def result_chars(result: dict[str, Any]) -> int:
    return len(json.dumps(result, ensure_ascii=False))


class ToolDispatcher:
    """Holds the catalog, the handlers and one scope set by the server."""

    def __init__(
        self,
        catalog: ToolCatalog,
        handlers: Mapping[str, ToolHandler],
        scope: ToolScope,
        writers: Mapping[str, ToolWriter] | None = None,
    ) -> None:
        for tool_id in handlers:
            if tool_id not in catalog:
                raise ValueError(f"handler for unregistered tool: {tool_id}")
            tool = catalog.get(tool_id)
            if tool.effect != "read" or tool.requires_approval:
                raise ValueError(
                    f"{tool_id} writes or needs approval; no handler is allowed"
                )
        for tool_id in writers or {}:
            if tool_id not in catalog or catalog.get(tool_id).effect != "write":
                raise ValueError(f"not a registered write tool: {tool_id}")
        self.catalog = catalog
        self.scope = scope
        self._handlers = dict(handlers)
        self._writers = dict(writers or {})

    def offered(self, state: RunState) -> tuple[ToolDeclaration, ...]:
        """Tools the current role may be told about.

        Stable within a step, because a provider may refuse a conversation
        whose tool list changed. So the call limit is judged as it stood when
        the step began.
        """
        this_step = sum(
            call.step == state.usage.steps for call in state.tool_calls
        )
        before = state.usage.tool_calls - this_step
        if before >= state.config.limits.max_tool_calls:
            return ()
        role = role_definition(state.config, state.current_role)
        return tuple(
            self.catalog.get(tool_id)
            for tool_id in role.tools
            if self._runnable(state.config, tool_id)
        )

    def authorize(
        self, state: RunState, action: CallToolAction
    ) -> AuthorizedCall | ProposedWrite:
        """Apply every check, in order, without running anything.

        Raises ``ActionRejected`` if the role may correct itself, or
        ``ToolBlocked`` if the run must end.
        """
        config, tool_id = state.config, action.tool_id
        role = role_definition(config, state.current_role)
        if (
            tool_id not in self.catalog
            or tool_id not in config.allowed_tools
            or tool_id not in role.tools
        ):
            names = ", ".join(tool.id for tool in self.offered(state))
            raise ActionRejected(
                "tool_not_allowed",
                f"{role.id} may not use that tool; available: "
                f"{names or 'none'}",
            )

        if not self._runnable(config, tool_id):
            raise ToolBlocked(
                RunFailure(
                    code="approval_unavailable",
                    message=f"{tool_id} writes or needs owner approval, which "
                    "this server does not offer for it; nothing was run",
                )
            )

        try:
            arguments = validate_payload(
                self.catalog.get(tool_id).parameters, action.arguments
            )
        except ValidationError as error:
            raise ActionRejected(
                "invalid_arguments", describe_errors(error)
            ) from None

        if state.tool_scope != self.scope:
            raise ToolBlocked(
                RunFailure(
                    code="scope_violation",
                    message="this run is pinned to a different tool scope; "
                    "nothing was run",
                )
            )

        maximum = config.limits.max_tool_calls
        if state.usage.tool_calls >= maximum:
            raise ToolBlocked(
                RunFailure(
                    code="limit_exceeded",
                    message=f"max_tool_calls ({maximum}) does not allow "
                    "another tool call",
                    limit="max_tool_calls",
                )
            )
        if tool_id in self._writers:
            return self._proposal(state, tool_id, arguments)
        handler = self._handler(state, tool_id)
        return AuthorizedCall(tool_id, arguments, handler)

    def _proposal(
        self, state: RunState, tool_id: str, arguments: dict[str, Any]
    ) -> ProposedWrite:
        asked = sum(call.action_id is not None for call in state.tool_calls)
        if asked >= MAX_WRITE_REQUESTS:
            raise ActionRejected(
                "action_declined",
                f"a run may ask for at most {MAX_WRITE_REQUESTS} changes; go "
                "on without this one and report that it was not done",
            )
        writer = self._writers[tool_id]
        try:
            arguments = writer.check(arguments)
        except ToolError as error:
            raise ActionRejected("invalid_arguments", error.message) from None
        earlier = {
            call.status
            for call in state.tool_calls
            if (call.tool_id, call.arguments) == (tool_id, arguments)
        }
        if "rejected" in earlier:
            raise ActionRejected(
                "action_declined",
                "the owner already rejected this exact action in this run",
            )
        if "not_observed" in earlier:
            raise ActionRejected(
                "action_declined",
                "this exact action was already sent in this run and may still "
                "have happened; it cannot be proposed again",
            )
        return ProposedWrite(tool_id, arguments, writer)

    def approved_writer(self, state: RunState) -> ToolWriter:
        """Check everything again, right before an approved write is sent.

        Raises ``ToolBlocked``. That the approval exists, is unused and has not
        expired is checked by the store, in the step that uses it up.
        """
        pending = state.pending
        action = pending.action
        config, tool_id = state.config, action.tool_id
        record = next(
            (c for c in state.tool_calls if c.action_id == action.action_id),
            None,
        )
        permitted = (
            pending.status == "approved"
            and record is not None
            and record.status == "proposed"
            and record.tool_id == tool_id
            and record.id == action.tool_call_id
            and action.run_id == state.run_id
            and action.config_sha256 == config_sha256(config)
            and action.role == state.current_role
            and action.step == state.usage.steps
            and tool_id in self.catalog
            and tool_id in config.allowed_tools
            and tool_id in role_definition(config, action.role).tools
            and tool_id in self._writers
            and requires_owner_approval(config, self.catalog, tool_id)
        )
        if not permitted:
            raise _invalid_approval("the action is no longer permitted")
        if not action.scope == state.tool_scope == self.scope:
            raise ToolBlocked(
                RunFailure(
                    code="scope_violation",
                    message="the action was approved for a different tool "
                    "scope; nothing was written",
                )
            )
        writer = self._writers[tool_id]
        try:
            asked = validate_payload(
                self.catalog.get(tool_id).parameters, record.arguments
            )
            exact = writer.present(writer.check(asked), action.action_id)
        except (ValidationError, ToolError):
            raise _invalid_approval("its arguments are not allowed") from None
        if exact != action.arguments:
            raise _invalid_approval("its arguments would now be different")
        return writer

    def writer_for(self, action: ProposedAction) -> ToolWriter | None:
        """For looking at an uncertain write. ``None`` if out of scope."""
        if action.scope != self.scope:
            return None
        return self._writers.get(action.tool_id)

    def _handler(self, state: RunState, tool_id: str) -> ToolHandler:
        return self._handlers[tool_id]

    def _runnable(self, config: WorkflowConfig, tool_id: str) -> bool:
        if tool_id in self._writers:
            return True  # as a proposal; approval is always required
        return (
            tool_id in self._handlers
            and self.catalog.get(tool_id).effect == "read"
            and not requires_owner_approval(config, self.catalog, tool_id)
        )


def _invalid_approval(why: str) -> ToolBlocked:
    return ToolBlocked(
        RunFailure(
            code="approval_invalid", message=f"{why}; nothing was written"
        )
    )
