"""Workspace-scoped approval snapshots and atomic single-use transitions."""

from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from heapq import nsmallest
from threading import Lock
from typing import Literal, Protocol, get_args

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import defer

from app.db.approval_models import ApprovalTable
from app.exceptions.base import ConflictError

Decision = Literal["executing", "rejected", "expired"]
FinishStatus = Literal["approved", "failed"]


@dataclass(frozen=True)
class ApprovalRecord:
    id: str
    workspace_id: str
    run_id: str
    step_index: int
    requester_id: str
    tool_name: str
    risk_level: str
    created_at: datetime
    expires_at: datetime
    checkpoint: dict[str, object] = field(repr=False)
    status: str = "pending"
    decided_by: str | None = None
    decided_at: datetime | None = None
    feedback: str | None = None
    result: dict[str, object] | None = field(default=None, repr=False)
    reviewable: bool = True


@dataclass(frozen=True)
class ApprovalOutcome:
    """Fields needed for background task reconciliation, excluding private inputs."""

    run_id: str
    status: str
    expires_at: datetime
    decided_at: datetime | None
    result: dict[str, object] | None = field(repr=False)


class ApprovalRepository(Protocol):
    async def create(self, record: ApprovalRecord) -> None: ...

    async def get(
        self, workspace_id: str, approval_id: str
    ) -> ApprovalRecord | None: ...

    async def task_outcomes(
        self, workspace_id: str, requester_id: str, approval_ids: set[str]
    ) -> dict[str, ApprovalOutcome]: ...

    async def list_records(
        self,
        workspace_id: str,
        *,
        requester_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[ApprovalRecord]: ...

    async def decide(
        self,
        workspace_id: str,
        approval_id: str,
        *,
        decision: Decision,
        actor_id: str | None,
        now: datetime,
        feedback: str | None = None,
    ) -> ApprovalRecord | None: ...

    async def finish(
        self,
        workspace_id: str,
        approval_id: str,
        *,
        status: FinishStatus,
        result: dict[str, object] | None,
    ) -> bool: ...

    async def due(
        self, workspace_id: str, now: datetime, *, limit: int = 100
    ) -> list[str]: ...

    async def expired_candidates(
        self, now: datetime, *, limit: int = 100
    ) -> list[tuple[str, str]]: ...

    async def abandoned(
        self, before: datetime, *, limit: int = 100
    ) -> list[ApprovalRecord]: ...


_CONFLICT = "An approval already exists for this run step or approval ID."


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Approval timestamps must include a timezone.")
    return value.astimezone(UTC)


def _pending(record: ApprovalRecord) -> ApprovalRecord:
    if (
        record.status != "pending"
        or record.decided_at is not None
        or record.result is not None
    ):
        raise ValueError("Only pending approvals can be created.")
    return replace(
        record, created_at=_utc(record.created_at), expires_at=_utc(record.expires_at)
    )


class InMemoryApprovalRepository:
    """Keep the compare-and-set atomic even across multiple event-loop threads."""

    def __init__(self) -> None:
        self._records: dict[str, ApprovalRecord] = {}
        self._steps: set[tuple[str, int]] = set()
        self._lock = Lock()

    async def create(self, record: ApprovalRecord) -> None:
        snapshot = deepcopy(_pending(record))
        step = (snapshot.run_id, snapshot.step_index)
        with self._lock:
            if snapshot.id in self._records or step in self._steps:
                raise ConflictError(_CONFLICT)
            self._records[snapshot.id] = snapshot
            self._steps.add(step)

    async def get(self, workspace_id: str, approval_id: str) -> ApprovalRecord | None:
        with self._lock:
            record = self._records.get(approval_id)
        if record is None or record.workspace_id != workspace_id:
            return None
        return deepcopy(record)

    async def task_outcomes(
        self, workspace_id: str, requester_id: str, approval_ids: set[str]
    ) -> dict[str, ApprovalOutcome]:
        with self._lock:
            return {
                key: ApprovalOutcome(
                    row.run_id,
                    row.status,
                    row.expires_at,
                    row.decided_at,
                    deepcopy(row.result),
                )
                for key in approval_ids
                if (row := self._records.get(key)) is not None
                and row.workspace_id == workspace_id
                and row.requester_id == requester_id
            }

    async def list_records(
        self,
        workspace_id: str,
        *,
        requester_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[ApprovalRecord]:
        if limit <= 0:
            return []
        with self._lock:
            rows = [
                row
                for row in self._records.values()
                if row.workspace_id == workspace_id
                and (requester_id is None or row.requester_id == requester_id)
                and (status is None or row.status == status)
            ]
        rows.sort(key=lambda row: (row.created_at, row.id), reverse=True)
        return [replace(row, checkpoint={}, result=None) for row in rows[:limit]]

    async def decide(
        self,
        workspace_id: str,
        approval_id: str,
        *,
        decision: Decision,
        actor_id: str | None,
        now: datetime,
        feedback: str | None = None,
    ) -> ApprovalRecord | None:
        if decision not in get_args(Decision):
            return None
        now = _utc(now)
        with self._lock:
            row = self._records.get(approval_id)
            if (
                row is None
                or row.workspace_id != workspace_id
                or row.status != "pending"
                or (row.expires_at <= now) != (decision == "expired")
            ):
                return None
            claimed = replace(
                row,
                status=decision,
                decided_by=actor_id,
                decided_at=now,
                feedback=feedback,
            )
            self._records[approval_id] = replace(claimed, checkpoint={})
            return claimed

    async def finish(
        self,
        workspace_id: str,
        approval_id: str,
        *,
        status: FinishStatus,
        result: dict[str, object] | None,
    ) -> bool:
        if status not in get_args(FinishStatus):
            return False
        snapshot = deepcopy(result)
        with self._lock:
            row = self._records.get(approval_id)
            if (
                row is None
                or row.workspace_id != workspace_id
                or row.status != "executing"
            ):
                return False
            self._records[approval_id] = replace(row, status=status, result=snapshot)
            return True

    async def due(
        self, workspace_id: str, now: datetime, *, limit: int = 100
    ) -> list[str]:
        return [item_id for _, item_id in self._expired(now, limit, workspace_id)]

    async def expired_candidates(
        self, now: datetime, *, limit: int = 100
    ) -> list[tuple[str, str]]:
        return self._expired(now, limit, None)

    def _expired(
        self, now: datetime, limit: int, workspace_id: str | None
    ) -> list[tuple[str, str]]:
        now = _utc(now)
        with self._lock:
            matches = nsmallest(
                limit,
                (
                    (row.expires_at, row.id, row.workspace_id)
                    for row in self._records.values()
                    if (workspace_id is None or row.workspace_id == workspace_id)
                    and row.status == "pending"
                    and row.expires_at <= now
                ),
            )
        return [(space, approval_id) for _, approval_id, space in matches]

    async def abandoned(
        self, before: datetime, *, limit: int = 100
    ) -> list[ApprovalRecord]:
        before = _utc(before)
        with self._lock:
            rows = nsmallest(
                limit,
                (
                    (row.decided_at, row.id, row)
                    for row in self._records.values()
                    if row.status == "executing"
                    and row.decided_at is not None
                    and row.decided_at <= before
                ),
            )
        return [
            replace(row, checkpoint={}, feedback=None, result=None)
            for _, _, row in rows
        ]


class PostgresApprovalRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create(self, record: ApprovalRecord) -> None:
        statement = (
            insert(ApprovalTable)
            .values(**asdict(_pending(record)))
            .on_conflict_do_nothing()
            .returning(ApprovalTable.id)
        )
        async with self._session_factory.begin() as session:
            if await session.scalar(statement) is None:
                raise ConflictError(_CONFLICT)

    async def get(self, workspace_id: str, approval_id: str) -> ApprovalRecord | None:
        statement = select(ApprovalTable).where(
            ApprovalTable.workspace_id == workspace_id, ApprovalTable.id == approval_id
        )
        async with self._session_factory() as session:
            row = await session.scalar(statement)
            return _to_record(row) if row is not None else None

    async def task_outcomes(
        self, workspace_id: str, requester_id: str, approval_ids: set[str]
    ) -> dict[str, ApprovalOutcome]:
        table = ApprovalTable
        statement = select(
            table.id,
            table.run_id,
            table.status,
            table.expires_at,
            table.decided_at,
            table.result,
        ).where(
            table.workspace_id == workspace_id,
            table.requester_id == requester_id,
            table.id.in_(approval_ids),
        )
        async with self._session_factory() as session:
            rows = await session.execute(statement)
            return {
                key: ApprovalOutcome(run_id, status, expires_at, decided_at, result)
                for key, run_id, status, expires_at, decided_at, result in rows
            }

    async def list_records(
        self,
        workspace_id: str,
        *,
        requester_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[ApprovalRecord]:
        if limit <= 0:
            return []
        table = ApprovalTable
        statement = (
            select(table)
            .where(table.workspace_id == workspace_id)
            .options(
                defer(table.checkpoint, raiseload=True),
                defer(table.result, raiseload=True),
            )
        )
        if requester_id is not None:
            statement = statement.where(table.requester_id == requester_id)
        if status is not None:
            statement = statement.where(table.status == status)
        statement = statement.order_by(table.created_at.desc(), table.id.desc())
        async with self._session_factory() as session:
            rows = await session.scalars(statement.limit(limit))
            return [_to_record(row, summary=True) for row in rows]

    async def decide(
        self,
        workspace_id: str,
        approval_id: str,
        *,
        decision: Decision,
        actor_id: str | None,
        now: datetime,
        feedback: str | None = None,
    ) -> ApprovalRecord | None:
        if decision not in get_args(Decision):
            return None
        now = _utc(now)
        table = ApprovalTable
        # Claim and scrub in one transaction. Release the lock before any tool
        # invocation. Workers arriving afterwards no longer match 'pending'.
        statement = (
            select(table)
            .where(
                table.workspace_id == workspace_id,
                table.id == approval_id,
                table.status == "pending",
                table.expires_at <= now
                if decision == "expired"
                else table.expires_at > now,
            )
            .with_for_update()
        )
        async with self._session_factory.begin() as session:
            row = await session.scalar(statement)
            if row is None:
                return None
            row.status = decision
            row.decided_by = actor_id
            row.decided_at = now
            row.feedback = feedback
            claimed = _to_record(row)
            row.checkpoint = {}
        return claimed

    async def finish(
        self,
        workspace_id: str,
        approval_id: str,
        *,
        status: FinishStatus,
        result: dict[str, object] | None,
    ) -> bool:
        if status not in get_args(FinishStatus):
            return False
        statement = (
            update(ApprovalTable)
            .where(
                ApprovalTable.workspace_id == workspace_id,
                ApprovalTable.id == approval_id,
                ApprovalTable.status == "executing",
            )
            .values(status=status, result=result)
            .returning(ApprovalTable.id)
        )
        async with self._session_factory.begin() as session:
            return await session.scalar(statement) is not None

    async def due(
        self, workspace_id: str, now: datetime, *, limit: int = 100
    ) -> list[str]:
        rows = await self._expired(now, limit, workspace_id)
        return [approval_id for _, approval_id in rows]

    async def expired_candidates(
        self, now: datetime, *, limit: int = 100
    ) -> list[tuple[str, str]]:
        return await self._expired(now, limit, None)

    async def _expired(
        self, now: datetime, limit: int, workspace_id: str | None
    ) -> list[tuple[str, str]]:
        if limit <= 0:
            return []
        table = ApprovalTable
        statement = (
            select(table.workspace_id, table.id)
            .where(table.status == "pending", table.expires_at <= _utc(now))
            .order_by(table.expires_at, table.id)
            .limit(limit)
        )
        if workspace_id is not None:
            statement = statement.where(table.workspace_id == workspace_id)
        async with self._session_factory() as session:
            rows = await session.execute(statement)
            return [(space, approval_id) for space, approval_id in rows]

    async def abandoned(
        self, before: datetime, *, limit: int = 100
    ) -> list[ApprovalRecord]:
        if limit <= 0:
            return []
        table = ApprovalTable
        statement = (
            select(table)
            .where(table.status == "executing", table.decided_at <= _utc(before))
            .options(
                defer(table.checkpoint, raiseload=True),
                defer(table.result, raiseload=True),
                defer(table.feedback, raiseload=True),
            )
            .order_by(table.decided_at, table.id)
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = await session.scalars(statement)
            return [_to_record(row, summary=True, omit_feedback=True) for row in rows]


def _to_record(
    row: ApprovalTable, *, summary: bool = False, omit_feedback: bool = False
) -> ApprovalRecord:
    return ApprovalRecord(
        id=row.id,
        workspace_id=row.workspace_id,
        run_id=row.run_id,
        step_index=row.step_index,
        requester_id=row.requester_id,
        tool_name=row.tool_name,
        risk_level=row.risk_level,
        created_at=_utc(row.created_at),
        expires_at=_utc(row.expires_at),
        checkpoint={} if summary else row.checkpoint,
        status=row.status,
        decided_by=row.decided_by,
        decided_at=_utc(row.decided_at) if row.decided_at is not None else None,
        feedback=None if omit_feedback else row.feedback,
        result=None if summary else row.result,
        reviewable=row.reviewable,
    )
