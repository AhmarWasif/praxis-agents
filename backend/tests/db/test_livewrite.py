"""A rehearsal of the live demonstration: the real tool, real processes and the
real database, with a made-up GitHub. Free.
"""

import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from praxis.db.connection import connect
from praxis.settings import database_settings
from tests.db.schemas import drop_test_schema, new_schema_name
from tests.db.test_processes import PASSED_ON
from tests.tools.fake_github import FakeGitHub
from tests.tools.test_github_writes import WRITING

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

ON = {"PRAXIS_ALLOW_LIVE_WRITES": "1"}


class Stage:
    def __init__(self, folder, schema):
        self.folder, self.schema = folder, schema
        self.github = FakeGitHub(folder / "github.json")

    def __call__(self, *command, code=0, **extra):
        done = subprocess.run(
            [sys.executable, "-m", "tests.db.livewrite_child", *command],
            cwd=Path(__file__).parents[2],
            env={
                **{k: os.environ[k] for k in PASSED_ON if k in os.environ},
                **WRITING,
                "PRAXIS_GITHUB_WRITE_LABELS": "praxis-test",
                "LAB_FOLDER": str(self.folder),
                "LAB_SCHEMA": self.schema,
                **extra,
            },
            capture_output=True,
            text=True,
            timeout=90,
        )
        text = done.stdout + done.stderr
        assert done.returncode == code, text
        assert "write-token" not in text
        return text

    def sha256(self):
        return re.findall(r"^[0-9a-f]{64}$", self("look"), re.M)[-1]

    def sql(self, statement, *values):
        settings = database_settings().model_copy(
            update={"schema_name": self.schema}
        )
        with connect(settings) as conn:
            done = conn.execute(statement, values)
            return done.fetchall() if done.description else None


@pytest.fixture
def stage(tmp_path):
    schema = new_schema_name()
    yield Stage(tmp_path, schema)
    with connect(database_settings()) as conn:
        if conn.execute(
            "select 1 from pg_namespace where nspname = %s", (schema,)
        ).fetchone():
            drop_test_schema(conn, schema)


def propose(stage, scenario):
    stage("start", scenario)
    assert "awaiting_approval" in stage("work", **ON)


def test_the_whole_demonstration(stage) -> None:
    github = stage.github
    assert "run `setup` first" in stage("preflight", code=1)
    stage("setup")
    assert "already set up" in stage("setup", code=1)
    assert "`preflight` has to pass" in stage("start", "comment", code=1)
    assert "Nothing was written" in stage("preflight")

    # 1. A comment. Every process here is a new one, so the pause survives.
    assert "the next scenario is comment" in stage("start", "label", code=1)
    stage("start", "comment")
    assert "live writes are off" in stage("work", code=1)
    assert "awaiting_approval" in stage("work", **ON)
    assert github.posts == []
    assert "next: look" in stage("work", code=1, **ON)
    assert "action_does_not_match" in stage("approve", "0" * 64, code=1)
    assert "has not ended" in stage("verify", code=1)
    key = stage.sha256()
    stage("approve", key)
    assert "already_decided" in stage("approve", key, code=1)
    assert "live writes are off" in stage("work", code=1)
    assert github.posts == []  # approved, but nobody switched writing on
    assert "succeeded" in stage("work", **ON)
    assert len(github.posts) == 1
    assert "not verified" in stage("start", "label", code=1)
    assert "1 of 3" in stage("verify")

    # 2. A label.
    propose(stage, "label")
    stage("approve", stage.sha256())
    stage("work", **ON)
    assert "2 of 3" in stage("verify")
    assert github.data["labels"] == ["bug", "praxis-test"]

    # 3. A rejection.
    propose(stage, "reject")
    key = stage.sha256()
    assert "it may not write" in stage("approve", key, code=1)
    stage("reject", key)
    assert "succeeded" in stage("work", **ON)
    assert "2 of 3" in stage("verify")
    assert len(github.posts) == 2

    # 4. The worker dies after GitHub accepted the comment.
    propose(stage, "crash")
    stage("approve", stage.sha256())
    assert "killing" in stage("work", code=-signal.SIGKILL, **ON)
    assert len(github.posts) == 3
    assert "its worker holds it" in stage("work", code=1, **ON)
    stage("recover", "interrupt", "--force")
    assert "refused" in stage("recover", "resume", code=1)
    assert "it happened" in stage("recover", "reconcile")
    assert "succeeded" in stage("work", **ON)
    assert "3 of 3" in stage("verify")

    assert len(github.posts) == 3
    assert len(github.data["comments"]) == 2
    for scenario in ("comment", "crash"):
        assert "all scenarios" in stage("start", scenario, code=1)
    log = stage("status")
    assert "verified   crash" in log
    assert "write-token" not in (
        stage.folder / "results" / "attempts.jsonl"
    ).read_text()


def ready(stage, scenario="comment"):
    stage("setup")
    stage("preflight")
    propose(stage, scenario)


def test_another_target_is_refused(stage) -> None:
    ready(stage)
    key = stage.sha256()
    for name, value in (
        ("PRAXIS_GITHUB_WRITE_REPOSITORY", "octo-org/another"),
        ("PRAXIS_GITHUB_WRITE_ISSUE", "13"),
        ("PRAXIS_GITHUB_WRITE_LABELS", "bug"),
    ):
        changed = {name: value, **ON}
        for command in (["work"], ["approve", key], ["preflight"], ["verify"]):
            text = stage(*command, code=1, **changed)
            assert "another repository, issue or label" in text
    assert stage.github.posts == []


def test_a_wrong_place_does_not_pass_the_preflight(stage) -> None:
    stage("setup")
    stage.github.change(private=False, known_labels=[], labels=["praxis-test"])
    text = stage("preflight", code=1)
    for part in ("not private", "has no label", "already has the label"):
        assert part in text
    assert "has to pass" in stage("start", "comment", code=1)
    assert stage.github.posts == []


def test_an_expired_approval_never_writes(stage) -> None:
    """Approved in time, used too late. Its rule is off for a moment, to move the
    expiry into the past.
    """
    ready(stage)
    stage("approve", stage.sha256())
    stage.sql("alter table approvals disable trigger user")
    stage.sql("alter table approvals drop constraint approvals_check3")
    stage.sql("update approvals set expires_at = now() - interval '1 second'")
    stage.sql("alter table approvals enable trigger user")
    assert "failed" in stage("work", **ON)
    assert stage.github.posts == []
    assert "NOT as expected" in stage("verify", code=1)
    assert "not verified as expected" in stage("start", "label", code=1)


def test_an_unknown_outcome_is_not_repeated(stage) -> None:
    ready(stage)
    stage.github.change(post="ReadTimeout")
    stage("approve", stage.sha256())
    assert "interrupted" in stage("work", **ON)
    for _ in range(2):
        assert "recover reconcile" in stage("work", code=1, **ON)
        assert "could still arrive" in stage("recover", "reconcile", code=1)
        assert "refused" in stage("recover", "resume", code=1)
    assert len(stage.github.posts) == 1
    stage("recover", "fail")
    assert "NOT as expected" in stage("verify", code=1)
    assert "not verified as expected" in stage("start", "label", code=1)
    assert len(stage.github.posts) == 1


def test_the_fourth_attempt_is_refused(stage) -> None:
    """Three earlier attempts are put into the database by hand."""
    ready(stage)
    ((run_id, action),) = stage.sql(
        "select run_id, action::text from approvals"
    )
    stage.sql("alter table approvals disable trigger user")
    stage.sql("alter table action_records disable trigger user")
    for number in range(3):
        key = f"00000000-0000-4000-8000-00000000000{number}"
        text = json.dumps({**json.loads(action), "action_id": key})
        stage.sql(
            "insert into approvals (action_id, run_id, action, action_sha256, "
            "expires_at, status, requested_at, decided_at, decided_by, used_at) "
            "values "
            "(%s, %s, %s, encode(sha256(convert_to(%s, 'UTF8')), 'hex'), "
            "(%s::json ->> 'expires_at')::timestamptz, 'used', "
            "now() - interval '1 hour', now(), 'x', now())",
            *(key, run_id, text, text, text),
        )
        stage.sql("insert into action_records (action_id) values (%s)", key)
    stage.sql("alter table approvals enable trigger user")
    stage.sql("alter table action_records enable trigger user")
    (key,) = re.findall(r"^[0-9a-f]{64}$", stage("look"), re.M)
    stage("approve", key)
    assert "failed" in stage("work", **ON)
    assert stage.github.posts == []
