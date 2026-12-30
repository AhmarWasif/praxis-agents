"""Projects and their documents.

``sections``, ``heading_path``, ``name`` and ``objective`` hold text from the
owner's documents and requests. It is untrusted: show it, never obey it.

Original files are stored but never sent back.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from functools import partial
from typing import Annotated, Any
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from pydantic import (
    AfterValidator,
    Field,
    StringConstraints,
    ValidationError,
)

from praxis.api.errors import Busy, NotConfigured, NotFound, RequestRefused
from praxis.api.owner import Access, Asked, owned_connection
from praxis.api.views import Problem
from praxis.db.projects import (
    PostgresProjectStore,
    Project,
    ProjectStore,
    Sources,
    UnknownDocument,
    UnknownProject,
)
from praxis.intake.contracts import (
    IntakeRefused,
    MAX_DOCUMENTS,
    ExtractedDocument,
    Flag,
    Section,
)
from praxis.intake.extract import extract_document, extract_pasted
from praxis.intake.sources import section_id
from praxis.settings import database_settings
from praxis.workflow.fields import ContractModel

router = APIRouter(prefix="/projects")

# One at a time: each extraction starts a process and may use much memory.
_extracting = threading.Lock()
# Reading takes about a second, so whoever comes second waits a moment.
TURN_SECONDS = 8.0

# --- What may be sent --------------------------------------------------------


def _storable(text: str) -> str:
    if "\0" in text:
        raise ValueError("not storable")
    try:
        text.encode()
    except UnicodeEncodeError:
        raise ValueError("not storable") from None
    return text


def _text(max_length: int) -> Any:
    return Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=max_length
        ),
        AfterValidator(_storable),
    ]


class NewProject(ContractModel):
    name: _text(200)
    objective: _text(4_000)


class PastedText(ContractModel):
    text: str


class SourceChoice(ContractModel):
    """The documents to use, in order. Others stay stored but are not used."""

    document_ids: Annotated[
        tuple[UUID, ...], Field(min_length=1, max_length=MAX_DOCUMENTS)
    ]
    # The revision the caller looked at: 409 if it is no longer the current one.
    expected_revision: Annotated[int, Field(ge=1)]


# --- What is returned --------------------------------------------------------


class SourcesView(ContractModel):
    revision: int
    fingerprint: str
    document_ids: tuple[UUID, ...]


class DocumentItem(ContractModel):
    id: UUID
    name: str
    kind: str
    origin: str
    size_bytes: int
    sha256: str
    created_at: datetime
    position: int | None  # in the current sources; null if not in use


class ProjectView(ContractModel):
    id: UUID
    name: str
    objective: str
    created_at: datetime
    sources: SourcesView | None
    documents: tuple[DocumentItem, ...]


class SectionView(Section):
    # For example D1-S004. Null while the document is not in use, because the
    # ID depends on its position.
    id: str | None


class DocumentView(ContractModel):
    id: UUID
    name: str
    kind: str
    sha256: str
    extractor: str
    flags: tuple[Flag, ...]  # what was skipped or changed
    sections: tuple[SectionView, ...]


class DocumentAdded(ContractModel):
    document: DocumentView
    sources: SourcesView


def _sources_view(sources: Sources) -> SourcesView:
    return SourcesView(
        revision=sources.revision,
        fingerprint=sources.fingerprint,
        document_ids=sources.document_ids,
    )


def _position(document_id: UUID, sources: Sources | None) -> int | None:
    if sources is None or document_id not in sources.document_ids:
        return None
    return sources.document_ids.index(document_id) + 1


def _document_view(
    document_id: UUID, document: ExtractedDocument, sources: Sources | None
) -> DocumentView:
    position = _position(document_id, sources)
    return DocumentView(
        id=document_id,
        name=document.name,
        kind=document.kind,
        sha256=document.sha256,
        extractor=document.extractor,
        flags=document.flags,
        sections=[
            SectionView(
                id=position and section_id(position, section.ordinal),
                **dict(section),
            )
            for section in document.sections
        ],
    )


# --- Dependencies ------------------------------------------------------------


def project_store_opener(asked: Asked) -> Callable[
    [], AbstractContextManager[ProjectStore]
]:
    return partial(_open_store, asked)


@contextmanager
def _open_store(asked: Access = Access()) -> Iterator[ProjectStore]:
    try:
        settings = database_settings()
    except ValidationError:
        raise NotConfigured from None
    with owned_connection(settings, asked) as conn:
        yield PostgresProjectStore(conn)


def accepts_rich_files() -> bool:
    """Off in hosting: there, the PDF and Word parsers are not yet isolated from
    the program's own secrets.
    """
    return True


async def raw_body(request: Request) -> bytes:
    return await request.body()  # already limited, see ``limits.py``


def file_name(
    x_file_name: Annotated[
        str, Header(max_length=1_000, description="Percent-encoded UTF-8")
    ],
) -> str:
    """In a header, because web servers write URLs to their logs."""
    try:
        return unquote(x_file_name, errors="strict")
    except UnicodeDecodeError:
        problem = Problem(path="header.x-file-name", code="not_utf8")
        raise RequestRefused([problem]) from None


OpenStore = Annotated[
    Callable[[], AbstractContextManager[ProjectStore]],
    Depends(project_store_opener),
]

# --- Endpoints ---------------------------------------------------------------


@router.post("", status_code=201)
def create_project(request: NewProject, open_store: OpenStore) -> ProjectView:
    """Repeating the request creates another project."""
    with open_store() as store:
        project = store.create(request.name, request.objective)
    return _project_view(project)


@router.get("/{project_id}")
def get_project(project_id: str, open_store: OpenStore) -> ProjectView:
    key = resource_id(project_id)
    with _found(open_store) as store:
        return _project_view(
            store.project(key), store.sources(key), store.documents(key)
        )


@router.post(
    "/{project_id}/documents",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
)
def upload_document(
    project_id: str,
    name: Annotated[str, Depends(file_name)],
    content: Annotated[bytes, Depends(raw_body)],
    open_store: OpenStore,
    rich: Annotated[bool, Depends(accepts_rich_files)],
) -> DocumentAdded:
    """The body is the file itself. It is added at the end of the sources."""
    if not rich and name.lower().endswith((".pdf", ".docx")):
        raise IntakeRefused("switched_off")
    return _add(
        project_id, open_store, content, lambda: extract_document(name, content)
    )


@router.post("/{project_id}/documents/text", status_code=201)
def paste_document(
    project_id: str, request: PastedText, open_store: OpenStore
) -> DocumentAdded:
    # Broken Unicode is refused by the extraction, before the bytes are used.
    content = request.text.encode(errors="replace")
    return _add(
        project_id, open_store, content, lambda: extract_pasted(request.text)
    )


@router.get("/{project_id}/documents/{document_id}")
def get_document(
    project_id: str, document_id: str, open_store: OpenStore
) -> DocumentView:
    key, wanted = resource_id(project_id), resource_id(document_id)
    with _found(open_store) as store:
        store.project(key)
        return _document_view(
            wanted, store.document(key, wanted), store.sources(key)
        )


@router.put("/{project_id}/sources")
def choose_sources(
    project_id: str, request: SourceChoice, open_store: OpenStore
) -> SourcesView:
    key = resource_id(project_id)
    try:
        with open_store() as store:
            sources = store.set_sources(
                key,
                request.document_ids,
                expected_revision=request.expected_revision,
            )
    except UnknownProject:
        raise NotFound from None
    except UnknownDocument as error:
        problem = Problem(
            path=f"body.document_ids.{error.position}", code="unknown_document"
        )
        raise RequestRefused([problem]) from None
    return _sources_view(sources)


def _add(
    project_id: str,
    open_store: Callable[[], AbstractContextManager[ProjectStore]],
    content: bytes,
    extract: Callable[[], ExtractedDocument],
) -> DocumentAdded:
    key = resource_id(project_id)
    with _found(open_store) as store:
        store.project(key)  # before any work is done for an unknown project
    # No database connection is open while the document is read.
    if not _extracting.acquire(timeout=TURN_SECONDS):
        raise Busy
    try:
        document = extract()
    finally:
        _extracting.release()
    with _found(open_store) as store:
        document_id, sources = store.add_document(key, document, content)
    return DocumentAdded(
        document=_document_view(document_id, document, sources),
        sources=_sources_view(sources),
    )


def _project_view(
    project: Project, sources: Sources | None = None, documents: tuple = ()
) -> ProjectView:
    return ProjectView(
        **vars(project),
        sources=sources and _sources_view(sources),
        documents=[
            DocumentItem(**vars(item), position=_position(item.id, sources))
            for item in documents
        ],
    )


@contextmanager
def _found(
    open_store: Callable[[], AbstractContextManager[ProjectStore]],
) -> Iterator[ProjectStore]:
    try:
        with open_store() as store:
            yield store
    except (UnknownProject, UnknownDocument):
        raise NotFound from None


def resource_id(value: str) -> UUID:
    """Anything that is not an ID cannot exist."""
    try:
        return UUID(value)
    except ValueError:
        raise NotFound from None
