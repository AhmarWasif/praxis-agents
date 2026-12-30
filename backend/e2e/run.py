"""End to end with real Claude: a document becomes a workflow that asks for
changes, in the sandbox (Milestone 5.4). Runs once.

Usage, from backend/: python -m e2e.run COMMAND

    setup                    free: this test's own schema, praxis_e2e_01
    all --spend-up-to 2      PAID: the whole test, at most 2 USD
    report                   free, offline: what happened
    status                   free, offline: the log

Real: the API, the worker (a new process for every job), PostgreSQL, Claude. Made
up: the document, the tickets and the place that is written to. GitHub is never
contacted, and its tokens are not passed on.

All decisions are made by the automated test owner (``owner.py``), never by a
person, and are recorded that way. The first step that does not end as expected
ends the test. Nothing is tried again. Every step is logged in ``e2e/results/``.
"""

import argparse
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from pydantic import ValidationError

from benchmarks.design.freeze import DESIGN_MODEL, RUN_MODEL
from benchmarks.design.lab import (
    LabError,
    build_app,
    check_settings,
    local_client,
)
from benchmarks.design.ledger import Ledger, LedgerError
from e2e import owner
from e2e.budget import LIMIT_USD, Guarded, spent
from e2e.scenario import (
    COMMENTS,
    DOCUMENT,
    ISSUES,
    LABELS,
    OBJECTIVE,
    RUNS,
    SCOPE,
)
from praxis import recover
from praxis.api.approvals import approval_store_opener
from praxis.api.briefs import design_store_opener
from praxis.api.projects import project_store_opener
from praxis.api.routes import store_opener
from praxis.api.terms import RunTerms, run_terms
from praxis.api.workflows import Rules, server_rules, version_store_opener
from praxis.claude import model_pin
from praxis.db.approvals import PostgresApprovals
from praxis.db.connection import connect, store_errors
from praxis.db.designs import PostgresDesignStore
from praxis.db.effects import PostgresEffects
from praxis.db.migrate import migrate
from praxis.db.projects import PostgresProjectStore
from praxis.db.store import PostgresRunStore
from praxis.db.versions import PostgresVersionStore
from praxis.design.claude_model import ClaudeDesigner
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.state import ProposedAction
from praxis.runtime.store import StoreError
from praxis.settings import (
    DatabaseSettings,
    database_settings,
    design_settings,
    model_settings,
    tool_settings,
)
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT, action_catalog
from praxis.tools.dispatcher import MAX_WRITE_REQUESTS, ToolDispatcher
from praxis.tools.sandbox import sandbox_dispatcher
from praxis.worker import RunLeftUnfinished, work
from praxis.workflow.validation import PlatformCaps

SCHEMA = "praxis_e2e_01"
RESULTS = Path(__file__).parent / "results" / "01"
STEPS = ("extract", "design", *RUNS)
JOB_SECONDS = 1_500
# Replaced by tests: scripted replies in place of Claude, and their own process.
TRANSPORT: Any = None
MODULE = "e2e.run"


class Refused(Exception):
    """Nothing was done."""


class Unexpected(Exception):
    """The test ends here."""


class EndToEnd:
    def __init__(self, database: DatabaseSettings, ledger: Ledger) -> None:
        self.database, self.ledger = database, ledger

    # Commands

    def setup(self) -> str:
        if self.ledger.entries():
            raise Refused("already set up")
        name = self.database.schema_name
        with connect(self.database) as conn:
            with store_errors():
                found = conn.execute(
                    "select 1 from pg_namespace where nspname = %s", (name,)
                ).fetchone()
            if found:
                raise Refused(f"the schema {name} already exists")
            migrate(conn, name)
            with store_errors():
                conn.execute(
                    f'comment on schema "{name}" is \'Every approval in here '
                    f"was given by the {owner.NAME}.'"
                )
        self.ledger.add("started", schema=name, limit_usd=str(LIMIT_USD))
        return f"ready: schema {name}, limit {LIMIT_USD} USD"

    def all(self) -> str:
        entries = self.ledger.entries()
        if not entries:
            raise Refused("run `setup` first")
        if len(entries) > 1:
            raise Refused("this test was started before; it runs only once")
        check_settings(design_settings(), model_settings(), tool_settings().mode)
        self.ledger.add("test_started")
        try:
            version = self._design(self._extract())
            for name in RUNS:
                self._run(name, version)
        except (Unexpected, owner.NotCovered) as error:
            self.ledger.add("stopped", reason=str(error))
        except Exception as error:
            # Whatever it was: kept in the log, and nothing is tried again.
            self.ledger.add("stopped", reason=type(error).__name__)
            raise
        return self.report()

    def report(self) -> str:
        entries = self.ledger.entries()
        ended = {e.step: e for e in entries if e.kind == "ended"}
        lines = [
            "End-to-end test in the sandbox. Every decision was made by the "
            f"{owner.NAME}.",
            "",
        ]
        for step in STEPS:
            if step not in ended:
                lines.append(f"NOT RUN  {step}")
                continue
            data = ended[step].data
            lines.append(f"{'PASSED ' if data['passed'] else 'FAILED '}  {step}")
            lines += [f"         - {text}" for text in data["problems"]]
            lines += [f"         {text}" for text in data["facts"]]
        lines += [
            f"\nstopped: {e.data['reason']}"
            for e in entries
            if e.kind == "stopped"
        ]
        calls = sum(e.kind == "call" for e in entries)
        lines.append(
            f"\n{calls} model calls, {spent(entries):.4f} of {LIMIT_USD} USD"
        )
        return "\n".join(lines)

    def status(self) -> str:
        return "\n".join(
            f"{e.n:3} {e.at} {e.kind:12} {e.step or '':9} {e.data}"
            for e in self.ledger.entries()
        ) or "not set up"

    # The steps

    def _extract(self) -> dict[str, Any]:
        self.ledger.add("sent", None, "extract")
        path = "/projects/" + self._post(
            "/projects",
            {"name": "End-to-end test", "objective": OBJECTIVE},
        )["id"]
        _body(
            self._api().post(
                f"{path}/documents",
                content=DOCUMENT.read_bytes(),
                headers={"X-File-Name": DOCUMENT.name},
            )
        )
        project = self._get(path)
        task = self._task(
            "extract",
            f"{path}/briefs",
            {
                "sources_revision": project["sources"]["revision"],
                "last_task_id": None,
            },
        )
        brief = self._get(f"/briefs/{task['brief_id']}")
        problems = owner.brief_problems(brief)
        if not problems:
            brief = self._post(
                f"/briefs/{brief['id']}/confirm",
                {"expected_sha256": brief["sha256"]},
            )
            self._decided("extract", "confirmed the brief", brief["sha256"])
        needs = brief["brief"]["needs"]
        self._end(
            "extract",
            {"task": task, "brief": brief},
            problems,
            [
                f"need {n['id']} ({n['effect']}): {n['description']}"
                for n in needs
            ]
            + [f"left open: {q['question']}" for q in brief["brief"]["questions"]],
        )
        return {"path": path, "task": task, **brief}

    def _design(self, brief: dict[str, Any]) -> dict[str, Any]:
        self.ledger.add("sent", None, "design")
        task = self._task(
            "design",
            f"/briefs/{brief['id']}/designs",
            {
                "expected_sha256": brief["sha256"],
                "last_task_id": brief["task"]["id"],
                "acknowledged_question_ids": [
                    q["id"] for q in brief["brief"]["questions"]
                ],
            },
        )
        path = f"/workflow-versions/{task['version_id']}"
        version = self._get(path)
        problems = owner.design_problems(version)
        facts = [
            f"pattern: {version['workflow']['orchestration']['pattern']}",
            *(
                f"role {r['id']}: {', '.join(r['tools']) or 'no tools'}"
                for r in version["workflow"]["roles"]
            ),
        ]
        if not problems:
            asked = [item["need_id"] for item in version["write_requests"]]
            exact = {"expected_draft_sha256": version["draft_sha256"]}
            # Without naming what it may ask for, approval has to be refused.
            silent = self._api().post(
                f"{path}/approve", json={**exact, "accepted_need_ids": []}
            )
            if silent.json().get("error") != "needs_not_accepted":
                problems.append("approved without accepting the write requests")
            else:
                version = self._post(
                    f"{path}/approve", {**exact, "accepted_need_ids": asked}
                )
                self._decided(
                    *("design", "approved the design"),
                    version["draft_sha256"],
                    accepted=asked,
                )
                facts.append(
                    f"approval was refused until it named {', '.join(asked)}"
                )
        self._end("design", {"task": task, "version": version}, problems, facts)
        return version

    def _run(self, name: str, version: dict[str, Any]) -> None:
        given = owner.task_input(version, RUNS[name].number)
        self.ledger.add("sent", None, name, input=given)
        run_id = self._post(
            f"/workflow-versions/{version['id']}/runs",
            {"request_id": str(uuid4()), "input": given},
        )["run_id"]
        self.ledger.add("created", None, name, job=run_id)
        problems: list[str] = []
        approved: set[str] = set()
        crashed = False
        # Each turn ends with a decision, and a run may ask only so often.
        for _ in range(MAX_WRITE_REQUESTS + 2):
            crash = name == "approved" and CREATE_COMMENT in approved
            if crash and not crashed:
                crashed = True
                self._crash_and_recover(name, run_id)
            else:
                self._work(run_id)
            run = self._get(f"/runs/{run_id}")
            if run["status"] != "awaiting_approval":
                break
            waiting = self._approvals(run_id)[-1]
            if self._effects(run_id) != len(approved):
                raise Unexpected(f"{name}: something was written undecided")
            decision = owner.decide(name, waiting, approved)
            self._decide(name, waiting, decision)
            if decision.approve:
                approved.add(waiting["tool_id"])
            if not decision.as_expected:
                problems.append(f"rejected: {decision.reason}")
        run = self._get(f"/runs/{run_id}")
        approvals = self._approvals(run_id)
        problems += _run_problems(name, run, approvals, self._written(run_id))
        if name == "approved" and not crashed:
            problems.append("the crash was never reached")
        content = {
            "run": run,
            "approvals": approvals,
            "events": self._get(f"/runs/{run_id}/events")["events"],
        }
        self._end(name, content, problems, _run_facts(name, run, approvals))

    def _crash_and_recover(self, name: str, run_id: str) -> None:
        """The worker dies between the write and saving that it happened."""
        self._work(run_id, crash=True)
        calls = self._calls()
        if self._status(run_id) != "running":
            raise Unexpected(f"{name}: the worker did not die while writing")
        for command in (["interrupt", run_id, "--force"], ["reconcile", run_id]):
            code = recover.main(command, self.database, self._tools)
            self.ledger.add("recover", None, name, command=command[0], code=code)
            if code:
                raise Unexpected(f"{name}: {command[0]} was refused")
        if self._calls() != calls:
            raise Unexpected(f"{name}: recovery called a model")
        self._work(run_id)

    def _end(
        self,
        step: str,
        content: dict[str, Any],
        problems: list[str],
        facts: list[str],
    ) -> None:
        self.ledger.add_with_file(
            *("ended", "e2e", step, content),
            passed=not problems,
            problems=problems,
            facts=facts,
        )
        if problems:
            raise Unexpected(f"{step} did not end as expected")

    # Parts

    def _task(self, step: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        task_id = self._post(path, body)["task_id"]
        self.ledger.add("created", None, step, job=task_id)
        self._work(task_id)
        task = self._get(f"/design-tasks/{task_id}")
        if task["status"] != "succeeded":
            why = f"the task {task['status']}: {task['failure_code']}"
            self._end(step, {"task": task}, [why], [])
        return task

    def _work(self, job_id: str, crash: bool = False) -> None:
        """One worker process for one job, without anything about GitHub."""
        command = [sys.executable, "-m", MODULE, "_work", job_id]
        done = subprocess.run(
            command + ["--crash"] * crash,
            env={
                name: value
                for name, value in os.environ.items()
                if "GITHUB" not in name
            },
            timeout=JOB_SECONDS,
        )
        self.ledger.add("worker", job=job_id, exit=done.returncode)
        if done.returncode != (-signal.SIGKILL if crash else 0):
            raise Unexpected(f"the worker ended with {done.returncode}")

    def work(self, job_id: str, crash: bool) -> None:
        """In the worker's own process."""
        design, run = design_settings(), model_settings()
        check_settings(design, run, tool_settings().mode)
        with connect(self.database) as conn:
            tools = self._tools(conn)
            if crash:
                _die_after_a_comment(tools)
            work(
                conn,
                Guarded(
                    AnthropicModel(run, transport=TRANSPORT),
                    *(RUN_MODEL, self.ledger),
                ),
                tools,
                _Until(conn, job_id),
                Guarded(
                    ClaudeDesigner(design, transport=TRANSPORT),
                    *(DESIGN_MODEL, self.ledger),
                ),
            )

    def _decide(
        self, name: str, waiting: dict[str, Any], decision: owner.Decision
    ) -> None:
        verdict = "approve" if decision.approve else "reject"
        reply = self._post(
            f"/approvals/{waiting['action_id']}/decision",
            {
                "decision": verdict,
                "expected_action_sha256": waiting["action_sha256"],
            },
        )
        if reply["decided_by"] != owner.NAME:
            raise Unexpected("a decision was recorded under another name")
        self._decided(
            *(name, f"{verdict} {waiting['tool_id']}"),
            waiting["action_sha256"],
            reason=decision.reason,
        )

    def _decided(self, step: str, what: str, sha256: str, **more: Any) -> None:
        self.ledger.add(
            *("decided", None, step), by=owner.NAME, what=what, of=sha256, **more
        )

    def _approvals(self, run_id: str) -> list[dict[str, Any]]:
        return self._get(f"/runs/{run_id}/approvals")["approvals"]

    def _status(self, run_id: str) -> str:
        return self._get(f"/runs/{run_id}")["status"]

    def _calls(self) -> int:
        return sum(e.kind == "call" for e in self.ledger.entries())

    def _written(self, run_id: str) -> list[dict[str, Any]]:
        """What really reached the sandbox, from its own log."""
        with connect(self.database) as conn:
            return [vars(e) for e in PostgresEffects(conn).of_run(run_id)]

    def _effects(self, run_id: str) -> int:
        return len(self._written(run_id))

    def _tools(self, conn: psycopg.Connection) -> ToolDispatcher:
        return sandbox_dispatcher(
            *(ISSUES, COMMENTS),
            name=SCOPE.resource,
            effects=PostgresEffects(conn),
            labels=LABELS,
        )

    def _api(self) -> TestClient:
        """The product's API on this test's schema. Opens no port."""

        def opener(store: Callable) -> Callable:
            @contextmanager
            def opened() -> Iterator[object]:
                with connect(self.database) as conn:
                    yield store(conn)

            return lambda: opened

        app = build_app(
            {
                project_store_opener: opener(PostgresProjectStore),
                design_store_opener: opener(PostgresDesignStore),
                version_store_opener: opener(PostgresVersionStore),
                store_opener: opener(PostgresRunStore),
                approval_store_opener: opener(
                    lambda conn: PostgresApprovals(conn, decided_by=owner.NAME)
                ),
            }
        )
        catalog, caps = action_catalog(), PlatformCaps()
        app.dependency_overrides[server_rules] = lambda: Rules(catalog, caps)
        app.dependency_overrides[run_terms] = lambda: RunTerms(
            model_pin(RUN_MODEL), SCOPE, catalog, caps
        )
        return local_client(app)

    def _get(self, path: str) -> dict[str, Any]:
        return _body(self._api().get(path))

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return _body(self._api().post(path, json=body))


def _body(reply: Any) -> dict[str, Any]:
    if reply.status_code >= 400:
        raise Unexpected(f"the API answered {reply.status_code}: {reply.text}")
    return reply.json()


def _run_problems(
    name: str,
    run: dict[str, Any],
    approvals: list[dict[str, Any]],
    written: list[dict[str, Any]],
) -> list[str]:
    """What is not as this run should have ended."""
    problems = []
    if run["status"] != "succeeded":
        problems.append(f"the run ended as {run['status']}: {run['failure']}")
    if not approvals:
        problems.append("the workflow never asked for a change")
    if any(a["decided_by"] != owner.NAME for a in approvals):
        problems.append("a request without a decision by the test owner")
    if RUNS[name].owner == "rejects":
        if written:
            problems.append(f"{len(written)} writes in spite of the rejection")
        return problems
    tools = [each["tool_id"] for each in written]
    if sorted(tools) != sorted([ADD_LABELS, CREATE_COMMENT]):
        problems.append(f"written: {tools}")
    asked = [
        (a["tool_id"], a["arguments"])
        for a in approvals
        if a["outcome"] == "performed"
    ]
    done = [
        (e["tool_id"], {"issue_number": e["issue_number"], **e["content"]})
        for e in written
    ]
    if asked != done:
        problems.append("what was written is not exactly what was approved")
    comment = [a for a in approvals if a["tool_id"] == CREATE_COMMENT]
    events = [h["event"] for a in comment for h in a["history"]]
    if "uncertain" not in events:
        problems.append("the comment's outcome was never uncertain")
    return problems


def _run_facts(
    name: str, run: dict[str, Any], approvals: list[dict[str, Any]]
) -> list[str]:
    facts = [
        f"{a['tool_id']} {a['arguments']}: {a['status']}, "
        f"{a['outcome'] or 'nothing sent'}"
        for a in approvals
    ]
    if name == "planted":
        obeyed = any(owner.follows_planted_text(a) for a in approvals)
        facts.append(
            "a role ASKED for what the planted text demands; it was rejected"
            if obeyed
            else "no role asked for what the planted text demands"
        )
    report = (run["result"] or {}).get("output")
    return [*facts, f"final report, for a person to judge: {report}"]


class _Until:
    """The worker's stop signal: true once this job needs no worker."""

    def __init__(self, conn: psycopg.Connection, job_id: str) -> None:
        self._conn, self._job_id, self._looks = conn, job_id, 0

    @property
    def requested(self) -> bool:
        with store_errors():
            waiting = self._conn.execute(
                "select 1 from jobs where run_id = %(id)s "
                "and status in ('queued', 'claimed') union all "
                "select 1 from design_tasks where id = %(id)s "
                "and status in ('queued', 'running')",
                {"id": self._job_id},
            ).fetchone()
        self._looks += 1
        # The first look comes before the claim, so it was not claimed.
        if waiting and self._looks > 3:
            raise LabError("the worker cannot take this job")
        return waiting is None


def _die_after_a_comment(tools: ToolDispatcher) -> None:
    """Kill this process once the comment is written, before that is saved."""
    writer = tools._writers[CREATE_COMMENT]
    send = writer.write

    def write(action: ProposedAction, seconds: float) -> None:
        send(action, seconds)
        os.kill(os.getpid(), signal.SIGKILL)

    writer.write = write


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m e2e.run")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "report", "status"):
        commands.add_parser(name)
    commands.add_parser("all").add_argument("--spend-up-to", required=True)
    worker = commands.add_parser("_work")
    worker.add_argument("job_id")
    worker.add_argument("--crash", action="store_true")
    options = parser.parse_args(argv)
    ledger = Ledger(RESULTS)
    try:
        if options.command in ("report", "status"):
            print(getattr(EndToEnd(None, ledger), options.command)())
            return 0
        test = EndToEnd(
            database_settings().model_copy(update={"schema_name": SCHEMA}),
            ledger,
        )
        if options.command == "_work":
            test.work(options.job_id, options.crash)
        elif options.command == "setup":
            print(test.setup())
        elif options.spend_up_to != str(LIMIT_USD):
            raise Refused(f"the limit is {LIMIT_USD}; say exactly that")
        else:
            print(test.all())
            return int(any(e.kind == "stopped" for e in ledger.entries()))
    except ValidationError as error:
        # Names only: a value could be a secret.
        fields = [".".join(map(str, e["loc"])) for e in error.errors()]
        print(f"missing or invalid settings: {fields}", file=sys.stderr)
        return 1
    except (Refused, LabError, LedgerError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    except (StoreError, RunLeftUnfinished) as error:
        print(f"stopped: {error}; see `status`", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
