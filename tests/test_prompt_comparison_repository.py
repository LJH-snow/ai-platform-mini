"""Tenant isolation and snapshot semantics for prompt comparison history."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest

from app.db.init import dispose_db, init_db
from app.db.session import create_async_session_factory
from app.evals.prompt_comparison_repository import (
    InMemoryPromptComparisonRepository,
    PostgresPromptComparisonRepository,
    PromptComparisonRecord,
    PromptComparisonRepository,
)

_POSTGRES = pytest.mark.skipif(
    not os.getenv("INTEGRATION_TEST"),
    reason="Set INTEGRATION_TEST=1 to run PostgreSQL integration tests",
)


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
async def repo(
    request: pytest.FixtureRequest,
) -> AsyncIterator[PromptComparisonRepository]:
    if request.param == "memory":
        yield InMemoryPromptComparisonRepository()
    else:
        async with _database():
            yield PostgresPromptComparisonRepository(create_async_session_factory())


@_POSTGRES
async def test_history_survives_database_reinitialization() -> None:
    async with _database() as url:
        original = PostgresPromptComparisonRepository(create_async_session_factory())
        saved = await original.save(
            PromptComparisonRecord("first", "deleted-agent", "support", {"version": 3})
        )
        await dispose_db()
        await init_db(url)
        restored = PostgresPromptComparisonRepository(create_async_session_factory())
        assert await restored.get_run("first", saved.id) == saved


async def test_history_is_scoped_before_filtering_and_limiting(
    repo: PromptComparisonRepository,
) -> None:
    first, second, other_prompt, other_agent, foreign = [
        await repo.save(PromptComparisonRecord(space, agent, name, {}))
        for space, agent, name in (
            ("a", "agent", "support"),
            ("a", "agent", "support"),
            ("a", "agent", "research"),
            ("a", "other", "support"),
            ("b", "agent", "support"),
        )
    ]
    assert await repo.get_run("a", foreign.id) is None
    assert await repo.get_run("b", foreign.id) == foreign
    assert await repo.list_runs("a", agent_id="agent") == [other_prompt, second, first]
    assert await repo.list_runs("a", prompt_name="support") == [
        other_agent,
        second,
        first,
    ]
    assert await repo.list_runs(
        "a", agent_id="agent", prompt_name="support", limit=1
    ) == [second]


async def test_history_keeps_nested_snapshots_independent_of_callers(
    repo: PromptComparisonRepository,
) -> None:
    cases = [{"status": "completed"}]
    original = PromptComparisonRecord("a", "agent", "support", {"cases": cases})
    saved = await repo.save(original)
    assert saved.created_at is not None
    assert saved.created_at.utcoffset() == timedelta(0)
    cases.clear()
    assert saved.payload == {"cases": [{"status": "completed"}]}
    saved.payload.clear()
    listed = (await repo.list_runs("a"))[0]
    assert listed.payload == {"cases": [{"status": "completed"}]}
    listed_cases = listed.payload["cases"]
    assert isinstance(listed_cases, list)
    listed_cases.clear()
    detail = await repo.get_run("a", saved.id)
    assert detail is not None
    assert detail.payload == {"cases": [{"status": "completed"}]}
    detail.payload.clear()
    assert (await repo.list_runs("a"))[0].payload == {
        "cases": [{"status": "completed"}]
    }
