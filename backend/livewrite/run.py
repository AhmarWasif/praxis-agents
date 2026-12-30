"""The live GitHub write demonstration (Milestone 5.3). No model and no costs.

Usage, from backend/: python -m livewrite.run COMMAND

    setup              create this tool's own schema and fix the target
    preflight          READS GitHub: is the repository, issue and label right?
    start SCENARIO     READS GitHub, then queues one run
    work               one real worker process, until the run stops. It WRITES if
                       you approved, and only with PRAXIS_ALLOW_LIVE_WRITES=1
    look               the exact action that waits for you
    approve SHA256     permits exactly that action, once
    reject SHA256      refuses it for good
    recover ...        the operator's commands: interrupt, reconcile, recheck,
                       fail, resume, list. READS GitHub at most
    verify             READS GitHub and compares it with the approval
    status             offline

SCENARIO is comment, label, reject and crash, once each and in this order. If one
does not end as expected, the next cannot start.

The product's server and worker cannot write to GitHub. This tool can, within one
repository, one issue, the listed labels and three writes in total. The roles'
replies are scripted, and every step is logged in ``livewrite/results/``.
"""

import argparse
import json
import os
import signal
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
from fastapi.testclient import TestClient
from pydantic import ValidationError

from benchmarks.design.lab import local_client
from benchmarks.design.ledger import Entry, Ledger, LedgerError
from praxis import recover
from praxis.api.approvals import approval_store_opener
from praxis.db.approvals import PostgresApprovals
from praxis.db.connection import connect, store_errors
from praxis.db.migrate import migrate
from praxis.db.store import PostgresRunStore
from praxis.main import create_app
from praxis.runtime.engine import queue_run
from praxis.runtime.model import ModelRequest, ModelResponse
from praxis.runtime.state import (
    ModelPin,
    OpenModelCall,
    ProposedAction,
    RunState,
)
from praxis.runtime.store import StoreError
from praxis.settings import (
    DatabaseSettings,
    LiveWriteSettings,
    database_settings,
    live_write_settings,
)
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT, action_catalog
from praxis.tools.dispatcher import ToolDispatcher, ToolError
from praxis.tools.github import live_scope
from praxis.tools.github_writes import (
    WritableIssue,
    write_limit,
    writes_disabled,
    writing_dispatcher,
)
from praxis.worker import RunLeftUnfinished, work
from praxis.workflow.validation import PlatformCaps

SCHEMA = "praxis_live_01"
RESULTS = Path(__file__).parent / "results" / "01"
SCENARIOS = ("comment", "label", "reject", "crash")
MAX_WRITES = 3
PIN = ModelPin(provider="fake", model="live-write-demo")
# Replaced by tests, which must never reach GitHub.
TRANSPORT: Any = None


class Refused(Exception):
    """Nothing was done."""


# --- The workflow, by hand ----------------------------------------------------------


def workflow(scenario: str) -> dict[str, Any]:
    tool = ADD_LABELS if scenario == "label" else CREATE_COMMENT
    return {
        "schema_version": "1",
        "name": f"Live write demonstration: {scenario}",
        "objective": "Propose one change to the test issue and report it.",
        "input_fields": [
            {
                "name": "issue_number",
                "type": "integer",
                "description": "The test issue.",
            }
        ],
        "output_fields": [
            {
                "name": "report",
                "type": "string",
                "description": "What became of the proposal.",
            }
        ],
        "roles": [
            {
                "id": "clerk",
                "goal": "Propose one change to the test issue.",
                "responsibilities": ["Propose it once", "Report the outcome"],
                "instructions": "Propose the change, then report the outcome.",
                "tools": [tool],
                "max_model_calls_per_step": 2,
            }
        ],
        "orchestration": {"pattern": "sequential", "steps": ["clerk"]},
        "allowed_tools": [tool],
        "limits": {
            "max_steps": 1,
            "max_model_calls": 4,
            "max_tool_calls": 1,  # so one run can never write twice
            "max_total_tokens": 10_000,
            "max_duration_seconds": 300,
        },
    }


class Script:
    """Chooses its reply from the request alone, so a restarted worker carries on
    where the last one stopped.
    """

    pin = PIN

    def __init__(self, scenario: str, target: LiveWriteSettings) -> None:
        self._scenario, self._target = scenario, target

    def estimate(self, request: ModelRequest) -> OpenModelCall:
        return OpenModelCall(max_tokens=100, max_seconds=1.0)

    def complete(self, request: ModelRequest) -> ModelResponse:
        if request.step_turns:
            call = request.step_turns[0].tool_call
            result = call.result if call else "the proposal was not allowed"
            output = {
                "action": "finish",
                "summary": "Reported.",
                "output": {"report": json.dumps(result)},
            }
        else:
            output = {"action": "call_tool", **self._proposal()}
        return ModelResponse(output=output, input_tokens=1, output_tokens=1)

    def _proposal(self) -> dict[str, Any]:
        number = {"issue_number": self._target.issue_number}
        if self._scenario == "label":
            labels = [self._target.labels[0]]
            return {
                "tool_id": ADD_LABELS,
                "arguments": {**number, "labels": labels},
            }
        text = (
            "Praxis test comment. Scenario: "
            f"{self._scenario}. Written by a program after its owner approved "
            "this exact text."
        )
        return {"tool_id": CREATE_COMMENT, "arguments": {**number, "body": text}}


# --- The tool ------------------------------------------------------------------------


class Demo:
    def __init__(
        self,
        target: LiveWriteSettings,
        database: DatabaseSettings,
        ledger: Ledger,
    ) -> None:
        self.target, self.database, self.ledger = target, database, ledger
        self.scope = live_scope(target.repository)

    # Commands

    def setup(self) -> str:
        if self.ledger.entries():
            raise Refused("this demonstration was already set up")
        with connect(self.database) as conn:
            with store_errors():
                found = conn.execute(
                    "select 1 from pg_namespace where nspname = %s",
                    (self.database.schema_name,),
                ).fetchone()
            if found:
                raise Refused(f"{self.database.schema_name} already exists")
            migrate(conn, self.database.schema_name)
        self.ledger.add("started", target=self._target())
        return f"ready; fixed target: {json.dumps(self._target())}"

    def preflight(self) -> str:
        self._same_target()
        issue = self._github()
        facts = issue.repository_facts()
        seen = issue.get_issue({"issue_number": self.target.issue_number}, 10.0)
        present = issue.labels()
        problems = [
            text
            for bad, text in (
                (not facts["private"], "the repository is not private"),
                (facts["archived"], "the repository is archived"),
                (seen["state"] != "open", "the issue is not open"),
                *(
                    (
                        not issue.label_exists(name),
                        f"the repository has no label {name!r}",
                    )
                    for name in self.target.labels
                ),
                (
                    self.target.labels[0] in present,
                    f"the issue already has the label {self.target.labels[0]!r}",
                ),
            )
            if bad
        ]
        self.ledger.add("preflight", problems=problems)
        if problems:
            raise Refused("; ".join(problems))
        return (
            f"private repository {self.target.repository}, open issue "
            f"{seen['number']}: {seen['title']!r}, labels {present}. Nothing was "
            "written"
        )

    def start(self, scenario: str) -> str:
        self._same_target()
        entries = self.ledger.entries()
        checks = [e for e in entries if e.kind == "preflight"]
        if not checks or checks[-1].data["problems"]:
            raise Refused("`preflight` has to pass first")
        begun = [e.case for e in entries if e.kind == "sent"]
        passed = [
            e.case for e in entries if e.kind == "verified" and e.data["passed"]
        ]
        if begun != passed:
            raise Refused(
                f"{begun[-1]} was started and is not verified as expected"
            )
        if len(begun) == len(SCENARIOS):
            raise Refused("all scenarios were done; none can be repeated")
        if scenario != SCENARIOS[len(begun)]:
            raise Refused(f"the next scenario is {SCENARIOS[len(begun)]}")
        before = self._snapshot()
        # Logged first: a crash here uses the scenario up rather than repeat it.
        self.ledger.add("sent", scenario, before=before)
        with connect(self.database) as conn:
            run_id = queue_run(
                PostgresRunStore(conn),
                workflow(scenario),
                {"issue_number": self.target.issue_number},
                catalog=action_catalog(),
                caps=PlatformCaps(),
                model_pin=PIN,
                tool_scope=self.scope,
            ).run_id
        self.ledger.add("created", scenario, run_id=run_id)
        return f"run {run_id} is queued; next: work"

    def work(self) -> str:
        """One worker, in this process, for this one run."""
        if not self.target.enabled:
            raise Refused(
                "live writes are off. For this one command, put "
                "PRAXIS_ALLOW_LIVE_WRITES=1 in front of it"
            )
        self._same_target()
        scenario, run_id = self._current()
        with connect(self.database) as conn:
            store = PostgresRunStore(conn)
            state = store.load(run_id)
            if _job(conn, run_id) != "queued":
                raise Refused(_next_step(state))
            self.ledger.add("worker", scenario, pid=os.getpid())
            tools = self.tools(conn)
            if scenario == "crash":
                _die_after_a_write(tools)
            work(conn, Script(scenario, self.target), tools, _Until(conn, run_id))
            state = store.load(run_id)
        self.ledger.add("stopped", scenario, status=state.status)
        return f"the run is {state.status}; {_next_step(state)}"

    def look(self) -> str:
        seen = self._approval()
        shown = {
            key: seen[key]
            for key in (
                *("status", "outcome", "mode", "repository", "tool_id"),
                *("arguments", "expires_at", "result", "history"),
            )
        }
        return (
            f"{json.dumps(shown, indent=2)}\n\n"
            f"SHA256 of exactly this action:\n{seen['action_sha256']}"
        )

    def decide(self, decision: str, sha256: str) -> str:
        self._same_target()
        scenario, _ = self._current()
        if scenario == "reject" and decision == "approve":
            raise Refused("this scenario shows a rejection; it may not write")
        seen = self._approval()
        reply = self._api().post(
            f"/approvals/{seen['action_id']}/decision",
            json={"decision": decision, "expected_action_sha256": sha256},
        )
        self.ledger.add(
            "decided", scenario, decision=decision, http=reply.status_code
        )
        if reply.status_code != 200:
            raise Refused(f"not accepted: {reply.json().get('error')}")
        return f"{reply.json()['status']}; nothing was sent yet; next: work"

    def recover(self, arguments: Sequence[str]) -> int:
        """The same commands as ``praxis.recover``, on this tool's schema."""
        self._same_target()
        scenario, run_id = self._current()
        if not arguments:
            raise Refused("say which: interrupt, reconcile, recheck, ...")
        command, *options = arguments
        full = [command] if command == "list" else [command, run_id, *options]
        code = recover.main(full, self.database, self.tools)
        self.ledger.add("recover", scenario, command=command, code=code)
        return code

    def verify(self) -> str:
        """GitHub itself against what was approved."""
        self._same_target()
        scenario, run_id = self._current()
        if any(
            e.kind == "verified" and e.case == scenario
            for e in self.ledger.entries()
        ):
            raise Refused(f"{scenario} was already verified")
        with connect(self.database) as conn:
            state = PostgresRunStore(conn).load(run_id)
            writes = _attempts(conn)
        if state.status not in ("succeeded", "failed"):
            raise Refused(f"the run has not ended; {_next_step(state)}")
        before = self._of("sent", scenario).data["before"]
        after, approval = self._snapshot(), self._approval()
        problems = _differences(scenario, before, after, approval, self.target)
        if state.status != "succeeded":
            problems.append(f"the run ended as {state.status}")
        if writes > MAX_WRITES:
            problems.append("too many writes")
        self.ledger.add(
            "verified",
            scenario,
            passed=not problems,
            problems=problems,
            before=before,
            after=after,
            action_id=approval["action_id"],
            action_sha256=approval["action_sha256"],
            result=approval["result"],
            history=[h["event"] for h in approval["history"]],
            writes_so_far=writes,
        )
        if problems:
            raise Refused(f"NOT as expected: {'; '.join(problems)}. Stop here")
        return (
            f"{scenario}: as expected. Comments {len(before['comments'])} -> "
            f"{len(after['comments'])}, labels {before['labels']} -> "
            f"{after['labels']}. Writes so far: {writes} of {MAX_WRITES}"
        )

    def status(self) -> str:
        return "\n".join(
            f"{e.n:3} {e.at} {e.kind:10} {e.case or ''} "
            + json.dumps(
                {
                    k: v
                    for k, v in e.data.items()
                    if k not in ("before", "after", "target")
                }
            )
            for e in self.ledger.entries()
        ) or "not set up"

    # Parts

    def tools(self, conn: psycopg.Connection) -> ToolDispatcher:
        """The only place where a dispatcher that writes to GitHub is made."""

        def allow(action: ProposedAction) -> None:
            if not self.target.enabled:
                raise writes_disabled()
            try:
                used = _attempts(conn)
            except StoreError:
                used = MAX_WRITES + 1  # cannot count, so do not send
            # The attempt that is asking is already recorded, so it counts too.
            if used > MAX_WRITES:
                raise write_limit(MAX_WRITES)

        return writing_dispatcher(
            self._github(), labels=self.target.labels, allow=allow
        )

    def _github(self) -> WritableIssue:
        return WritableIssue(
            self.target.token,
            self.target.repository,
            issue_number=self.target.issue_number,
            transport=TRANSPORT,
        )

    def _snapshot(self) -> dict[str, Any]:
        issue = self._github()
        return {
            "labels": sorted(issue.labels()),
            "comments": [
                {"id": c.id, "body": c.body, "url": c.html_url}
                for c in issue.all_comments()
            ],
        }

    def _target(self) -> dict[str, Any]:
        return {
            "repository": self.target.repository,
            "issue_number": self.target.issue_number,
            "labels": list(self.target.labels),
        }

    def _same_target(self) -> None:
        entries = self.ledger.entries()
        if not entries:
            raise Refused("run `setup` first")
        if entries[0].data["target"] != self._target():
            raise Refused(
                "the settings name another repository, issue or label than "
                "`setup` fixed"
            )

    def _of(self, kind: str, scenario: str) -> Entry:
        return next(
            e
            for e in self.ledger.entries()
            if (e.kind, e.case) == (kind, scenario)
        )

    def _current(self) -> tuple[str, str]:
        begun = [e for e in self.ledger.entries() if e.kind == "sent"]
        made = [e for e in self.ledger.entries() if e.kind == "created"]
        if not begun or not made or begun[-1].case != made[-1].case:
            raise Refused("no scenario was started completely")
        return made[-1].case, made[-1].data["run_id"]

    def _approval(self) -> dict[str, Any]:
        _, run_id = self._current()
        found = self._api().get(f"/runs/{run_id}/approvals").json()["approvals"]
        if not found:
            raise Refused("the run has not proposed anything yet; next: work")
        return found[-1]

    def _api(self) -> TestClient:
        """The product's own API, on this tool's schema. Opens no port."""

        @contextmanager
        def opened() -> Iterator[PostgresApprovals]:
            with connect(self.database) as conn:
                yield PostgresApprovals(conn)

        app = create_app(developer=False)
        app.dependency_overrides[approval_store_opener] = lambda: opened
        return local_client(app)


class _Until:
    """The worker's stop signal: true once its one run has no more work."""

    def __init__(self, conn: psycopg.Connection, run_id: str) -> None:
        self._conn, self._run_id = conn, run_id

    @property
    def requested(self) -> bool:
        return _job(self._conn, self._run_id) is None


def _job(conn: psycopg.Connection, run_id: str) -> str | None:
    """Waiting ("queued"), held by a worker ("claimed") or nothing to do. The run's
    own status does not say: after `reconcile` it is interrupted and queued.
    """
    with store_errors():
        row = conn.execute(
            "select status from jobs where run_id = %s "
            "and status in ('queued', 'claimed')",
            (run_id,),
        ).fetchone()
    return row and row[0]


def _attempts(conn: psycopg.Connection) -> int:
    """Every write that was ever about to be sent, whatever became of it."""
    with store_errors():
        return conn.execute("select count(*) from action_records").fetchone()[0]


def _die_after_a_write(tools: ToolDispatcher) -> None:
    """Kill this very process once GitHub has answered and before it is saved."""
    for writer in tools._writers.values():

        def write(
            action: ProposedAction, seconds: float, send: Callable = writer.write
        ) -> None:
            send(action, seconds)
            print("GitHub has answered; killing this worker now", flush=True)
            os.kill(os.getpid(), signal.SIGKILL)

        writer.write = write


def _next_step(state: RunState) -> str:
    if state.status == "queued":
        return "next: work"
    if state.status == "awaiting_approval":
        return "next: look, then approve or reject"
    if state.status == "running":
        return (
            "its worker holds it. If that process is dead: recover interrupt "
            "--force, then recover reconcile"
        )
    if state.status == "interrupted":
        if state.pending and state.pending.status == "sending":
            return "next: recover reconcile. Nothing is sent again"
        return "next: work (or recover resume first)"
    return "next: verify"


def _differences(
    scenario: str,
    before: dict[str, Any],
    after: dict[str, Any],
    approval: dict[str, Any],
    target: LiveWriteSettings,
) -> list[str]:
    """What is not exactly as this scenario should leave it."""
    known = {comment["id"] for comment in before["comments"]}
    new = [c for c in after["comments"] if c["id"] not in known]
    kept = [c for c in after["comments"] if c["id"] in known]
    problems = []
    if kept != before["comments"]:
        problems.append("earlier comments changed")
    labels = set(before["labels"])
    if scenario == "label":
        labels.add(target.labels[0])
    if set(after["labels"]) != labels:
        problems.append(f"labels are {after['labels']}")
    wrote = scenario in ("comment", "crash")
    if len(new) != int(wrote):
        problems.append(f"{len(new)} new comments")
    elif wrote:
        result = approval["result"] or {}
        if (new[0]["id"], result.get("exact_text"), result.get("copies")) != (
            result.get("comment_id"),
            True,
            1,
        ):
            problems.append("the new comment is not exactly the approved one")
    expected = ("rejected", None) if scenario == "reject" else ("used", "performed")
    if (approval["status"], approval["outcome"]) != expected:
        problems.append(
            f"approval {approval['status']}, outcome {approval['outcome']}"
        )
    events = [each["event"] for each in approval["history"]]
    if scenario == "crash" and "uncertain" not in events:
        problems.append("the worker did not die during the write")
    return problems


def open_demo() -> Demo:
    return Demo(
        live_write_settings(),
        database_settings().model_copy(update={"schema_name": SCHEMA}),
        Ledger(RESULTS),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m livewrite.run")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("setup", "preflight", "work", "look", "verify", "status"):
        commands.add_parser(name)
    commands.add_parser("start").add_argument("scenario", choices=SCENARIOS)
    for name in ("approve", "reject"):
        commands.add_parser(name).add_argument("sha256")
    commands.add_parser("recover").add_argument(
        "arguments", nargs=argparse.REMAINDER
    )
    options = parser.parse_args(argv)
    try:
        demo = open_demo()
        match options.command:
            case "start":
                print(demo.start(options.scenario))
            case "approve" | "reject":
                print(demo.decide(options.command, options.sha256))
            case "recover":
                return demo.recover(options.arguments)
            case name:
                print(getattr(demo, name)())
    except ValidationError as error:
        # Names only: a value could be a secret.
        fields = [".".join(map(str, e["loc"])) for e in error.errors()]
        print(f"missing or invalid settings: {fields}", file=sys.stderr)
        return 1
    except (Refused, LedgerError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    except ToolError as error:
        print(f"GitHub: {error.code}; {error.message}", file=sys.stderr)
        return 1
    except (StoreError, RunLeftUnfinished) as error:
        print(f"failed: {error}; see `status`", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
