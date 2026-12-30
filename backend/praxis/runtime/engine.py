"""The execution loop. One engine for every workflow and both patterns.

The model proposes one action per call. The engine checks it, records what
happened, and decides which role runs next. It is also the only place that
retries a failed provider call, so every attempt is counted.
"""

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from praxis.runtime.approval import (
    APPROVAL_LIFETIME,
    EXPIRED,
    NOT_SENT,
    REJECTED,
    SEND_WITHIN,
    about,
    settle,
)
from praxis.runtime.model import (
    Model,
    ModelError,
    ModelResponse,
    TokenBudgetTooSmall,
    build_request,
)
from praxis.runtime.recovery import check_resumable
from praxis.runtime.rules import (
    ActionRejected,
    check_action,
    limit_blocking_call,
    limit_overspent,
    role_definition,
)
from praxis.runtime.state import (
    ModelPin,
    PendingAction,
    ProposedAction,
    Rejection,
    RunEvent,
    RunFailure,
    RunState,
    StepTurn,
    ToolCallRecord,
    ToolScope,
    settle_open_call,
    transition,
)
from praxis.runtime.state import event_for as _event  # used on nearly every save
from praxis.runtime.store import (
    ApprovalRefused,
    ClaimLost,
    RunStore,
    StoreError,
)
from praxis.tools.dispatcher import (
    ProposedWrite,
    ToolBlocked,
    ToolDispatcher,
    ToolError,
    ToolWriter,
    result_chars,
)
from praxis.workflow.config import (
    allowed_next_roles,
    config_sha256,
    entry_role,
)
from praxis.workflow.fields import validate_payload
from praxis.workflow.messages import (
    CallToolAction,
    DelegateAction,
    FinishAction,
    Handoff,
    HandoffAction,
)
from praxis.workflow.tools import ToolCatalog
from praxis.workflow.validation import PlatformCaps, load_workflow

MAX_MODEL_RETRIES = 2  # in a row; a completed call resets the count


class ModelMismatch(RuntimeError):
    """The run is pinned to a different model or different model settings."""


def queue_run(
    store: RunStore,
    raw_config: object,
    task_input: object,
    *,
    catalog: ToolCatalog,
    caps: PlatformCaps,
    model_pin: ModelPin,
    tool_scope: ToolScope | None,
) -> RunState:
    """Validate and save a queued run. Needs no model and no credentials.

    Raises ``WorkflowValidationError`` or ``pydantic.ValidationError``
    without creating a run if the config or the input is invalid.
    """
    config = load_workflow(raw_config, catalog=catalog, caps=caps)
    state = RunState(
        run_id=str(uuid4()),
        config=config,
        task_input=validate_payload(config.input_fields, task_input),
        model_pin=model_pin,
        tool_scope=tool_scope,
    )
    store.save(state, [_event(state, "run_queued")])
    return state


class Engine:
    def __init__(
        self,
        model: Model,
        store: RunStore,
        *,
        tools: ToolDispatcher | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Without ``tools``, every tool request ends the run."""
        self._model = model
        self._store = store
        self._tools = tools
        self._clock = clock
        self._sleep = sleep
        self._now = now  # the date, for approvals; ``clock`` measures time

    def start(
        self,
        raw_config: object,
        task_input: object,
        *,
        catalog: ToolCatalog,
        caps: PlatformCaps,
    ) -> RunState:
        """Queue a run for this engine's model and tools: ``queue_run``."""
        if self._tools and catalog is not self._tools.catalog:
            raise ValueError("catalog must be the tool dispatcher's catalog")
        return queue_run(
            self._store,
            raw_config,
            task_input,
            catalog=catalog,
            caps=caps,
            model_pin=self._model.pin,
            tool_scope=self._tools.scope if self._tools else None,
        )

    def run(self, run_id: str) -> RunState:
        """Execute a queued or interrupted run until it succeeds, fails or has
        to wait for a person: for an approval, or because nobody can tell yet
        whether a write happened.

        An interrupted run continues from its last saved state. A bad model
        reply or an exhausted limit gives a ``failed`` state. An unexpected
        error (a bug) also marks the run failed, then propagates. A
        ``StoreError`` propagates and leaves the run as last saved.
        """
        # Outside the try: a run refused here must be left untouched.
        saved = self._store.load(run_id)
        state = transition(saved, "running")
        if saved.model_pin != self._model.pin:
            raise ModelMismatch(
                "this run is pinned to a different model or model settings"
            )
        if saved.status == "interrupted":
            check_resumable(saved)
        try:
            if state.current_role is None:
                state = self._activate(
                    state,
                    entry_role(state.config),
                    _event(state, "run_started"),
                )
            else:
                state = self._save(state, _event(state, "run_resumed"))
            while state.status == "running":
                # Reloading shows that a turn depends only on saved state.
                state = self._take_turn(self._store.load(run_id))
            return state
        except StoreError:
            raise
        except Exception as error:
            latest = settle_open_call(self._store.load(run_id))
            if latest.status in ("queued", "running"):
                self._fail(
                    latest,
                    RunFailure(
                        code="internal_error",
                        message=f"unexpected {type(error).__name__}",
                    ),
                )
            raise

    def _take_turn(self, state: RunState) -> RunState:
        """One model call and its consequence, or the end of a pause."""
        if state.pending:
            return self._finish_action(state)
        limits = state.config.limits
        if limit := limit_blocking_call(state.usage, limits):
            return self._fail_on_limit(state, limit)
        # Only a resumed step can get here with no calls left: its last call
        # was counted, but the reply was lost.
        role = role_definition(state.config, state.current_role)
        if state.calls_this_step >= role.max_model_calls_per_step:
            return self._fail_on_step_calls(
                state, "after an interruption; no further call was made"
            )

        offered = self._tools.offered(state) if self._tools else ()
        request = build_request(state, offered)
        # Count and save the call before making it, so it is never lost.
        state = state.evolve(
            open_model_call=self._model.estimate(request),
            usage=state.usage.model_copy(
                update={"model_calls": state.usage.model_calls + 1}
            ),
            calls_this_step=state.calls_this_step + 1,
        )
        self._save(
            state,
            _event(
                state,
                "model_call_started",
                call=state.usage.model_calls,
                handoffs_in_context=[h.handoff_id for h in state.handoffs],
            ),
        )

        started = self._clock()
        try:
            response = self._model.complete(request)
        except ModelError as error:
            state = self._charge(state, seconds=self._clock() - started)
            return self._handle_model_error(state, error)
        state = self._charge(
            state.evolve(open_model_call=None),
            seconds=self._clock() - started,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
        )
        state = _add_cost(state, response).evolve(model_retries=0)
        self._save(
            state,
            _event(
                state,
                "model_call_completed",
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                stop=response.stop,
                model=response.model,
                request_id=response.request_id,
                cost_usd=response.cost_usd,
            ),
        )
        if limit := limit_overspent(state.usage, limits):
            return self._fail_on_limit(state, limit)

        if response.stop != "complete":
            return self._discard(state, response.stop)

        try:
            action = check_action(state, response.output)
            if isinstance(action, CallToolAction):
                return self._call_tool(state, action, response.continuation)
        except ActionRejected as error:
            turn = StepTurn(
                continuation=response.continuation, correction=error.rejection
            )
            return self._reject(
                state.evolve(step_turns=(*state.step_turns, turn)),
                error.rejection,
            )

        match action:
            case DelegateAction() | HandoffAction():
                return self._hand_over(state, action)
            case FinishAction():
                return self._succeed(state, action)

    def _activate(
        self, state: RunState, role_id: str, *events: RunEvent
    ) -> RunState:
        """Start a new step, unless the step limit is already used up.

        ``events`` describe what led here and are saved either way.
        """
        if state.usage.steps >= state.config.limits.max_steps:
            return self._fail_on_limit(state, "max_steps", *events)
        state = state.evolve(
            current_role=role_id,
            calls_this_step=0,
            correction=None,
            step_turns=(),
            usage=state.usage.model_copy(
                update={"steps": state.usage.steps + 1}
            ),
        )
        return self._save(state, *events, _event(state, "role_activated"))

    def _hand_over(
        self, state: RunState, action: DelegateAction | HandoffAction
    ) -> RunState:
        """Record a handoff and activate its receiver.

        The ID, sender and receiver are set here. A delegation's ``to_role``
        has already passed the route check; a report's receiver is fixed by
        the orchestration.
        """
        sender = state.current_role
        if isinstance(action, DelegateAction):
            receiver = action.to_role
        else:
            (receiver,) = allowed_next_roles(state.config, sender)
        handoff = Handoff(
            handoff_id=f"h{len(state.handoffs) + 1}",
            from_role=sender,
            to_role=receiver,
            body=action,
        )
        state = state.evolve(handoffs=(*state.handoffs, handoff))
        recorded = _event(
            state,
            "handoff_recorded",
            handoff_id=handoff.handoff_id,
            kind=action.action,
            from_role=sender,
            to_role=receiver,
        )
        return self._activate(state, receiver, recorded)

    def _reject(self, state: RunState, rejection: Rejection) -> RunState:
        """Keep the reason as feedback, or fail if the role has no calls left."""
        state = state.evolve(correction=rejection)
        rejected = _event(state, "output_rejected", **rejection.model_dump())
        role = role_definition(state.config, state.current_role)
        if state.calls_this_step >= role.max_model_calls_per_step:
            return self._fail(
                state,
                RunFailure(
                    code="output_rejected",
                    message=f"{role.id} used all "
                    f"{role.max_model_calls_per_step} model calls for this "
                    "step without an acceptable action",
                    rejection=rejection,
                ),
                rejected,
            )
        return self._save(state, rejected)

    def _handle_model_error(
        self, state: RunState, error: ModelError
    ) -> RunState:
        """Wait and allow another attempt, or fail the run.

        The provider's own message may hold sensitive text; it is left out.
        """
        details = {"error": error.kind}
        if error.may_be_billed:
            details["assumed_tokens"] = state.open_model_call.max_tokens
            state = settle_open_call(state, time_measured=True)
        else:
            state = state.evolve(open_model_call=None)  # nothing was used
        if isinstance(error, TokenBudgetTooSmall):
            return self._fail_on_limit(state, "max_total_tokens")

        role = role_definition(state.config, state.current_role)
        retry = (
            error.retryable
            and state.model_retries < MAX_MODEL_RETRIES
            and state.calls_this_step < role.max_model_calls_per_step
        )
        failed = _event(state, "model_call_failed", retry=retry, **details)
        if not retry:
            return self._fail(
                state,
                RunFailure(
                    code="model_error",
                    message=f"model call failed ({error.kind})",
                ),
                failed,
            )
        delay = error.retry_after
        if delay is None:
            delay = float(2**state.model_retries)
        if delay >= _remaining_seconds(state):
            return self._fail_on_limit(state, "max_duration_seconds", failed)
        # Charged before waiting, so an interrupted wait is not forgotten.
        state = self._save(
            self._charge(state, seconds=delay).evolve(
                model_retries=state.model_retries + 1
            ),
            failed,
        )
        self._sleep(delay)
        return state

    def _discard(self, state: RunState, stop: str) -> RunState:
        """Handle a reply that must not be used. Nothing in it is run."""
        if stop == "refused":
            return self._fail(
                state,
                RunFailure(
                    code="model_refused", message="the model declined to reply"
                ),
            )
        if stop == "multiple_tool_calls":
            return self._fail(
                state,
                RunFailure(
                    code="multiple_tool_calls",
                    message="the model requested several tools at once; "
                    "none was run",
                ),
            )
        # Not added to step_turns. The model adapter must pass on the reason.
        return self._reject(
            state,
            Rejection(
                code="unusable_output", message=f"the reply was {stop}"
            ),
        )

    def _call_tool(
        self,
        state: RunState,
        action: CallToolAction,
        continuation: str | None,
    ) -> RunState:
        """Authorize and run one tool, then let the same role continue.

        Raises ``ActionRejected`` if the role may correct its request.
        """
        if self._tools is None:
            return self._block_tool(state, action)
        try:
            call = self._tools.authorize(state, action)
        except ToolBlocked as error:
            blocked = _event(
                state,
                "tool_request_blocked",
                tool_id=action.tool_id,
                reason=error.failure.code,
            )
            return self._fail(state, error.failure, blocked)

        # A result nobody can read would be a pointless external request.
        limits, usage = state.config.limits, state.usage
        role = role_definition(state.config, state.current_role)
        if state.calls_this_step >= role.max_model_calls_per_step:
            return self._fail_on_step_calls(
                state, "to read a tool result; nothing was run"
            )
        if limit := limit_blocking_call(usage, limits):
            return self._fail_on_limit(state, limit)

        if isinstance(call, ProposedWrite):
            return self._ask_owner(state, call, continuation)

        # Count and save the call before making it, as for model calls.
        record = ToolCallRecord(
            id=f"t{usage.tool_calls + 1}",
            role=role.id,
            step=usage.steps,
            tool_id=call.tool_id,
            arguments=call.arguments,
            mode=self._tools.scope.mode,
            calls_remaining=limits.max_tool_calls - usage.tool_calls - 1,
        )
        earlier = state.tool_calls
        state = state.evolve(
            tool_calls=(*earlier, record),
            usage=usage.model_copy(
                update={"tool_calls": usage.tool_calls + 1}
            ),
        )
        about = {
            "tool_call_id": record.id,
            "tool_id": record.tool_id,
            "mode": record.mode,
        }
        self._save(state, _event(state, "tool_call_started", **about))

        started = self._clock()
        failure = None
        try:
            result = call.execute(_remaining_seconds(state))
            status = "ok"
        except ToolError as error:
            result = {"error": error.code, "message": error.message}
            status = "error"
            about["error"] = error.code
            if error.fatal:
                failure = RunFailure(
                    code="tool_error",
                    message=f"{record.tool_id} failed ({error.code})",
                )
        seconds = self._clock() - started
        record = record.model_copy(update={"status": status, "result": result})
        turn = StepTurn(continuation=continuation, tool_call=record)
        state = self._charge(state, seconds=seconds).evolve(
            tool_calls=(*earlier, record),
            step_turns=(*state.step_turns, turn),
            correction=None,
        )
        completed = _event(
            state,
            "tool_call_completed",
            **about,
            status=status,
            result_chars=result_chars(result),
            seconds=round(seconds, 3),
        )
        if failure:
            return self._fail(state, failure, completed)
        return self._save(state, completed)

    def _ask_owner(
        self, state: RunState, call: ProposedWrite, continuation: str | None
    ) -> RunState:
        """Save one exact action and pause. Nothing is written here.

        A proposal counts as a tool call, so a role cannot ask without end.
        """
        usage, action_id = state.usage, str(uuid4())
        limits = state.config.limits
        record = ToolCallRecord(
            id=f"t{usage.tool_calls + 1}",
            role=state.current_role,
            step=usage.steps,
            tool_id=call.tool_id,
            arguments=call.arguments,
            mode=self._tools.scope.mode,
            status="proposed",
            calls_remaining=limits.max_tool_calls - usage.tool_calls - 1,
            action_id=action_id,
        )
        action = ProposedAction(
            action_id=action_id,
            run_id=state.run_id,
            config_sha256=config_sha256(state.config),
            role=record.role,
            step=record.step,
            tool_call_id=record.id,
            tool_id=record.tool_id,
            scope=self._tools.scope,
            arguments=call.present(action_id),
            expires_at=self._now() + APPROVAL_LIFETIME,
        )
        state = transition(state, "awaiting_approval").evolve(
            pending=PendingAction(action=action, continuation=continuation),
            tool_calls=(*state.tool_calls, record),
            usage=usage.model_copy(
                update={"tool_calls": usage.tool_calls + 1}
            ),
        )
        return self._save(
            state,
            _event(
                state, "approval_requested", **about(state), mode=record.mode
            ),
        )

    def _finish_action(self, state: RunState) -> RunState:
        """The owner has decided. Send an approved write once, or go on."""
        pending = state.pending
        if pending.status == "rejected":
            return self._save(settle(state, "rejected", REJECTED))
        if self._now() >= pending.action.expires_at:
            return self._expired(state)
        try:
            if self._tools is None:
                raise ToolBlocked(
                    RunFailure(
                        code="tools_unavailable",
                        message="no tools are connected; nothing was written",
                    )
                )
            writer = self._tools.approved_writer(state)
        except ToolBlocked as error:
            return self._fail(state, error.failure)

        details = {**about(state), "mode": pending.action.scope.mode}
        sending = state.evolve(
            pending=pending.model_copy(
                update={"status": "sending", "sent_at": self._now()}
            ),
            tool_calls=tuple(
                call.model_copy(update={"status": "started"})
                if call.action_id == pending.action.action_id
                else call
                for call in state.tool_calls
            ),
        )
        try:
            # Uses up the approval. From here on it is never sent again.
            self._save(sending, _event(sending, "tool_call_started", **details))
        except ApprovalRefused as refusal:
            if refusal.code == "approval_expired":
                return self._expired(state)
            return self._fail(
                state,
                RunFailure(
                    code="approval_invalid",
                    message="the approval is not valid for this action; "
                    "nothing was written",
                ),
            )
        return self._send(sending, writer, details)

    def _send(
        self, state: RunState, writer: ToolWriter, details: dict[str, Any]
    ) -> RunState:
        """Write, then read the effect back. Only what was seen counts."""
        action, started = state.pending.action, self._clock()
        certain = True
        try:
            allowed = self._may_send(state)
        except ClaimLost:
            # Someone took the run away, perhaps while this process slept.
            self._store.report_action(action.action_id, "not_sent", NOT_SENT)
            raise
        # Nothing may be added between the check above and the write below. A
        # process suspended exactly here still sends when it wakes up.
        if not allowed:
            outcome, result, fatal = "not_sent", NOT_SENT, False
        else:
            outcome, result, fatal = "unknown", None, False
            try:
                writer.write(action, _remaining_seconds(state))
            except ToolError as error:  # it certainly had no effect
                outcome, fatal = "not_performed", error.fatal
                result = {"error": error.code, "message": error.message}
            except Exception:
                certain = False
        if outcome == "unknown":
            # Looking is safe; sending again would not be.
            try:
                result = writer.find(action, _remaining_seconds(state))
            except Exception:
                pass
            if result is not None:
                outcome = "performed"
        seconds = self._clock() - started
        state = self._charge(state, seconds=seconds)
        if outcome == "unknown":
            state = transition(state, "interrupted")
            return self._save(
                state,
                _event(state, "action_outcome_unknown", **about(state)),
            )

        events = []
        if not certain:
            events.append(
                _event(
                    state,
                    "action_reconciled",
                    **about(state),
                    found=True,
                    outcome=outcome,
                )
            )
        status = "ok" if outcome == "performed" else "error"
        if status == "error":
            details["error"] = result["error"]
        state = settle(state, status, result)
        events.append(
            _event(
                state,
                "tool_call_completed",
                **details,
                status=status,
                result_chars=result_chars(result),
                seconds=round(seconds, 3),
            )
        )
        try:
            if fatal:
                return self._fail(
                    state,
                    RunFailure(
                        code="tool_error",
                        message=f"{action.tool_id} failed ({result['error']})",
                    ),
                    *events,
                )
            return self._save(state, *events)
        except ClaimLost:
            # The run is no longer ours, but what is known must not be lost.
            self._store.report_action(action.action_id, outcome, result)
            raise

    def _may_send(self, state: RunState) -> bool:
        """Asks the store, then this computer's clock, which also counts the
        time that a suspended process slept while waiting for the answer.
        """
        if not self._store.confirm_send(state):
            return False
        waited = self._now() - state.pending.sent_at
        return timedelta(0) <= waited < SEND_WITHIN

    def _expired(self, state: RunState) -> RunState:
        return self._fail(
            state, EXPIRED, _event(state, "approval_expired", **about(state))
        )

    def _block_tool(self, state: RunState, action: CallToolAction) -> RunState:
        """Refuse a tool request when no tools are connected; end the run.

        Ending the run, rather than carrying on without the result, avoids
        inviting the model to invent it.
        """
        granted = role_definition(state.config, state.current_role).tools
        blocked = _event(
            state,
            "tool_request_blocked",
            tool_id=action.tool_id,
            granted_to_role=action.tool_id in granted,
        )
        return self._fail(
            state,
            RunFailure(
                code="tools_unavailable",
                message="no tools are connected; nothing was run",
            ),
            blocked,
        )

    def _succeed(self, state: RunState, action: FinishAction) -> RunState:
        state = transition(state, "succeeded").evolve(
            output=action.output,
            final_summary=action.summary,
            final_evidence=action.evidence,
            correction=None,
            step_turns=(),
        )
        return self._save(state, _event(state, "run_succeeded"))

    def _fail_on_step_calls(self, state: RunState, why: str) -> RunState:
        failure = RunFailure(
            code="limit_exceeded",
            message=f"{state.current_role} has no model call left in this "
            f"step {why}",
            limit="max_model_calls_per_step",
        )
        return self._fail(state, failure)

    def _fail_on_limit(
        self, state: RunState, limit: str, *events: RunEvent
    ) -> RunState:
        ceiling = getattr(state.config.limits, limit)
        failure = RunFailure(
            code="limit_exceeded",
            message=f"{limit} ({ceiling}) does not allow the run to continue",
            limit=limit,
        )
        return self._fail(state, failure, *events)

    def _fail(
        self, state: RunState, failure: RunFailure, *events: RunEvent
    ) -> RunState:
        state = transition(state, "failed").evolve(
            failure=failure, step_turns=()
        )
        failed = _event(
            state, "run_failed", **failure.model_dump(exclude_none=True)
        )
        return self._save(state, *events, failed)

    def _charge(
        self,
        state: RunState,
        *,
        seconds: float,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> RunState:
        usage = state.usage
        return state.evolve(
            usage=usage.model_copy(
                update={
                    "active_seconds": usage.active_seconds + seconds,
                    "input_tokens": usage.input_tokens + input_tokens,
                    "output_tokens": usage.output_tokens + output_tokens,
                }
            )
        )

    def _save(self, state: RunState, *events: RunEvent) -> RunState:
        self._store.save(state, events)
        return state


def _remaining_seconds(state: RunState) -> float:
    maximum = state.config.limits.max_duration_seconds
    return max(0.0, maximum - state.usage.total_seconds)


def _add_cost(state: RunState, response: ModelResponse) -> RunState:
    if response.cost_usd is None:
        return _add_unpriced_call(state)
    cost = state.usage.cost_usd + response.cost_usd
    return state.evolve(
        usage=state.usage.model_copy(update={"cost_usd": cost})
    )


def _add_unpriced_call(state: RunState) -> RunState:
    calls = state.usage.unpriced_calls + 1
    return state.evolve(
        usage=state.usage.model_copy(update={"unpriced_calls": calls})
    )
