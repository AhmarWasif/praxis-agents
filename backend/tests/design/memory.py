"""Design tasks and briefs in memory, and a walk through the API.

It applies the same rules as ``PostgresDesignStore``, but has none of the
database's guarantees: those are tested in ``tests/db/test_designs.py``.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import quote
from uuid import UUID, uuid4

from pydantic import ValidationError

from praxis.db.design_queue import DesignClaim
from praxis.db.designs import BriefContext, UnknownBrief, UnknownTask
from praxis.db.projects import StaleSources
from praxis.db.store import Claim
from praxis.db.versions import UnknownVersion, VersionRun, VersionSummary
from praxis.design.brief import confirm
from praxis.design.compile import constraints_sha256 as constraints_of
from praxis.design.edits import build_edit, open_findings, previous_review
from praxis.design.tasks import (
    ACTIVE,
    DesignContext,
    DesignTask,
    DesignTaskActive,
    StoredBrief,
    TaskEvent,
    check_current,
    check_new_extraction,
    next_revision,
)
from praxis.design.versions import (
    EditContext,
    RequestIdReused,
    StoredVersion,
    VersionContext,
    check_approval,
    check_new_design,
    check_new_edit,
    check_runnable,
    input_sha256,
)
from praxis.runtime.engine import queue_run
from praxis.runtime.store import ClaimLost

# Text that is easy to hash differently in two places.
AWKWARD = (
    "Café, naïve, Straße",
    "Cafe\u0301 is not the same bytes as Café",
    "漢字 and العربية",
    "outside the basic plane: \U0001f600 \U0001d11e",
    "quotes \" ' and \\ and \\n and \\u0041 and /",
    "tab\tline\nreturn\rend",
    "null \x00 bell \x07 delete \x7f",
    "separators \u2028 \u2029 no-break\u00a0space \ufeff mark",
    '{"b": 1, "a": [null, true]}',
    "<script>&amp;</script>",
)


class CallRecord:
    """Keeps call events, once each, as the database does."""

    def __init__(self):
        self.events = []

    def add(self, type_, call=None, details=None):
        assert call is None or (call, type_) not in [
            (e.call, e.type) for e in self.events
        ]
        number = len(self.events) + 1
        self.events.append(
            TaskEvent(number, type_, call, details or {}, datetime.now(UTC))
        )

    def call_started(self, call, details):
        self.add("call_started", call, details)

    def call_ended(self, call, details):
        self.add("call_ended", call, details)


class MemoryDesigns:
    def __init__(self, projects):
        self.projects = projects
        self.tasks, self.records, self.tokens = {}, {}, {}
        self.stored, self.by_task, self.used = {}, {}, {}
        self.kept = {}  # workflow versions

    # --- For the API

    def request_extraction(
        self, project_id, *, sources_revision, last_task_id,
        discard_decisions, pin, budget,
    ):  # fmt: skip
        self.projects.project(project_id)
        last, briefs = self.last_task(project_id), self.briefs(project_id)
        check_new_extraction(
            last,
            briefs[-1] if briefs else None,
            expected_last_task=last_task_id,
            discard_decisions=discard_decisions,
        )
        sources = self.projects.sources(project_id)
        revision = sources.revision if sources else 0
        if revision != sources_revision:
            raise StaleSources(revision)
        task = DesignTask(
            *(uuid4(), project_id, sources.id, (last.number if last else 0) + 1),
            *("extract_brief", pin, budget, "queued", None),
            *(datetime.now(UTC), None),
        )
        self.tasks[task.id] = task
        self.used[task.id] = sources.documents
        self.records[task.id] = CallRecord()
        self.records[task.id].add("queued")
        return task

    def task(self, task_id):
        if task_id not in self.tasks:
            raise UnknownTask(task_id)
        return self.tasks[task_id], self.by_task.get(task_id)

    def last_task(self, project_id):
        self.projects.project(project_id)
        mine = [t for t in self.tasks.values() if t.project_id == project_id]
        return mine[-1] if mine else None

    def events(self, task_id):
        return tuple(self.records[task_id].events)

    def briefs(self, project_id):
        return tuple(
            b for b in self.stored.values() if b.project_id == project_id
        )

    def brief(self, brief_id):
        if brief_id not in self.stored:
            raise UnknownBrief(brief_id)
        stored = self.stored[brief_id]
        return BriefContext(
            stored,
            self.briefs(stored.project_id)[-1],
            self.used[stored.source_set_id],
            self.projects.sources(stored.project_id).documents,
        )

    def decide(self, brief_id, expected_sha256, decisions):
        stored, sources = self._current(brief_id, expected_sha256)
        changed = next_revision(stored.brief, decisions, sources)
        return self._insert(changed, stored.project_id, stored.source_set_id)

    def confirm(self, brief_id, expected_sha256):
        stored, sources = self._current(brief_id, expected_sha256)
        at = stored.confirmed_at or datetime.now(UTC)
        confirm(stored.brief, expected_sha256, sources=sources, at=at)
        self.stored[brief_id] = StoredBrief(
            **{**vars(stored), "confirmed_at": at}
        )

    def _current(self, brief_id, expected_sha256):
        context = self.brief(brief_id)
        last = self.last_task(context.stored.project_id)
        if last.status in ACTIVE:
            raise DesignTaskActive(task_id=str(last.id))
        check_current(
            context.stored,
            context.latest,
            expected_sha256,
            context.current_sources,
        )
        return context.stored, context.current_sources

    def _insert(self, brief, project_id, source_set_id):
        key, number = uuid4(), len(self.briefs(project_id)) + 1
        now = datetime.now(UTC)
        self.stored[key] = StoredBrief(
            key, project_id, source_set_id, number, brief, now, None
        )
        return key

    # --- For the worker

    def claim(self, conn, worker, pin, constraints_sha256=None):
        for task in self.tasks.values():
            wanted = task.context and task.context.constraints_sha256
            if (
                task.status == "queued"
                and task.model_pin == pin
                and wanted in (None, constraints_sha256)
            ):
                self._change(task, status="running")
                self.records[task.id].add("started")
                self.tokens[task.id] = uuid4()
                return DesignClaim(
                    task.id, task.project_id, self.tokens[task.id]
                )
        return None

    def claimed(self, conn, claim):
        """Stands in for ``ClaimedTask``."""
        task = self.tasks[claim.task_id]
        record = self.records[task.id]
        # The task's own documents, found again by its source set.
        self.used[task.source_set_id] = self.used[task.id]

        def owned(action):
            def checked(*arguments):
                if self.tokens.get(task.id) != claim.token:
                    raise ClaimLost("x")
                return action(*arguments)

            return checked

        def end(status, code=None):
            record.add(status, details={"code": code} if code else {})
            self._change(
                task,
                status=status,
                failure_code=code,
                ended_at=datetime.now(UTC),
            )
            del self.tokens[task.id]

        def succeed(brief, attempts):
            self.by_task[task.id] = self._insert(
                brief, task.project_id, task.source_set_id
            )
            end("succeeded")

        def succeed_with_version(design):
            self.by_task[task.id] = self.add_version(task, design)
            end("succeeded")

        def confirmed_brief(details, sources):
            brief = self.stored[details.context.brief_id]
            return confirm(
                brief.brief,
                details.context.brief_sha256,
                sources=sources,
                at=brief.confirmed_at,
            )

        def owner_edit(details, confirmed):
            context = details.context
            base, raised_in = self.load_base(context.base_version_id)
            draft, edit = build_edit(
                *(context.edit, base, raised_in, confirmed),
                catalog=context.catalog,
                caps=context.caps,
            )
            return draft, edit, previous_review(edit, raised_in)

        project = self.projects.project(task.project_id)
        return SimpleNamespace(
            owner_edit=owner_edit,
            confirmed_brief=confirmed_brief,
            succeed_with_version=owned(succeed_with_version),
            load=lambda: (task, project.objective, self.used[task.id]),
            call_started=owned(record.call_started),
            call_ended=owned(record.call_ended),
            succeed=owned(succeed),
            fail=owned(lambda code, attempts=(): end("failed", code)),
        )

    def _change(self, task, **changes):
        self.tasks[task.id] = DesignTask(**{**vars(task), **changes})


    # --- Versions

    def add_version(self, task, design):
        number = 1 + sum(
            v.project_id == task.project_id for v in self.kept.values()
        )
        version = StoredVersion(
            *(uuid4(), task.project_id, number, task.id),
            *(design.result.draft, design, datetime.now(UTC), None, None),
        )
        self.kept[version.id] = version
        return version.id

    def earlier(self, version_id):
        version = self.kept[version_id]
        brief_id = self.tasks[version.task_id].context.brief_id
        return version.earlier(self.stored[brief_id].brief)

    def load_base(self, version_id):
        base = self.earlier(version_id)
        names = {item.version_id for item in open_findings(base)}
        return base, {name: self.earlier(name) for name in names}


class MemoryVersions:
    """The rules of ``PostgresVersionStore``, without its guarantees."""

    def __init__(self, designs, run_store):
        self.designs, self.run_store = designs, run_store
        self.links = {}  # (project, request) -> (run, version, input hash)
        self.waiting = []

    def request_design(
        self, brief_id, *, expected_sha256, last_task_id,
        acknowledged_question_ids, pin, budget, catalog, caps,
    ):  # fmt: skip
        context = self.designs.brief(brief_id)
        brief = context.stored
        last = self.designs.last_task(brief.project_id)
        questions = check_new_design(
            last,
            brief,
            context.latest,
            context.current_sources,
            expected_sha256=expected_sha256,
            expected_last_task=last_task_id,
            acknowledged=acknowledged_question_ids,
        )
        return self._queue(
            *("design_workflow", context, pin, budget, catalog, caps, questions)
        )

    def _edit_context(self, version_id, request):
        context = self.version(version_id)
        brief = self.designs.brief(request.brief_id)
        if brief.stored.project_id != context.version.project_id:
            raise UnknownBrief(request.brief_id)
        return brief, EditContext(
            base=context.version,
            base_brief=context.brief,
            latest_version_id=context.latest_version_id,
            raised_in=self.designs.load_base(version_id)[1],
            last_task=self.designs.last_task(context.version.project_id),
            brief=brief.stored,
            latest_brief=brief.latest,
            sources=brief.current_sources,
        )

    def check_edit(self, version_id, request, **rules):
        _, context = self._edit_context(version_id, request)
        return check_new_edit(context, request, **rules)

    def request_edit(self, version_id, request, *, pin, budget, **rules):
        brief, context = self._edit_context(version_id, request)
        checked = check_new_edit(context, request, **rules)
        return self._queue(
            *("review_edit", brief, pin, budget),
            *(rules["catalog"], rules["caps"], checked.open_question_ids),
            *(version_id, request.edit),
        )

    def _queue(
        self, kind, context, pin, budget, catalog, caps, questions, *edit
    ):  # fmt: skip
        brief = context.stored
        last = self.designs.last_task(brief.project_id)
        task = DesignTask(
            *(uuid4(), brief.project_id, brief.source_set_id, last.number + 1),
            *(kind, pin, budget, "queued", None),
            *(datetime.now(UTC), None),
            DesignContext(
                *(brief.id, brief.brief.sha256, tuple(catalog), caps),
                *(constraints_of(catalog, caps), questions, *edit),
            ),
        )
        self.designs.tasks[task.id] = task
        self.designs.used[task.id] = context.own_sources
        self.designs.records[task.id] = CallRecord()
        self.designs.records[task.id].add("queued")
        return task

    def versions(self, project_id):
        self.designs.projects.project(project_id)
        return tuple(
            VersionSummary(
                *(v.id, v.number, v.task_id, v.draft.sha256),
                *(v.created_at, v.approved_at),
                self.designs.tasks[v.task_id].context.base_version_id,
            )
            for v in self.designs.kept.values()
            if v.project_id == project_id
        )

    def version(self, version_id):
        if version_id not in self.designs.kept:
            raise UnknownVersion(version_id)
        version = self.designs.kept[version_id]
        task = self.designs.tasks[version.task_id]
        brief = self.designs.brief(task.context.brief_id)
        mine = self.versions(version.project_id)
        approved = [v.id for v in mine if v.approved_at]
        earlier = ()
        if base_id := task.context.base_version_id:
            earlier = self.designs.load_base(base_id)
        return VersionContext(
            *(version, task, brief.stored, brief.latest),
            *(brief.own_sources, brief.current_sources),
            *(mine[-1].id, approved[-1] if approved else None),
            *earlier,
        )

    def approve(
        self, version_id, *, expected_draft_sha256, accepted_need_ids, **rules
    ):
        context = self.version(version_id)
        last = self.designs.last_task(context.version.project_id)
        if last.status in ACTIVE:
            raise DesignTaskActive(task_id=str(last.id))
        check_approval(
            context, expected_draft_sha256, accepted_need_ids, **rules
        )
        self.designs.kept[version_id] = StoredVersion(
            **{
                **vars(context.version),
                "approved_at": context.version.approved_at
                or datetime.now(UTC),
                "accepted_need_ids": tuple(sorted(accepted_need_ids)),
            }
        )

    def start_run(
        self, version_id, *, request_id, task_input, pin, scope, **rules
    ):
        context = self.version(version_id)
        config = context.version.draft.config
        key = (context.version.project_id, request_id)
        if key in self.links:
            run_id, version, known = self.links[key]
            if (version, known) != (version_id, _hash(config, task_input)):
                raise RequestIdReused(run_id=str(run_id))
            return self._run(run_id, request_id), False
        check_runnable(context, **rules)
        state = queue_run(
            self.run_store,
            config.model_dump(mode="json"),
            task_input,
            **rules,
            model_pin=pin,
            tool_scope=scope,
        )
        run_id = UUID(state.run_id)
        self.links[key] = run_id, version_id, _hash(config, task_input)
        self.waiting.append(state.run_id)
        return self._run(run_id, request_id), True

    def runs(self, version_id):
        self.version(version_id)
        return tuple(
            self._run(run_id, request)
            for (_, request), (run_id, version, _) in self.links.items()
            if version == version_id
        )

    def _run(self, run_id, request_id):
        status = self.run_store.load(str(run_id)).status
        return VersionRun(run_id, request_id, status, datetime.now(UTC))

    # --- For the worker

    def claim_next(self, conn, worker, scope, pin):
        return Claim(self.waiting.pop(0), uuid4()) if self.waiting else None

    def pinned_tools(self, conn, run_id):
        for known, version_id, _ in self.links.values():
            if str(known) == run_id:
                task_id = self.designs.kept[version_id].task_id
                return self.designs.tasks[task_id].context.tools
        return None


def _hash(config, task_input):
    try:
        return input_sha256(config, task_input)
    except ValidationError:
        return None


def project_with(api, process):
    """Create a project holding the process's document. Returns its path."""
    body = {"name": "Demo", "objective": process.objective}
    path = f"/projects/{api.post('/projects', json=body).json()['id']}"
    added = api.post(
        f"{path}/documents",
        content=process.document.encode(),
        headers={"X-File-Name": quote(process.file_name)},
    )
    assert added.status_code == 201, added.text
    return path


def ask(api, path, last=None, sources=1, **options):
    body = {"sources_revision": sources, "last_task_id": last, **options}
    return api.post(f"{path}/briefs", json=body)


def walk(api, process, run_worker):
    """From a document to a confirmed brief. Returns (project path, brief)."""
    path = project_with(api, process)
    reply = ask(api, path)
    assert reply.status_code == 202, reply.text
    task = f"/design-tasks/{reply.json()['task_id']}"
    assert api.get(task).json()["status"] == "queued"
    run_worker()
    done = api.get(task).json()
    assert (done["status"], done["failure_code"]) == ("succeeded", None)
    seen = [e["type"] for e in api.get(f"{task}/events").json()["events"]]
    assert seen == [
        *("queued", "started", "call_started", "call_ended", "succeeded"),
    ]
    brief = api.get(f"/briefs/{done['brief_id']}").json()
    assert (brief["revision"], brief["state"]) == (1, "current")
    if process.decisions:
        answers = any(d.question_id for d in process.decisions)
        assert bool(brief["blockers"]) == answers
        if answers:
            early = {"expected_sha256": brief["sha256"]}
            refused = api.post(f"/briefs/{brief['id']}/confirm", json=early)
            assert refused.status_code == 422
        decided = api.post(
            f"/briefs/{brief['id']}/decisions",
            json={
                "expected_sha256": brief["sha256"],
                "decisions": [
                    d.model_dump(mode="json") for d in process.decisions
                ],
            },
        )
        assert decided.status_code == 201, decided.text
        brief = decided.json()
        assert brief["revision"] == 2
    assert (brief["blockers"], brief["confirmation_valid"]) == ([], False)
    confirmed = api.post(
        f"/briefs/{brief['id']}/confirm",
        json={"expected_sha256": brief["sha256"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["confirmation_valid"] is True
    return path, confirmed.json()


# --- From a confirmed brief to a finished run ------------------------------------


def last_task(api, path):
    return api.get(f"{path}/briefs").json()["last_task"]["id"]


def ask_design(api, path, brief, **changes):
    """Ask for a design, leaving every open question open."""
    answered = {d["question_id"] for d in brief["brief"]["decisions"]}
    left = [q["id"] for q in brief["brief"]["questions"]]
    body = {
        "expected_sha256": brief["sha256"],
        "last_task_id": last_task(api, path),
        "acknowledged_question_ids": [q for q in left if q not in answered],
        **changes,
    }
    return api.post(f"/briefs/{brief['id']}/designs", json=body)


def design(api, path, brief, run_worker, *replies):
    """Returns the finished task, with the version it gave, if any."""
    reply = ask_design(api, path, brief)
    assert reply.status_code == 202, reply.text
    run_worker(*replies)
    task = api.get(f"/design-tasks/{reply.json()['task_id']}").json()
    version = task["version_id"]
    return task, version and api.get(f"/workflow-versions/{version}").json()


def approve(api, version, **changes):
    body = {
        "expected_draft_sha256": version["draft_sha256"],
        "accepted_need_ids": [
            item["need_id"]
            for item in (*version["needs_acceptance"], *version["write_requests"])
        ],
        **changes,
    }
    return api.post(f"/workflow-versions/{version['id']}/approve", json=body)


def start(api, version, task_input, request_id=None):
    body = {"request_id": str(request_id or uuid4()), "input": task_input}
    return api.post(f"/workflow-versions/{version['id']}/runs", json=body)


# --- An owner's changes ----------------------------------------------------------


def decide_more(api, brief, *decisions, confirm=True):
    """Add decisions and confirm the new revision. Returns it."""
    reply = api.post(
        f"/briefs/{brief['id']}/decisions",
        json={"expected_sha256": brief["sha256"], "decisions": decisions},
    )
    assert reply.status_code == 201, reply.text
    newer = reply.json()
    if confirm:
        done = api.post(
            f"/briefs/{newer['id']}/confirm",
            json={"expected_sha256": newer["sha256"]},
        )
        assert done.status_code == 200, done.text
        newer = done.json()
    return newer


def edit_body(api, path, version, brief, proposal=None, **changes):
    answered = {d["question_id"] for d in brief["brief"]["decisions"]}
    asked = [q["id"] for q in brief["brief"]["questions"]]
    return {
        "expected_draft_sha256": version["draft_sha256"],
        "brief_id": brief["id"],
        "expected_brief_sha256": brief["sha256"],
        "last_task_id": last_task(api, path),
        "acknowledged_question_ids": [q for q in asked if q not in answered],
        "proposal": proposal or version["proposal"],
        **changes,
    }


def edit(api, path, version, brief, run_worker, *replies, **changes):
    """Send an edit and let a worker review it. Returns task and version."""
    reply = api.post(
        f"/workflow-versions/{version['id']}/edits",
        json=edit_body(api, path, version, brief, **changes),
    )
    assert reply.status_code == 202, reply.text
    designer = run_worker(*replies)
    task = api.get(f"/design-tasks/{reply.json()['task_id']}").json()
    made = task["version_id"]
    return designer, task, (
        made and api.get(f"/workflow-versions/{made}").json()
    )
