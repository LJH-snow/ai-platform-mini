"""The queue contract must hold in memory and across PostgreSQL workers."""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.exceptions.base import ConflictError
from app.tasks.models import (
    Task,
    TaskError,
    TaskKind,
    TaskProgress,
    TaskResult,
    TaskScope,
    TaskStatus,
)
from app.tasks.postgres import PostgresTaskRepository
from app.tasks.repository import (
    InMemoryTaskRepository,
    QueueFull,
    TaskRepository,
)

NOW = datetime(2026, 12, 29, tzinfo=UTC)
OWNER = TaskScope("space", "user:one")
OTHER_USER = TaskScope("space", "user:two")
OTHER_SPACE = TaskScope("another", "user:one")
PROGRESS = TaskProgress(current=1, stage="decision")
ANSWER = TaskResult(run_id="a" * 32, answer="42", total_tokens=15)
POSTGRES = pytest.mark.skipif(
    not os.getenv("INTEGRATION_TEST"),
    reason="Requires a disposable PostgreSQL instance",
)


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine") as pg:
        yield pg.get_connection_url().replace("psycopg2", "asyncpg")


@pytest.fixture(params=["memory", pytest.param("postgres", marks=POSTGRES)])
async def repo(request: pytest.FixtureRequest) -> AsyncIterator[TaskRepository]:
    if request.param == "memory":
        yield InMemoryTaskRepository()
        return
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db.models import Base
    from app.db.task_models import BackgroundTaskTable

    engine = create_async_engine(request.getfixturevalue("postgres_url"))
    try:
        async with engine.begin() as connection:
            table = Base.metadata.tables[BackgroundTaskTable.__tablename__]
            await connection.run_sync(Base.metadata.create_all, tables=[table])
            await connection.execute(delete(BackgroundTaskTable))
        yield PostgresTaskRepository(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


def task(
    scope: TaskScope = OWNER, *, number: int = 1, token: str | None = None
) -> Task:
    timestamp = NOW + timedelta(seconds=number)
    return Task(
        id=uuid4().hex,
        scope=scope,
        kind=TaskKind.AGENT_RUN,
        requester_id="one",
        key_hash="a" * 64,
        created_at=timestamp,
        updated_at=timestamp,
        dedupe_key=token,
        fingerprint=str(number),
        payload={"kind": "agent_run", "input": {"message": "PRIVATE_TASK_INPUT"}},
    )


async def test_owner_bound_fifo_claim_and_private_payload(repo: TaskRepository) -> None:
    first, second = task(), task(number=2)
    await repo.enqueue(second, capacity=2)
    await repo.enqueue(first, capacity=2)
    for outsider in (OTHER_USER, OTHER_SPACE):
        assert await repo.get(outsider, first.id) is None
        assert await repo.cancel(outsider, first.id, NOW) is None
        assert not await repo.list_tasks(outsider, limit=10)
    tasks = await repo.list_tasks(OWNER, limit=10)
    assert [item.id for item in tasks] == [second.id, first.id]
    assert all(item.payload is None for item in tasks)
    assert (await repo.list_tasks(OWNER, limit=1, offset=1))[0].id == first.id
    assert "PRIVATE_TASK_INPUT" not in repr(first)
    match = await repo.get(OWNER, first.id)
    assert match is not None and match.payload is None
    claimed = await repo.claim(NOW + timedelta(minutes=1))
    assert claimed is not None and claimed.id == first.id
    assert claimed.payload == first.payload
    assert claimed.status == TaskStatus.RUNNING and claimed.started_at is not None
    assert (await repo.list_tasks(OWNER, limit=2))[1].payload is None
    next_job = await repo.claim(NOW + timedelta(minutes=1))
    assert next_job is not None and next_job.id == second.id
    assert await repo.claim(NOW + timedelta(minutes=1)) is None


async def test_type_filter_precedes_pagination_and_never_widens_scope(
    repo: TaskRepository,
) -> None:
    first, second = task(number=1), task(number=4)
    for job in (
        first,
        second,
        replace(task(number=5), kind=TaskKind.PROMPT_COMPARISON),
        task(OTHER_USER, number=6),
    ):
        await repo.enqueue(job, capacity=6)
    page = await repo.list_tasks(OWNER, kind=TaskKind.AGENT_RUN, offset=1, limit=1)
    assert [entry.id for entry in page] == [first.id]
    assert (
        len(await repo.list_tasks(OWNER, kind=TaskKind.PROMPT_COMPARISON, limit=10))
        == 1
    )


async def test_concurrent_idempotency_capacity_and_workspace_isolation(
    repo: TaskRepository,
) -> None:
    attempts = await asyncio.gather(
        *(repo.enqueue(task(token="x"), capacity=1) for _ in range(6))
    )
    assert len({item.id for item, _ in attempts}) == 1
    assert sum(created for _, created in attempts) == 1
    with pytest.raises(ConflictError):
        await repo.enqueue(task(number=2, token="x"), capacity=1)
    with pytest.raises(QueueFull):
        await repo.enqueue(task(OTHER_USER, token="x"), capacity=1)
    await repo.enqueue(task(OTHER_SPACE, token="x"), capacity=1)
    assert len(await repo.list_tasks(OTHER_SPACE, limit=10)) == 1
    now = NOW + timedelta(seconds=5)
    cancelled = await repo.cancel(OWNER, attempts[0][0].id, now)
    assert cancelled and cancelled.status == TaskStatus.CANCELLED
    assert cancelled.finished_at == now and cancelled.payload is None
    existing, created = await repo.enqueue(task(token="x"), capacity=1)
    assert not created and existing.id == cancelled.id
    claimed = await repo.claim(now)
    assert claimed and claimed.scope == OTHER_SPACE
    assert await repo.claim(now) is None
    await repo.enqueue(task(token="new"), capacity=1)


async def test_atomic_capacity_and_claim_with_competing_workers(
    repo: TaskRepository,
) -> None:
    submitted = await asyncio.gather(
        *(repo.enqueue(task(number=i), capacity=3) for i in range(8)),
        return_exceptions=True,
    )
    assert sum(isinstance(item, QueueFull) for item in submitted) == 5
    claimed = await asyncio.gather(
        *(repo.claim(NOW + timedelta(seconds=20)) for _ in range(6))
    )
    winners = [item.id for item in claimed if item is not None]
    assert len(set(winners)) == len(winners) == 3


async def test_cancellation_wins_before_publication(repo: TaskRepository) -> None:
    job = task()
    await repo.enqueue(job, capacity=1)
    now = NOW + timedelta(minutes=1)
    assert await repo.claim(now)
    assert await repo.touch(job.id, PROGRESS, now)
    cancelling = await repo.cancel(OWNER, job.id, now)
    assert cancelling and cancelling.status == TaskStatus.CANCELLING
    assert cancelling.progress == PROGRESS
    assert not await repo.seal(job.id, PROGRESS, now)
    terminal = await repo.finish(
        job.id, TaskStatus.COMPLETED, PROGRESS, now, result=ANSWER
    )
    assert terminal and terminal.status == TaskStatus.CANCELLED
    assert terminal.result is None and terminal.error_code is None
    assert await repo.cancel(OWNER, job.id, now) == terminal
    assert not await repo.touch(job.id, PROGRESS, now)
    assert not await repo.finish(job.id, TaskStatus.FAILED, PROGRESS, now)


async def test_publication_wins_before_cancellation_and_approval_is_single_use(
    repo: TaskRepository,
) -> None:
    job = task()
    await repo.enqueue(job, capacity=1)
    now = NOW + timedelta(minutes=1)
    assert await repo.claim(now)
    assert await repo.seal(job.id, PROGRESS, now)
    with pytest.raises(ConflictError):
        await repo.cancel(OWNER, job.id, now)
    pending = TaskResult(run_id="a" * 32, approval_id="b" * 32, total_tokens=15)
    saved = await repo.finish(
        job.id, TaskStatus.WAITING_APPROVAL, PROGRESS, now, result=pending
    )
    assert saved and saved.finished_at is None
    with pytest.raises(ConflictError):
        await repo.cancel(OWNER, job.id, now)
    for scope, approval in [(OTHER_USER, "b" * 32), (OWNER, "c" * 32)]:
        assert not await repo.resolve(
            scope, job.id, approval, TaskStatus.COMPLETED, ANSWER, now
        )
    terminal = await repo.resolve(
        OWNER, job.id, "b" * 32, TaskStatus.COMPLETED, ANSWER, now
    )
    assert terminal and terminal.result == ANSWER and terminal.finished_at == now
    assert not await repo.resolve(
        OWNER, job.id, "b" * 32, TaskStatus.FAILED, ANSWER, now
    )
    assert await repo.get(OWNER, job.id) == terminal


async def test_interrupted_work_is_never_replayed_and_old_input_expires(
    repo: TaskRepository,
) -> None:
    old, current, queued = [task(number=i) for i in range(3)]
    for item in (old, current, queued):
        await repo.enqueue(item, capacity=3)
    start = NOW + timedelta(minutes=1)
    assert await repo.claim(start)
    assert await repo.claim(start)
    later = start + timedelta(minutes=10)
    assert await repo.touch(current.id, PROGRESS, later)
    await repo.maintain(later)
    failed = await repo.get(OWNER, old.id)
    assert failed and failed.status == TaskStatus.FAILED
    assert failed.error_code == TaskError.INTERRUPTED
    assert not await repo.seal(old.id, PROGRESS, later)
    assert not await repo.finish(
        old.id, TaskStatus.COMPLETED, PROGRESS, later, result=ANSWER
    )
    active = await repo.get(OWNER, current.id)
    assert active and active.status == TaskStatus.RUNNING
    expiry = NOW + timedelta(hours=2)
    assert await repo.claim(expiry) is None
    await repo.maintain(expiry)
    stale = await repo.get(OWNER, queued.id)
    assert stale and stale.error_code == TaskError.QUEUE_EXPIRED
    assert stale.status == TaskStatus.FAILED and stale.payload is None
    await repo.maintain(expiry + timedelta(days=8))
    assert await repo.list_tasks(OWNER, limit=10) == []
