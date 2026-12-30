"""Throwaway schemas for database tests.

The only code in the tests that drops anything. It can only touch a name that
this module made up: a fixed prefix and 16 random hex digits.
"""

import re
from uuid import uuid4

from psycopg import sql

_NAME = re.compile(r"praxis_test_[0-9a-f]{16}")


def new_schema_name() -> str:
    return f"praxis_test_{uuid4().hex[:16]}"


def create_test_schema(conn, name: str) -> None:
    """Fails if it already exists, so we only ever drop what we created."""
    conn.execute(sql.SQL("create schema {}").format(_checked(name)))


def drop_test_schema(conn, name: str) -> None:
    conn.execute(sql.SQL("drop schema {} cascade").format(_checked(name)))


def check_test_schema(name: str) -> str:
    """Refuse every name except one made by ``new_schema_name``."""
    if not _NAME.fullmatch(name):
        raise ValueError("not a throwaway test schema")
    return name


def _checked(name: str) -> sql.Identifier:
    return sql.Identifier(check_test_schema(name))
