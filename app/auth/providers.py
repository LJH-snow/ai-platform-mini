"""Shared identity services used by both authentication and management routes."""

from functools import lru_cache

from app.auth.user_service import UserService
from app.auth.users_repository import (
    InMemoryUserRepository,
    PostgresUserRepository,
    UserRepository,
)
from app.auth.workspace_service import WorkspaceService
from app.auth.workspaces_repository import (
    InMemoryWorkspaceRepository,
    PostgresWorkspaceRepository,
    WorkspaceRepository,
)
from app.core.settings import get_settings


@lru_cache
def _provide_user_repository() -> UserRepository:
    settings = get_settings()
    if settings.auth_storage == "postgres":
        from app.db.session import create_async_session_factory

        session_factory = create_async_session_factory()
        return PostgresUserRepository(session_factory)
    return InMemoryUserRepository()


@lru_cache
def _provide_workspace_repository() -> WorkspaceRepository:
    settings = get_settings()
    if settings.auth_storage == "postgres":
        from app.db.session import create_async_session_factory

        session_factory = create_async_session_factory()
        return PostgresWorkspaceRepository(session_factory)
    return InMemoryWorkspaceRepository()


@lru_cache
def provide_user_service() -> UserService:
    return UserService(repository=_provide_user_repository())


@lru_cache
def provide_workspace_service() -> WorkspaceService:
    from app.core.container import provide_audit_service, provide_entitlement_service

    return WorkspaceService(
        workspace_repo=_provide_workspace_repository(),
        user_repo=_provide_user_repository(),
        audit=provide_audit_service(),
        entitlement=provide_entitlement_service(),
    )


# Helper to clear auth caches in container shutdown
def _clear_auth_service_caches() -> None:
    provide_user_service.cache_clear()
    provide_workspace_service.cache_clear()
    _provide_user_repository.cache_clear()
    _provide_workspace_repository.cache_clear()
