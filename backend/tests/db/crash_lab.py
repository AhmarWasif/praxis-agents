"""Kill a real worker process and recover its run by hand. Free: a scripted
model, made-up issues and a throwaway schema. See "Practise a crash" in
README.md.

Usage, from backend/: python -m tests.db.crash_lab {create,worker,...}

It can never touch real work, for three separate reasons: it accepts only a
throwaway schema, never ``praxis``; its runs are pinned to a fake model; and
its tool scope is one that no real worker has.
"""

import argparse
import json
import logging
import os
import signal
import sys
from uuid import UUID

from praxis import recover, worker
from praxis.api.views import event_view, run_view
from praxis.db.approvals import PostgresApprovals
from praxis.db.connection import connect
from praxis.db.design_queue import ClaimedTask, claim_design
from praxis.db.designs import PostgresDesignStore
from praxis.db.effects import PostgresEffects
from praxis.db.migrate import migrate
from praxis.db.projects import PostgresProjectStore
from praxis.db.store import PostgresRunStore
from praxis.db.versions import PostgresVersionStore
from praxis.design.calls import DesignBudget, DesignRequest
from praxis.design.edits import WorkflowEdit
from praxis.design.fake_model import FakeDesigner
from praxis.design.proposal import WorkflowProposal
from praxis.design.readiness import RefinementBudget
from praxis.design.refine import EDIT_BUDGET, design_workflow
from praxis.design.review import ReviewReply
from praxis.design.versions import EditRequest
from praxis.intake.extract import extract_document
from praxis.runtime.engine import queue_run
from praxis.runtime.model import ModelRequest, ModelResponse
from praxis.runtime.state import ModelPin, OpenModelCall, ToolScope
from praxis.settings import database_settings
from praxis.tools.actions import action_catalog
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.issues import issue_catalog
from praxis.worker import StopRequest, work
from praxis.workflow.validation import PlatformCaps
from tests.actions import COMMENT, action_config, sandbox_with_actions
from tests.db.schemas import (
    check_test_schema,
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.design.processes import LIBRARY, brief_of
from tests.design.reviews import OUT_OF_SCOPE, review, smaller_proposal
from tests.runtime.scripts import finish
from tests.tools.scripts import (
    TRIAGE_INPUT,
    sandbox,
    triage_config,
    triage_replies,
)

PIN = ModelPin(provider="fake", model="crash-lab")
DESIGN_PIN = ModelPin(provider="fake", model="crash-lab-design")
SCOPE = ToolScope(mode="sandbox", resource="crash-lab")


def say(text: str) -> None:
    print(text, flush=True)


def action_replies():
    """A clerk that proposes one comment and then reports what became of it."""

    def report(request):
        result = request.step_turns[0].tool_call.result
        return finish({"done": json.dumps(result)})

    return {"clerk": [COMMENT, report]}


def pause(where: str) -> None:
    """Wait in the middle of a call for Enter, or for the process to die."""
    say(f"PAUSED during a {where} call; pid {os.getpid()}")
    sys.stdin.readline()


def suspend(where: str) -> None:
    """Stop this process as a sleeping laptop would, until it gets SIGCONT."""
    say(f"SUSPENDED {where}; pid {os.getpid()}")
    os.kill(os.getpid(), signal.SIGSTOP)


class SleepyStore(PostgresRunStore):
    """Its worker is suspended right before the last check."""

    def confirm_send(self, state):
        suspend("before the last check")
        return super().confirm_send(state)


class ScriptedModel:
    """Chooses its reply from the request alone, not from a counter, so that
    a new process can carry on where a dead one stopped.
    """

    pin = PIN

    def __init__(self, *, pausing: bool = False) -> None:
        self._pausing = pausing

    def estimate(self, request: ModelRequest) -> OpenModelCall:
        return OpenModelCall(max_tokens=120, max_seconds=1.0)

    def complete(self, request: ModelRequest) -> ModelResponse:
        done = len(request.step_turns)
        say(f"MODEL {request.role.id} {done}")
        if self._pausing and done == 1:  # one tool result is already saved
            pause("model")
        replies = triage_replies() | action_replies()
        reply = replies[request.role.id][done]
        output = reply(request) if callable(reply) else reply
        return ModelResponse(output=output, input_tokens=100, output_tokens=20)


class ScriptedDesigner:
    """Chooses its reply from what is asked for. ``pause_at`` is "design" for
    any call, or "review" for the Reviewer's only.
    """

    pin = DESIGN_PIN

    def __init__(self, *, pause_at: str | None = None) -> None:
        self._pause_at = pause_at

    def estimate(self, request: DesignRequest) -> OpenModelCall:
        return OpenModelCall(max_tokens=1_000, max_seconds=1.0)

    def complete(self, request: DesignRequest) -> ModelResponse:
        reviewing = request.reply_type is ReviewReply
        say("DESIGN")
        if self._pause_at == "design" or (
            self._pause_at == "review" and reviewing
        ):
            pause(self._pause_at)
        if reviewing:
            output = review()(request)
        elif request.reply_type is WorkflowProposal:
            output = smaller_proposal()
        else:
            output = LIBRARY.draft
        return ModelResponse(output=output, input_tokens=100, output_tokens=20)


def queue_lab_design(conn, pin=DESIGN_PIN, process=LIBRARY):
    """A new project with one document and one queued extraction."""
    projects = PostgresProjectStore(conn)
    project = projects.create("Demo", process.objective).id
    content = process.document.encode()
    document = extract_document(process.file_name, content)
    projects.add_document(project, document, content)
    return PostgresDesignStore(conn).request_extraction(
        project,
        sources_revision=1,
        last_task_id=None,
        discard_decisions=False,
        pin=pin,
        budget=DesignBudget(),
    )


def confirm_lab_brief(conn, task):
    """Do an extraction without a worker, and confirm its brief."""
    claim = claim_design(conn, "lab", task.model_pin)
    mine = ClaimedTask(conn, claim)
    _, _, sources = mine.load()
    mine.succeed(brief_of(LIBRARY, sources), [])
    store = PostgresDesignStore(conn)
    first = store.brief(store.task(task.id)[1]).stored
    key = store.decide(first.id, first.brief.sha256, [OUT_OF_SCOPE])
    store.confirm(key, store.brief(key).stored.brief.sha256)
    return store.brief(key).stored


def queue_lab_workflow(conn, brief, last_task_id, pin=DESIGN_PIN, **changes):
    """Ask for a workflow design of a confirmed brief."""
    return PostgresVersionStore(conn).request_design(
        brief.id,
        **{
            "expected_sha256": brief.brief.sha256,
            "last_task_id": last_task_id,
            "acknowledged_question_ids": ["Q1"],
            "pin": pin,
            "budget": RefinementBudget(),
            "catalog": issue_catalog(),
            "caps": PlatformCaps(),
            **changes,
        },
    )


def make_lab_version(conn, brief, last_task_id, pin=DESIGN_PIN, *reviews):
    """Design a workflow without a worker process. Returns its version."""
    task = queue_lab_workflow(conn, brief, last_task_id, pin)
    offers = task.context.constraints_sha256
    mine = ClaimedTask(conn, claim_design(conn, "lab", pin, offers))
    details, _, sources = mine.load()
    design = design_workflow(
        FakeDesigner(smaller_proposal()),
        FakeDesigner(*(reviews or [review()])),
        mine.confirmed_brief(details, sources),
        sources=sources,
        catalog=details.context.catalog,
        caps=details.context.caps,
        budget=details.budget,
        sleep=lambda _: None,
    )
    mine.succeed_with_version(design)
    key = PostgresDesignStore(conn).task(task.id)[1]
    return PostgresVersionStore(conn).version(key).version


def lab_edit(conn, version, brief, text="Decide with care.", **changes):
    """A small change of a version's first role, for this brief."""
    proposal = version.draft.proposal.model_dump(mode="json")
    proposal["roles"][0]["goal"] = text
    last = PostgresDesignStore(conn).last_task(version.project_id)
    edit = WorkflowEdit(
        proposal=changes.pop("proposal", proposal),
        limits=changes.pop("limits", None),
        answers=changes.pop("answers", ()),
    )
    return EditRequest(
        **{
            "brief_id": brief.id,
            "expected_brief_sha256": brief.brief.sha256,
            "expected_draft_sha256": version.draft.sha256,
            "last_task_id": last.id,
            "acknowledged_question_ids": ("Q1",),
            "edit": edit,
            **changes,
        }
    )


def queue_lab_edit(conn, version, request, pin=DESIGN_PIN, **changes):
    return PostgresVersionStore(conn).request_edit(
        version.id,
        request,
        **{
            "pin": pin,
            "budget": EDIT_BUDGET,
            "catalog": issue_catalog(),
            "caps": PlatformCaps(),
            **changes,
        },
    )


def scripted_tools(*, pausing: bool = False) -> ToolDispatcher:
    def announced(tool_id, handler):
        def handle(arguments, seconds):
            say(f"TOOL {tool_id}")
            if pausing:
                pause("tool")
            return handler(arguments, seconds)

        return handle

    handlers = sandbox()._handlers.items()
    return ToolDispatcher(
        issue_catalog(), {k: announced(k, h) for k, h in handlers}, SCOPE
    )


def action_tools(conn, *, pause_at: str | None = None) -> ToolDispatcher:
    """The sandbox that writes, stopping right before or after a write."""
    tools = sandbox_with_actions(PostgresEffects(conn), SCOPE.resource)
    for writer in tools._writers.values():

        def write(action, seconds, send=writer.write):
            if pause_at == "before-write":
                pause("write")
            if pause_at == "suspend-after-check":
                suspend("after the last check")
            say("WRITE")
            send(action, seconds)
            if pause_at == "after-write":
                pause("write")

        writer.write = write
    return tools


def queue_lab_action(conn, **changes) -> str:
    return queue_run(
        PostgresRunStore(conn),
        action_config(**changes),
        {"issue_number": 12},
        catalog=action_catalog(),
        caps=PlatformCaps(),
        model_pin=PIN,
        tool_scope=SCOPE,
    ).run_id


def queue_lab_run(conn) -> str:
    return queue_run(
        PostgresRunStore(conn),
        triage_config(),
        TRIAGE_INPUT,
        catalog=issue_catalog(),
        caps=PlatformCaps(),
        model_pin=PIN,
        tool_scope=SCOPE,
    ).run_id


def lab_settings(schema: str):
    """Raises ``ValueError`` for any schema that is not a throwaway one."""
    check_test_schema(schema)
    return database_settings().model_copy(update={"schema_name": schema})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.db.crash_lab")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "create", help="new schema with one queued run"
    ).add_argument("--action", action="store_true", help="a run that writes")
    for name in ("worker", "recover", "show", "drop"):
        commands.add_parser(name).add_argument("schema")
    commands.choices["worker"].add_argument(
        "--pause", choices=["model", "tool", "design", "review"]
    )
    commands.choices["worker"].add_argument(
        "--actions",
        choices=[
            "run",
            "before-write",
            "after-write",
            "suspend-before-check",
            "suspend-after-check",
        ],
    )
    commands.choices["recover"].add_argument(
        "arguments", nargs=argparse.REMAINDER
    )
    commands.choices["show"].add_argument("run_id")
    decide = commands.add_parser("decide", help="be the owner")
    decide.add_argument("schema")
    decide.add_argument("run_id")
    decide.add_argument("decision", choices=["look", "approve", "reject"])
    options = parser.parse_args(argv)

    if options.command == "create":
        settings = lab_settings(new_schema_name())
        with connect(settings) as conn:
            create_test_schema(conn, settings.schema_name)
            migrate(conn, settings.schema_name)
            say(f"SCHEMA={settings.schema_name}")
            queue = queue_lab_action if options.action else queue_lab_run
            say(f"RUN={queue(conn)}")
        return 0

    settings = lab_settings(options.schema)
    if options.command == "recover":
        return recover.main(options.arguments, settings, action_tools)
    with connect(settings) as conn:
        match options.command:
            case "worker":
                logging.basicConfig(format="%(levelname)s %(message)s")
                logging.getLogger("praxis.worker").setLevel(logging.INFO)
                stop = StopRequest()
                stop.listen()
                model = ScriptedModel(pausing=options.pause == "model")
                tools = scripted_tools(pausing=options.pause == "tool")
                if options.actions:
                    tools = action_tools(conn, pause_at=options.actions)
                if options.actions == "suspend-before-check":
                    worker.PostgresRunStore = SleepyStore
                designer = ScriptedDesigner(pause_at=options.pause)
                work(conn, model, tools, stop, designer)
            case "show":
                store = PostgresRunStore(conn)
                view = run_view(store.record(options.run_id))
                say(view.model_dump_json(indent=2))
                for event in store.events(options.run_id):
                    seen = event_view(event)
                    say(
                        f"{seen.sequence:3} {seen.type:22} "
                        f"{json.dumps(seen.details)}"
                    )
                effects = PostgresEffects(conn).of_run(options.run_id)
                say(f"writes that reached the sandbox: {len(effects)}")
            case "decide":
                approvals = PostgresApprovals(conn)
                record = approvals.of_run(UUID(options.run_id))[-1]
                say(json.dumps(json.loads(record.action.text), indent=2))
                if options.decision != "look":
                    approvals.decide(
                        UUID(record.action.action_id),
                        approve=options.decision == "approve",
                        expected_sha256=record.action_sha256,
                    )
                    record = approvals.get(UUID(record.action.action_id))
                say(f"approval: {record.status}; outcome: {record.outcome}")
                for each in record.history:
                    say(f"  {each['event']} (run {each['run_status']})")
            case "drop":
                drop_test_schema(conn, settings.schema_name)
                say("dropped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
