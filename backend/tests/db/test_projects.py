"""Projects and documents on the real database, in a throwaway schema. Free."""

import os
import threading
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from praxis.api import projects as projects_api
from praxis.db.connection import connect
from praxis.db.migrate import migrate, read_migrations
from praxis.db.projects import (
    PostgresProjectStore,
    StaleSources,
    UnknownDocument,
    UnknownProject,
)
from praxis.db.store import PostgresRunStore
from praxis.intake.contracts import IntakeRefused
from praxis.intake.extract import extract_document, extract_pasted
from praxis.main import create_app
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.tools.scripts import TRIAGE_INPUT, sandbox, triage_config

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

TOKEN = "t" * 40


@pytest.fixture
def store(conn):
    return PostgresProjectStore(conn)


@pytest.fixture
def project(store):
    return store.create("Shop", "Help customers").id


def add(store, project, text):
    """Returns (document ID, sources)."""
    return store.add_document(project, extract_pasted(text), text.encode())


def count(conn, table, project):
    (number,) = conn.execute(
        f"select count(*) from {table} where project_id = %s", (project,)
    ).fetchone()
    return number


# --- Migration -------------------------------------------------------------------


def test_upgrade_keeps_existing_runs(database, caps) -> None:
    """From a database that has only 0001 and already holds a run."""
    settings = database.model_copy(update={"schema_name": new_schema_name()})
    first, second, *_ = read_migrations()
    with connect(settings) as conn:
        create_test_schema(conn, settings.schema_name)
        try:
            assert migrate(conn, settings.schema_name, [first]) == [first.name]
            runs, tools = PostgresRunStore(conn), sandbox()
            state = Engine(FakeModel({}), runs, tools=tools).start(
                triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
            )
            before = runs.load(state.run_id), runs.events(state.run_id)
            done = migrate(conn, settings.schema_name, [first, second])
            assert done == ["0002_projects_and_documents.sql"]
            assert (runs.load(state.run_id), runs.events(state.run_id)) == before
            PostgresProjectStore(conn).create("a", "b")
        finally:
            drop_test_schema(conn, settings.schema_name)


# --- Storing ---------------------------------------------------------------------


def test_document_comes_back_exactly(conn, store, project) -> None:
    content = "# Café\r\n\r\n\tTab \U0001f600 \"quotes\" \\u0000 {}\r\n".encode()
    document = extract_document("a.md", content)
    key, sources = store.add_document(project, document, content)
    assert store.document(project, key) == document
    assert store.sources(project) == sources
    assert (sources.revision, sources.document_ids) == (1, (key,))
    (item,) = store.documents(project)
    assert (item.id, item.sha256) == (key, document.sha256)
    (stored,) = conn.execute(
        "select content from document_files where document_id = %s", (key,)
    ).fetchone()
    assert stored == content


def test_refused_document_leaves_nothing_behind(conn, store, project) -> None:
    _, before = add(store, project, "One.")
    with pytest.raises(IntakeRefused):
        add(store, project, "One.")
    # The database checks the bytes itself. Everything is rolled back.
    with pytest.raises(Exception, match="CheckViolation"):
        store.add_document(project, extract_pasted("Two."), b"Too.")
    assert store.sources(project) == before
    assert count(conn, "documents", project) == 1


def test_choosing_sources(store, project) -> None:
    first, _ = add(store, project, "One.")
    second, before = add(store, project, "Two.")
    same = store.set_sources(project, [first, second], expected_revision=2)
    assert same == before
    swapped = store.set_sources(project, [second, first], expected_revision=2)
    assert (swapped.revision, swapped.document_ids) == (3, (second, first))
    assert swapped.fingerprint != before.fingerprint
    with pytest.raises(StaleSources):
        store.set_sources(project, [first], expected_revision=2)
    assert store.sources(project) == swapped


def test_unknown_ids(store, project) -> None:
    foreign, _ = add(store, store.create("Other", "x").id, "One.")
    own, _ = add(store, project, "One.")
    with pytest.raises(UnknownDocument):
        store.document(project, foreign)
    with pytest.raises(UnknownDocument) as caught:
        store.set_sources(project, [own, foreign], expected_revision=1)
    assert caught.value.position == 1
    with pytest.raises(UnknownProject):
        add(store, uuid4(), "One.")


# --- What the database itself refuses ----------------------------------------------


def test_source_set_cannot_mix_projects(conn, store, project) -> None:
    """Tried with SQL, as if our own code had a mistake."""
    other_project = store.create("Other", "x").id
    foreign, _ = add(store, other_project, "Theirs.")
    _, mine = add(store, project, "Mine.")
    for claimed in (project, other_project):
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "insert into source_set_documents "
                "(project_id, source_set_id, position, document_id) "
                "values (%s, %s, 2, %s)",
                (claimed, mine.id, foreign),
            )


@pytest.mark.parametrize(
    "table",
    [
        "projects",
        "documents",
        "document_files",
        "source_sets",
        "source_set_documents",
    ],
)
def test_nothing_can_be_changed(conn, store, project, table) -> None:
    add(store, project, "One.")
    (column,) = conn.execute(
        "select column_name from information_schema.columns "
        "where table_schema = current_schema() and table_name = %s limit 1",
        (table,),
    ).fetchone()
    for statement in (
        f"update {table} set {column} = {column}",
        f"delete from {table}",
        f"truncate {table} cascade",
    ):
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute(statement)
    (secured,) = conn.execute(
        "select relrowsecurity from pg_class where oid = %s::regclass",
        (table,),
    ).fetchone()
    assert secured


# --- Two changes at once -----------------------------------------------------------


def in_thread(action):
    results = []

    def call():
        try:
            results.append(action())
        except Exception as error:
            results.append(error)

    thread = threading.Thread(target=call)
    thread.start()
    return thread, results


def assert_waiting(thread) -> None:
    thread.join(timeout=1.5)
    assert thread.is_alive(), "it did not wait for the lock"


def test_two_uploads_at_once_are_both_kept(conn, other, store, project) -> None:
    with conn.transaction():
        first, _ = add(store, project, "One.")
        thread, results = in_thread(
            lambda: add(PostgresProjectStore(other), project, "Two.")
        )
        assert_waiting(thread)
    thread.join(timeout=30)
    ((second, sources),) = results
    assert (sources.revision, sources.document_ids) == (2, (first, second))
    assert store.sources(project) == sources


def test_choice_that_races_with_an_upload_is_refused(
    conn, other, store, project
) -> None:
    """Otherwise it would silently drop the new document."""
    first, _ = add(store, project, "One.")
    with conn.transaction():
        second, _ = add(store, project, "Two.")
        thread, results = in_thread(
            lambda: PostgresProjectStore(other).set_sources(
                project, [first], expected_revision=1
            )
        )
        assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(r) for r in results] == [StaleSources]
    assert store.sources(project).document_ids == (first, second)


def test_the_limit_holds_for_uploads_at_once(conn, other, store, project) -> None:
    for number in range(4):
        add(store, project, f"Text {number}.")
    with conn.transaction():
        add(store, project, "Fifth.")
        thread, results = in_thread(
            lambda: add(PostgresProjectStore(other), project, "Sixth.")
        )
        assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(r) for r in results] == [IntakeRefused]
    assert count(conn, "documents", project) == 5


def test_projects_do_not_wait_for_each_other(conn, other, store, project) -> None:
    another = store.create("Other", "x").id
    with conn.transaction():
        add(store, project, "One.")
        thread, results = in_thread(
            lambda: add(PostgresProjectStore(other), another, "Two.")
        )
        thread.join(timeout=30)
        assert not thread.is_alive()
    assert results[0][1].revision == 1


# --- Through the API ---------------------------------------------------------------


def test_upload_through_the_api(database, monkeypatch) -> None:
    monkeypatch.setenv("PRAXIS_API_TOKEN", TOKEN)
    monkeypatch.setattr(projects_api, "database_settings", lambda: database)
    api = TestClient(
        create_app(),
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    body = {"name": "Shop", "objective": "Help"}
    path = f"/projects/{api.post('/projects', json=body).json()['id']}"
    added = api.post(
        f"{path}/documents",
        content=b"# Returns\n\nCheck the receipt.\n",
        headers={"X-File-Name": "guide.md"},
    )
    assert added.status_code == 201, added.text
    text = api.post(f"{path}/documents/text", json={"text": "Be kind."})
    assert text.status_code == 201, text.text
    seen = api.get(path).json()
    assert seen["sources"] == text.json()["sources"]
    key = added.json()["document"]["id"]
    assert api.get(f"{path}/documents/{key}").json() == added.json()["document"]
    ids = seen["sources"]["document_ids"][::-1]
    choice = {"document_ids": ids, "expected_revision": 2}
    assert api.put(f"{path}/sources", json=choice).json()["revision"] == 3
    assert api.put(f"{path}/sources", json=choice).status_code == 409
