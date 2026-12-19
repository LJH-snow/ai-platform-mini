"""Workspace switching must not mix usage or quota for the same credential."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.api.auth import _clear_auth_service_caches
from app.auth.dependencies import provide_api_key_service
from app.auth.hash import hash_api_key
from app.auth.memory_repository import InMemoryAPIKeyRepository
from app.auth.service import APIKeyService
from app.core.container import provide_usage_service
from app.exceptions.base import QuotaExceededError
from app.main import app
from app.quota.memory_repository import InMemoryQuotaRepository
from app.quota.models import QuotaConfig
from app.quota.service import QuotaService
from app.usage.memory_repository import InMemoryUsageRepository
from app.usage.models import UsageRecord
from app.usage.service import UsageService


async def test_workspace_usage_summary_dashboard_export_and_billing() -> None:
    usage = UsageService(InMemoryUsageRepository())
    keys = APIKeyService(InMemoryAPIKeyRepository([]))
    app.dependency_overrides[provide_api_key_service] = lambda: keys
    app.dependency_overrides[provide_usage_service] = lambda: usage
    _clear_auth_service_caches()
    try:
        client = TestClient(app)
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "email": "usage@test.com",
                "display_name": "Usage",
                "password": "secret123",
            },
        )
        assert registered.status_code == 201
        raw = registered.json()["api_key"]
        first = registered.json()["workspace"]["id"]
        auth = {"Authorization": f"Bearer {raw}"}
        created = client.post(
            "/api/v1/workspaces", headers=auth, json={"name": "Second"}
        )
        assert created.status_code == 201
        second = created.json()["id"]
        for key, workspace, tokens in (
            (hash_api_key(raw), first, 10),
            (hash_api_key(raw), second, 23),
            ("other-key", second, 4),
        ):
            await usage.record(
                UsageRecord(
                    request_id=f"r-{tokens}",
                    model="same",
                    total_tokens=tokens,
                    api_key_hash=key,
                    workspace_id=workspace,
                )
            )

        for workspace, own, total in (
            (first, 10, 10),
            (second, 23, 27),
            (first, 10, 10),
        ):
            headers = {**auth, "X-Workspace-Id": workspace}
            summary = client.get("/api/v1/usage", headers=headers)
            assert summary.json()["total_tokens"] == own
            dashboard = client.get("/api/v1/usage/dashboard", headers=headers).json()
            assert dashboard["trend"][0]["total_tokens"] == total
            assert dashboard["model_ranking"][0]["total_tokens"] == total
            assert dashboard["key_ranking"][0]["total_tokens"] == own
            export = client.get("/api/v1/usage/export?format=json", headers=headers)
            assert export.json() == dashboard
            billing = client.get("/api/v1/billing", headers=headers)
            assert billing.json()["usage"]["total_tokens"] == total
    finally:
        _clear_auth_service_caches()


@pytest.mark.parametrize("daily, monthly", [(100, None), (None, 100)])
async def test_extending_reservation_uses_only_its_workspace(
    daily: int | None, monthly: int | None
) -> None:
    usage = InMemoryUsageRepository()
    quota = QuotaService(
        usage,
        InMemoryQuotaRepository(usage),
        QuotaConfig(
            daily_token_limit=daily,
            monthly_token_limit=monthly,
            quota_scope="workspace",
        ),
    )
    await usage.record_usage(
        UsageRecord(
            request_id="r",
            model="same",
            total_tokens=60,
            api_key_hash="session",
            workspace_id="first",
            usage_date=datetime.now(UTC).date().isoformat(),
        )
    )
    await quota.reserve("session", 40, workspace_id="first")
    await quota.reserve("other-key", 20, workspace_id="second")
    reservation = await quota.reserve("session", 60, workspace_id="second")
    assert reservation is not None

    await quota.extend(reservation.reservation_id, 20, workspace_id="second")
    with pytest.raises(QuotaExceededError):
        await quota.extend(reservation.reservation_id, 1, workspace_id="second")
