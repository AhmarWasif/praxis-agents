import json

import pytest

from praxis.db.connection import connect
from praxis.db.migrate import migrate
from praxis.db.queue import claim_next
from praxis.db.store import PostgresRunStore
from praxis.runtime.fake_model import FakeModel
from praxis.settings import database_settings
from tests.db.schemas import (
    create_test_schema,
    drop_test_schema,
    new_schema_name,
)
from tests.tools.scripts import sandbox


@pytest.fixture(scope="module")
def database():
    """Settings for a new, migrated schema that is dropped afterwards."""
    settings = database_settings().model_copy(
        update={"schema_name": new_schema_name()}
    )
    with connect(settings) as conn:
        create_test_schema(conn, settings.schema_name)
        try:
            migrate(conn, settings.schema_name)
            yield settings
        finally:
            drop_test_schema(conn, settings.schema_name)


@pytest.fixture
def conn(database):
    with connect(database) as connection:
        yield connection


@pytest.fixture
def other(database):
    """A second, independent connection."""
    with connect(database) as connection:
        yield connection


@pytest.fixture
def claim(conn):
    """Claim jobs until the wanted run's turn comes; returns its store."""

    def _claim(run_id):
        while taken := claim_next(
            conn, "test", sandbox().scope, FakeModel({}).pin
        ):
            if taken.run_id == run_id:
                return PostgresRunStore(conn, taken)
        raise AssertionError(json.dumps({"never queued": run_id}))

    return _claim
