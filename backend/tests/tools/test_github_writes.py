"""The live-write connector against a made-up GitHub."""

import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from praxis.runtime.engine import Engine
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.recovery import RecoveryRefused
from praxis.runtime.state import ToolScope
from praxis.runtime.store import InMemoryRunStore
from praxis.settings import live_write_settings, tool_settings
from praxis.tools.actions import ADD_LABELS, CREATE_COMMENT
from praxis.tools.dispatcher import ToolError
from praxis.tools.github_writes import OutcomeUnknown, writing_dispatcher
from praxis.tools.server import connect_tools
from praxis.workflow.validation import PlatformCaps
from tests.actions import COMMENT, action_config, owner_says
from tests.runtime.scripts import finish
from tests.tools.fake_github import FakeGitHub
from tests.tools.scripts import call

LABEL = call(ADD_LABELS, issue_number=12, labels=["praxis-test"])
DONE = finish({"done": "yes"})
COMMENTS, LABELLING = "/issues/12/comments", "/issues/12/labels"


class Desk:
    def __init__(self, tmp_path, *replies, **facts):
        self.github = FakeGitHub(tmp_path / "github.json", **facts)
        self.allowed, self.asked = True, 0
        self.store = InMemoryRunStore()
        self.model = FakeModel({"clerk": replies})
        self.now = datetime(2026, 12, 29, 12, tzinfo=UTC)
        self.tools = self.connect()
        self.run_id = (
            self.engine()
            .start(
                action_config(),
                {"issue_number": 12},
                catalog=self.tools.catalog,
                caps=PlatformCaps(),
            )
            .run_id
        )

    def connect(self, *, labels=("praxis-test",), **options):
        return writing_dispatcher(
            self.github.connect(**options), labels=labels, allow=self.allow
        )

    def allow(self, action):
        self.asked += 1
        if not self.allowed:
            raise ToolError("write_limit", "no more", fatal=True)

    def engine(self):
        return Engine(
            self.model, self.store, tools=self.tools, now=lambda: self.now
        )

    def run(self):
        return self.engine().run(self.run_id)

    def approved(self):
        self.run()
        return owner_says(self.store, self.run_id, approve=True)


@pytest.fixture
def desk(tmp_path):
    return lambda *replies, **facts: Desk(tmp_path, *replies, **facts)


# --- What is sent -----------------------------------------------------------------


def test_an_approved_comment_is_one_request(desk) -> None:
    desk = desk(COMMENT, DONE)
    pending = desk.run().pending
    assert desk.github.posts == []
    owner_says(desk.store, desk.run_id, approve=True)
    assert desk.run().status == "succeeded"
    body = pending.action.arguments["body"]
    assert desk.github.posts == [["POST", COMMENTS, {"body": body}]]
    result = desk.model.requests[1].step_turns[0].tool_call.result
    assert result == {
        "issue_number": 12,
        "comment_id": 1,
        "exact_text": True,
        "copies": 1,
    }


def test_approved_labels_are_one_request(desk) -> None:
    desk = desk(LABEL, DONE)
    desk.approved()
    assert desk.run().status == "succeeded"
    assert desk.github.posts == [
        ["POST", LABELLING, {"labels": ["praxis-test"]}]
    ]
    assert desk.github.data["labels"] == ["bug", "praxis-test"]


def test_only_two_kinds_of_request_can_write(desk) -> None:
    issue = desk().github.connect()
    for part in ("", "lock", "../13/comments", "assignees"):
        with pytest.raises(ValueError):
            issue.post(part, {}, 200, 1.0)


# --- What never reaches GitHub ----------------------------------------------------


@pytest.mark.parametrize("reply", [COMMENT, LABEL])
def test_a_rejected_action_sends_nothing(desk, reply) -> None:
    desk = desk(reply, DONE)
    desk.run()
    owner_says(desk.store, desk.run_id, approve=False)
    assert desk.run().status == "succeeded"
    assert (desk.github.posts, desk.asked) == ([], 0)


def test_an_expired_approval_sends_nothing(desk) -> None:
    desk = desk(COMMENT, DONE)
    desk.approved()
    desk.now += timedelta(hours=24)
    assert desk.run().failure.code == "approval_expired"
    assert (desk.github.posts, desk.asked) == ([], 0)


@pytest.mark.parametrize(
    "change",
    [
        {"repository": "octo-org/another"},
        {"issue_number": 13},
        {"labels": ("other",)},
    ],
)
def test_a_changed_target_sends_nothing(desk, change) -> None:
    """The settings changed between the approval and the write."""
    desk = desk(LABEL, DONE)
    desk.approved()
    desk.tools = desk.connect(**change)
    state = desk.run()
    assert state.failure.code in ("approval_invalid", "scope_violation")
    assert (desk.github.posts, desk.asked) == ([], 0)


def test_the_writer_itself_refuses_another_place(desk) -> None:
    """Even if everything before it had failed."""
    desk = desk(COMMENT)
    action = desk.run().pending.action
    writer = desk.tools._writers[CREATE_COMMENT]
    for change in (
        {"scope": ToolScope(mode="live", resource="octo-org/another")},
        {"scope": ToolScope(mode="sandbox", resource="octo-org/test-repo")},
        {"arguments": {**action.arguments, "issue_number": 13}},
    ):
        with pytest.raises(ToolError):
            writer.write(action.model_copy(update=change), 5.0)
    labels = action.model_copy(
        update={"arguments": {"issue_number": 12, "labels": ["bug"]}}
    )
    with pytest.raises(ToolError):
        desk.tools._writers[ADD_LABELS].write(labels, 5.0)
    assert (desk.github.posts, desk.asked) == ([], 0)


def test_no_write_beyond_the_limit(desk) -> None:
    desk = desk(COMMENT, DONE)
    desk.approved()
    desk.allowed = False
    state = desk.run()
    assert (state.failure.code, desk.github.posts) == ("tool_error", [])


@pytest.mark.parametrize(
    "reply",
    [
        call(CREATE_COMMENT, issue_number=13, body="x"),
        call(ADD_LABELS, issue_number=13, labels=["praxis-test"]),
        call(ADD_LABELS, issue_number=12, labels=["bug"]),
    ],
)
def test_other_issues_and_labels_cannot_be_proposed(desk, reply) -> None:
    desk = desk(reply, DONE)
    assert desk.run().status == "succeeded"
    assert desk.model.requests[1].correction.code == "invalid_arguments"
    assert desk.github.posts == []


def test_a_label_that_does_not_exist_is_not_sent(desk) -> None:
    desk = desk(LABEL, DONE, known_labels=[])
    desk.run()
    assert "no label" in desk.model.requests[1].correction.message
    assert desk.github.posts == []


# --- Answers ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    ["301", "307", "400", "401", "403", "404", "410", "422", "429"]
    + ["ConnectError", "ConnectTimeout"],
)
def test_a_clear_refusal_is_final_and_not_repeated(desk, answer) -> None:
    desk = desk(COMMENT, DONE, post=answer)
    desk.approved()
    state = desk.run()
    assert state.status in ("succeeded", "failed")
    assert state.tool_calls[0].status == "error"
    assert "external text" not in state.model_dump_json()
    assert len(desk.github.posts) == 1


UNCLEAR = [
    *("200", "202", "408", "409", "500", "502", "503", "504"),
    *("ReadTimeout", "WriteTimeout", "ReadError", "RemoteProtocolError"),
]


@pytest.mark.parametrize("answer", UNCLEAR)
def test_an_unclear_answer_is_looked_up_and_not_repeated(desk, answer) -> None:
    desk = desk(COMMENT, DONE, post=f"+{answer}")  # it was carried out
    desk.approved()
    assert desk.run().status == "succeeded"
    assert len(desk.github.posts) == 1
    assert len(desk.github.data["comments"]) == 1


@pytest.mark.parametrize("answer", UNCLEAR)
def test_an_unclear_answer_without_effect_stops_the_run(desk, answer) -> None:
    desk = desk(COMMENT, DONE, post=answer)
    desk.approved()
    assert desk.run().status == "interrupted"
    with pytest.raises(RecoveryRefused):
        desk.run()
    assert len(desk.github.posts) == 1


def test_a_success_that_cannot_be_seen_is_not_believed(desk) -> None:
    desk = desk(COMMENT, DONE, post="201")
    desk.approved()
    assert desk.run().status == "interrupted"
    assert len(desk.github.posts) == 1


def test_an_unknown_outcome_does_not_show_the_answer(desk) -> None:
    desk = desk(post="500")
    with pytest.raises(OutcomeUnknown) as caught:
        desk.github.connect().post("comments", {"body": "x"}, 201, 1.0)
    assert str(caught.value) == "status 500"


# --- Finding it again -------------------------------------------------------------


def test_a_comment_is_found_behind_many_others(desk) -> None:
    desk = desk(COMMENT)
    action = desk.run().pending.action
    data = desk.github.data
    for number in range(150):
        desk.github.add_comment(data, f"other {number}")
    desk.github.add_comment(data, action.arguments["body"].replace("\n", "\r\n"))
    desk.github._save(data)
    writer = desk.tools._writers[CREATE_COMMENT]
    found = writer.find(action, 5.0)
    assert (found["comment_id"], found["exact_text"]) == (151, True)

    desk.github.add_comment(data, "Edited. " + action.arguments["body"])
    desk.github._save(data)
    assert writer.find(action, 5.0)["copies"] == 2


def test_absent_is_only_said_after_reading_everything(desk) -> None:
    desk = desk(COMMENT)
    action = desk.run().pending.action
    writer = desk.tools._writers[CREATE_COMMENT]
    assert writer.find(action, 5.0) is None
    data = desk.github.data
    for number in range(1_001):
        desk.github.add_comment(data, "other")
    desk.github._save(data)
    with pytest.raises(ToolError, match="too_many_comments"):
        writer.find(action, 5.0)


# --- Off by default ---------------------------------------------------------------

READING = {
    "PRAXIS_GITHUB_TOKEN": "read-token",
    "PRAXIS_GITHUB_REPOSITORY": "octo-org/reading",
}
WRITING = {
    "PRAXIS_GITHUB_WRITE_TOKEN": "write-token",
    "PRAXIS_GITHUB_WRITE_REPOSITORY": "octo-org/test-repo",
    "PRAXIS_GITHUB_WRITE_ISSUE": "12",
    "PRAXIS_GITHUB_WRITE_LABELS": "praxis-test, other",
}


def test_live_writes_are_off_unless_exactly_one() -> None:
    settings = live_write_settings(WRITING)
    assert settings.enabled is False
    assert (settings.issue_number, settings.labels) == (
        12,
        ("praxis-test", "other"),
    )
    assert "write-token" not in repr(settings) + settings.model_dump_json()
    for value in ("", "0", "true", "yes", "2"):
        given = {**WRITING, "PRAXIS_ALLOW_LIVE_WRITES": value}
        assert live_write_settings(given).enabled is False
    given = {**WRITING, "PRAXIS_ALLOW_LIVE_WRITES": "1"}
    assert live_write_settings(given).enabled is True


@pytest.mark.parametrize("missing", WRITING)
def test_every_part_of_the_target_is_needed(missing) -> None:
    with pytest.raises(ValueError):
        live_write_settings({**WRITING, missing: " "})


def test_the_reading_token_and_repository_are_refused() -> None:
    live_write_settings({**READING, **WRITING})
    for read, write in (
        ("PRAXIS_GITHUB_TOKEN", "PRAXIS_GITHUB_WRITE_TOKEN"),
        ("PRAXIS_GITHUB_REPOSITORY", "PRAXIS_GITHUB_WRITE_REPOSITORY"),
    ):
        with pytest.raises(ValueError, match="must not be") as caught:
            live_write_settings({**READING, **WRITING, write: READING[read]})
        assert READING[read] not in str(caught.value)


def test_the_product_cannot_write_even_with_all_settings(monkeypatch) -> None:
    everything = {
        **READING,
        **WRITING,
        "PRAXIS_TOOL_MODE": "live",
        "PRAXIS_ALLOW_LIVE_WRITES": "1",
    }
    for name, value in everything.items():
        monkeypatch.setenv(name, value)
    tools = connect_tools(tool_settings())
    assert (tools._writers, tools.scope.mode) == ({}, "live")


def test_the_product_does_not_even_load_the_writing_code() -> None:
    code = (
        "import sys, praxis.main, praxis.worker, praxis.recover; "
        "sys.exit('praxis.tools.github_writes' in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).parents[2]
    )
    assert done.returncode == 0
