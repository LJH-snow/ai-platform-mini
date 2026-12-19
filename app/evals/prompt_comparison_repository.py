"""Workspace-scoped, append-only prompt comparison snapshots."""

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import islice
from typing import Protocol

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.benchmark_models import PromptComparisonRunTable


@dataclass(frozen=True)
class PromptComparisonRecord:
    workspace_id: str
    agent_id: str
    prompt_name: str
    payload: dict[str, object]
    id: int = 0
    created_at: datetime | None = None


class PromptComparisonRepository(Protocol):
    async def save(self, record: PromptComparisonRecord) -> PromptComparisonRecord: ...

    async def list_runs(
        self,
        workspace_id: str,
        *,
        agent_id: str | None = None,
        prompt_name: str | None = None,
        limit: int = 20,
    ) -> list[PromptComparisonRecord]: ...

    async def get_run(
        self, workspace_id: str, run_id: int
    ) -> PromptComparisonRecord | None: ...


class InMemoryPromptComparisonRepository:
    def __init__(self) -> None:
        self._runs: dict[int, PromptComparisonRecord] = {}

    async def save(self, record: PromptComparisonRecord) -> PromptComparisonRecord:
        stored = replace(
            record,
            id=len(self._runs) + 1,
            created_at=datetime.now(UTC),
            payload=deepcopy(record.payload),
        )
        self._runs[stored.id] = stored
        return deepcopy(stored)

    async def list_runs(
        self,
        workspace_id: str,
        *,
        agent_id: str | None = None,
        prompt_name: str | None = None,
        limit: int = 20,
    ) -> list[PromptComparisonRecord]:
        matches = (
            record
            for record in reversed(self._runs.values())
            if record.workspace_id == workspace_id
            and (agent_id is None or record.agent_id == agent_id)
            and (prompt_name is None or record.prompt_name == prompt_name)
        )
        return [deepcopy(record) for record in islice(matches, limit)]

    async def get_run(
        self, workspace_id: str, run_id: int
    ) -> PromptComparisonRecord | None:
        record = self._runs.get(run_id)
        if record is None or record.workspace_id != workspace_id:
            return None
        return deepcopy(record)


class PostgresPromptComparisonRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def save(self, record: PromptComparisonRecord) -> PromptComparisonRecord:
        statement = (
            insert(PromptComparisonRunTable)
            .values(
                workspace_id=record.workspace_id,
                agent_id=record.agent_id,
                prompt_name=record.prompt_name,
                payload=record.payload,
            )
            .returning(PromptComparisonRunTable)
        )
        async with self._session_factory.begin() as session:
            result = await session.execute(statement)
            return _to_record(result.scalar_one())

    async def list_runs(
        self,
        workspace_id: str,
        *,
        agent_id: str | None = None,
        prompt_name: str | None = None,
        limit: int = 20,
    ) -> list[PromptComparisonRecord]:
        table = PromptComparisonRunTable
        statement = select(table).where(table.workspace_id == workspace_id)
        if agent_id is not None:
            statement = statement.where(table.agent_id == agent_id)
        if prompt_name is not None:
            statement = statement.where(table.prompt_name == prompt_name)
        statement = statement.order_by(table.created_at.desc(), table.id.desc())
        async with self._session_factory() as session:
            rows = await session.scalars(statement.limit(limit))
            return [_to_record(row) for row in rows]

    async def get_run(
        self, workspace_id: str, run_id: int
    ) -> PromptComparisonRecord | None:
        table = PromptComparisonRunTable
        statement = select(table).where(
            table.workspace_id == workspace_id, table.id == run_id
        )
        async with self._session_factory() as session:
            row = await session.scalar(statement)
            return _to_record(row) if row is not None else None


def _to_record(row: PromptComparisonRunTable) -> PromptComparisonRecord:
    return PromptComparisonRecord(
        workspace_id=row.workspace_id,
        agent_id=row.agent_id,
        prompt_name=row.prompt_name,
        payload=row.payload,
        id=row.id,
        created_at=row.created_at.astimezone(UTC),
    )
