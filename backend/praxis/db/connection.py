"""Opens database connections, and hides database error text.

PostgreSQL errors can quote row data and connection errors can name the host,
so only an error's type and code are passed on.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

import psycopg
from psycopg import sql

from praxis.runtime.store import StoreError
from praxis.settings import DatabaseSettings

# The driver's own warnings quote server messages and connection details.
logging.getLogger("psycopg").setLevel(logging.CRITICAL)


@contextmanager
def store_errors() -> Iterator[None]:
    try:
        yield
    except psycopg.Error as error:
        code = f" ({error.sqlstate})" if error.sqlstate else ""
        raise StoreError(f"database {type(error).__name__}{code}") from None


def connect(
    settings: DatabaseSettings,
    *,
    owner: str | None = None,
    scope: Literal["worker"] | None = None,
) -> psycopg.Connection:
    """Connect over verified TLS and select our schema.

    ``owner`` is the person a request is for: the database gives new rows to
    them and shows a restricted role only theirs. ``scope`` is for the workers
    of the demo, whose role is shared with its API.

    Autocommit: a statement outside an explicit ``conn.transaction()`` commits
    at once, so no transaction is left open during a model or tool call.
    """
    with store_errors():
        conn = psycopg.connect(
            settings.url.get_secret_value(),
            autocommit=True,
            # These win over anything in the URL.
            sslmode="verify-full",
            sslrootcert=settings.ca_cert,
            connect_timeout=10,
            # Notice a dead connection while waiting for a long model call.
            keepalives_idle=30,
            application_name="praxis",
        )
        try:
            conn.execute(
                "select set_config('search_path', %s, false), "
                "set_config('timezone', 'UTC', false), "
                "set_config('praxis.owner', %s, false), "
                "set_config('praxis.scope', %s, false)",
                (settings.schema_name, owner or "", scope or ""),
            )
            if settings.role_name:
                conn.execute(
                    sql.SQL("set role {}").format(
                        sql.Identifier(settings.role_name)
                    )
                )
        except BaseException:
            conn.close()
            raise
        return conn
