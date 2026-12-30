"""The live connector against a mocked GitHub."""

import httpx2
import pytest
from pydantic import SecretStr

from praxis.runtime.fake_model import FakeModel
from praxis.tools.dispatcher import ToolError
from praxis.tools.github import GitHubIssues, github_dispatcher
from tests.tools.github_stub import (
    API,
    REPOSITORY,
    TOKEN,
    GitHubStub,
    comment_json,
    issue_json,
)
from tests.tools.scripts import (
    ERROR_CODE,
    INCIDENT_CODE,
    coordinated_replies,
    triage_config,
)

NUMBER = {"issue_number": 12}


def test_get_issue_sends_one_scoped_get() -> None:
    stub = GitHubStub()
    result = stub.connect().get_issue(NUMBER, 60.0)
    (request,) = stub.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/issues/12")
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.headers["x-github-api-version"] == "2026-03-10"
    assert set(request.extensions["timeout"].values()) == {10.0}
    assert result["body"] == f"Export fails with {ERROR_CODE}."
    assert result["labels"] == ["bug", "old-style"]
    assert result["truncated"] is False
    assert "unrelated" not in result


def test_list_comments_reads_one_bounded_page() -> None:
    link = f'<{API}/issues/12/comments?page=2>; rel="next"'
    stub = GitHubStub(
        httpx2.Response(200, json=[comment_json()], headers={"link": link})
    )
    result = stub.connect().list_comments(NUMBER, 3.0)
    (request,) = stub.requests
    assert str(request.url) == f"{API}/issues/12/comments?per_page=20"
    assert set(request.extensions["timeout"].values()) == {3.0}
    assert result["truncated"] is True  # more pages exist; none was fetched
    assert INCIDENT_CODE in result["comments"][0]["body"]
    assert result["comments"][0]["author"] == "unknown"


STATUSES = [
    (301, {"location": "https://api.github.com/x"}, "moved", False),
    (401, {}, "not_authorized", True),
    (403, {}, "not_authorized", True),
    (403, {"x-ratelimit-remaining": "0"}, "rate_limited", False),
    (403, {"retry-after": "60"}, "rate_limited", False),
    (404, {}, "not_found", False),
    (410, {}, "not_found", False),
    (418, {}, "unexpected_status", True),
    (429, {}, "rate_limited", False),
    (500, {}, "unavailable", False),
    (503, {}, "unavailable", False),
]


@pytest.mark.parametrize("tool", ["get_issue", "list_comments"])
@pytest.mark.parametrize(("status", "headers", "code", "fatal"), STATUSES)
def test_error_status(tool, status, headers, code, fatal) -> None:
    stub = GitHubStub(
        httpx2.Response(status, headers=headers, text="external text")
    )
    with pytest.raises(ToolError) as caught:
        getattr(stub.connect(), tool)(NUMBER, 60.0)
    assert (caught.value.code, caught.value.fatal) == (code, fatal)
    assert "external text" not in str(caught.value)
    assert len(stub.requests) == 1  # no retry, no redirect followed


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (httpx2.ConnectTimeout("slow"), "timeout"),
        (httpx2.ReadTimeout("slow"), "timeout"),
        (httpx2.ConnectError("down"), "unavailable"),
        (httpx2.Response(200, text="<html>"), "bad_response"),
        (httpx2.Response(200, json=[1]), "bad_response"),
        (httpx2.Response(200, content=b"[" * 100_000), "bad_response"),
        (httpx2.Response(200, content=b" " * 1_000_001), "response_too_large"),
        (httpx2.Response(200, json=issue_json(pull_request={})), "pull_request"),
    ],
)
def test_unusable_reply(reply, code) -> None:
    with pytest.raises(ToolError) as caught:
        GitHubStub(reply).connect().get_issue(NUMBER, 60.0)
    assert (caught.value.code, caught.value.fatal) == (code, False)


@pytest.mark.parametrize(
    "changes",
    [
        {"repository_url": "https://api.github.com/repos/other/repo"},
        {"repository_url": f"{API}-2"},
        {"number": 13},
    ],
)
def test_issue_from_elsewhere_is_refused(changes) -> None:
    stub = GitHubStub(httpx2.Response(200, json=issue_json(**changes)))
    with pytest.raises(ToolError) as caught:
        stub.connect().get_issue(NUMBER, 60.0)
    assert (caught.value.code, caught.value.fatal) == ("out_of_scope", True)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"issue_url": f"{API}/issues/13"}, "out_of_scope"),
        (
            {"html_url": f"https://github.com/{REPOSITORY}/pull/12#c1"},
            "pull_request",
        ),
    ],
)
def test_comments_from_elsewhere_are_refused(changes, code) -> None:
    stub = GitHubStub(httpx2.Response(200, json=[comment_json(**changes)]))
    with pytest.raises(ToolError) as caught:
        stub.connect().list_comments(NUMBER, 60.0)
    assert caught.value.code == code


def test_slow_drip_is_stopped_at_the_deadline() -> None:
    now = 0.0

    class Drip(httpx2.SyncByteStream):
        sent = 0

        def __iter__(self):
            nonlocal now
            while True:
                now += 1.0  # never slow enough to trip a read timeout
                Drip.sent += 1
                yield b" "

    stub = GitHubStub(httpx2.Response(200, stream=Drip()))
    with pytest.raises(ToolError) as caught:
        stub.connect(clock=lambda: now).get_issue(NUMBER, 60.0)
    assert caught.value.code == "timeout"
    assert Drip.sent == 11


@pytest.mark.parametrize("number", [0, -1, 2**31])
def test_impossible_number_sends_nothing(number) -> None:
    stub = GitHubStub()
    with pytest.raises(ToolError):
        stub.connect().get_issue({"issue_number": number}, 60.0)
    assert stub.requests == []


@pytest.mark.parametrize(
    "repository",
    ["", "name", "a/b/c", "a/..", "../b", "a/b?x=1", "a/b\n", "https://x/y"],
)
def test_malformed_repository_is_refused(repository) -> None:
    with pytest.raises(ValueError):
        GitHubIssues(SecretStr(TOKEN), repository)


def test_coordinated_run_over_mocked_github(triage, store) -> None:
    stub = GitHubStub()
    state = triage(
        triage_config("issue_triage_coordinated"),
        FakeModel(coordinated_replies()),
        github_dispatcher(stub.connect()),
    )
    assert state.status == "succeeded"
    assert state.output["error_code"] == ERROR_CODE
    assert state.output["incident_code"] == INCIDENT_CODE
    assert [c.mode for c in state.tool_calls] == ["live", "live"]
    assert state.tool_scope.resource == REPOSITORY
    assert {r.method for r in stub.requests} == {"GET"}
    log = "".join(e.model_dump_json() for e in store.events(state.run_id))
    assert TOKEN not in log + state.model_dump_json()


def test_bad_token_ends_the_run_without_leaking(triage, store) -> None:
    stub = GitHubStub(httpx2.Response(401, text=TOKEN))
    state = triage(
        triage_config(),
        FakeModel(
            {
                "investigator": [
                    {
                        "action": "call_tool",
                        "tool_id": "github.get_issue",
                        "arguments": NUMBER,
                    }
                ]
            }
        ),
        github_dispatcher(stub.connect()),
    )
    assert state.failure.code == "tool_error"
    log = "".join(e.model_dump_json() for e in store.events(state.run_id))
    assert TOKEN not in log + state.model_dump_json()
