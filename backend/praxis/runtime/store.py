"""Where runs are kept: the interface, and a version in memory.

The durable version is ``praxis/db/store.py``.
"""

from collections.abc import Sequence
from typing import Any, Protocol

from praxis.runtime.state import RecordedEvent, RunEvent, RunState


class StoreError(Exception):
    """The store could not do its job. Says nothing about the run itself.

    The engine lets it pass without marking the run failed, so that the last
    saved state stays available for recovery.
    """


class ClaimLost(StoreError):
    """This worker no longer owns the run. Nothing was saved."""


class ApprovalRefused(Exception):
    """The approval cannot be used, so nothing was saved and nothing may be
    written. ``code`` is ``approval_expired`` or ``approval_invalid``.
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class RunStore(Protocol):
    def save(self, state: RunState, events: Sequence[RunEvent]) -> None:
        """Store the state and append its events, both or neither.

        Saving that an approved write is about to be sent uses up its approval
        in the same step. Raises ``ApprovalRefused`` if that is not possible.
        """
        ...

    def confirm_send(self, state: RunState) -> bool:
        """The last question before an approved write is sent: does this worker
        still own the run, and did it say only a moment ago that it would send?

        Raises ``ClaimLost`` if the run was taken away.
        """
        ...

    def report_action(
        self, action_id: str, outcome: str, result: dict[str, Any]
    ) -> None:
        """Keep what a worker knows for certain about its write, although the
        run itself is no longer its own.
        """
        ...

    def load(self, run_id: str) -> RunState:
        """Return the latest state. Raises ``KeyError`` if unknown."""
        ...

    def events(self, run_id: str) -> tuple[RecordedEvent, ...]:
        """Return all events in order. Raises ``KeyError`` if unknown."""
        ...


class InMemoryRunStore:
    """Keeps JSON text rather than live objects.

    That proves a run can be serialized, and means nobody holding a loaded
    state can edit what is stored. Everything is lost when the process ends.
    """

    def __init__(self) -> None:
        self._states: dict[str, str] = {}
        self._events: dict[str, list[str]] = {}
        self.reports: dict[str, tuple[str, dict[str, Any]]] = {}

    def save(self, state: RunState, events: Sequence[RunEvent]) -> None:
        # Serialize everything first, so an error changes nothing.
        state_json = state.model_dump_json()
        first = len(self._events.get(state.run_id, ())) + 1
        event_json = [
            RecordedEvent(sequence=number, **dict(event)).model_dump_json()
            for number, event in enumerate(events, start=first)
        ]
        self._states[state.run_id] = state_json
        self._events.setdefault(state.run_id, []).extend(event_json)

    def confirm_send(self, state: RunState) -> bool:
        return True

    def report_action(
        self, action_id: str, outcome: str, result: dict[str, Any]
    ) -> None:
        self.reports[action_id] = (outcome, result)

    def load(self, run_id: str) -> RunState:
        return RunState.model_validate_json(self._states[run_id])

    def events(self, run_id: str) -> tuple[RecordedEvent, ...]:
        return tuple(
            RecordedEvent.model_validate_json(event)
            for event in self._events[run_id]
        )
