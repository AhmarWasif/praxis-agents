"""Writes down every model call before it is sent and after it ends."""

import hashlib
import time
from collections.abc import Callable, Iterator
from itertools import count
from typing import Any, Literal, Protocol

from praxis.design.calls import DesignModel, DesignRequest
from praxis.runtime.model import ModelError, ModelResponse, TokenBudgetTooSmall
from praxis.runtime.state import ModelPin, OpenModelCall


class CallLog(Protocol):
    """Both raise ``ClaimLost`` if the task was taken from this worker."""

    def call_started(self, call: int, details: dict[str, Any]) -> None: ...

    def call_ended(self, call: int, details: dict[str, Any]) -> None: ...


class RecordedModel:
    """A ``DesignModel`` around another one.

    If "started" cannot be saved, nothing is sent. Between that save and the
    sending, the task can still be taken away: such a call may be made and
    billed although its result can no longer be used. It is already counted,
    but this is not exactly-once execution.

    An error that is not a ``ModelError`` leaves the call without an end. It
    then counts at its estimate, because what happened is unknown.

    A design has two of these, one for each ``stage``. They share ``numbers``,
    so that every call of the task has its own.
    """

    def __init__(
        self,
        model: DesignModel,
        log: CallLog,
        *,
        stage: Literal["architect", "reviewer"] | None = None,
        numbers: Iterator[int] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._log = log
        self._clock = clock
        self._stage = stage
        self._numbers = count(1) if numbers is None else numbers
        self._data: Any = None  # of the step in progress
        self._turns = 0

    @property
    def pin(self) -> ModelPin:
        return self._model.pin

    def estimate(self, request: DesignRequest) -> OpenModelCall:
        return self._model.estimate(request)

    def complete(self, request: DesignRequest) -> ModelResponse:
        estimate = self._model.estimate(request)
        reason = "first"
        # Every step sends its own data, and repeats the same object.
        if request.data is self._data:
            # A refused reply is part of the conversation; a lost one is not.
            corrects = len(request.turns) > self._turns
            reason = "correction" if corrects else "retry"
        self._data = request.data
        self._turns = len(request.turns)
        call = next(self._numbers)
        self._log.call_started(
            call,
            {
                **({"stage": self._stage} if self._stage else {}),
                "reason": reason,
                "assumed_tokens": estimate.max_tokens,
                "assumed_seconds": estimate.max_seconds,
                "instructions_sha256": hashlib.sha256(
                    request.instructions.encode()
                ).hexdigest(),
            },
        )
        began = self._clock()
        try:
            reply = self._model.complete(request)
        except TokenBudgetTooSmall:
            self._log.call_ended(call, {"outcome": "not_sent"})
            raise
        except ModelError as error:
            self._log.call_ended(
                call,
                {
                    "outcome": "error",
                    "error": error.kind,
                    "may_be_billed": error.may_be_billed,
                    "seconds": self._clock() - began,
                },
            )
            raise
        cost = reply.cost_usd
        self._log.call_ended(
            call,
            {
                "outcome": "replied",
                "stop": reply.stop,
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "cost_usd": None if cost is None else str(cost),
                "request_id": reply.request_id,
                "seconds": self._clock() - began,
            },
        )
        return reply
