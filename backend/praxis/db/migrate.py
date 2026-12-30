"""Applies the numbered SQL files in ``backend/migrations/``, once each.

Usage, from backend/: python -m praxis.db.migrate
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from praxis.db.connection import connect, store_errors
from praxis.settings import database_settings

MIGRATIONS = Path(__file__).parents[2] / "migrations"


class MigrationError(Exception):
    """The files and the database disagree. Nothing was applied."""


@dataclass(frozen=True)
class Migration:
    name: str
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def read_migrations(directory: Path = MIGRATIONS) -> list[Migration]:
    """All files in order. Numbers must run 0001, 0002, ... without gaps."""
    files = sorted(directory.glob("*.sql"))
    for number, file in enumerate(files, start=1):
        if not re.fullmatch(rf"{number:04}_[a-z0-9_]+\.sql", file.name):
            raise MigrationError(f"unexpected migration name: {file.name}")
    return [Migration(file.name, file.read_text("utf-8")) for file in files]


def pending(
    files: list[Migration], applied: list[tuple[str, str]]
) -> list[Migration]:
    """What is left to apply, if history matches the files exactly."""
    if len(applied) > len(files):
        raise MigrationError("the database is newer than these files")
    for file, (name, sha256) in zip(files, applied):
        if (file.name, file.sha256) != (name, sha256):
            raise MigrationError(f"{name} was changed after it was applied")
    return files[len(applied) :]


def migrate(
    conn: psycopg.Connection,
    schema: str,
    files: list[Migration] | None = None,
) -> list[str]:
    """Apply what is missing, all of it or nothing. Returns the names."""
    files = read_migrations() if files is None else files
    with store_errors(), conn.transaction():
        # Two runners at once: the second waits, then finds nothing to do.
        conn.execute(
            "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"praxis migrate {schema}",),
        )
        # Not "if not exists": that needs the right to create schemas even if
        # there is nothing to create, and the demo's role does not have it.
        (missing,) = conn.execute(
            "select to_regnamespace(quote_ident(%s)) is null", (schema,)
        ).fetchone()
        if missing:
            conn.execute(
                sql.SQL("create schema {}").format(sql.Identifier(schema))
            )
        (selected,) = conn.execute("select current_schema()").fetchone()
        if selected != schema:
            raise MigrationError("the connection has another schema selected")
        conn.execute(
            "create table if not exists schema_migrations ("
            "name text primary key, sha256 text not null, "
            "applied_at timestamptz not null default now())"
        )
        applied = conn.execute(
            "select name, sha256 from schema_migrations order by name"
        ).fetchall()
        todo = pending(files, applied)
        for file in todo:
            conn.execute(file.text)
            conn.execute(
                "insert into schema_migrations (name, sha256) values (%s, %s)",
                (file.name, file.sha256),
            )
    return [file.name for file in todo]


def main() -> None:
    settings = database_settings()
    with connect(settings) as conn:
        names = migrate(conn, settings.schema_name)
    print("applied: " + ", ".join(names) if names else "already up to date")


if __name__ == "__main__":
    main()
