"""Integration tests for multi-agent canvas config CRUD via API.

Requires INTEGRATION_TEST=1 and Docker for an isolated PostgreSQL instance.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import provide_api_key_service
from app.core.container import clear_container_cache
from app.core.settings import get_settings
from app.main import app

pytestmark = pytest.mark.skipif(
    not os.getenv("INTEGRATION_TEST"),
    reason="Set INTEGRATION_TEST=1 to run config API integration tests",
)


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    from testcontainers.community.postgres import PostgresContainer

    with (
        PostgresContainer("postgres:16-alpine") as pg,
        pytest.MonkeyPatch.context() as env,
    ):
        env.setenv(
            "DATABASE_URL", pg.get_connection_url().replace("psycopg2", "asyncpg")
        )
        env.setenv("AUTH_STORAGE", "postgres")
        env.setenv("LLM_PROVIDER", "mock")
        env.setenv("INITIAL_API_KEY", "")
        env.setenv("ADMIN_API_KEYS", "")
        clear_container_cache()
        get_settings.cache_clear()
        try:
            with TestClient(app) as http:
                yield http
        finally:
            get_settings.cache_clear()


_AUTH_HEADERS = {"Authorization": "Bearer sk-test-integration"}

_SAMPLE_DAG = {
    "nodes": [
        {"id": "task_1", "role": "research", "description": "Search"},
        {"id": "task_2", "role": "writer", "description": "Write"},
    ],
    "edges": [{"id": "e1", "source": "task_1", "target": "task_2"}],
}


def test_create_config(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/multi-agent/configs",
        json={
            "name": "Research Pipeline",
            "description": "A test pipeline",
            "dag": _SAMPLE_DAG,
            "orchestration_config": {"failure_policy": "fail_fast"},
        },
        headers=_AUTH_HEADERS,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["name"] == "Research Pipeline"
    assert data["version"] == 1
    assert len(data["dag"]["nodes"]) == 2


def test_list_configs(client: TestClient) -> None:
    client.post(
        "/api/v1/multi-agent/configs",
        json={"name": "List Test", "dag": _SAMPLE_DAG},
        headers=_AUTH_HEADERS,
    )
    resp = client.get("/api/v1/multi-agent/configs", headers=_AUTH_HEADERS)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_get_config(client: TestClient) -> None:
    created = client.post(
        "/api/v1/multi-agent/configs",
        json={"name": "Get Test", "dag": _SAMPLE_DAG},
        headers=_AUTH_HEADERS,
    )
    config_id = created.json()["id"]
    resp = client.get(f"/api/v1/multi-agent/configs/{config_id}", headers=_AUTH_HEADERS)
    assert resp.status_code == 200
    assert resp.json()["id"] == config_id


def test_update_config(client: TestClient) -> None:
    created = client.post(
        "/api/v1/multi-agent/configs",
        json={"name": "Update Test", "dag": _SAMPLE_DAG},
        headers=_AUTH_HEADERS,
    )
    config_id = created.json()["id"]
    resp = client.put(
        f"/api/v1/multi-agent/configs/{config_id}",
        json={"name": "Updated Name"},
        headers=_AUTH_HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Updated Name"
    assert resp.json()["version"] == 2


def test_delete_config(client: TestClient) -> None:
    created = client.post(
        "/api/v1/multi-agent/configs",
        json={"name": "Delete Test", "dag": _SAMPLE_DAG},
        headers=_AUTH_HEADERS,
    )
    config_id = created.json()["id"]
    resp = client.delete(
        f"/api/v1/multi-agent/configs/{config_id}", headers=_AUTH_HEADERS
    )
    assert resp.status_code == 204
    get_resp = client.get(
        f"/api/v1/multi-agent/configs/{config_id}", headers=_AUTH_HEADERS
    )
    assert get_resp.status_code == 404


def test_export_import_config(client: TestClient) -> None:
    created = client.post(
        "/api/v1/multi-agent/configs",
        json={"name": "Export Test", "dag": _SAMPLE_DAG},
        headers=_AUTH_HEADERS,
    )
    config_id = created.json()["id"]
    export_resp = client.get(
        f"/api/v1/multi-agent/configs/{config_id}/export",
        headers=_AUTH_HEADERS,
    )
    assert export_resp.status_code == 200
    export_data = export_resp.json()
    assert export_data["name"] == "Export Test"

    import_resp = client.post(
        "/api/v1/multi-agent/configs/import",
        json={"name": "Imported Config", "dag": export_data["dag"]},
        headers=_AUTH_HEADERS,
    )
    assert import_resp.status_code == 201
    assert import_resp.json()["name"] == "Imported Config"


def test_postgres_login_switches_canvas_without_rebinding_keys(
    client: TestClient,
) -> None:
    app.dependency_overrides.pop(provide_api_key_service)
    account = {"email": "canvas@test.com", "password": "secret123"}
    registered = client.post(
        "/api/v1/auth/register", json={**account, "display_name": "Tester"}
    )
    assert registered.status_code == 201
    login = client.post("/api/v1/auth/login", json=account)
    assert login.status_code == 200
    auth = {"Authorization": f"Bearer {login.json()['api_key']}"}
    second = client.post("/api/v1/workspaces", json={"name": "Other"}, headers=auth)
    assert second.status_code == 201
    target = {**auth, "X-Workspace-Id": second.json()["id"]}
    path = "/api/v1/multi-agent/configs"
    created = client.post(
        path, json={"name": "Private", "dag": _SAMPLE_DAG}, headers=target
    )
    assert created.status_code == 201
    item = f"{path}/{created.json()['id']}"
    assert client.get(item, headers=auth).status_code == 404
    assert client.get(path, headers=auth).json() == []
    assert client.get(item, headers=target).status_code == 200
    key = client.post("/api/v1/auth/keys", json={"name": "bot"}, headers=target)
    assert key.status_code == 201
    fixed = {"Authorization": f"Bearer {key.json()['raw_key']}"}
    assert client.get(item, headers=fixed).status_code == 200
    first = registered.json()["workspace"]["id"]
    assert (
        client.get(path, headers={**fixed, "X-Workspace-Id": first}).status_code == 403
    )
