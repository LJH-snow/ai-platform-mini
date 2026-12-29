from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import TypeVar, cast

from app.agents.correction import correction_reason, next_correction, with_feedback
from app.agents.models import (
    MAX_CORRECTIONS,
    AgentAnswerChunk,
    AgentCorrection,
    AgentDecision,
    AgentEvent,
    AgentEventKind,
    AgentMessage,
    AgentRunResult,
    AgentState,
    AgentStep,
    RunStatus,
    StopReason,
    ToolCall,
    ToolResult,
    is_token_count,
)
from app.agents.protocols import AgentModel, AgentTool, ToolContext
from app.exceptions.base import QuotaExceededError, QuotaReservationError
from app.runs.protocols import AgentEventObserver, RunTraceRecorderProtocol
from app.tools.executor import ToolExecutor
from app.tools.models import ToolInputError

_T = TypeVar("_T")
_DEFAULT_TOOL_OUTPUT_MAX_CHARS = 8_192
_TOOL_OUTPUT_TRUNCATION_MARKER = "...[tool output truncated]"
_TOOL_EXECUTION_ERROR = "tool_execution_failed"
_TOOL_FAILURE_MESSAGE = "Tool execution failed."
_TOOL_NOT_FOUND_MESSAGE = "Requested tool is unavailable."
AGENT_QUOTA_FAILURE = "quota_exceeded"

logger = logging.getLogger(__name__)


def _is_quota_renewal_cancellation(error: asyncio.CancelledError) -> bool:
    return any(isinstance(argument, QuotaReservationError) for argument in error.args)


class AgentRuntime:
    """Run a bounded model-tool loop independent of any web framework."""

    def __init__(
        self,
        model: AgentModel,
        tools: Mapping[str, AgentTool] | None = None,
        *,
        tool_executor: ToolExecutor | None = None,
        tool_output_max_chars: int = _DEFAULT_TOOL_OUTPUT_MAX_CHARS,
        observer: AgentEventObserver | None = None,
        recorder: RunTraceRecorderProtocol | None = None,
        recorder_factory: Callable[[], RunTraceRecorderProtocol] | None = None,
    ) -> None:
        if tools is not None and tool_executor is not None:
            raise ValueError("provide tools or tool_executor, not both")
        if tool_output_max_chars < 1:
            raise ValueError("tool_output_max_chars must be greater than zero")
        self._model = model
        self._tools = dict(tools or {})
        self._tool_executor = tool_executor
        self._tool_output_max_chars = tool_output_max_chars
        if observer is not None and recorder is not None:
            raise ValueError("provide observer or recorder, not both")
        if recorder is not None and recorder_factory is not None:
            raise ValueError("provide recorder or recorder_factory, not both")
        self._observer = observer
        self._recorder = recorder
        self._recorder_factory = recorder_factory

    @staticmethod
    def _validated_pending_step(
        state: AgentState,
        user_input: str,
        run_id: str | None,
        max_steps: int,
        approval_required: Callable[[ToolCall], bool] | None,
        max_corrections: int,
    ) -> AgentStep:
        """Reject stale or malformed checkpoints before touching the executor."""
        if (
            not state.run_id
            or not state.usage_complete
            or (run_id is not None and state.run_id != run_id)
            or state.user_input != user_input
            or not 1 <= len(state.steps) <= max_steps
            or any(step.index != n for n, step in enumerate(state.steps, 1))
            or any(
                not step.decision.usage_complete
                or step.decision.answer is not None
                or (
                    step.decision.token_usage is not None
                    and step.decision.token_usage < 0
                )
                for step in state.steps
            )
            or any(
                len(step.decision.tool_calls) != len(step.tool_results)
                for step in state.steps[:-1]
            )
            or state.token_usage
            != sum(step.decision.token_usage or 0 for step in state.steps)
        ):
            raise ValueError("Invalid approval checkpoint.")
        # A malformed response may precede an approval only if it was charged
        # and the recorded following step was an authorized correction.
        for index, step in enumerate(state.steps):
            if not step.decision.tool_calls and (
                not max_corrections or step.decision.token_usage is None
            ):
                raise ValueError("Invalid approval checkpoint.")
            expected = next_correction(state.steps[:index], max_corrections)
            if step.correction != expected:
                raise ValueError("Invalid approval correction history.")
        pending = state.steps[-1]
        if (
            pending.tool_results
            or len(pending.decision.tool_calls) != 1
            or approval_required is None
            or not approval_required(pending.decision.tool_calls[0])
        ):
            raise ValueError("Expected one pending, approvable tool call.")
        return pending

    async def run(
        self,
        user_input: str,
        *,
        max_steps: int = 8,
        max_corrections: int = 0,
        timeout: float | None = None,
        deadline: float | None = None,
        cancel_event: asyncio.Event | None = None,
        token_budget: int | None = None,
        run_id: str | None = None,
        request_id: str | None = None,
        model: str | None = None,
        stream_answer: bool = False,
        tool_context_metadata: Mapping[str, object] | None = None,
        approval_required: Callable[[ToolCall], bool] | None = None,
        resume_state: AgentState | None = None,
    ) -> AgentRunResult:
        """Execute one bounded run and return all state and observability data."""
        if not user_input.strip():
            raise ValueError("user_input must not be empty")
        if max_steps < 1:
            raise ValueError("max_steps must be greater than zero")
        if (
            type(max_corrections) is not int
            or not 0 <= max_corrections <= MAX_CORRECTIONS
        ):
            raise ValueError(
                f"max_corrections must be an integer from 0 to {MAX_CORRECTIONS}"
            )
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must not be negative")
        if token_budget is not None and token_budget < 0:
            raise ValueError("token_budget must not be negative")

        pending: AgentStep | None = None
        if resume_state is None:
            state = AgentState(
                run_id=run_id or uuid.uuid4().hex,
                user_input=user_input,
                request_id=request_id,
                messages=[AgentMessage(role="user", content=user_input)],
            )
        else:
            # The caller has exclusively claimed one server-side checkpoint.
            # Preserve its transcript and charges, without mutating the snapshot.
            pending = self._validated_pending_step(
                resume_state,
                user_input,
                run_id,
                max_steps,
                approval_required,
                max_corrections,
            )
            state = replace(
                resume_state,
                request_id=request_id or resume_state.request_id,
                messages=list(resume_state.messages),
                steps=list(resume_state.steps),
            )
        resolved_run_id = state.run_id
        events: list[AgentEvent] = []
        recorder = self._create_recorder()
        self._start_recorder(
            recorder,
            resolved_run_id,
            request_id=request_id,
            model=model or getattr(self._model, "actual_model", None),
        )
        self._append_event(
            events,
            recorder=recorder,
            kind=AgentEventKind.RUN_STARTED,
            run_id=resolved_run_id,
            message=user_input,
        )
        loop = asyncio.get_running_loop()
        effective_deadline = self._resolve_deadline(loop.time(), timeout, deadline)

        try:
            first_step = pending.index if pending is not None else 1
            for step_index in range(first_step, max_steps + 1):
                stop_reason = self._check_stop(effective_deadline, cancel_event)
                if stop_reason is not None:
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=self._status_for(stop_reason),
                        stop_reason=stop_reason,
                    )

                if (
                    token_budget is not None
                    and token_budget > 0
                    and state.token_usage >= token_budget
                ):
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.STOPPED,
                        stop_reason=StopReason.TOKEN_BUDGET_EXCEEDED,
                    )

                resuming = pending is not None
                correction = (
                    pending.correction
                    if pending is not None
                    else next_correction(state.steps, max_corrections)
                )
                if isinstance(correction, StopReason):
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.STOPPED,
                        stop_reason=correction,
                    )
                self._append_event(
                    events,
                    recorder=recorder,
                    kind=AgentEventKind.STEP_STARTED,
                    run_id=resolved_run_id,
                    step_index=step_index,
                    include_result=False,
                    include_recorder=False,
                )
                try:
                    if pending is not None:
                        decision = pending.decision
                        pending = None
                    else:
                        model_state = state
                        if correction is not None:
                            self._append_event(
                                events,
                                recorder=recorder,
                                kind=AgentEventKind.CORRECTION_STARTED,
                                run_id=resolved_run_id,
                                step_index=step_index,
                                correction=correction,
                                cumulative_token_usage=state.token_usage
                                if state.usage_complete
                                else None,
                            )
                            model_state = with_feedback(state, correction)
                            # A synchronous observer may cancel at this boundary.
                            stop = self._check_stop(effective_deadline, cancel_event)
                            if stop is not None:
                                raise _RuntimeStop(stop)
                        try:
                            decision = await self._await_controlled(
                                self._model.decide(model_state),
                                effective_deadline=effective_deadline,
                                cancel_event=cancel_event,
                            )
                        except (_RuntimeStop, asyncio.CancelledError):
                            # Retain known charges without reporting them as the
                            # total for a decision whose usage never arrived.
                            state.usage_complete = False
                            raise
                except _RuntimeStop as stop:
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=self._status_for(stop.reason),
                        stop_reason=stop.reason,
                    )
                except asyncio.CancelledError as cancellation:
                    if _is_quota_renewal_cancellation(cancellation):
                        return self._finish(
                            recorder=recorder,
                            state=state,
                            events=events,
                            status=RunStatus.FAILED,
                            stop_reason=StopReason.MODEL_ERROR,
                            error=AGENT_QUOTA_FAILURE,
                        )
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.CANCELLED,
                        stop_reason=StopReason.EXTERNAL_CANCELLED,
                    )
                except QuotaExceededError:
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.FAILED,
                        stop_reason=StopReason.MODEL_ERROR,
                        error=AGENT_QUOTA_FAILURE,
                    )
                except Exception as exc:
                    state.usage_complete = False
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.FAILED,
                        stop_reason=StopReason.MODEL_ERROR,
                        error=str(exc),
                    )

                invalid_reason = self._validate_decision(decision)
                correctable_decision = False
                if invalid_reason is not None:
                    # A malformed decision must not expose or execute its payload.
                    known_usage = is_token_count(decision.token_usage)
                    correctable_decision = max_corrections > 0 and (
                        decision.token_usage is None or known_usage
                    )
                    decision = AgentDecision(
                        token_usage=decision.token_usage if known_usage else None,
                        usage_complete=known_usage and decision.usage_complete,
                    )
                if not resuming:
                    # A rejected decision still consumed its reported tokens.
                    state.token_usage += decision.token_usage or 0
                    state.usage_complete = (
                        state.usage_complete and decision.usage_complete
                    )
                    self._append_event(
                        events,
                        recorder=recorder,
                        kind=AgentEventKind.MODEL_DECISION,
                        run_id=resolved_run_id,
                        step_index=step_index,
                        decision=decision,
                        cumulative_token_usage=(
                            state.token_usage if state.usage_complete else None
                        ),
                    )
                if invalid_reason is not None and not correctable_decision:
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.FAILED,
                        stop_reason=StopReason.INVALID_DECISION,
                        error=invalid_reason,
                    )

                step = AgentStep(
                    index=step_index, decision=decision, correction=correction
                )
                if token_budget is not None and (
                    state.token_usage > token_budget
                    or (
                        correction is not None
                        and decision.tool_calls
                        and state.token_usage >= token_budget
                    )
                    or (
                        correctable_decision
                        and (
                            not decision.usage_complete
                            or decision.token_usage is None
                            or state.token_usage >= token_budget
                        )
                    )
                ):
                    state.steps.append(step)
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.STOPPED,
                        stop_reason=StopReason.TOKEN_BUDGET_EXCEEDED,
                    )

                if correctable_decision:
                    state.steps.append(step)
                    self._append_event(
                        events,
                        recorder=recorder,
                        kind=AgentEventKind.STEP_COMPLETED,
                        run_id=resolved_run_id,
                        step_index=step_index,
                        status=RunStatus.FAILED,
                        include_result=False,
                        include_recorder=False,
                    )
                    continue

                if decision.answer is not None:
                    answer = decision.answer
                    # Streaming the answer is a fresh, billable model call.
                    # Reuse the validated answer if no budget remains for it.
                    use_stream = stream_answer and (
                        token_budget is None
                        or (state.usage_complete and state.token_usage < token_budget)
                    )
                    if use_stream:
                        try:
                            # A provider may keep a context manager open across
                            # yields. Read and close it in a single task.
                            answer = await self._await_controlled(
                                self._consume_answer_stream(
                                    events=events,
                                    state=state,
                                    step_index=step_index,
                                    effective_deadline=effective_deadline,
                                    cancel_event=cancel_event,
                                ),
                                effective_deadline=effective_deadline,
                                cancel_event=cancel_event,
                            )
                        except _RuntimeStop as stop:
                            return self._finish(
                                recorder=recorder,
                                state=state,
                                events=events,
                                status=self._status_for(stop.reason),
                                stop_reason=stop.reason,
                            )
                        except asyncio.CancelledError as cancellation:
                            if _is_quota_renewal_cancellation(cancellation):
                                return self._finish(
                                    recorder=recorder,
                                    state=state,
                                    events=events,
                                    status=RunStatus.FAILED,
                                    stop_reason=StopReason.MODEL_ERROR,
                                    error=AGENT_QUOTA_FAILURE,
                                )
                            return self._finish(
                                recorder=recorder,
                                state=state,
                                events=events,
                                status=RunStatus.CANCELLED,
                                stop_reason=StopReason.EXTERNAL_CANCELLED,
                            )
                        except QuotaExceededError:
                            return self._finish(
                                recorder=recorder,
                                state=state,
                                events=events,
                                status=RunStatus.FAILED,
                                stop_reason=StopReason.MODEL_ERROR,
                                error=AGENT_QUOTA_FAILURE,
                            )
                        except Exception as exc:
                            return self._finish(
                                recorder=recorder,
                                state=state,
                                events=events,
                                status=RunStatus.FAILED,
                                stop_reason=StopReason.MODEL_ERROR,
                                error=str(exc),
                            )
                    if token_budget is not None and state.token_usage > token_budget:
                        state.steps.append(step)
                        return self._finish(
                            recorder=recorder,
                            state=state,
                            events=events,
                            status=RunStatus.STOPPED,
                            stop_reason=StopReason.TOKEN_BUDGET_EXCEEDED,
                        )
                    state.messages.append(
                        AgentMessage(role="assistant", content=answer)
                    )
                    if not use_stream:
                        self._append_event(
                            events,
                            recorder=recorder,
                            kind=AgentEventKind.ANSWER,
                            run_id=resolved_run_id,
                            step_index=step_index,
                            message=answer,
                        )
                    state.steps.append(step)
                    self._append_event(
                        events,
                        recorder=recorder,
                        kind=AgentEventKind.STEP_COMPLETED,
                        run_id=resolved_run_id,
                        step_index=step_index,
                        include_result=False,
                        include_recorder=False,
                    )
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.COMPLETED,
                        stop_reason=StopReason.DIRECT_ANSWER,
                        answer=answer,
                    )

                if (
                    token_budget is not None
                    and decision.tool_calls
                    and not decision.usage_complete
                ):
                    state.steps.append(step)
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.STOPPED,
                        stop_reason=StopReason.TOKEN_BUDGET_EXCEEDED,
                    )

                if (
                    max_corrections
                    and not resuming
                    and self._repeats_failed_call(state, decision)
                ):
                    state.steps.append(step)
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.STOPPED,
                        stop_reason=StopReason.REPEATED_TOOL_CALL,
                    )

                if (
                    not resuming
                    and approval_required is not None
                    and any(approval_required(call) for call in decision.tool_calls)
                ):
                    # A grant covers exactly one decision and one invocation.
                    # Never partially execute a mixed batch before review.
                    if len(decision.tool_calls) != 1:
                        return self._finish(
                            recorder=recorder,
                            state=state,
                            events=events,
                            status=RunStatus.FAILED,
                            stop_reason=StopReason.INVALID_DECISION,
                        )
                    state.steps.append(step)
                    stop_reason = self._check_stop(effective_deadline, cancel_event)
                    if (
                        stop_reason is None
                        and token_budget is not None
                        and state.token_usage >= token_budget
                    ):
                        stop_reason = StopReason.TOKEN_BUDGET_EXCEEDED
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=self._status_for(stop_reason)
                        if stop_reason
                        else RunStatus.WAITING_APPROVAL,
                        stop_reason=stop_reason or StopReason.APPROVAL_REQUIRED,
                    )

                tool_results: list[ToolResult] = []
                reused_calculator_result: ToolResult | None = None
                for tool_call in decision.tool_calls:
                    stop_reason = self._check_stop(effective_deadline, cancel_event)
                    if stop_reason is not None:
                        return self._finish(
                            recorder=recorder,
                            state=state,
                            events=events,
                            status=self._status_for(stop_reason),
                            stop_reason=stop_reason,
                        )
                    self._append_event(
                        events,
                        recorder=recorder,
                        kind=AgentEventKind.TOOL_STARTED,
                        run_id=resolved_run_id,
                        step_index=step_index,
                        tool_call=tool_call,
                    )
                    cached_result = (
                        None
                        if resuming
                        else self._find_cached_tool_result(state, tool_call)
                    )
                    if cached_result is not None:
                        result = replace(
                            cached_result,
                            call_id=tool_call.call_id,
                            cached=True,
                        )
                        if tool_call.name == "calculator":
                            reused_calculator_result = result
                    else:
                        try:
                            result = await self._execute_tool(
                                tool_call,
                                resolved_run_id,
                                step_index,
                                effective_deadline,
                                cancel_event,
                                request_id=state.request_id,
                                metadata=tool_context_metadata,
                            )
                        except _RuntimeStop as stop:
                            return self._finish(
                                recorder=recorder,
                                state=state,
                                events=events,
                                status=self._status_for(stop.reason),
                                stop_reason=stop.reason,
                            )
                        except asyncio.CancelledError as cancellation:
                            if _is_quota_renewal_cancellation(cancellation):
                                return self._finish(
                                    recorder=recorder,
                                    state=state,
                                    events=events,
                                    status=RunStatus.FAILED,
                                    stop_reason=StopReason.MODEL_ERROR,
                                    error=AGENT_QUOTA_FAILURE,
                                )
                            return self._finish(
                                recorder=recorder,
                                state=state,
                                events=events,
                                status=RunStatus.CANCELLED,
                                stop_reason=StopReason.EXTERNAL_CANCELLED,
                            )
                    tool_results.append(result)
                    state.messages.append(
                        AgentMessage(
                            role="tool",
                            content=result.content,
                            tool_call_id=result.call_id,
                            tool_name=result.name,
                        )
                    )
                    self._append_event(
                        events,
                        recorder=recorder,
                        kind=(
                            AgentEventKind.TOOL_COMPLETED
                            if result.succeeded
                            else AgentEventKind.TOOL_FAILED
                        ),
                        run_id=resolved_run_id,
                        step_index=step_index,
                        tool_call=tool_call,
                        tool_result=result,
                        message=result.error,
                    )

                completed_step = replace(step, tool_results=tuple(tool_results))
                if resuming:
                    state.steps[-1] = completed_step
                else:
                    state.steps.append(completed_step)
                self._append_event(
                    events,
                    recorder=recorder,
                    kind=AgentEventKind.STEP_COMPLETED,
                    run_id=resolved_run_id,
                    step_index=step_index,
                    include_result=False,
                    include_recorder=False,
                )
                if (
                    reused_calculator_result is not None
                    and all(call.name == "calculator" for call in decision.tool_calls)
                    and reused_calculator_result.succeeded
                ):
                    return self._finish(
                        recorder=recorder,
                        state=state,
                        events=events,
                        status=RunStatus.COMPLETED,
                        stop_reason=StopReason.DIRECT_ANSWER,
                        answer=reused_calculator_result.content,
                    )
            calculator_answer = self._last_calculator_result(state)
            if calculator_answer is not None:
                return self._finish(
                    recorder=recorder,
                    state=state,
                    events=events,
                    status=RunStatus.COMPLETED,
                    stop_reason=StopReason.DIRECT_ANSWER,
                    answer=calculator_answer,
                )
            return self._finish(
                recorder=recorder,
                state=state,
                events=events,
                status=RunStatus.STOPPED,
                stop_reason=StopReason.MAX_STEPS,
            )
        except QuotaExceededError:
            return self._finish(
                recorder=recorder,
                state=state,
                events=events,
                status=RunStatus.FAILED,
                stop_reason=StopReason.MODEL_ERROR,
                error=AGENT_QUOTA_FAILURE,
            )
        except asyncio.CancelledError as cancellation:
            if _is_quota_renewal_cancellation(cancellation):
                return self._finish(
                    recorder=recorder,
                    state=state,
                    events=events,
                    status=RunStatus.FAILED,
                    stop_reason=StopReason.MODEL_ERROR,
                    error=AGENT_QUOTA_FAILURE,
                )
            return self._finish(
                recorder=recorder,
                state=state,
                events=events,
                status=RunStatus.CANCELLED,
                stop_reason=StopReason.EXTERNAL_CANCELLED,
            )

    async def _consume_answer_stream(
        self,
        *,
        events: list[AgentEvent],
        state: AgentState,
        step_index: int,
        effective_deadline: float | None,
        cancel_event: asyncio.Event | None,
    ) -> str:
        stream_factory = getattr(self._model, "stream_answer", None)
        if not callable(stream_factory):
            raise RuntimeError("streaming answer is unavailable")
        stream = stream_factory(state)
        if not hasattr(stream, "__aiter__"):
            raise RuntimeError("streaming answer returned an invalid iterator")
        iterator = stream.__aiter__()
        parts: list[str] = []
        prior_complete = state.usage_complete
        state.usage_complete = False
        received_usage = False
        try:
            async for chunk in iterator:
                stop = self._check_stop(effective_deadline, cancel_event)
                if stop is not None:
                    raise _RuntimeStop(stop)
                if not isinstance(chunk, AgentAnswerChunk):
                    raise RuntimeError("streaming answer returned an invalid chunk")
                if chunk.done and not received_usage:
                    received_usage = True
                    if is_token_count(chunk.prompt_tokens) and is_token_count(
                        chunk.completion_tokens
                    ):
                        state.token_usage += (
                            chunk.prompt_tokens + chunk.completion_tokens
                        )
                        state.usage_complete = prior_complete
                if chunk.content:
                    parts.append(chunk.content)
                    self._append_event(
                        events,
                        recorder=None,
                        kind=AgentEventKind.ANSWER_DELTA,
                        run_id=state.run_id,
                        step_index=step_index,
                        message=chunk.content,
                        include_result=False,
                        include_recorder=False,
                    )
        finally:
            close = getattr(iterator, "aclose", None)
            if callable(close):
                await close()
        if not parts:
            raise RuntimeError("streaming answer returned no content")
        return "".join(parts)

    @staticmethod
    def _tool_call_fingerprint(tool_call: ToolCall) -> str:
        return json.dumps(
            {
                "name": tool_call.name,
                "arguments": dict(tool_call.arguments),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )

    def _find_cached_tool_result(
        self, state: AgentState, tool_call: ToolCall
    ) -> ToolResult | None:
        fingerprint = self._tool_call_fingerprint(tool_call)
        for step in state.steps:
            for previous_call, result in zip(
                step.decision.tool_calls, step.tool_results, strict=False
            ):
                if (
                    result.succeeded
                    and self._tool_call_fingerprint(previous_call) == fingerprint
                ):
                    return result
        return None

    def _repeats_failed_call(self, state: AgentState, decision: AgentDecision) -> bool:
        """Changing a call id or object key order does not constitute a new plan."""
        failed = {
            self._tool_call_fingerprint(call)
            for step in state.steps
            if correction_reason(step) is not None
            for call in step.decision.tool_calls
        }
        return any(
            self._tool_call_fingerprint(call) in failed for call in decision.tool_calls
        )

    @staticmethod
    def _last_calculator_result(state: AgentState) -> str | None:
        if not state.steps:
            return None
        last_step = state.steps[-1]
        if not last_step.decision.tool_calls:
            return None
        if any(call.name != "calculator" for call in last_step.decision.tool_calls):
            return None
        if len(last_step.tool_results) != len(last_step.decision.tool_calls):
            return None
        if any(not result.succeeded for result in last_step.tool_results):
            return None
        return last_step.tool_results[-1].content

    async def _execute_tool(
        self,
        tool_call: ToolCall,
        run_id: str,
        step_index: int,
        effective_deadline: float | None,
        cancel_event: asyncio.Event | None,
        request_id: str | None,
        metadata: Mapping[str, object] | None = None,
    ) -> ToolResult:
        if self._tool_executor is not None:
            remaining = self._remaining(effective_deadline)
            execution = await self._await_controlled(
                self._tool_executor.execute(
                    tool_call.name,
                    tool_call.arguments,
                    ToolContext(
                        run_id=run_id,
                        step_index=step_index,
                        request_id=request_id,
                        metadata=metadata or {},
                    ),
                    timeout_seconds=remaining,
                ),
                effective_deadline=effective_deadline,
                cancel_event=cancel_event,
            )
            return ToolResult(
                call_id=tool_call.call_id,
                name=tool_call.name,
                content=execution.output,
                succeeded=execution.succeeded,
                error=execution.error_code,
                truncated=execution.truncated,
            )

        tool = self._tools.get(tool_call.name)
        if tool is None:
            return ToolResult(
                call_id=tool_call.call_id,
                name=tool_call.name,
                content=_TOOL_NOT_FOUND_MESSAGE,
                succeeded=False,
                error="tool_not_found",
            )
        try:
            content = await self._await_controlled(
                tool.execute(
                    tool_call.arguments,
                    ToolContext(
                        run_id=run_id,
                        step_index=step_index,
                        request_id=request_id,
                        metadata=metadata or {},
                    ),
                ),
                effective_deadline=effective_deadline,
                cancel_event=cancel_event,
            )
        except (_RuntimeStop, asyncio.CancelledError):
            raise
        except Exception:
            return ToolResult(
                call_id=tool_call.call_id,
                name=tool_call.name,
                content=f"{_TOOL_FAILURE_MESSAGE} [error_code={_TOOL_EXECUTION_ERROR}]",
                succeeded=False,
                error=_TOOL_EXECUTION_ERROR,
            )
        error_code = content.error_code if isinstance(content, ToolInputError) else None
        safe_content, truncated = self._truncate_tool_output(content)
        return ToolResult(
            call_id=tool_call.call_id,
            name=tool_call.name,
            content=safe_content,
            succeeded=error_code is None,
            error=error_code,
            truncated=truncated,
        )

    def _truncate_tool_output(self, content: str) -> tuple[str, bool]:
        if len(content) <= self._tool_output_max_chars:
            return content, False
        available = self._tool_output_max_chars - len(_TOOL_OUTPUT_TRUNCATION_MARKER)
        if available <= 0:
            return _TOOL_OUTPUT_TRUNCATION_MARKER[: self._tool_output_max_chars], True
        return content[:available] + _TOOL_OUTPUT_TRUNCATION_MARKER, True

    async def _await_controlled(
        self,
        awaitable: Awaitable[_T],
        *,
        effective_deadline: float | None,
        cancel_event: asyncio.Event | None,
    ) -> _T:
        operation: asyncio.Future[_T] = asyncio.ensure_future(awaitable)
        cancel_waiter: asyncio.Task[bool] | None = None
        try:
            waiters: list[asyncio.Future[object]] = [
                cast(asyncio.Future[object], operation)
            ]
            if cancel_event is not None:
                cancel_waiter = asyncio.create_task(cancel_event.wait())
                waiters.append(cast(asyncio.Future[object], cancel_waiter))
            timeout = self._remaining(effective_deadline)
            done, _ = await asyncio.wait(
                waiters,
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise _RuntimeStop(StopReason.DEADLINE_EXCEEDED)
            if cancel_waiter is not None and cancel_waiter in done:
                raise _RuntimeStop(StopReason.EXTERNAL_CANCELLED)
            return operation.result()
        finally:
            if cancel_waiter is not None:
                cancel_waiter.cancel()
            if not operation.done():
                operation.cancel()
            if cancel_waiter is None:
                await asyncio.gather(operation, return_exceptions=True)
            else:
                await asyncio.gather(operation, cancel_waiter, return_exceptions=True)

    @staticmethod
    def _resolve_deadline(
        now: float,
        timeout: float | None,
        deadline: float | None,
    ) -> float | None:
        timeout_deadline = None if timeout is None else now + timeout
        if timeout_deadline is None:
            return deadline
        if deadline is None:
            return timeout_deadline
        return min(timeout_deadline, deadline)

    @staticmethod
    def _remaining(deadline: float | None) -> float | None:
        if deadline is None:
            return None
        return max(0.0, deadline - asyncio.get_running_loop().time())

    @staticmethod
    def _check_stop(
        deadline: float | None,
        cancel_event: asyncio.Event | None,
    ) -> StopReason | None:
        if cancel_event is not None and cancel_event.is_set():
            return StopReason.EXTERNAL_CANCELLED
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            return StopReason.DEADLINE_EXCEEDED
        return None

    @staticmethod
    def _validate_decision(decision: AgentDecision) -> str | None:
        if decision.answer is not None and decision.tool_calls:
            return "decision cannot contain both an answer and tool calls"
        if decision.answer is None and not decision.tool_calls:
            return "decision must contain an answer or at least one tool call"
        if decision.answer is not None and not decision.answer.strip():
            return "answer must not be empty"
        if decision.token_usage is not None and not is_token_count(
            decision.token_usage
        ):
            return "token_usage must be a non-negative integer"
        return None

    @staticmethod
    def _status_for(stop_reason: StopReason) -> RunStatus:
        if stop_reason is StopReason.DEADLINE_EXCEEDED:
            return RunStatus.TIMED_OUT
        if stop_reason is StopReason.EXTERNAL_CANCELLED:
            return RunStatus.CANCELLED
        if stop_reason in {StopReason.MODEL_ERROR, StopReason.INVALID_DECISION}:
            return RunStatus.FAILED
        return RunStatus.STOPPED

    def _append_event(
        self,
        events: list[AgentEvent],
        recorder: RunTraceRecorderProtocol | None,
        *,
        kind: AgentEventKind,
        run_id: str,
        step_index: int | None = None,
        message: str | None = None,
        decision: AgentDecision | None = None,
        correction: AgentCorrection | None = None,
        tool_call: ToolCall | None = None,
        tool_result: ToolResult | None = None,
        status: RunStatus | None = None,
        stop_reason: StopReason | None = None,
        cumulative_token_usage: int | None = None,
        include_result: bool = True,
        include_recorder: bool = True,
    ) -> None:
        previous = events[-1] if events else None
        occurred_at = datetime.now(UTC)
        if previous is not None and occurred_at < previous.occurred_at:
            occurred_at = previous.occurred_at
        sequence = 1 if previous is None else previous.sequence + 1
        event = AgentEvent(
            kind=kind,
            run_id=run_id,
            sequence=sequence,
            occurred_at=occurred_at,
            step_index=step_index,
            message=message,
            decision=decision,
            correction=correction,
            tool_call=tool_call,
            tool_result=tool_result,
            status=status,
            stop_reason=stop_reason,
            cumulative_token_usage=cumulative_token_usage,
        )
        events.append(event)
        self._notify_observer(event)
        if include_recorder:
            self._notify_recorder(recorder, event)

    def _notify_observer(self, event: AgentEvent) -> None:
        if self._observer is None or self._observer is self._recorder:
            return
        try:
            self._observer.observe(event)
        except Exception:
            logger.exception("Agent event observer failed")

    def _notify_recorder(
        self, recorder: RunTraceRecorderProtocol | None, event: AgentEvent
    ) -> None:
        if recorder is None:
            return
        try:
            recorder.observe(event)
        except Exception:
            logger.exception("Agent event recorder failed")

    def _create_recorder(self) -> RunTraceRecorderProtocol | None:
        if self._recorder_factory is None:
            return self._recorder
        try:
            return self._recorder_factory()
        except Exception:
            logger.exception("Agent event recorder factory failed")
            return None

    def _start_recorder(
        self,
        recorder: RunTraceRecorderProtocol | None,
        run_id: str,
        *,
        request_id: str | None,
        model: str | None,
    ) -> None:
        if recorder is None:
            return
        try:
            recorder.start(
                run_id,
                request_id=request_id,
                model=model,
                started_at=datetime.now(UTC),
            )
        except Exception:
            logger.exception("Agent event recorder start failed")

    def _notify_recorder_finish(
        self, recorder: RunTraceRecorderProtocol | None, result: AgentRunResult
    ) -> None:
        if recorder is None:
            return
        try:
            recorder.finish(result)
        except Exception:
            logger.exception("Agent event recorder finish failed")

    def _finish(
        self,
        *,
        recorder: RunTraceRecorderProtocol | None,
        state: AgentState,
        events: list[AgentEvent],
        status: RunStatus,
        stop_reason: StopReason,
        answer: str | None = None,
        error: str | None = None,
    ) -> AgentRunResult:
        self._complete_open_steps(
            recorder=recorder,
            events=events,
            run_id=state.run_id,
            # Only the persisted terminal frame may announce a pending approval.
            status=None if status is RunStatus.WAITING_APPROVAL else status,
        )
        if (
            status is RunStatus.COMPLETED
            and answer is not None
            and not any(
                event.kind
                in {
                    AgentEventKind.ANSWER,
                    AgentEventKind.ANSWER_DELTA,
                }
                for event in events
            )
        ):
            self._append_event(
                events,
                recorder=recorder,
                kind=AgentEventKind.ANSWER,
                run_id=state.run_id,
                message=answer,
            )
        self._append_event(
            events,
            recorder=recorder,
            kind=AgentEventKind.RUN_STOPPED,
            run_id=state.run_id,
            status=status,
            stop_reason=stop_reason,
            message=error,
            cumulative_token_usage=state.token_usage if state.usage_complete else None,
        )
        result_events = tuple(
            replace(event, sequence=index)
            for index, event in enumerate(
                (event for event in events if include_result_event(event)),
                start=1,
            )
        )
        result = AgentRunResult(
            run_id=state.run_id,
            status=status,
            stop_reason=stop_reason,
            answer=answer,
            state=state,
            events=result_events,
            token_usage=state.token_usage,
            error=error,
            # A decision can fail after STEP_STARTED but before a step is saved.
            last_step_index=max((e.step_index or 0 for e in events), default=0),
        )
        self._notify_recorder_finish(recorder, result)
        return result

    def _complete_open_steps(
        self,
        *,
        recorder: RunTraceRecorderProtocol | None,
        events: list[AgentEvent],
        run_id: str,
        status: RunStatus | None,
    ) -> None:
        """Close every started step before publishing the run terminal event."""
        started = {
            event.step_index
            for event in events
            if event.kind is AgentEventKind.STEP_STARTED
            and event.step_index is not None
        }
        completed = {
            event.step_index
            for event in events
            if event.kind is AgentEventKind.STEP_COMPLETED
            and event.step_index is not None
        }
        for step_index in sorted(started - completed):
            self._append_event(
                events,
                recorder=recorder,
                kind=AgentEventKind.STEP_COMPLETED,
                run_id=run_id,
                step_index=step_index,
                status=status,
                include_result=False,
                include_recorder=False,
            )


class _RuntimeStop(Exception):
    def __init__(self, reason: StopReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


def include_result_event(event: AgentEvent) -> bool:
    """Keep synchronous result events backward-compatible with the old list."""
    return event.kind not in {
        AgentEventKind.STEP_STARTED,
        AgentEventKind.STEP_COMPLETED,
    }
