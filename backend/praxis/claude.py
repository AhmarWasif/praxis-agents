"""One request to Anthropic's Messages API, safely. Shared by every caller.

It fixes where the key is sent, makes exactly one HTTP request per call, turns
errors into ``ModelError`` and reads usage and cost. It knows nothing about
roles, workflows or prompts: those belong to the callers.
"""

import json
import math
from typing import Any

import anthropic
import httpx2
from anthropic.types import Message

from praxis.runtime.model import ModelError, TokenBudgetTooSmall
from praxis.runtime.pricing import estimate_cost
from praxis.runtime.state import ModelPin, OpenModelCall
from praxis.settings import ModelOptions, ModelSettings

API_URL = "https://api.anthropic.com"
MIN_OUTPUT_TOKENS = 1_024

# Models known to accept a request to leave thinking text out of the reply.
_CAN_OMIT_THINKING = ("claude-sonnet-5-6", "claude-opus-5-6")

# 429 errors that another attempt cannot fix.
_SPEND_LIMITS = (
    anthropic.EnforcedSpendLimitReachedError,
    anthropic.ContractSpendLimitReachedError,
)


def model_pin(options: ModelOptions) -> ModelPin:
    """What a run is pinned to. Needs no key, so the API can use it."""
    return ModelPin(
        provider="anthropic",
        model=options.model,
        effort=options.effort,
        max_output_tokens=options.max_output_tokens,
        timeout_seconds=options.timeout_seconds,
    )


class ClaudeClient:
    def __init__(
        self,
        settings: ModelSettings,
        *,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._client = anthropic.Anthropic(
            api_key=settings.api_key.get_secret_value(),
            # Fixed, so that a stray variable cannot send the key elsewhere.
            base_url=API_URL,
            # The SDK would otherwise retry twice inside one counted call.
            max_retries=0,
            open_telemetry=False,
            # A followed redirect would be a second, uncounted request.
            http_client=anthropic.DefaultHttpxClient(
                follow_redirects=False, transport=transport
            ),
        )

    @property
    def pin(self) -> ModelPin:
        return model_pin(self._settings)

    def body(
        self,
        system: str,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        """A request whose reply must be JSON in the given schema."""
        settings = self._settings
        body: dict[str, Any] = {
            "model": settings.model,
            "system": system,
            "messages": messages,
            "output_config": {
                "effort": settings.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
        }
        if settings.model in _CAN_OMIT_THINKING:
            body["thinking"] = {"type": "adaptive", "display": "omitted"}
        return body

    def estimate(
        self,
        body: dict[str, Any],
        *,
        remaining_tokens: int,
        remaining_seconds: float,
    ) -> OpenModelCall:
        """A high estimate of what ``send`` may use. Sends nothing."""
        output = self._output_cap(body, remaining_tokens)
        if output < MIN_OUTPUT_TOKENS:
            return OpenModelCall(max_tokens=0, max_seconds=0)  # not sent
        return OpenModelCall(
            max_tokens=_estimate_tokens(body) + output,
            max_seconds=self._timeout(remaining_seconds),
        )

    def send(
        self,
        body: dict[str, Any],
        *,
        remaining_tokens: int,
        remaining_seconds: float,
    ) -> Message:
        """Make one request. Raises ``ModelError`` if it fails."""
        # Best-effort safeguards, not a guaranteed ceiling: the input size is
        # an estimate, and the timeout applies to each network operation.
        max_tokens = self._output_cap(body, remaining_tokens)
        if max_tokens < MIN_OUTPUT_TOKENS:
            raise TokenBudgetTooSmall()
        timeout = self._timeout(remaining_seconds)
        try:
            message = self._client.messages.create(
                **body, max_tokens=max_tokens, timeout=timeout
            )
        except anthropic.APIConnectionError as error:  # includes timeouts
            # The request may have been processed although no reply arrived.
            raise ModelError(
                kind=type(error).__name__, retryable=True, may_be_billed=True
            ) from None
        except anthropic.APIStatusError as error:
            raise _status_error(error) from None
        except (anthropic.AnthropicError, ValueError) as error:
            raise ModelError(
                kind=type(error).__name__, may_be_billed=True
            ) from None
        if not isinstance(message, Message):
            raise ModelError(kind="UnexpectedResponse", may_be_billed=True)
        return message

    def _output_cap(self, body: dict[str, Any], remaining_tokens: int) -> int:
        room = remaining_tokens - _estimate_tokens(body)
        return min(self._settings.max_output_tokens, room)

    def _timeout(self, remaining_seconds: float) -> float:
        return min(self._settings.timeout_seconds, remaining_seconds)


# --- Reading a reply -----------------------------------------------------------


def measured(message: Message) -> dict[str, Any]:
    """Usage, estimated cost and IDs, named as in ``ModelResponse``."""
    usage = message.usage
    written = usage.cache_creation_input_tokens or 0
    read = usage.cache_read_input_tokens or 0
    return {
        "input_tokens": usage.input_tokens + written + read,
        "output_tokens": usage.output_tokens,
        "model": message.model,
        "request_id": message._request_id,
        "cost_usd": estimate_cost(
            message.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_write_tokens=written,
            cache_read_tokens=read,
        ),
    }


def early_stop(message: Message) -> str | None:
    """Why the reply must be discarded whole, if it was refused or cut off."""
    if message.stop_reason == "refusal":
        return "refused"
    if message.stop_reason in ("max_tokens", "model_context_window_exceeded"):
        return "truncated"
    return None


def continuation(message: Message) -> str | None:
    """The reply as text to send back unchanged, or ``None`` if it cannot be."""
    content = message.to_dict(mode="json")["content"]
    try:
        to_json(content).encode()
    except UnicodeEncodeError:
        return None
    return json.dumps(content)


def to_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _estimate_tokens(body: dict[str, Any]) -> int:
    """A deliberately high guess: 3 bytes per token, plus hidden prompts."""
    return len(to_json(body).encode()) // 3 + 600


def _status_error(error: anthropic.APIStatusError) -> ModelError:
    """Same retry rules as the SDK, whose own retries are switched off."""
    headers = error.response.headers
    advice = headers.get("x-should-retry")
    if isinstance(error, _SPEND_LIMITS):
        retryable = False
    elif advice in ("true", "false"):
        retryable = advice == "true"
    else:
        status = error.status_code
        retryable = status in (408, 409, 429) or status >= 500
    return ModelError(
        kind=type(error).__name__,
        retryable=retryable,
        retry_after=_seconds(headers.get("retry-after")),
    )


def _seconds(value: str | None) -> float | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None
