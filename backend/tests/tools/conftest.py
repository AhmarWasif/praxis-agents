import pytest

from praxis.runtime.engine import Engine
from praxis.runtime.store import InMemoryRunStore
from tests.tools.scripts import TRIAGE_INPUT


@pytest.fixture
def store() -> InMemoryRunStore:
    return InMemoryRunStore()


@pytest.fixture
def triage(store, caps):
    """Start and run a triage workflow with the given tools."""

    def _triage(raw, model, tools, **options):
        engine = Engine(model, store, tools=tools, **options)
        run = engine.start(raw, TRIAGE_INPUT, catalog=tools.catalog, caps=caps)
        engine.run(run.run_id)
        return store.load(run.run_id)

    return _triage
