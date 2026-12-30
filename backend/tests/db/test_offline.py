"""Parts of the database code that need no database."""

import psycopg
import pytest

from praxis.db.connection import connect, store_errors
from praxis.db.migrate import (
    Migration,
    MigrationError,
    pending,
    read_migrations,
)
from praxis.db.queue import claim_next
from praxis.db.store import _checkpoint, _rebuild
from praxis.claude import model_pin
from praxis.runtime.engine import Engine
from praxis.runtime.state import ModelPin
from praxis.runtime.store import InMemoryRunStore, StoreError
from praxis.settings import DatabaseSettings, model_options, tool_settings
from praxis.tools.server import server_scope
from tests.crash import CountingTools, model_dying_at, run_until_killed
from tests.db import crash_lab
from tests.db.crash_lab import PIN, SCOPE, ScriptedModel, scripted_tools
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.tools.scripts import TRIAGE_INPUT, triage_config

FILES = [Migration("0001_a.sql", "a"), Migration("0002_b.sql", "b")]
APPLIED = [(file.name, file.sha256) for file in FILES]


def test_our_migrations_are_numbered_without_gaps() -> None:
    assert read_migrations()[0].name == "0001_run_state.sql"


def test_gap_in_the_numbers_is_refused(tmp_path) -> None:
    (tmp_path / "0002_b.sql").write_text("")
    with pytest.raises(MigrationError):
        read_migrations(tmp_path)


def test_only_missing_migrations_are_applied() -> None:
    assert pending(FILES, []) == FILES
    assert pending(FILES, APPLIED[:1]) == FILES[1:]
    assert pending(FILES, APPLIED) == []


@pytest.mark.parametrize(
    "applied",
    [
        [("0001_a.sql", "other")],
        [("0001_z.sql", FILES[0].sha256)],
        [*APPLIED, ("0003_c.sql", "c")],
    ],
    ids=["edited", "renamed", "newer database"],
)
def test_history_that_does_not_match_is_refused(applied) -> None:
    with pytest.raises(MigrationError):
        pending(FILES, applied)


class Recorder:
    def __init__(self):
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append(statement.as_string(None))


@pytest.mark.parametrize(
    "name",
    [
        "praxis",
        "public",
        "praxis_test_",
        "praxis_test_0123456789abcdeg",
        "praxis_test_0123456789abcdef; drop schema praxis",
        "praxis_test_0123456789abcdef\n",
    ],
)
def test_cleanup_refuses_any_other_schema(name) -> None:
    conn = Recorder()
    for act in (create_test_schema, drop_test_schema):
        with pytest.raises(ValueError):
            act(conn, name)
    assert conn.statements == []


def test_cleanup_drops_exactly_one_schema() -> None:
    conn, name = Recorder(), new_schema_name()
    drop_test_schema(conn, name)
    assert conn.statements == [f'drop schema "{name}" cascade']


def test_database_error_text_is_not_passed_on() -> None:
    with pytest.raises(StoreError) as caught, store_errors():
        raise psycopg.errors.UniqueViolation("Key (secret)=(hunter2) exists")
    assert str(caught.value) == "database UniqueViolation (23505)"
    assert caught.value.__suppress_context__


def test_claim_asks_only_for_matching_runs() -> None:
    """The match is part of the claim itself, not a check afterwards."""
    asked = []

    class Conn:
        def execute(self, statement, params):
            asked.append((statement, params))
            return self

        def fetchone(self):
            return None

    pin = ModelPin(provider="anthropic", model="m", timeout_seconds=30)
    assert claim_next(Conn(), "w", SCOPE, pin) is None
    ((statement, params),) = asked
    for condition in ("tool_mode = %s", "tool_resource = %s", "model_pin::text"):
        assert condition in statement
    assert params == ("w", "sandbox", "crash-lab", pin.model_dump_json())


@pytest.mark.parametrize("command", ["worker", "recover", "show", "drop"])
@pytest.mark.parametrize("schema", ["praxis", "public", "praxis_test_x"])
def test_crash_lab_refuses_real_schemas(monkeypatch, command, schema) -> None:
    def never(*_, **__):
        raise AssertionError("it must refuse before connecting")

    monkeypatch.setattr(crash_lab, "connect", never)
    monkeypatch.setattr(crash_lab.recover, "main", never)
    rest = {"recover": ["list"], "show": ["r1"]}.get(command, [])
    with pytest.raises(ValueError, match="throwaway"):
        crash_lab.main([command, schema, *rest])


def test_crash_lab_matches_no_real_worker() -> None:
    real_pin = model_pin(model_options({}))
    assert crash_lab.PIN.provider != real_pin.provider
    assert crash_lab.SCOPE != server_scope(tool_settings({}))
    assert (ScriptedModel().pin, scripted_tools().scope) == (PIN, SCOPE)


def test_connection_always_verifies_the_server(monkeypatch) -> None:
    seen = {}

    def refuse(url, **options):
        seen.update(options)
        raise psycopg.OperationalError("host db.example, user postgres")

    monkeypatch.setattr(psycopg, "connect", refuse)
    settings = DatabaseSettings(
        url="postgresql://u:hunter2@h/db?sslmode=disable", ca_cert="/ca.crt"
    )
    with pytest.raises(StoreError) as caught:
        connect(settings)
    assert (seen["sslmode"], seen["sslrootcert"]) == ("verify-full", "/ca.crt")
    assert seen["autocommit"] is True
    assert str(caught.value) == "database OperationalError"


def test_state_is_rebuilt_exactly_from_its_columns(caps) -> None:
    """A run killed mid-step, which has the most to lose."""
    store, tools = InMemoryRunStore(), CountingTools()
    engine = Engine(model_dying_at(3), store, tools=tools)
    run_id = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    run_until_killed(engine, run_id)
    odd = {"b": "nul \x00, 日本", "a": [1.0, 10**20, None]}
    state = store.load(run_id).evolve(output=odd)
    assert state.step_turns and state.open_model_call

    text = _checkpoint(state)
    for pinned in ("config", "model_pin", "tool_scope"):
        assert f'"{pinned}":' not in text
    rebuilt = _rebuild(
        text,
        state.config.model_dump_json(),
        state.model_pin.model_dump_json(),
        state.tool_scope.mode,
        state.tool_scope.resource,
    )
    assert rebuilt == state
    assert list(rebuilt.output) == ["b", "a"]
