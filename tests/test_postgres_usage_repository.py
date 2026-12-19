import os
from collections.abc import AsyncGenerator

import pytest

from app.db.init import dispose_db, init_db
from app.db.session import create_async_session_factory
from app.usage.models import UsageRecord
from app.usage.postgres_repository import PostgresUsageRepository

_SKIP_REASON = "Set INTEGRATION_TEST=1 to run PostgreSQL integration tests"

pytestmark = pytest.mark.skipif(
    not os.getenv("INTEGRATION_TEST"),
    reason=_SKIP_REASON,
)


@pytest.fixture()
async def usage_repo() -> AsyncGenerator[PostgresUsageRepository, None]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine") as pg:
        database_url = pg.get_connection_url().replace("psycopg2", "asyncpg")
        await init_db(database_url)
        factory = create_async_session_factory()
        repo = PostgresUsageRepository(factory)
        yield repo
        await dispose_db()


@pytest.mark.asyncio
async def test_record_and_get_daily(usage_repo: PostgresUsageRepository) -> None:
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r1",
            model="llama3",
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
            api_key_hash="hash1",
            usage_date="2026-08-03",
        )
    )
    daily = await usage_repo.get_daily_usage("hash1", "2026-08-03")
    assert len(daily) == 1
    assert daily[0].model == "llama3"
    assert daily[0].request_count == 1
    assert daily[0].total_tokens == 30


@pytest.mark.asyncio
async def test_upsert_accumulates(usage_repo: PostgresUsageRepository) -> None:
    for i in range(3):
        await usage_repo.record_usage(
            UsageRecord(
                request_id=f"r{i}",
                model="llama3",
                prompt_tokens=5,
                completion_tokens=5,
                total_tokens=10,
                api_key_hash="hash1",
                usage_date="2026-08-03",
            )
        )
    daily = await usage_repo.get_daily_usage("hash1", "2026-08-03")
    assert len(daily) == 1
    assert daily[0].request_count == 3
    assert daily[0].total_tokens == 30


@pytest.mark.asyncio
async def test_monthly_aggregation(usage_repo: PostgresUsageRepository) -> None:
    for day in ["2026-08-01", "2026-08-02"]:
        await usage_repo.record_usage(
            UsageRecord(
                request_id="r1",
                model="llama3",
                total_tokens=50,
                api_key_hash="hash1",
                usage_date=day,
            )
        )
    monthly = await usage_repo.get_monthly_usage("hash1", "2026-08")
    assert len(monthly) == 1
    assert monthly[0].total_tokens == 100
    assert monthly[0].request_count == 2


@pytest.mark.asyncio
async def test_get_daily_tokens(usage_repo: PostgresUsageRepository) -> None:
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r1",
            model="llama3",
            total_tokens=40,
            api_key_hash="hash1",
            usage_date="2026-08-03",
        )
    )
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r2",
            model="mistral",
            total_tokens=30,
            api_key_hash="hash1",
            usage_date="2026-08-03",
        )
    )
    total = await usage_repo.get_total_tokens_for_key("hash1", "2026-08-03")
    assert total == 70


@pytest.mark.asyncio
async def test_different_keys_isolated(
    usage_repo: PostgresUsageRepository,
) -> None:
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r1",
            model="llama3",
            total_tokens=100,
            api_key_hash="hash1",
            usage_date="2026-08-03",
        )
    )
    total2 = await usage_repo.get_total_tokens_for_key("hash2", "2026-08-03")
    assert total2 == 0


@pytest.mark.asyncio
async def test_record_without_hash_skipped(
    usage_repo: PostgresUsageRepository,
) -> None:
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r1",
            model="llama3",
            total_tokens=50,
            api_key_hash="",
            usage_date="2026-08-03",
        )
    )
    total = await usage_repo.get_total_tokens_for_key("", "2026-08-03")
    assert total == 0


@pytest.mark.asyncio
async def test_get_all_summary(usage_repo: PostgresUsageRepository) -> None:
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r1",
            model="llama3",
            total_tokens=30,
            api_key_hash="hash1",
            usage_date="2026-08-03",
        )
    )
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r2",
            model="llama3",
            total_tokens=20,
            api_key_hash="hash1",
            usage_date="2026-08-03",
        )
    )
    summary = await usage_repo.get_all_summary()
    assert summary.total_requests == 2
    assert summary.total_tokens == 50
    assert summary.by_model["llama3"]["requests"] == 2


@pytest.mark.asyncio
async def test_get_summary_for_key_is_isolated(
    usage_repo: PostgresUsageRepository,
) -> None:
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r1",
            model="llama3",
            total_tokens=30,
            api_key_hash="hash1",
            usage_date="2026-08-03",
        )
    )
    await usage_repo.record_usage(
        UsageRecord(
            request_id="r2",
            model="mistral",
            total_tokens=300,
            api_key_hash="hash2",
            usage_date="2026-08-03",
        )
    )

    summary = await usage_repo.get_summary_for_key("hash1")

    assert summary.total_requests == 1
    assert summary.total_tokens == 30
    assert set(summary.by_model) == {"llama3"}


async def test_same_key_and_model_in_two_workspaces(
    usage_repo: PostgresUsageRepository,
) -> None:
    for workspace, tokens in (("a", 4), ("b", 20), ("a", 3), (None, 2), (None, 5)):
        await usage_repo.record_usage(
            UsageRecord(
                request_id=f"r-{tokens}",
                model="same",
                total_tokens=tokens,
                api_key_hash="session",
                workspace_id=workspace,
                usage_date="2026-09-09",
            )
        )
    assert await usage_repo.get_total_tokens_for_workspace("a", "2026-09-09") == 7
    assert await usage_repo.get_total_tokens_for_workspace("b", "2026-09-09") == 20
    assert await usage_repo.get_total_tokens_for_key("session", "2026-09-09") == 34
    daily = await usage_repo.get_daily_usage("session", "2026-09-09")
    assert [(row.model, row.total_tokens) for row in daily] == [("same", 34)]
    summary = await usage_repo.get_summary_for_key("session", workspace_id="b")
    assert summary.total_tokens == 20
    assert summary.total_requests == 1


async def test_migrate_workspace_switching_preserves_legacy_rows(
    usage_repo: PostgresUsageRepository,
) -> None:
    from sqlalchemy import text

    from app.db.init import get_engine, migrate_auth_schema, migrate_usage_schema

    engine = get_engine()
    assert engine is not None
    # Rebuild the previous constraints in this test's disposable container.
    async with engine.begin() as conn:
        await conn.execute(
            text("ALTER TABLE api_keys DROP COLUMN IF EXISTS can_switch_workspace")
        )
        await conn.execute(
            text(
                "INSERT INTO api_keys (id, key_hash, name, status) "
                "VALUES (gen_random_uuid(), 'old-key', 'legacy', 'active')"
            )
        )
        await conn.execute(
            text("DROP INDEX IF EXISTS uq_daily_usage_key_scope_date_model")
        )
        await conn.execute(
            text(
                "ALTER TABLE daily_usage DROP CONSTRAINT IF EXISTS "
                "uq_daily_usage_key_date_model"
            )
        )
        await conn.execute(
            text(
                "ALTER TABLE daily_usage ADD CONSTRAINT uq_daily_usage_key_date_model "
                "UNIQUE (api_key_hash, usage_date, model)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO daily_usage (api_key_hash, usage_date, model, "
                "request_count, prompt_tokens, completion_tokens, total_tokens) "
                "VALUES ('old-key', '2026-09-09', 'same', 1, 2, 3, 5)"
            )
        )

    for _ in range(2):
        await migrate_auth_schema(engine)
        await migrate_usage_schema(engine)

    async with engine.begin() as conn:
        assert (
            await conn.scalar(
                text(
                    "SELECT can_switch_workspace FROM api_keys WHERE key_hash='old-key'"
                )
            )
            is False
        )

    for workspace in (None, "a", "b"):
        await usage_repo.record_usage(
            UsageRecord(
                request_id=f"r-{workspace}",
                model="same",
                total_tokens=2,
                api_key_hash="old-key",
                workspace_id=workspace,
                usage_date="2026-09-09",
            )
        )

    async with engine.begin() as conn:
        rows = await conn.execute(
            text("SELECT workspace_id, total_tokens FROM daily_usage")
        )
        assert dict(rows.tuples().all()) == {None: 7, "a": 2, "b": 2}
