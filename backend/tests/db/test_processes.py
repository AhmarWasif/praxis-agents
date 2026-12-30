"""Real worker processes, really killed. Needs the real database; free.

Each test starts ``crash_lab worker``, which runs the real worker loop with a
scripted model, and waits until it is in the middle of a call.
"""

import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from praxis.db.design_queue import interrupt_design
from praxis.db.designs import PostgresDesignStore
from praxis.db.queue import fail, interrupt, resume
from praxis.db.store import PostgresRunStore
from praxis.design.tasks import usage_of
from praxis.runtime.recovery import RecoveryRefused
from tests.db.crash_lab import (
    confirm_lab_brief,
    lab_edit,
    make_lab_version,
    queue_lab_edit,
    queue_lab_design,
    queue_lab_run,
    queue_lab_workflow,
)

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

BACKEND = Path(__file__).parents[2]
# The child gets no Claude key, GitHub token or API token.
PASSED_ON = ("PATH", "HOME", "PRAXIS_DATABASE_URL", "PRAXIS_DATABASE_CA_CERT")
SECONDS = 60


class Worker:
    def __init__(self, schema: str, *options: str) -> None:
        self._log = tempfile.TemporaryFile("w+")
        self.process = subprocess.Popen(
            [
                *(sys.executable, "-m", "tests.db.crash_lab"),
                *("worker", schema, *options),
            ],
            cwd=BACKEND,
            env={k: os.environ[k] for k in PASSED_ON if k in os.environ},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._log,
            text=True,
        )
        self.said: list[str] = []
        self._lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self._lines.put(line.strip())
        self._lines.put(None)

    def wait_for(self, start: str) -> None:
        while True:
            line = self._lines.get(timeout=SECONDS)
            assert line is not None, f"worker ended early:\n{self.log()}"
            self.said.append(line)
            if line.startswith(start):
                return

    def stop(self, number: signal.Signals) -> int:
        self.process.send_signal(number)
        return self.process.wait(timeout=SECONDS)

    def release(self) -> None:
        self.process.stdin.write("\n")
        self.process.stdin.flush()

    def log(self) -> str:
        self._log.seek(0)
        return self._log.read()

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.process.stdin.close()
        self._log.close()


@pytest.fixture
def worker(database):
    started = []

    def _start(*options):
        started.append(Worker(database.schema_name, *options))
        return started[-1]

    yield _start
    for each in started:
        each.close()


@pytest.fixture
def run_id(conn):
    return queue_lab_run(conn)


def finish_with(worker, conn, run_id):
    """A second process runs the job to its end, then stops when asked."""
    second = worker()
    second.wait_for("MODEL triage_writer")
    assert second.stop(signal.SIGTERM) == 0, second.log()
    state = PostgresRunStore(conn).load(run_id)
    assert state.status == "succeeded", state.failure
    return second, state


def tools_called(worker):
    """Every tool call of a worker that has ended. Ask once per worker."""
    while (line := worker._lines.get(timeout=SECONDS)) is not None:
        worker.said.append(line)
    return [line for line in worker.said if line.startswith("TOOL")]


def test_killed_during_a_model_call(worker, conn, run_id) -> None:
    first = worker("--pause", "model")
    first.wait_for("PAUSED during a model")
    assert first.stop(signal.SIGKILL) == -signal.SIGKILL
    assert tools_called(first) == ["TOOL github.get_issue"]

    store = PostgresRunStore(conn)
    # Nothing noticed: the run still looks as if somebody were working on it.
    assert store.load(run_id).status == "running"
    with pytest.raises(RecoveryRefused, match="active"):
        interrupt(conn, run_id)
    interrupt(conn, run_id, force=True)
    resume(conn, run_id)

    second, state = finish_with(worker, conn, run_id)
    assert tools_called(second) == ["TOOL github.list_issue_comments"]
    usage = state.usage
    assert (usage.unmeasured_calls, usage.assumed_tokens) == (1, 120)
    assert (usage.model_calls, usage.tool_calls) == (5, 2)
    assert usage.input_tokens + usage.output_tokens == 4 * 120
    types = [e.type for e in store.events(run_id)]
    assert types.count("run_interrupted") == types.count("run_resumed") == 1


def test_killed_during_a_tool_call(worker, conn, run_id) -> None:
    first = worker("--pause", "tool")
    first.wait_for("PAUSED during a tool")
    assert first.stop(signal.SIGKILL) == -signal.SIGKILL
    interrupt(conn, run_id, force=True)
    with pytest.raises(RecoveryRefused, match="t1"):
        resume(conn, run_id)
    assert fail(conn, run_id).failure.code == "interrupted"


def test_worker_that_was_only_slow_is_locked_out(worker, conn, run_id) -> None:
    slow = worker("--pause", "model")
    slow.wait_for("PAUSED during a model")
    interrupt(conn, run_id, force=True)
    resume(conn, run_id)
    finish_with(worker, conn, run_id)
    store = PostgresRunStore(conn)
    before = (store.load(run_id), store.events(run_id))

    slow.release()
    assert slow.stop(signal.SIGTERM) == 0
    assert "was taken from this worker" in slow.log()
    assert (store.load(run_id), store.events(run_id)) == before
    assert tools_called(slow) == ["TOOL github.get_issue"]


def test_first_signal_lets_the_run_finish(worker, conn, run_id) -> None:
    first = worker("--pause", "model")
    first.wait_for("PAUSED during a model")
    first.process.send_signal(signal.SIGTERM)
    first.release()
    assert first.process.wait(timeout=SECONDS) == 0, first.log()
    assert PostgresRunStore(conn).load(run_id).status == "succeeded"


def test_killed_during_a_design_call(worker, conn) -> None:
    task_id = queue_lab_design(conn).id
    first = worker("--pause", "design")
    first.wait_for("PAUSED during a design")
    assert first.stop(signal.SIGKILL) == -signal.SIGKILL

    store = PostgresDesignStore(conn)
    # Nothing noticed, and the call already counts.
    assert store.task(task_id)[0].status == "running"
    before = usage_of(store.events(task_id))
    assert (before.unmeasured_calls, before.assumed_tokens) == (1, 1_000)

    with pytest.raises(RecoveryRefused, match="active"):
        interrupt_design(conn, str(task_id))
    interrupt_design(conn, str(task_id), force=True)
    assert usage_of(store.events(task_id)) == before

    # A new worker does other work, and leaves the ended task alone.
    second, _ = finish_with(worker, conn, queue_lab_run(conn))
    tools_called(second)  # reads everything it said
    assert "DESIGN" not in second.said
    task, brief_id = store.task(task_id)
    assert (task.status, brief_id) == ("interrupted", None)


def test_slow_design_worker_is_locked_out(worker, conn) -> None:
    task_id = queue_lab_design(conn).id
    slow = worker("--pause", "design")
    slow.wait_for("PAUSED during a design")
    interrupt_design(conn, str(task_id), force=True)
    store = PostgresDesignStore(conn)
    before = store.events(task_id)
    slow.release()
    assert slow.stop(signal.SIGTERM) == 0
    assert "was taken from this worker" in slow.log()
    assert store.events(task_id) == before
    assert store.task(task_id)[1] is None


def test_killed_during_a_review(worker, conn) -> None:
    """The Architect has been paid; the Reviewer's reply is lost."""
    extraction = queue_lab_design(conn)
    brief = confirm_lab_brief(conn, extraction)
    task_id = queue_lab_workflow(conn, brief, extraction.id).id
    first = worker("--pause", "review")
    first.wait_for("PAUSED during a review")
    assert first.stop(signal.SIGKILL) == -signal.SIGKILL

    store = PostgresDesignStore(conn)
    before = usage_of(store.events(task_id))
    assert (before.model_calls, before.unmeasured_calls) == (2, 1)
    assert (before.input_tokens, before.assumed_tokens) == (100, 1_000)
    interrupt_design(conn, str(task_id), force=True)
    assert usage_of(store.events(task_id)) == before

    second, _ = finish_with(worker, conn, queue_lab_run(conn))
    tools_called(second)
    assert "DESIGN" not in second.said
    task, version_id = store.task(task_id)
    assert (task.status, version_id) == ("interrupted", None)
    # The owner may ask again, on purpose.
    again = queue_lab_workflow(conn, brief, task_id)
    assert again.number == task.number + 1
    interrupt_design(conn, str(again.id))


def test_killed_during_the_review_of_an_edit(worker, conn) -> None:
    """The edit is kept, nothing is repeated, and it can be sent again."""
    extraction = queue_lab_design(conn)
    brief = confirm_lab_brief(conn, extraction)
    version = make_lab_version(conn, brief, extraction.id)
    task_id = queue_lab_edit(conn, version, lab_edit(conn, version, brief)).id
    first = worker("--pause", "review")
    first.wait_for("PAUSED during a review")
    assert first.stop(signal.SIGKILL) == -signal.SIGKILL

    store = PostgresDesignStore(conn)
    used = usage_of(store.events(task_id))
    assert (used.model_calls, used.unmeasured_calls) == (1, 1)
    interrupt_design(conn, str(task_id), force=True)
    task, made = store.task(task_id)
    assert (task.status, made) == ("interrupted", None)

    second, _ = finish_with(worker, conn, queue_lab_run(conn))
    tools_called(second)
    assert "DESIGN" not in second.said
    again = lab_edit(conn, version, brief)
    assert again.edit == task.context.edit
    again = queue_lab_edit(conn, version, again)
    interrupt_design(conn, str(again.id))
