"""The worker loop with an in-memory store. Real processes and the real queue
are tested in ``tests/db/test_processes.py``.
"""

import os
import signal
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from praxis import worker
from praxis.db.store import Claim
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.store import ClaimLost, InMemoryRunStore, StoreError
from praxis.worker import RunLeftUnfinished, StopRequest, work
from tests.db.crash_lab import SCOPE, ScriptedModel, scripted_tools
from tests.tools.scripts import (
    TRIAGE_INPUT,
    sandbox,
    triage_config,
    triage_replies,
)

SECRET = "hunter2-planted"


@pytest.fixture
def line(monkeypatch, caps):
    """A queue in memory. Stops the worker when it is empty."""
    stop = StopRequest()
    store = InMemoryRunStore()
    waiting, asked = [], []

    def claim_next(conn, name, scope, pin):
        asked.append((name, scope, pin))
        return Claim(waiting.pop(0), uuid4()) if waiting else None

    def idle(seconds):
        assert seconds == worker.POLL_SECONDS
        stop.requested = True

    def add(model, tools):
        run_id = (
            Engine(model, store, tools=tools)
            .start(
                triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
            )
            .run_id
        )
        waiting.append(run_id)
        return run_id

    monkeypatch.setattr(worker, "claim_next", claim_next)
    monkeypatch.setattr(worker, "expire_due", lambda conn: [])
    # These runs were not started from an approved workflow.
    monkeypatch.setattr(worker, "pinned_tools", lambda conn, run_id: None)
    monkeypatch.setattr(worker, "PostgresRunStore", lambda conn, claim: store)
    monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=idle))
    caplog_level = worker.log.level
    worker.log.setLevel("INFO")
    yield SimpleNamespace(
        stop=stop, store=store, waiting=waiting, asked=asked, add=add
    )
    worker.log.setLevel(caplog_level)


def test_runs_every_waiting_job_then_waits(line) -> None:
    model, tools = ScriptedModel(), scripted_tools()
    ids = [line.add(model, tools) for _ in range(2)]
    work(None, model, tools, line.stop)
    assert [line.store.load(i).status for i in ids] == ["succeeded"] * 2
    # It asks only for work that matches its own tools and model settings.
    assert {(scope, pin) for _, scope, pin in line.asked} == {
        (SCOPE, model.pin)
    }
    assert len(line.asked) == 3


def test_no_new_job_after_a_stop_request(line) -> None:
    tools = sandbox()
    replies = triage_replies()
    script = replies["triage_writer"][0]

    def ask_to_stop(request):
        line.stop.requested = True
        return script(request)

    replies["triage_writer"] = [ask_to_stop]
    model = FakeModel(replies)
    first, second = line.add(model, tools), line.add(model, tools)
    work(None, model, tools, line.stop)
    assert line.store.load(first).status == "succeeded"
    assert line.store.load(second).status == "queued"
    assert line.waiting == [second]


def test_failed_run_does_not_stop_the_worker(line, caplog) -> None:
    def bug(request):
        raise RuntimeError(SECRET)

    model, tools = FakeModel({"investigator": [bug, bug]}), sandbox()
    ids = [line.add(model, tools) for _ in range(2)]
    work(None, model, tools, line.stop)
    assert {line.store.load(i).failure.code for i in ids} == {"internal_error"}
    assert "unexpected RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def break_saving(line, monkeypatch, error, after):
    """Let ``after`` more saves through, then fail one."""
    save, count = line.store.save, iter(range(after + 1))
    done = []

    def saving(state, events):
        if not done and next(count) == after:
            done.append(True)
            raise error
        save(state, events)

    monkeypatch.setattr(line.store, "save", saving)


def test_lost_claim_drops_the_run_and_goes_on(
    line, monkeypatch, caplog
) -> None:
    model, tools = ScriptedModel(), scripted_tools()
    lost, other = line.add(model, tools), line.add(model, tools)
    break_saving(line, monkeypatch, ClaimLost("x"), after=2)
    work(None, model, tools, line.stop)
    assert line.store.load(lost).status == "running"
    assert line.store.load(other).status == "succeeded"
    assert "was taken from this worker" in caplog.text


def test_database_failure_stops_the_worker(line, monkeypatch) -> None:
    model, tools = ScriptedModel(), scripted_tools()
    run, other = line.add(model, tools), line.add(model, tools)
    break_saving(line, monkeypatch, StoreError("x"), after=2)
    with pytest.raises(StoreError):
        work(None, model, tools, line.stop)
    # Left as last saved: not marked failed, and nothing else was started.
    assert line.store.load(run).status == "running"
    assert line.waiting == [other]


def test_run_that_was_refused_stops_the_worker(line) -> None:
    """Should not happen, because such a job is never claimed."""
    run_id = line.add(ScriptedModel(), scripted_tools())
    with pytest.raises(RunLeftUnfinished):
        work(None, FakeModel({}), scripted_tools(), line.stop)
    assert line.store.load(run_id).status == "queued"


def test_first_signal_asks_and_second_kills() -> None:
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        stop = StopRequest()
        stop.listen()
        os.kill(os.getpid(), signal.SIGTERM)
        assert stop.requested
        for number in before:
            assert signal.getsignal(number) == signal.SIG_DFL
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


# --- Starting up -----------------------------------------------------------------


@pytest.fixture
def start(monkeypatch):
    monkeypatch.setattr(StopRequest, "listen", lambda self: None)
    for name in list(os.environ):
        if name.startswith(("PRAXIS_", "ANTHROPIC_")):
            monkeypatch.delenv(name)

    def _start(**environ):
        for name, value in environ.items():
            monkeypatch.setenv(name, value)
        return worker.main()

    return _start


def test_missing_settings_are_named(start, caplog) -> None:
    assert start() == 1
    assert "ModelSettings: api_key" in caplog.text


def test_bad_setting_is_not_shown(start, caplog) -> None:
    code = start(ANTHROPIC_API_KEY="sk-planted", PRAXIS_TOOL_MODE=SECRET)
    assert code == 1
    assert "ToolSettings: mode" in caplog.text
    assert SECRET not in caplog.text and "sk-planted" not in caplog.text


def test_unreachable_database_is_reported_without_details(
    start, monkeypatch, caplog
) -> None:
    def refuse(*_, **__):
        raise psycopg.OperationalError(f"host db.example {SECRET}")

    monkeypatch.setattr(psycopg, "connect", refuse)
    code = start(
        ANTHROPIC_API_KEY="sk-planted",
        PRAXIS_DATABASE_URL="postgresql://u:p@h:5432/d",
        PRAXIS_DATABASE_CA_CERT="/ca.crt",
    )
    assert code == 1
    assert "database OperationalError" in caplog.text
    assert SECRET not in caplog.text


def test_every_round_first_ends_runs_nobody_answered(line, monkeypatch) -> None:
    rounds = []

    def expire_due(conn):
        rounds.append(len(line.asked))
        return ["r1"]

    monkeypatch.setattr(worker, "expire_due", expire_due)
    model, tools = ScriptedModel(), scripted_tools()
    line.add(model, tools)
    work(None, model, tools, line.stop)
    assert rounds == [0, 1]  # before looking for work, each time
