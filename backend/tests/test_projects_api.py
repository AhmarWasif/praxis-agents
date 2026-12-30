"""Projects, documents, request limits and developer mode, in-process.

The store is in memory. What only the database can guarantee (locks, links
between tables, unchangeable rows) is tested in ``tests/db/test_projects.py``.
"""

import asyncio
import hashlib
import re
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from praxis.api import projects
from praxis.api.limits import MAX_BODY_BYTES, BodyLimit
from praxis.api.projects import project_store_opener
from praxis.db.projects import (
    DocumentSummary,
    PostgresProjectStore,
    Project,
    Sources,
    StaleSources,
    UnknownDocument,
    UnknownProject,
)
from praxis.intake.contracts import MAX_FILE_BYTES
from praxis.intake.extract import extract_document, extract_pasted
from praxis.intake.sources import source_set
from praxis.main import create_app
from praxis.runtime.store import StoreError
from praxis.settings import developer_mode

TOKEN = "t" * 40
SECRET = "hunter2-planted"
NOW = datetime(2026, 12, 27, tzinfo=UTC)
GUIDE = b"# Returns\n\nCheck the receipt first.\n\n# Late\n\nAsk a manager.\n"
app = create_app()


class MemoryStore:
    """The same rules as ``PostgresProjectStore``, without its guarantees."""

    def __init__(self):
        self.projects, self.files, self.kept, self.sets = {}, {}, {}, {}

    def create(self, name, objective):
        project = Project(uuid4(), name, objective, NOW)
        self.projects[project.id] = project
        return project

    def project(self, project_id):
        if project_id not in self.projects:
            raise UnknownProject(project_id)
        return self.projects[project_id]

    def documents(self, project_id):
        return tuple(
            DocumentSummary(
                key, d.name, d.kind, d.origin, d.size_bytes, d.sha256, NOW
            )
            for key, (owner, d) in self.kept.items()
            if owner == project_id
        )

    def document(self, project_id, document_id):
        return self._find(project_id, [document_id])[0]

    def sources(self, project_id):
        return self.sets.get(project_id)

    def add_document(self, project_id, document, content):
        now, key = self.sources(project_id), uuid4()
        wanted = source_set([*(now.documents.documents if now else ()), document])
        self.kept[key] = (project_id, document)
        self.files[key] = content
        ids = (*(now.document_ids if now else ()), key)
        return key, self._put(project_id, ids, wanted)

    def set_sources(self, project_id, document_ids, *, expected_revision):
        self.project(project_id)
        now = self.sources(project_id)
        if (now.revision if now else 0) != expected_revision:
            raise StaleSources(now.revision if now else 0)
        documents = self._find(project_id, document_ids)
        return self._put(project_id, tuple(document_ids), source_set(documents))

    def _find(self, project_id, ids):
        for position, key in enumerate(ids):
            if self.kept.get(key, (None,))[0] != project_id:
                raise UnknownDocument(position)
        return [self.kept[key][1] for key in ids]

    def _put(self, project_id, ids, documents):
        now = self.sources(project_id)
        revision = (now.revision if now else 0) + 1
        self.sets[project_id] = Sources(uuid4(), revision, ids, documents)
        return self.sets[project_id]


@pytest.fixture
def store(monkeypatch):
    """No Claude, GitHub or database setting: none of them may be needed."""
    for name in ("ANTHROPIC_API_KEY", "PRAXIS_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    kept = MemoryStore()

    @contextmanager
    def opened():
        yield kept

    app.dependency_overrides[project_store_opener] = lambda: opened
    yield kept
    app.dependency_overrides.clear()


def client(application=app, token=TOKEN):
    return TestClient(
        application,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
        headers={"Authorization": f"Bearer {token}"},
        raise_server_exceptions=False,
    )


def new_project():
    reply = client().post("/projects", json={"name": "Shop", "objective": "Help"})
    assert reply.status_code == 201
    return reply.json()["id"]


def upload(project, content=GUIDE, name="guide.md"):
    return client().post(
        f"/projects/{project}/documents",
        content=content,
        headers={"X-File-Name": name},
    )


# --- The normal path -----------------------------------------------------------


def test_from_a_new_project_to_its_documents(store) -> None:
    project = new_project()
    empty = client().get(f"/projects/{project}").json()
    assert (empty["sources"], empty["documents"]) == (None, [])

    added = upload(project, name="caf%C3%A9%20guide.md")
    assert added.status_code == 201, added.text
    document = added.json()["document"]
    assert document["name"] == "café guide.md"
    assert document["sha256"] == hashlib.sha256(GUIDE).hexdigest()
    assert [s["id"] for s in document["sections"]] == ["D1-S001", "D1-S002"]
    assert "receipt" in document["sections"][0]["text"]
    assert store.files[UUID(document["id"])] == GUIDE

    pasted = client().post(
        f"/projects/{project}/documents/text", json={"text": "Be kind."}
    )
    assert pasted.status_code == 201
    second = pasted.json()["document"]["id"]
    assert pasted.json()["sources"]["document_ids"] == [document["id"], second]

    seen = client().get(f"/projects/{project}").json()
    assert seen["sources"] == pasted.json()["sources"]
    assert [d["position"] for d in seen["documents"]] == [1, 2]
    path = f"/projects/{project}/documents/{document['id']}"
    assert client().get(path).json() == document


def test_choosing_documents_makes_a_new_revision(store) -> None:
    project = new_project()
    first = upload(project).json()["document"]["id"]
    before = upload(project, b"Other rules.", "b.txt").json()
    second = before["document"]["id"]

    def choose(ids, revision):
        return client().put(
            f"/projects/{project}/sources",
            json={"document_ids": ids, "expected_revision": revision},
        )

    swapped = choose([second, first], 2)
    assert swapped.status_code == 200
    assert swapped.json()["revision"] == 3
    assert swapped.json()["fingerprint"] != before["sources"]["fingerprint"]

    late = choose([first], 2)  # looked at an old revision
    assert late.status_code == 409
    assert late.json() == {"error": "stale_sources", "current_revision": 3}

    assert choose([first], 3).json()["document_ids"] == [first]
    unused = client().get(f"/projects/{project}/documents/{second}").json()
    assert {s["id"] for s in unused["sections"]} == {None}


# --- Refusals ------------------------------------------------------------------


def test_another_projects_document_is_unknown(store) -> None:
    mine, theirs = new_project(), new_project()
    foreign = upload(theirs).json()["document"]["id"]
    own = upload(mine).json()["document"]["id"]
    assert client().get(f"/projects/{mine}/documents/{foreign}").status_code == 404
    reply = client().put(
        f"/projects/{mine}/sources",
        json={"document_ids": [own, foreign], "expected_revision": 1},
    )
    assert reply.status_code == 422
    assert reply.json()["problems"] == [
        {"path": "body.document_ids.1", "code": "unknown_document"}
    ]
    assert store.sources(UUID(mine)).revision == 1


@pytest.mark.parametrize(
    ("content", "name", "status", "reason"),
    [
        (b"", "a.txt", 422, "empty"),
        (b"x", f"{SECRET}.exe", 422, "unsupported_type"),
        (b"\xff\xfe\xfa", "a.txt", 422, "not_utf8"),
        (b"%PDF-1.4 " + SECRET.encode(), "a.pdf", 422, "damaged"),
        (GUIDE, "again.md", 422, "duplicate_document"),
    ],
)
def test_refused_document_is_not_stored_or_quoted(
    store, content, name, status, reason
) -> None:
    project = new_project()
    upload(project)
    reply = upload(project, content, name)
    assert (reply.status_code, reply.json()["reason"]) == (status, reason)
    assert SECRET not in reply.text
    assert len(store.files) == 1
    assert store.sources(UUID(project)).revision == 1


@pytest.mark.parametrize("project", ["x", str(UUID(int=1))])
def test_unknown_project_costs_no_extraction(store, monkeypatch, project) -> None:
    def never(*_):
        raise AssertionError("it must not read the document")

    monkeypatch.setattr(projects, "extract_document", never)
    monkeypatch.setattr(projects, "extract_pasted", never)
    choice = {"document_ids": [str(uuid4())], "expected_revision": 1}
    for reply in (
        client().get(f"/projects/{project}"),
        client().get(f"/projects/{project}/documents/{uuid4()}"),
        upload(project),
        client().post(f"/projects/{project}/documents/text", json={"text": "a"}),
        client().put(f"/projects/{project}/sources", json=choice),
    ):
        assert reply.status_code == 404
        assert reply.json() == {"error": "not_found"}


@pytest.mark.parametrize(
    "body",
    [
        {"name": SECRET},
        {"name": " ", "objective": "b"},
        {"name": "a\0", "objective": SECRET},
        {"name": "a" * 201, "objective": SECRET},
        {"name": "a", "objective": "b", SECRET: 1},
    ],
)
def test_invalid_project_is_refused_without_quoting_it(store, body) -> None:
    reply = client().post("/projects", json=body)
    assert reply.status_code == 422
    assert SECRET not in reply.text
    assert store.projects == {}


@pytest.mark.parametrize("headers", [{}, {"X-File-Name": "%FF.md"}])
def test_file_name_is_needed_and_must_be_utf8(store, headers) -> None:
    project = new_project()
    reply = client().post(
        f"/projects/{project}/documents", content=GUIDE, headers=headers
    )
    assert reply.status_code == 422
    assert reply.json()["problems"][0]["path"] == "header.x-file-name"


def test_only_one_document_is_read_at_a_time(store, monkeypatch) -> None:
    monkeypatch.setattr(projects, "TURN_SECONDS", 0.05)
    project = new_project()
    with projects._extracting:
        reply = upload(project)
    assert (reply.status_code, reply.json()) == (503, {"error": "busy"})
    assert upload(project).status_code == 201


def test_the_second_document_waits_for_its_turn(store) -> None:
    project = new_project()
    projects._extracting.acquire()
    threading.Timer(0.3, projects._extracting.release).start()
    assert upload(project).status_code == 201


def test_a_refused_document_does_not_block_the_next(store) -> None:
    project = new_project()
    assert upload(project, b"").status_code == 422
    assert upload(project).status_code == 201


def test_no_connection_is_open_while_a_document_is_read(
    store, monkeypatch
) -> None:
    open_now = []

    @contextmanager
    def opened():
        open_now.append(1)
        try:
            yield store
        finally:
            open_now.pop()

    def extract(name, data):
        assert open_now == []
        return extract_document(name, data)

    project = new_project()
    app.dependency_overrides[project_store_opener] = lambda: opened
    monkeypatch.setattr(projects, "extract_document", extract)
    assert upload(project).status_code == 201


def test_database_failure_gives_no_details(store) -> None:
    @contextmanager
    def broken():
        raise StoreError(SECRET)
        yield

    app.dependency_overrides[project_store_opener] = lambda: broken
    reply = client().get(f"/projects/{uuid4()}")
    assert reply.status_code == 503
    assert reply.json() == {"error": "database_unavailable"}


# --- Request size and reply headers ----------------------------------------------


def in_pieces(size):
    """Sent without a Content-Length header."""
    piece = b"a" * 100_000
    for _ in range(size // len(piece) + 1):
        yield piece


@pytest.mark.parametrize("chunked", [False, True])
def test_too_large_requests_are_refused(store, chunked) -> None:
    project = new_project()
    for path, limit in (
        ("/projects", MAX_BODY_BYTES),
        (f"/projects/{project}/documents/text", MAX_BODY_BYTES),
        (f"/projects/{project}/documents", MAX_FILE_BYTES),
    ):
        content = in_pieces(limit) if chunked else b"a" * (limit + 1)
        reply = client().post(
            path, content=content, headers={"X-File-Name": "a.txt"}
        )
        assert reply.status_code == 413, path
        assert reply.json() == {
            "error": "request_too_large",
            "limit_bytes": limit,
        }
    assert store.files == {}


def drive(messages, headers=()):
    """Run the limit alone. Returns (bodies the app saw, statuses, unread)."""
    seen, sent, left = [], [], list(messages)

    async def inner(scope, receive, send):
        seen.append((await receive())["body"])

    async def receive():
        return left.pop(0)

    async def send(message):
        if message["type"] == "http.response.start":
            sent.append(message["status"])

    scope = {
        **{"type": "http", "method": "POST", "path": "/projects"},
        "headers": list(headers),
    }
    asyncio.run(BodyLimit(inner)(scope, receive, send))
    return seen, sent, len(left)


def piece(size, more):
    return {"type": "http.request", "body": b"a" * size, "more_body": more}


def test_the_limit_counts_bytes_and_stops_early() -> None:
    half = MAX_BODY_BYTES // 2
    exact = [piece(half, True), piece(half, False)]
    assert drive(exact) == ([b"a" * MAX_BODY_BYTES], [], 0)
    # A header that claims less changes nothing, and the rest is never read.
    lying = [(b"content-length", b"5")]
    endless = [piece(half + 1, True) for _ in range(9)]
    assert drive(endless, lying) == ([], [413], 7)
    honest = [(b"content-length", str(MAX_BODY_BYTES + 1).encode())]
    assert drive(endless, honest) == ([], [413], 9)
    gone = [piece(5, True), {"type": "http.disconnect"}]
    assert drive(gone) == ([], [], 0)


def test_access_is_checked_before_the_body_is_read(store) -> None:
    def never():
        raise AssertionError("the body was read")
        yield b""

    reply = client(token="wrong").post("/projects", content=never())
    assert reply.status_code == 401


def test_every_reply_has_safe_headers(store) -> None:
    for reply in (
        client().get(f"/projects/{new_project()}"),
        client().get("/projects/x"),
        client(token="wrong").get("/projects/x"),
        client().post("/projects", content=b"a" * (MAX_BODY_BYTES + 1)),
    ):
        assert reply.headers["cache-control"] == "no-store"
        assert reply.headers["x-content-type-options"] == "nosniff"


# --- Developer mode ------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "0", "true", "yes", " 1"])
def test_developer_mode_is_off_unless_exactly_1(value) -> None:
    environ = {} if value is None else {"PRAXIS_DEVELOPER_MODE": value}
    assert developer_mode(environ) is False
    assert developer_mode({"PRAXIS_DEVELOPER_MODE": "1"}) is True


def test_raw_runs_exist_only_in_developer_mode(store, monkeypatch) -> None:
    # Setting it later, or asking for it, changes nothing.
    monkeypatch.setenv("PRAXIS_DEVELOPER_MODE", "1")
    reply = client().post("/runs?developer=1", json={"developer_mode": True})
    assert reply.status_code == 404
    assert "/runs" not in app.openapi()["paths"]
    developer = create_app(developer=True)
    assert client(developer).post("/runs", json={}).status_code == 422


# --- The PostgreSQL store, as far as it can be checked without a database -----------


class Script:
    """Answers each statement in turn and records what was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    @contextmanager
    def transaction(self):
        self.asked.append("begin")
        yield

    def execute(self, statement, params):
        # As many values as places for them.
        assert statement.count("%s") == len(params), statement
        self.asked.append(re.sub(r"\s+", " ", statement))
        self.rows = self.answers.pop(0)
        return self

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


def row(key, document):
    rest = document.model_dump_json(
        exclude={"name", "kind", "origin", "size_bytes", "sha256"}
    )
    return (
        *(key, document.name, document.kind, document.origin),
        *(document.size_bytes, document.sha256, rest),
    )


def test_project_is_locked_before_its_sources_are_read() -> None:
    project, old, new, made = (uuid4() for _ in range(4))
    first, second = extract_pasted("One."), extract_pasted("Two.")
    mark = source_set([first]).fingerprint
    conn = Script(
        [(1,)],  # lock
        [],  # no design task
        [(uuid4(), 4, mark)],
        [(old,)],
        [row(old, first)],
        [(new,)],  # document
        [],  # file
        [(made,)],  # source set
        [],
        [],
    )
    key, sources = PostgresProjectStore(conn).add_document(
        project, second, b"Two."
    )
    assert conn.asked[0] == "begin"
    assert conn.asked[1].endswith("from projects where id = %s for update")
    assert "from design_tasks" in conn.asked[2]
    assert "from source_sets" in conn.asked[3]
    assert (key, sources.id, sources.revision) == (new, made, 5)
    assert sources.document_ids == (old, new)
    assert sources.documents == source_set([first, second])
    assert conn.answers == []


def test_stale_choice_writes_nothing() -> None:
    document, key = extract_pasted("One."), uuid4()
    conn = Script(
        [(1,)],
        [],
        [(uuid4(), 2, source_set([document]).fingerprint)],
        [(key,)],
        [row(key, document)],
    )
    with pytest.raises(StaleSources) as caught:
        PostgresProjectStore(conn).set_sources(
            uuid4(), [key], expected_revision=1
        )
    assert caught.value.current == 2
    assert not any("insert" in asked for asked in conn.asked)


def test_sources_that_do_not_match_their_fingerprint_are_refused() -> None:
    document, key = extract_pasted("One."), uuid4()
    conn = Script([(uuid4(), 1, "0" * 64)], [(key,)], [row(key, document)])
    with pytest.raises(StoreError):
        PostgresProjectStore(conn).sources(uuid4())
