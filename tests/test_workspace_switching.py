"""Request-scoped workspace selection using real auth and resource endpoints."""

from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.auth import RegisterResponse
from app.auth.dependencies import provide_api_key_service
from app.auth.hash import hash_api_key
from app.auth.memory_repository import (
    InMemoryAPIKeyRepository,
    create_in_memory_repository,
)
from app.auth.models import APIKeyRecord
from app.auth.service import APIKeyService
from app.core.container import clear_container_cache
from app.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    clear_container_cache()
    keys = APIKeyService(create_in_memory_repository("legacy-test"))
    app.dependency_overrides[provide_api_key_service] = lambda: keys
    try:
        yield TestClient(app)
    finally:
        clear_container_cache()


def _register(client: TestClient, name: str = "alice") -> RegisterResponse:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"{name}@example.org",
            "display_name": name,
            "password": "secret123",
        },
    )
    assert response.status_code == 201
    return RegisterResponse.model_validate(response.json())


def _headers(key: str, workspace: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {key}"}
    if workspace is not None:
        headers["X-Workspace-Id"] = workspace
    return headers


def _second_space(client: TestClient, key: str) -> str:
    response = client.post(
        "/api/v1/workspaces", headers=_headers(key), json={"name": "Team B"}
    )
    assert response.status_code == 201
    return str(response.json()["id"])


def test_selection_is_request_local_for_agent_prompt_and_billing(
    client: TestClient,
) -> None:
    user = _register(client)
    team = _second_space(client, user.api_key)
    first = _headers(user.api_key)
    second = _headers(user.api_key, team)
    agent = client.post(
        "/api/v1/agents", headers=second, json={"name": "team bot", "model": "mock"}
    )
    assert agent.status_code == 201
    assert agent.json()["workspace_id"] == team
    assert client.get("/api/v1/agents", headers=first).json() == []
    assert client.get("/api/v1/agents", headers=second).json() == [agent.json()]
    assert (
        client.get(f"/api/v1/agents/{agent.json()['id']}", headers=first).status_code
        == 404
    )
    prompt_path = "/api/v1/prompts/team/versions"
    assert (
        client.post(
            prompt_path, headers=second, json={"content": "Team prompt"}
        ).status_code
        == 201
    )
    assert client.get(prompt_path, headers=first).json() == []
    assert len(client.get(prompt_path, headers=second).json()) == 1
    for headers, space, count in (
        (second, team, 1),
        (first, user.workspace.id, 0),
    ):
        profile = client.get("/api/v1/auth/me", headers=headers).json()
        assert profile["active_workspace_id"] == space
        assert profile["can_switch_workspace"] is True
        billing = client.get("/api/v1/billing", headers=headers).json()
        assert billing["resources"]["agents"]["count"] == count


def test_nonmember_and_removed_member_cannot_read_or_write(client: TestClient) -> None:
    owner = _register(client)
    other = _register(client, "bob")
    members = f"/api/v1/workspaces/{owner.workspace.id}/members"
    owner_auth = _headers(owner.api_key)
    target = _headers(other.api_key, owner.workspace.id)
    assert client.get("/api/v1/agents", headers=target).status_code == 403
    assert (
        client.post(
            members,
            headers=owner_auth,
            json={"email": other.user.email, "role": "viewer"},
        ).status_code
        == 201
    )
    assert client.get("/api/v1/agents", headers=target).status_code == 200
    tools = client.get("/api/v1/tools", headers=target).json()
    assert tools and all(not tool["can_manage"] for tool in tools)
    assert (
        client.post(
            "/api/v1/agents", headers=target, json={"name": "bad", "model": "mock"}
        ).status_code
        == 403
    )
    member = f"{members}/{other.user.id}"
    assert client.put(member, headers=owner_auth, json={"role": "member"}).is_success
    assert (
        client.post(
            "/api/v1/agents", headers=target, json={"name": "ok", "model": "mock"}
        ).status_code
        == 201
    )
    fixed = client.post("/api/v1/auth/keys", headers=target, json={"name": "bot"})
    assert fixed.status_code == 201
    assert client.delete(member, headers=owner_auth).is_success
    for headers in (target, _headers(fixed.json()["raw_key"])):
        assert client.get("/api/v1/agents", headers=headers).status_code == 403
    assert client.get("/api/v1/agents", headers=_headers(other.api_key)).json() == []


def test_personal_key_cannot_switch_even_when_its_owner_can(client: TestClient) -> None:
    user = _register(client)
    team = _second_space(client, user.api_key)
    created = client.post(
        "/api/v1/auth/keys",
        headers=_headers(user.api_key, team),
        json={"name": "alice@example.org-login", "can_switch_workspace": True},
    )
    assert created.status_code == 201
    key = created.json()["raw_key"]
    fixed = _headers(key)
    me = client.get("/api/v1/auth/me", headers=fixed).json()
    assert me["active_workspace_id"] == team
    assert me["can_switch_workspace"] is False
    assert [ws["id"] for ws in me["workspaces"]] == [team]
    assert client.get("/api/v1/agents", headers=_headers(key, team)).is_success
    assert (
        client.get(
            "/api/v1/agents", headers=_headers(key, user.workspace.id)
        ).status_code
        == 403
    )
    workspaces = "/api/v1/workspaces"
    assert [ws["id"] for ws in client.get(workspaces, headers=fixed).json()] == [team]
    assert (
        client.post(workspaces, headers=fixed, json={"name": "new"}).status_code == 403
    )
    assert (
        client.get(
            f"{workspaces}/{user.workspace.id}/members", headers=fixed
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"{workspaces}/{user.workspace.id}",
            headers=_headers(user.api_key, team),
            json={"name": "wrong space"},
        ).status_code
        == 403
    )
    keys = client.get("/api/v1/auth/keys", headers=fixed).json()
    assert [k["key_hash_prefix"] for k in keys] == [created.json()["key_hash_prefix"]]
    other = client.get("/api/v1/auth/keys", headers=_headers(user.api_key)).json()
    session_prefix = next(
        k["key_hash_prefix"] for k in other if k["name"].endswith("-default")
    )
    assert (
        client.delete(f"/api/v1/auth/keys/{session_prefix}", headers=fixed).status_code
        == 404
    )


def test_workspace_header_is_never_silently_ignored(client: TestClient) -> None:
    user = _register(client)
    path = "/api/v1/agents"
    for value in ("", "not-a-uuid", f"{user.workspace.id},{user.workspace.id}"):
        assert (
            client.get(path, headers=_headers(user.api_key, value)).status_code == 422
        )
    headers = list(_headers(user.api_key, user.workspace.id).items())
    headers.append(("X-Workspace-Id", str(uuid4())))
    assert client.get(path, headers=headers).status_code == 422
    assert (
        client.get(path, headers=_headers(user.api_key, str(uuid4()))).status_code
        == 403
    )
    assert client.get(path, headers=_headers("legacy-test")).status_code == 200
    assert (
        client.get(path, headers=_headers("legacy-test", user.workspace.id)).status_code
        == 403
    )


@pytest.mark.parametrize(
    ("operation", "body"),
    [("versions", {"content": "private"}), ("activate", {"version": 1})],
)
def test_lost_workspace_binding_does_not_make_a_personal_key_global(
    client: TestClient, operation: str, body: dict[str, object]
) -> None:
    # A deleted workspace leaves its FK null in api_keys.
    orphan = APIKeyRecord(
        key_hash=hash_api_key("orphan"), name="orphan", user_id=str(uuid4())
    )
    keys = APIKeyService(InMemoryAPIKeyRepository([orphan]))
    app.dependency_overrides[provide_api_key_service] = lambda: keys
    response = client.post(
        f"/api/v1/prompts/team/{operation}",
        headers=_headers("orphan"),
        json=body,
    )
    assert response.status_code == 403
