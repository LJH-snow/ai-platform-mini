"""Lifespan workers. No caller connection or request transaction is retained."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from app.agents.models import AgentEvent, AgentEventKind
from app.exceptions.base import (
    AuthenticationError,
    AuthorizationError,
    ProviderError,
    QuotaExceededError,
    RAGError,
    ValidationError,
)
from app.tasks.models import (
    Task,
    TaskError,
    TaskProgress,
    TaskResult,
    TaskStage,
    TaskStatus,
)
from app.tasks.repository import TaskRepository

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Completion:
    status: TaskStatus
    result: TaskResult | None = None
    error: TaskError | None = None


class Cancelled(Exception):
    """A cancellation won before the publication boundary."""


class Execution:
    """Keep only counters in the observer; never forward model/tool payloads."""

    def __init__(self, store: TaskRepository, job: Task) -> None:
        self._store = store
        self.id = job.id
        self.progress = job.progress
        self.cancel_event = asyncio.Event()
        self.interrupted = False
        self.sealed = False
        self.recheck: Callable[[], Awaitable[None]] | None = None

    def observe(self, event: AgentEvent) -> None:
        if not event.step_index:
            return
        corrections = self.progress.corrections
        stage: TaskStage
        if event.kind == AgentEventKind.CORRECTION_STARTED and event.correction:
            corrections = event.correction.attempt
            stage = "correction"
        elif event.kind == AgentEventKind.STEP_STARTED:
            stage = "decision"
        elif event.kind == AgentEventKind.TOOL_STARTED:
            stage = "tool"
        elif event.kind == AgentEventKind.ANSWER:
            stage = "answer"
        else:
            return
        self.progress = TaskProgress(
            stage=stage, current=event.step_index, corrections=corrections
        )

    def interrupt(self) -> None:
        if not self.sealed:
            self.interrupted = True
            self.cancel_event.set()

    async def pulse(self) -> None:
        job = await self._store.touch(self.id, self.progress, utcnow())
        if job is None:
            self.interrupt()
        elif job.status == TaskStatus.CANCELLING:
            self.cancel_event.set()
        if self.cancel_event.is_set():
            raise Cancelled

    async def report(self, completed: int, total: int) -> None:
        self.progress = TaskProgress(stage="evaluation", current=completed, total=total)
        await self.pulse()
        if self.recheck:
            await self.recheck()

    async def seal(self) -> None:
        """Do not publish an answer, report or approval after accepting cancel."""
        if self.cancel_event.is_set():
            raise Cancelled
        if self.recheck:
            await self.recheck()
        if self.cancel_event.is_set():
            raise Cancelled
        if not await self._store.seal(self.id, self.progress, utcnow()):
            raise Cancelled
        # Shutdown can race either awaited operation, even after the row lock
        # was acquired. No external publication has begun at this point.
        if self.cancel_event.is_set():
            raise Cancelled
        self.sealed = True


type Runner = Callable[[Task, Execution], Awaitable[Completion]]
type OnFinish = Callable[[Task], Awaitable[None]]


def _failure(exc: Exception) -> TaskError:
    if isinstance(exc, (AuthenticationError, AuthorizationError)):
        return TaskError.ACCESS_REVOKED
    if isinstance(exc, QuotaExceededError):
        return TaskError.QUOTA_EXCEEDED
    if isinstance(exc, LookupError):
        return TaskError.RESOURCE_MISSING
    if isinstance(exc, ValidationError):
        return TaskError.INVALID_REQUEST
    if isinstance(exc, (ProviderError, RAGError, TimeoutError)):
        return TaskError.PROVIDER_FAILED
    return TaskError.EXECUTION_FAILED


class WorkerPool:
    def __init__(
        self,
        store: TaskRepository,
        runner: Runner,
        *,
        concurrency: int,
        on_finish: OnFinish | None = None,
        poll_seconds: float = 1.0,
    ) -> None:
        if concurrency < 1 or poll_seconds <= 0:
            raise ValueError("Invalid worker settings.")
        self._store = store
        self._runner = runner
        self._concurrency = concurrency
        self._on_finish = on_finish
        self._poll = poll_seconds
        self._wake = asyncio.Event()
        self._workers: list[asyncio.Task[None]] = []
        self._maintenance: asyncio.Task[None] | None = None
        self._active: dict[str, Execution] = {}
        self._stopping = False

    @property
    def running(self) -> bool:
        return not self._stopping and any(not task.done() for task in self._workers)

    async def start(self) -> None:
        if self.running:
            return
        await self._store.maintain(utcnow())
        self._stopping = False
        self._workers = [
            asyncio.create_task(self._work(), name=f"task-worker-{i}")
            for i in range(self._concurrency)
        ]
        self._maintenance = asyncio.create_task(
            self._maintain(), name="task-maintenance"
        )

    def notify(self) -> None:
        self._wake.set()

    def signal_cancel(self, task_id: str) -> None:
        if execution := self._active.get(task_id):
            execution.cancel_event.set()

    async def stop(self) -> None:
        if not self._workers:
            return
        self._stopping = True
        self.notify()
        for execution in self._active.values():
            execution.interrupt()
        pending = list(self._workers)
        if self._maintenance is not None:
            self._maintenance.cancel()
            pending.append(self._maintenance)
        try:
            await asyncio.wait(pending, timeout=5)
        finally:
            for worker in pending:
                if not worker.done():
                    worker.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            self._workers.clear()
            self._maintenance = None

    async def _maintain(self) -> None:
        while not self._stopping:
            await asyncio.sleep(30)
            try:
                await self._store.maintain(utcnow())
            except Exception as exc:
                logger.error("Task maintenance failed: %s", type(exc).__name__)

    async def _work(self) -> None:
        while not self._stopping:
            self._wake.clear()
            try:
                job = await self._store.claim(utcnow())
                if job is not None:
                    await self._execute(job)
                    continue
            except Exception as exc:
                logger.error("Task store unavailable: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._poll)
            except TimeoutError:
                pass

    async def _monitor(self, execution: Execution) -> None:
        while not execution.cancel_event.is_set():
            await asyncio.sleep(self._poll)
            try:
                await execution.pulse()
            except Cancelled:
                return
            except Exception as exc:
                # Losing the ability to verify a claim must not start more work.
                logger.error("Task heartbeat failed: %s", type(exc).__name__)
                execution.interrupt()
                return

    async def _execute(self, job: Task) -> None:
        control = Execution(self._store, job)
        self._active[job.id] = control
        monitor = asyncio.create_task(
            self._monitor(control), name=f"task-watch-{job.id}"
        )
        interrupted = Completion(TaskStatus.FAILED, error=TaskError.INTERRUPTED)
        outcome = interrupted
        external_cancel: asyncio.CancelledError | None = None
        try:
            if not self._stopping:
                await control.pulse()
                outcome = await self._runner(job, control)
        except Cancelled:
            outcome = Completion(TaskStatus.CANCELLED)
        except asyncio.CancelledError as exc:
            worker = asyncio.current_task()
            if worker and worker.cancelling():
                external_cancel = exc
            elif control.cancel_event.is_set():
                outcome = Completion(TaskStatus.CANCELLED)
        except Exception as exc:
            code = _failure(exc)
            logger.warning(
                "Background task failed id=%s code=%s type=%s",
                job.id,
                code,
                type(exc).__name__,
            )
            outcome = Completion(TaskStatus.FAILED, error=code)
        finally:
            self._active.pop(job.id, None)
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        if control.interrupted:
            outcome = interrupted
        saved = await self._store.finish(
            job.id,
            outcome.status,
            control.progress,
            utcnow(),
            result=outcome.result,
            error=outcome.error,
        )
        if saved and self._on_finish:
            await self._on_finish(saved)
        if external_cancel is not None:
            raise external_cancel
