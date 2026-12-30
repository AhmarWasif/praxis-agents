"""The demo's own database schema: its guests, its limits, its daily cleaning.

Rows cannot be deleted one by one: the product forbids it, and the demo runs the
product unchanged. So once a day the whole schema is emptied and built again: at
the first request after 04:00 UTC, because this program may sleep in between.
"""

import hashlib
import re
import secrets
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta

import psycopg
from psycopg import sql
from starlette.datastructures import Headers

from praxis.api.access import Refused
from praxis.api.errors import Busy
from praxis.db.connection import connect, store_errors
from praxis.db.migrate import migrate
from praxis.db.rules import apply_rules
from praxis.settings import DatabaseSettings

GUEST_HEADER = "x-praxis-guest"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
# The only schemas this program will ever empty.
_OURS = re.compile(r"praxis_demo|praxis_test_[0-9a-f]{16}")

CLEANED_AT = time(4, tzinfo=UTC)
MAX_SESSIONS = 200  # a day, all guests together
MAX_BYTES = 100_000_000  # of the 500 MB that the owner's schema shares
MAX_WAITING_JOBS = 20

# For one session.
MAX_PROJECTS = 2
MAX_DESIGN_TASKS = 12
MAX_RUNS = 10
MAX_CHANGES = 150  # requests of any kind that change something


class Turnstile:
    """Many may be inside, or one who needs to be alone."""

    def __init__(self) -> None:
        self._change = threading.Condition()
        self._inside = 0
        self.closing = False

    @contextmanager
    def enter(self, wait: float | None = None) -> Iterator[None]:
        with self._change:
            if not self._change.wait_for(lambda: not self.closing, wait):
                raise Busy
            self._inside += 1
        try:
            yield
        finally:
            with self._change:
                self._inside -= 1
                self._change.notify_all()

    @contextmanager
    def alone(self) -> Iterator[None]:
        with self._change:
            self._change.wait_for(lambda: not self.closing)
            self.closing = True
            self._change.wait_for(lambda: self._inside == 0)
        try:
            yield
        finally:
            with self._change:
                self.closing = False
                self._change.notify_all()


def last_cleaning(now: datetime) -> datetime:
    """When the schema should last have been emptied."""
    today = datetime.combine(now.astimezone(UTC).date(), CLEANED_AT)
    return today if now >= today else today - timedelta(days=1)


class Stage:
    def __init__(self, settings: DatabaseSettings) -> None:
        if not _OURS.fullmatch(settings.schema_name):
            raise ValueError("the demo only works in a schema of its own")
        self.settings = settings
        self.door = Turnstile()
        self._lock = threading.Lock()
        self._known: set[str] = set()
        self._changes: Counter[str] = Counter()
        self._cleaning = threading.Lock()
        self._clean_until = datetime.min.replace(tzinfo=UTC)

    # --- Cleaning --------------------------------------------------------------

    def clean_if_due(self, now: datetime | None = None) -> bool:
        """Empty and rebuild the schema. Says if it did. Asks the database only
        once a day, and lets jobs that are being done finish first.
        """
        now = now or datetime.now(UTC)
        with self._cleaning:
            if now < self._clean_until:
                return False
            with connect(self.settings, scope="worker") as conn:
                if due := self._due(conn, now):
                    with self.door.alone():
                        self._rebuild(conn)
                        with self._lock:
                            self._known.clear()
                            self._changes.clear()
            self._clean_until = last_cleaning(now) + timedelta(days=1)
        return due

    def _due(self, conn: psycopg.Connection, now: datetime) -> bool:
        with store_errors():
            (table,) = conn.execute(
                "select to_regclass(%s)",
                (f"{self.settings.schema_name}.schema_migrations",),
            ).fetchone()
            if table is None:
                return True
            (made,) = conn.execute(
                "select min(applied_at) from schema_migrations"
            ).fetchone()
        return made is None or made < last_cleaning(now)

    def _rebuild(self, conn: psycopg.Connection) -> None:
        """All of it or nothing."""
        schema = self.settings.schema_name
        name = sql.Identifier(schema)
        with store_errors(), conn.transaction():
            for (table,) in conn.execute(
                "select tablename from pg_tables where schemaname = %s",
                (schema,),
            ).fetchall():
                conn.execute(
                    sql.SQL("drop table {}.{} cascade").format(
                        name, sql.Identifier(table)
                    )
                )
            for (function,) in conn.execute(
                "select p.proname from pg_proc p "
                "join pg_namespace n on n.oid = p.pronamespace "
                "where n.nspname = %s",
                (schema,),
            ).fetchall():
                conn.execute(
                    sql.SQL("drop function {}.{}").format(
                        name, sql.Identifier(function)
                    )
                )
            migrate(conn, schema)
            (me,) = conn.execute("select current_user").fetchone()
            apply_rules(conn, schema, {me: "demo"})

    # --- Guests ----------------------------------------------------------------

    def new_guest(self) -> str:
        """Returns the session's secret number. Only its hash is kept."""
        self.clean_if_due()
        token = secrets.token_urlsafe(32)
        with (
            self.door.enter(10),
            self._lock,
            connect(self.settings) as conn,
            store_errors(),
        ):
            sessions, size = conn.execute(
                "select (select count(*) from guest_sessions), "
                "(select coalesce(sum(pg_total_relation_size(c.oid)), 0) "
                "from pg_class c where c.relkind = 'r' "
                "and c.relnamespace = to_regnamespace(%s))",
                (self.settings.schema_name,),
            ).fetchone()
            if sessions >= MAX_SESSIONS or size >= MAX_BYTES:
                raise Refused(503, "demo_full")
            conn.execute(
                "insert into guest_sessions (id) values (%s)", (_id(token),)
            )
            self._known.add(_id(token))
        return token

    def identify(self, headers: Headers) -> str:
        """The guest who asks. Raises ``Refused``."""
        given = headers.getlist(GUEST_HEADER)
        if len(given) != 1 or not _TOKEN.fullmatch(given[0]):
            raise Refused(401, "no_session")
        self.clean_if_due()
        guest = _id(given[0])
        if guest not in self._known:
            with (
                self.door.enter(10),
                connect(self.settings) as conn,
                store_errors(),
            ):
                found = conn.execute(
                    "select 1 from guest_sessions where id = %s", (guest,)
                ).fetchone()
                if not found:
                    raise Refused(401, "no_session")
                self._known.add(guest)
        return guest

    # --- Limits ----------------------------------------------------------------

    def count_change(self, guest: str) -> bool:
        """Whether one more is allowed."""
        with self._lock:
            self._changes[guest] += 1
            return self._changes[guest] <= MAX_CHANGES

    def room_for(self, guest: str, table: str, most: int) -> bool:
        """``table``: projects, runs or design_tasks. Raises ``Busy`` if too
        much is waiting already.
        """
        with (
            self.door.enter(10),
            connect(self.settings, owner=guest) as conn,
            store_errors(),
        ):
            # The rows a guest can see are their own.
            (mine,) = conn.execute(
                sql.SQL("select count(*) from {}").format(sql.Identifier(table))
            ).fetchone()
        if mine >= most:
            return False
        if table != "projects" and self.waiting() >= MAX_WAITING_JOBS:
            raise Busy
        return True

    def waiting(self) -> int:
        with connect(self.settings, scope="worker") as conn, store_errors():
            return conn.execute(
                "select count(*) from jobs where status = 'queued'"
            ).fetchone()[0]


def _id(token: str) -> str:
    return "guest:" + hashlib.sha256(token.encode()).hexdigest()
