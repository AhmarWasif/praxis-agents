"""Is the process that was about to write still there?

A suspended process (a sleeping laptop) looks dead to the database, but can wake
up and send. Only the operating system of the same computer can tell. So this
answers "gone" only when that is certain, and otherwise "cannot say".
"""

import hashlib
import os
import re
import subprocess
import sys
from functools import lru_cache
from typing import Any


@lru_cache(maxsize=1)
def this_process() -> dict[str, Any] | None:
    """Identifies this process for later. ``None`` where that is not possible:
    only macOS is supported, because containers can share every ID we could use.
    """
    computer, started = _computer(), _started(os.getpid())
    if not computer or not started:
        return None
    return {"computer": computer, "pid": os.getpid(), "started": started}


def is_gone(sender: dict[str, Any] | None) -> bool | None:
    """``None`` if it cannot be known from here. A suspended process exists."""
    if not sender or sender["computer"] != _computer():
        return None
    started = _started(sender["pid"])
    if started is None:
        return None
    # Process IDs are reused. The start time shows whether it is the same one.
    return started != sender["started"]


@lru_cache(maxsize=1)
def _computer() -> str | None:
    """A hash of the computer's hardware ID, which itself is not stored."""
    if sys.platform != "darwin":
        return None
    done = _output(
        "/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"
    )
    found = done and re.search(r'"IOPlatformUUID" = "([^"]+)"', done[1])
    if not found:
        return None
    return hashlib.sha256(f"praxis-sender:{found[1]}".encode()).hexdigest()


def _started(pid: int) -> str | None:
    """When the process with this ID started, "" if there is none, ``None`` if
    the question failed.
    """
    done = _output("/bin/ps", "-o", "lstart=", "-p", str(pid))
    if done is None:
        return None
    code, text = done
    if code == 0 and text:
        return text
    return "" if (code, text) == (1, "") else None


def _output(*command: str) -> tuple[int, str] | None:
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=10,
            env={"LC_ALL": "C", "TZ": "UTC"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.stderr.strip():
        return None
    return done.returncode, done.stdout.strip()
