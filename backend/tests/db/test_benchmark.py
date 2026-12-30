"""The benchmark's lab on the real database, in a throwaway schema. Free:
the models are scripted. The rules are tested in ``tests/benchmark/``.
"""

import os

import pytest

from benchmarks.design import lab as module
from benchmarks.design.lab import LabError, PostgresLab, create_schema
from benchmarks.design.ledger import Ledger
from benchmarks.design.run import OwnerItem, Runner
from praxis.claude import model_pin
from praxis.db.connection import connect
from praxis.design.fake_model import FakeDesigner
from praxis.runtime.fake_model import FakeModel
from praxis.settings import database_settings
from tests.benchmark.flow import BLOCKED, BRIEF, READY, write_case
from tests.db.schemas import drop_test_schema, new_schema_name
from tests.design.processes import LIBRARY

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]


@pytest.fixture
def place(monkeypatch):
    """The benchmark's schema, under a throwaway name."""
    name = new_schema_name()
    monkeypatch.setattr(module, "SCHEMA", name)
    monkeypatch.setenv("PRAXIS_API_TOKEN", "replaced")
    settings = database_settings().model_copy(update={"schema_name": name})
    applied = create_schema()
    try:
        assert applied[-1] == "0008_owners_and_spending.sql"
        yield settings
    finally:
        with connect(settings) as conn:
            drop_test_schema(conn, name)


@pytest.fixture
def bench(place, tmp_path):
    designer, model = FakeDesigner(), FakeModel(LIBRARY.replies())
    designer.pin = model_pin(module.DESIGN_MODEL)
    model.pin = model_pin(module.RUN_MODEL)
    ledger = Ledger(tmp_path / "results")
    ledger.add("started")
    lab = PostgresLab(place, model, designer)
    runner = Runner({"refund": write_case(tmp_path)}, ledger, lab)

    def step(name, *arguments, replies=()):
        designer._replies = list(replies)
        return getattr(runner, name)("refund", *arguments).data

    return runner, lab, step


def test_existing_schema_is_never_reused(place) -> None:
    with pytest.raises(LabError, match="already exists"):
        create_schema()


def test_whole_case_in_its_own_schema(bench, place) -> None:
    runner, lab, step = bench
    assert step("extract", replies=[BRIEF])["outcome"] == "succeeded"
    assert step("resolve", ())["outcome"] == "confirmed"
    first = step("design", replies=BLOCKED)
    assert (first["outcome"], first["usage"]["cost_usd"]) == ("blocked", "0.024")
    decision = {"decision": {"text": "Not ours.", "withdraws": ["N4"]}}
    step("resolve", (OwnerItem.model_validate(decision),))
    assert step("design", replies=READY)["outcome"] == "ready_for_owner_review"
    assert step("run", {"issue_number": 7})["outcome"] == "succeeded"
    assert runner.reconcile().data == {
        "jobs": 4,
        "not_in_log": [],
        "not_in_database": [],
        "not_ended": [],
    }
    with connect(place) as conn:
        found = conn.execute(
            "select distinct tool_mode, tool_resource from runs"
        ).fetchall()
    assert found == [("sandbox", "benchmark")]


def test_dead_worker_is_recovered_without_another_call(
    bench, monkeypatch
) -> None:
    runner, lab, step = bench

    def die(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(lab._designer, "complete", die)
        with pytest.raises(KeyboardInterrupt):
            step("extract")
    entry = runner.recover().data
    assert (entry["outcome"], entry["technical"]) == ("interrupted", True)
    assert entry["usage"]["incomplete_calls"] == 1
