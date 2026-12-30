"""One person's whole way through the API: from a document to a finished run with
two approved writes. Also what a stranger tries with everything they left behind.
"""

import time
from uuid import uuid4

from demo.replies import DEMO
from demo.replies import DOCUMENT as FILE

ANSWERS = {each["question"]: each["answer"] for each in DEMO["answers"]}


class Person:
    def __init__(self, client, headers) -> None:
        self._client, self._headers = client, headers

    def ask(self, method, path, body=None, **headers):
        """``body``: bytes are a file, anything else is sent as JSON."""
        given = {} if body is None else {"json": body}
        if isinstance(body, bytes):
            given, headers = {"content": body}, {"x-file-name": FILE.name}
        return self._client.request(
            method, path, headers=self._headers | headers, **given
        )

    def do(self, method, path, body=None):
        reply = self.ask(method, path, body)
        assert reply.is_success, (method, path, reply.status_code, reply.text)
        return reply.json()

    def wait(self, path, done, seconds=100):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            seen = self.do("GET", path)
            if done(seen):
                return seen
            time.sleep(0.5)
        raise AssertionError(f"{path} stays {seen.get('status')}")


def ended(seen) -> bool:
    return seen["status"] not in ("queued", "running")


def new_project(person, name="Engineering triage"):
    about = {"name": name, "objective": DEMO["project"]["objective"]}
    return person.do("POST", "/projects", about)


def add_sample(person, project_id):
    return person.do(
        "POST",
        f"/projects/{project_id}/documents",
        FILE.read_bytes(),
    )


def whole_way(person, issue=31, decision="approve"):
    """Returns every ID and hash, by the name of its path parameter."""
    project = new_project(person)["id"]
    document = add_sample(person, project)["document"]["id"]
    first = person.do(
        "POST",
        f"/projects/{project}/briefs",
        {"sources_revision": 1, "last_task_id": None},
    )["task_id"]
    task = person.wait(f"/design-tasks/{first}", ended)
    assert task["status"] == "succeeded", task
    brief = person.do("GET", f"/briefs/{task['brief_id']}")
    decisions = [
        {"question_id": each["id"], "text": ANSWERS[each["question"]]}
        for each in brief["brief"]["questions"]
    ]
    brief = person.do(
        "POST",
        f"/briefs/{brief['id']}/decisions",
        {"expected_sha256": brief["sha256"], "decisions": decisions},
    )
    person.do(
        "POST",
        f"/briefs/{brief['id']}/confirm",
        {"expected_sha256": brief["sha256"]},
    )
    task_id = person.do(
        "POST",
        f"/briefs/{brief['id']}/designs",
        {
            "expected_sha256": brief["sha256"],
            "last_task_id": first,
            "acknowledged_question_ids": [],
        },
    )["task_id"]
    task = person.wait(f"/design-tasks/{task_id}", ended)
    assert task["status"] == "succeeded", task
    version = person.do("GET", f"/workflow-versions/{task['version_id']}")
    needs = [*version["write_requests"], *version["needs_acceptance"]]
    accepted = {
        "expected_draft_sha256": version["draft_sha256"],
        "accepted_need_ids": [need["need_id"] for need in needs],
    }
    person.do("POST", f"/workflow-versions/{version['id']}/approve", accepted)
    run = person.do(
        "POST",
        f"/workflow-versions/{version['id']}/runs",
        {"request_id": str(uuid4()), "input": {"issue_number": issue}},
    )["run_id"]
    for _ in range(2):
        waiting = person.wait(
            f"/runs/{run}", lambda r: ended(r) or r["status"] == "failed"
        )
        assert waiting["status"] == "awaiting_approval", waiting
        (action,) = [
            each
            for each in person.do("GET", f"/runs/{run}/approvals")["approvals"]
            if each["status"] == "pending"
        ]
        person.do(
            "POST",
            f"/approvals/{action['action_id']}/decision",
            {
                "decision": decision,
                "expected_action_sha256": action["action_sha256"],
            },
        )
    done = person.wait(
        f"/runs/{run}",
        lambda r: r["status"] in ("succeeded", "failed", "interrupted"),
    )
    assert done["status"] == "succeeded", done
    return {
        "project_id": project,
        "document_id": document,
        "task_id": task_id,
        "brief_id": brief["id"],
        "version_id": version["id"],
        "run_id": run,
        "action_id": action["action_id"],
        "_brief_sha256": brief["sha256"],
        "_draft_sha256": version["draft_sha256"],
        "_action_sha256": action["action_sha256"],
        "_accepted": accepted,
        "_proposal": version["proposal"],
    }


def bodies(made):
    """A correct request for every route that changes something, so that nothing
    but its owner can be the reason for a refusal.
    """
    brief = made["_brief_sha256"]
    edit = {
        "expected_draft_sha256": made["_draft_sha256"],
        "brief_id": made["brief_id"],
        "expected_brief_sha256": brief,
        "last_task_id": made["task_id"],
        "acknowledged_question_ids": [],
        "proposal": made["_proposal"],
    }
    return {
        ("POST", "/projects/{project_id}/documents"): FILE.read_bytes(),
        ("POST", "/projects/{project_id}/documents/text"): {
            "text": DEMO["document"]["text"]
        },
        ("PUT", "/projects/{project_id}/sources"): {
            "document_ids": [made["document_id"]],
            "expected_revision": 1,
        },
        ("POST", "/projects/{project_id}/briefs"): {
            "sources_revision": 1,
            "last_task_id": made["task_id"],
            "discard_decisions": True,
        },
        ("POST", "/briefs/{brief_id}/decisions"): {
            "expected_sha256": brief,
            "decisions": [{"text": "I decide now."}],
        },
        ("POST", "/briefs/{brief_id}/confirm"): {"expected_sha256": brief},
        ("POST", "/briefs/{brief_id}/designs"): {
            "expected_sha256": brief,
            "last_task_id": made["task_id"],
            "acknowledged_question_ids": [],
        },
        ("POST", "/workflow-versions/{version_id}/edits/check"): edit,
        ("POST", "/workflow-versions/{version_id}/edits"): edit,
        ("POST", "/workflow-versions/{version_id}/approve"): made["_accepted"],
        ("POST", "/workflow-versions/{version_id}/runs"): {
            "request_id": str(uuid4()),
            "input": {"issue_number": 31},
        },
        ("POST", "/approvals/{action_id}/decision"): {
            "decision": "approve",
            "expected_action_sha256": made["_action_sha256"],
        },
    }


# Routes that name nothing of anybody.
OPEN = {
    ("GET", "/projects"),
    ("POST", "/projects"),
    ("GET", "/server"),
    ("GET", "/spending"),
    ("GET", "/health"),
    ("GET", "/demo"),
    ("POST", "/guest-sessions"),
}


def try_everything(app, stranger, made) -> int:
    """Every route with somebody else's IDs answers exactly as it does for IDs
    that do not exist. Returns how many routes were tried.
    """
    wanted, tried = bodies(made), 0
    ids = {k: v for k, v in made.items() if not k.startswith("_")}
    nothing = {name: str(uuid4()) for name in ids}
    for route in app.routes:
        for method in route.methods - {"HEAD"}:
            key = (method, route.path)
            if key in OPEN:
                continue
            body = wanted.get(key)
            assert body or method == "GET", f"no request for {key}"
            answers = [
                stranger.ask(method, route.path.format(**names), body)
                for names in (ids, nothing)
            ]
            # The demo refuses every paste before it looks at whose project it is.
            pasted = key[1].endswith("/text") and answers[0].status_code == 409
            assert pasted or answers[0].status_code == 404, (key, answers[0].text)
            assert answers[0].json() == answers[1].json(), key
            tried += 1
    return tried
