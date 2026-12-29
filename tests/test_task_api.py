"""Authenticated submission, progress, approvals and cancellation end to end."""

import asyncio
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import provide_api_key_service
from app.core import container
from app.core.settings import get_settings
from app.exceptions.base import ProviderError
from app.main import app
from app.providers.mock import MockProvider

TASKS = "/api/v1/tasks"
REPORTS = "/api/v1/benchmarks/prompt-comparisons"
APPROVALS = "/api/v1/agent/approvals"


class ControlledProvider(MockProvider):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []
        self.blocked = threading.Event()
        self.release = threading.Event()
        self.cancelled = threading.Event()

    async def chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        message = str(payload["messages"][-1]["content"])
        self.calls.append(message)
        if "FAIL_PRIVATE" in message:
            raise ProviderError("PRIVATE_PROVIDER_FAULT")
        if "BLOCK_PRIVATE" in message:
            self.blocked.set()
            try:
                while not self.release.is_set():
                    await asyncio.sleep(0.005)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        return await super().chat(payload)


@dataclass
class Session:
    http: TestClient
    provider: ControlledProvider
    workspace: str
    headers: dict[str, str]

    def submit(
        self, message: str, *, headers: dict[str, str] | None = None, **extra: object
    ) -> dict[str, Any]:
        res = self.http.post(
            TASKS, headers=headers or self.headers, json=agent(message, **extra)
        )
        assert res.status_code == 202, res.text
        return dict(res.json())

    def wait(
        self, task_id: str, status: str, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        deadline = time.monotonic() + 6
        while True:
            response = self.http.get(
                f"{TASKS}/{task_id}", headers=headers or self.headers
            )
            assert response.status_code == 200, response.text
            record = response.json()
            if record["status"] == status:
                return dict(record)
            assert time.monotonic() < deadline, record
            time.sleep(0.02)

    def comparison(self, *questions: str) -> dict[str, object]:
        url = "/api/v1/prompts/answer-style"
        for text in ["PRIVATE_BASE", "PRIVATE_CANDIDATE"]:
            assert (
                self.http.post(
                    f"{url}/versions", headers=self.headers, json={"content": text}
                ).status_code
                == 201
            )
        assert self.http.post(
            f"{url}/activate", headers=self.headers, json={"version": 1}
        ).is_success
        item = self.http.post(
            "/api/v1/agents",
            headers=self.headers,
            json={
                "name": "Task evaluator",
                "model": "mock-model",
                "prompt_ref": "answer-style@1",
                "tool_names": ["calculator"],
                "max_steps": 4,
                "temperature": 0.3,
            },
        )
        assert item.status_code == 201, item.text
        return {
            "kind": "prompt_comparison",
            "input": {
                "agent_id": item.json()["id"],
                "prompt_name": "answer-style",
                "baseline_version": 1,
                "candidate_version": 2,
                "cases": [{"message": text} for text in questions],
            },
        }


def register(http: TestClient, name: str) -> dict[str, Any]:
    response = http.post(
        "/api/v1/auth/register",
        json={
            "email": f"{name}@example.org",
            "display_name": name,
            "password": "testing123",
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def agent(message: str, **extra: object) -> dict[str, object]:
    return {"kind": "agent_run", "input": {"message": message, **extra}}


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    provider = ControlledProvider()
    for k, v in {
        "AUTH_STORAGE": "memory",
        "CONVERSATION_STORAGE": "memory",
        "MEMORY_STORAGE": "memory",
        "WORKFLOW_STORAGE": "memory",
        "LLM_PROVIDER": "mock",
        "RAG_ENABLED": "false",
        "TASK_QUEUE_CAPACITY": "2",
        "TASK_WORKERS": "1",
        "RATE_LIMIT_ENABLED": "false",
        "API_KEYS": "legacy",
        "INITIAL_API_KEY": "",
        "ADMIN_API_KEYS": "",
        "QUOTA_DAILY_TOKENS": "0",
    }.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    container.clear_container_cache()
    app.dependency_overrides.pop(provide_api_key_service)
    monkeypatch.setattr(container, "create_llm_provider", lambda: provider)
    try:
        with TestClient(app) as client:
            owner = register(client, "owner")
            try:
                yield Session(
                    client,
                    provider,
                    owner["workspace"]["id"],
                    {"Authorization": f"Bearer {owner['api_key']}"},
                )
            finally:
                provider.release.set()
    finally:
        get_settings.cache_clear()
        container.clear_container_cache()


def test_background_correction_reuses_runtime_and_charges_exactly_once(
    session: Session,
) -> None:
    headers = {**session.headers, "Idempotency-Key": "one-logical-task"}
    job = session.submit("演示自动纠错", headers=headers, max_corrections=2)
    assert job["status"] == "queued" and job["kind"] == "agent_run"
    assert "result" not in job and "input" not in job
    done = session.wait(job["id"], "completed")
    assert done["progress"]["current"] == 3
    assert done["progress"]["corrections"] == 1
    assert done["result"]["answer"] == "已修正计算式，6 × 7 = 42。"
    assert done["result"]["total_tokens"] == 45
    assert not done["result"]["replay_available"]
    assert done["created_at"] <= done["started_at"] <= done["finished_at"]
    again = session.submit("演示自动纠错", headers=headers, max_corrections=2)
    assert again["id"] == job["id"] and again["status"] == "completed"
    assert (
        session.http.post(TASKS, headers=headers, json=agent("other")).status_code
        == 409
    )
    assert len(session.provider.calls) == 3
    assert (
        session.http.get("/api/v1/usage", headers=session.headers).json()[
            "total_tokens"
        ]
        == 45
    )
    public = session.http.get(TASKS, headers=session.headers)
    assert len(public.json()) == 1
    assert (
        session.http.get(
            TASKS + "?kind=prompt_comparison", headers=session.headers
        ).json()
        == []
    )
    assert (
        session.http.get(TASKS + "?kind=other", headers=session.headers).status_code
        == 422
    )
    for forbidden in [
        "42。",
        "演示自动纠错",
        "key_hash",
        "fingerprint",
        "requester_id",
        "payload",
        "feedback:",
    ]:
        assert forbidden not in public.text
    assert (
        session.http.post(f"{TASKS}/{job['id']}/cancel", headers=headers).status_code
        == 409
    )


def test_queued_cancel_frees_capacity_and_running_cancel_reaches_provider(
    session: Session,
) -> None:
    first = session.submit("BLOCK_PRIVATE")
    assert session.provider.blocked.wait(3)
    queued = session.submit("NEVER_RUN_PRIVATE")
    full = session.http.post(TASKS, headers=session.headers, json=agent("over"))
    assert full.status_code == 429
    assert full.headers["retry-after"] == "5"
    items = session.http.get(TASKS, headers=session.headers)
    assert [item["status"] for item in items.json()] == ["queued", "running"]
    assert "PRIVATE" not in items.text
    for _ in range(2):
        cancelled = session.http.post(
            f"{TASKS}/{queued['id']}/cancel", headers=session.headers
        )
        assert (
            cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
        )
    third = session.submit("third")
    stopping = session.http.post(
        f"{TASKS}/{first['id']}/cancel", headers=session.headers
    )
    assert stopping.status_code == 200 and stopping.json()["status"] == "cancelling"
    assert session.provider.cancelled.wait(3)
    assert session.wait(first["id"], "cancelled")["result"] is None
    assert session.wait(third["id"], "completed")["result"]["total_tokens"] == 15
    assert len(session.provider.calls) == 2
    assert "NEVER_RUN_PRIVATE" not in "".join(session.provider.calls)
    assert (
        session.http.get(TASKS + "?limit=1&offset=1", headers=session.headers).json()[
            0
        ]["id"]
        == queued["id"]
    )


def test_member_and_workspace_isolation_and_revocation_before_claim(
    session: Session,
) -> None:
    other = register(session.http, "other")
    members = f"/api/v1/workspaces/{session.workspace}/members"
    assert session.http.post(
        members,
        headers=session.headers,
        json={"email": "other@example.org", "role": "member"},
    ).is_success
    account = {"Authorization": f"Bearer {other['api_key']}"}
    member = {**account, "X-Workspace-Id": session.workspace}
    first = session.submit("BLOCK_PRIVATE")
    assert session.provider.blocked.wait(3)
    queued = session.submit("MUST_NOT_RUN", headers=member)
    path = f"{TASKS}/{queued['id']}"
    for outsider in (session.headers, account):
        assert session.http.get(path, headers=outsider).status_code == 404
        assert session.http.post(path + "/cancel", headers=outsider).status_code == 404
        assert all(
            r["id"] != queued["id"]
            for r in session.http.get(TASKS, headers=outsider).json()
        )
    assert session.http.put(
        f"{members}/{other['user']['id']}",
        headers=session.headers,
        json={"role": "viewer"},
    ).is_success
    assert (
        session.http.post(TASKS, headers=member, json=agent("read-only")).status_code
        == 403
    )
    assert session.http.post(path + "/cancel", headers=member).status_code == 403
    session.provider.release.set()
    session.wait(first["id"], "completed")
    assert (
        session.wait(queued["id"], "failed", member)["error_code"] == "access_revoked"
    )
    assert len(session.provider.calls) == 1


def test_revoked_fixed_key_cannot_start_queued_work(session: Session) -> None:
    keys = "/api/v1/auth/keys"
    created = session.http.post(
        keys, headers=session.headers, json={"name": "worker"}
    ).json()
    fixed = {"Authorization": f"Bearer {created['raw_key']}"}
    first = session.submit("BLOCK_PRIVATE")
    assert session.provider.blocked.wait(3)
    queued = session.submit("DO_NOT_EXECUTE", headers=fixed)
    assert (
        session.http.get(f"{TASKS}/{queued['id']}", headers=session.headers).status_code
        == 404
    )
    assert session.http.get(f"{TASKS}/{first['id']}", headers=fixed).status_code == 404
    assert session.http.delete(
        f"{keys}/{created['key_hash_prefix']}", headers=session.headers
    ).is_success
    session.provider.release.set()
    session.wait(first["id"], "completed")
    session.wait(session.submit("after revoke")["id"], "completed")
    assert all("DO_NOT_EXECUTE" not in message for message in session.provider.calls)
    assert session.http.get(TASKS, headers=fixed).status_code == 401


@pytest.mark.parametrize("approve", [True, False])
def test_background_approvals_leave_the_worker_free_and_follow_the_original_run(
    session: Session,
    approve: bool,
) -> None:
    job = session.submit("演示人工审批")
    waiting = session.wait(job["id"], "waiting_approval")
    assert waiting["result"]["total_tokens"] == 15 and not waiting["finished_at"]
    approval_id = waiting["result"]["approval_id"]
    path = f"{TASKS}/{job['id']}"
    assert (
        session.http.post(path + "/cancel", headers=session.headers).status_code == 409
    )
    session.wait(session.submit("independent")["id"], "completed")
    action = "approve" if approve else "reject"
    decided = session.http.post(
        f"{APPROVALS}/{approval_id}/{action}", headers=session.headers, json={}
    )
    assert decided.status_code == 200, decided.text
    final = session.wait(job["id"], "completed" if approve else "stopped")
    assert final["result"]["run_id"] == waiting["result"]["run_id"]
    assert not final["result"]["approval_id"]
    if approve:
        assert final["progress"]["current"] == 2
        assert "step_count" not in decided.text
        assert (
            final["result"]["total_tokens"] == 30 and "10" in final["result"]["answer"]
        )
    else:
        assert final["result"]["stop_reason"] == "approval_rejected"
        assert final["result"]["answer"] is None
    assert "sum([" not in session.http.get(path, headers=session.headers).text
    assert (
        session.http.get(TASKS, headers=session.headers).json()[-1]["status"]
        == final["status"]
    )


def test_comparison_progress_and_reusable_report(session: Session) -> None:
    request = session.comparison("PRIVATE_FIRST", "BLOCK_PRIVATE")
    job = session.http.post(TASKS, headers=session.headers, json=request)
    assert job.status_code == 202, job.text
    assert session.provider.blocked.wait(3)
    task_id = job.json()["id"]
    running = session.wait(task_id, "running")
    assert running["progress"]["current"] == 2 and running["progress"]["total"] == 4
    session.provider.release.set()
    complete = session.wait(task_id, "completed")
    assert complete["progress"]["current"] == 4
    assert complete["result"]["total_tokens"] == 60
    report = session.http.get(
        f"{REPORTS}/{complete['result']['comparison_id']}", headers=session.headers
    )
    assert report.status_code == 200 and len(report.json()["cases"]) == 2
    assert "PRIVATE" not in report.text + str(complete)
    assert (
        session.http.get("/api/v1/usage", headers=session.headers).json()[
            "total_tokens"
        ]
        == 60
    )


def test_cancelled_comparison_publishes_no_partial_report_or_extra_calls(
    session: Session,
) -> None:
    request = session.comparison("PRIVATE_FIRST", "BLOCK_PRIVATE", "SKIP_THIS")
    job = session.http.post(TASKS, headers=session.headers, json=request)
    assert job.status_code == 202, job.text
    assert session.provider.blocked.wait(3)
    task_id = job.json()["id"]
    assert session.http.post(
        f"{TASKS}/{task_id}/cancel", headers=session.headers
    ).is_success
    assert session.provider.cancelled.wait(3)
    final = session.wait(task_id, "cancelled")
    assert final["progress"]["current"] == 2 and final["progress"]["total"] == 6
    assert not final["result"] and len(session.provider.calls) == 3
    assert not session.http.get(REPORTS, headers=session.headers).json()
    assert (
        session.http.get("/api/v1/usage", headers=session.headers).json()[
            "total_tokens"
        ]
        == 30
    )


def test_failures_are_bounded_and_private(session: Session) -> None:
    task = session.submit("FAIL_PRIVATE")
    failed = session.wait(task["id"], "failed")
    assert failed["error_code"] == "provider_failed" and failed["result"] is None
    assert "PRIVATE" not in str(failed)
    assert (
        session.http.get(TASKS, headers={"Authorization": "Bearer legacy"}).status_code
        == 403
    )
    assert session.http.get(TASKS).status_code == 401
    assert (
        session.http.get(TASKS + "/not-an-id", headers=session.headers).status_code
        == 422
    )
    assert (
        session.http.get(TASKS + "?limit=101", headers=session.headers).status_code
        == 422
    )
    assert (
        session.http.post(
            TASKS,
            headers={**session.headers, "Idempotency-Key": "bad key"},
            json=agent("test"),
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "body",
    [
        agent("   "),
        agent("PRIVATE", max_corrections=4),
        agent("PRIVATE", thread_id="secret"),
        {"kind": "unknown", "input": {"message": "PRIVATE"}},
        {"kind": "prompt_comparison", "input": {"cases": []}},
        {**agent("PRIVATE"), "workspace_id": "bad"},
    ],
)
def test_invalid_tasks_are_rejected_without_echoing_input(
    session: Session, body: dict[str, object]
) -> None:
    response = session.http.post(TASKS, headers=session.headers, json=body)
    assert response.status_code == 422
    assert "PRIVATE" not in response.text
    assert session.http.get(TASKS, headers=session.headers).json() == []
    assert session.provider.calls == []


@pytest.mark.parametrize("demote", [False, True])
def test_approval_in_progress_and_recheck_before_publication(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    demote: bool,
) -> None:
    import json
    from concurrent.futures import ThreadPoolExecutor

    member = register(session.http, "requester")
    members = f"/api/v1/workspaces/{session.workspace}/members"
    assert session.http.post(
        members,
        headers=session.headers,
        json={"email": "requester@example.org", "role": "member"},
    ).is_success
    requester = {
        "Authorization": f"Bearer {member['api_key']}",
        "X-Workspace-Id": session.workspace,
    }
    job = session.submit("演示人工审批", headers=requester)
    pause = session.wait(job["id"], "waiting_approval", requester)
    approval = pause["result"]["approval_id"]
    original = session.provider.chat

    async def hold(payload: dict[str, Any]) -> dict[str, Any]:
        session.provider.blocked.set()
        while not session.provider.release.is_set():
            await asyncio.sleep(0.005)
        reply = await original(payload)
        reply["message"]["content"] = json.dumps(
            {"type": "final_answer", "answer": "A" * 1400}
        )
        return reply

    monkeypatch.setattr(session.provider, "chat", hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            session.http.post,
            f"{APPROVALS}/{approval}/approve",
            headers=session.headers,
            json={},
        )
        try:
            assert session.provider.blocked.wait(3)
            observed = session.http.get(
                f"{TASKS}/{job['id']}", headers=requester
            ).json()
            if demote:
                assert session.http.put(
                    f"{members}/{member['user']['id']}",
                    headers=session.headers,
                    json={"role": "viewer"},
                ).is_success
            assert session.http.get(TASKS, headers=requester).is_success
        finally:
            session.provider.release.set()
        response = pending.result(timeout=3)
    if demote:
        assert response.status_code == 403
        done = session.wait(job["id"], "failed", requester)
        assert done["result"]["answer"] is None
        assert done["result"]["total_tokens"] is None
        assert done["result"]["stop_reason"] == "approval_failed"
    else:
        assert response.is_success
        done = session.wait(job["id"], "completed", requester)
        assert (
            done["result"]["answer_truncated"] and len(done["result"]["answer"]) == 1200
        )
    assert observed["status"] == "resuming"
    assert not observed["finished_at"] and not observed["result"]["stop_reason"]


def test_provider_failure_after_approval_keeps_entered_step_and_unknown_total(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = session.submit("演示人工审批")
    approval = session.wait(job["id"], "waiting_approval")["result"]["approval_id"]

    async def fail(payload: dict[str, Any]) -> dict[str, Any]:
        raise ProviderError("PRIVATE_RESUME_ERROR")

    monkeypatch.setattr(session.provider, "chat", fail)
    response = session.http.post(
        f"{APPROVALS}/{approval}/approve", headers=session.headers, json={}
    )
    assert response.is_success, response.text
    failed = session.wait(job["id"], "failed")
    assert failed["progress"]["current"] == 2
    assert failed["result"]["total_tokens"] is None
    assert "PRIVATE" not in str(failed)


def test_replay_of_legacy_raw_answers_remains_bounded_and_redacted() -> None:
    from app.services.agent_run_record_service import project_run_response

    data = project_run_response(
        {
            "run_id": "a" * 32,
            "request_id": "req",
            "api_key_prefix": "prefix",
            "api_key_name": "name",
            "model": "mock",
            "status": "completed",
            "stop_reason": "direct_answer",
            "response": {"answer": "api_key=PRIVATE_CREDENTIAL " + "A" * 1300},
        }
    )
    assert "PRIVATE_CREDENTIAL" not in data.model_dump_json()
    assert len(str(data.response["answer"])) <= 1200
    assert data.response["answer_truncated"] is True


def test_admin_projection_also_protects_older_run_answers() -> None:
    from app.db.models import AgentRunRecordTable
    from app.services.agent_run_record_service import public_run_payload

    row = AgentRunRecordTable(
        run_id="run",
        request_id="request",
        api_key_hash="a" * 64,
        api_key_name="owner",
        model="mock",
        status="completed",
        stop_reason="direct_answer",
        payload={
            "answer": "api_key=PRIVATE_CREDENTIAL " + "X" * 1300,
            "agent_id": "preserved",
        },
    )
    data = public_run_payload(row)
    assert "PRIVATE_CREDENTIAL" not in str(data)
    assert "PRIVATE_CREDENTIAL" in str(row.payload["answer"])
    assert data["response"]["agent_id"] == "preserved"
    assert data["response"]["answer_truncated"] is True


def test_persistence_error_cannot_escape_with_private_bind_parameters(
    session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from unittest.mock import MagicMock

    from sqlalchemy.exc import StatementError

    from app.tasks.postgres import PostgresTaskRepository

    sessions = MagicMock()
    sessions.begin.side_effect = StatementError(
        "database write failed",
        "INSERT INTO background_tasks VALUES (:payload)",
        {"payload": {"message": "PRIVATE_INPUT_ON_ERROR"}},
        RuntimeError("database unavailable"),
    )
    monkeypatch.setattr(
        app.state.task_center, "_store", PostgresTaskRepository(sessions)
    )
    response = session.http.post(
        TASKS, headers=session.headers, json=agent("PRIVATE_INPUT_ON_ERROR")
    )
    assert response.status_code == 503
    assert "PRIVATE_INPUT_ON_ERROR" not in response.text + caplog.text
    assert response.json()["code"] == "TASK_UNAVAILABLE"
    assert not session.provider.calls


def test_follow_multiple_approvals_without_polling_between_decisions(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    original = session.provider.chat

    async def next_approval(payload: dict[str, Any]) -> dict[str, Any]:
        reply = await original(payload)
        if len(session.provider.calls) == 2:
            reply["message"]["content"] = json.dumps(
                {
                    "type": "tool_call",
                    "call_id": "again",
                    "name": "code_executor",
                    "arguments": {"code": "2+3"},
                }
            )
        return reply

    monkeypatch.setattr(session.provider, "chat", next_approval)
    job = session.submit("演示人工审批")
    pause = session.wait(job["id"], "waiting_approval")
    first = pause["result"]["approval_id"]
    outcome = session.http.post(
        f"{APPROVALS}/{first}/approve", headers=session.headers, json={}
    )
    assert outcome.status_code == 200
    second = outcome.json()["result"]["approval_id"]
    assert second and second != first
    assert session.http.post(
        f"{APPROVALS}/{second}/approve", headers=session.headers, json={}
    ).is_success
    done = session.wait(job["id"], "completed")
    assert done["result"]["run_id"] == pause["result"]["run_id"]
    assert done["progress"]["current"] == 3
    assert done["result"]["total_tokens"] == 45 and not done["result"]["approval_id"]
    assert len(session.provider.calls) == 3


def test_waiting_page_uses_one_scoped_query_and_handles_expiry(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.approvals import service as approvals
    from app.approvals.repository import ApprovalOutcome, InMemoryApprovalRepository

    ids = set()
    for _ in range(2):
        job = session.submit("演示人工审批")
        task = session.wait(job["id"], "waiting_approval")
        ids.add(task["result"]["approval_id"])
    reads: list[set[str]] = []
    original = InMemoryApprovalRepository.task_outcomes

    async def track(
        self: InMemoryApprovalRepository, space: str, user: str, refs: set[str]
    ) -> dict[str, ApprovalOutcome]:
        reads.append(refs)
        return await original(self, space, user, refs)

    monkeypatch.setattr(InMemoryApprovalRepository, "task_outcomes", track)
    response = session.http.get(TASKS, headers=session.headers)
    assert response.is_success and reads == [ids]
    future = datetime.now(UTC) + timedelta(hours=2)
    monkeypatch.setattr(approvals, "_now", lambda: future)
    assert all(
        row["status"] == "stopped"
        for row in session.http.get(TASKS, headers=session.headers).json()
    )
    expired = session.wait(job["id"], "stopped")
    assert expired["result"]["stop_reason"] == "approval_expired"
    assert expired["result"]["total_tokens"] == 15 and len(session.provider.calls) == 2


@pytest.fixture
def missing_history(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from functools import lru_cache

    reads: list[str] = []

    class OfflineHistory:
        async def save(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("PRIVATE_RECORD_DETAIL")

        async def get_run(self, run_id: str, *, owner_scope: str) -> None:
            reads.append(run_id)
            raise RuntimeError("PRIVATE_RECORD_DETAIL")

    monkeypatch.setattr(
        container, "provide_agent_run_record_service", lru_cache()(OfflineHistory)
    )
    return reads


@pytest.mark.parametrize(
    ("message", "status"), [("test", "completed"), ("演示人工审批", "waiting_approval")]
)
def test_missing_replay_does_not_lose_an_answer_or_approval(
    missing_history: list[str],
    session: Session,
    message: str,
    status: str,
) -> None:
    job = session.submit(message)
    deadline = time.monotonic() + 3
    while True:
        task = session.http.get(f"{TASKS}/{job['id']}", headers=session.headers).json()
        if task["status"] not in ("queued", "running", "finalizing"):
            break
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert task["status"] == status
    assert task["result"]["replay_available"] is False and not missing_history
    if status == "completed":
        assert task["result"]["answer"]
    else:
        approval = task["result"]["approval_id"]
        assert session.http.get(
            f"{APPROVALS}/{approval}", headers=session.headers
        ).is_success
