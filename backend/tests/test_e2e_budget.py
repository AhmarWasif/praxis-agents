"""The spending limit of the end-to-end test."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from benchmarks.design.ledger import Ledger
from e2e.budget import LIMIT_USD, Guarded, at_most, spent
from praxis.runtime.model import ModelError
from praxis.runtime.state import OpenModelCall
from praxis.settings import ModelOptions

OPTIONS = ModelOptions(max_output_tokens=10_000)


class Paid:
    pin = "a pin"

    def __init__(self, cost="0.5", error=None, tokens=30_000):
        self.cost, self.error, self.tokens, self.sent = cost, error, tokens, 0

    def estimate(self, request):
        return OpenModelCall(max_tokens=self.tokens, max_seconds=1.0)

    def complete(self, request):
        self.sent += 1
        if self.error:
            raise self.error
        cost = None if self.cost is None else Decimal(self.cost)
        return SimpleNamespace(cost_usd=cost, stop="complete")


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path)


def test_the_most_a_call_can_cost() -> None:
    # 10,000 at the output price and 20,000 at the dearest input price.
    assert at_most(OPTIONS, 30_000) == Decimal("0.15")
    assert at_most(OPTIONS, 5_000) == Decimal("0.05")


def test_a_call_that_could_pass_the_limit_is_not_made(ledger) -> None:
    paid = Paid("0.5")
    guarded = Guarded(paid, OPTIONS, ledger)
    for _ in range(3):
        guarded.complete(None)
    paid.cost = "0.36"
    guarded.complete(None)  # 1.86 spent; the next may cost 0.15
    with pytest.raises(ModelError) as caught:
        guarded.complete(None)
    assert (caught.value.kind, caught.value.retryable) == ("BudgetReached", False)
    assert (paid.sent, spent(ledger.entries())) == (4, Decimal("1.86"))
    # Another object, as in another process, has the same limit.
    with pytest.raises(ModelError):
        Guarded(paid, OPTIONS, ledger).complete(None)
    assert paid.sent == 4
    assert LIMIT_USD == 2


@pytest.mark.parametrize(
    ("paid", "counted"),
    [
        (Paid(None), "0.15"),  # a reply without a known price
        (Paid(error=ModelError(may_be_billed=True)), "0.15"),
        (Paid(error=ModelError()), "0"),  # refused by the provider
        (Paid(error=RuntimeError()), "0.15"),
    ],
)
def test_an_unknown_cost_counts_in_full(ledger, paid, counted) -> None:
    try:
        Guarded(paid, OPTIONS, ledger).complete(None)
    except (ModelError, RuntimeError):
        pass
    assert spent(ledger.entries()) == Decimal(counted)


def test_a_call_whose_process_died_counts_in_full(ledger) -> None:
    ledger.add("call", at_most_usd="0.15", spent_usd="0")
    assert spent(ledger.entries()) == Decimal("0.15")
