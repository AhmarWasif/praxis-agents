"""What Claude has cost, and whether one more call may be made."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import psycopg

from praxis.db.connection import store_errors
from praxis.settings import SpendingLimits

Purpose = Literal["run", "design"]

_SPENT = (
    "select coalesce(sum(coalesce(actual_usd, reserved_usd)) filter "
    "(where created_at >= date_trunc('day', clock_timestamp())), 0), "
    "coalesce(sum(coalesce(actual_usd, reserved_usd)), 0), "
    "(select paused from spending_switch) from model_spending "
    # The connection's time zone is UTC, so days and months are too.
    "where created_at >= date_trunc('month', clock_timestamp())"
)


@dataclass(frozen=True)
class Spent:
    today_usd: Decimal
    month_usd: Decimal
    paused: bool

    def refuses(self, usd: Decimal, limits: SpendingLimits) -> bool:
        return (
            self.paused
            or self.today_usd + usd > limits.daily_usd
            or self.month_usd + usd > limits.monthly_usd
        )


class PostgresSpending:
    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def spent(self) -> Spent:
        """In this UTC day and month. An open call counts at its reservation."""
        with store_errors():
            return Spent(*self._conn.execute(_SPENT).fetchone())

    def reserve(
        self,
        purpose: Purpose,
        model: str,
        usd: Decimal,
        limits: SpendingLimits,
    ) -> int | None:
        """Commits before it returns. ``None``: refused, and nothing is saved.

        The lock makes two workers ask one after the other, so that both
        cannot use the same remaining amount.
        """
        with store_errors(), self._conn.transaction():
            self._conn.execute(
                "select pg_advisory_xact_lock(hashtextextended("
                "current_schema() || ' model_spending', 0))"
            )
            if self.spent().refuses(usd, limits):
                return None
            (number,) = self._conn.execute(
                "insert into model_spending (purpose, model, reserved_usd) "
                "values (%s, %s, %s) returning id",
                (purpose, model, usd),
            ).fetchone()
            return number

    def settle(self, number: int, usd: Decimal) -> None:
        with store_errors():
            self._conn.execute(
                "update model_spending set actual_usd = %s, "
                "settled_at = clock_timestamp() where id = %s",
                (usd, number),
            )

    def set_paused(self, paused: bool) -> None:
        """For an operator. The programs' own roles may not do this."""
        with store_errors():
            self._conn.execute(
                "update spending_switch set paused = %s, "
                "changed_at = clock_timestamp()",
                (paused,),
            )
