"""Owner-scoped task submission, queries and approval reconciliation."""

import hashlib
import json
from dataclasses import replace
from datetime import datetime
from uuid import uuid4

from app.agents.models import StopReason
from app.approvals.repository import ApprovalOutcome
from app.approvals.service import ApprovalService
from app.audit.service import AuditService
from app.auth.models import APIKey
from app.exceptions.base import TaskUnavailable, ValidationError
from app.schemas.agent import MAX_AGENT_MAX_STEPS, ResumeResult
from app.schemas.tasks import TaskRequest
from app.tasks.execution import actor_for, agent_result
from app.tasks.models import (
    Task,
    TaskKind,
    TaskProgress,
    TaskResult,
    TaskScope,
    TaskStatus,
)
from app.tasks.repository import TaskRepository
from app.tasks.worker import Runner, WorkerPool, utcnow


class _SavedResume(ResumeResult):
    step_count: int = 0
    correction_count: int = 0
    answer_truncated: bool = False
    replay_available: bool | None = None
    completed_at: datetime | None = None


class TaskCenter:
    def __init__(
        self,
        store: TaskRepository,
        runner: Runner,
        audit: AuditService,
        approvals: ApprovalService,
        *,
        capacity: int,
        workers: int,
    ) -> None:
        self._store = store
        self._audit = audit
        self._approvals = approvals
        self._capacity = capacity
        self.pool = WorkerPool(
            store, runner, concurrency=workers, on_finish=self._record
        )

    async def _record(self, task: Task) -> None:
        await self._audit.record(
            action=f"task.{task.status.value}",
            resource_type="background_task",
            resource_id=task.id,
            actor=actor_for(task),
            after={
                "kind": task.kind.value,
                "status": task.status.value,
                "error_code": task.error_code.value if task.error_code else None,
            },
        )

    async def submit(self, key: APIKey, body: TaskRequest, token: str | None) -> Task:
        scope = TaskScope.from_key(key)
        assert key.user_id is not None
        if not self.pool.running:
            raise TaskUnavailable
        data = body.model_dump(mode="json", exclude_unset=True)
        serialized = json.dumps(
            data,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        if len(serialized) > 131072:
            raise ValidationError("Task input exceeds 128 KiB.")
        now = utcnow()
        job = Task(
            id=uuid4().hex,
            scope=scope,
            kind=TaskKind(body.kind),
            requester_id=key.user_id,
            key_hash=key.key,
            created_at=now,
            updated_at=now,
            payload=data,
            dedupe_key=hashlib.sha256(token.encode()).hexdigest() if token else None,
            fingerprint=hashlib.sha256(serialized).hexdigest() if token else None,
        )
        item, created = await self._store.enqueue(job, capacity=self._capacity)
        if created:
            self.pool.notify()
            await self._record(item)
        return item

    async def cancel(self, key: APIKey, task_id: str) -> Task | None:
        job = await self._store.cancel(TaskScope.from_key(key), task_id, utcnow())
        if job:
            if job.status == TaskStatus.CANCELLING:
                self.pool.signal_cancel(job.id)
            await self._record(job)
        return job

    async def get(self, key: APIKey, task_id: str) -> Task | None:
        task = await self._store.get(TaskScope.from_key(key), task_id)
        return (await self._refresh([task]))[0] if task else None

    async def list_tasks(
        self, key: APIKey, limit: int, offset: int, kind: TaskKind | None = None
    ) -> list[Task]:
        items = await self._store.list_tasks(
            TaskScope.from_key(key), limit=limit, offset=offset, kind=kind
        )
        return await self._refresh(items)

    async def _refresh(self, items: list[Task]) -> list[Task]:
        # Fetch only the outcome columns, one query per approval round.
        # Multiple pauses may have resolved before a browser revisits the task.
        pending = {
            i: item.result.approval_id
            for i, item in enumerate(items)
            if item.status == TaskStatus.WAITING_APPROVAL
            and item.result
            and item.result.approval_id
        }
        for _ in range(MAX_AGENT_MAX_STEPS):
            if not pending:
                break
            outcomes = await self._approvals.task_outcomes(
                items[0].scope.workspace_id,
                items[0].requester_id,
                set(pending.values()),
            )
            following: dict[int, str] = {}
            for i, ref in pending.items():
                updated = await self._apply_approval(items[i], outcomes.get(ref))
                items[i] = updated
                if (
                    updated.status == TaskStatus.WAITING_APPROVAL
                    and updated.result
                    and updated.result.approval_id
                    and updated.result.approval_id != ref
                ):
                    following[i] = updated.result.approval_id
            pending = following
        return items

    async def _apply_approval(
        self, task: Task, approval: ApprovalOutcome | None
    ) -> Task:
        prior = task.result
        if prior is None or prior.approval_id is None:
            return task
        if approval and approval.run_id != prior.run_id:
            approval = None
        if approval and approval.status == "executing":
            # The inbox still owns the single-use execution grant.
            return replace(
                task,
                status=TaskStatus.RESUMING,
                result=prior.model_copy(
                    update={"stop_reason": None, "total_tokens": None}
                ),
            )
        if approval and approval.status == "pending":
            return task
        progress = task.progress
        timestamp = utcnow()
        if approval and approval.result:
            response = _SavedResume.model_validate(approval.result)
            if response.run_id != prior.run_id:
                return task
            if response.completed_at:
                timestamp = response.completed_at
            result = agent_result(
                response,
                response.replay_available
                if response.replay_available is not None
                else prior.replay_available,
                clipped=response.answer_truncated,
            )
            status = TaskStatus(response.status.value)
            progress = TaskProgress(
                current=max(progress.current, response.step_count),
                corrections=max(progress.corrections, response.correction_count),
                stage="answer" if status == TaskStatus.COMPLETED else "decision",
            )
        else:
            if approval and approval.status == "expired":
                timestamp = approval.expires_at
            elif approval and approval.status == "rejected" and approval.decided_at:
                timestamp = approval.decided_at
            reason = {
                "expired": StopReason.APPROVAL_EXPIRED,
                "rejected": StopReason.APPROVAL_REJECTED,
            }.get(approval.status if approval else "", StopReason.APPROVAL_FAILED)
            status = (
                TaskStatus.FAILED
                if reason == StopReason.APPROVAL_FAILED
                else TaskStatus.STOPPED
            )
            result = TaskResult(
                run_id=prior.run_id,
                total_tokens=None
                if status == TaskStatus.FAILED
                else prior.total_tokens,
                replay_available=prior.replay_available,
                stop_reason=reason,
            )
        updated = await self._store.resolve(
            task.scope,
            task.id,
            prior.approval_id,
            status,
            result,
            timestamp,
            progress=progress,
        )
        if not updated:
            return await self._store.get(task.scope, task.id) or task
        await self._record(updated)
        return updated
