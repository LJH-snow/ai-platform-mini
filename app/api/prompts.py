"""Prompts API — list / create version / activate / list versions."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth.dependencies import require_api_key
from app.auth.models import APIKey
from app.core.container import provide_prompt_registry
from app.exceptions.base import AuthorizationError
from app.prompts.models import PromptVersionSummary
from app.prompts.service import PromptRegistryService

router = APIRouter(prefix="/api/v1/prompts", tags=["prompts"])


class CreateVersionRequest(BaseModel):
    content: str = Field(..., min_length=1)
    variables: list[dict[str, object]] | None = None


class ActivateRequest(BaseModel):
    version: int = Field(..., ge=1)


class PromptSummaryResponse(BaseModel):
    name: str
    active_version: int | None = None
    versions: list[PromptVersionSummary]


class PromptVersionResponse(BaseModel):
    name: str
    version: int
    content: str
    variables: list[dict[str, object]] | None = None
    is_active: bool


@router.get("", response_model=list[PromptSummaryResponse])
async def list_prompts(
    request: Request,
    _api_key: Annotated[APIKey, Depends(require_api_key)],
    registry: Annotated[PromptRegistryService, Depends(provide_prompt_registry)],
) -> list[PromptSummaryResponse]:
    identity = request.state.context.identity
    ws_id = identity.workspace_id if identity else None
    active = await registry.list_active_templates(workspace_id=ws_id)
    result: list[PromptSummaryResponse] = []
    seen: set[str] = set()
    for r in active:
        seen.add(r.name)
        versions = await registry.list_versions(r.name, workspace_id=ws_id)
        result.append(
            PromptSummaryResponse(
                name=r.name,
                active_version=r.version,
                versions=versions,
            )
        )
    # Also include templates that exist but have no active version for the
    # current workspace (workspace records plus the global fallback scope).
    names = await registry.list_names(workspace_id=ws_id)
    for name in names:
        if name in seen:
            continue
        versions = await registry.list_versions(name, workspace_id=ws_id)
        if not versions:
            continue
        result.append(
            PromptSummaryResponse(
                name=name,
                active_version=None,
                versions=versions,
            )
        )
    return result


@router.get("/{name}/versions", response_model=list[PromptVersionResponse])
async def list_versions(
    name: str,
    request: Request,
    _api_key: Annotated[APIKey, Depends(require_api_key)],
    registry: Annotated[PromptRegistryService, Depends(provide_prompt_registry)],
) -> list[PromptVersionResponse]:
    identity = request.state.context.identity
    ws_id = identity.workspace_id if identity else None
    versions = await registry.list_versions(name, workspace_id=ws_id)
    return [
        PromptVersionResponse(
            name=v.name,
            version=v.version,
            content="",  # omit content in list view per security
            is_active=v.is_active,
        )
        for v in versions
    ]


def _write_workspace(api_key: APIKey) -> str | None:
    """A user key with a missing binding cannot edit global templates."""
    if api_key.user_id is not None and api_key.workspace_id is None:
        raise AuthorizationError("A workspace is required to edit prompts.")
    return api_key.workspace_id


@router.post("/{name}/versions", response_model=PromptVersionResponse, status_code=201)
async def create_version(
    name: str,
    body: CreateVersionRequest,
    api_key: Annotated[APIKey, Depends(require_api_key)],
    registry: Annotated[PromptRegistryService, Depends(provide_prompt_registry)],
) -> PromptVersionResponse:
    ws_id = _write_workspace(api_key)
    record = await registry.create_version(
        name=name,
        content=body.content,
        variables=body.variables,
        workspace_id=ws_id,
        created_by=api_key.user_id,
    )
    return PromptVersionResponse(
        name=record.name,
        version=record.version,
        content=record.content,
        variables=record.variables,
        is_active=record.is_active,
    )


@router.post("/{name}/activate", response_model=PromptVersionResponse)
async def activate_version(
    name: str,
    body: ActivateRequest,
    api_key: Annotated[APIKey, Depends(require_api_key)],
    registry: Annotated[PromptRegistryService, Depends(provide_prompt_registry)],
) -> PromptVersionResponse:
    ws_id = _write_workspace(api_key)
    ok = await registry.activate(name, body.version, workspace_id=ws_id)
    if not ok:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=404,
            detail=f"Version {body.version} of '{name}' not found.",
        )
    active = await registry.list_versions(name, workspace_id=ws_id)
    active_version = next(
        (v for v in active if v.is_active), active[0] if active else None
    )
    if active_version is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=500, detail="Activation failed.")
    return PromptVersionResponse(
        name=active_version.name,
        version=active_version.version,
        content="",
        is_active=True,
    )
