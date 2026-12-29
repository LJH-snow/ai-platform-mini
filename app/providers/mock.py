import asyncio
from collections.abc import AsyncIterator
from typing import Any

_AGENT_PROTOCOL_MARKER = "decision model"
_MOCK_FINAL_ANSWER = "这是 Mock Provider 的最终回答。"
_MOCK_CHAT_TEXT = "Hello from Mock Provider"
_CORRECTION_TASK = "user: 演示自动纠错"
_CORRECTION_ANSWER = "已修正计算式，6 × 7 = 42。"
_CORRECTION_FAILED = "计算式无效，未得到结果。"


def _agent_state(payload: dict[str, object]) -> str:
    messages = payload.get("messages")
    if (
        not isinstance(messages, list)
        or not messages
        or not isinstance(messages[-1], dict)
    ):
        return ""
    text = str(messages[-1].get("content", ""))
    state = text.rpartition("Agent state:\n")[2]
    return state.partition("\n\nWrite the final answer")[0]


def _demo_decision(state: str) -> str:
    """Use fixed tool inputs and wait for a real tool result before answering."""
    if state == "user: 演示人工审批":
        return (
            '{"type":"tool_call","call_id":"demo-calculation",'
            '"name":"code_executor","arguments":{"code":"sum([2, 3, 5])"}}'
        )
    if state == "user: 演示人工审批\ntool: 10":
        return '{"type":"final_answer","answer":"已执行获批计算，结果为 10。"}'
    if state == _CORRECTION_TASK:
        return (
            '{"type":"tool_call","call_id":"demo-original",'
            '"name":"calculator","arguments":{"expression":"6 × 7"}}'
        )
    answer = _MOCK_FINAL_ANSWER
    if state.startswith(_CORRECTION_TASK + "\ntool:"):
        if "\nfeedback:" in state:
            return (
                '{"type":"tool_call","call_id":"demo-corrected",'
                '"name":"calculator","arguments":{"expression":"6 * 7"}}'
            )
        answer = (
            _CORRECTION_ANSWER if state.endswith("\ntool: 42") else _CORRECTION_FAILED
        )
    return f'{{"type":"final_answer","answer":"{answer}"}}'


class MockProvider:
    """Deterministic LLM stand-in for tests and E2E.

    Routing anchors on the "decision model" substring of the built-in Agent
    protocol prompt (app/prompts/builtins.py).  If that wording ever changes,
    the Agent path here silently degrades to plain text — the E2E gate keeps
    CI red in that case, but keep the marker in sync with builtins.py.


        Routes on the Agent protocol marker: prompts containing
        "decision model" get a valid JSON Agent decision (final answer);
        everything else (plain chat, workflow report generation) gets the
        fixed chat text.  Streaming mirrors the same routing.
    """

    def __init__(self, default_model: str = "mock-model") -> None:
        self._default_model = default_model

    @property
    def default_model(self) -> str:
        return self._default_model

    async def chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        content = _MOCK_CHAT_TEXT
        if self._is_agent_decision(payload):
            state = _agent_state(payload)
            # Give operators a cancellable provider call for the queue demo.
            if state == "user: 演示后台任务":
                await asyncio.sleep(12)
            content = _demo_decision(state)
        return {
            "model": payload.get("model", self._default_model),
            "created_at": "2026-08-02T00:00:00Z",
            "message": {
                "role": "assistant",
                "content": content,
            },
            "done": True,
            "done_reason": "stop",
            # Deterministic token counts keep the Agent usage pipeline
            # complete (missing counts would flag tool-call decisions as
            # budget-incomplete and stop the run).
            "prompt_eval_count": 10,
            "eval_count": 5,
        }

    async def chat_stream(
        self, payload: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        if self._is_agent_decision(payload):
            state = _agent_state(payload)
            if state.startswith(_CORRECTION_TASK + "\ntool:"):
                tokens = [
                    _CORRECTION_ANSWER
                    if state.endswith("\ntool: 42")
                    else _CORRECTION_FAILED
                ]
            else:
                tokens = [_MOCK_FINAL_ANSWER]
        else:
            tokens = ["Hello ", "from ", "Mock ", "Provider"]
        for token in tokens:
            yield {
                "model": payload.get("model", self._default_model),
                "created_at": "2026-08-02T00:00:00Z",
                "message": {
                    "role": "assistant",
                    "content": token,
                },
                "done": False,
            }
        yield {
            "model": payload.get("model", self._default_model),
            "created_at": "2026-08-02T00:00:00Z",
            "message": {
                "role": "assistant",
                "content": "",
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 10,
            "eval_count": 5,
        }

    @staticmethod
    def _is_agent_decision(payload: dict[str, Any]) -> bool:
        messages = payload.get("messages", [])
        if not isinstance(messages, list):
            return False
        return any(
            isinstance(message, dict)
            and message.get("role") == "system"
            and _AGENT_PROTOCOL_MARKER in str(message.get("content", ""))
            for message in messages
        )

    async def list_models(self) -> dict[str, Any]:
        return {
            "models": [
                {
                    "name": self._default_model,
                    "model": self._default_model,
                    "modified_at": "2026-08-02T00:00:00Z",
                    "size": 0,
                    "digest": "mock",
                    "details": {"parameter_size": "0B"},
                }
            ]
        }

    async def close(self) -> None:
        return None


def get_mock_provider() -> MockProvider:
    """Factory entry used by ``app.providers.factory``."""
    return MockProvider()
