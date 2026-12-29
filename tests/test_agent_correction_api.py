"""Agent self-correction across the public run, replay and approval contracts."""

import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import provide_api_key_service
from app.auth.memory_repository import create_in_memory_repository
from app.auth.service import APIKeyService
from app.core import container
from app.core.settings import get_settings
from app.main import app
from app.providers.mock import MockProvider
from app.services.agent_run_record_service import project_run_response

RUN = "/api/v1/agent/runs"
QUEUE = "/api/v1/agent/approvals"
FINAL = '{"type":"final_answer","answer":"42"}'
INVALID = "PRIVATE_INVALID_REPLY"
DEMO = "演示自动纠错"


def _tool(name: str, arguments: dict[str, object], call_id: str = "try") -> str:
    return json.dumps(
        {"type": "tool_call", "name": name, "arguments": arguments, "call_id": call_id}
    )


class ScriptedProvider(MockProvider):
    """The executor, quota, approval, conversation and usage layers stay real."""

    def __init__(self) -> None:
        super().__init__()
        self.replies: list[str] = []
        self.transcripts: list[str] = []
        self.budgets: list[int] = []
        self.incomplete_usage = False

    async def chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.transcripts.append(payload["messages"][-1]["content"])
        self.budgets.append(payload["options"]["num_predict"])
        reply = await super().chat(payload)
        if self.replies:
            reply["message"]["content"] = self.replies.pop(0)
        if self.incomplete_usage:
            reply.pop("eval_count")
        return reply


@dataclass
class Console:
    http: TestClient
    provider: ScriptedProvider


@pytest.fixture
def console(monkeypatch: pytest.MonkeyPatch) -> Iterator[Console]:
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("QUOTA_DAILY_TOKENS", "0")
    monkeypatch.setenv("QUOTA_MONTHLY_TOKENS", "0")
    get_settings.cache_clear()
    container.clear_container_cache()
    provider = ScriptedProvider()
    monkeypatch.setattr(container, "create_llm_provider", lambda: provider)
    keys = APIKeyService(create_in_memory_repository("legacy"))
    app.dependency_overrides[provide_api_key_service] = lambda: keys
    http = TestClient(app, headers={"Authorization": "Bearer legacy"})
    try:
        yield Console(http, provider)
    finally:
        http.close()
        container.clear_container_cache()
        get_settings.cache_clear()


@pytest.mark.parametrize("limit", [-1, 4, 0.5, "2", True, None])
def test_client_cannot_expand_the_correction_limit(
    console: Console, limit: object
) -> None:
    for path in (RUN, RUN + "/stream"):
        response = console.http.post(
            path, json={"message": "test", "max_corrections": limit}
        )
        assert response.status_code == 422
    assert not console.provider.transcripts


def test_broken_provider_decision_is_replaced_and_billed_once(console: Console) -> None:
    console.provider.replies = [INVALID, FINAL]
    response = console.http.post(
        RUN,
        json={"message": "six times seven", "token_budget": 60, "max_corrections": 2},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "completed" and data["answer"] == "42"
    assert data["usage"]["total_tokens"] == 30
    assert [step["decision_kind"] for step in data["steps"]] == [
        "invalid",
        "final_answer",
    ]
    (correction,) = [e for e in data["events"] if e["kind"] == "correction_started"]
    assert correction["step_index"] == 2
    assert correction["correction"] == {
        "reason": "invalid_decision",
        "attempt": 1,
        "limit": 2,
    }
    assert console.provider.budgets == [60, 45]
    assert "feedback:" in console.provider.transcripts[1]
    assert (
        INVALID not in console.provider.transcripts[1] and INVALID not in response.text
    )
    assert "feedback:" not in response.text
    assert console.http.get("/api/v1/usage").json()["total_tokens"] == 30
    history = console.http.get(f"/api/v1/conversations/{data['thread_id']}/messages")
    assert [row["content"] for row in history.json()] == ["six times seven", "42"]


def test_invalid_tool_arguments_and_unknown_tool_get_distinct_safe_feedback(
    console: Console,
) -> None:
    console.provider.replies = [
        _tool("unknown", {"private": "PRIVATE_DATA"}),
        _tool("calculator", {"bad_key": "PRIVATE_DATA"}),
        _tool("calculator", {"expression": "6*7"}),
        FINAL,
    ]
    response = console.http.post(RUN, json={"message": "test", "max_corrections": 2})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "completed"
    assert [e["correction"] for e in data["events"] if e.get("correction")] == [
        {"reason": "tool_not_found", "attempt": 1, "limit": 2},
        {"reason": "invalid_tool_arguments", "attempt": 2, "limit": 2},
    ]
    assert "PRIVATE_DATA" not in response.text
    assert "PRIVATE_DATA" not in "".join(console.provider.transcripts)
    assert data["steps"][2]["tool_succeeded"] is True
    assert data["usage"]["total_tokens"] == 60


@pytest.mark.parametrize(
    "malformed",
    [
        _tool("calculator", {"expression": "6*7"}, "x" * 129),
        _tool("x" * 129, {}),
        _tool("calculator", {str(i): i for i in range(129)}),
        _tool("calculator", {"expression": float("inf")}),
        _tool("calculator", {"expression": "6*7"}, "\ud800"),
    ],
    ids=["long-id", "long-name", "too-many-arguments", "infinity", "surrogate"],
)
def test_unrepresentable_decision_is_rejected_before_tool_execution(
    console: Console, malformed: str
) -> None:
    console.provider.replies = [malformed, FINAL]
    response = console.http.post(RUN, json={"message": "test", "max_corrections": 1})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "completed"
    assert data["steps"][0]["decision_kind"] == "invalid"
    assert not any(e["kind"] == "tool_started" for e in data["events"])
    assert data["usage"]["total_tokens"] == 30


def test_timed_out_correction_keeps_billed_usage_without_claiming_a_total(
    console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    original = console.provider.chat

    async def slow_correction(payload: dict[str, Any]) -> dict[str, Any]:
        if console.provider.transcripts:
            await asyncio.Future()
        return await original(payload)

    monkeypatch.setattr(console.provider, "chat", slow_correction)
    for path in (RUN, RUN + "/stream"):
        console.provider.transcripts.clear()
        console.provider.replies = [INVALID]
        response = console.http.post(
            path, json={"message": "test", "max_corrections": 1, "timeout_seconds": 0.2}
        )
        if path == RUN:
            body = response.json()
            assert body["status"] == "timed_out"
            assert body["usage"]["total_tokens"] is None and body["usage"]["estimated"]
        else:
            frames = _frames(response.text)
            assert frames[-1]["event"] == "run_timed_out"
            assert frames[-1].get("cumulative_token_usage") is None
            assert frames[-2]["event"] == "step_completed"
            assert frames[-2].get("status") == "timed_out"
    assert console.http.get("/api/v1/usage").json()["total_tokens"] == 30


@pytest.mark.parametrize("path", [RUN, RUN + "/stream"])
def test_tool_identifiers_cannot_expose_credentials_during_correction(
    console: Console, path: str
) -> None:
    secret = "sk-private-example-only"
    console.provider.replies = [
        _tool(secret, {}),
        _tool("calculator", {"expression": "1+1"}, f"Bearer {secret}"),
        FINAL,
    ]
    response = console.http.post(path, json={"message": "test", "max_corrections": 2})
    assert response.status_code == 200
    assert secret not in response.text and "tool_started" not in response.text
    assert response.text.count("invalid_decision") == 2


def _frames(response_text: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[6:])
        for line in response_text.splitlines()
        if line.startswith("data: ")
    ]


def test_mock_demo_stream_uses_real_tool_and_reports_full_usage(
    console: Console,
) -> None:
    http = console.http
    response = http.post(RUN + "/stream", json={"message": DEMO, "max_corrections": 1})
    frames = _frames(response.text)
    assert response.status_code == 200
    assert [f["event"] for f in frames].count("correction_started") == 1
    fix = next(f for f in frames if f["event"] == "correction_started")
    assert fix["step_index"] == 2
    assert fix["correction"] == {
        "reason": "invalid_calculation",
        "attempt": 1,
        "limit": 1,
    }
    assert fix["cumulative_token_usage"] == 15
    assert "feedback:" not in response.text and "arguments" not in fix
    order = [f["event"] for f in frames]
    assert (
        order.index("tool_failed")
        < order.index("correction_started")
        < order.index("tool_completed")
    )
    assert (
        next(f for f in frames if f["event"] == "tool_failed")["error_code"]
        == "invalid_calculation"
    )
    assert (
        next(f for f in frames if f["event"] == "tool_completed")["output_summary"]
        == "result: 42"
    )
    assert "42" in "".join(f.get("delta", "") for f in frames)
    assert frames[-1]["event"] == "run_completed"
    assert frames[-1]["cumulative_token_usage"] == 60
    assert len({frame["run_id"] for frame in frames}) == 1
    assert [f["sequence"] for f in frames] == list(range(1, len(frames) + 1))
    assert http.get("/api/v1/usage").json()["total_tokens"] == 60


@pytest.mark.parametrize("limit", [None, 0])
def test_opt_in_does_not_change_legacy_failure_contract(
    console: Console, limit: int | None
) -> None:
    console.provider.replies = [INVALID, FINAL]
    body: dict[str, object] = {"message": "test"}
    if limit is not None:
        body["max_corrections"] = limit
    response = console.http.post(RUN, json=body)
    assert response.status_code == 502
    assert INVALID not in response.text
    assert len(console.provider.transcripts) == 1


def test_repeated_tool_request_is_planned_but_never_counted_twice(
    console: Console,
) -> None:
    console.provider.replies = [
        _tool("calculator", {"expression": "2/0"}, "first"),
        _tool("calculator", {"expression": "2/0"}, "second"),
        FINAL,
    ]
    result = console.http.post(
        RUN, json={"message": "test", "max_corrections": 2}
    ).json()
    assert result["status"] == "stopped" and result["answer"] is None
    assert result["stop_reason"] == "repeated_tool_call"
    assert len(console.provider.transcripts) == 2
    assert result["steps"][-1]["tool_names"] == ["calculator"]
    assert not result["steps"][-1].get("tool_calls")
    assert result["usage"]["total_tokens"] == 30


@pytest.mark.parametrize(
    ("budget", "reason"),
    [
        (29, "token_budget_exceeded"),
        (30, "token_budget_exceeded"),
        (31, "repeated_tool_call"),
    ],
)
def test_a_blocked_correction_closes_the_step_without_a_phantom_invocation(
    console: Console, budget: int, reason: str
) -> None:
    body = {"message": "test", "max_corrections": 1, "token_budget": budget}
    call = _tool("calculator", {"expression": "2/0"})
    for path in (RUN, RUN + "/stream"):
        console.provider.replies = [call, call]
        response = console.http.post(path, json=body)
        assert response.status_code == 200
        if path == RUN:
            data = response.json()
            assert data["stop_reason"] == reason
            assert not data["steps"][-1].get("tool_calls")
        else:
            frames = _frames(response.text)
            assert frames[-1]["stop_reason"] == reason
            assert frames[-2]["event"] == "step_completed"
            assert frames[-2].get("status") == "stopped"
            assert [e["event"] for e in frames if e.get("step_index") == 2] == [
                "step_started",
                "correction_started",
                "step_planned",
                "step_completed",
            ]


def test_unknown_usage_after_invalid_decision_stops_the_attempt(
    console: Console,
) -> None:
    console.provider.replies = [INVALID, FINAL]
    console.provider.incomplete_usage = True
    result = console.http.post(
        RUN, json={"message": "test", "max_corrections": 1}
    ).json()
    assert result["status"] == "stopped"
    assert result["stop_reason"] == "token_budget_exceeded"
    assert result["usage"]["total_tokens"] is None
    assert len(console.provider.transcripts) == 1


@pytest.mark.parametrize("missing", ["eval_count", "prompt_eval_count"])
def test_incomplete_second_decision_preserves_previous_known_charges(
    console: Console, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    original = console.provider.chat

    async def partial(payload: dict[str, Any]) -> dict[str, Any]:
        reply = await original(payload)
        if len(console.provider.transcripts) == 2:
            reply.pop(missing)
        return reply

    monkeypatch.setattr(console.provider, "chat", partial)
    console.provider.replies = [INVALID, INVALID, FINAL]
    body = console.http.post(RUN, json={"message": "test", "max_corrections": 2}).json()
    assert body["stop_reason"] == "token_budget_exceeded"
    assert body["usage"]["total_tokens"] is None and body["usage"]["estimated"]
    assert len(console.provider.transcripts) == 2
    ledger = console.http.get("/api/v1/usage").json()
    assert ledger["total_tokens"] == (25 if missing == "eval_count" else 20)
    assert ledger["total_requests"] == 1


@pytest.mark.parametrize("count", [None, -3])
def test_partial_answer_stream_cannot_erase_decision_charges(
    console: Console, monkeypatch: pytest.MonkeyPatch, count: int | None
) -> None:
    original = console.provider.chat_stream

    async def partial(payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        async for chunk in original(payload):
            if chunk["done"]:
                if count is None:
                    chunk.pop("eval_count")
                else:
                    chunk["eval_count"] = count
            yield chunk

    monkeypatch.setattr(console.provider, "chat_stream", partial)
    console.provider.replies = [INVALID, FINAL]
    response = console.http.post(
        RUN + "/stream", json={"message": "test", "max_corrections": 1}
    )
    terminal = _frames(response.text)[-1]
    assert terminal["event"] == "run_completed"
    assert terminal.get("cumulative_token_usage") is None
    # Two complete decisions and only the prompt count of the answer stream.
    assert console.http.get("/api/v1/usage").json()["total_tokens"] == 40


def test_negative_usage_component_cannot_offset_known_charges(
    console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = console.provider.chat

    async def malformed(payload: dict[str, Any]) -> dict[str, Any]:
        reply = await original(payload)
        if len(console.provider.transcripts) == 2:
            reply["eval_count"] = -3
        return reply

    monkeypatch.setattr(console.provider, "chat", malformed)
    console.provider.replies = [
        INVALID,
        _tool("calculator", {"expression": "1+1"}),
        FINAL,
    ]
    result = console.http.post(
        RUN, json={"message": "test", "max_corrections": 2}
    ).json()
    assert result["stop_reason"] == "token_budget_exceeded"
    assert result["usage"]["total_tokens"] is None
    assert len(console.provider.transcripts) == 2
    assert not any(event["kind"] == "tool_started" for event in result["events"])
    assert console.http.get("/api/v1/usage").json()["total_tokens"] == 25


def test_provider_error_in_correction_does_not_publish_a_partial_total(
    console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.exceptions.base import ProviderError

    original = console.provider.chat

    async def fail(payload: dict[str, Any]) -> dict[str, Any]:
        if console.provider.transcripts:
            raise ProviderError("PRIVATE_PROVIDER_ERROR")
        return await original(payload)

    monkeypatch.setattr(console.provider, "chat", fail)
    console.provider.replies = [INVALID]
    response = console.http.post(
        RUN + "/stream", json={"message": "test", "max_corrections": 1}
    )
    terminal = _frames(response.text)[-1]
    assert terminal["event"] == "run_failed"
    assert terminal.get("cumulative_token_usage") is None
    assert "PRIVATE_PROVIDER_ERROR" not in response.text
    assert console.http.get("/api/v1/usage").json()["total_tokens"] == 15


def test_quota_guard_runs_before_submitting_correction(
    console: Console,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.exceptions.base import QuotaExceededError

    monkeypatch.setenv("QUOTA_DAILY_TOKENS", "20000")
    get_settings.cache_clear()
    attempted: list[int] = []

    async def deny(
        reservation_id: str, additional_tokens: int, *, workspace_id: str | None = None
    ) -> None:
        attempted.append(additional_tokens)
        raise QuotaExceededError("Insufficient quota")

    monkeypatch.setattr(container.provide_quota_service(), "extend", deny)
    console.provider.replies = [INVALID, FINAL]
    response = console.http.post(RUN, json={"message": "test", "max_corrections": 1})
    assert response.status_code == 429
    assert len(attempted) == 1 and attempted[0] > 0
    assert len(console.provider.transcripts) == 1
    assert console.http.get("/api/v1/usage").json()["total_tokens"] == 15


def test_approval_resumes_the_same_budget_and_does_not_reissue_the_grant(
    console: Console,
) -> None:
    registered = console.http.post(
        "/api/v1/auth/register",
        json={
            "display_name": "Review",
            "email": "m22@example.org",
            "password": "secret123",
        },
    ).json()
    console.http.headers["Authorization"] = f"Bearer {registered['api_key']}"
    console.provider.replies = [
        INVALID,
        _tool("code_executor", {"code": "sum([2, 3, 5])"}),
        INVALID,
        FINAL,
    ]
    submitted = console.http.post(
        RUN, json={"message": "test", "max_corrections": 1, "token_budget": 70}
    )
    assert submitted.status_code == 200, submitted.text
    pending = submitted.json()
    assert pending["status"] == "waiting_approval"
    assert pending["usage"]["total_tokens"] == 30
    assert "sum([" not in submitted.text
    path = f"{QUEUE}/{pending['approval_id']}/approve"
    approved = console.http.post(path)
    assert approved.status_code == 200, approved.text
    result = approved.json()["result"]
    assert result["run_id"] == pending["run_id"]
    assert (
        result["status"] == "stopped"
        and result["stop_reason"] == "correction_limit_reached"
    )
    assert result["total_tokens"] == 45
    assert console.provider.budgets == [70, 55, 40]
    assert console.http.post(path).status_code == 409
    assert console.http.get("/api/v1/usage").json()["total_tokens"] == 45


def test_replay_never_projects_private_or_spoofed_correction_metadata() -> None:
    good = {"attempt": 1, "limit": 2, "reason": "invalid_decision"}
    event = {"kind": "correction_started", "step_index": 2}
    payload = {
        "run_id": "r",
        "request_id": "req",
        "api_key_prefix": "a",
        "api_key_name": "k",
        "model": "m",
        "status": "completed",
        "stop_reason": "direct_answer",
        "response": {
            "events": [
                {
                    **event,
                    "correction": {**good, "raw": "PRIVATE_DATA"},
                    "raw": "PRIVATE_DATA",
                },
                {**event, "correction": {**good, "reason": "PRIVATE_DATA"}},
                {**event, "correction": {**good, "attempt": True}},
                {**event, "correction": {**good, "attempt": 3}},
                {**event, "correction": {**good, "attempt": 2}},
                {**event, "step_index": True, "correction": good},
                {**event, "step_index": 21, "correction": good},
                {"kind": "answer", "correction": good},
            ]
        },
    }
    reported = project_run_response(payload)
    events = reported.response["events"]
    assert isinstance(events, list)
    assert events[0]["correction"] == good
    assert all("correction" not in event for event in events[1:])
    assert "PRIVATE_DATA" not in reported.model_dump_json()
