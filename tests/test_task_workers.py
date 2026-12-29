"""Exercise real queue lifecycle and cooperative cancellation without a network."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.agents.models import (
    AgentCorrection,
    AgentEvent,
    AgentEventKind,
    CorrectionReason,
)
from app.exceptions.base import AuthorizationError, ProviderError, QuotaExceededError
from app.tasks.models import (
    Task,
    TaskError,
    TaskKind,
    TaskResult,
    TaskScope,
    TaskStatus,
)
from app.tasks.repository import InMemoryTaskRepository
from app.tasks.worker import Completion, Execution, WorkerPool

OWNER = TaskScope("workspace", "user:user")


async def enqueue(store: InMemoryTaskRepository) -> Task:
    now = datetime.now(UTC)
    record, _ = await store.enqueue(
        Task(
            id=uuid4().hex,
            scope=OWNER,
            requester_id="user",
            key_hash="x" * 64,
            created_at=now,
            updated_at=now,
            kind=TaskKind.AGENT_RUN,
            payload={"message": "PRIVATE_INPUT"},
        ),
        capacity=20,
    )
    return record


async def wait_for(
    store: InMemoryTaskRepository, job: Task, status: TaskStatus
) -> Task:
    async with asyncio.timeout(3):
        while True:
            current = await store.get(OWNER, job.id)
            if current is not None and current.status == status:
                return current
            await asyncio.sleep(0.005)


async def test_cancel_from_another_process_signals_execution_and_releases_slot() -> (
    None
):
    store = InMemoryTaskRepository()
    first = await enqueue(store)
    second = await enqueue(store)
    entered = asyncio.Event()
    stopped = asyncio.Event()
    calls: list[str] = []

    async def run(job: Task, control: Execution) -> Completion:
        calls.append(job.id)
        if job.id == first.id:
            control.observe(
                AgentEvent(
                    kind=AgentEventKind.CORRECTION_STARTED,
                    run_id="r",
                    step_index=2,
                    sequence=1,
                    occurred_at=datetime.now(UTC),
                    correction=AgentCorrection(
                        CorrectionReason.INVALID_CALCULATION, 1, 2
                    ),
                )
            )
            entered.set()
            await control.cancel_event.wait()
            stopped.set()
        await control.seal()
        return Completion(TaskStatus.COMPLETED, TaskResult(answer="ok"))

    pool = WorkerPool(store, run, concurrency=1, poll_seconds=0.01)
    await pool.start()
    await pool.start()
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        async with asyncio.timeout(2):
            while True:
                live = await store.get(OWNER, first.id)
                if live and live.progress.current == 2:
                    break
                await asyncio.sleep(0.005)
        assert live.progress.corrections == 1 and live.progress.stage == "correction"
        assert calls == [first.id]
        await store.cancel(OWNER, first.id, datetime.now(UTC))
        cancelled = await wait_for(store, first, TaskStatus.CANCELLED)
        assert stopped.is_set() and cancelled.result is None
        done = await wait_for(store, second, TaskStatus.COMPLETED)
        assert done.result and done.result.answer == "ok"
        assert calls == [first.id, second.id]
    finally:
        await pool.stop()
    assert not pool.running


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (ProviderError("PRIVATE_FAULT"), TaskError.PROVIDER_FAILED),
        (AuthorizationError("PRIVATE_FAULT"), TaskError.ACCESS_REVOKED),
        (LookupError("PRIVATE_FAULT"), TaskError.RESOURCE_MISSING),
        (QuotaExceededError("PRIVATE_FAULT"), TaskError.QUOTA_EXCEEDED),
        (RuntimeError("PRIVATE_FAULT"), TaskError.EXECUTION_FAILED),
    ],
)
async def test_failure_is_sanitized_and_next_task_runs(
    exception: Exception,
    error: TaskError,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryTaskRepository()
    first, second = await enqueue(store), await enqueue(store)

    async def run(job: Task, control: Execution) -> Completion:
        if job.id == first.id:
            raise exception
        await control.seal()
        return Completion(TaskStatus.COMPLETED, TaskResult(answer="ok"))

    pool = WorkerPool(store, run, concurrency=1, poll_seconds=0.01)
    await pool.start()
    try:
        failure = await wait_for(store, first, TaskStatus.FAILED)
        assert failure.error_code == error
        assert not failure.result and not failure.payload
        assert "PRIVATE" not in repr(failure) + caplog.text
        await wait_for(store, second, TaskStatus.COMPLETED)
    finally:
        await pool.stop()


async def test_shutdown_interrupts_running_work_and_new_pool_claims_only_pending() -> (
    None
):
    store = InMemoryTaskRepository()
    first, second = await enqueue(store), await enqueue(store)
    entered = asyncio.Event()
    cleaned = asyncio.Event()
    calls: list[str] = []

    async def run(job: Task, control: Execution) -> Completion:
        calls.append(job.id)
        if job.id == first.id:
            entered.set()
            try:
                await control.cancel_event.wait()
            finally:
                cleaned.set()
        await control.seal()
        return Completion(TaskStatus.COMPLETED, TaskResult(answer="ok"))

    pool = WorkerPool(store, run, concurrency=1, poll_seconds=0.01)
    await pool.start()
    await asyncio.wait_for(entered.wait(), timeout=2)
    await asyncio.wait_for(pool.stop(), timeout=2)
    assert cleaned.is_set() and not pool.running
    assert (
        await wait_for(store, first, TaskStatus.FAILED)
    ).error_code == TaskError.INTERRUPTED
    await wait_for(store, second, TaskStatus.QUEUED)
    other = WorkerPool(store, run, concurrency=1, poll_seconds=0.01)
    await other.start()
    try:
        await wait_for(store, second, TaskStatus.COMPLETED)
        assert calls == [first.id, second.id]
    finally:
        await other.stop()
