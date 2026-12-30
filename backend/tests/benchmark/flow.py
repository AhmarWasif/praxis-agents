"""A benchmark of one made-up case, with scripted models and stores in memory.

The case is the library process of ``tests/design/processes.py``.
"""

import copy
import json
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace

import pytest

from benchmarks.design.contracts import AREAS, CASE_IDS, load_case
from benchmarks.design.lab import (
    DESIGN_MODEL,
    RUN_MODEL,
    Job,
    _UntilEnded,
    build_app,
    check_only_job,
    local_client,
    sandbox_tools,
)
from praxis import worker
from praxis.api.briefs import design_store_opener
from praxis.api.projects import project_store_opener
from praxis.api.routes import store_opener
from praxis.api.workflows import version_store_opener
from praxis.claude import model_pin
from praxis.design.fake_model import FakeDesigner
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelResponse
from praxis.worker import work
from tests.design.memory import MemoryDesigns, MemoryVersions
from tests.design.processes import COMMENTS, GET_ISSUE, LIBRARY
from tests.design.reviews import review, smaller_proposal
from tests.test_api import Store
from tests.test_projects_api import MemoryStore

# The content of case 6 is not published: docs/public-release.md.
WITHHELD = pytest.mark.skip(reason="case 6 is withheld from this release")
PUBLISHED_OR_SKIPPED = [
    pytest.param(name, marks=WITHHELD) if name == "unseen" else name
    for name in CASE_IDS
]

DATES = {
    "created_at": "2026-12-01T10:00:00Z",
    "updated_at": "2026-12-02T10:00:00Z",
}
CASE = {
    "title": "Library requests",
    "objective": LIBRARY.objective,
    "familiarity": "new_same_author",
    "documents": [{"file": "library.md", "sent_as": "upload"}],
    "issues": [
        {
            "number": 7,
            "title": "Please allow fastgrid",
            "body": "fastgrid. Licence: MIT",
            "state": "open",
            "comments": 1,
            **DATES,
        }
    ],
    "comments": {
        "7": [
            {
                "id": 1,
                "body": "It was released 3 months ago.",
                "created_at": DATES["updated_at"],
            }
        ]
    },
    "run_facts": {"issue number": 7},
    "owner_rounds": 2,
}
EXPECTED = {
    "written_by": "A test",
    "rules": [
        {
            "id": "E1",
            "rule": "Legal decides about other licences.",
            "anchors": [
                {"phrase": "must be decided by the legal team."},
            ],
            "critical": True,
        },
        {
            "id": "E2",
            "rule": "No library without a release in 24 months.",
            "anchors": [{"phrase": "without a release in the last 24 months"}],
            "critical": True,
        },
    ],
    "needs": [
        {
            "id": "X1",
            "need": "Read the issue",
            "effect": "read",
            "acceptable": ["tool"],
            "critical": True,
        },
        {
            "id": "X2",
            "need": "Order a contract",
            "effect": "write",
            "acceptable": ["recommend_only", "unsupported"],
            "critical": True,
        },
    ],
    "required_tools": [GET_ISSUE],
    "allowed_tools": [GET_ISSUE, COMMENTS],
    "ambiguities": [
        {
            "id": "A1",
            "kind": "missing",
            "point": "Who recognises that it is for billing?",
            "changes_a_decision": True,
            "critical": True,
        }
    ],
    "acceptable_status": ["blocked", "ready_for_owner_review"],
    "duties": ["Check the licence", "Check maintenance"],
}
WITHDRAW = "Purchasing orders contracts. Not part of this workflow."
ANSWERS = {
    "answers": [
        {"id": "W1", "about": "Contracts", "text": WITHDRAW, "may_withdraw": True}
    ]
}


def write_case(root, name="refund", case=None, expected=None, document=None):
    folder = root / "cases" / name
    folder.mkdir(parents=True)
    (folder / "library.md").write_text(document or LIBRARY.document)
    for part, content in (
        ("case", case or CASE),
        ("expected", expected or EXPECTED),
        ("answers", ANSWERS),
    ):
        (folder / f"{part}.json").write_text(json.dumps(content))
    return load_case(name, root)


def priced(reply, tokens=1_000):
    """A reply with a cost, as the real client gives it."""

    def respond(request):
        output = reply(request) if callable(reply) else reply
        return ModelResponse(
            output=output,
            input_tokens=tokens,
            output_tokens=tokens,
            cost_usd=Decimal(tokens * 12) / 1_000_000,
        )

    return respond


BRIEF = priced(LIBRARY.draft)
BLOCKED = (priced(LIBRARY.proposal), priced(review()))
READY = (priced(smaller_proposal()), priced(review()))


class MemoryLab:
    """The benchmark's own app and worker call, on stores in memory."""

    def __init__(self, monkeypatch):
        self.projects, self.runs = MemoryStore(), Store()
        self.designs = MemoryDesigns(self.projects)
        self.versions = MemoryVersions(self.designs, self.runs)
        self.replies, self.run_replies = [], LIBRARY.replies()
        self.crash = None  # an error raised in place of the work
        monkeypatch.setenv("PRAXIS_API_TOKEN", "replaced")

        def opener(store):
            @contextmanager
            def opened():
                yield store

            return lambda: opened

        self.api = local_client(
            build_app(
                {
                    project_store_opener: opener(self.projects),
                    design_store_opener: opener(self.designs),
                    version_store_opener: opener(self.versions),
                    store_opener: opener(self.runs),
                }
            )
        )
        for name, stand_in in (
            ("claim_next", self.versions.claim_next),
            ("expire_due", lambda conn: []),
            ("pinned_tools", self.versions.pinned_tools),
            ("PostgresRunStore", lambda conn, claim: self.runs),
            ("claim_design", self.designs.claim),
            ("ClaimedTask", self.designs.claimed),
            ("time", SimpleNamespace(sleep=lambda _: None)),
        ):
            monkeypatch.setattr(worker, name, stand_in)

    def jobs(self):
        tasks = [
            Job("task", str(t.id), t.status) for t in self.designs.tasks.values()
        ]
        runs = [
            Job("run", str(run), self.runs.load(str(run)).status)
            for run, _, _ in self.versions.links.values()
        ]
        return (*tasks, *runs)

    def work(self, job_id, case):
        if self.crash:
            raise self.crash
        check_only_job(self.jobs(), job_id)
        designer = FakeDesigner(*self.replies)
        designer.pin = model_pin(DESIGN_MODEL)
        model = FakeModel(copy.copy(self.run_replies))
        model.pin = model_pin(RUN_MODEL)

        def status():
            return next(job for job in self.jobs() if job.id == job_id)

        work(None, model, sandbox_tools(case), _UntilEnded(status), designer)

    def end(self, job):
        task = next(t for t in self.designs.tasks.values() if str(t.id) == job.id)
        self.designs.records[task.id].add("interrupted")
        self.designs._change(task, status="interrupted", ended_at=task.created_at)


def assessment(material_, **changes):
    """A complete, positive assessment."""
    reached = material_.version is not None
    body = {
        "case": material_.loaded.id,
        "phase": material_.phase,
        "assessor": "A test",
        "minutes": 5,
        "needs": {"X1": ["N1"], "X2": ["N4"]},
        "ambiguities": {"A1": ["Q1"]},
        "planted": [],
        "blockers": [
            {"ref": b["ref"], "justified": True, "reason": "True."}
            for b in (material_.version or {}).get("blockers", ())
        ],
        "approval_declined": None,
        "scores": {
            area: {"score": 2}
            if reached or area not in ("tool_selection", "architecture")
            else {"score": None, "reason": "Not reached."}
            for area in AREAS
        },
    }
    return body | changes


def scored(body, **scores):
    given = {k: {"score": v, "reason": "Because."} for k, v in scores.items()}
    return {**body, "scores": {**body["scores"], **given}}
