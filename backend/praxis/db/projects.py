"""Projects, documents and source sets on PostgreSQL.

Every change first locks the project's row, then reads the current source set,
then adds a new one. Two changes to one project therefore happen one after the
other, and the second sees the first. Nothing is ever updated or deleted.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

import psycopg

from praxis.db.connection import store_errors
from praxis.design.tasks import DesignTaskActive
from praxis.intake.contracts import ExtractedDocument
from praxis.intake.sources import SourceSet, source_set
from praxis.runtime.store import StoreError

# Kept in their own columns. The rest of a document is in `extraction`.
_COLUMNS = {
    "name": "name",
    "kind": "kind",
    "origin": "origin",
    "size_bytes": "size_bytes",
    "sha256": "content_sha256",
}


class UnknownProject(KeyError):
    pass


class UnknownDocument(KeyError):
    """Not a document of this project. ``position`` is its place in the list."""

    def __init__(self, position: int) -> None:
        self.position = position
        super().__init__(position)


class StaleSources(Exception):
    """The sources changed since the caller looked at them."""

    def __init__(self, current: int) -> None:
        self.current = current
        super().__init__(f"the current revision is {current}")


@dataclass(frozen=True)
class Project:
    id: UUID
    name: str
    objective: str
    created_at: datetime


@dataclass(frozen=True)
class DocumentSummary:
    """A document without its text."""

    id: UUID
    name: str
    kind: str
    origin: str
    size_bytes: int
    sha256: str
    created_at: datetime


@dataclass(frozen=True)
class Sources:
    """One revision of a project's ordered documents."""

    id: UUID
    revision: int
    document_ids: tuple[UUID, ...]
    documents: SourceSet

    @property
    def fingerprint(self) -> str:
        return self.documents.fingerprint


class ProjectStore(Protocol):
    def create(self, name: str, objective: str) -> Project: ...

    def project(self, project_id: UUID) -> Project: ...

    def documents(self, project_id: UUID) -> tuple[DocumentSummary, ...]: ...

    def document(
        self, project_id: UUID, document_id: UUID
    ) -> ExtractedDocument: ...

    def sources(self, project_id: UUID) -> Sources | None: ...

    def add_document(
        self, project_id: UUID, document: ExtractedDocument, content: bytes
    ) -> tuple[UUID, Sources]: ...

    def set_sources(
        self,
        project_id: UUID,
        document_ids: Sequence[UUID],
        *,
        expected_revision: int,
    ) -> Sources: ...


class PostgresProjectStore:
    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def create(self, name: str, objective: str) -> Project:
        with store_errors():
            row = self._conn.execute(
                "insert into projects (name, objective) values (%s, %s) "
                "returning id, name, objective, created_at",
                (name, objective),
            ).fetchone()
        return Project(*row)

    def project(self, project_id: UUID) -> Project:
        """Raises ``UnknownProject``, like every method that takes an ID."""
        with store_errors():
            row = self._conn.execute(
                "select id, name, objective, created_at from projects "
                "where id = %s",
                (project_id,),
            ).fetchone()
        if row is None:
            raise UnknownProject(project_id)
        return Project(*row)

    def documents(self, project_id: UUID) -> tuple[DocumentSummary, ...]:
        """All of them, oldest first, including those not in use."""
        with store_errors():
            rows = self._conn.execute(
                "select id, name, kind, origin, size_bytes, content_sha256, "
                "created_at from documents where project_id = %s "
                "order by created_at, id",
                (project_id,),
            ).fetchall()
        return tuple(DocumentSummary(*row) for row in rows)

    def document(
        self, project_id: UUID, document_id: UUID
    ) -> ExtractedDocument:
        with store_errors():
            found = _load(self._conn, project_id, [document_id])
        return found[document_id]

    def sources(self, project_id: UUID) -> Sources | None:
        """The current source set, or ``None`` before the first document."""
        with store_errors():
            return current_sources(self._conn, project_id)

    def add_document(
        self, project_id: UUID, document: ExtractedDocument, content: bytes
    ) -> tuple[UUID, Sources]:
        """Store a document and add it at the end of the current sources.

        Raises ``IntakeRefused`` if they cannot be used together, or
        ``DesignTaskActive``. Then nothing was stored.
        """
        with store_errors(), self._conn.transaction():
            lock_project(self._conn, project_id)
            refuse_during_design(self._conn, project_id)
            now = current_sources(self._conn, project_id)
            # Checks the number of documents, the total text and duplicates.
            wanted = source_set(
                [*(now.documents.documents if now else ()), document]
            )
            document_id = _insert_document(
                self._conn, project_id, document, content
            )
            ids = (*(now.document_ids if now else ()), document_id)
            return document_id, _insert_sources(
                self._conn, project_id, now, ids, wanted
            )

    def set_sources(
        self,
        project_id: UUID,
        document_ids: Sequence[UUID],
        *,
        expected_revision: int,
    ) -> Sources:
        """Choose and order documents already in the project.

        Raises ``StaleSources`` if anything changed since the caller looked,
        so that a document added in the meantime is not dropped unnoticed.
        """
        ids = tuple(document_ids)
        with store_errors(), self._conn.transaction():
            lock_project(self._conn, project_id)
            refuse_during_design(self._conn, project_id)
            now = current_sources(self._conn, project_id)
            revision = now.revision if now else 0
            if revision != expected_revision:
                raise StaleSources(revision)
            if now and ids == now.document_ids:
                return now
            found = _load(self._conn, project_id, ids)
            wanted = source_set([found[document_id] for document_id in ids])
            return _insert_sources(self._conn, project_id, now, ids, wanted)


# --- Steps of a transaction ----------------------------------------------------


def lock_project(conn: psycopg.Connection, project_id: UUID) -> None:
    """Held until commit. Always the first lock taken.

    What follows must be a separate statement: only then does it see what
    another transaction committed while we waited here.
    """
    row = conn.execute(
        "select 1 from projects where id = %s for update", (project_id,)
    ).fetchone()
    if row is None:
        raise UnknownProject(project_id)


def refuse_during_design(conn: psycopg.Connection, project_id: UUID) -> None:
    """The caller holds the project's lock, so no task can be added after."""
    row = conn.execute(
        "select id from design_tasks where project_id = %s "
        "and status in ('queued', 'running')",
        (project_id,),
    ).fetchone()
    if row:
        raise DesignTaskActive(task_id=str(row[0]))


def current_sources(
    conn: psycopg.Connection, project_id: UUID
) -> Sources | None:
    row = conn.execute(
        "select id, revision, fingerprint from source_sets "
        "where project_id = %s order by revision desc limit 1",
        (project_id,),
    ).fetchone()
    return _read_sources(conn, project_id, row) if row else None


def sources_by_id(
    conn: psycopg.Connection, project_id: UUID, source_set_id: UUID
) -> Sources:
    """One exact set, whether or not it is still the current one."""
    row = conn.execute(
        "select id, revision, fingerprint from source_sets "
        "where project_id = %s and id = %s",
        (project_id, source_set_id),
    ).fetchone()
    return _read_sources(conn, project_id, row)


def _read_sources(
    conn: psycopg.Connection, project_id: UUID, row: tuple[UUID, int, str]
) -> Sources:
    set_id, revision, fingerprint = row
    ids = tuple(
        document_id
        for (document_id,) in conn.execute(
            "select document_id from source_set_documents "
            "where source_set_id = %s order by position",
            (set_id,),
        )
    )
    found = _load(conn, project_id, ids)
    # Not `source_set`: a stored set stays readable if a limit is lowered.
    documents = SourceSet(documents=[found[i] for i in ids])
    if documents.fingerprint != fingerprint:
        raise StoreError("stored documents do not match their fingerprint")
    return Sources(set_id, revision, ids, documents)


def _load(
    conn: psycopg.Connection, project_id: UUID, ids: Sequence[UUID]
) -> dict[UUID, ExtractedDocument]:
    """Raises ``UnknownDocument`` for one that is not in this project."""
    rows = conn.execute(
        f"select id, {', '.join(_COLUMNS.values())}, extraction::text "
        "from documents where project_id = %s and id = any(%s)",
        (project_id, list(ids)),
    ).fetchall()
    found = {
        row[0]: ExtractedDocument.model_validate_json(
            json.dumps(
                {**json.loads(row[-1]), **dict(zip(_COLUMNS, row[1:-1]))}
            )
        )
        for row in rows
    }
    for position, document_id in enumerate(ids):
        if document_id not in found:
            raise UnknownDocument(position)
    return found


def _insert_document(
    conn: psycopg.Connection,
    project_id: UUID,
    document: ExtractedDocument,
    content: bytes,
) -> UUID:
    (document_id,) = conn.execute(
        f"insert into documents (project_id, {', '.join(_COLUMNS.values())}, "
        "extraction) values (%s, %s, %s, %s, %s, %s, %s) returning id",
        (
            project_id,
            *(getattr(document, name) for name in _COLUMNS),
            document.model_dump_json(exclude=set(_COLUMNS)),
        ),
    ).fetchone()
    conn.execute(
        "insert into document_files "
        "(document_id, content_sha256, size_bytes, content) "
        "values (%s, %s, %s, %s)",
        (document_id, document.sha256, document.size_bytes, content),
    )
    return document_id


def _insert_sources(
    conn: psycopg.Connection,
    project_id: UUID,
    now: Sources | None,
    ids: tuple[UUID, ...],
    documents: SourceSet,
) -> Sources:
    revision = (now.revision if now else 0) + 1
    (set_id,) = conn.execute(
        "insert into source_sets (project_id, revision, fingerprint) "
        "values (%s, %s, %s) returning id",
        (project_id, revision, documents.fingerprint),
    ).fetchone()
    for position, document_id in enumerate(ids, start=1):
        conn.execute(
            "insert into source_set_documents "
            "(project_id, source_set_id, position, document_id) "
            "values (%s, %s, %s, %s)",
            (project_id, set_id, position, document_id),
        )
    return Sources(set_id, revision, ids, documents)
