"""A made-up GitHub with one issue, which remembers what was written to it. Kept
in a file, so that several processes can share it. Opens no connection.
"""

import json
from pathlib import Path

import httpx2
from pydantic import SecretStr

from praxis.tools.github_writes import WritableIssue
from tests.tools.github_stub import API, REPOSITORY, TOKEN, issue_json
from tests.tools.scripts import DATES

NUMBER = 12


class FakeGitHub:
    def __init__(self, path: Path, **facts) -> None:
        self._path = path
        if not path.exists():
            self._save(
                {
                    "labels": ["bug"],
                    "known_labels": ["bug", "praxis-test"],
                    "comments": [],
                    "requests": [],
                    # What happens to a POST: a status, or the name of an error.
                    # "+" in front: it is carried out all the same.
                    "post": None,
                    "private": True,
                    **facts,
                }
            )

    @property
    def data(self):
        return json.loads(self._path.read_text())

    def _save(self, data):
        self._path.write_text(json.dumps(data))

    def change(self, **facts):
        self._save(self.data | facts)

    @property
    def posts(self):
        return [r for r in self.data["requests"] if r[0] != "GET"]

    def add_comment(self, data, body):
        number = len(data["comments"]) + 1
        data["comments"].append(
            {
                "id": number,
                "body": body,
                "user": {"login": "owner"},
                "issue_url": f"{API}/issues/{NUMBER}",
                "html_url": (
                    f"https://github.com/{REPOSITORY}/issues/{NUMBER}#c{number}"
                ),
                "created_at": DATES["created_at"],
            }
        )

    def __call__(self, request):
        data = self.data
        path = str(request.url).split("?")[0].removeprefix(API)
        assert request.url.host == "api.github.com"
        body = json.loads(request.content) if request.content else None
        data["requests"].append([request.method, path, body])
        try:
            if request.method == "GET":
                return self._read(data, path, request.url.params)
            assert request.method == "POST", request.method
            return self._write(data, path, body)
        finally:
            self._save(data)

    def _read(self, data, path, params):
        issue = f"/issues/{NUMBER}"
        if path == "":
            return httpx2.Response(
                200,
                json={
                    "full_name": REPOSITORY,
                    "private": data["private"],
                    "archived": False,
                },
            )
        if path == issue:
            labels = [{"name": name} for name in data["labels"]]
            return httpx2.Response(200, json=issue_json(labels=labels))
        if path == f"{issue}/comments":
            size, page = int(params["per_page"]), int(params["page"])
            shown = data["comments"][(page - 1) * size : page * size]
            more = len(data["comments"]) > page * size
            link = {"link": f'<{API}/x>; rel="next"'} if more else {}
            return httpx2.Response(200, json=shown, headers=link)
        if path.startswith("/labels/"):
            name = path.removeprefix("/labels/")
            if name in data["known_labels"]:
                return httpx2.Response(200, json={"name": name})
        return httpx2.Response(404)

    def _write(self, data, path, body):
        plan = str(data["post"] or "")
        done = {"comments": 201, "labels": 200}[path.split("/")[-1]]
        if not plan or plan.startswith("+"):
            if done == 201:
                self.add_comment(data, body["body"])
            else:
                data["labels"] = [
                    *data["labels"],
                    *(n for n in body["labels"] if n not in data["labels"]),
                ]
        plan = plan.removeprefix("+")
        if plan.isdigit():
            return httpx2.Response(int(plan), text="external text")
        if plan:
            raise getattr(httpx2, plan)("made up")
        return httpx2.Response(done, json={})

    def connect(self, *, issue_number=NUMBER, repository=REPOSITORY):
        return WritableIssue(
            SecretStr(TOKEN),
            repository,
            issue_number=issue_number,
            transport=httpx2.MockTransport(self),
        )
