"""The app's lists on the real database, in a throwaway schema. Free."""

import os
from uuid import uuid4

import pytest

from praxis.db.overview import PostgresOverview
from praxis.db.projects import PostgresProjectStore, UnknownProject
from praxis.intake.extract import extract_pasted

pytestmark = [
    pytest.mark.database,
    pytest.mark.skipif(
        os.environ.get("PRAXIS_RUN_DATABASE_TESTS") != "1",
        reason="set PRAXIS_RUN_DATABASE_TESTS=1 to use the real database",
    ),
]


def test_projects_are_listed_with_their_progress(conn) -> None:
    """Briefs, versions and runs are covered by the browser tests, which go
    through all of them.
    """
    projects, listed = PostgresProjectStore(conn), PostgresOverview(conn)
    assert listed.projects() == ()
    first = projects.create("First", "One.").id
    second = projects.create("Second", "Two.").id
    assert [p.id for p in listed.projects()] == [second, first]
    projects.add_document(first, extract_pasted("Be kind."), b"Be kind.")
    (used, unused) = listed.projects()  # the most recently used first
    assert (used.id, used.documents, used.brief_confirmed) == (first, 1, None)
    assert (used.latest_version, used.runs, used.waiting_approvals) == (None, 0, 0)
    assert unused.documents == 0
    assert listed.runs(first) == ()
    with pytest.raises(UnknownProject):
        listed.runs(uuid4())
