"""An owner's edits on the real database, in a throwaway schema. Free.

The rules themselves are tested without a database in
``tests/test_edits_api.py``.
"""

import json
import os
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from praxis import worker
from praxis.db.connection import connect
from praxis.db.design_queue import ClaimedTask, claim_design, interrupt_design
from praxis.db.designs import PostgresDesignStore
from praxis.db.migrate import migrate, read_migrations
from praxis.db.projects import PostgresProjectStore
from praxis.db.store import PostgresRunStore
from praxis.db.versions import PostgresVersionStore, UnknownBrief
from praxis.design.brief import OwnerDecision, content_sha256
from praxis.design.calls import DesignBudget
from praxis.design.edits import FindingAnswer
from praxis.design.fake_model import FakeDesigner
from praxis.design.readiness import RefinementBudget
from praxis.design.refine import EDIT_BUDGET
from praxis.design.tasks import (
    DesignTaskActive,
    SourcesChanged,
    StaleBrief,
    StaleTask,
)
from praxis.design.versions import (
    BriefExtractedAgain,
    NotApproved,
    NotReady,
    StaleVersion,
    VersionSuperseded,
)
from praxis.intake.extract import extract_document, extract_pasted
from praxis.runtime.fake_model import FakeModel
from praxis.runtime.model import ModelError
from praxis.runtime.state import ModelPin
from praxis.runtime.store import ClaimLost
from praxis.tools.dispatcher import ToolDispatcher
from praxis.tools.issues import issue_catalog
from praxis.workflow.validation import PlatformCaps
from praxis.worker import StopRequest, work
from tests.compat.phase4 import BASELINE
from tests.db.crash_lab import (
    confirm_lab_brief,
    lab_edit,
    make_lab_version,
    queue_lab_design,
    queue_lab_edit,
)
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.db.test_projects import assert_waiting, in_thread
from tests.design.processes import LIBRARY
from tests.design.reviews import finding, review

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]

RULES = {"catalog": issue_catalog(), "caps": PlatformCaps()}
UNDEFINED = finding("decision_undefined", output_fields=["outcome"])
POLICY = OwnerDecision(text="The lead decides.", applies_when=[
    {"requirement_id": "R2", "applicability": "Every library, always."}
])  # fmt: skip
LOST = ModelError("x", kind="Lost", retryable=False)


@pytest.fixture
def pin():
    return ModelPin(provider="fake", model=f"edits-{uuid4()}")


@pytest.fixture
def store(conn):
    return PostgresVersionStore(conn)


@pytest.fixture
def brief(conn, pin):
    return confirm_lab_brief(conn, queue_lab_design(conn, pin))


def last_task(conn, brief):
    return PostgresDesignStore(conn).last_task(brief.project_id).id


@pytest.fixture
def version(conn, brief, pin):
    return make_lab_version(conn, brief, last_task(conn, brief), pin)


@pytest.fixture
def blocked(conn, brief, pin):
    last = last_task(conn, brief)
    return make_lab_version(conn, brief, last, pin, review(UNDEFINED))


def do_work(conn, pin, monkeypatch, *replies):
    """The real worker loop, for everything that waits for ``pin``."""
    model, designer = FakeModel(LIBRARY.replies()), FakeDesigner(*replies)
    model.pin = designer.pin = pin
    library, stop = LIBRARY.tools(), StopRequest()
    tools = ToolDispatcher(issue_catalog(), library._handlers, library.scope)

    def idle(_):
        stop.requested = True

    monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=idle))
    work(conn, model, tools, stop, designer)
    return designer


@pytest.fixture
def change(conn, pin, monkeypatch):
    """Send an edit, let the worker review it, and return the new version."""

    def _change(version, brief, *replies, **changes):
        request = lab_edit(conn, version, brief, **changes)
        task = queue_lab_edit(conn, version, request, pin)
        do_work(conn, pin, monkeypatch, *replies)
        made = PostgresDesignStore(conn).task(task.id)[1]
        return PostgresVersionStore(conn).version(made)

    return _change


def approve(store, version):
    store.approve(
        version.id,
        expected_draft_sha256=version.draft.sha256,
        accepted_need_ids=("N3",),
        **RULES,
    )


def start(store, version, pin):
    return store.start_run(
        version.id,
        request_id=uuid4(),
        task_input=LIBRARY.task_input,
        pin=pin,
        scope=LIBRARY.tools().scope,
        **RULES,
    )[0]


def newer_brief(conn, brief, *decisions, confirm=True):
    store = PostgresDesignStore(conn)
    key = store.decide(brief.id, brief.brief.sha256, decisions or [POLICY])
    if confirm:
        store.confirm(key, store.brief(key).stored.brief.sha256)
    return store.brief(key).stored


def add_text(conn, brief):
    PostgresProjectStore(conn).add_document(
        brief.project_id, extract_pasted("More."), b"More."
    )


def refuses(conn, statement, *values, error=psycopg.errors.RaiseException):
    with pytest.raises(error):
        conn.execute(statement, values)


# --- Migration ----------------------------------------------------------------


def _insert(conn, table, returning="id", **values):
    names = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    return conn.execute(
        f"insert into {table} ({names}) values ({marks}) returning {returning}",
        list(values.values()),
    ).fetchone()[0]


def _saved_by_4_4a_3(conn, pin):
    """An approved version, exactly as 4.4a-3 stored it. Today's code cannot
    write to that schema, so the recorded texts are inserted by hand.
    """
    name = "ready_after_a_scope_decision"
    saved = json.loads(BASELINE.read_text())[name]
    projects = PostgresProjectStore(conn)
    project = projects.create("Demo", LIBRARY.objective).id
    content = LIBRARY.document.encode()
    document = extract_document(LIBRARY.file_name, content)
    projects.add_document(project, document, content)
    sources = projects.sources(project)
    assert sources.documents.fingerprint == saved["source_fingerprint"]

    def sha256(text):
        return content_sha256(json.loads(text))

    task = {
        "project_id": project,
        "source_set_id": sources.id,
        "model_pin": pin.model_dump_json(),
        "status": "succeeded",
        "ended_at": "2026-12-28T00:00:00Z",
    }
    extraction = _insert(
        *(conn, "design_tasks"),
        **task,
        number=1,
        kind="extract_brief",
        budget=DesignBudget().model_dump_json(),
    )
    key = None
    for number, text in enumerate(saved["briefs"], start=1):
        key = _insert(
            *(conn, "process_briefs"),
            project_id=project,
            source_set_id=sources.id,
            number=number,
            revision=number,
            design_task_id=extraction if key is None else None,
            previous_id=key,
            brief_sha256=sha256(text),
            brief=text,
        )
    _insert(
        *(conn, "brief_confirmations", "brief_id"),
        brief_id=key,
        brief_sha256=sha256(text),
        confirmed_at="2026-12-27T00:00:00Z",
    )
    constraints = saved["constraints"]
    design = _insert(
        *(conn, "design_tasks"),
        **task,
        number=2,
        kind="design_workflow",
        budget=RefinementBudget().model_dump_json(),
        brief_id=key,
        brief_sha256=sha256(text),
        constraints=constraints,
        constraints_sha256=sha256(constraints),
        acknowledged_question_ids=["Q1"],
    )
    (draft,), (reviewed,) = saved["drafts"], saved["reviews"]
    version = _insert(
        *(conn, "workflow_versions"),
        project_id=project,
        number=1,
        design_task_id=design,
        brief_sha256=sha256(text),
        constraints_sha256=sha256(constraints),
        draft_sha256=sha256(draft),
        draft=draft,
        design_sha256=sha256(saved["design"]),
        design=saved["design"],
        config_sha256=json.loads(draft)["config_sha256"],
    )
    _insert(
        *(conn, "workflow_reviews", "version_id"),
        version_id=version,
        draft_sha256=sha256(draft),
        review_sha256=sha256(reviewed),
        review=reviewed,
    )
    _insert(
        *(conn, "workflow_approvals", "version_id"),
        version_id=version,
        draft_sha256=sha256(draft),
        accepted_need_ids=["N3"],
    )
    return version


def test_upgrade_keeps_an_approved_version_that_can_run_and_be_edited(
    database, pin, monkeypatch
) -> None:
    """Like our development project."""
    settings = database.model_copy(update={"schema_name": new_schema_name()})
    files = read_migrations()[:5]
    with connect(settings) as conn:
        create_test_schema(conn, settings.schema_name)
        try:
            migrate(conn, settings.schema_name, files[:4])
            key = _saved_by_4_4a_3(conn, pin)
            done = migrate(conn, settings.schema_name, files)
            assert done == ["0005_owner_edits.sql"]
            # Today's worker needs the later migrations too.
            assert migrate(conn, settings.schema_name)[0].startswith("0006")

            store = PostgresVersionStore(conn)
            context = store.version(key)
            assert context.readiness.status == "ready_for_owner_review"
            assert (context.base, context.task.context.edit) == (None, None)
            approve(store, context.version)  # every check still passes
            run = start(store, context.version, pin)
            assert run.status == "queued"
            request = lab_edit(conn, context.version, context.brief)
            task = queue_lab_edit(conn, context.version, request, pin)
            do_work(conn, pin, monkeypatch, review())
            made = PostgresDesignStore(conn).task(task.id)[1]
            assert store.version(made).version.number == 2
            state = PostgresRunStore(conn).load(str(run.run_id))
            assert state.status == "succeeded"
        finally:
            drop_test_schema(conn, settings.schema_name)


# --- How an edit is stored ----------------------------------------------------


def test_edit_is_stored_exactly_and_cannot_change(
    conn, brief, version, pin
) -> None:
    request = lab_edit(conn, version, brief, "Café \u2028 \x07 \U0001f600 \\")
    task = queue_lab_edit(conn, version, request, pin)
    assert (task.kind, task.budget) == ("review_edit", EDIT_BUDGET)
    assert task.context.edit == request.edit
    assert task.context.base_version_id == version.id
    (sha256, text) = conn.execute(
        "select edit_sha256, edit::text from design_tasks where id = %s",
        (task.id,),
    ).fetchone()
    assert (sha256, text) == (
        content_sha256(request.edit.model_dump(mode="json")),
        request.edit.text,
    )
    for part in (
        "edit = '{}'",
        "edit_sha256 = 'x'",
        "base_version_id = null",
        "brief_sha256 = 'x'",
    ):
        refuses(
            conn,
            f"update design_tasks set status = 'running', {part} where id = %s",
            task.id,
        )


def test_database_refuses_incomplete_or_foreign_edits(
    conn, brief, version, pin
) -> None:
    check = psycopg.errors.CheckViolation
    copy = (
        "insert into design_tasks (project_id, source_set_id, number, kind, "
        "model_pin, budget, brief_id, brief_sha256, constraints, "
        "constraints_sha256, acknowledged_question_ids, base_version_id, "
        "edit, edit_sha256) select project_id, source_set_id, 90, %s, "
        "model_pin, budget, brief_id, brief_sha256, constraints, "
        "constraints_sha256, acknowledged_question_ids, %s::uuid, %s::json, "
        "%s::text from design_tasks where id = %s"
    )
    text, sha256 = "{}", content_sha256({})
    task = version.task_id
    for kind, base, edit, hashed in (
        ("review_edit", None, None, None),
        ("review_edit", None, text, sha256),
        ("review_edit", version.id, text, "0" * 64),
        ("design_workflow", version.id, text, sha256),
    ):
        refuses(conn, copy, kind, base, edit, hashed, task, error=check)
    # A version of another project.
    other = confirm_lab_brief(conn, queue_lab_design(conn, pin))
    foreign = make_lab_version(conn, other, last_task(conn, other), pin)
    for base in (foreign.id, uuid4()):
        refuses(
            conn,
            *(copy, "review_edit", base, text, sha256, task),
            error=psycopg.errors.ForeignKeyViolation,
        )


def test_edit_for_a_brief_of_another_project_is_refused(
    conn, version, pin
) -> None:
    other = confirm_lab_brief(conn, queue_lab_design(conn, pin))
    with pytest.raises(UnknownBrief):
        queue_lab_edit(conn, version, lab_edit(conn, version, other), pin)


def test_free_check_saves_nothing(conn, store, brief, version) -> None:
    before = last_task(conn, brief)
    request = lab_edit(conn, version, brief)
    checked = store.check_edit(version.id, request, **RULES)
    assert checked.draft != version.draft
    assert last_task(conn, brief) == before
    assert len(store.versions(brief.project_id)) == 1


# --- From an edit to a run ----------------------------------------------------


def test_reviewed_edit_is_read_back_approved_and_run(
    conn, store, brief, version, pin, change, monkeypatch
) -> None:
    approve(store, version)
    old = start(store, version, pin)
    # The queued run is done by the same worker, with its own snapshot.
    context = change(version, brief, review())
    state = PostgresRunStore(conn).load(str(old.run_id))
    assert (state.status, state.config) == ("succeeded", version.draft.config)

    new = context.version
    assert (new.number, new.approved_at) == (2, None)
    assert context.base.id == version.id
    assert context.readiness.status == "ready_for_owner_review"
    listed = store.versions(brief.project_id)
    assert [v.based_on_version_id for v in listed] == [None, version.id]
    with pytest.raises(NotApproved):
        start(store, new, pin)
    start(store, version, pin)  # still the approved one
    do_work(conn, pin, monkeypatch)
    approve(store, new)
    with pytest.raises(VersionSuperseded):
        start(store, version, pin)
    run = start(store, new, pin)
    do_work(conn, pin, monkeypatch)
    state = PostgresRunStore(conn).load(str(run.run_id))
    assert (state.status, state.config) == ("succeeded", new.draft.config)


def test_blockers_follow_through_versions(
    conn, store, brief, blocked, change
) -> None:
    newer = newer_brief(conn, brief)
    second = change(blocked, newer, review())
    assert [b.ref for b in second.readiness.blockers] == ["V1-F1"]
    with pytest.raises(NotReady):
        approve(store, second.version)
    lost = change(second.version, newer, LOST, text="Again.")
    assert lost.readiness.status == "valid"  # nobody has reviewed it
    assert [b.ref for b in lost.readiness.blockers] == ["V1-F1"]
    assert lost.version.design.result.review is None
    answer = FindingAnswer(finding="V1-F1", reason="Decided.", decisions=[2])
    last = change(lost.version, newer, review(), answers=[answer])
    assert last.readiness.status == "ready_for_owner_review"
    assert set(last.raised_in) == {blocked.id}
    approve(store, last.version)


def test_only_the_latest_version_and_the_same_extraction(
    conn, brief, version, pin, change
) -> None:
    second = change(version, brief, review()).version
    with pytest.raises(StaleVersion):
        queue_lab_edit(conn, version, lab_edit(conn, version, brief), pin)
    designs = PostgresDesignStore(conn)
    designs.request_extraction(
        brief.project_id,
        sources_revision=1,
        last_task_id=last_task(conn, brief),
        discard_decisions=True,
        pin=pin,
        budget=DesignBudget(),
    )
    task = designs.last_task(brief.project_id)
    again = confirm_lab_brief(conn, task)
    with pytest.raises(BriefExtractedAgain):
        queue_lab_edit(conn, second, lab_edit(conn, second, again), pin)


def test_corrected_brief_is_read_back_exactly(conn, brief) -> None:
    step = {"kind": "task", "description": "Tell them.", "section_ids": []}
    newer = newer_brief(
        conn,
        brief,
        OwnerDecision(text="Missing.", corrects={"steps": [step]}),
        OwnerDecision(text="Ours after all.", restores=["N4"]),
    )
    assert newer.brief.steps[0].owner_decision == "Missing."
    assert newer.brief.needs[-1].id == "N4"
    old = PostgresDesignStore(conn).brief(brief.id).stored
    assert old == brief


# --- Two things at once -------------------------------------------------------


@pytest.mark.parametrize(
    ("what", "error"),
    [
        ("documents", SourcesChanged),
        ("brief", StaleBrief),
        ("edit", DesignTaskActive),
    ],
)
def test_edit_that_races_with_a_change_is_refused(
    conn, other, brief, version, pin, what, error
) -> None:
    """The change is not visible yet when the edit is sent."""
    request = lab_edit(conn, version, brief)
    changes = {
        "documents": lambda: add_text(conn, brief),
        "brief": lambda: newer_brief(conn, brief, confirm=False),
        "edit": lambda: queue_lab_edit(conn, version, request, pin),
    }
    with conn.transaction():
        changes[what]()
        thread, results = in_thread(
            lambda: queue_lab_edit(other, version, request, pin)
        )
        assert_waiting(thread)
    thread.join(timeout=30)
    assert [type(result) for result in results] == [error]


def test_late_copy_and_revoked_worker(
    conn, store, brief, version, pin
) -> None:
    request = lab_edit(conn, version, brief)
    task = queue_lab_edit(conn, version, request, pin)
    assert claim_design(conn, "a", pin, "0" * 64) is None  # other tools
    offers = task.context.constraints_sha256
    mine = ClaimedTask(conn, claim_design(conn, "a", pin, offers))
    interrupt_design(conn, str(task.id), force=True)
    with pytest.raises(ClaimLost):
        mine.succeed_with_version(version.design)
    assert len(store.versions(brief.project_id)) == 1
    with pytest.raises(StaleTask):
        queue_lab_edit(conn, version, request, pin)
