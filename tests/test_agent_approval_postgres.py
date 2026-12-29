"""Direct Agent approvals with real auth, conversations and history across restarts."""

import os
from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.approvals import service as approvals
from app.auth.dependencies import provide_api_key_service
from app.core.container import clear_container_cache
from app.core.settings import get_settings
from app.main import app
from app.providers.mock import MockProvider
from app.tools.code_executor import CodeExecutorTool
from app.tools.models import ToolContext

pytestmark = pytest.mark.skipif(
    not os.getenv("INTEGRATION_TEST"),
    reason="Set INTEGRATION_TEST=1 to run PostgreSQL integration tests",
)

_RUNS = "/api/v1/agent/runs"
_QUEUE = "/api/v1/agent/approvals"
_MESSAGE = "演示人工审批"
_CODE = "sum([2, 3, 5])"


@pytest.fixture
def postgres(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    from testcontainers.community.postgres import PostgresContainer

    executed: list[str] = []
    original = CodeExecutorTool.execute

    async def track(
        self: CodeExecutorTool, arguments: Mapping[str, object], context: ToolContext
    ) -> str:
        executed.append(str(arguments["code"]))
        return await original(self, arguments, context)

    monkeypatch.setattr(CodeExecutorTool, "execute", track)
    app.dependency_overrides.pop(provide_api_key_service)
    with PostgresContainer("postgres:16-alpine") as pg:
        monkeypatch.setenv(
            "DATABASE_URL", pg.get_connection_url().replace("psycopg2", "asyncpg")
        )
        monkeypatch.setenv("AUTH_STORAGE", "postgres")
        monkeypatch.setenv("CONVERSATION_STORAGE", "postgres")
        monkeypatch.setenv("LLM_PROVIDER", "mock")
        monkeypatch.setenv("AGENT_APPROVAL_TTL_SECONDS", "900")
        monkeypatch.setenv("INITIAL_API_KEY", "")
        monkeypatch.setenv("ADMIN_API_KEYS", "")
        monkeypatch.setenv("RAG_ENABLED", "false")
        clear_container_cache()
        get_settings.cache_clear()
        try:
            yield executed
        finally:
            clear_container_cache()
            get_settings.cache_clear()


def _register(http: TestClient, name: str) -> tuple[dict[str, str], str]:
    response = http.post(
        "/api/v1/auth/register",
        json={
            "email": f"{name}@example.org",
            "display_name": name,
            "password": "testing123",
        },
    )
    assert response.status_code == 201
    body = response.json()
    return {"Authorization": f"Bearer {body['api_key']}"}, body["workspace"]["id"]


def test_resume_after_restart_charges_requester_and_persists_only_one_turn(
    postgres: list[str],
) -> None:
    with TestClient(app) as http:
        owner, workspace = _register(http, "owner")
        member, _ = _register(http, "member")
        assert http.post(
            f"/api/v1/workspaces/{workspace}/members",
            headers=owner,
            json={"email": "member@example.org", "role": "member"},
        ).is_success
        requester = {**member, "X-Workspace-Id": workspace}
        started = http.post(_RUNS, headers=requester, json={"message": _MESSAGE})
        assert started.status_code == 200 and _CODE not in started.text
        run = started.json()
        assert run["status"] == "waiting_approval"
        approval = f"{_QUEUE}/{run['approval_id']}"
        history = f"/api/v1/runs/{run['run_id']}"
        messages = f"/api/v1/conversations/{run['thread_id']}/messages"
        assert http.get(messages, headers=requester).json() == []
        assert postgres == []
        assert http.get("/api/v1/usage", headers=requester).json()["total_tokens"] == 15

    with TestClient(app) as http:
        assert http.get(approval, headers=member).status_code == 404
        assert http.get(history, headers=member).status_code == 404
        pending = http.get(history, headers=requester)
        assert pending.json()["response"]["approval_id"] == run["approval_id"]
        assert _CODE not in pending.text and "checkpoint" not in pending.text
        assert _CODE not in http.get(approval, headers=requester).text
        assert _CODE in http.get(approval, headers=owner).json()["argument_preview"]
        approved = http.post(approval + "/approve", headers=owner, json={})
        assert approved.status_code == 200, approved.text
        assert _CODE not in approved.text and "checkpoint" not in approved.text
        result = approved.json()["result"]
        assert result["run_id"] == run["run_id"] and result["status"] == "completed"
        assert result["answer"] == "已执行获批计算，结果为 10。"
        assert result["total_tokens"] == 30

    with TestClient(app) as http:
        assert http.post(approval + "/approve", headers=owner).status_code == 409
        assert postgres == [_CODE]
        saved = http.get(history, headers=requester)
        assert _CODE not in saved.text and "checkpoint" not in saved.text
        detail = saved.json()
        assert detail["status"] == detail["response"]["status"] == "completed"
        assert detail["total_tokens"] == 30
        assert detail["response"].get("approval_id") is None
        assert detail["response"]["thread_id"] == run["thread_id"]
        assert [
            r["run_id"] for r in http.get("/api/v1/runs", headers=owner).json()
        ] == [run["run_id"]]
        turns = http.get(messages, headers=requester).json()
        assert [(turn["role"], turn["content"]) for turn in turns] == [
            ("user", _MESSAGE),
            ("assistant", result["answer"]),
        ]
        assert http.get("/api/v1/usage", headers=requester).json()["total_tokens"] == 30
        for other in (owner, member):
            assert http.get("/api/v1/usage", headers=other).json()["total_tokens"] == 0


def test_expired_pending_run_cannot_resume_after_restart(
    postgres: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(app) as http:
        owner, _ = _register(http, "owner")
        run = http.post(_RUNS, headers=owner, json={"message": _MESSAGE}).json()
        approval = f"{_QUEUE}/{run['approval_id']}"
        expiry = datetime.fromisoformat(
            http.get(approval, headers=owner).json()["expires_at"]
        )

    monkeypatch.setattr(approvals, "_now", lambda: expiry)
    with TestClient(app) as http:
        assert http.post(approval + "/approve", headers=owner).status_code == 410
        expired = http.get(approval, headers=owner)
        assert expired.json()["status"] == "expired"
        assert _CODE not in expired.text and "checkpoint" not in expired.text
        history = http.get(f"/api/v1/runs/{run['run_id']}", headers=owner).json()
        assert history["status"] == "stopped"
        assert history["response"]["events"][-1]["stop_reason"] == "approval_expired"
        messages = f"/api/v1/conversations/{run['thread_id']}/messages"
        assert http.get(messages, headers=owner).json() == []
        assert http.get("/api/v1/usage", headers=owner).json()["total_tokens"] == 15
        assert postgres == []


def test_correction_budget_and_trace_survive_approval_restart(
    postgres: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = MockProvider.chat
    budgets: list[int] = []

    async def scripted(self: MockProvider, payload: dict[str, Any]) -> dict[str, Any]:
        budgets.append(payload["options"]["num_predict"])
        reply = await chat(self, payload)
        if len(budgets) != 2:
            reply["message"]["content"] = "PRIVATE_INVALID_REPLY"
        else:
            reply["message"]["content"] = (
                '{"type":"tool_call","call_id":"corrected","name":"code_executor",'
                '"arguments":{"code":"sum([2, 3, 5])"}}'
            )
        return reply

    monkeypatch.setattr(MockProvider, "chat", scripted)
    with TestClient(app) as http:
        owner, _ = _register(http, "correction")
        pending = http.post(
            _RUNS,
            headers=owner,
            json={"message": "test", "max_corrections": 1, "token_budget": 70},
        ).json()
        assert pending["status"] == "waiting_approval"
        assert pending["usage"]["total_tokens"] == 30 and not postgres
        approve = f"{_QUEUE}/{pending['approval_id']}/approve"
        history = f"/api/v1/runs/{pending['run_id']}"

    with TestClient(app) as http:
        approved = http.post(approve, headers=owner)
        assert approved.status_code == 200, approved.text
        assert approved.json()["result"]["stop_reason"] == "correction_limit_reached"
        assert budgets == [70, 55, 40]

    with TestClient(app) as http:
        assert http.post(approve, headers=owner).status_code == 409
        assert postgres == [_CODE]
        saved = http.get(history, headers=owner)
        assert _CODE not in saved.text and "PRIVATE_INVALID_REPLY" not in saved.text
        assert "feedback:" not in saved.text and "checkpoint" not in saved.text
        detail = saved.json()
        assert detail["status"] == "stopped" and detail["total_tokens"] == 45
        events = detail["response"]["events"]
        assert [e["correction"] for e in events if "correction" in e] == [
            {"reason": "invalid_decision", "attempt": 1, "limit": 1}
        ]
        assert http.get("/api/v1/usage", headers=owner).json()["total_tokens"] == 45
