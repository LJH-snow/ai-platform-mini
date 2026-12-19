"""Runtime contracts for suspending and resuming one approved tool call."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

import pytest

from app.agents import (
    AgentDecision,
    AgentEvent,
    AgentEventKind,
    AgentMessage,
    AgentRuntime,
    AgentState,
    AgentStep,
    RunStatus,
    StopReason,
    ToolCall,
    ToolContext,
    ToolResult,
)
from app.tools import CalculatorTool, RiskLevel, ToolExecutor, ToolRegistry


@dataclass
class _Counter:
    risk_level: RiskLevel = RiskLevel.HIGH
    required_permissions: tuple[str, ...] = ()
    name: str = "increment"
    description: str = "Add the amount to the current value."
    input_schema: Mapping[str, object] = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {"amount": {"type": "integer"}},
            "required": ["amount"],
            "additionalProperties": False,
        }
    )
    output_schema: Mapping[str, object] = field(
        default_factory=lambda: {"type": "string"}
    )
    value: int = 0

    async def execute(
        self, arguments: Mapping[str, object], context: ToolContext
    ) -> str:
        amount = arguments["amount"]
        assert isinstance(amount, int)
        self.value += amount
        return str(self.value)


@dataclass
class _Model:
    decisions: list[AgentDecision]
    seen: list[tuple[str, ...]] = field(default_factory=list)

    async def decide(self, state: AgentState) -> AgentDecision:
        self.seen.append(tuple(message.content for message in state.messages))
        return self.decisions.pop(0)


@dataclass
class _Observer:
    events: list[AgentEvent] = field(default_factory=list)

    def observe(self, event: AgentEvent) -> None:
        self.events.append(event)


def _requires_approval(call: ToolCall) -> bool:
    return call.name == "increment"


def _increment(call_id: str = "once") -> AgentDecision:
    return AgentDecision(
        tool_calls=(ToolCall(call_id, "increment", {"amount": 3}),), token_usage=5
    )


def _pending() -> AgentState:
    return AgentState(
        "same-run",
        "count",
        messages=[AgentMessage("user", "count")],
        steps=[AgentStep(1, _increment())],
        token_usage=5,
        request_id="old",
    )


def _runtime(
    tool: _Counter, model: _Model, observer: _Observer | None = None
) -> AgentRuntime:
    # The executor could run the tool. The runtime must still enforce the gate.
    executor = ToolExecutor(
        ToolRegistry([tool, CalculatorTool()]), max_risk_level=RiskLevel.HIGH
    )
    return AgentRuntime(model, tool_executor=executor, observer=observer)


@pytest.mark.parametrize("risk", [RiskLevel.MEDIUM, RiskLevel.HIGH])
async def test_only_permitted_schema_valid_elevated_calls_are_approvable(
    risk: RiskLevel,
) -> None:
    tool = _Counter(risk, ("write",))
    registry = ToolRegistry([tool, CalculatorTool()])
    denied = ToolExecutor(registry)
    allowed = ToolExecutor(registry, granted_permissions=frozenset({"write"}))
    args = {"amount": 3}
    assert not denied.requires_approval("increment", args)
    assert not allowed.requires_approval("unknown", args)
    assert not allowed.requires_approval("increment", {"amount": "three"})
    assert not allowed.requires_approval("increment", {})
    assert not allowed.requires_approval("calculator", {"expression": "2+1"})
    assert allowed.requires_approval("increment", args)
    result = await allowed.execute("increment", args, ToolContext("id", 1))
    assert result.error_code == "tool_permission_denied"
    assert tool.value == 0


async def test_resume_does_not_replay_or_recharge_previous_steps() -> None:
    tool = _Counter()
    low = AgentDecision(
        tool_calls=(ToolCall("calc", "calculator", {"expression": "2+2"}),),
        token_usage=2,
    )
    model = _Model([low, _increment(), AgentDecision(answer="done", token_usage=1)])
    observer = _Observer()
    runtime = _runtime(tool, model, observer)
    pending = await runtime.run(
        "count", max_steps=3, token_budget=8, approval_required=_requires_approval
    )
    assert pending.status is RunStatus.WAITING_APPROVAL
    assert pending.stop_reason is StopReason.APPROVAL_REQUIRED
    assert pending.token_usage == 7
    assert pending.state.steps[1] == AgentStep(2, _increment())
    assert [m.content for m in pending.state.messages] == ["count", "4"]
    assert pending.answer is None and tool.value == 0
    assert observer.events[-1].kind is AgentEventKind.RUN_STOPPED
    assert observer.events[-1].status is RunStatus.WAITING_APPROVAL
    assert all(
        e.tool_call is None or e.tool_call.name != "increment" for e in observer.events
    )

    result = await runtime.run(
        "count",
        max_steps=3,
        token_budget=8,
        resume_state=pending.state,
        approval_required=_requires_approval,
        request_id="new-request",
    )
    assert result.run_id == pending.run_id
    assert result.state.request_id == "new-request"
    assert result.status is RunStatus.COMPLETED
    assert result.answer == "done" and result.token_usage == 8
    assert [step.index for step in result.state.steps] == [1, 2, 3]
    assert model.seen == [("count",), ("count", "4"), ("count", "4", "3")]
    assert tool.value == 3
    assert pending.state.steps[1].tool_results == ()
    assert len(pending.state.messages) == 2
    assert [
        (event.step_index, event.cumulative_token_usage)
        for event in result.events
        if event.kind is AgentEventKind.MODEL_DECISION
    ] == [(3, 8)]


async def test_same_tool_same_arguments_always_require_new_approval() -> None:
    tool = _Counter()
    model = _Model([_increment("again"), AgentDecision(answer="done")])
    runtime = _runtime(tool, model)
    again = await runtime.run(
        "count", resume_state=_pending(), approval_required=_requires_approval
    )
    assert again.status is RunStatus.WAITING_APPROVAL
    assert tool.value == 3
    assert again.state.steps[-1].decision == _increment("again")
    assert again.token_usage == 10

    final = await runtime.run(
        "count", resume_state=again.state, approval_required=_requires_approval
    )
    assert final.answer == "done"
    assert tool.value == 6
    assert not final.state.steps[1].tool_results[0].cached
    assert model.seen[-1] == ("count", "3", "6")


async def test_low_risk_calculator_cache_still_works_with_a_gate() -> None:
    calc = AgentDecision(
        tool_calls=(ToolCall("sum", "calculator", {"expression": "2+2"}),)
    )
    result = await _runtime(_Counter(), _Model([calc, calc])).run(
        "count", approval_required=_requires_approval
    )
    assert result.answer == "4"
    assert result.state.steps[1].tool_results[0].cached


async def test_mixed_batch_rejected_before_executing_any_tool() -> None:
    call = ToolCall("sum", "calculator", {"expression": "2+2"})
    risky = _increment().tool_calls[0]
    tool = _Counter()
    model = _Model([AgentDecision(tool_calls=(call, risky))])
    result = await _runtime(tool, model).run(
        "count", approval_required=_requires_approval
    )
    assert result.stop_reason is StopReason.INVALID_DECISION
    assert not any(event.tool_call for event in result.events)
    assert tool.value == 0


@pytest.mark.parametrize("budget", [4, 5])
async def test_no_approval_is_opened_when_there_is_no_budget_left(budget: int) -> None:
    tool = _Counter()
    result = await _runtime(tool, _Model([_increment()])).run(
        "count", approval_required=_requires_approval, token_budget=budget
    )
    assert result.stop_reason is StopReason.TOKEN_BUDGET_EXCEEDED
    assert tool.value == 0


async def test_last_approved_step_can_execute_without_resetting_step_limit() -> None:
    tool = _Counter()
    model = _Model([AgentDecision(answer="must not run")])
    result = await _runtime(tool, model).run(
        "count",
        resume_state=_pending(),
        approval_required=_requires_approval,
        max_steps=1,
    )
    assert result.stop_reason is StopReason.MAX_STEPS
    assert result.token_usage == 5
    assert model.seen == [] and tool.value == 3
    assert result.state.steps[0].tool_results[0].content == "3"


@pytest.mark.parametrize("reason", ["cancel", "timeout", "budget"])
async def test_resume_honors_stop_conditions_before_any_side_effect(
    reason: str,
) -> None:
    tool = _Counter()
    cancel = asyncio.Event()
    if reason == "cancel":
        cancel.set()
    result = await _runtime(tool, _Model([])).run(
        "count",
        resume_state=_pending(),
        approval_required=_requires_approval,
        timeout=0 if reason == "timeout" else 60,
        cancel_event=cancel,
        token_budget=5 if reason == "budget" else 10,
    )
    assert (
        result.stop_reason
        is {
            "cancel": StopReason.EXTERNAL_CANCELLED,
            "timeout": StopReason.DEADLINE_EXCEEDED,
            "budget": StopReason.TOKEN_BUDGET_EXCEEDED,
        }[reason]
    )
    assert tool.value == 0
    assert result.state.steps == _pending().steps


@pytest.mark.parametrize(
    "problem",
    [
        "empty",
        "answered",
        "executed",
        "batch",
        "input",
        "id",
        "step",
        "permission",
        "cost",
        "incomplete",
        "partial",
    ],
)
async def test_invalid_checkpoint_is_never_executed(problem: str) -> None:
    state = _pending()
    first = state.steps[0]
    if problem == "empty":
        state.steps.clear()
    elif problem == "answered":
        state.steps[0] = AgentStep(1, AgentDecision(answer="done"))
    elif problem == "executed":
        prior = ToolResult("once", "increment", "3", True)
        state.steps[0] = replace(first, tool_results=(prior,))
    elif problem == "batch":
        state.steps[0] = AgentStep(
            1, AgentDecision(tool_calls=first.decision.tool_calls * 2)
        )
    elif problem == "cost":
        state.token_usage = 0
    elif problem == "incomplete":
        state.steps[0] = AgentStep(1, replace(first.decision, usage_complete=False))
    elif problem == "partial":
        state.steps.append(AgentStep(2, _increment("two")))
        state.token_usage = 10
    elif problem == "step":
        state.steps[0] = replace(first, index=99)
    tool = _Counter()
    with pytest.raises(ValueError):
        await _runtime(tool, _Model([])).run(
            "different" if problem == "input" else "count",
            run_id="another" if problem == "id" else None,
            resume_state=state,
            approval_required=(lambda _: False)
            if problem == "permission"
            else _requires_approval,
        )
    assert tool.value == 0


async def test_cancelled_decision_does_not_create_a_pending_approval() -> None:
    cancellation = asyncio.Event()

    class CancelOnDecision(_Observer):
        def observe(self, event: AgentEvent) -> None:
            if event.kind is AgentEventKind.MODEL_DECISION:
                cancellation.set()

    result = await _runtime(_Counter(), _Model([_increment()]), CancelOnDecision()).run(
        "count", approval_required=_requires_approval, cancel_event=cancellation
    )
    assert result.status is RunStatus.CANCELLED
    assert result.token_usage == 5
