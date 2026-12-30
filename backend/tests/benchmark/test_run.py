"""The benchmark's steps, log and budget. Scripted models, nothing paid."""

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from benchmarks.design import lab as lab_module
from benchmarks.design.contracts import load_case
from benchmarks.design.freeze import ADMISSION_LIMIT_USD
from benchmarks.design.lab import (
    DESIGN_MODEL,
    RUN_MODEL,
    SCHEMA,
    SCOPE,
    Job,
    LabError,
    assert_harmless,
    check_only_job,
    check_settings,
)
from benchmarks.design.ledger import Ledger, LedgerError
from benchmarks.design.run import (
    OwnerItem,
    Refused,
    Runner,
    open_step,
    reserve,
    show_status,
    spent,
)
from praxis.runtime.model import ModelError
from praxis.runtime.store import StoreError
from praxis.settings import DatabaseSettings, ModelOptions
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.issues import issue_catalog
from praxis.tools.sandbox import demo_dispatcher
from praxis.workflow.tools import ToolCatalog, ToolDeclaration
from tests.benchmark.flow import (
    BLOCKED,
    BRIEF,
    CASE,
    READY,
    WITHDRAW,
    PUBLISHED_OR_SKIPPED,
    MemoryLab,
    write_case,
)

LOST = ModelError("x", kind="Lost", retryable=False, may_be_billed=True)
PREPARED = {"answer": "W1", "decision": {"text": WITHDRAW, "withdraws": ["N4"]}}
FREE = {"decision": {"text": "Not ours.", "withdraws": ["N4"]}}


def items(*given):
    return tuple(OwnerItem.model_validate(item) for item in given)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    memory = MemoryLab(monkeypatch)
    ledger = Ledger(tmp_path / "results")
    ledger.add("started")

    def runner(limit=Decimal(ADMISSION_LIMIT_USD), **changes):
        folder = tmp_path / f"inputs{len(list(tmp_path.iterdir()))}"
        cases = {
            "refund": write_case(folder, case={**CASE, **changes}),
            "triage": write_case(folder, "triage", case={**CASE, **changes}),
        }
        return Runner(cases, ledger, memory, limit_usd=limit)

    def step(name, *arguments, replies=(), with_=None):
        memory.replies = list(replies)
        return getattr(with_ or made, name)("refund", *arguments)

    made = runner()
    return SimpleNamespace(
        lab=memory, ledger=ledger, runner=made, make=runner, step=step
    )


def kinds(bench):
    return [(e.kind, e.step) for e in bench.ledger.entries()][1:]


def to_blocked(bench):
    bench.step("extract", replies=[BRIEF])
    bench.step("resolve", ())
    return bench.step("design", replies=BLOCKED)


def to_ready(bench):
    to_blocked(bench)
    bench.step("resolve", items(FREE))
    return bench.step("design", replies=READY)


# --- The whole way ----------------------------------------------------------------


def test_from_documents_to_a_run_with_everything_kept(bench) -> None:
    first = to_blocked(bench)
    assert (first.data["outcome"], first.data["phase"]) == ("blocked", "first_pass")
    assert bench.step("resolve", items(FREE)).data["phase"] == "owner_assisted"
    second = bench.step("design", replies=READY)
    assert second.data["outcome"] == "ready_for_owner_review"
    assert (second.data["phase"], second.data["round"]) == ("owner_assisted", 1)
    ran = bench.step("run", {"issue_number": 7})
    assert ran.data["outcome"] == "succeeded"
    assert ran.data["usage"]["model_calls"] > 0

    entries = bench.ledger.entries()
    ended = [e for e in entries if e.kind == "ended"]
    assert [e.step for e in ended] == [
        *("extract", "resolve", "design", "resolve", "design", "run"),
    ]
    kept = bench.ledger.read(ran.data["file"], ran.data["sha256"])
    assert kept["run"]["tool_mode"] == "sandbox"
    usage = first.data["usage"]
    assert (usage["model_calls"], usage["input_tokens"]) == (2, 2_000)
    assert usage["cost_usd"] == "0.024"
    assert spent(entries) == (Decimal("0.060"), 0)
    assert "ready_for_owner_review" in show_status(entries)
    found = bench.runner.reconcile().data
    assert found == {
        "jobs": 4,
        "not_in_log": [],
        "not_in_database": [],
        "not_ended": [],
    }


def test_request_is_logged_before_anything_is_sent(bench) -> None:
    bench.lab.crash = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        bench.step("extract")
    assert kinds(bench) == [
        ("sent", "extract"),
        ("created", "extract"),
        ("created", "extract"),
    ]


@pytest.mark.parametrize("name", PUBLISHED_OR_SKIPPED)
def test_praxis_reads_our_documents_exactly_as_the_benchmark_does(
    bench, name
) -> None:
    """Otherwise the expected words could be looked up in another text."""
    loaded = load_case(name)
    runner = Runner({name: loaded}, bench.ledger, bench.lab)
    bench.lab.replies = [LOST]  # only the upload matters here
    assert runner.extract(name).data["outcome"] == "failed: model_error"
    read = {used.fingerprint for used in bench.lab.designs.used.values()}
    assert read == {loaded.sources.fingerprint}


# --- Rules ------------------------------------------------------------------------


def test_results_are_never_repeated(bench) -> None:
    to_blocked(bench)
    before = len(bench.lab.designs.tasks)
    for name, message in (("extract", "never repeated"), ("design", "resolve")):
        with pytest.raises(Refused, match=message):
            bench.step(name)
    assert len(bench.lab.designs.tasks) == before


@pytest.mark.parametrize("reply", [{"nonsense": True}])
def test_rejected_brief_is_a_result(bench, reply) -> None:
    entry = bench.step("extract", replies=[reply] * 3)
    assert entry.data["outcome"] == "failed: reply_rejected"
    with pytest.raises(Refused, match="never repeated"):
        bench.step("extract")
    with pytest.raises(Refused, match="no brief"):
        bench.step("resolve", ())


def test_provider_failure_may_be_repeated_once(bench) -> None:
    first = bench.step("extract", replies=[LOST])
    assert first.data["technical"] is True
    assert first.data["usage"]["incomplete_calls"] == 1
    bench.step("extract", replies=[LOST])
    with pytest.raises(Refused, match="already repeated"):
        bench.step("extract", replies=[BRIEF])


def test_lost_review_may_be_repeated_for_the_same_round(bench) -> None:
    bench.step("extract", replies=[BRIEF])
    bench.step("resolve", ())
    entry = bench.step("design", replies=[BLOCKED[0], LOST])
    assert (entry.data["outcome"], entry.data["technical"]) == ("unreviewed", True)
    again = bench.step("design", replies=BLOCKED)
    assert (again.data["phase"], again.data["round"]) == ("first_pass", 0)


def test_owner_rounds_are_limited(bench) -> None:
    to_blocked(bench)
    with pytest.raises(Refused, match="needs a decision"):
        bench.step("resolve", ())
    for number in range(2):
        words = {"text": "Clearer.", "corrects": {"summary": f"Text {number}."}}
        bench.step("resolve", items({"decision": words}))
        bench.step("design", replies=BLOCKED)
    with pytest.raises(Refused, match="no owner round"):
        bench.step("resolve", items(FREE))


def test_case_without_owner_rounds_ends_after_the_first_design(bench) -> None:
    runner = bench.make(owner_rounds=0)
    bench.step("extract", replies=[BRIEF], with_=runner)
    bench.step("resolve", (), with_=runner)
    bench.step("design", replies=BLOCKED, with_=runner)
    with pytest.raises(Refused, match="no owner round"):
        bench.step("resolve", items(FREE), with_=runner)


@pytest.mark.parametrize(
    "item",
    [
        FREE,
        {**PREPARED, "answer": "W9"},
        {"answer": "W1", "decision": {"text": "Other words.", "withdraws": ["N4"]}},
        {
            "answer": "W1",
            "decision": {
                "text": WITHDRAW,
                "adds": [{"statement": "New.", "applicability": "Always so."}],
            },
        },
        {
            "answer": "W1",
            "decision": {"text": WITHDRAW, "corrects": {"summary": "Other."}},
        },
    ],
)
def test_first_pass_allows_only_prepared_answers(bench, item) -> None:
    bench.step("extract", replies=[BRIEF])
    with pytest.raises(Refused, match="prepared"):
        bench.step("resolve", items(item))
    assert bench.step("resolve", items(PREPARED)).data["outcome"] == "confirmed"


def test_refused_decision_is_kept_and_can_be_corrected(bench) -> None:
    bench.step("extract", replies=[BRIEF])
    wrong = {**PREPARED, "decision": {"text": WITHDRAW, "withdraws": ["N9"]}}
    entry = bench.step("resolve", items(wrong))
    assert entry.data["outcome"] == "decision_refused"
    assert bench.step("resolve", items(PREPARED)).data["outcome"] == "confirmed"


def test_run_uses_only_known_facts_and_a_ready_design(bench) -> None:
    to_blocked(bench)
    with pytest.raises(Refused, match="not ready"):
        bench.step("run", {"issue_number": 7})
    bench.step("resolve", items(FREE))
    bench.step("design", replies=READY)
    with pytest.raises(Refused, match="run_facts"):
        bench.step("run", {"issue_number": 8})
    bench.step("run", {"issue_number": 7})
    for name, arguments in (("run", ({"issue_number": 7},)), ("design", ())):
        with pytest.raises(Refused):
            bench.step(name, *arguments)


def test_closed_case_takes_no_more_steps(bench) -> None:
    with pytest.raises(Refused, match="say why"):
        bench.runner.close("refund", " ")
    bench.runner.close("refund", "No prepared answer.")
    with pytest.raises(Refused, match="closed"):
        bench.step("extract", replies=[BRIEF])


# --- Budget -----------------------------------------------------------------------


def test_reserve_assumes_every_call_and_a_full_reply() -> None:
    # 3 calls of 16,000 tokens at $10, and 152,000 tokens at $2.50.
    assert reserve(DESIGN_MODEL, 3, 200_000) == Decimal("0.86")
    assert reserve(DESIGN_MODEL, 3, 10_000) == Decimal("0.1")


def test_task_over_the_limit_is_not_sent_but_is_recorded(bench) -> None:
    small = bench.make(limit=Decimal("0.85"))
    with pytest.raises(Refused, match="admission limit"):
        bench.step("extract", with_=small)
    assert kinds(bench) == [("not_admitted", "extract")]
    assert bench.lab.projects.projects == {}


def test_the_owners_limit_is_five_dollars_and_no_command_changes_it(bench) -> None:
    assert ADMISSION_LIMIT_USD == 5
    runner = Runner(bench.runner._cases, bench.ledger, bench.lab)
    # A design reserves $1.96. Spending is faked, because it is only added up.
    usage = {"cost_usd": "3.10", "assumed_tokens": 0, "model": DESIGN_MODEL.model}
    bench.step("extract", replies=[BRIEF])
    bench.step("resolve", ())
    bench.ledger.add("ended", "triage", "extract", usage=usage)
    for _ in range(2):  # asking again does not help
        with pytest.raises(Refused, match="admission limit"):
            runner.design("refund")
    last = bench.ledger.entries()[-1]
    assert (last.kind, last.data["limit_usd"]) == ("not_admitted", "5")


def test_finished_lost_and_reserved_money_are_added_up(bench) -> None:
    bench.step("extract", replies=[LOST])  # $0.01 allowed for the lost call
    bench.step("extract", replies=[BRIEF])  # $0.012 spent
    bench.step("resolve", ())
    total = Decimal("0.01") + Decimal("0.012") + Decimal("1.96")
    just_short = Runner(
        *(bench.runner._cases, bench.ledger, bench.lab),
        limit_usd=total - Decimal("0.000001"),
    )
    with pytest.raises(Refused, match="admission limit"):
        just_short.design("refund")
    refused = bench.ledger.entries()[-1].data
    assert {k: Decimal(v) for k, v in refused.items()} == {
        "spent_usd": Decimal("0.012"),
        "allowance_usd": Decimal("0.01"),
        "reserve_usd": Decimal("1.96"),
        "limit_usd": total - Decimal("0.000001"),
    }
    exact = Runner(
        *(bench.runner._cases, bench.ledger, bench.lab), limit_usd=total
    )
    bench.lab.replies = list(BLOCKED)
    assert exact.design("refund").data["outcome"] == "blocked"


def test_lost_calls_count_against_the_limit(bench) -> None:
    bench.step("extract", replies=[LOST])
    known, extra = spent(bench.ledger.entries())
    assert (known, extra) == (0, Decimal("0.01"))  # 1,000 tokens at $10
    tight = bench.make(limit=Decimal("0.865"))  # the reserve alone would fit
    with pytest.raises(Refused, match="admission limit"):
        bench.step("extract", with_=tight)


# --- Crashes ----------------------------------------------------------------------


def test_crashed_step_blocks_everything_until_recovered(bench) -> None:
    bench.lab.crash = StoreError("gone")
    with pytest.raises(StoreError):
        bench.step("extract")
    bench.lab.crash = None
    with pytest.raises(Refused, match="recover"):
        bench.runner.extract("triage")
    task = next(iter(bench.lab.designs.tasks.values()))
    bench.lab.designs._change(task, status="running")
    entry = bench.runner.recover()
    assert (entry.data["outcome"], entry.data["technical"]) == ("interrupted", True)
    assert bench.step("extract", replies=[BRIEF]).data["outcome"] == "succeeded"
    with pytest.raises(Refused, match="no step is open"):
        bench.runner.recover()


def test_recover_continues_a_job_nobody_had_started(bench) -> None:
    bench.lab.crash = StoreError("gone")
    with pytest.raises(StoreError):
        bench.step("extract")
    bench.lab.crash, bench.lab.replies = None, [BRIEF]
    assert bench.runner.recover().data["outcome"] == "succeeded"


def test_recover_when_nothing_was_created(bench) -> None:
    bench.ledger.add("sent", "refund", "extract", phase="first_pass")
    assert open_step(bench.ledger.entries())
    assert bench.runner.recover().data["outcome"] == "not_created"


def test_job_missing_from_the_log_is_noticed(bench) -> None:
    bench.step("extract", replies=[BRIEF])
    jobs = bench.lab.jobs()
    bench.lab.jobs = lambda: (*jobs, Job("task", "hidden", "succeeded"))
    assert bench.runner.reconcile().data["not_in_log"] == ["hidden"]
    bench.lab.jobs = lambda: ()
    assert len(bench.runner.reconcile().data["not_in_database"]) == 1


# --- The log ----------------------------------------------------------------------


def lines_of(bench):
    path = bench.ledger.folder / "attempts.jsonl"
    return path, path.read_text().splitlines(keepends=True)


@pytest.mark.parametrize("change", ["remove", "alter", "swap"])
def test_changed_log_is_refused(bench, change) -> None:
    bench.step("extract", replies=[BRIEF])
    path, lines = lines_of(bench)
    if change == "remove":
        del lines[2]
    elif change == "alter":
        lines[1] = lines[1].replace("first_pass", "second_try")
    else:
        lines[1], lines[2] = lines[2], lines[1]
    path.write_text("".join(lines))
    with pytest.raises(LedgerError):
        bench.ledger.entries()


def test_changed_or_missing_result_is_refused(bench) -> None:
    entry = bench.step("extract", replies=[BRIEF])
    path = bench.ledger.folder / entry.data["file"]
    path.write_text(path.read_text().replace("succeeded", "failed"))
    with pytest.raises(LedgerError, match="changed"):
        bench.ledger.entries()
    path.unlink()
    with pytest.raises(LedgerError, match="missing"):
        bench.ledger.entries()


def test_file_that_is_not_in_the_log_is_listed(bench) -> None:
    bench.step("extract", replies=[BRIEF])
    (bench.ledger.folder / "steps" / "extra.json").write_text("{}")
    assert bench.ledger.unlisted_files() == ("steps/extra.json",)


# --- Isolation --------------------------------------------------------------------


def test_worker_refuses_any_other_open_job() -> None:
    mine, done = Job("task", "a", "queued"), Job("run", "b", "succeeded")
    check_only_job((mine, done), "a")
    for others in ((), (mine, Job("run", "c", "queued")), (done,)):
        with pytest.raises(LabError):
            check_only_job(others, "a")


def test_only_the_benchmarks_own_harmless_tools() -> None:
    with pytest.raises(LabError, match="own sandbox"):
        assert_harmless(demo_dispatcher())
    writer = ToolDeclaration(
        id="github.add_label",
        description="Label.",
        effect="write",
        requires_approval=True,
    )
    with pytest.raises(LabError, match="writes"):
        assert_harmless(
            ToolDispatcher(
                ToolCatalog([*issue_catalog(), writer]),
                {t.id: lambda *_: {} for t in issue_catalog()},
                SCOPE,
            )
        )


def test_live_mode_and_other_settings_are_refused() -> None:
    check_settings(DESIGN_MODEL, RUN_MODEL, "sandbox")
    with pytest.raises(LabError, match="live"):
        check_settings(DESIGN_MODEL, RUN_MODEL, "live")
    other = ModelOptions(**{**dict(DESIGN_MODEL), "effort": "high"})
    with pytest.raises(LabError, match="PRAXIS_DESIGN"):
        check_settings(other, RUN_MODEL, "sandbox")
    with pytest.raises(LabError, match="PRAXIS_MODEL"):
        check_settings(DESIGN_MODEL, other, "sandbox")


def test_no_other_schema_can_be_used() -> None:
    assert SCHEMA == "praxis_benchmark_02"  # that of 01 is never opened again
    settings = DatabaseSettings(url="postgresql://x", ca_cert="x")
    with pytest.raises(LabError, match="schema"):
        lab_module.PostgresLab(settings, None, None)


def test_api_has_no_way_to_run_unreviewed_workflows(bench) -> None:
    assert bench.lab.api.post("/runs", json={}).status_code in (404, 405)
    without = bench.lab.api.get("/projects/x", headers={"Authorization": "no"})
    assert without.status_code == 401


def test_log_holds_no_document_text(bench) -> None:
    to_blocked(bench)
    _, lines = lines_of(bench)
    assert "legal team" not in json.dumps(lines)
