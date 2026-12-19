"""A completed tool transport can still carry a business-level failure."""

import pytest

from app.agents.models import (
    AgentDecision,
    AgentRunResult,
    AgentState,
    AgentStep,
    RunStatus,
    StopReason,
    ToolCall,
    ToolResult,
)
from app.evals.prompt_comparison import _score
from app.schemas.prompt_comparison import EvaluationCase
from app.services.agent_service import AgentRunOutcome


@pytest.mark.parametrize(
    ("tool", "content", "expected"),
    [
        (
            "knowledge_search",
            '{"ok":false,"results":[],"error_code":"knowledge_base_empty"}',
            False,
        ),
        ("knowledge_search", '{"ok":true,"results":[]}', False),
        ("knowledge_search", '{"ok":true,"results":[{"document_id":"doc"}]}', True),
        ("knowledge_search", "private malformed payload", False),
        ("calculator", "Calculator error: division by zero.", False),
        ("calculator", "42", True),
    ],
)
def test_tool_checks_require_successful_results(
    tool: str, content: str, expected: bool
) -> None:
    decision = AgentDecision(tool_calls=(ToolCall("id", tool),))
    step = AgentStep(1, decision, (ToolResult("id", tool, content, True),))
    state = AgentState("run", "question", steps=[step])
    result = AgentRunResult(
        "run", RunStatus.COMPLETED, StopReason.DIRECT_ANSWER, "answer", state, (), 10
    )
    outcome = AgentRunOutcome(result, "model", 7, 3, False)
    case = EvaluationCase(message="question", expected_tool_calls=[tool])
    scored = _score(case, outcome, (tool,), 1.0)
    assert scored.tools_matched is expected
    assert scored.passed is expected
    assert content not in (scored.reason or "")
