"""Prompt comparisons use the real agent, storage and workspace boundaries."""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import provide_api_key_service
from app.auth.memory_repository import create_in_memory_repository
from app.auth.service import APIKeyService
from app.billing.seeds import FREE_PLAN_ID, seed_billing_plans
from app.core import container
from app.core.settings import get_settings
from app.main import app
from app.providers.mock import MockProvider

PATH = "/api/v1/benchmarks/prompt-comparisons"
PROMPT = "/api/v1/prompts/answer-style"
AGENTS = "/api/v1/agents"


class ScriptedProvider(MockProvider):
    """Only the network boundary is replaced. The tool really executes."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    async def chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        system = payload["messages"][0]["content"]
        transcript = payload["messages"][-1]["content"]
        self.calls.append(system)
        if "interrupt batch" in transcript:
            raise asyncio.CancelledError
        baseline = "BASE_PRIVATE" in system
        decision: dict[str, object] = {
            "type": "final_answer",
            "answer": "ANSWER_PRIVATE",
        }
        if "compute" in transcript and baseline and "tool:" not in transcript:
            decision = {
                "type": "tool_call",
                "name": "calculator",
                "call_id": "one",
                "arguments": {"expression": "17+23"},
            }
        if "improve" in transcript and not baseline:
            decision["answer"] = "TARGET_PRIVATE"
        if "invalid" in transcript and baseline:
            decision = {"type": "SECRET_DECISION"}
        result = await super().chat(payload)
        result["message"]["content"] = json.dumps(decision)
        if "unknown" in transcript and not baseline:
            result.pop("eval_count")
        return result


@dataclass
class Session:
    http: TestClient
    provider: ScriptedProvider
    agent_id: str
    workspace_id: str

    def body(self, **updates: object) -> dict[str, object]:
        return {
            "agent_id": self.agent_id,
            "prompt_name": "answer-style",
            "baseline_version": 1,
            "candidate_version": 2,
            **updates,
        }


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    get_settings.cache_clear()
    container.clear_container_cache()
    provider = ScriptedProvider()
    monkeypatch.setattr(container, "create_llm_provider", lambda: provider)
    keys = APIKeyService(create_in_memory_repository("legacy"))
    app.dependency_overrides[provide_api_key_service] = lambda: keys
    client = TestClient(app)
    try:
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "email": "eval@test.com",
                "password": "secret123",
                "display_name": "A",
            },
        ).json()
        client.headers["Authorization"] = f"Bearer {registered['api_key']}"
        for content in ["BASE_PRIVATE", "CANDIDATE_PRIVATE"]:
            response = client.post(f"{PROMPT}/versions", json={"content": content})
            assert response.status_code == 201
        assert client.post(f"{PROMPT}/activate", json={"version": 1}).is_success
        agent = client.post(
            AGENTS,
            json={
                "name": "Evaluator",
                "model": "mock-model",
                "prompt_ref": "answer-style@1",
                "tool_names": ["calculator"],
                "max_steps": 4,
                "temperature": 0.3,
            },
        )
        assert agent.status_code == 201
        yield Session(
            client, provider, agent.json()["id"], registered["workspace"]["id"]
        )
    finally:
        client.close()
        container.clear_container_cache()
        get_settings.cache_clear()


def test_pair_scores_real_tools_and_answers_without_changing_live_agent(
    session: Session,
) -> None:
    http = session.http
    before = http.get(AGENTS).json()
    cases = [
        {"message": "compute INPUT_PRIVATE", "expected_tool_calls": ["calculator"]},
        {"message": "improve", "expected_answer_contains": "TARGET_PRIVATE"},
    ]
    response = http.post(PATH, json=session.body(cases=cases))
    assert response.status_code == 201, response.text
    detail = response.json()
    assert detail["task_set"] == "custom"
    assert detail["task_count"] == 2
    assert detail["agent_name"] == "Evaluator"
    assert detail["tool_names"] == ["calculator"]
    assert detail["temperature"] == 0.3
    assert detail["max_steps"] == 4
    assert detail["baseline"]["task_completion_rate"] == 1
    assert detail["candidate"]["pass_rate"] == 0.5
    assert detail["baseline"]["tool_call_accuracy"] == 1
    assert detail["candidate"]["tool_call_accuracy"] == 0
    assert detail["baseline"]["total_tokens"] == 45
    assert detail["candidate"]["average_tokens"] == 15
    assert detail["delta"]["average_steps"] == -0.5
    assert detail["delta"]["total_tokens"] == -15
    assert detail["delta"]["tool_call_accuracy"] == -1
    assert detail["regression_count"] == detail["improvement_count"] == 1
    assert [c["change"] for c in detail["cases"]] == ["regression", "improvement"]
    assert detail["cases"][0]["candidate"]["reason"]
    assert detail["cases"][0]["baseline"]["tool_calls"] == ["calculator"]
    assert detail["cases"][1]["baseline"]["answer_matched"] is False
    assert detail["cases"][1]["candidate"]["tools_matched"] is None
    assert len(session.provider.calls) == 5
    assert http.get(AGENTS).json() == before
    assert http.get("/api/v1/prompts").json()[0]["active_version"] == 1
    assert http.get("/api/v1/usage").json()["total_tokens"] == 75
    assert http.get("/api/v1/conversations").json() == []
    assert http.get("/api/v1/benchmarks/runs").json() == []
    assert "_PRIVATE" not in response.text
    assert "17+23" not in response.text
    assert http.get(f"{PATH}/{detail['id']}").json() == detail
    summaries = http.get(PATH, params={"prompt_name": "answer-style"}).json()
    assert summaries == [{k: v for k, v in detail.items() if k != "cases"}]
    assert http.get(PATH, params={"prompt_name": "other"}).json() == []
    assert http.get(PATH, params={"agent_id": str(uuid4())}).json() == []
    audit = asyncio.run(
        container.provide_audit_service().list_events(
            workspace_id=session.workspace_id, action="prompt.compare"
        )
    )
    assert len(audit) == 1 and "_PRIVATE" not in str(audit[0].after)


def test_unknown_usage_and_failed_decisions_are_not_fabricated(
    session: Session,
) -> None:
    cases = [
        {
            "message": "invalid unknown INPUT_PRIVATE",
            "expected_tool_calls": [],
            "expected_answer_contains": "ANSWER_PRIVATE",
        }
    ]
    result = session.http.post(PATH, json=session.body(cases=cases))
    assert result.status_code == 201
    detail = result.json()
    assert detail["baseline"]["task_completion_rate"] == 0
    assert detail["baseline"]["average_steps"] is None
    assert detail["baseline"]["average_latency_ms"] is None
    assert detail["candidate"]["total_tokens"] is None
    assert detail["delta"]["average_tokens"] is None
    assert detail["delta"]["total_tokens"] is None
    assert detail["cases"][0]["baseline"]["reason"] == "模型决策格式无效"
    assert "SECRET_DECISION" not in result.text
    assert "_PRIVATE" not in result.text


def test_default_cases_and_history_are_stable_after_agent_deletion(
    session: Session,
) -> None:
    client = session.http
    tasks = client.get(f"{PATH}/default-cases")
    assert tasks.status_code == 200 and len(tasks.json()) == 3
    result = client.post(PATH, json=session.body())
    assert result.status_code == 201
    detail = result.json()
    assert detail["task_set"] == "default"
    assert detail["task_count"] == 3
    assert detail["baseline"]["pass_rate"] == 0
    assert detail["baseline"]["total_tokens"] == 45
    again = client.post(PATH, json=session.body(cases=tasks.json())).json()
    assert again["dataset_id"] == detail["dataset_id"]
    assert client.delete(f"{AGENTS}/{session.agent_id}").is_success
    assert client.get(f"{PATH}/{detail['id']}").json() == detail
    assert client.get(PATH).json()[0]["id"] == again["id"]


def test_comparisons_are_workspace_scoped_and_never_fall_back_to_another_tenant(
    session: Session,
) -> None:
    client = session.http
    saved = client.post(PATH, json=session.body(cases=[{"message": "test"}]))
    assert saved.status_code == 201
    original = saved.json()
    assert original["baseline"]["tool_call_accuracy"] is None
    second = client.post("/api/v1/workspaces", json={"name": "Other"}).json()["id"]
    client.headers["X-Workspace-Id"] = second
    assert client.get(PATH).json() == []
    assert client.get(f"{PATH}/{original['id']}").status_code == 404
    agent = client.post(AGENTS, json={"name": "Other", "model": "mock"}).json()
    assert client.post(PATH, json=session.body(agent_id=agent["id"])).status_code == 404
    for content in ["first", "second"]:
        assert client.post(f"{PROMPT}/versions", json={"content": content}).is_success
    assert client.post(PATH, json=session.body()).status_code == 404
    assert len(session.provider.calls) == 2
    assert client.post(PATH, json=session.body(agent_id=agent["id"])).status_code == 201
    assert client.get(f"{PROMPT}/versions").json()[0]["is_active"] is False
    del client.headers["X-Workspace-Id"]
    client.headers["Authorization"] = "Bearer legacy"
    assert client.get(PATH).status_code == 403
    assert client.post(PATH, json=session.body()).status_code == 403


@pytest.mark.parametrize(
    "updates",
    [
        {"candidate_version": 1},
        {"baseline_version": True},
        {"baseline_version": 0},
        {"cases": []},
        {"cases": [{"message": "x"}] * 11},
        {"cases": [{"message": "  "}]},
        {"cases": [{"message": "x", "expected_answer_contains": " "}]},
        {"cases": [{"message": "x", "expected_tool_calls": ["bad name"]}]},
        {"cases": [{"message": "x", "expected_tool_calls": ["x", "x"]}]},
        {"cases": [{"message": "x", "system_prompt": "not permitted"}]},
        {"workspace_id": "forged"},
        {"model": "not allowed"},
    ],
)
def test_invalid_comparison_rejected_before_model_calls(
    session: Session, updates: dict[str, object]
) -> None:
    assert session.http.post(PATH, json=session.body(**updates)).status_code == 422
    assert session.provider.calls == []
    assert session.http.get(PATH).json() == []


def test_missing_version_and_disabled_agent_fail_before_any_run(
    session: Session,
) -> None:
    client = session.http
    assert client.post(PATH, json=session.body(candidate_version=99)).status_code == 404
    assert client.put(
        f"{AGENTS}/{session.agent_id}", json={"enabled": False}
    ).is_success
    assert client.post(PATH, json=session.body()).status_code == 422
    assert session.provider.calls == []
    assert client.get(PATH).json() == []


async def test_plan_without_benchmark_cannot_launch(session: Session) -> None:
    await seed_billing_plans(container.provide_billing_repository())
    await container.provide_plan_service().assign_plan(
        session.workspace_id, FREE_PLAN_ID
    )
    assert session.http.post(PATH, json=session.body()).status_code == 403
    assert session.provider.calls == []


async def test_cancelled_runtime_stops_before_the_next_version(
    session: Session,
) -> None:
    from app.audit.service import AuditActor
    from app.auth.identity import IdentityContext
    from app.auth.models import APIKey
    from app.core.context import RequestContext
    from app.evals.prompt_comparison import PromptComparisonRunner
    from app.schemas.prompt_comparison import PromptComparisonRequest

    key = APIKey("test", "test", workspace_id=session.workspace_id)
    identity = IdentityContext(None, session.workspace_id, None, key.key, "member")
    repository = container.provide_prompt_comparison_repository()
    runner = PromptComparisonRunner(
        container.provide_agent_service(),
        container.provide_prompt_registry(),
        repository,
        container.provide_entitlement_service(),
        container.provide_audit_service(),
    )
    with pytest.raises(asyncio.CancelledError):
        await runner.run(
            PromptComparisonRequest.model_validate(
                session.body(cases=[{"message": "interrupt batch"}])
            ),
            context=RequestContext("test", identity=identity),
            api_key=key,
            actor=AuditActor(workspace_id=session.workspace_id),
        )
    assert len(session.provider.calls) == 1
    assert await repository.list_runs(session.workspace_id) == []


async def test_global_versions_are_never_mixed_into_local_drafts(
    session: Session,
) -> None:
    registry = container.provide_prompt_registry()
    await registry.seed("shared", "GLOBAL_ONE")
    await registry.create_version("shared", "GLOBAL_TWO")
    body = session.body(prompt_name="shared", cases=[{"message": "one"}])
    assert session.http.post(PATH, json=body).status_code == 201
    assert "GLOBAL_ONE" in session.provider.calls[0]
    assert "GLOBAL_TWO" in session.provider.calls[1]
    await registry.create_version(
        "shared", "local one", workspace_id=session.workspace_id
    )
    assert session.http.post(PATH, json=body).status_code == 404
    assert len(session.provider.calls) == 2
    await registry.create_version(
        "shared", "local two", workspace_id=session.workspace_id
    )
    assert session.http.post(PATH, json=body).status_code == 201
    assert "local one" in session.provider.calls[2]
    assert "local two" in session.provider.calls[3]
    assert (
        await registry.render("shared", workspace_id=session.workspace_id)
        == "GLOBAL_ONE"
    )


def test_quota_denial_does_not_save_a_partial_comparison(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUOTA_DAILY_TOKENS", "1")
    get_settings.cache_clear()
    response = session.http.post(PATH, json=session.body())
    assert response.status_code == 429
    assert session.provider.calls == []
    assert session.http.get(PATH).json() == []


def test_viewer_can_inspect_history_but_cannot_launch(session: Session) -> None:
    client = session.http
    result = client.post(PATH, json=session.body(cases=[{"message": "one"}]))
    assert result.status_code == 201
    guest = client.post(
        "/api/v1/auth/register",
        json={
            "email": "guest@example.org",
            "display_name": "Guest",
            "password": "secret123",
        },
    ).json()
    assert client.post(
        f"/api/v1/workspaces/{session.workspace_id}/members",
        json={"email": guest["user"]["email"], "role": "viewer"},
    ).is_success
    client.headers["Authorization"] = f"Bearer {guest['api_key']}"
    client.headers["X-Workspace-Id"] = session.workspace_id
    assert client.get(f"{PATH}/{result.json()['id']}").json() == result.json()
    assert client.post(PATH, json=session.body()).status_code == 403
    assert len(session.provider.calls) == 2
