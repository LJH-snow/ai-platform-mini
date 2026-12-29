"""Approval lifecycle and concurrency across both storage backends."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import cast
from uuid import uuid4

import pytest

from app.approvals.repository import (
    ApprovalRecord,
    ApprovalRepository,
    Decision,
    FinishStatus,
    InMemoryApprovalRepository,
    PostgresApprovalRepository,
)
from app.db.init import dispose_db, init_db
from app.db.session import create_async_session_factory
from app.exceptions.base import ConflictError

_POSTGRES = pytest.mark.skipif(
    not os.getenv("INTEGRATION_TEST"),
    reason="Set INTEGRATION_TEST=1 to run PostgreSQL integration tests",
)
_NOW = datetime(2026, 12, 1, 9, tzinfo=timezone(timedelta(hours=8)))


@asynccontextmanager
async def _database() -> AsyncIterator[str]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine") as pg:
        url = pg.get_connection_url().replace("psycopg2", "asyncpg")
        await init_db(url)
        try:
            yield url
        finally:
            await dispose_db()


@pytest.fixture(params=["memory", pytest.param("postgres", marks=_POSTGRES)])
async def repo(request: pytest.FixtureRequest) -> AsyncIterator[ApprovalRepository]:
    if request.param == "memory":
        yield InMemoryApprovalRepository()
    else:
        async with _database():
            yield PostgresApprovalRepository(create_async_session_factory())


def _record(
    *, workspace: str = "team", user: str = "owner", offset: int = 0
) -> ApprovalRecord:
    created_at = _NOW + timedelta(seconds=offset)
    return ApprovalRecord(
        id=uuid4().hex,
        workspace_id=workspace,
        run_id=uuid4().hex,
        step_index=1,
        requester_id=user,
        tool_name="code_executor",
        risk_level="high",
        created_at=created_at,
        expires_at=created_at + timedelta(minutes=5),
        checkpoint={"args": {"code": "private_code"}},
    )


@_POSTGRES
async def test_pending_approval_survives_database_reinitialization() -> None:
    async with _database() as url:
        item = _record()
        await PostgresApprovalRepository(create_async_session_factory()).create(item)
        await dispose_db()
        await init_db(url)
        restored = PostgresApprovalRepository(create_async_session_factory())
        assert await restored.get("team", item.id) == item
        assert await restored.decide(
            "team", item.id, decision="executing", actor_id="admin", now=_NOW
        )
        await dispose_db()
        await init_db(url)
        restarted = PostgresApprovalRepository(create_async_session_factory())
        assert (
            await restarted.decide(
                "team", item.id, decision="executing", actor_id="admin", now=_NOW
            )
            is None
        )


async def test_checkpoint_is_private_and_claim_is_single_use(
    repo: ApprovalRepository,
) -> None:
    item = _record()
    await repo.create(item)
    item.checkpoint.clear()
    stored = await repo.get("team", item.id)
    assert stored is not None and stored.created_at.tzinfo == UTC
    assert "private_code" not in repr(stored)
    assert stored.checkpoint == {"args": {"code": "private_code"}}
    args = stored.checkpoint["args"]
    assert isinstance(args, dict)
    args.clear()
    assert not await repo.finish("team", item.id, status="failed", result=None)
    assert (
        await repo.decide(
            "other", item.id, decision="executing", actor_id="a", now=_NOW
        )
        is None
    )
    assert await repo.get("other", item.id) is None
    claims = await asyncio.gather(
        *(
            repo.decide(
                "team", item.id, decision="executing", actor_id=f"admin-{i}", now=_NOW
            )
            for i in range(8)
        )
    )
    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1
    winner = winners[0]
    assert winner.checkpoint == {"args": {"code": "private_code"}}
    assert winner.status == "executing"
    assert winner.decided_at == _NOW
    assert winner.decided_by == f"admin-{claims.index(winner)}"
    assert await repo.get("team", item.id) == replace(winner, checkpoint={})
    assert not await repo.finish("other", item.id, status="approved", result={})
    payload = {"details": ["private_answer"]}
    assert await repo.finish("team", item.id, status="approved", result=dict(payload))
    payload["details"].clear()
    assert not await repo.finish("team", item.id, status="failed", result=None)
    saved = await repo.get("team", item.id)
    assert saved is not None and saved.status == "approved"
    assert saved.result == {"details": ["private_answer"]}
    assert "private_answer" not in repr(saved)
    saved.result.clear()
    assert await repo.list_records("team") == [replace(saved, result=None)]
    fresh = await repo.get("team", item.id)
    assert fresh is not None and fresh.result == {"details": ["private_answer"]}


async def test_expiry_is_inclusive_and_scoped(repo: ApprovalRepository) -> None:
    first, later, other = _record(), _record(offset=1), _record(workspace="other")
    for item in (later, other, first):
        await repo.create(item)
    assert await repo.due("team", first.expires_at - timedelta(microseconds=1)) == []
    assert await repo.due("team", first.expires_at) == [first.id]
    assert await repo.due("team", later.expires_at, limit=1) == [first.id]
    assert (
        await repo.decide("team", first.id, decision="expired", actor_id=None, now=_NOW)
        is None
    )
    assert (
        await repo.decide(
            "team",
            first.id,
            decision="executing",
            actor_id="admin",
            now=first.expires_at,
        )
        is None
    )
    assert (
        await repo.decide(
            "team",
            first.id,
            decision="rejected",
            actor_id="admin",
            now=first.expires_at,
        )
        is None
    )
    expired = await repo.decide(
        "team", first.id, decision="expired", actor_id=None, now=first.expires_at
    )
    assert expired is not None and expired.checkpoint == first.checkpoint
    assert await repo.get("team", first.id) == replace(
        expired, status="expired", checkpoint={}
    )
    assert await repo.due("team", later.expires_at) == [later.id]
    assert await repo.due("other", later.expires_at) == [other.id]


async def test_listing_filters_before_limiting_and_hides_snapshots(
    repo: ApprovalRepository,
) -> None:
    old, current, rejected, foreign = (
        _record(),
        _record(offset=10),
        _record(offset=20, user="guest"),
        _record(workspace="other", offset=30),
    )
    for item in (foreign, current, rejected, old):
        await repo.create(item)
    decision = await repo.decide(
        "team",
        rejected.id,
        decision="rejected",
        actor_id="admin",
        now=_NOW + timedelta(seconds=30),
        feedback="deny",
    )
    assert decision is not None and decision.feedback == "deny"
    assert (
        await repo.decide(
            "team",
            rejected.id,
            decision="executing",
            actor_id="admin",
            now=rejected.created_at,
        )
        is None
    )
    assert await repo.list_records("team", requester_id="owner", limit=1) == [
        replace(current, checkpoint={})
    ]
    assert await repo.list_records("team", status="rejected") == [
        replace(decision, checkpoint={})
    ]
    assert await repo.list_records("team", requester_id="guest", status="pending") == []
    assert await repo.due("team", rejected.expires_at) == [old.id, current.id]


async def test_approval_identity_and_run_step_cannot_be_reused(
    repo: ApprovalRepository,
) -> None:
    item = _record()
    await repo.create(item)
    with pytest.raises(ConflictError):
        await repo.create(replace(item, run_id=uuid4().hex))
    with pytest.raises(ConflictError):
        await repo.create(replace(item, id=uuid4().hex))
    next_step = replace(item, id=uuid4().hex, step_index=2)
    await repo.create(next_step)
    assert await repo.decide(
        "team", item.id, decision="executing", actor_id="admin", now=_NOW
    )
    assert await repo.finish("team", item.id, status="failed", result=None)
    assert not await repo.finish("team", item.id, status="approved", result={})
    stored = await repo.get("team", item.id)
    assert stored is not None and stored.status == "failed"
    assert await repo.get("team", next_step.id) == next_step


async def test_background_sweep_exposes_only_due_ids_across_workspaces(
    repo: ApprovalRepository,
) -> None:
    first, second = _record(), _record(workspace="other", offset=5)
    finished, future = _record(offset=-2), _record(offset=10)
    for record in (future, second, first, finished):
        await repo.create(record)
    assert await repo.decide(
        "team", finished.id, decision="rejected", actor_id="owner", now=_NOW
    )
    assert await repo.expired_candidates(second.expires_at, limit=1) == [
        ("team", first.id)
    ]
    assert await repo.expired_candidates(second.expires_at) == [
        ("team", first.id),
        ("other", second.id),
    ]
    assert await repo.expired_candidates(second.expires_at, limit=0) == []
    assert await repo.expired_candidates(second.expires_at, limit=-1) == []
    assert await repo.get("team", first.id) == first


async def test_invalid_transitions_cannot_bypass_pending_or_restore_claims(
    repo: ApprovalRepository,
) -> None:
    item = _record()
    with pytest.raises(ValueError):
        await repo.create(replace(item, status="approved"))
    await repo.create(item)
    assert (
        await repo.decide(
            "team",
            item.id,
            decision=cast(Decision, "approved"),
            actor_id="admin",
            now=_NOW,
        )
        is None
    )
    assert await repo.get("team", item.id) == item
    assert await repo.decide(
        "team", item.id, decision="executing", actor_id="admin", now=_NOW
    )
    assert not await repo.finish(
        "team", item.id, status=cast(FinishStatus, "pending"), result=None
    )
    stored = await repo.get("team", item.id)
    assert stored is not None and stored.status == "executing"


def test_waiting_history_exposes_only_its_bounded_approval_reference() -> None:
    from app.services.agent_run_record_service import project_run_response

    item = _record()
    body: dict[str, object] = {
        "status": "waiting_approval",
        "approval_id": item.id,
        "checkpoint": item.checkpoint,
        "argument_preview": "private_code",
        "feedback": "private feedback",
        "events": [{"kind": "run_stopped", "checkpoint": item.checkpoint}],
    }
    payload = {
        "run_id": item.run_id,
        "request_id": "request",
        "api_key_prefix": "12345678",
        "api_key_name": "mock",
        "model": "mock",
        "status": "waiting_approval",
        "stop_reason": "approval_required",
        "response": body,
    }
    detail = project_run_response(payload)
    assert detail.response["approval_id"] == item.id
    assert "private" not in str(detail.response)
    body["approval_id"] = item.checkpoint
    assert "approval_id" not in project_run_response(payload).response


@_POSTGRES
async def test_close_waiting_changes_only_the_current_workspace_checkpoint() -> None:
    from app.agents.models import StopReason
    from app.db.models import AgentRunRecordTable
    from app.services.agent_run_record_service import AgentRunRecordService

    async with _database():
        factory = create_async_session_factory()
        runs = AgentRunRecordService(factory)
        at = _NOW + timedelta(hours=1)
        for reason, expected in [
            (StopReason.APPROVAL_REJECTED, "stopped"),
            (StopReason.APPROVAL_EXPIRED, "stopped"),
            (StopReason.APPROVAL_FAILED, "failed"),
        ]:
            item = _record()
            waiting = {"status": "waiting_approval", "stop_reason": "approval_required"}
            async with factory.begin() as session:
                session.add(
                    AgentRunRecordTable(
                        run_id=item.run_id,
                        workspace_id=item.workspace_id,
                        request_id="request",
                        api_key_hash="a" * 64,
                        api_key_name="test",
                        model="model",
                        status="waiting_approval",
                        stop_reason="approval_required",
                        started_at=_NOW,
                        duration_ms=21.5,
                        total_tokens=15,
                        payload={
                            **waiting,
                            "run_id": item.run_id,
                            "approval_id": item.id,
                            "duration_ms": 21.5,
                            "usage": {
                                "prompt_tokens": 10,
                                "completion_tokens": 5,
                                "total_tokens": 15,
                                "estimated": False,
                            },
                            "agent_id": "agent",
                            "events": [
                                {
                                    "kind": "run_started",
                                    "occurred_at": _NOW.isoformat(),
                                },
                                {
                                    "kind": "run_stopped",
                                    "occurred_at": _NOW.isoformat(),
                                    **waiting,
                                },
                            ],
                        },
                    )
                )
            await runs.close_waiting("other", item.run_id, item.id, reason, at)
            await runs.close_waiting("team", item.run_id, uuid4().hex, reason, at)
            before = await runs.get_run(item.run_id)
            assert before and before.status == "waiting_approval"
            await runs.close_waiting("team", item.run_id, item.id, reason, at)
            await runs.close_waiting(
                "team",
                item.run_id,
                item.id,
                StopReason.APPROVAL_EXPIRED,
                at + timedelta(hours=1),
            )
            row = await runs.get_run(item.run_id)
            assert row is not None and row.status == row.payload["status"] == expected
            assert row.stop_reason == row.payload["stop_reason"] == reason.value
            assert (
                row.completed_at
                == at
                == datetime.fromisoformat(str(row.payload["completed_at"]))
            )
            assert row.duration_ms == row.payload["duration_ms"] == 21.5
            usage = row.payload["usage"]
            assert isinstance(usage, dict)
            if reason == StopReason.APPROVAL_FAILED:
                assert row.total_tokens is None and usage["total_tokens"] is None
                assert usage["estimated"] is True
            else:
                assert row.total_tokens == usage["total_tokens"] == 15
            assert row.payload.get("approval_id") is None
            assert row.payload["agent_id"] == "agent"
            events = row.payload["events"]
            assert isinstance(events, list) and len(events) == 2
            assert events[0]["kind"] == "run_started"
            assert events[-1]["kind"] == "run_stopped"
            assert events[-1]["status"] == expected
            assert events[-1]["stop_reason"] == reason.value
            assert datetime.fromisoformat(events[-1]["occurred_at"]) == at


async def test_reviewability_survives_snapshot_removal_and_summary_projection(
    repo: ApprovalRepository,
) -> None:
    first = replace(_record(), reviewable=False, checkpoint={})
    second = replace(_record(offset=1), reviewable=False, checkpoint={})
    allowed = _record(offset=2)
    for item in (first, second, allowed):
        await repo.create(item)
    assert [row.reviewable for row in await repo.list_records("team")] == [
        True,
        False,
        False,
    ]
    rejected = await repo.decide(
        "team", first.id, decision="rejected", actor_id="admin", now=_NOW
    )
    expired = await repo.decide(
        "team", second.id, decision="expired", actor_id=None, now=second.expires_at
    )
    approved = await repo.decide(
        "team",
        allowed.id,
        decision="executing",
        actor_id="admin",
        now=allowed.created_at,
    )
    assert rejected is not None and not rejected.reviewable
    assert expired is not None and not expired.reviewable
    assert approved is not None and approved.reviewable
    assert [row.reviewable for row in await repo.list_records("team")] == [
        True,
        False,
        False,
    ]


async def test_abandoned_scan_is_bounded_and_excludes_sensitive_data_and_finished_work(
    repo: ApprovalRepository,
) -> None:
    first, second, future = _record(), _record(workspace="other"), _record()
    pending = _record()
    for item in (pending, future, first, second):
        await repo.create(item)
    for i, item in enumerate((first, second, future)):
        assert await repo.decide(
            item.workspace_id,
            item.id,
            decision="executing",
            actor_id="admin",
            now=_NOW + timedelta(seconds=i),
            feedback="private feedback",
        )
    cutoff = _NOW + timedelta(seconds=1)
    assert await repo.abandoned(cutoff, limit=0) == []
    assert await repo.abandoned(cutoff, limit=-1) == []
    rows = await repo.abandoned(cutoff)
    assert [row.id for row in rows] == [first.id, second.id]
    assert await repo.abandoned(cutoff, limit=1) == rows[:1]
    assert all(row.status == "executing" and row.decided_by == "admin" for row in rows)
    assert all(
        not row.checkpoint and row.feedback is None and row.result is None
        for row in rows
    )
    claimed = await repo.get("team", first.id)
    assert claimed is not None and claimed.feedback == "private feedback"
    assert await repo.finish("team", first.id, status="failed", result=None)
    assert await repo.finish("other", second.id, status="approved", result={"ok": True})
    assert not await repo.finish("other", second.id, status="failed", result=None)
    assert await repo.abandoned(cutoff) == []


async def test_task_polling_fetches_only_owned_outcomes_without_private_checkpoints(
    repo: ApprovalRepository,
) -> None:
    first, second = _record(), _record()
    other, foreign, omitted = (
        _record(user="other"),
        _record(workspace="another"),
        _record(),
    )
    for record in (first, second, other, foreign, omitted):
        await repo.create(record)
    assert await repo.decide(
        "team",
        second.id,
        decision="executing",
        actor_id="reviewer",
        feedback="private_feedback",
        now=_NOW,
    )
    assert await repo.finish(
        "team", second.id, status="approved", result={"answer": "safe"}
    )
    rows = await repo.task_outcomes(
        "team", "owner", {first.id, second.id, other.id, foreign.id}
    )
    assert set(rows) == {first.id, second.id}
    assert rows[first.id].status == "pending" and rows[first.id].result is None
    assert not hasattr(rows[first.id], "checkpoint") and not hasattr(
        rows[second.id], "feedback"
    )
    outcome = rows[second.id].result
    assert outcome == {"answer": "safe"}
    outcome["answer"] = "changed"
    fresh = await repo.task_outcomes("team", "owner", {second.id})
    assert fresh[second.id].result == {"answer": "safe"}
