"""Resolve a fresh identity when queued work or an approval is executed."""

from dataclasses import replace

from app.auth.identity import IdentityContext
from app.auth.models import APIKey
from app.auth.service import APIKeyService
from app.auth.workspace_service import WorkspaceService
from app.core.context import RequestContext
from app.exceptions.base import AuthenticationError, AuthorizationError


async def resolve_requester(
    *,
    key_hash: str,
    requester_id: str,
    workspace_id: str,
    request_id: str,
    keys: APIKeyService,
    workspaces: WorkspaceService,
) -> tuple[RequestContext, APIKey]:
    try:
        key = await keys.validate_hash(key_hash)
    except AuthenticationError:
        raise AuthorizationError(
            "The requesting credential is no longer active."
        ) from None
    if key.user_id != requester_id or (
        key.workspace_id != workspace_id and not key.can_switch_workspace
    ):
        raise AuthorizationError("The requesting credential is no longer valid here.")
    role = await workspaces.require_role(workspace_id, requester_id)
    if role == "viewer":
        raise AuthorizationError("The requester no longer has write access.")
    key = replace(key, workspace_id=workspace_id)
    identity = IdentityContext(requester_id, workspace_id, key.id, key.key, role)
    return RequestContext(request_id, key.key, key.name, identity), key
