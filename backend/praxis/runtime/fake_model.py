"""A scripted stand-in for a language model, for tests and development.

It does no reasoning. A run that uses it demonstrates the runtime, not AI.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from praxis.runtime.model import ModelRequest, ModelResponse
from praxis.runtime.state import ModelPin, OpenModelCall

# A raw output, an error to raise, or a function that builds the raw output
# (or a full ModelResponse) from the request it was actually given.
Reply = Any | Exception | Callable[[ModelRequest], Any]


class FakeModel:
    """Gives each role its replies in order and records every request."""

    def __init__(
        self,
        replies: Mapping[str, Sequence[Reply]],
        *,
        input_tokens: int = 100,
        output_tokens: int = 20,
        name: str = "scripted",
    ) -> None:
        self.pin = ModelPin(provider="fake", model=name)
        self._replies = {role: list(items) for role, items in replies.items()}
        self._tokens = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
        self.requests: list[ModelRequest] = []

    def estimate(self, request: ModelRequest) -> OpenModelCall:
        return OpenModelCall(
            max_tokens=sum(self._tokens.values()), max_seconds=1.0
        )

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        remaining = self._replies.get(request.role.id)
        if not remaining:
            # Not a ModelError: a wrong script must not look like an outage.
            raise RuntimeError(f"no scripted reply left for {request.role.id}")
        reply = remaining.pop(0)
        if isinstance(reply, Exception):
            raise reply
        output = reply(request) if callable(reply) else reply
        if isinstance(output, ModelResponse):
            return output
        return ModelResponse(output=output, **self._tokens)
