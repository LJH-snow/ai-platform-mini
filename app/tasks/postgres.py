"""Durable queue with short row locks and atomic workspace admission."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import undefer

from app.db.task_models import BackgroundTaskTable as Row
from app.exceptions.base import TaskUnavailable
from app.tasks.models import (
    ACTIVE,
    OCCUPIED,
    Task,
    TaskError,
    TaskKind,
    TaskProgress,
    TaskResult,
    TaskScope,
    TaskStatus,
)
from app.tasks.repository import (
    QUEUE_TTL,
    RETENTION,
    WORKER_TTL,
    Change,
    QueueFull,
    TaskRepository,
    claimed,
    existing_submission,
)

logger = logging.getLogger(__name__)


def _read(row: Row, *, include_input: bool = False) -> Task:
    return Task(
        id=row.id,
        scope=TaskScope(row.workspace_id, row.owner),
        requester_id=row.requester_id,
        key_hash=row.key_hash,
        kind=TaskKind(row.kind),
        status=TaskStatus(row.status),
        dedupe_key=row.dedupe_key,
        fingerprint=row.fingerprint,
        created_at=row.created_at,
        updated_at=row.updated_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        progress=TaskProgress.model_validate(row.progress),
        result=TaskResult.model_validate(row.result) if row.result else None,
        error_code=TaskError(row.error_code) if row.error_code else None,
        payload=row.payload if include_input else None,
    )


def _set_state(row: Row, task: Task) -> None:
    row.status = task.status.value
    row.updated_at = task.updated_at
    row.started_at = task.started_at
    row.finished_at = task.finished_at
    row.progress = task.progress.model_dump(mode="json")
    row.result = task.result.model_dump(mode="json") if task.result else None
    row.error_code = task.error_code.value if task.error_code else None
    row.payload = task.payload


class PostgresTaskRepository(TaskRepository):
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._sessions.begin() as session:
                yield session
        except (SQLAlchemyError, OSError) as exc:
            # A driver error may contain the rejected row as well as bind values.
            logger.error("Background task storage failed: %s", type(exc).__name__)
            raise TaskUnavailable from None

    async def enqueue(self, task: Task, *, capacity: int) -> tuple[Task, bool]:
        workspace = task.scope.workspace_id
        async with self._transaction() as db:
            # Serialize only admissions for this workspace. Never hold a
            # database transaction during model, tool or approval work.
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:scope))"),
                {"scope": f"task-admission:{workspace}"},
            )
            if task.dedupe_key is not None:
                previous = await db.scalar(
                    select(Row).where(
                        Row.workspace_id == workspace,
                        Row.owner == task.scope.owner,
                        Row.dedupe_key == task.dedupe_key,
                    )
                )
                if previous:
                    return existing_submission(_read(previous), task)
            count = await db.scalar(
                select(func.count())
                .select_from(Row)
                .where(Row.workspace_id == workspace, Row.status.in_(OCCUPIED))
            )
            if (count or 0) >= capacity:
                raise QueueFull
            row = Row(
                id=task.id,
                workspace_id=workspace,
                owner=task.scope.owner,
                requester_id=task.requester_id,
                key_hash=task.key_hash,
                kind=task.kind.value,
                created_at=task.created_at,
                dedupe_key=task.dedupe_key,
                fingerprint=task.fingerprint,
            )
            _set_state(row, task)
            db.add(row)
            return task.without_input(), True

    async def claim(self, now: datetime) -> Task | None:
        statement = (
            select(Row)
            .options(undefer(Row.payload))
            .where(Row.status == TaskStatus.QUEUED, Row.created_at > now - QUEUE_TTL)
            .order_by(Row.created_at, Row.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        async with self._transaction() as db:
            row = await db.scalar(statement)
            if row is None:
                return None
            work = claimed(_read(row, include_input=True), now)
            _set_state(row, work.without_input())
            return work

    async def get(self, scope: TaskScope, task_id: str) -> Task | None:
        async with self._transaction() as db:
            row = await db.scalar(
                select(Row).where(
                    Row.workspace_id == scope.workspace_id,
                    Row.owner == scope.owner,
                    Row.id == task_id,
                )
            )
            return _read(row) if row is not None else None

    async def list_tasks(
        self,
        scope: TaskScope,
        *,
        limit: int,
        offset: int = 0,
        kind: TaskKind | None = None,
    ) -> list[Task]:
        statement = (
            select(Row)
            .where(Row.workspace_id == scope.workspace_id, Row.owner == scope.owner)
            .order_by(Row.created_at.desc(), Row.id.desc())
            .offset(offset)
            .limit(limit)
        )
        if kind is not None:
            statement = statement.where(Row.kind == kind.value)
        async with self._transaction() as db:
            return [_read(row) for row in await db.scalars(statement)]

    async def _change(
        self, task_id: str, scope: TaskScope | None, change: Change
    ) -> Task | None:
        statement = select(Row).where(Row.id == task_id).with_for_update()
        if scope is not None:
            statement = statement.where(
                Row.workspace_id == scope.workspace_id, Row.owner == scope.owner
            )
        async with self._transaction() as db:
            row = await db.scalar(statement)
            if row is None:
                return None
            item = _read(row)
            updated = change(item)
            if updated is not None and updated != item:
                _set_state(row, updated)
            return updated

    async def maintain(self, now: datetime) -> None:
        async with self._transaction() as db:
            await db.execute(
                update(Row)
                .where(
                    Row.status == TaskStatus.QUEUED, Row.created_at <= now - QUEUE_TTL
                )
                .values(
                    status=TaskStatus.FAILED,
                    payload=None,
                    updated_at=now,
                    finished_at=now,
                    error_code=TaskError.QUEUE_EXPIRED,
                )
            )
            await db.execute(
                update(Row)
                .where(Row.status.in_(ACTIVE), Row.updated_at <= now - WORKER_TTL)
                .values(
                    status=TaskStatus.FAILED,
                    updated_at=now,
                    finished_at=now,
                    error_code=TaskError.INTERRUPTED,
                )
            )
            await db.execute(
                delete(Row).where(
                    Row.status.not_in(OCCUPIED), Row.updated_at <= now - RETENTION
                )
            )
