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
