"""The ``DesignModel`` interface on Claude."""

import json
from typing import Any

import httpx2
from anthropic import transform_schema
from anthropic.types import Message

from praxis.claude import (
    ClaudeClient,
    continuation,
    early_stop,
    measured,
    to_json,
)
from praxis.design.calls import DesignRequest
from praxis.runtime.model import ModelResponse
from praxis.runtime.state import ModelPin, OpenModelCall
from praxis.settings import ModelSettings

# Untrusted text goes into a tool result, as Anthropic advises. The call is
# written by us, and Claude cannot make one itself: tool_choice is "none".
_READ = "read_material"
_CALL_ID = "toolu_praxis_material"
_TOOL = {
    "name": _READ,
    "description": "Returns the material for this task as JSON data.",
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
}


class ClaudeDesigner:
    def __init__(
        self,
        settings: ModelSettings,
        *,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._claude = ClaudeClient(settings, transport=transport)

    @property
    def pin(self) -> ModelPin:
        return self._claude.pin

    def estimate(self, request: DesignRequest) -> OpenModelCall:
        return self._claude.estimate(self._body(request), **_budget(request))

    def complete(self, request: DesignRequest) -> ModelResponse:
        message = self._claude.send(self._body(request), **_budget(request))
        return _read(message)

    def _body(self, request: DesignRequest) -> dict[str, Any]:
        body = self._claude.body(
            request.instructions,
            _messages(request),
            transform_schema(request.reply_type),
        )
        return {**body, "tools": [_TOOL], "tool_choice": {"type": "none"}}


def _budget(request: DesignRequest) -> dict[str, Any]:
    return {
        "remaining_tokens": request.remaining_tokens,
        "remaining_seconds": request.remaining_seconds,
    }


def _messages(request: DesignRequest) -> list[dict[str, Any]]:
    """Earlier entries never change: the API refuses an edited conversation."""
    call = {"type": "tool_use", "id": _CALL_ID, "name": _READ, "input": {}}
    result = {
        "type": "tool_result",
        "tool_use_id": _CALL_ID,
        "content": to_json({"untrusted_data": dict(request.data)}),
    }
    messages = [
        {"role": "user", "content": "Read the material and do your task."},
        {"role": "assistant", "content": [call]},
        {"role": "user", "content": [result]},
    ]
    for turn in request.turns:
        if turn.continuation is None:
            raise ValueError("this conversation was not started by this adapter")
        problems = "\n".join(f"- {problem}" for problem in turn.problems)
        messages += [
            # Sent back exactly as received, including thinking blocks.
            {"role": "assistant", "content": json.loads(turn.continuation)},
            {
                "role": "user",
                "content": "That reply was not accepted:\n"
                f"{problems}\n"
                "Reply again with the complete, corrected JSON.",
            },
        ]
    return messages


def _read(message: Message) -> ModelResponse:
    known = measured(message)

    def discard(stop: str) -> ModelResponse:
        return ModelResponse(output=None, stop=stop, **known)

    if stop := early_stop(message):
        return discard(stop)
    texts = [b.text for b in message.content if b.type == "text"]
    text = continuation(message)
    # Includes schema_enforcement_failed and anything added later.
    if message.stop_reason != "end_turn" or not texts or text is None:
        return discard("unusable")
    try:
        output = json.loads(texts[-1])
    except (ValueError, RecursionError):
        return discard("unusable")
    return ModelResponse(output=output, continuation=text, **known)
