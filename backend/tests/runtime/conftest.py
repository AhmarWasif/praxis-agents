from collections.abc import Callable
from typing import Any

import pytest

from praxis.runtime.engine import Engine
from praxis.runtime.state import RunState
from praxis.runtime.store import InMemoryRunStore


@pytest.fixture
def store() -> InMemoryRunStore:
    return InMemoryRunStore()


@pytest.fixture
def execute(store, catalog, caps) -> Callable[..., RunState]:
    """Start and run a workflow, returning the state as saved."""

    def _execute(raw, task_input, model, **engine_options: Any) -> RunState:
        engine = Engine(model, store, **engine_options)
        run_id = engine.start(
            raw, task_input, catalog=catalog, caps=caps
        ).run_id
        engine.run(run_id)
        return store.load(run_id)

    return _execute
