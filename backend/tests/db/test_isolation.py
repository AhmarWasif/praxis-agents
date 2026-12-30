"""Owners, restricted roles and the public demo on the real database. Free.

``hosting.py`` says which roles stand for the hosted ones.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from demo import stage as stage_module
from demo.replies import DOCUMENT as FILE
from demo.replies import DemoClaude
from demo.stage import Stage, last_cleaning
from praxis.api.access import HostedGate
from praxis.db.connection import connect
from praxis.db.migrate import MIGRATIONS, migrate, read_migrations
from praxis.db.overview import PostgresOverview
from praxis.db.rules import TABLES
from praxis.db.spending import PostgresSpending
from praxis.main import create_app
from praxis.runtime.store import StoreError
from praxis.settings import SpendingLimits, database_settings
from tests.db.hosting import api_uses, demo_program, restrict, working
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.journey import (
    Person,
    add_sample,
    new_project,
    try_everything,
    whole_way,
)

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]
KEY = "k" * 40
ALICE, BOB = "owner-alice", "owner-bob"


@pytest.fixture(scope="module")
def restricted(database):
    """Settings of the API and of the worker, each with its own role."""
    return restrict(database)


@pytest.fixture(scope="module")
def hosted(restricted):
    """The hosted API as it is, except that a header says who asks."""
    gate = HostedGate((KEY,), lambda headers: headers["x-test-person"])
    with api_uses(restricted[0]):
        app = create_app(hosted_gate=gate)
        with TestClient(app) as client:
            yield app, lambda name: Person(
                client, {"x-praxis-gateway": KEY, "x-test-person": name}
            )


@pytest.fixture(scope="module")
def alices(hosted, restricted):
    _, person = hosted
    with working(restricted[1]):
        return whole_way(person(ALICE))


# --- The owner's program ------------------------------------------------------


def test_the_whole_way_works_with_restricted_roles(alices, conn) -> None:
    """``alices`` is that way. Everything carries her name."""
    for table, column, key, value in (
        ("projects", "owner_id", "id", alices["project_id"]),
        ("runs", "owner_id", "id", alices["run_id"]),
        ("brief_confirmations", "confirmed_by", "brief_id", alices["brief_id"]),
        ("workflow_approvals", "approved_by", "version_id", alices["version_id"]),
        ("approvals", "decided_by", "action_id", alices["action_id"]),
    ):
        found = conn.execute(
            f"select {column} from {table} where {key} = %s", (value,)
        ).fetchone()
        assert found == (ALICE,), table


def test_a_stranger_finds_nothing_on_any_route(hosted, alices) -> None:
    app, person = hosted
    bob = person(BOB)
    assert bob.do("GET", "/projects") == {"projects": []}
    before = person(ALICE).do("GET", "/projects")
    assert try_everything(app, bob, alices) >= 25
    assert person(ALICE).do("GET", "/projects") == before


def test_ids_inside_a_request_are_checked_too(hosted, alices) -> None:
    _, person = hosted
    bob = person(BOB)
    mine = new_project(bob, "Bob's")["id"]
    add_sample(bob, mine)
    stolen = {"document_ids": [alices["document_id"]], "expected_revision": 1}
    reply = bob.ask("PUT", f"/projects/{mine}/sources", stolen)
    assert reply.status_code in (404, 422), reply.text
    mixed = f"/projects/{mine}/documents/{alices['document_id']}"
    assert bob.ask("GET", mixed).status_code == 404
    assert len(bob.do("GET", "/projects")["projects"]) == 1


def test_the_database_alone_hides_a_strangers_rows(restricted, alices) -> None:
    """As if every check in our code were missing."""
    api, _ = restricted
    shared = {"workflow_snapshots", "model_spending", "spending_switch"}
    closed = {"document_files", "sandbox_effects", "guest_sessions"}
    for owner, sees in ((ALICE, True), (BOB + "-new", False), (None, False)):
        with connect(api, owner=owner) as conn:
            for table in set(TABLES) - shared - closed:
                count = conn.execute(
                    sql.SQL("select count(*) from {}").format(
                        sql.Identifier(table)
                    )
                ).fetchone()[0]
                assert (count > 0) is sees, (owner, table, count)


def refused(conn, text, *values):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(text, values)


def test_what_the_api_role_may_not_do(restricted, alices) -> None:
    with connect(restricted[0], owner=ALICE) as conn:
        for text in (
            "select content from document_files",
            "select * from guest_sessions",
            "select * from schema_migrations",
            "delete from projects",
            "truncate runs",
            "update projects set name = 'x'",
            "update jobs set status = 'done'",
            "update model_spending set actual_usd = 0",
            "insert into model_spending (purpose, model, reserved_usd) "
            "values ('run', 'x', 1)",
            "update spending_switch set paused = false",
            "alter table projects disable trigger all",
            "drop table projects",
            "create table mine (id int)",
            "select * from praxis.projects",
            "select rolpassword from pg_authid",
        ):
            refused(conn, text)
        refused(
            conn,
            "insert into projects (name, objective, owner_id) "
            "values ('a', 'b', %s)",
            BOB,
        )


def test_what_the_worker_role_may_not_do(restricted, alices) -> None:
    with connect(restricted[1]) as conn:
        for text in (
            "select content from document_files",
            "insert into projects (name, objective) values ('a', 'b')",
            "insert into workflow_approvals (version_id, draft_sha256, "
            "accepted_need_ids) values (gen_random_uuid(), 'x', '{}')",
            "insert into brief_confirmations (brief_id, brief_sha256, "
            "confirmed_at) values (gen_random_uuid(), 'x', now())",
            "update approvals set decided_by = 'worker'",
            "update spending_switch set paused = false",
            "delete from model_spending",
            "select * from praxis.projects",
        ):
            refused(conn, text)


def test_every_table_has_a_rule(conn, database) -> None:
    """A table added later stays closed, and this test says so."""
    found = conn.execute(
        "select tablename, rowsecurity from pg_tables where schemaname = %s",
        (database.schema_name,),
    ).fetchall()
    assert {name for name, _ in found} == {*TABLES, "schema_migrations"}
    assert all(secured for _, secured in found)


def test_a_run_cannot_change_hands(conn, alices) -> None:
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute(
            "update runs set owner_id = 'x' where id = %s", (alices["run_id"],)
        )


# --- Spending -----------------------------------------------------------------


def test_every_call_of_the_whole_way_was_counted(hosted, alices, conn) -> None:
    calls, open_calls, spent = conn.execute(
        "select count(*), count(*) filter (where settled_at is null), "
        "sum(actual_usd) from model_spending"
    ).fetchone()
    made = conn.execute(
        "select (select count(*) from design_task_events "
        "where type = 'call_started') + (select count(*) from run_events "
        "where type = 'model_call_started')"
    ).fetchone()[0]
    assert (calls, open_calls) == (made, 0)
    shown = hosted[1](ALICE).do("GET", "/spending")
    assert Decimal(shown["today_usd"]) == spent
    assert (shown["daily_limit_usd"], shown["paused"]) == ("3", False)


def test_two_workers_cannot_use_the_same_room(restricted, conn) -> None:
    book = PostgresSpending(conn)
    room = SpendingLimits(
        daily_usd=min(Decimal(3), book.spent().today_usd + Decimal("0.5"))
    )

    def one(_):
        with connect(restricted[1]) as mine:
            return PostgresSpending(mine).reserve(
                "run", "claude-sonnet-5-6", Decimal("0.2"), room
            )

    with ThreadPoolExecutor(6) as pool:
        given = [number for number in pool.map(one, range(6)) if number]
    assert len(given) == 2
    # Never settled, as after a crash: they count in full.
    assert book.reserve("run", "x", Decimal("0.2"), room) is None
    for number in given:
        book.settle(number, Decimal(0))
        with pytest.raises(StoreError):
            book.settle(number, Decimal(1))


@pytest.mark.parametrize("why", ["limit", "paused"])
def test_without_room_the_worker_calls_nobody(
    hosted, restricted, conn, why
) -> None:
    person = hosted[1](f"{ALICE}-{why}")
    project = new_project(person)["id"]
    add_sample(person, project)
    task = person.do(
        "POST",
        f"/projects/{project}/briefs",
        {"sources_revision": 1, "last_task_id": None},
    )["task_id"]
    before = conn.execute("select count(*) from model_spending").fetchone()
    book = PostgresSpending(conn)
    limits = SpendingLimits(daily_usd=0) if why == "limit" else SpendingLimits()
    book.set_paused(why == "paused")
    try:
        with working(restricted[1], limits):
            done = person.wait(
                f"/design-tasks/{task}", lambda t: t["status"] == "failed"
            )
    finally:
        book.set_paused(False)
    assert done["failure_code"] == "model_error"
    events = person.do("GET", f"/design-tasks/{task}/events")
    assert "spending_limit" in str(events)
    after = conn.execute("select count(*) from model_spending").fetchone()
    assert after == before


# --- The public demo ----------------------------------------------------------


@pytest.fixture(scope="module")
def demo():
    """The demo's own program in a schema that its role owns the tables of."""
    with demo_program((KEY,), DemoClaude) as (app, stage):
        with TestClient(app) as client:
            yield app, stage, client


def guest(client) -> Person:
    key = {"x-praxis-gateway": KEY}
    reply = client.post("/guest-sessions", headers=key)
    assert reply.status_code == 201, reply.text
    return Person(client, key | {"x-praxis-guest": reply.json()["session"]})


def test_two_guests_at_once_never_meet(demo) -> None:
    app, stage, client = demo
    one, two = guest(client), guest(client)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(whole_way, one, 31)
        second = pool.submit(whole_way, two, 41, "reject")
        first, second = first.result(), second.result()
    for person, own, other in ((one, first, second), (two, second, first)):
        listed = person.do("GET", "/projects")["projects"]
        assert [p["id"] for p in listed] == [own["project_id"]]
        assert try_everything(app, person, other) >= 25
    # Without the checks in our code: the role owns the tables, and still.
    with connect(stage.settings, owner="guest:" + "0" * 64) as conn:
        for table in ("projects", "documents", "runs", "run_events", "approvals"):
            count = conn.execute(f"select count(*) from {table}").fetchone()
            assert count == (0,), table
        refused(conn, "select * from praxis.projects")


def test_a_guest_needs_a_session_the_demo_gave_out(demo) -> None:
    _, _, client = demo
    key = {"x-praxis-gateway": KEY}
    for session in (None, "", "x", "A" * 43, "A" * 44):
        given = key if session is None else key | {"x-praxis-guest": session}
        assert client.get("/projects", headers=given).status_code == 401
    assert client.post("/guest-sessions").status_code == 401


def test_a_guest_cannot_bring_documents(demo) -> None:
    _, _, client = demo
    person = guest(client)
    project = new_project(person)["id"]
    text = {"text": "My own secret process."}
    pasted = person.ask("POST", f"/projects/{project}/documents/text", text)
    assert (pasted.status_code, pasted.json()["error"]) == (
        409,
        "demo_sample_only",
    )
    path = f"/projects/{project}/documents"
    for file in (b"My own secret process.", FILE.read_bytes() + b" "):
        assert person.ask("POST", path, file).json()["error"] == "demo_sample_only"
    assert person.ask("POST", path, FILE.read_bytes()).status_code == 201


def test_limits_of_a_session_hold_at_once(demo, monkeypatch) -> None:
    _, stage, client = demo
    person = guest(client)
    about = {"name": "a", "objective": "b"}
    with ThreadPoolExecutor(5) as pool:
        codes = list(
            pool.map(
                lambda _: person.ask("POST", "/projects", about).status_code,
                range(5),
            )
        )
    assert sorted(codes) == [201, 201, 409, 409, 409]
    monkeypatch.setattr(stage_module, "MAX_CHANGES", 8)  # five are used
    for _ in range(4):
        last = person.ask("POST", "/projects", about)
    assert last.json() == {"error": "demo_limit", "what": "changes"}
    assert guest(client).do("GET", "/projects") == {"projects": []}


def test_a_full_demo_takes_no_more_guests(demo, monkeypatch) -> None:
    _, _, client = demo
    key = {"x-praxis-gateway": KEY}
    for name in ("MAX_SESSIONS", "MAX_BYTES"):
        with monkeypatch.context() as patch:
            patch.setattr(stage_module, name, 1)
            reply = client.post("/guest-sessions", headers=key)
        assert (reply.status_code, reply.json()) == (503, {"error": "demo_full"})


def test_the_workers_rest_and_wake_up(demo, monkeypatch) -> None:
    """At rest they hold no database connection, so the host may sleep."""
    from demo import main as program

    _, stage, client = demo
    monkeypatch.setattr(program, "AWAKE_SECONDS", 0.5)
    person = guest(client)
    until = datetime.now(UTC) + timedelta(seconds=20)
    while stage.door._inside and datetime.now(UTC) < until:
        threading.Event().wait(0.2)
    assert stage.door._inside == 0
    monkeypatch.setattr(program, "AWAKE_SECONDS", 60)
    project = new_project(person)["id"]
    add_sample(person, project)
    task = person.do(
        "POST",
        f"/projects/{project}/briefs",
        {"sources_revision": 1, "last_task_id": None},
    )["task_id"]
    person.wait(f"/design-tasks/{task}", lambda t: t["status"] == "succeeded")


def test_the_daily_cleaning_removes_everybody(demo) -> None:
    """The last test: it ends every session."""
    _, stage, client = demo
    person = guest(client)
    new_project(person)
    assert not stage.clean_if_due()
    assert stage.clean_if_due(datetime.now(UTC) + timedelta(days=1))
    assert person.ask("GET", "/projects").status_code == 401
    with connect(stage.settings, scope="worker") as conn:
        for table in ("projects", "runs", "guest_sessions"):
            assert conn.execute(f"select count(*) from {table}").fetchone() == (0,)
    assert guest(client).do("GET", "/projects") == {"projects": []}


def test_when_the_cleaning_is_due() -> None:
    def at(day, hour):
        return datetime(2026, 12, day, hour, tzinfo=UTC)

    assert last_cleaning(at(29, 3)) == at(28, 4)
    assert last_cleaning(at(29, 4)) == at(29, 4)
    assert last_cleaning(at(29, 23)) == at(29, 4)


def test_the_demo_refuses_every_other_schema() -> None:
    settings = database_settings()
    for name in ("praxis", "public", "praxis_live_01", "praxis_demo2"):
        with pytest.raises(ValueError):
            Stage(settings.model_copy(update={"schema_name": name}))


# --- The migration ------------------------------------------------------------


def test_rows_from_before_belong_to_the_holder_of_the_local_token() -> None:
    """The way the main database will go, on a throwaway one with rows in it."""
    settings = database_settings().model_copy(
        update={"schema_name": new_schema_name()}
    )
    name, files = settings.schema_name, read_migrations(MIGRATIONS)
    with connect(settings) as conn:
        create_test_schema(conn, name)
        try:
            assert len(migrate(conn, name, files[:7])) == 7
            conn.execute(
                "insert into projects (name, objective) values ('old', 'o')"
            )
            before = conn.execute("select id, name from projects").fetchall()
            assert migrate(conn, name) == [file.name for file in files[7:]]
            assert migrate(conn, name) == []
            after = conn.execute(
                "select id, name from projects where owner_id = %s",
                ("local-api-token",),
            ).fetchall()
            assert after == before
            with connect(settings) as local:
                assert len(PostgresOverview(local).projects()) == 1
            with connect(settings, owner="somebody-else") as other:
                assert len(PostgresOverview(other).projects()) == 0
        finally:
            drop_test_schema(conn, name)
