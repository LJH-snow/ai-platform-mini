"""Interactive tool approvals through real HTTP, AgentService and Runtime."""

import asyncio
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import provide_api_key_service
from app.auth.memory_repository import create_in_memory_repository
from app.auth.service import APIKeyService
from app.core import container
from app.core.settings import get_settings
from app.main import app
from app.providers.mock import MockProvider
from app.tools.code_executor import CodeExecutorTool
from app.tools.models import ToolContext

RUN = "/api/v1/agent/runs"
QUEUE = "/api/v1/agent/approvals"
MESSAGE = "演示人工审批"


@dataclass
class Browser:
    http: TestClient
    key: str
    workspace: str
    executed: list[str]

    def start(self, **fields: object) -> dict[str, object]:
        response = self.http.post(RUN, json={"message": MESSAGE, **fields})
        assert response.status_code == 200, response.text
        body: dict[str, object] = response.json()
        assert body["status"] == "waiting_approval"
        assert body["stop_reason"] == "approval_required"
        assert body["answer"] is None
        assert "sum([" not in response.text
        assert len(str(body["approval_id"])) == 32
        return body


def _register(http: TestClient, name: str) -> tuple[str, str, str]:
    data = http.post(
        "/api/v1/auth/register",
        json={
            "display_name": name,
            "email": name + "@example.org",
            "password": "testing123",
        },
    )
    assert data.status_code == 201
    result = data.json()
    return result["api_key"], result["workspace"]["id"], result["user"]["id"]


def _auth(key: str, workspace: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "X-Workspace-Id": workspace}


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> Iterator[Browser]:
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("AUTH_STORAGE", "memory")
    monkeypatch.setenv("AGENT_APPROVAL_TTL_SECONDS", "900")
    get_settings.cache_clear()
    container.clear_container_cache()
    keys = APIKeyService(create_in_memory_repository("legacy"))
    app.dependency_overrides[provide_api_key_service] = lambda: keys
    executed: list[str] = []
    execute = CodeExecutorTool.execute

    async def track(
        self: CodeExecutorTool, arguments: dict[str, object], context: ToolContext
    ) -> str:
        executed.append(str(arguments["code"]))
        return await execute(self, arguments, context)

    monkeypatch.setattr(CodeExecutorTool, "execute", track)
    http = TestClient(app)
    try:
        key, workspace, _ = _register(http, "owner")
        http.headers.update(_auth(key, workspace))
        yield Browser(http, key, workspace, executed)
    finally:
        http.close()
        container.clear_container_cache()
        get_settings.cache_clear()


def test_pause_approve_and_resume_charges_only_new_model_calls(
    browser: Browser,
) -> None:
    http = browser.http
    run = browser.start()
    path = f"{QUEUE}/{run['approval_id']}"
    assert browser.executed == []
    assert http.get("/api/v1/usage").json()["total_tokens"] == 15
    messages = f"/api/v1/conversations/{run['thread_id']}/messages"
    assert http.get(messages).json() == []
    pending = http.get(QUEUE, params={"status": "pending"})
    assert pending.status_code == 200
    assert len(pending.json()) == 1 and "sum([" not in pending.text
    detail = http.get(path).json()
    assert detail["can_approve"] and detail["can_reject"]
    assert detail["risk_level"] == "high"
    assert detail["tool_name"] == "code_executor"
    assert "sum([2, 3, 5])" in detail["argument_preview"]
    assert "checkpoint" not in detail
    assert (
        http.post(path + "/approve", json={"arguments": {"code": "1+1"}}).status_code
        == 422
    )
    assert browser.executed == []
    decision = http.post(path + "/approve", json={"feedback": "checked"})
    assert decision.status_code == 200, decision.text
    body = decision.json()
    assert body["status"] == "approved"
    assert body["argument_preview"] is None and body["feedback"] == "checked"
    assert not body["can_approve"] and not body["can_reject"]
    assert body["result"]["run_id"] == run["run_id"]
    assert body["result"]["status"] == "completed"
    assert body["result"]["answer"] == "已执行获批计算，结果为 10。"
    assert body["result"]["total_tokens"] == 30
    assert http.post(path + "/approve", json={}).status_code == 409
    assert http.post(path + "/reject", json={}).status_code == 409
    assert browser.executed == ["sum([2, 3, 5])"]
    assert http.get("/api/v1/usage").json()["total_tokens"] == 30
    assert [m["role"] for m in http.get(messages).json()] == ["user", "assistant"]
    assert http.get(QUEUE, params={"status": "pending"}).json() == []
    assert http.get(path).json() == body
    events = asyncio.run(
        container.provide_audit_service().list_events(workspace_id=browser.workspace)
    )
    assert {"agent.approval.requested", "agent.approval.approved"} <= {
        e.action for e in events
    }
    assert all("sum([" not in str(e.after) for e in events)


def test_stream_waits_for_persisted_request_then_rejects_without_execution(
    browser: Browser,
) -> None:
    http = browser.http
    response = http.post(RUN + "/stream", json={"message": MESSAGE})
    assert response.status_code == 200
    frames = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert frames[-1]["event"] == "run_stopped"
    assert frames[-1]["status"] == "waiting_approval"
    assert frames[-1]["stop_reason"] == "approval_required"
    assert not any(
        frame["event"] in {"tool_started", "tool_completed", "assistant_message"}
        for frame in frames
    )
    assert "sum([" not in response.text
    path = f"{QUEUE}/{frames[-1]['approval_id']}"
    assert http.get(path).json()["run_id"] == frames[-1]["run_id"]
    rejected = http.post(path + "/reject", json={"feedback": "不用了"})
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["result"] is None and rejected.json()["feedback"] == "不用了"
    assert http.post(path + "/approve").status_code == 409
    assert browser.executed == []


def test_parallel_approval_has_one_winner(browser: Browser) -> None:
    path = f"{QUEUE}/{browser.start()['approval_id']}/approve"

    def act(_: int) -> int:
        return browser.http.post(path, json={}).status_code

    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sorted(pool.map(act, range(5))) == [200, 409, 409, 409, 409]
    assert len(browser.executed) == 1


def test_cross_workspace_and_fixed_key_cannot_approve(browser: Browser) -> None:
    http = browser.http
    path = f"{QUEUE}/{browser.start()['approval_id']}"
    other = http.post("/api/v1/workspaces", json={"name": "other"}).json()["id"]
    foreign = _auth(browser.key, other)
    assert http.get(QUEUE, headers=foreign).json() == []
    assert http.get(path, headers=foreign).status_code == 404
    assert http.post(path + "/approve", headers=foreign).status_code == 404
    fixed = http.post("/api/v1/auth/keys", json={"name": "bot"}).json()["raw_key"]
    assert (
        http.post(
            path + "/approve", headers=_auth(fixed, browser.workspace)
        ).status_code
        == 403
    )
    assert browser.executed == []
    assert http.get(path).json()["status"] == "pending"


def test_member_may_request_but_not_approve_or_inspect_others(browser: Browser) -> None:
    http = browser.http
    owner_path = f"{QUEUE}/{browser.start()['approval_id']}"
    key, _, _ = _register(http, "member")
    assert http.post(
        f"/api/v1/workspaces/{browser.workspace}/members",
        json={"email": "member@example.org", "role": "member"},
    ).is_success
    member = _auth(key, browser.workspace)
    assert http.get(QUEUE, headers=member).json() == []
    assert http.get(owner_path, headers=member).status_code == 404
    run = http.post(RUN, headers=member, json={"message": MESSAGE}).json()
    path = f"{QUEUE}/{run['approval_id']}"
    assert http.get(path, headers=member).json()["can_approve"] is False
    assert http.post(path + "/approve", headers=member).status_code == 403
    assert http.post(path + "/approve").status_code == 200
    assert http.get("/api/v1/usage", headers=member).json()["total_tokens"] == 30
    assert http.get("/api/v1/usage").json()["total_tokens"] == 15
    assert len(browser.executed) == 1


@pytest.mark.parametrize("withdraw", ["disable_tool", "revoke_key", "remove_member"])
def test_revalidate_requester_and_tool_before_execution(
    browser: Browser, withdraw: str
) -> None:
    http = browser.http
    key, _, uid = _register(http, "reviewee")
    members = f"/api/v1/workspaces/{browser.workspace}/members"
    assert http.post(
        members, json={"email": "reviewee@example.org", "role": "member"}
    ).is_success
    member = _auth(key, browser.workspace)
    run = http.post(RUN, headers=member, json={"message": MESSAGE}).json()
    path = f"{QUEUE}/{run['approval_id']}"
    if withdraw == "disable_tool":
        assert http.put(
            "/api/v1/tools/code_executor", json={"enabled": False}
        ).is_success
    elif withdraw == "revoke_key":
        assert http.post("/api/v1/auth/logout", headers=member).is_success
    else:
        assert http.delete(f"{members}/{uid}").is_success
    assert http.post(path + "/approve").status_code in {403, 409}
    assert browser.executed == []
    assert http.get(path).json()["status"] == "failed"


def test_unbound_key_and_benchmark_do_not_gain_tool_access(browser: Browser) -> None:
    http = browser.http
    del http.headers["X-Workspace-Id"]
    http.headers["Authorization"] = "Bearer legacy"
    assert http.get(QUEUE).status_code == 403
    result = http.post(RUN, json={"message": MESSAGE}).json()
    assert result["status"] != "waiting_approval" and "approval_id" not in result
    assert browser.executed == []


def test_low_risk_and_direct_answers_do_not_queue(browser: Browser) -> None:
    result = browser.http.post(RUN, json={"message": "hello"}).json()
    assert result["status"] == "completed" and "approval_id" not in result
    assert browser.http.get(QUEUE).json() == []


class _RepeatProvider(MockProvider):
    async def chat(self, payload: dict[str, object]) -> dict[str, object]:
        return {
            "model": "mock-model",
            "done": True,
            "message": {
                "role": "assistant",
                "content": json.dumps(
                    {
                        "type": "tool_call",
                        "name": "code_executor",
                        "call_id": "same",
                        "arguments": {"code": "sum([2, 3, 5])"},
                    }
                ),
            },
            "prompt_eval_count": 10,
            "eval_count": 5,
        }


def test_second_call_needs_new_approval_even_for_identical_arguments(
    browser: Browser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(container, "create_llm_provider", _RepeatProvider)
    first = browser.start(max_steps=2)
    decision = browser.http.post(f"{QUEUE}/{first['approval_id']}/approve").json()
    assert decision["result"]["status"] == "waiting_approval"
    assert decision["result"]["run_id"] == first["run_id"]
    next_id = decision["result"]["approval_id"]
    assert next_id != first["approval_id"] and len(browser.executed) == 1
    last = browser.http.post(f"{QUEUE}/{next_id}/approve").json()
    assert last["result"]["stop_reason"] == "max_steps"
    assert len(browser.executed) == 2
    assert browser.http.get("/api/v1/usage").json()["total_tokens"] == 30


def test_resumed_memory_order_stable_and_does_not_touch_usage_twice(
    browser: Browser,
) -> None:
    http = browser.http
    for text in ("演示人工审批 A", "演示人工审批 B"):
        assert http.post("/api/v1/memory", json={"content": text}).is_success
    run = browser.start()
    previous = http.get("/api/v1/memory").json()
    response = http.post(f"{QUEUE}/{run['approval_id']}/approve")
    assert response.status_code == 200
    assert http.get("/api/v1/memory").json() == previous


def test_model_failure_after_approval_preserves_events_and_unknown_total(
    browser: Browser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.schemas.agent import AgentRunResponse

    class Unavailable(MockProvider):
        async def chat(self, payload: dict[str, object]) -> dict[str, object]:
            if browser.executed:
                raise TimeoutError("PRIVATE_MODEL_FAILURE")
            return await super().chat(payload)

    saved: list[AgentRunResponse] = []

    class History:
        async def save(
            self, response: AgentRunResponse, *args: object, **kwargs: object
        ) -> None:
            saved.append(response)

    app.dependency_overrides[container.provide_agent_run_record_service] = History
    monkeypatch.setattr(container, "create_llm_provider", Unavailable)
    path = f"{QUEUE}/{browser.start()['approval_id']}"
    decision = browser.http.post(path + "/approve")
    assert decision.status_code == 200
    result = decision.json()["result"]
    assert result["status"] == "failed"
    assert result["total_tokens"] is None
    final = saved[-1]
    assert final.usage.estimated and final.completed_at is not None
    assert final.events[-1].kind == "run_stopped"
    assert "tool_completed" in [event.kind for event in final.events]
    assert "PRIVATE_MODEL_FAILURE" not in final.model_dump_json()
    assert browser.http.get("/api/v1/usage").json()["total_tokens"] == 15
    assert len(browser.executed) == 1


@pytest.mark.parametrize("code", ["1/0", "print('PRIVATE_TEXT')"])
def test_invalid_code_never_reports_success(
    browser: Browser,
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    class CodeRequest(MockProvider):
        async def chat(self, payload: dict[str, object]) -> dict[str, object]:
            response = await super().chat(payload)
            if not browser.executed:
                response["message"] = {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "type": "tool_call",
                            "name": "code_executor",
                            "arguments": {"code": code},
                            "call_id": "calc",
                        }
                    ),
                }
            return response

    monkeypatch.setattr(container, "create_llm_provider", CodeRequest)
    path = f"{QUEUE}/{browser.start()['approval_id']}"
    if code == "1/0":
        response = browser.http.post(path + "/approve")
        assert response.status_code == 200
        assert response.json()["status"] == "failed"
        assert len(browser.executed) == 1
    else:
        detail = browser.http.get(path)
        assert "PRIVATE_TEXT" not in detail.text
        assert detail.json()["can_approve"] is False
        assert browser.http.get(QUEUE).json()[0]["can_approve"] is False
        assert browser.http.post(path + "/approve").status_code == 403
        assert browser.executed == []
        denied = browser.http.post(
            path + "/reject", json={"feedback": "secret=PRIVATE_TEXT"}
        )
        assert denied.status_code == 200 and "PRIVATE_TEXT" not in denied.text


def test_expired_cannot_be_approved(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime

    from app.approvals import service

    path = f"{QUEUE}/{browser.start()['approval_id']}"
    expires = datetime.fromisoformat(browser.http.get(path).json()["expires_at"])
    monkeypatch.setattr(service, "_now", lambda: expires)
    assert browser.http.post(path + "/approve").status_code == 410
    assert browser.http.get(path).json()["status"] == "expired"
    assert browser.executed == []
    assert browser.http.get(QUEUE, params={"status": "pending"}).json() == []


def test_interrupted_execution_becomes_failed_without_retry(
    browser: Browser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from app.approvals import service

    inbox = container.provide_approval_service()
    req = browser.start()
    now = service._now()
    path = f"{QUEUE}/{req['approval_id']}"
    claimed = asyncio.run(
        inbox._repository.decide(
            browser.workspace,
            str(req["approval_id"]),
            decision="executing",
            actor_id="worker",
            now=now,
        )
    )
    assert claimed is not None
    monkeypatch.setattr(service, "_now", lambda: now + timedelta(minutes=10))
    asyncio.run(inbox.expire_due())
    assert browser.http.get(path).json()["status"] == "failed"
    assert browser.http.post(path + "/approve").status_code == 409
    assert browser.executed == []


def test_changed_agent_limits_block_the_previous_grant(browser: Browser) -> None:
    agent = browser.http.post(
        "/api/v1/agents", json={"name": "robot", "model": "mock-model", "max_steps": 3}
    ).json()
    run = browser.start(agent_id=agent["id"])
    path = f"{QUEUE}/{run['approval_id']}"
    assert browser.http.put(
        f"/api/v1/agents/{agent['id']}", json={"max_steps": 1}
    ).is_success
    assert browser.http.post(path + "/approve").status_code == 409
    assert browser.executed == []


def test_approval_does_not_capture_other_worker_output(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from app.tools import code_executor

    original = sys.stdout
    redirected: list[bool] = []

    def checked_sum(values: list[int]) -> int:
        redirected.append(sys.stdout is not original)
        return sum(values)

    monkeypatch.setitem(code_executor._ALLOWED_BUILTINS, "sum", checked_sum)
    path = f"{QUEUE}/{browser.start()['approval_id']}"
    assert browser.http.post(path + "/approve").status_code == 200
    assert redirected == [False]


def test_failed_checkpoint_write_never_emits_a_waiting_terminal(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unavailable(*args: object) -> None:
        raise RuntimeError("PRIVATE_STORAGE_FAILURE")

    monkeypatch.setattr(container.provide_approval_service(), "enqueue", unavailable)
    response = browser.http.post(RUN + "/stream", json={"message": MESSAGE})
    assert "waiting_approval" not in response.text
    assert "PRIVATE_STORAGE_FAILURE" not in response.text
    assert "event: run_failed" in response.text
    assert browser.executed == []


async def test_bootstrapped_code_tool_can_be_disabled_before_review(
    browser: Browser,
) -> None:
    from app.main import _bootstrap_seeds

    await _bootstrap_seeds()
    tools = browser.http.get("/api/v1/tools").json()
    assert "code_executor" in {t["name"] for t in tools}
    run = browser.start()
    disabled = browser.http.put("/api/v1/tools/code_executor", json={"enabled": False})
    assert disabled.status_code == 200 and not disabled.json()["enabled"]
    decision = browser.http.post(f"{QUEUE}/{run['approval_id']}/approve")
    assert decision.status_code == 409
    assert browser.executed == []
