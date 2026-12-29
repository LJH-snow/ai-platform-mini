"""Bounded correction in the real runtime, including its approval boundary."""

from copy import deepcopy
from dataclasses import dataclass, field

import pytest

from app.agents import (
    AgentDecision,
    AgentEventKind,
    AgentRuntime,
    AgentState,
    RunStatus,
    StopReason,
    ToolCall,
)
from app.tools import CalculatorTool, ToolExecutor, ToolRegistry


@dataclass
class Script:
    decisions: list[AgentDecision]
    seen: list[AgentState] = field(default_factory=list)

    async def decide(self, state: AgentState) -> AgentDecision:
        self.seen.append(deepcopy(state))
        return self.decisions.pop(0)


def calculate(
    expression: str, *, call_id: str = "calc", tokens: int = 4
) -> AgentDecision:
    return AgentDecision(
        tool_calls=(ToolCall(call_id, "calculator", {"expression": expression}),),
        token_usage=tokens,
    )


def runtime(script: Script) -> AgentRuntime:
    return AgentRuntime(
        script, tool_executor=ToolExecutor(ToolRegistry([CalculatorTool()]))
    )


@pytest.mark.parametrize("expression", ["6 × 7", "1 / 0"])
@pytest.mark.parametrize("use_executor", [True, False])
async def test_calculation_errors_are_never_successes_or_cached_answers(
    expression: str,
    use_executor: bool,
) -> None:
    script = Script([calculate(expression), calculate(expression, call_id="again")])
    agent = (
        runtime(script)
        if use_executor
        else AgentRuntime(script, tools={"calculator": CalculatorTool()})
    )
    result = await agent.run("calculate", max_steps=2)
    assert result.status == RunStatus.STOPPED
    assert result.stop_reason == StopReason.MAX_STEPS
    assert result.answer is None
    assert [event.kind for event in result.events].count(
        AgentEventKind.TOOL_FAILED
    ) == 2
    for step in result.state.steps:
        tool = step.tool_results[0]
        assert not tool.succeeded and not tool.cached
        assert tool.error == "invalid_calculation"


async def test_executor_rejects_invalid_calculation_before_truncation() -> None:
    from app.tools import ToolContext, ToolExecutionStatus

    executor = ToolExecutor(ToolRegistry([CalculatorTool()]), output_max_chars=1)
    outcome = await executor.execute(
        "calculator", {"expression": "1/0"}, ToolContext("run", 1)
    )
    assert outcome.status == ToolExecutionStatus.INVALID_ARGUMENTS
    assert outcome.error_code == "invalid_calculation"


async def test_correction_replans_in_the_same_run_with_one_time_feedback() -> None:
    script = Script(
        [
            calculate("6 × 7"),
            calculate("6 * 7", call_id="fixed", tokens=5),
            AgentDecision(answer="42", token_usage=3),
        ]
    )
    result = await runtime(script).run(
        "Calculate six times seven", max_corrections=1, max_steps=3, token_budget=12
    )
    assert result.status is RunStatus.COMPLETED
    assert result.answer == "42" and result.token_usage == 12
    assert [state.run_id for state in script.seen] == [result.run_id] * 3
    assert [state.token_usage for state in script.seen] == [0, 4, 9]
    assert script.seen[1].messages[-1].role == "feedback"
    assert "calculator" in script.seen[1].messages[-1].content.lower()
    assert not any(message.role == "feedback" for message in script.seen[2].messages)
    assert not any(message.role == "feedback" for message in result.state.messages)
    assert [step.index for step in result.state.steps] == [1, 2, 3]
    fixes = [e for e in result.events if e.kind == "correction_started"]
    assert len(fixes) == 1 and fixes[0].step_index == 2
    assert fixes[0].correction is not None
    assert fixes[0].correction.reason == "invalid_calculation"
    assert fixes[0].correction.attempt == fixes[0].correction.limit == 1
    assert fixes[0].cumulative_token_usage == 4
    assert fixes[0].message is None
    assert result.events[-1].kind == AgentEventKind.RUN_STOPPED


@pytest.mark.parametrize(
    ("decision", "reason"),
    [
        (AgentDecision(token_usage=3), "invalid_decision"),
        (AgentDecision(answer="  ", token_usage=3), "invalid_decision"),
        (
            AgentDecision(
                tool_calls=(ToolCall("id", "calculator", {"x": 2}),), token_usage=3
            ),
            "invalid_tool_arguments",
        ),
        (
            AgentDecision(tool_calls=(ToolCall("id", "unknown", {}),), token_usage=3),
            "tool_not_found",
        ),
    ],
)
async def test_recoverable_faults_get_a_new_decision(
    decision: AgentDecision, reason: str
) -> None:
    script = Script([decision, AgentDecision(answer="corrected", token_usage=2)])
    result = await runtime(script).run("test", max_corrections=1)
    assert result.status == RunStatus.COMPLETED
    assert result.answer == "corrected" and result.token_usage == 5
    assert len(script.seen) == 2
    assert script.seen[1].messages[-1].role == "feedback"
    assert [e.correction.reason for e in result.events if e.correction] == [reason]


async def test_changing_only_call_id_does_not_reexecute_failed_work() -> None:
    script = Script(
        [
            calculate("3 / 0"),
            calculate("3 / 0", call_id="renamed"),
            AgentDecision(answer="made up"),
        ]
    )
    result = await runtime(script).run("test", max_corrections=3)
    assert result.status == RunStatus.STOPPED
    assert result.stop_reason == "repeated_tool_call"
    assert result.answer is None and result.token_usage == 8
    assert len(script.seen) == 2
    assert sum(e.kind == AgentEventKind.TOOL_STARTED for e in result.events) == 1
    assert len(result.state.steps) == 2
    assert not result.state.steps[-1].tool_results


@pytest.mark.parametrize(
    ("reported", "limit", "charged", "total"),
    [(2, 0, 6, 6), (None, 0, 4, None), (-1, 0, 4, None), (-1, 2, 4, None)],
)
async def test_rejected_decision_never_rolls_back_reported_usage(
    reported: int | None, limit: int, charged: int, total: int | None
) -> None:
    script = Script([calculate("6 * 7"), AgentDecision(token_usage=reported)])
    result = await runtime(script).run("test", max_corrections=limit)
    assert result.stop_reason == StopReason.INVALID_DECISION
    assert result.answer is None and result.token_usage == charged
    assert not any(event.correction for event in result.events)
    decisions = [e for e in result.events if e.kind == AgentEventKind.MODEL_DECISION]
    assert [e.cumulative_token_usage for e in decisions] == [4, total]
    assert result.events[-1].cumulative_token_usage == total


async def test_multiple_distinct_failures_share_the_same_ceiling() -> None:
    script = Script(
        [
            AgentDecision(token_usage=1),
            calculate("3 / 0"),
            calculate("7 × 5"),
            AgentDecision(answer="must not run"),
        ]
    )
    result = await runtime(script).run("test", max_corrections=2, max_steps=8)
    assert result.status == RunStatus.STOPPED
    assert result.stop_reason == "correction_limit_reached"
    assert result.answer is None and result.token_usage == 9
    assert len(script.seen) == 3
    assert [e.correction.attempt for e in result.events if e.correction] == [1, 2]


@pytest.mark.parametrize(
    ("decision", "steps", "budget", "reason"),
    [
        (AgentDecision(token_usage=2), 1, 12, StopReason.MAX_STEPS),
        (calculate("1 / 0"), 1, 8, StopReason.MAX_STEPS),
        (AgentDecision(token_usage=3), 4, 3, StopReason.TOKEN_BUDGET_EXCEEDED),
        (AgentDecision(usage_complete=False), 4, 20, StopReason.TOKEN_BUDGET_EXCEEDED),
        (calculate("1 / 0"), 2, 4, StopReason.TOKEN_BUDGET_EXCEEDED),
    ],
)
async def test_no_unused_budget_means_no_correction(
    decision: AgentDecision, steps: int, budget: int, reason: StopReason
) -> None:
    script = Script([decision, AgentDecision(answer="must not run")])
    result = await runtime(script).run(
        "test", max_steps=steps, token_budget=budget, max_corrections=2
    )
    assert result.stop_reason == reason
    assert result.status == RunStatus.STOPPED
    assert len(script.seen) == 1
    assert not any(e.kind == "correction_started" for e in result.events)


@pytest.mark.parametrize("limit", [-1, 4, True, 1.5])
async def test_runtime_refuses_invalid_limits(limit: int) -> None:
    script = Script([AgentDecision(answer="unused")])
    with pytest.raises(ValueError, match="max_corrections"):
        await runtime(script).run("test", max_corrections=limit)
    assert not script.seen


async def test_corrections_stop_on_permissions_without_risk_escalation() -> None:
    from app.tools import CodeExecutorTool

    call = ToolCall("restricted", "code_executor", {"code": "2+3"})
    script = Script(
        [
            AgentDecision(tool_calls=(call,), token_usage=2),
            AgentDecision(answer="should not run"),
        ]
    )
    agent = AgentRuntime(
        script, tool_executor=ToolExecutor(ToolRegistry([CodeExecutorTool()]))
    )
    result = await agent.run("test", max_corrections=2)
    assert result.stop_reason == "tool_failed"
    assert len(script.seen) == 1
    assert result.state.steps[0].tool_results[0].error == "tool_permission_denied"
    assert not any(e.kind == "correction_started" for e in result.events)


async def test_replanned_risky_tool_waits_for_approval_and_keeps_correction_count() -> (
    None
):
    from app.tools import CodeExecutorTool, RiskLevel

    call = ToolCall("one", "code_executor", {"code": "2+3"})
    script = Script(
        [
            AgentDecision(token_usage=1),
            AgentDecision(tool_calls=(call,), token_usage=2),
            AgentDecision(token_usage=3),
            AgentDecision(answer="should not run"),
        ]
    )
    registry = ToolRegistry([CodeExecutorTool()])
    agent = AgentRuntime(
        script, tool_executor=ToolExecutor(registry, max_risk_level=RiskLevel.HIGH)
    )

    def review(call: ToolCall) -> bool:
        return call.name == "code_executor"

    paused = await agent.run("test", max_corrections=1, approval_required=review)
    assert paused.status == RunStatus.WAITING_APPROVAL
    assert paused.token_usage == 3
    assert not any(e.kind == AgentEventKind.TOOL_STARTED for e in paused.events)
    resumed = await agent.run(
        "test", max_corrections=1, approval_required=review, resume_state=paused.state
    )
    assert resumed.run_id == paused.run_id
    assert resumed.stop_reason == "correction_limit_reached"
    assert resumed.token_usage == 6
    assert len(script.seen) == 3
    assert sum(e.kind == AgentEventKind.TOOL_STARTED for e in resumed.events) == 1
    assert not any(e.kind == "correction_started" for e in resumed.events)


async def test_cancel_at_correction_boundary_stops_before_another_provider_call() -> (
    None
):
    import asyncio

    from app.agents.models import AgentEvent

    cancelled = asyncio.Event()

    class CancelOnCorrection:
        def observe(self, event: AgentEvent) -> None:
            if event.kind == "correction_started":
                cancelled.set()

    script = Script([AgentDecision(token_usage=1), AgentDecision(answer="unused")])
    result = await AgentRuntime(script, observer=CancelOnCorrection()).run(
        "test", max_corrections=1, cancel_event=cancelled
    )
    assert result.status == RunStatus.CANCELLED
    assert len(script.seen) == 1
    assert result.token_usage == 1


@pytest.mark.parametrize("should_cancel", [True, False])
async def test_inflight_correction_honors_timeout_and_cancellation(
    should_cancel: bool,
) -> None:
    import asyncio

    cancelled = asyncio.Event()
    started = asyncio.Event()
    finished = asyncio.Event()

    class SlowCorrection:
        async def decide(self, state: AgentState) -> AgentDecision:
            if not state.steps:
                return AgentDecision(token_usage=1)
            started.set()
            try:
                await asyncio.Future()
                raise AssertionError
            finally:
                finished.set()

    task = asyncio.create_task(
        AgentRuntime(SlowCorrection()).run(
            "test",
            max_corrections=3,
            cancel_event=cancelled,
            timeout=2 if should_cancel else 0.1,
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    if should_cancel:
        cancelled.set()
    result = await asyncio.wait_for(task, timeout=2)
    assert finished.is_set()
    assert result.status == (
        RunStatus.CANCELLED if should_cancel else RunStatus.TIMED_OUT
    )
    assert sum(e.kind == "correction_started" for e in result.events) == 1
    assert sum(e.kind == AgentEventKind.RUN_STOPPED for e in result.events) == 1
    assert result.token_usage == 1
    assert result.events[-1].cumulative_token_usage is None


@pytest.mark.parametrize(
    "query_error", ["no_relevant_context", "knowledge_base_empty", "embedding_failed"]
)
async def test_search_replanning_only_for_a_query_miss(query_error: str) -> None:
    import json
    from collections.abc import Mapping

    from app.tools import ToolContext

    calls: list[str] = []

    class Search:
        async def execute(
            self, arguments: Mapping[str, object], context: ToolContext
        ) -> str:
            calls.append(str(arguments["query"]))
            if len(calls) == 1:
                return json.dumps(
                    {"ok": False, "error_code": query_error, "results": []}
                )
            return json.dumps({"ok": True, "results": [{"document_id": "policy"}]})

    def search(query: str) -> AgentDecision:
        return AgentDecision(
            tool_calls=(ToolCall(query, "knowledge_search", {"query": query}),),
            token_usage=2,
        )

    rephrase = query_error == "no_relevant_context"
    decisions = [search("missing-term")]
    if rephrase:
        decisions.append(search("other-term"))
    script = Script([*decisions, AgentDecision(answer="done", token_usage=1)])
    result = await AgentRuntime(script, tools={"knowledge_search": Search()}).run(
        "test", max_corrections=1, token_budget=20
    )
    assert result.status == RunStatus.COMPLETED
    fixes = [e.correction for e in result.events if e.correction is not None]
    if rephrase:
        assert [c.reason for c in fixes] == ["no_relevant_context"]
        assert calls == ["missing-term", "other-term"]
        assert "missing-term" not in script.seen[1].messages[-1].content
    else:
        assert not fixes and calls == ["missing-term"]


async def test_runtime_fails_closed_on_an_ambiguous_tool_failure() -> None:
    from collections.abc import Mapping

    from app.tools import ToolContext

    class Unavailable:
        calls: int = 0

        async def execute(
            self, arguments: Mapping[str, object], context: ToolContext
        ) -> str:
            self.calls += 1
            raise TimeoutError("private fault")

    tool = Unavailable()
    first = AgentDecision(tool_calls=(ToolCall("one", "service"),), token_usage=1)
    script = Script([first, first])
    result = await AgentRuntime(script, tools={"service": tool}).run(
        "test", max_corrections=3
    )
    assert result.stop_reason == "tool_failed"
    assert len(script.seen) == tool.calls == 1
    assert not any(e.correction for e in result.events)


async def test_no_correction_on_provider_failure_or_unknown_usage() -> None:
    class BadProvider:
        calls: int = 0

        async def decide(self, state: AgentState) -> AgentDecision:
            self.calls += 1
            raise TimeoutError("secret data")

    model = BadProvider()
    result = await AgentRuntime(model).run("test", max_corrections=2)
    assert result.stop_reason == StopReason.MODEL_ERROR
    assert model.calls == 1
    assert not any(e.correction for e in result.events)


async def test_trace_records_the_reason_without_copying_the_correction_prompt() -> None:
    import json

    from app.runs.recorder import InMemoryRunTraceRecorder

    recorder = InMemoryRunTraceRecorder()
    agent = AgentRuntime(
        Script(
            [AgentDecision(token_usage=5), AgentDecision(answer="ok", token_usage=1)]
        ),
        recorder=recorder,
    )
    await agent.run("PRIVATE_INPUT", max_corrections=1, token_budget=6)
    trace = recorder.snapshot()
    assert trace is not None
    attempts = [event for event in trace.events if event.kind == "correction_started"]
    assert len(attempts) == 1
    assert attempts[0].message_summary == "invalid_decision (1/1)"
    assert attempts[0].step_index == 2
    decisions = [
        event.decision_type for event in trace.events if event.kind == "model_decision"
    ]
    assert decisions == ["invalid", "answer"]
    data = json.dumps(trace.to_dict())
    assert "PRIVATE_INPUT" not in data and "Return one valid" not in data


@pytest.mark.parametrize(
    ("budget", "total", "answer", "terminal"),
    [
        (7, 7, "verified", RunStatus.COMPLETED),
        (11, 11, "streamed", RunStatus.COMPLETED),
        (10, 11, None, RunStatus.STOPPED),
        (20, None, "streamed", RunStatus.COMPLETED),
    ],
)
async def test_streaming_correction_obeys_total_usage_and_skips_extra_call_at_limit(
    budget: int,
    total: int | None,
    answer: str | None,
    terminal: RunStatus,
) -> None:
    from collections.abc import AsyncIterator

    from app.agents import AgentAnswerChunk

    class Streaming(Script):
        streamed: bool = False

        async def stream_answer(
            self, state: AgentState
        ) -> AsyncIterator[AgentAnswerChunk]:
            self.streamed = True
            yield AgentAnswerChunk(content="streamed")
            yield AgentAnswerChunk(
                content="",
                done=True,
                prompt_tokens=3,
                completion_tokens=1 if total is not None else None,
            )

    script = Streaming(
        [AgentDecision(token_usage=3), AgentDecision(answer="verified", token_usage=4)]
    )
    result = await runtime(script).run(
        "test", max_corrections=1, token_budget=budget, stream_answer=True
    )
    assert result.answer == answer
    assert result.status == terminal
    assert script.streamed == (budget > 7)
    assert result.events[-1].cumulative_token_usage == total
    if terminal == RunStatus.STOPPED:
        assert result.stop_reason == StopReason.TOKEN_BUDGET_EXCEEDED
        assert not any(e.kind == AgentEventKind.ANSWER for e in result.events)


async def test_corrected_answer_chunks_and_cleanup_share_one_async_context() -> None:
    from collections.abc import AsyncIterator
    from contextvars import ContextVar

    from app.agents import AgentAnswerChunk

    active: ContextVar[str] = ContextVar("test_span", default="outside")
    observed: list[str] = []

    class Streaming(Script):
        async def stream_answer(
            self, state: AgentState
        ) -> AsyncIterator[AgentAnswerChunk]:
            token = active.set(state.run_id)
            try:
                yield AgentAnswerChunk(content="four")
                observed.append(active.get())
                yield AgentAnswerChunk(
                    content="ty-two", done=True, prompt_tokens=1, completion_tokens=2
                )
            finally:
                active.reset(token)

    script = Streaming(
        [AgentDecision(token_usage=1), AgentDecision(answer="ok", token_usage=1)]
    )
    result = await runtime(script).run("test", max_corrections=1, stream_answer=True)
    assert result.status == RunStatus.COMPLETED
    assert observed == [result.run_id]
    assert active.get() == "outside"
