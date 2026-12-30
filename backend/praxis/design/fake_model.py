"""A scripted stand-in for the design model. It does no reasoning."""

from collections.abc import Callable
from typing import Any

from praxis.design.calls import DesignRequest
from praxis.runtime.model import ModelResponse
from praxis.runtime.state import ModelPin, OpenModelCall

# Raw output, a ModelResponse, an error to raise, or a function that builds
# one of the first two from the request it was given.
Reply = Any | ModelResponse | Exception | Callable[[DesignRequest], Any]


class FakeDesigner:
    """Gives its replies in order and records every request."""

    def __init__(self, *replies: Reply) -> None:
        self.pin = ModelPin(provider="fake", model="scripted-designer")
        self._replies = list(replies)
        self.requests: list[DesignRequest] = []

    def estimate(self, request: DesignRequest) -> OpenModelCall:
        return OpenModelCall(max_tokens=1_000, max_seconds=1.0)

    def complete(self, request: DesignRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._replies:
            # Not a ModelError: a wrong script must not look like an outage.
            raise RuntimeError("no scripted reply left")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = reply(request)
        if isinstance(reply, ModelResponse):
            return reply
        return ModelResponse(output=reply, input_tokens=100, output_tokens=20)
