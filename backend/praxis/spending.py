"""No paid call without room for it in the daily and the monthly limit.

``Metered`` stands around a model. Before every call it reserves the most the
call can cost; afterwards it settles what it did cost. If the program dies in
between, or nobody can tell whether a lost call was billed, the reservation
stays and counts in full.

For an operator, from backend/:

    python -m praxis.spending          what was spent, and the limits
    python -m praxis.spending pause    no paid call from the next one on
    python -m praxis.spending resume
"""

import argparse
from collections.abc import Callable
from decimal import ROUND_UP, Decimal
from typing import Any, Protocol

from praxis.db.connection import connect
from praxis.db.spending import PostgresSpending, Purpose, Spent
from praxis.runtime.model import ModelError, ModelResponse, TokenBudgetTooSmall
from praxis.runtime.pricing import PRICES
from praxis.runtime.state import ModelPin, OpenModelCall
from praxis.settings import SpendingLimits, database_settings, spending_limits

_CENT_FRACTION = Decimal("0.000001")


class SpendingRefused(ModelError):
    """Nothing was sent. Another attempt would be refused as well."""

    def __init__(self) -> None:
        super().__init__(kind="spending_limit")


class Book(Protocol):
    def reserve(
        self, purpose: Purpose, model: str, usd: Decimal, limits: SpendingLimits
    ) -> int | None: ...

    def settle(self, number: int, usd: Decimal) -> None: ...


class Metered:
    """A ``Model`` or a ``DesignModel`` around another one."""

    def __init__(
        self, model: Any, book: Book, purpose: Purpose, limits: SpendingLimits
    ) -> None:
        self._model, self._book = model, book
        self._purpose, self._limits = purpose, limits
        # Refuses to start with a model whose price is unknown.
        self._price = highest_price(model.pin.model)

    @property
    def pin(self) -> ModelPin:
        return self._model.pin

    def estimate(self, request: Any) -> OpenModelCall:
        return self._model.estimate(request)

    def complete(self, request: Any) -> ModelResponse:
        tokens = self._model.estimate(request).max_tokens
        if tokens == 0:
            raise TokenBudgetTooSmall()  # as the model itself would
        most = (tokens * self._price / 1_000_000).quantize(
            _CENT_FRACTION, ROUND_UP
        )
        number = self._book.reserve(
            self._purpose, self.pin.model, most, self._limits
        )
        if number is None:
            raise SpendingRefused()
        try:
            reply = self._model.complete(request)
        except ModelError as error:
            if not error.may_be_billed:
                self._book.settle(number, Decimal(0))
            raise
        if reply.cost_usd is not None:
            self._book.settle(number, reply.cost_usd)
        return reply


def highest_price(model: str) -> Decimal:
    """USD per million tokens of the dearest kind. All tokens count at it."""
    if model not in PRICES:
        raise ValueError(f"no price is known for {model}")
    return max(PRICES[model])


def _text(spent: Spent, limits: SpendingLimits) -> str:
    return (
        f"today {spent.today_usd:.4f} of {limits.daily_usd} USD, "
        f"this month {spent.month_usd:.4f} of {limits.monthly_usd} USD"
        + (", PAUSED" if spent.paused else "")
    )


def main(
    arguments: list[str] | None = None, show: Callable[[str], None] = print
) -> None:
    parser = argparse.ArgumentParser(description="What Claude has cost.")
    parser.add_argument(
        "command", nargs="?", choices=["show", "pause", "resume"], default="show"
    )
    command = parser.parse_args(arguments).command
    with connect(database_settings()) as conn:
        book = PostgresSpending(conn)
        if command != "show":
            book.set_paused(command == "pause")
        show(_text(book.spent(), spending_limits()))


if __name__ == "__main__":
    main()
