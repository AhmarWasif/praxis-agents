"""The background worker: claim a job, run it, repeat.

Usage, from backend/: python -m praxis.worker

A job is a run or a design task. Waiting runs go first. A run of an approved
workflow is refused here if the server no longer offers what it relies on.

It never decides that another worker is dead and never picks up unfinished work
by itself. An operator does that with ``python -m praxis.recover``.

Logs hold run and task IDs and error types only: an error's text may quote run data.
"""

import logging
import os
import signal
import sys
import time
from itertools import count
from time import monotonic

import psycopg
from pydantic import ValidationError

from praxis.db.approvals import expire_due
from praxis.db.connection import connect
from praxis.db.design_queue import ClaimedTask, DesignClaim, claim_design
from praxis.db.effects import PostgresEffects
from praxis.db.queue import claim_next
from praxis.db.spending import PostgresSpending
from praxis.db.store import Claim, PostgresRunStore
from praxis.db.versions import pinned_tools
from praxis.design.calls import DesignFailed, DesignModel
from praxis.design.claude_model import ClaudeDesigner
from praxis.design.compile import constraints_sha256
from praxis.design.recording import RecordedModel
from praxis.design.refine import design_workflow, review_edit
from praxis.design.steps import extract_brief
from praxis.design.tasks import DesignTask
from praxis.design.versions import incompatibilities
from praxis.hosting import WrongSetup, hosted, prepare
from praxis.intake.sources import SourceSet
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.engine import Engine
from praxis.runtime.model import Model
from praxis.runtime.state import RunFailure, RunState, event_for, transition
from praxis.runtime.store import ClaimLost, RunStore, StoreError
from praxis.settings import (
    database_settings,
    design_settings,
    model_settings,
    spending_limits,
    tool_settings,
)
from praxis.spending import Metered
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.server import connect_tools
from praxis.workflow.validation import PlatformCaps

POLL_SECONDS = 2.0
# After a while without work it looks less often: hosting is paid by what is used.
QUIET_AFTER_SECONDS = 300.0
QUIET_POLL_SECONDS = 10.0

log = logging.getLogger("praxis.worker")


class RunLeftUnfinished(Exception):
    """The engine stopped without ending the run. An operator must look."""


class StopRequest:
    """Set by the first signal; the current run is still finished.

    A plain flag, because a signal handler may interrupt any line of code and
    so must not take a lock. The second signal gets its default effect: the
    process ends at once, exactly like a crash.
    """

    _SIGNALS = (signal.SIGINT, signal.SIGTERM)

    def __init__(self) -> None:
        self.requested = False

    def listen(self) -> None:
        for number in self._SIGNALS:
            signal.signal(number, self._handle)

    def _handle(self, *_: object) -> None:
        self.requested = True
        for number in self._SIGNALS:
            signal.signal(number, signal.SIG_DFL)
        os.write(2, b"stopping after the current run; repeat to stop now\n")


def work(
    conn: psycopg.Connection,
    model: Model,
    tools: ToolDispatcher,
    stop: StopRequest,
    designer: DesignModel | None = None,
    caps: PlatformCaps = PlatformCaps(),
) -> None:
    """Do jobs one at a time until asked to stop. Without ``designer``, only
    runs.

    Raises ``StoreError`` or ``RunLeftUnfinished`` if it cannot go on. The job
    then stays as last saved, still claimed, until an operator acts.
    """
    name = f"worker-{os.getpid()}"
    offers = constraints_sha256(tools.catalog, caps)
    log.info("%s started (%s tools)", name, tools.scope.mode)
    worked = monotonic()
    while not stop.requested:
        for run_id in expire_due(conn):
            log.info("run %s ended: its approval ran out", run_id)
        claim = claim_next(conn, name, tools.scope, model.pin)
        if claim:
            _execute(conn, claim, model, tools, caps)
            worked = monotonic()
        elif designer and (
            task := claim_design(conn, name, designer.pin, offers)
        ):
            _design(conn, task, designer)
            worked = monotonic()
        else:
            quiet = monotonic() - worked > QUIET_AFTER_SECONDS
            time.sleep(QUIET_POLL_SECONDS if quiet else POLL_SECONDS)
    log.info("%s stopped", name)


def _execute(
    conn: psycopg.Connection,
    claim: Claim,
    model: Model,
    tools: ToolDispatcher,
    caps: PlatformCaps,
) -> None:
    store, run_id = PostgresRunStore(conn, claim), claim.run_id
    log.info("run %s claimed", run_id)
    try:
        state = _refused(conn, store, run_id, tools, caps)
        if state is None:
            state = Engine(model, store, tools=tools).run(run_id)
    except ClaimLost:
        log.warning("run %s was taken from this worker; dropped it", run_id)
    except StoreError:
        log.error("run %s stopped: the database failed", run_id)
        raise
    except Exception as error:
        log.error("run %s hit an unexpected %s", run_id, type(error).__name__)
        # A bug during the run marks it failed. If that did not happen, going
        # on would leave a claimed run behind without anybody noticing.
        if store.load(run_id).status != "failed":
            raise RunLeftUnfinished(run_id) from None
    else:
        log.info("run %s %s", run_id, state.status)


def _refused(
    conn: psycopg.Connection,
    store: RunStore,
    run_id: str,
    tools: ToolDispatcher,
    caps: PlatformCaps,
) -> RunState | None:
    """End a run of an approved workflow if one of its own tools, or a limit
    it needs, changed after it was queued. Nothing has been sent yet.

    Checked again here because the server may have been updated in between. It
    looks at tools and limits only: changed documents, briefs or versions do
    not stop a run that is already queued. Other runs are not checked.
    """
    declared = pinned_tools(conn, run_id)
    if declared is None:
        return None
    state = store.load(run_id)
    problems = incompatibilities(
        state.config, declared, catalog=tools.catalog, caps=caps
    )
    if not problems:
        return None
    first = problems[0]
    failure = RunFailure(
        code=first.code,
        message="refused before it began or continued: "
        + ", ".join(f"{p.code} ({p.ref})" for p in problems),
        limit=first.ref if first.code == "limit_lowered" else None,
    )
    details = failure.model_dump(exclude_none=True)
    if first.code == "tool_changed":
        details["tool_id"] = first.ref
    state = transition(state, "failed").evolve(failure=failure, step_turns=())
    store.save(state, [event_for(state, "run_failed", **details)])
    return state


def _design(
    conn: psycopg.Connection, claim: DesignClaim, designer: DesignModel
) -> None:
    """Whatever happens, the task is not tried again."""
    task, task_id = ClaimedTask(conn, claim), claim.task_id
    log.info("design task %s claimed", task_id)
    try:
        code = _do_design_task(task, designer)
    except ClaimLost:
        log.warning("design task %s was taken from this worker", task_id)
    except StoreError:
        log.error("design task %s stopped: the database failed", task_id)
        raise
    else:
        log.info("design task %s %s", task_id, code or "succeeded")


def _do_design_task(task: ClaimedTask, designer: DesignModel) -> str | None:
    """Returns why it failed, if it did. Either way the task has ended."""
    try:
        details, objective, sources = task.load()
        if details.kind == "design_workflow":
            return _design_workflow(task, designer, details, sources)
        if details.kind == "review_edit":
            return _review_edit(task, designer, details, sources)
        result = extract_brief(
            RecordedModel(designer, task),
            sources,
            objective,
            budget=details.budget,
        )
        task.succeed(result.value, result.attempts)
    except DesignFailed as error:
        task.fail(error.code, error.attempts)
        return error.code
    except StoreError:
        raise
    except Exception as error:
        log.error("unexpected %s in a design task", type(error).__name__)
        task.fail("internal_error")
        return "internal_error"
    return None


def _design_workflow(
    task: ClaimedTask,
    designer: DesignModel,
    details: DesignTask,
    sources: SourceSet,
) -> str | None:
    """Architect and Reviewer in turn, within the task's one budget.

    Uses the stored tools and limits, not this worker's. They are equal, or the
    task would not have been claimed.
    """
    numbers = count(1)
    design = design_workflow(
        RecordedModel(designer, task, stage="architect", numbers=numbers),
        RecordedModel(designer, task, stage="reviewer", numbers=numbers),
        task.confirmed_brief(details, sources),
        sources=sources,
        catalog=details.context.catalog,
        caps=details.context.caps,
        budget=details.budget,
    )
    if design.result is None:
        task.fail(design.stopped, design.attempts)
        return design.stopped
    task.succeed_with_version(design)
    return None


def _review_edit(
    task: ClaimedTask,
    designer: DesignModel,
    details: DesignTask,
    sources: SourceSet,
) -> None:
    """The Reviewer alone. Without a completed review the edit is still kept,
    as a version that cannot be approved.
    """
    confirmed = task.confirmed_brief(details, sources)
    draft, edit, previous = task.owner_edit(details, confirmed)
    design = review_edit(
        RecordedModel(designer, task, stage="reviewer"),
        draft,
        edit,
        confirmed,
        previous=previous,
        sources=sources,
        catalog=details.context.catalog,
        budget=details.budget,
    )
    task.succeed_with_version(design)


def main() -> int:
    logging.basicConfig(
        stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s"
    )
    log.setLevel(logging.INFO)
    stop = StopRequest()
    stop.listen()
    try:
        if hosted():
            prepare("worker")
        claude = AnthropicModel(model_settings())
        claude_designer = ClaudeDesigner(design_settings())
        limits = spending_limits()
        scope = tool_settings()
        with connect(database_settings()) as conn:
            book = PostgresSpending(conn)
            model = Metered(claude, book, "run", limits)
            designer = Metered(claude_designer, book, "design", limits)
            tools = connect_tools(scope, PostgresEffects(conn))
            work(conn, model, tools, stop, designer)
    except ValidationError as error:
        fields = [".".join(map(str, e["loc"])) for e in error.errors()]
        log.error("invalid %s: %s", error.title, ", ".join(fields) or "values")
        return 1
    except WrongSetup as error:
        log.error("not started: %s", error)
        return 1
    except RunLeftUnfinished:
        log.error("stopped; see `python -m praxis.recover list`")
        return 1
    except StoreError as error:
        log.error("stopped: %s", error)
        return 1
    except Exception as error:
        log.error("stopped: unexpected %s", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
