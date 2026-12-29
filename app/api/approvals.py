"""Authenticated approval inbox. Private checkpoints never cross this boundary."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.agent import publish_agent_segment
from app.approvals.checkpoint import AgentCheckpoint
from app.approvals.repository import ApprovalRecord
from app.approvals.service import (
    ApprovalExpired,
    ApprovalNotFound,
    ApprovalService,
    Reviewer,
    argument_preview,
    read_checkpoint,
)
from app.auth.deferred import resolve_requester
from app.auth.dependencies import provide_api_key_service
from app.auth.models import APIKey
from app.auth.providers import provide_workspace_service
from app.auth.service import APIKeyService
from app.auth.workspace_service import WorkspaceService
from app.conversations.service import ConversationService
from app.core.container import (
    provide_agent_run_record_service,
    provide_approval_service,
    provide_conversation_service,
)
from app.core.context import RequestContext
from app.exceptions.base import ConflictError, ValidationError
from app.ratelimit.dependencies import require_rate_limit
from app.schemas.agent import AgentRunResponse, ResumeResult
from app.services.agent_run_record_service import AgentRunRecordService
from app.services.agent_service import AgentService, get_agent_service

router = APIRouter(prefix="/api/v1/agent/approvals", tags=["agent"])
ApprovalId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
ApprovalStatus = Literal[
    "pending", "executing", "approved", "rejected", "expired", "failed"
]
Key = Annotated[APIKey, Depends(require_rate_limit)]
Inbox = Annotated[ApprovalService, Depends(provide_approval_service)]


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feedback: str | None = Field(default=None, max_length=500)


class ApprovalSummary(BaseModel):
    id: str
    run_id: str
    step_index: int
    tool_name: str
    risk_level: Literal["medium", "high"]
    status: ApprovalStatus
    requester_id: str
    created_at: datetime
    expires_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    can_approve: bool
    can_reject: bool


class ApprovalDetail(ApprovalSummary):
    argument_preview: str | None
    feedback: str | None
    result: ResumeResult | None


def _summary(item: ApprovalRecord, reviewer: Reviewer) -> ApprovalSummary:
    pending = item.status == "pending"
    return ApprovalSummary.model_validate(
        {
            "id": item.id,
            "run_id": item.run_id,
            "step_index": item.step_index,
            "tool_name": item.tool_name,
            "risk_level": item.risk_level,
            "status": item.status,
            "requester_id": item.requester_id,
            "created_at": item.created_at,
            "expires_at": item.expires_at,
            "decided_by": item.decided_by,
            "decided_at": item.decided_at,
            "can_approve": pending and reviewer.can_review and item.reviewable,
            "can_reject": pending and reviewer.may_reject(item),
        }
    )


def _detail(item: ApprovalRecord, reviewer: Reviewer) -> ApprovalDetail:
    summary = _summary(item, reviewer)
    preview = None
    if summary.can_approve and item.checkpoint:
        preview = argument_preview(read_checkpoint(item))
    summary.can_approve = preview is not None
    return ApprovalDetail(
        **summary.model_dump(),
        argument_preview=preview,
        feedback=item.feedback,
        result=ResumeResult.model_validate(item.result) if item.result else None,
    )


def _reviewer(request: Request, response: Response, key: Key) -> Reviewer:
    response.headers["Cache-Control"] = "no-store"
    return Reviewer.from_request(key, request.state.context)


Actor = Annotated[Reviewer, Depends(_reviewer)]


@router.get("")
async def list_approvals(
    actor: Actor,
    inbox: Inbox,
    status: ApprovalStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ApprovalSummary]:
    rows = await inbox.list_records(actor, status=status, limit=limit)
    return [_summary(item, actor) for item in rows]


@router.get("/{approval_id}")
async def approval_detail(
    approval_id: ApprovalId, actor: Actor, inbox: Inbox
) -> ApprovalDetail:
    try:
        return _detail(await inbox.get(actor, approval_id), actor)
    except ApprovalNotFound as exc:
        raise HTTPException(404, "Approval not found.") from exc


@router.post("/{approval_id}/reject")
async def reject_approval(
    approval_id: ApprovalId,
    actor: Actor,
    key: Key,
    inbox: Inbox,
    body: DecisionBody | None = None,
) -> ApprovalDetail:
    try:
        item = await inbox.reject(
            actor, approval_id, key, body.feedback if body else None
        )
    except ApprovalNotFound as exc:
        raise HTTPException(404, "Approval not found.") from exc
    except ApprovalExpired as exc:
        raise HTTPException(410, "Approval expired.") from exc
    return _detail(item, actor)


@router.post("/{approval_id}/approve")
async def approve_invocation(
    approval_id: ApprovalId,
    request: Request,
    actor: Actor,
    key: Key,
    inbox: Inbox,
    keys: Annotated[APIKeyService, Depends(provide_api_key_service)],
    workspaces: Annotated[WorkspaceService, Depends(provide_workspace_service)],
    agents: Annotated[AgentService, Depends(get_agent_service)],
    records: Annotated[
        AgentRunRecordService | None, Depends(provide_agent_run_record_service)
    ],
    conversations: Annotated[
        ConversationService | None, Depends(provide_conversation_service)
    ],
    body: DecisionBody | None = None,
) -> ApprovalDetail:
    async def resume(
        checkpoint: AgentCheckpoint, context: RequestContext, requester: APIKey
    ) -> AgentRunResponse:
        try:
            outcome = await agents.run_interactive(
                checkpoint.request,
                context=context,
                api_key=requester,
                resume=checkpoint,
            )
        except (ValueError, ValidationError) as exc:
            raise ConflictError("Agent state no longer permits execution.") from exc
        # Approval can be followed by additional model calls. Revalidate the
        # original requester before publishing an answer or a subsequent pause.
        if not requester.workspace_id or not requester.user_id:
            raise ConflictError("Approval requester is no longer available.")
        context, requester = await resolve_requester(
            key_hash=checkpoint.key_hash,
            requester_id=requester.user_id,
            workspace_id=requester.workspace_id,
            request_id=context.request_id,
            keys=keys,
            workspaces=workspaces,
        )
        return await publish_agent_segment(
            outcome,
            checkpoint.request,
            context,
            requester,
            inbox,
            records,
            conversations,
        )

    try:
        item = await inbox.approve(
            actor,
            approval_id,
            key,
            body.feedback if body else None,
            keys=keys,
            workspaces=workspaces,
            request_id=request.state.context.request_id,
            resume=resume,
        )
    except ApprovalNotFound as exc:
        raise HTTPException(404, "Approval not found.") from exc
    except ApprovalExpired as exc:
        raise HTTPException(410, "Approval expired.") from exc
    return _detail(item, actor)
