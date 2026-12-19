from dataclasses import replace
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.hash import hash_api_key
from app.auth.identity import IdentityContext
from app.auth.memory_repository import create_in_memory_repository
from app.auth.models import APIKey
from app.auth.providers import provide_workspace_service
from app.auth.repository import APIKeyRepository
from app.auth.service import APIKeyService
from app.auth.workspace_service import WorkspaceService
from app.core.context import RequestContext
from app.core.settings import get_settings
from app.exceptions.base import AuthenticationError, AuthorizationError, ValidationError

_bearer_scheme = HTTPBearer(auto_error=False)


@lru_cache
def provide_api_key_service() -> APIKeyService:
    settings = get_settings()
    if settings.auth_storage == "postgres":
        from app.auth.postgres_repository import PostgresAPIKeyRepository
        from app.db.session import create_async_session_factory

        session_factory = create_async_session_factory()
        repository: APIKeyRepository = PostgresAPIKeyRepository(session_factory)
    else:
        repository = create_in_memory_repository(settings.api_keys.get_secret_value())
    return APIKeyService(repository=repository)


@lru_cache
def _admin_key_hashes() -> frozenset[str]:
    settings = get_settings()
    raw = settings.admin_api_keys.get_secret_value()
    if not raw:
        return frozenset()
    return frozenset(hash_api_key(k.strip()) for k in raw.split(",") if k.strip())


def is_configured_admin_key_hash(key_hash: str) -> bool:
    """Return whether a key hash belongs to the configured admin allowlist."""

    return key_hash in _admin_key_hashes()


def is_configured_admin_key_prefix(prefix: str) -> bool:
    """Return whether a hash prefix belongs to a configured admin key."""

    return any(key_hash.startswith(prefix) for key_hash in _admin_key_hashes())


async def require_admin_key(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Security(_bearer_scheme)
    ],
    service: Annotated[APIKeyService, Depends(provide_api_key_service)],
) -> APIKey:
    if credentials is None:
        raise AuthenticationError("Missing Authorization header.")

    api_key = await service.validate(credentials.credentials)
    admin_hashes = _admin_key_hashes()

    if not admin_hashes:
        raise AuthorizationError("Admin access not configured.")

    if api_key.key not in admin_hashes:
        raise AuthorizationError("Admin access required.")

    _update_context(request, api_key, role=None)
    return api_key


def _requested_workspace(request: Request, header: str | None) -> str | None:
    """Keep explicit route and header selectors consistent."""
    route_id: str | None = request.path_params.get("workspace_id")
    if header is None and route_id is None:
        return None
    if len(request.headers.getlist("X-Workspace-Id")) > 1:
        raise ValidationError("Expected one X-Workspace-Id header.")
    raw = header if header is not None else route_id
    if raw is None or len(raw) != 36:
        raise ValidationError("Expected a workspace UUID.")
    try:
        workspace_id = str(UUID(raw))
    except ValueError as exc:
        raise ValidationError("Expected a workspace UUID.") from exc
    if workspace_id != raw.lower():
        raise ValidationError("Expected a workspace UUID.")
    if route_id is not None and route_id != workspace_id:
        raise AuthorizationError("Workspace selection does not match the route.")
    return workspace_id


async def require_authenticated_key(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Security(_bearer_scheme)
    ],
    service: Annotated[APIKeyService, Depends(provide_api_key_service)],
    workspaces: Annotated[WorkspaceService, Depends(provide_workspace_service)],
    workspace_header: Annotated[
        str | None,
        Header(alias="X-Workspace-Id", description="Optional target workspace UUID."),
    ] = None,
) -> APIKey:
    """Validate the credential, then resolve the workspace for this request only."""
    if not get_settings().auth_enabled:
        api_key = APIKey(key="disabled", name="authentication-disabled")
    else:
        if credentials is None:
            raise AuthenticationError("Missing Authorization header.")
        api_key = await service.validate(credentials.credentials)

    selected = _requested_workspace(request, workspace_header)
    if selected is not None and selected != api_key.workspace_id:
        if not api_key.can_switch_workspace or api_key.user_id is None:
            raise AuthorizationError("This API key cannot switch workspaces.")
        api_key = replace(api_key, workspace_id=selected)

    role = None
    if api_key.user_id is not None and api_key.workspace_id is not None:
        role = await workspaces.require_role(api_key.workspace_id, api_key.user_id)
    elif api_key.can_switch_workspace:
        raise AuthorizationError("A valid workspace membership is required.")
    _update_context(request, api_key, role)
    return api_key


async def require_api_key(
    request: Request,
    api_key: Annotated[APIKey, Depends(require_authenticated_key)],
) -> APIKey:
    """Apply workspace write restrictions separately from account operations."""
    context: RequestContext = request.state.context
    if (
        context.identity is not None
        and context.identity.role == "viewer"
        and request.method not in {"GET", "HEAD", "OPTIONS"}
    ):
        raise AuthorizationError("This workspace role is read-only.")
    return api_key


def _update_context(request: Request, api_key: APIKey, role: str | None) -> None:
    context: RequestContext = request.state.context
    identity = IdentityContext(
        user_id=api_key.user_id,
        workspace_id=api_key.workspace_id,
        api_key_id=api_key.id,
        api_key_hash=api_key.key,
        role=role,
    )
    request.state.context = context.with_auth(api_key.key, api_key.name).with_identity(
        identity
    )
