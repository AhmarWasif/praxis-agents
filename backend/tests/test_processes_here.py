"""Whether a process is gone, asked of the real operating system."""

import signal
import subprocess
import sys

import pytest

from praxis import processes
from praxis.processes import is_gone, this_process

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin", reason="only macOS is supported"
)


@pytest.fixture
def child():
    process = subprocess.Popen(["/bin/sleep", "60"])
    yield process
    process.kill()
    process.wait()


def sender_of(process):
    return {
        **this_process(),
        "pid": process.pid,
        "started": processes._started(process.pid),
    }


def test_running_suspended_and_ended(child) -> None:
    sender = sender_of(child)
    assert is_gone(sender) is False
    child.send_signal(signal.SIGSTOP)
    assert is_gone(sender) is False
    child.kill()
    child.wait()
    assert is_gone(sender) is True


def test_a_reused_process_id_is_another_process(child) -> None:
    sender = {**sender_of(child), "started": "Thu Jan  1 00:00:00 1970"}
    assert is_gone(sender) is True


def test_it_says_nothing_about_other_computers(child, monkeypatch) -> None:
    sender = sender_of(child)
    assert is_gone(None) is None
    assert is_gone({**sender, "computer": "another"}) is None
    monkeypatch.setattr(processes, "_output", lambda *command: None)
    assert is_gone(sender) is None  # the question failed


def test_unsupported_systems_have_no_sender(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    for function in (processes._computer, this_process):
        function.cache_clear()
    try:
        assert this_process() is None
    finally:
        for function in (processes._computer, this_process):
            function.cache_clear()


def test_the_hardware_id_is_not_kept() -> None:
    assert len(this_process()["computer"]) == 64
