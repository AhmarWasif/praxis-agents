"""Whose data a request may touch. The one place where ownership is checked.

Every ID in a path is looked up before the endpoint sees it. If its owner is not
the person who asks, the answer is the same as for an ID that does not exist.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends, Request

from praxis.api.errors import Busy, NotConfigured, NotFound
from praxis.db.approvals import LOCAL_OWNER
from praxis.db.connection import connect, store_errors
from praxis.settings import DatabaseSettings

# The hosted pooler gives each role 15 connections. Some stay free for a second
# copy of this program during a release.
MAX_CONNECTIONS = 10
WAIT_SECONDS = 10.0
_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

# Every path parameter of the API. A route with another one fails closed.
_OWNERS = {
    "project_id": "select owner_id from projects where id = %s",
    "document_id": "select p.owner_id from documents x "
    "join projects p on p.id = x.project_id where x.id = %s",
    "brief_id": "select p.owner_id from process_briefs x "
    "join projects p on p.id = x.project_id where x.id = %s",
    "task_id": "select p.owner_id from design_tasks x "
    "join projects p on p.id = x.project_id where x.id = %s",
    "version_id": "select p.owner_id from workflow_versions x "
    "join projects p on p.id = x.project_id where x.id = %s",
    "run_id": "select owner_id from runs where id = %s",
    "action_id": "select r.owner_id from approvals x "
    "join runs r on r.id = x.run_id where x.action_id = %s",
}


@dataclass(frozen=True)
class Access:
    owner: str = LOCAL_OWNER
    ids: tuple[tuple[str, str], ...] = ()  # of the path


def access(request: Request) -> Access:
    """The owner was set by ``AccessControl``, after checking who asks."""
    owner = request.scope.get("praxis.owner")
    if not owner:
        raise NotConfigured
    return Access(owner, tuple(request.path_params.items()))


Asked = Annotated[Access, Depends(access)]


@contextmanager
def owned_connection(
    settings: DatabaseSettings, asked: Access
) -> Iterator[psycopg.Connection]:
    """A connection that names its owner, once every ID was found to be theirs.
    Raises ``NotFound`` or ``Busy``.
    """
    if not _slots.acquire(timeout=WAIT_SECONDS):
        raise Busy
    try:
        with connect(settings, owner=asked.owner) as conn:
            for name, value in asked.ids:
                if _owner_of(conn, name, value) != asked.owner:
                    raise NotFound
            yield conn
    finally:
        _slots.release()


def _owner_of(conn: psycopg.Connection, name: str, value: str) -> str | None:
    try:
        key = UUID(value)
    except ValueError:
        return None
    with store_errors():
        row = conn.execute(_OWNERS[name], (key,)).fetchone()
    return row[0] if row else None
