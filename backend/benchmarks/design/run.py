"""Runs the benchmark, one step at a time, and logs every attempt.

Usage, from backend/: python -m benchmarks.design.run COMMAND

    setup                       free: create the benchmark's own schema
    status                      free, offline: what was done and what it cost
    extract CASE                PAID: documents to first brief
    resolve CASE [FILE.json]    free: the owner's decisions, then confirm
    design CASE                 PAID: Architect and Reviewer
    run CASE FILE.json          PAID: approve the last design and run it once
    close CASE REASON           free: no more steps for this case
    recover                     free: end a step whose process died
    reconcile                   free: compare the log with the database

RULES.md says what may be repeated, decided and answered, and when.
"""

import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from pydantic import ValidationError

from benchmarks.design.contracts import (
    CASE_IDS,
    LoadedCase,
    PreparedAnswer,
    load_case,
    read_json,
)
from benchmarks.design.freeze import (
    ADMISSION_LIMIT_USD,
    DESIGN_MODEL,
    RUN_MODEL,
    Freeze,
    FreezeError,
)
from benchmarks.design.lab import Lab, LabError, create_schema, open_lab
from benchmarks.design.ledger import Entry, Ledger, LedgerError
from praxis.design.brief import OwnerDecision
from praxis.design.calls import DesignBudget
from praxis.design.readiness import RefinementBudget
from praxis.runtime.pricing import PRICES
from praxis.runtime.store import StoreError
from praxis.settings import ModelOptions
from praxis.worker import RunLeftUnfinished
from praxis.workflow.fields import ContractModel

MILLION = Decimal(1_000_000)


class Refused(RuntimeError):
    """The rules do not allow this step. Nothing was sent."""


# --- What has happened so far -------------------------------------------------


@dataclass(frozen=True)
class CaseHistory:
    """The finished steps of one case, in order."""

    steps: tuple[Entry, ...]
    closed: Entry | None

    def of(self, step: str) -> list[Entry]:
        return [entry for entry in self.steps if entry.step == step]

    @property
    def extraction(self) -> Entry | None:
        """The attempt that counts: the repeat, if there was one."""
        return (self.of("extract") or [None])[-1]

    @property
    def confirmed(self) -> Entry | None:
        """The last confirmation, if no design was made from it yet."""
        done = [e for e in self.of("resolve") if e.data["outcome"] == "confirmed"]
        designs = [e for e in self.of("design") if not e.data["technical"]]
        if not done or (designs and designs[-1].n > done[-1].n):
            return None
        return done[-1]

    def design(self, round_: int) -> Entry | None:
        """The design of one round: 0 is the first pass."""
        made = [e for e in self.of("design") if e.data["round"] == round_]
        return made[-1] if made else None

    @property
    def last_design(self) -> Entry | None:
        return (self.of("design") or [None])[-1]


def history(entries: tuple[Entry, ...], case_id: str) -> CaseHistory:
    mine = [e for e in entries if e.case == case_id]
    closed = [e for e in mine if e.kind == "closed"]
    return CaseHistory(
        tuple(e for e in mine if e.kind == "ended"),
        closed[-1] if closed else None,
    )


def open_step(entries: tuple[Entry, ...]) -> tuple[Entry, list[Entry]] | None:
    """A step that was sent and never ended, with the IDs it was given."""
    sent = [e for e in entries if e.kind == "sent"]
    if not sent or any(
        e.kind == "ended" and e.n > sent[-1].n for e in entries
    ):
        return None
    created = [e for e in entries if e.kind == "created" and e.n > sent[-1].n]
    return sent[-1], created


# --- Cost ---------------------------------------------------------------------


def allowance(usage: Mapping[str, Any], model: str) -> Decimal:
    """For calls whose reply was lost: every assumed token at output price."""
    return usage["assumed_tokens"] * PRICES[model].output / MILLION


def spent(entries: tuple[Entry, ...]) -> tuple[Decimal, Decimal]:
    """Estimated cost of finished steps, and the allowance for lost calls."""
    known, extra = Decimal(0), Decimal(0)
    for entry in entries:
        if usage := entry.data.get("usage"):
            known += Decimal(usage["cost_usd"])
            extra += allowance(usage, usage["model"])
    return known, extra


def reserve(options: ModelOptions, max_calls: int, max_tokens: int) -> Decimal:
    """A high estimate for one task: every call used, every reply full, and
    the rest of the token limit as input at the dearest input price.
    """
    price = PRICES[options.model]
    output = min(max_calls * options.max_output_tokens, max_tokens)
    return (
        output * price.output
        + (max_tokens - output) * max(price.input, price.cache_write)
    ) / MILLION


# --- The steps ----------------------------------------------------------------


class OwnerItem(ContractModel):
    """One decision, and the prepared answer its words come from."""

    answer: str | None = None
    decision: OwnerDecision


class Runner:
    def __init__(
        self,
        cases: Mapping[str, LoadedCase],
        ledger: Ledger,
        lab: Lab,
        *,
        limit_usd: Decimal = Decimal(ADMISSION_LIMIT_USD),
    ) -> None:
        self._cases, self._ledger, self._lab = cases, ledger, lab
        self._limit = limit_usd

    def extract(self, case_id: str) -> Entry:
        loaded, past = self._ready_for(case_id)
        _may_repeat(past.of("extract"), "the brief")
        budget = DesignBudget()
        price = reserve(DESIGN_MODEL, budget.max_calls, budget.max_total_tokens)
        self._admit(case_id, "extract", price)
        self._ledger.add("sent", case_id, "extract", phase="first_pass")
        path = "/projects/" + self._post(
            "/projects",
            {"name": f"Benchmark: {case_id}", "objective": loaded.case.objective},
        )["id"]
        self._ledger.add("created", case_id, "extract", path=path)
        for document, content in zip(loaded.case.documents, loaded.contents):
            if document.sent_as == "paste":
                body = {"text": content.decode()}
                self._post(f"{path}/documents/text", body)
            else:
                self._post(
                    f"{path}/documents",
                    content=content,
                    headers={"X-File-Name": quote(document.file)},
                )
        project = self._get(path)
        fingerprint = project["sources"]["fingerprint"]
        if fingerprint != loaded.sources.fingerprint:
            raise LabError("Praxis read other documents than the frozen ones")
        body = {
            "sources_revision": project["sources"]["revision"],
            "last_task_id": None,
        }
        task_id = self._post(f"{path}/briefs", body)["task_id"]
        return self._work(case_id, "extract", "task", task_id)

    def resolve(self, case_id: str, items: tuple[OwnerItem, ...]) -> Entry:
        """Record the owner's decisions and confirm the brief."""
        loaded, past = self._ready_for(case_id)
        if past.confirmed:
            raise Refused("the brief is confirmed; ask for the design")
        if not past.extraction or past.extraction.data["outcome"] != "succeeded":
            raise Refused("there is no brief yet")
        round_ = self._next_round(loaded, past)
        if round_ and not items:
            raise Refused("another round needs a decision by the owner")
        if not round_:
            for item in items:
                check_prepared(item, loaded.answers.answers)
        brief = self._latest_brief(past)
        phase = _phase(round_)
        self._ledger.add("sent", case_id, "resolve", phase=phase)
        content = {
            "items": [item.model_dump(mode="json") for item in items],
            "refused": None,
        }
        outcome = None
        if items:
            reply = self._lab.api.post(
                f"/briefs/{brief['id']}/decisions",
                json={
                    "expected_sha256": brief["sha256"],
                    "decisions": [
                        i.decision.model_dump(mode="json") for i in items
                    ],
                },
            )
            if reply.status_code == 201:
                brief = reply.json()
            else:
                outcome, content["refused"] = "decision_refused", _said(reply)
        if outcome is None:
            reply = self._lab.api.post(
                f"/briefs/{brief['id']}/confirm",
                json={"expected_sha256": brief["sha256"]},
            )
            if reply.status_code == 200:
                outcome = "confirmed"
            else:
                outcome, content["refused"] = "not_confirmed", _said(reply)
        content["brief"] = self._get(f"/briefs/{brief['id']}")
        return self._ledger.add_with_file(
            *("ended", case_id, "resolve", content),
            outcome=outcome,
            phase=phase,
            round=round_,
            technical=False,
        )

    def design(self, case_id: str) -> Entry:
        loaded, past = self._ready_for(case_id)
        last = past.last_design
        if last and last.data["technical"]:
            round_ = last.data["round"]
            _may_repeat(
                [e for e in past.of("design") if e.data["round"] == round_],
                "the design",
            )
        else:
            round_ = self._next_round(loaded, past)
        if not past.confirmed:
            raise Refused("confirm the brief with `resolve` first")
        budget = RefinementBudget()
        price = reserve(DESIGN_MODEL, budget.max_calls, budget.max_total_tokens)
        self._admit(case_id, "design", price)
        brief = self._get(f"/briefs/{self._latest_brief(past)['id']}")
        path = f"/projects/{brief['project_id']}"
        last_task = self._get(f"{path}/briefs")["last_task"]["id"]
        self._ledger.add(
            *("sent", case_id, "design"), phase=_phase(round_), round=round_
        )
        answered = {
            name
            for decision in brief["brief"]["decisions"]
            for name in OwnerDecision.model_validate(decision).answers
        }
        body = {
            "expected_sha256": brief["sha256"],
            "last_task_id": last_task,
            "acknowledged_question_ids": [
                q["id"]
                for q in brief["brief"]["questions"]
                if q["id"] not in answered
            ],
        }
        task_id = self._post(f"/briefs/{brief['id']}/designs", body)["task_id"]
        return self._work(case_id, "design", "task", task_id)

    def run(self, case_id: str, task_input: dict[str, Any]) -> Entry:
        """Approve the last design, as the owner, and run it."""
        loaded, past = self._ready_for(case_id, running=True)
        _may_repeat(past.of("run"), "the run")
        last = past.last_design
        if not last or last.data["outcome"] != "ready_for_owner_review":
            raise Refused("the last design is not ready for approval")
        facts = list(loaded.case.run_facts.values())
        if not facts:
            raise Refused("this case is never run")
        if any(value not in facts for value in task_input.values()):
            raise Refused("a run may use only the values in run_facts")
        version = self._read(last)["version"]
        limits = version["workflow"]["limits"]
        self._admit(
            *(case_id, "run"),
            reserve(
                RUN_MODEL, limits["max_model_calls"], limits["max_total_tokens"]
            ),
        )
        self._ledger.add("sent", case_id, "run", input=task_input)
        path = f"/workflow-versions/{version['id']}"
        self._post(
            f"{path}/approve",
            {
                "expected_draft_sha256": version["draft_sha256"],
                "accepted_need_ids": [
                    gap["need_id"] for gap in version["needs_acceptance"]
                ],
            },
        )
        body = {"request_id": str(uuid4()), "input": task_input}
        run_id = self._post(f"{path}/runs", body)["run_id"]
        return self._work(case_id, "run", "run", run_id)

    def close(self, case_id: str, reason: str) -> Entry:
        self._ready_for(case_id, running=True)
        if not reason.strip():
            raise Refused("say why")
        return self._ledger.add("closed", case_id, reason=reason)

    def recover(self) -> Entry:
        """Bring the log up to date after a crash. Repeats no model call."""
        found = open_step(self._ledger.entries())
        if not found:
            raise Refused("no step is open")
        sent, created = found
        ids = {e.data["job"] for e in created if "job" in e.data}
        ids |= self._unlogged()
        if len(ids) > 1:
            raise LabError("more than one job is open; look at the database")
        if not ids:
            return self._ledger.add(
                *("ended", sent.case, sent.step),
                **_place(sent),
                outcome="not_created",
                technical=True,
            )
        (job,) = [j for j in self._lab.jobs() if j.id in ids]
        if job.status == "queued":  # nothing was sent to a model yet
            self._lab.work(job.id, self._cases[sent.case].case)
        elif not job.ended:
            self._lab.end(job)
        return self._finish(sent, job.kind, job.id)

    def reconcile(self) -> Entry:
        """Every job in the database must be in the log, and the reverse."""
        entries = self._ledger.entries()
        logged = {e.data["job"] for e in entries if "job" in e.data}
        jobs = self._lab.jobs()
        there = {job.id for job in jobs}
        return self._ledger.add(
            "reconciled",
            jobs=len(there),
            not_in_log=sorted(there - logged),
            not_in_database=sorted(logged - there),
            not_ended=sorted(job.id for job in jobs if not job.ended),
        )

    # --- Helpers

    def _ready_for(
        self, case_id: str, running: bool = False
    ) -> tuple[LoadedCase, CaseHistory]:
        entries = self._ledger.entries()
        if not entries:
            raise Refused("run `setup` first")
        if open_step(entries):
            raise Refused("a step did not end; run `recover` first")
        if case_id not in self._cases:
            raise Refused(f"no such case: {case_id}")
        past = history(entries, case_id)
        if past.closed:
            raise Refused("this case is closed")
        if past.of("run") and not running:
            raise Refused("this case has already been run")
        return self._cases[case_id], past

    def _next_round(self, loaded: LoadedCase, past: CaseHistory) -> int:
        last = past.last_design
        if last is None:
            return 0
        if last.data["technical"]:
            return last.data["round"]
        if last.data["round"] >= loaded.case.owner_rounds:
            raise Refused("no owner round is left for this case")
        return last.data["round"] + 1

    def _admit(self, case_id: str, step: str, price: Decimal) -> None:
        """Before each paid task. An estimate cannot stop one in progress."""
        known, extra = spent(self._ledger.entries())
        figures = {
            "spent_usd": str(known),
            "allowance_usd": str(extra),
            "reserve_usd": str(price),
            "limit_usd": str(self._limit),
        }
        if known + extra + price > self._limit:
            self._ledger.add("not_admitted", case_id, step, **figures)
            raise Refused(f"over the admission limit: {figures}")

    def _latest_brief(self, past: CaseHistory) -> dict[str, Any]:
        made = [e for e in past.steps if e.step in ("extract", "resolve")]
        return self._read(made[-1])["brief"]

    def _read(self, entry: Entry) -> dict[str, Any]:
        return self._ledger.read(entry.data["file"], entry.data["sha256"])

    def _unlogged(self) -> set[str]:
        logged = {e.data.get("job") for e in self._ledger.entries()}
        return {job.id for job in self._lab.jobs() if job.id not in logged}

    def _work(self, case_id: str, step: str, kind: str, job_id: str) -> Entry:
        self._ledger.add("created", case_id, step, job=job_id)
        self._lab.work(job_id, self._cases[case_id].case)
        sent, _ = open_step(self._ledger.entries())
        return self._finish(sent, kind, job_id)

    def _finish(self, sent: Entry, kind: str, job_id: str) -> Entry:
        """Save everything the API says about a job that has ended."""
        if kind == "task":
            content, data = self._task_result(job_id)
        else:
            content, data = self._run_result(job_id, sent.data["input"])
        return self._ledger.add_with_file(
            *("ended", sent.case, sent.step, content), **_place(sent), **data
        )

    def _task_result(self, task_id: str) -> tuple[dict, dict]:
        task = self._get(f"/design-tasks/{task_id}")
        events = self._get(f"/design-tasks/{task_id}/events")["events"]
        brief_id = task["brief_id"] or task["designed_for_brief_id"]
        version = task["version_id"]
        content = {
            "task": task,
            "events": events,
            "brief": self._get(f"/briefs/{brief_id}") if brief_id else None,
            "version": version and self._get(f"/workflow-versions/{version}"),
        }
        outcome, technical = task["status"], task["status"] == "interrupted"
        if outcome == "failed":
            outcome = f"failed: {task['failure_code']}"
            technical = task["failure_code"] == "model_error"
        elif content["version"]:
            outcome = content["version"]["readiness"]
            technical = (
                outcome == "unreviewed"
                and content["version"]["stopped"] == "model_error"
            )
        ended = [e["details"] for e in events if e["type"] == "call_ended"]
        usage = task["usage"]
        return content, {
            "job": task_id,
            "outcome": outcome,
            "technical": technical,
            "usage": {
                "model": task["model"],
                "model_calls": usage["model_calls"],
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "cost_usd": str(usage["cost_usd"]),
                "incomplete_calls": usage["unmeasured_calls"],
                "assumed_tokens": usage["assumed_tokens"],
                "model_seconds": round(
                    sum(e.get("seconds", 0) for e in ended), 3
                ),
                "total_seconds": _seconds(task["created_at"], task["ended_at"]),
            },
        }

    def _run_result(self, run_id: str, given: dict) -> tuple[dict, dict]:
        run = self._get(f"/runs/{run_id}")
        events = self._get(f"/runs/{run_id}/events")["events"]
        outcome, code = run["status"], None
        if outcome == "failed":
            code = run["failure"]["code"]
            outcome = f"failed: {code}"
        usage = run["usage"]
        return {"input": given, "run": run, "events": events}, {
            "job": run_id,
            "outcome": outcome,
            "technical": code in ("model_error", "interrupted"),
            "usage": {
                "model": run["model"],
                "model_calls": usage["model_calls"],
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "cost_usd": str(usage["cost_usd"]),
                "incomplete_calls": usage["unmeasured_calls"],
                "assumed_tokens": usage["assumed_tokens"],
                "model_seconds": round(usage["active_seconds"], 3),
                "total_seconds": _seconds(run["created_at"], run["updated_at"]),
            },
        }

    def _get(self, path: str) -> dict[str, Any]:
        return _body(self._lab.api.get(path))

    def _post(self, path: str, body: Any = None, **options: Any) -> dict:
        if body is not None:
            options["json"] = body
        return _body(self._lab.api.post(path, **options))


def _body(reply: Any) -> dict[str, Any]:
    if reply.status_code >= 400:
        raise LabError(f"the API refused: {_said(reply)}")
    return reply.json()


def _said(reply: Any) -> dict[str, Any]:
    return {"status": reply.status_code, "body": reply.json()}


def _seconds(start: str, end: str) -> float:
    first, last = (datetime.fromisoformat(value) for value in (start, end))
    return round((last - first).total_seconds(), 3)


def _phase(round_: int) -> str:
    return "owner_assisted" if round_ else "first_pass"


def _place(sent: Entry) -> dict[str, Any]:
    return {"phase": sent.data.get("phase"), "round": sent.data.get("round", 0)}


def _may_repeat(attempts: list[Entry], what: str) -> None:
    """Once, and only after a provider, network or process failure."""
    if attempts and not attempts[-1].data["technical"]:
        raise Refused(f"{what} has a result; it is never repeated")
    if len(attempts) > 1:
        raise Refused(f"{what} was already repeated once")


def check_prepared(item: OwnerItem, answers: tuple[PreparedAnswer, ...]) -> None:
    """In the first pass the owner may only say what was written beforehand."""
    prepared = next((a for a in answers if a.id == item.answer), None)
    if prepared is None:
        raise Refused(f"no prepared answer {item.answer}")
    decision = item.decision
    allowed = {(a.statement, a.applicability) for a in prepared.adds}
    if (
        decision.text != prepared.text
        or (decision.withdraws and not prepared.may_withdraw)
        or any(
            a.applicability not in prepared.applies_when
            for a in decision.applies_when
        )
        or any(
            (a.statement, a.applicability) not in allowed for a in decision.adds
        )
        or decision.adds_needs
        or decision.corrects
        or decision.restores
    ):
        raise Refused(f"{item.answer} is not used as it was prepared")


# --- Command line -------------------------------------------------------------


def show_status(entries: tuple[Entry, ...]) -> str:
    lines = []
    for case_id in CASE_IDS:
        past = history(entries, case_id)
        steps = ", ".join(f"{e.step}: {e.data['outcome']}" for e in past.steps)
        closed = " (closed)" if past.closed else ""
        lines.append(f"{case_id:12} {steps or 'nothing yet'}{closed}")
    known, extra = spent(entries)
    lines.append(
        f"estimated: ${known:.4f}, plus ${extra:.4f} allowed for lost calls; "
        f"no new paid task beyond ${ADMISSION_LIMIT_USD}"
    )
    if open_step(entries):
        lines.append("a step did not end: run `recover`")
    return "\n".join(lines)


def _setup(ledger: Ledger, frozen: dict[str, str]) -> str:
    if ledger.entries():
        raise Refused("this benchmark has already started")
    done = create_schema()
    ledger.add("started", **frozen)
    return f"applied: {', '.join(done)}"


def _items(path: str) -> tuple[OwnerItem, ...]:
    return tuple(OwnerItem.model_validate(i) for i in read_json(Path(path)))


def main(arguments: list[str]) -> int:
    ledger = Ledger()
    try:
        if arguments == ["status"]:
            print(show_status(ledger.entries()))
            return 0
        known = {
            *("setup", "extract", "resolve", "design", "run", "close"),
            *("recover", "reconcile"),
        }
        if not arguments or arguments[0] not in known:
            print(__doc__)
            return 2
        frozen = Freeze().verify()
        if arguments == ["setup"]:
            print(_setup(ledger, frozen))
            return 0
        started = [e.data for e in ledger.entries() if e.kind == "started"]
        if started != [frozen]:
            raise Refused("the log was started for another freeze, or not at all")
        cases = {name: load_case(name) for name in CASE_IDS}
        runner = Runner(cases, ledger, open_lab())
        match arguments:
            case ["extract", name]:
                entry = runner.extract(name)
            case ["resolve", name]:
                entry = runner.resolve(name, ())
            case ["resolve", name, path]:
                entry = runner.resolve(name, _items(path))
            case ["design", name]:
                entry = runner.design(name)
            case ["run", name, path]:
                entry = runner.run(name, read_json(Path(path)))
            case ["close", name, reason]:
                entry = runner.close(name, reason)
            case ["recover"]:
                entry = runner.recover()
            case ["reconcile"]:
                entry = runner.reconcile()
            case _:
                print(__doc__)
                return 2
        print(json.dumps({"n": entry.n, "kind": entry.kind, **entry.data}, indent=1))
    except (Refused, FreezeError, LabError, LedgerError) as error:
        print(f"stopped: {error}", file=sys.stderr)
        return 1
    except (StoreError, RunLeftUnfinished) as error:
        print(f"stopped: {error}; now use `recover`", file=sys.stderr)
        return 1
    except ValidationError as error:
        # Names only: the values could be secrets.
        fields = {".".join(map(str, e["loc"])) for e in error.errors()}
        print(f"stopped: invalid {error.title}: {fields}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
