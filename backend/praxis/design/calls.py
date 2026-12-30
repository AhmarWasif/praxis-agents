"""Asks a model for structured data until code accepts it, within a budget.

One loop serves every design step. It never repairs or invents a reply: it
returns one that passed every check, or raises ``DesignFailed``.
"""

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from praxis.design.issues import DesignIssues, Issue, structure_issues
from praxis.runtime.model import ModelError, ModelResponse, TokenBudgetTooSmall
from praxis.runtime.state import ModelPin, OpenModelCall, Usage
from praxis.workflow.config import NonNegativeInt, PositiveInt
from praxis.workflow.fields import ContractModel

MAX_PROBLEMS = 10  # told to the model at once
MAX_PROBLEM_CHARS = 300
# Shorter than the time after which a silent worker counts as quiet.
MAX_WAIT_SECONDS = 300


class DesignBudget(ContractModel):
    """For one step, such as extracting a brief. Placeholders for now.

    Checked before each call, so one call can go past the token or time limit.
    """

    max_calls: PositiveInt = 3  # includes retries after provider errors
    max_total_tokens: PositiveInt = 200_000
    max_seconds: PositiveInt = 900


@dataclass(frozen=True)
class DesignTurn:
    """An earlier reply that was refused, and what was wrong with it."""

    continuation: str | None = field(repr=False)
    problems: tuple[str, ...]


@dataclass(frozen=True)
class DesignRequest:
    """``data`` is untrusted: it holds documents, or text derived from them."""

    instructions: str
    data: Mapping[str, Any]
    reply_type: type[BaseModel]
    turns: tuple[DesignTurn, ...]  # oldest first; only ever grows
    remaining_tokens: int
    remaining_seconds: float


class DesignModel(Protocol):
    @property
    def pin(self) -> ModelPin: ...

    def estimate(self, request: DesignRequest) -> OpenModelCall:
        """A high estimate of what this call may use. Sends nothing."""
        ...

    def complete(self, request: DesignRequest) -> ModelResponse:
        """Make at most one provider request. Raises ``ModelError``."""
        ...


class Attempt(ContractModel):
    """One model call. Holds codes and figures, never any text."""

    outcome: Literal["accepted", "rejected", "discarded", "error"]
    # Issue codes, why a reply was discarded, or the kind of error.
    reasons: tuple[str, ...] = ()
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    cost_usd: Decimal | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class DesignResult[T]:
    value: T
    model_pin: ModelPin
    usage: Usage
    attempts: tuple[Attempt, ...]


class DesignFailed(Exception):
    """No acceptable reply. Its text is safe to log."""

    def __init__(
        self,
        code: Literal[
            "reply_rejected", "refused", "limit_exceeded", "model_error"
        ],
        *,
        usage: Usage,
        attempts: tuple[Attempt, ...],
        issues: tuple[Issue, ...],
    ) -> None:
        self.code = code
        self.usage = usage
        self.attempts = attempts
        self.issues = issues  # of the last refused reply; may quote the model
        reasons = attempts[-1].reasons if attempts else ()
        super().__init__(
            f"{code} after {len(attempts)} calls"
            + (f" ({', '.join(dict.fromkeys(reasons))})" if reasons else "")
        )


def call_until_valid[D: BaseModel, T](
    model: DesignModel,
    *,
    instructions: str,
    data: Mapping[str, Any],
    reply_type: type[D],
    accept: Callable[[D], T],
    budget: DesignBudget,
    max_replies: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> DesignResult[T]:
    """``accept`` turns a well-formed reply into the result, or raises
    ``DesignIssues``. An accepted reply counts even if it overspent: it has
    been paid for, and no further call follows. ``max_replies`` limits complete
    replies; a provider error or a discarded reply is only a call.
    """
    usage, attempts = Usage(), []
    turns: tuple[DesignTurn, ...] = ()
    issues: tuple[Issue, ...] = ()
    provider_errors = 0

    def failed(code: str) -> DesignFailed:
        return DesignFailed(
            code, usage=usage, attempts=tuple(attempts), issues=issues
        )

    while True:
        remaining_tokens = budget.max_total_tokens - usage.total_tokens
        remaining_seconds = budget.max_seconds - usage.total_seconds
        if usage.model_calls >= budget.max_calls:
            # Say what the last call ran into, rather than only "no calls left".
            last = attempts[-1].outcome
            raise failed("model_error" if last == "error" else "reply_rejected")
        if max_replies is not None and count_replies(attempts) >= max_replies:
            raise failed("reply_rejected")
        if remaining_tokens <= 0 or remaining_seconds <= 0:
            raise failed("limit_exceeded")
        request = DesignRequest(
            instructions=instructions,
            data=data,
            reply_type=reply_type,
            turns=turns,
            remaining_tokens=remaining_tokens,
            remaining_seconds=remaining_seconds,
        )
        estimate = model.estimate(request)
        started = clock()
        try:
            response = model.complete(request)
        except TokenBudgetTooSmall:
            raise failed("limit_exceeded") from None  # nothing was sent
        except ModelError as error:
            usage = _add_failed_call(usage, error, estimate, clock() - started)
            attempts.append(Attempt(outcome="error", reasons=(error.kind,)))
            if not error.retryable:
                raise failed("model_error") from None
            if usage.model_calls < budget.max_calls:
                delay = error.retry_after
                if delay is None:
                    delay = float(2**provider_errors)
                if delay >= budget.max_seconds - usage.total_seconds:
                    raise failed("limit_exceeded") from None
                if delay > MAX_WAIT_SECONDS:
                    raise failed("model_error") from None
                usage = _add(usage, active_seconds=delay)
                sleep(delay)
            provider_errors += 1
            continue

        usage = _add_reply(usage, response, clock() - started)
        about = {
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "cost_usd": response.cost_usd,
            "request_id": response.request_id,
        }
        if response.stop != "complete":
            attempts.append(
                Attempt(outcome="discarded", reasons=(response.stop,), **about)
            )
            if response.stop == "refused":
                raise failed("refused")
            continue  # the same request again: the reply is not kept

        try:
            value = accept(_parse(reply_type, response.output))
        except (DesignIssues, ValidationError) as error:
            # A ValidationError: the parts were fine, but not the whole.
            issues = (
                error.issues
                if isinstance(error, DesignIssues)
                else tuple(structure_issues(error))
            )
            attempts.append(
                Attempt(
                    outcome="rejected",
                    reasons=tuple(issue.code for issue in issues),
                    **about,
                )
            )
            turn = DesignTurn(response.continuation, _problems(issues))
            turns = (*turns, turn)
            continue
        attempts.append(Attempt(outcome="accepted", **about))
        return DesignResult(value, model.pin, usage, tuple(attempts))


def count_replies(attempts: Iterable[Attempt]) -> int:
    """Complete replies, whether they were accepted or not."""
    return sum(a.outcome in ("accepted", "rejected") for a in attempts)


def _parse[D: BaseModel](reply_type: type[D], output: object) -> D:
    """The API is asked for this shape, but does not enforce all of it."""
    try:
        reply = reply_type.model_validate(output)
        reply.model_dump_json().encode()
    except ValidationError as error:
        raise DesignIssues(structure_issues(error)) from None
    except ValueError:  # text that cannot be stored, such as half a character
        message = "contains text that cannot be stored"
        raise DesignIssues(
            [Issue(code="invalid_structure", path="(root)", message=message)]
        ) from None
    return reply


def _problems(issues: tuple[Issue, ...]) -> tuple[str, ...]:
    shown = [
        f"{i.code} at {i.path}: {i.message}"[:MAX_PROBLEM_CHARS]
        for i in issues[:MAX_PROBLEMS]
    ]
    if hidden := len(issues) - len(shown):
        shown.append(f"and {hidden} more")
    return tuple(shown)


def _add(usage: Usage, **amounts: Any) -> Usage:
    return usage.model_copy(
        update={
            name: getattr(usage, name) + amount
            for name, amount in amounts.items()
        }
    )


def add_usage(first: Usage, second: Usage) -> Usage:
    return _add(first, **dict(second))


def _add_reply(usage: Usage, response: ModelResponse, seconds: float) -> Usage:
    known = response.cost_usd is not None
    return _add(
        usage,
        model_calls=1,
        input_tokens=response.input_tokens,
        output_tokens=response.output_tokens,
        active_seconds=seconds,
        cost_usd=response.cost_usd if known else Decimal(0),
        unpriced_calls=0 if known else 1,
    )


def _add_failed_call(
    usage: Usage, error: ModelError, estimate: OpenModelCall, seconds: float
) -> Usage:
    """A lost reply may still be billed, so it counts at its estimate."""
    usage = _add(usage, model_calls=1, active_seconds=seconds)
    if not error.may_be_billed:
        return usage
    return _add(
        usage,
        unmeasured_calls=1,
        unpriced_calls=1,
        assumed_tokens=estimate.max_tokens,
    )
