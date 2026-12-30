"""What Claude has cost so far, for the owner to see. Only reads."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from decimal import Decimal
from functools import partial
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends
from pydantic import ValidationError

from praxis.api.errors import NotConfigured
from praxis.api.owner import Access, Asked, owned_connection
from praxis.db.spending import PostgresSpending, Spent
from praxis.settings import (
    SpendingLimits,
    database_settings,
    spending_limits,
)
from praxis.workflow.fields import ContractModel

router = APIRouter()


class SpendingView(ContractModel):
    """Estimated from list prices. Days and months are in UTC."""

    today_usd: Decimal
    daily_limit_usd: Decimal
    month_usd: Decimal
    monthly_limit_usd: Decimal
    paused: bool


class SpendingBook(Protocol):
    def spent(self) -> Spent: ...


Opener = Callable[[], AbstractContextManager[SpendingBook]]


def spending_opener(asked: Asked) -> Opener:
    return partial(_open_store, asked)


@contextmanager
def _open_store(asked: Access = Access()) -> Iterator[SpendingBook]:
    try:
        settings = database_settings()
    except ValidationError:
        raise NotConfigured from None
    with owned_connection(settings, asked) as conn:
        yield PostgresSpending(conn)


def server_limits() -> SpendingLimits:
    try:
        return spending_limits()
    except ValidationError:
        raise NotConfigured from None


@router.get("/spending")
def get_spending(
    open_store: Annotated[Opener, Depends(spending_opener)],
    limits: Annotated[SpendingLimits, Depends(server_limits)],
) -> SpendingView:
    with open_store() as book:
        spent = book.spent()
    return SpendingView(
        today_usd=spent.today_usd,
        daily_limit_usd=limits.daily_usd,
        month_usd=spent.month_usd,
        monthly_limit_usd=limits.monthly_usd,
        paused=spent.paused,
    )
