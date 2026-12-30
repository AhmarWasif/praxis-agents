"""A spending limit that is checked before every single model call.

Each call is logged with the most it may cost before it is sent. If its reply is
lost, that amount counts as spent. The size of a request is estimated (high), so
this is a strict check and not a guarantee by the provider.
"""

from decimal import Decimal
from typing import Any

from benchmarks.design.ledger import Entry, Ledger
from praxis.runtime.model import ModelError, ModelResponse
from praxis.runtime.pricing import PRICES
from praxis.runtime.state import ModelPin, OpenModelCall
from praxis.settings import ModelOptions

LIMIT_USD = Decimal(2)  # of e2e; set by the owner, no command changes it


def at_most(options: ModelOptions, tokens: int) -> Decimal:
    """The dearest way to use this many tokens."""
    price = PRICES[options.model]
    output = min(options.max_output_tokens, tokens)
    rest = (tokens - output) * max(price.input, price.cache_write)
    return (output * price.output + rest) / 1_000_000


def spent(entries: tuple[Entry, ...]) -> Decimal:
    """Known costs, and the most for every call without a known cost."""
    calls: dict[int, Decimal] = {}
    for entry in entries:
        if entry.kind == "call":
            calls[entry.n] = Decimal(entry.data["at_most_usd"])
        elif entry.kind == "call_ended" and entry.data["cost_usd"] is not None:
            calls[entry.data["call"]] = Decimal(entry.data["cost_usd"])
    return sum(calls.values(), Decimal(0))


class Guarded:
    """A model or a designer that cannot be called past the limit."""

    def __init__(
        self,
        inner: Any,
        options: ModelOptions,
        ledger: Ledger,
        limit_usd: Decimal = LIMIT_USD,
    ) -> None:
        self._inner, self._options, self._ledger = inner, options, ledger
        self._limit = limit_usd

    @property
    def pin(self) -> ModelPin:
        return self._inner.pin

    def estimate(self, request: Any) -> OpenModelCall:
        return self._inner.estimate(request)

    def complete(self, request: Any) -> ModelResponse:
        price = at_most(self._options, self.estimate(request).max_tokens)
        before = spent(self._ledger.entries())
        figures = {"spent_usd": str(before), "at_most_usd": str(price)}
        if before + price > self._limit:
            self._ledger.add("not_admitted", **figures)
            raise ModelError(kind="BudgetReached")  # not tried again
        call = self._ledger.add("call", **figures).n
        cost, outcome = None, "lost"
        try:
            reply = self._inner.complete(request)
            cost, outcome = reply.cost_usd, reply.stop
            return reply
        except ModelError as error:
            outcome = error.kind
            if not error.may_be_billed:
                cost = Decimal(0)
            raise
        finally:
            self._ledger.add(
                "call_ended",
                call=call,
                outcome=outcome,
                cost_usd=None if cost is None else str(cost),
            )
