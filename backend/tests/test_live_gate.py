"""Ordinary test runs must never reach a real service."""

import socket
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

BACKEND = Path(__file__).parents[1]
FLAG = "PRAXIS_RUN_LIVE_TESTS"


def test_network_is_blocked_in_ordinary_tests() -> None:
    with pytest.raises(RuntimeError, match="network"):
        socket.create_connection(("127.0.0.1", 9))
    with pytest.raises(RuntimeError, match="network"):
        socket.getaddrinfo("api.anthropic.com", 443)
    # The database driver connects in C, so it has to be blocked separately.
    for connect in (psycopg.connect, psycopg.Connection.connect):
        with pytest.raises(RuntimeError, match="network"):
            connect("host=127.0.0.1 port=9")


@pytest.mark.parametrize(
    ("arguments", "environment", "outcome"),
    [
        ([], {FLAG: "1"}, "6 deselected"),
        (["-m", "live"], {}, "6 skipped"),
        (["-m", "live"], {FLAG: "true"}, "6 skipped"),
        # Both switches on: it starts, then stops for want of settings.
        (["-m", "live"], {FLAG: "1"}, "6 failed"),
    ],
    ids=["flag only", "marker only", "flag not exactly 1", "both"],
)
def test_live_tests_need_both_switches(arguments, environment, outcome) -> None:
    # A fresh environment: no credentials from this shell are passed on.
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
        + ["tests/live", *arguments],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert outcome in result.stdout
    assert "passed" not in result.stdout


@pytest.mark.parametrize(
    ("arguments", "environment", "outcome"),
    [
        ([], {"PRAXIS_RUN_DATABASE_TESTS": "1"}, "deselected"),
        (["-m", "database"], {}, "skipped"),
        # Both switches on: it starts, then stops for want of settings.
        (["-m", "database"], {"PRAXIS_RUN_DATABASE_TESTS": "1"}, "error"),
    ],
    ids=["flag only", "marker only", "both"],
)
def test_database_tests_need_both_switches(
    arguments, environment, outcome
) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
        + ["tests/db/test_database.py", *arguments],
        cwd=BACKEND,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert outcome in result.stdout
    assert "passed" not in result.stdout
