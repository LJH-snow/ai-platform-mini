"""Atomic task transitions shared by the two queue implementations."""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta

from app.exceptions.base import ConflictError, RateLimitError
from app.tasks.models import (
    ACTIVE,
    OCCUPIED,
    TERMINAL,
    Task,
    TaskError,
    TaskKind,
    TaskProgress,
    TaskResult,
    TaskScope,
    TaskStatus,
)

QUEUE_TTL = timedelta(hours=1)
WORKER_TTL = timedelta(minutes=3)
RETENTION = timedelta(days=7)
type Change = Callable[[Task], Task | None]


class QueueFull(RateLimitError):
    """Admission would exceed this workspace's pending and active task limit."""

    retry_after: int = 5

    def __init__(self) -> None:
        super().__init__("Workspace task queue is full.")


def existing_submission(existing: Task, incoming: Task) -> tuple[Task, bool]:
    if existing.fingerprint != incoming.fingerprint:
        raise ConflictError("Idempotency key was already used for different input.")
    return existing.without_input(), False


def claimed(item: Task, now: datetime) -> Task:
    return replace(item, status=TaskStatus.RUNNING, started_at=now, updated_at=now)


def _outcome(
    item: Task,
    status: TaskStatus,
    now: datetime,
    result: TaskResult | None = None,
    error: TaskError | None = None,
) -> Task:
    if status not in TERMINAL and status != TaskStatus.WAITING_APPROVAL:
        raise ValueError("Expected a final or paused state.")
    if status == TaskStatus.WAITING_APPROVAL and (not result or not result.approval_id):
        raise ValueError("Waiting tasks must reference a saved approval.")
    return replace(
        item,
        status=status,
        payload=None,
        updated_at=now,
        finished_at=now if status in TERMINAL else None,
        result=result,
        error_code=error,
    )


class TaskRepository(ABC):
    """A claim is never retried, even after a worker loses its lease."""

    @abstractmethod
    async def enqueue(self, task: Task, *, capacity: int) -> tuple[Task, bool]: ...

    @abstractmethod
    async def claim(self, now: datetime) -> Task | None: ...

    @abstractmethod
    async def get(self, scope: TaskScope, task_id: str) -> Task | None: ...

    @abstractmethod
    async def list_tasks(
        self,
        scope: TaskScope,
        *,
        limit: int,
        offset: int = 0,
        kind: TaskKind | None = None,
    ) -> list[Task]: ...

    @abstractmethod
    async def maintain(self, now: datetime) -> None: ...

    @abstractmethod
    async def _change(
        self, task_id: str, scope: TaskScope | None, change: Change
    ) -> Task | None: ...

    async def cancel(
        self, scope: TaskScope, task_id: str, now: datetime
    ) -> Task | None:
        def transition(item: Task) -> Task:
            if item.status == TaskStatus.QUEUED:
                return _outcome(item, TaskStatus.CANCELLED, now)
            if item.status == TaskStatus.RUNNING:
                return replace(item, status=TaskStatus.CANCELLING, updated_at=now)
            if item.status in (TaskStatus.CANCELLING, TaskStatus.CANCELLED):
                return item
            raise ConflictError("This task cannot be cancelled at this stage.")

        return await self._change(task_id, scope, transition)

    async def touch(
        self, task_id: str, progress: TaskProgress, now: datetime
    ) -> Task | None:
        def transition(item: Task) -> Task | None:
            if item.status not in ACTIVE:
                return None
            if item.status == TaskStatus.FINALIZING:
                return replace(item, updated_at=now)
            current = (
                progress if progress.current >= item.progress.current else item.progress
            )
            return replace(item, progress=current, updated_at=now)

        return await self._change(task_id, None, transition)

    async def seal(
        self, task_id: str, progress: TaskProgress, now: datetime
    ) -> Task | None:
        """Serialize cancellation against publication of results and approvals."""

        def transition(item: Task) -> Task | None:
            if item.status != TaskStatus.RUNNING:
                return None
            return replace(
                item, status=TaskStatus.FINALIZING, progress=progress, updated_at=now
            )

        return await self._change(task_id, None, transition)

    async def finish(
        self,
        task_id: str,
        status: TaskStatus,
        progress: TaskProgress,
        now: datetime,
        *,
        result: TaskResult | None = None,
        error: TaskError | None = None,
    ) -> Task | None:
        def transition(item: Task) -> Task | None:
            if item.status not in ACTIVE:
                return None
            item = replace(item, progress=progress)
            if item.status == TaskStatus.CANCELLING:
                return _outcome(item, TaskStatus.CANCELLED, now)
            if (
                status in (TaskStatus.COMPLETED, TaskStatus.WAITING_APPROVAL)
                and item.status != TaskStatus.FINALIZING
            ):
                raise ConflictError("Result publication was not claimed.")
            return _outcome(item, status, now, result, error)

        return await self._change(task_id, None, transition)

    async def resolve(
        self,
        scope: TaskScope,
        task_id: str,
        approval_id: str,
        status: TaskStatus,
        result: TaskResult,
        now: datetime,
        *,
        progress: TaskProgress | None = None,
    ) -> Task | None:
        def transition(item: Task) -> Task | None:
            if (
                item.status != TaskStatus.WAITING_APPROVAL
                or not item.result
                or item.result.approval_id != approval_id
                or item.result.run_id != result.run_id
            ):
                return None
            return _outcome(
                replace(item, progress=progress or item.progress), status, now, result
            )

        return await self._change(task_id, scope, transition)


class InMemoryTaskRepository(TaskRepository):
    def __init__(self) -> None:
        self._items: dict[str, Task] = {}
        self._lock = asyncio.Lock()

    async def enqueue(self, task: Task, *, capacity: int) -> tuple[Task, bool]:
        async with self._lock:
            workspace = [
                entry
                for entry in self._items.values()
                if entry.scope.workspace_id == task.scope.workspace_id
            ]
            if task.dedupe_key is not None:
                for item in workspace:
                    if item.scope == task.scope and item.dedupe_key == task.dedupe_key:
                        return existing_submission(item, task)
            if sum(entry.status in OCCUPIED for entry in workspace) >= capacity:
                raise QueueFull
            if (
                task.id in self._items
                or not task.payload
                or task.status != TaskStatus.QUEUED
            ):
                raise ConflictError("Expected a new task with input.")
            self._items[task.id] = deepcopy(task)
            return task.without_input(), True

    async def claim(self, now: datetime) -> Task | None:
        async with self._lock:
            item = min(
                (
                    entry
                    for entry in self._items.values()
                    if entry.status == TaskStatus.QUEUED
                    and entry.created_at > now - QUEUE_TTL
                ),
                key=lambda entry: (entry.created_at, entry.id),
                default=None,
            )
            if item is None:
                return None
            work = claimed(item, now)
            self._items[work.id] = work.without_input()
            return work

    async def get(self, scope: TaskScope, task_id: str) -> Task | None:
        async with self._lock:
            item = self._items.get(task_id)
            return item.without_input() if item and item.scope == scope else None

    async def list_tasks(
        self,
        scope: TaskScope,
        *,
        limit: int,
        offset: int = 0,
        kind: TaskKind | None = None,
    ) -> list[Task]:
        async with self._lock:
            records = sorted(
                (
                    item
                    for item in self._items.values()
                    if item.scope == scope and (kind is None or item.kind == kind)
                ),
                key=lambda item: (item.created_at, item.id),
                reverse=True,
            )
            return [item.without_input() for item in records[offset : offset + limit]]

    async def _change(
        self, task_id: str, scope: TaskScope | None, change: Change
    ) -> Task | None:
        async with self._lock:
            item = self._items.get(task_id)
            if item is None or (scope is not None and item.scope != scope):
                return None
            updated = change(item.without_input())
            if updated is not None:
                self._items[task_id] = updated
            return updated

    async def maintain(self, now: datetime) -> None:
        async with self._lock:
            for task_id, item in list(self._items.items()):
                if (
                    item.status == TaskStatus.QUEUED
                    and item.created_at <= now - QUEUE_TTL
                ):
                    self._items[task_id] = _outcome(
                        item, TaskStatus.FAILED, now, error=TaskError.QUEUE_EXPIRED
                    )
                elif item.status in ACTIVE and item.updated_at <= now - WORKER_TTL:
                    self._items[task_id] = _outcome(
                        item, TaskStatus.FAILED, now, error=TaskError.INTERRUPTED
                    )
                elif item.status not in OCCUPIED and item.updated_at <= now - RETENTION:
                    del self._items[task_id]
