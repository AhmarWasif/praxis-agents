"""The operator command: what it asks for, prints and returns."""

from contextlib import nullcontext
from datetime import timedelta
from uuid import uuid4

import pytest

from praxis import recover
from praxis.db.design_queue import UnfinishedDesign
from praxis.db.queue import UnfinishedRun
from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.recovery import RecoveryRefused, interrupt
from praxis.runtime.store import InMemoryRunStore, StoreError
from tests.crash import CountingTools, model_dying_at, run_until_killed
from tests.tools.scripts import TRIAGE_INPUT, sandbox, triage_config, triage_replies

PIN = FakeModel({}).pin


@pytest.fixture
def calls(monkeypatch):
    """Records what reaches the queue; no database."""
    made = []

    def record(name):
        return lambda conn, run_id, **options: made.append(
            (name, run_id, options)
        )

    for name in ("interrupt", "resume", "fail"):
        monkeypatch.setattr(recover.queue, name, record(name))
    monkeypatch.setattr(
        recover.design_queue, "interrupt_design", record("interrupt_design")
    )
    monkeypatch.setattr(recover, "connect", lambda settings: nullcontext())
    monkeypatch.setattr(recover.queue, "unknown_writes", lambda conn: [])
    monkeypatch.setattr(recover, "_choices", lambda conn, run_id: "choose")
    return made


def run(*argv):
    return recover.main(argv, settings=object())


def test_commands_reach_the_queue(calls) -> None:
    assert run("interrupt", "r1") == 0
    assert run("interrupt", "r1", "--force") == 0
    assert run("resume", "r1") == 0
    assert run("fail", "r1") == 0
    assert run("interrupt-design", "t1") == 0
    assert run("interrupt-design", "t1", "--force") == 0
    assert calls == [
        ("interrupt", "r1", {"force": False}),
        ("interrupt", "r1", {"force": True}),
        ("resume", "r1", {}),
        ("fail", "r1", {}),
        ("interrupt_design", "t1", {"force": False}),
        ("interrupt_design", "t1", {"force": True}),
    ]


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (RecoveryRefused("its worker was active 5 s ago"), "refused: its worker"),
        (StoreError("database OperationalError"), "failed: database"),
    ],
)
def test_refusals_and_failures_return_1(
    calls, monkeypatch, capsys, error, text
) -> None:
    def refuse(*_, **__):
        raise error

    monkeypatch.setattr(recover.queue, "interrupt", refuse)
    assert run("interrupt", "r1") == 1
    printed = capsys.readouterr()
    assert text in printed.err and printed.out == ""


def test_missing_settings(monkeypatch, capsys) -> None:
    monkeypatch.delenv("PRAXIS_DATABASE_URL", raising=False)
    assert recover.main(["list"]) == 1
    assert "database settings" in capsys.readouterr().err


def crashed(caps, model, tools):
    store = InMemoryRunStore()
    engine = Engine(model, store, tools=tools)
    run_id = engine.start(
        triage_config(), TRIAGE_INPUT, catalog=tools.catalog, caps=caps
    ).run_id
    run_until_killed(engine, run_id)
    state, event = interrupt(store.load(run_id))
    store.save(state, [event])
    return store, run_id


def test_list_says_what_can_be_done(monkeypatch, capsys, caps) -> None:
    safe, safe_id = crashed(caps, model_dying_at(2), CountingTools())
    tools = CountingTools(die_in="github.get_issue")
    uncertain, uncertain_id = crashed(caps, FakeModel(triage_replies()), tools)
    stores = {safe_id: safe, uncertain_id: uncertain}

    class Reader:
        def __init__(self, conn):
            pass

        def load(self, run_id):
            return stores[run_id].load(run_id)

    def entry(run_id, status, job, name=None):
        return UnfinishedRun(
            run_id,
            status,
            job,
            name,
            timedelta(seconds=90),
            FakeModel({}).pin,
            sandbox().scope,
        )

    listed = [
        entry("r-queued", "queued", "queued"),
        entry("r-held", "running", "claimed", "worker-7"),
        entry(safe_id, "interrupted", None),
        entry(uncertain_id, "interrupted", None),
    ]
    monkeypatch.setattr(recover, "connect", lambda settings: nullcontext())
    monkeypatch.setattr(recover.queue, "unknown_writes", lambda conn: [])
    monkeypatch.setattr(recover.queue, "unfinished", lambda conn: listed)
    designs = [
        UnfinishedDesign(uuid4(), status, name, timedelta(seconds=70), PIN)
        for status, name in (("queued", None), ("running", "worker-8"))
    ]
    monkeypatch.setattr(recover, "PostgresRunStore", Reader)
    monkeypatch.setattr(
        recover.design_queue, "unfinished_designs", lambda conn: designs
    )
    assert run("list") == 0
    out = capsys.readouterr().out
    assert "waiting for a worker with these settings" in out
    assert "held by worker-7, last activity 90 s ago" in out
    assert "use `resume` or `fail`" in out
    assert "use `fail` (it is unknown whether tool call t1" in out
    assert "held by worker-8, last activity 70 s ago" in out
    assert "if its worker is dead: use `interrupt-design`" in out
    # It must not claim to know that a worker has crashed.
    assert "may be slow rather than dead" in out
    assert "ERR-" not in out and "INC-" not in out


def test_empty_list(monkeypatch, capsys) -> None:
    monkeypatch.setattr(recover, "connect", lambda settings: nullcontext())
    monkeypatch.setattr(recover.queue, "unknown_writes", lambda conn: [])
    monkeypatch.setattr(recover.queue, "unfinished", lambda conn: [])
    designs = []
    monkeypatch.setattr(
        recover.design_queue, "unfinished_designs", lambda conn: designs
    )
    assert run("list") == 0
    assert capsys.readouterr().out == "no unfinished runs\n"


def test_a_design_task_cannot_be_resumed(calls, capsys) -> None:
    with pytest.raises(SystemExit):
        run("resume-design", "t1")
    assert calls == []
