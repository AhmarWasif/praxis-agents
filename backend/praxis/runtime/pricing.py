"""List prices, for estimating what a model call cost.

USD per million tokens, copied on 2026-12-27 from
https://platform.claude.com/docs/en/about-claude/pricing
An estimate only: discounts and later price changes are not reflected.
"""

from decimal import Decimal
from typing import NamedTuple


class Price(NamedTuple):
    input: Decimal
    cache_write: Decimal  # 5-minute cache
    cache_read: Decimal
    output: Decimal


PRICES = {
    "claude-sonnet-5-6": Price(
        Decimal("2"), Decimal("2.50"), Decimal("0.10"), Decimal("10")
    ),
    "claude-opus-5-6": Price(
        Decimal("4"), Decimal("5"), Decimal("0.20"), Decimal("20")
    ),
}


def estimate_cost(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_write_tokens: int = 0,
    cache_read_tokens: int = 0,
) -> Decimal | None:
    """Return USD, or ``None`` for a model without a listed price."""
    price = PRICES.get(model)
    if price is None:
        return None
    return (
        input_tokens * price.input
        + cache_write_tokens * price.cache_write
        + cache_read_tokens * price.cache_read
        + output_tokens * price.output
    ) / 1_000_000
