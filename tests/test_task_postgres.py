"""Resume pending jobs without replaying started work, across real app lifespans."""

import asyncio
import json
import os
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import provide_api_key_service
from app.core import container
from app.core.settings import get_settings
from app.main import app
from app.providers.mock import MockProvider

pytestmark = pytest.mark.skipif(
    not os.getenv("INTEGRATION_TEST"), reason="Requires disposable PostgreSQL"
)
TASKS = "/api/v1/tasks"


def _wait(client: TestClient, path: str, status: str) -> dict[str, Any]:
    deadline = time.monotonic() + 8
    while True:
        response = client.get(path)
        assert response.is_success, response.text
        item = response.json()
        if item["status"] == status:
            return dict(item)
        assert time.monotonic() < deadline, item
        time.sleep(0.03)


def test_shutdown_restart_and_approval_never_reissue_a_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg
    from testcontainers.community.postgres import PostgresContainer

    started = threading.Event()
    calls: list[str] = []
    original = MockProvider.chat

    async def chat(self: MockProvider, payload: dict[str, Any]) -> dict[str, Any]:
        message = str(payload["messages"][-1]["content"])
        calls.append(message)
        if "PRIVATE_BLOCK" in message:
            started.set()
            await asyncio.Future()
        response = await original(self, payload)
        if "CHECK_REDACTION" in message:
            response["message"]["content"] = json.dumps(
                {
                    "type": "final_answer",
                    "answer": "api_key=PRIVATE_CREDENTIAL " + "A" * 1400,
                }
            )
        return response

    monkeypatch.setattr(MockProvider, "chat", chat)
    app.dependency_overrides.pop(provide_api_key_service)
    with PostgresContainer("postgres:16-alpine") as pg:
        url = pg.get_connection_url().replace("postgresql+psycopg2", "postgresql")
        for name, value in {
            "DATABASE_URL": url.replace("postgresql://", "postgresql+asyncpg://"),
            "AUTH_STORAGE": "postgres",
            "CONVERSATION_STORAGE": "postgres",
            "TASK_WORKERS": "1",
            "TASK_QUEUE_CAPACITY": "5",
            "LLM_PROVIDER": "mock",
            "RAG_ENABLED": "false",
            "RATE_LIMIT_ENABLED": "false",
            "INITIAL_API_KEY": "",
            "ADMIN_API_KEYS": "",
            "API_KEYS": "",
        }.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()
        container.clear_container_cache()

        def read_payload(task_id: str) -> str | None:
            with psycopg.connect(url) as connection:
                row = connection.execute(
                    "SELECT payload::text FROM background_tasks WHERE id=%s", (task_id,)
                ).fetchone()
                assert row is not None
                return str(row[0]) if row[0] is not None else None

        try:
            with TestClient(app) as http:
                user = http.post(
                    "/api/v1/auth/register",
                    json={
                        "email": "m23@example.org",
                        "display_name": "Queue",
                        "password": "secret123",
                    },
                ).json()
                auth = "Bearer " + user["api_key"]
                http.headers["Authorization"] = auth
                first = http.post(
                    TASKS,
                    json={"kind": "agent_run", "input": {"message": "PRIVATE_BLOCK"}},
                ).json()
                assert started.wait(4)
                assert read_payload(first["id"]) is None
                queued = {"kind": "agent_run", "input": {"message": "演示人工审批"}}
                token = {"Idempotency-Key": "restart"}
                pending = http.post(TASKS, headers=token, json=queued).json()
                payload = read_payload(pending["id"])
                assert (
                    payload
                    and user["api_key"] not in payload
                    and "key_hash" not in payload
                )
                discard = http.post(
                    TASKS,
                    json={"kind": "agent_run", "input": {"message": "PRIVATE_DROP"}},
                ).json()
                assert http.post(f"{TASKS}/{discard['id']}/cancel").is_success
                assert read_payload(discard["id"]) is None
                assert "PRIVATE" not in http.get(TASKS).text

            path = f"{TASKS}/{pending['id']}"
            with TestClient(app, headers={"Authorization": auth}) as http:
                assert (
                    _wait(http, f"{TASKS}/{first['id']}", "failed")["error_code"]
                    == "interrupted"
                )
                paused = _wait(http, path, "waiting_approval")
                assert read_payload(pending["id"]) is None
                assert paused["result"]["replay_available"]
                assert "sum([" not in str(paused)
                assert (
                    http.post(TASKS, headers=token, json=queued).json()["id"]
                    == pending["id"]
                )
                approval_id = paused["result"]["approval_id"]

            with TestClient(app, headers={"Authorization": auth}) as http:
                response = http.post(
                    f"/api/v1/agent/approvals/{approval_id}/approve", json={}
                )
                assert response.status_code == 200, response.text

            with TestClient(app, headers={"Authorization": auth}) as http:
                # Approval may have completed in a different process.
                done = _wait(http, path, "completed")
                result = done["result"]
                assert result["total_tokens"] == 30 and "10" in result["answer"]
                assert result["run_id"] == paused["result"]["run_id"]
                assert done["progress"]["current"] == 2
                history = http.get(f"/api/v1/runs/{result['run_id']}")
                assert done["finished_at"] == history.json()["completed_at"]
                assert (
                    history.json()["status"] == "completed"
                    and "sum([" not in history.text
                )
                assert http.get("/api/v1/usage").json()["total_tokens"] == 30
                assert len(calls) == 3 and not any(
                    "PRIVATE_DROP" in call for call in calls
                )
                assert sum("PRIVATE_BLOCK" in call for call in calls) == 1
                fresh = http.get(TASKS)
                assert len(fresh.json()) == 3 and "PRIVATE" not in fresh.text
                check = http.post(
                    TASKS,
                    json={"kind": "agent_run", "input": {"message": "CHECK_REDACTION"}},
                ).json()
                safe = _wait(http, f"{TASKS}/{check['id']}", "completed")["result"]
                assert safe["answer_truncated"] and len(safe["answer"]) == 1200
                replay = http.get(f"/api/v1/runs/{safe['run_id']}").json()["response"]
                assert replay["answer_truncated"] and replay["answer"] == safe["answer"]
                with psycopg.connect(url) as conn:
                    stored = conn.execute(
                        "SELECT payload::text FROM agent_run_records WHERE run_id=%s",
                        (safe["run_id"],),
                    ).fetchone()
                    assert stored and "PRIVATE_CREDENTIAL" not in str(stored[0])
                    assert "PRIVATE_CREDENTIAL" not in str(safe)
        finally:
            container.clear_container_cache()
            get_settings.cache_clear()
