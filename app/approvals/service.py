"""Single-use human decisions for direct workspace Agent runs."""

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from app.agents.models import StopReason
from app.api.redaction import sanitize_public_answer, sanitize_public_text
from app.approvals.checkpoint import AgentCheckpoint
from app.approvals.code_policy import can_review_code
from app.approvals.repository import ApprovalOutcome, ApprovalRecord, ApprovalRepository
from app.audit.service import AuditActor, AuditService
from app.auth.deferred import resolve_requester
from app.auth.models import APIKey
from app.auth.service import APIKeyService
from app.auth.workspace_service import WorkspaceService
from app.core.context import RequestContext
from app.exceptions.base import (
    AuthorizationError,
    ConflictError,
)
from app.schemas.agent import AgentRunResponse
from app.services.agent_run_record_service import AgentRunRecordService

_SECRET_FIELD = re.compile(
    r"password|secret|token|authorization|api.?key|cookie|credential|private.?key", re.I
)
_MAX_CHECKPOINT_BYTES = 1_048_576
Resume = Callable[
    [AgentCheckpoint, RequestContext, APIKey], Awaitable[AgentRunResponse]
]


class ApprovalNotFound(Exception):
    pass


class ApprovalExpired(Exception):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Reviewer:
    workspace_id: str
    user_id: str
    can_review: bool
    can_decide: bool

    @classmethod
    def from_request(cls, key: APIKey, context: RequestContext) -> "Reviewer":
        identity = context.identity
        if not key.user_id or not key.workspace_id or not identity:
            raise AuthorizationError("A workspace user is required.")
        can_decide = key.can_switch_workspace and identity.role in {
            "owner",
            "admin",
            "member",
        }
        return cls(
            key.workspace_id,
            key.user_id,
            can_decide and identity.role in {"owner", "admin"},
            can_decide,
        )

    def may_reject(self, record: ApprovalRecord) -> bool:
        return self.can_review or (
            self.can_decide and record.requester_id == self.user_id
        )


def argument_preview(checkpoint: AgentCheckpoint) -> str | None:
    """Do not authorize a payload that cannot be presented in full."""
    call = checkpoint.call
    if call.name == "code_executor":
        code = call.arguments.get("code")
        if not isinstance(code, str) or not can_review_code(code):
            return None
    preview = json.dumps(
        dict(call.arguments), ensure_ascii=False, sort_keys=True, indent=2
    )
    if (
        len(preview) > 1200
        or sanitize_public_text(preview) != preview
        or _SECRET_FIELD.search(preview)
        or any(not c.isprintable() and c != "\n" for c in preview)
    ):
        return None
    return preview


def read_checkpoint(record: ApprovalRecord) -> AgentCheckpoint:
    try:
        checkpoint = AgentCheckpoint.model_validate(record.checkpoint)
    except ValueError:
        raise ConflictError("Invalid approval checkpoint.") from None
    if (
        checkpoint.id != record.id
        or checkpoint.state.run_id != record.run_id
        or checkpoint.state.steps[-1].index != record.step_index
        or checkpoint.call.name != record.tool_name
        or checkpoint.risk.value != record.risk_level
    ):
        raise ConflictError("Approval checkpoint mismatch.")
    return checkpoint


class ApprovalService:
    def __init__(
        self,
        repository: ApprovalRepository,
        audit: AuditService,
        runs: AgentRunRecordService | None,
        ttl_seconds: int,
    ) -> None:
        self._repository = repository
        self._audit = audit
        self._runs = runs
        self._ttl = timedelta(seconds=ttl_seconds)

    async def _record(
        self, item: ApprovalRecord, action: str, actor: APIKey | None
    ) -> None:
        await self._audit.record(
            action=f"agent.approval.{action}",
            resource_type="agent_approval",
            resource_id=item.id,
            actor=AuditActor(
                workspace_id=item.workspace_id,
                api_key_hash=actor.key if actor else None,
                user_id=actor.user_id if actor else None,
            ),
            after={
                "run_id": item.run_id,
                "step_index": item.step_index,
                "tool_name": item.tool_name,
                "risk_level": item.risk_level,
            },
        )

    async def enqueue(self, checkpoint: AgentCheckpoint, key: APIKey) -> None:
        if not key.workspace_id or not key.user_id or checkpoint.key_hash != key.key:
            raise AuthorizationError("A workspace requester is required.")
        now = _now()
        # Unsafe or excessively large calls can only be rejected or expire.
        snapshot: dict[str, object] = {}
        if argument_preview(checkpoint) is not None:
            encoded = checkpoint.model_dump_json()
            if len(encoded.encode()) <= _MAX_CHECKPOINT_BYTES:
                snapshot = json.loads(encoded)
        item = ApprovalRecord(
            id=checkpoint.id,
            workspace_id=key.workspace_id,
            run_id=checkpoint.state.run_id,
            step_index=checkpoint.state.steps[-1].index,
            requester_id=key.user_id,
            tool_name=checkpoint.call.name,
            risk_level=checkpoint.risk.value,
            created_at=now,
            expires_at=now + self._ttl,
            checkpoint=snapshot,
            reviewable=bool(snapshot),
        )
        await self._repository.create(item)
        await self._record(item, "requested", key)

    async def _close(self, item: ApprovalRecord, reason: StopReason) -> None:
        if self._runs is not None:
            await self._runs.close_waiting(
                item.workspace_id, item.run_id, item.id, reason, _now()
            )

    async def _expire(self, workspace: str, approval_id: str) -> bool:
        item = await self._repository.decide(
            workspace,
            approval_id,
            decision="expired",
            actor_id=None,
            now=_now(),
        )
        if item is None:
            return False
        await self._record(item, "expired", None)
        await self._close(item, StopReason.APPROVAL_EXPIRED)
        return True

    async def expire_due(self) -> None:
        now = _now()
        for workspace, approval_id in await self._repository.expired_candidates(now):
            await self._expire(workspace, approval_id)
        # All runs have a 120-second execution ceiling. After a worker loss
        # the tool may already have run; a stale claim must never be replayed.
        for item in await self._repository.abandoned(now - timedelta(minutes=5)):
            if await self._repository.finish(
                item.workspace_id, item.id, status="failed", result=None
            ):
                await self._record(item, "abandoned", None)
                await self._close(item, StopReason.APPROVAL_FAILED)

    async def list_records(
        self, reviewer: Reviewer, *, status: str | None, limit: int
    ) -> list[ApprovalRecord]:
        workspace = reviewer.workspace_id
        for approval_id in await self._repository.due(workspace, _now()):
            await self._expire(workspace, approval_id)
        return await self._repository.list_records(
            workspace,
            requester_id=None if reviewer.can_review else reviewer.user_id,
            status=status,
            limit=limit,
        )

    async def task_outcomes(
        self, workspace_id: str, requester_id: str, approval_ids: set[str]
    ) -> dict[str, ApprovalOutcome]:
        rows = await self._repository.task_outcomes(
            workspace_id, requester_id, approval_ids
        )
        now = _now()
        due = {
            key
            for key, item in rows.items()
            if item.status == "pending" and item.expires_at <= now
        }
        if due:
            for key in due:
                await self._expire(workspace_id, key)
            rows.update(
                await self._repository.task_outcomes(workspace_id, requester_id, due)
            )
        return rows

    async def get(self, reviewer: Reviewer, approval_id: str) -> ApprovalRecord:
        item = await self._repository.get(reviewer.workspace_id, approval_id)
        if item is None or (
            not reviewer.can_review and item.requester_id != reviewer.user_id
        ):
            raise ApprovalNotFound
        if item.status == "pending" and item.expires_at <= _now():
            await self._expire(item.workspace_id, item.id)
            fresh = await self._repository.get(item.workspace_id, item.id)
            if fresh is None:
                raise ApprovalNotFound
            item = fresh
        return item

    async def _decide(
        self,
        reviewer: Reviewer,
        approval_id: str,
        feedback: str | None,
        *,
        approve: bool,
    ) -> ApprovalRecord:
        item = await self.get(reviewer, approval_id)
        if not (reviewer.can_review if approve else reviewer.may_reject(item)):
            raise AuthorizationError("Insufficient approval permissions.")
        if item.status == "expired":
            raise ApprovalExpired
        if item.status != "pending":
            raise ConflictError("Approval already handled.")
        if approve and (
            not item.reviewable
            or not item.checkpoint
            or argument_preview(read_checkpoint(item)) is None
        ):
            raise AuthorizationError("This invocation cannot be safely reviewed.")
        claimed = await self._repository.decide(
            item.workspace_id,
            item.id,
            decision="executing" if approve else "rejected",
            actor_id=reviewer.user_id,
            now=_now(),
            feedback=sanitize_public_text(feedback.strip())[:500] if feedback else None,
        )
        if claimed is None:
            if (await self.get(reviewer, approval_id)).status == "expired":
                raise ApprovalExpired
            raise ConflictError("Approval already handled.")
        return claimed

    async def reject(
        self, reviewer: Reviewer, approval_id: str, actor: APIKey, feedback: str | None
    ) -> ApprovalRecord:
        claimed = await self._decide(reviewer, approval_id, feedback, approve=False)
        await self._close(claimed, StopReason.APPROVAL_REJECTED)
        await self._record(claimed, "rejected", actor)
        return replace(claimed, checkpoint={})

    async def approve(
        self,
        reviewer: Reviewer,
        approval_id: str,
        actor: APIKey,
        feedback: str | None,
        *,
        keys: APIKeyService,
        workspaces: WorkspaceService,
        request_id: str,
        resume: Resume,
    ) -> ApprovalRecord:
        # No database lock or reservation is held while waiting for a person.
        # Only the winning transaction receives the private continuation.
        item = await self._decide(reviewer, approval_id, feedback, approve=True)
        try:
            await self._record(item, "claimed", actor)
            checkpoint = read_checkpoint(item)
            if argument_preview(checkpoint) is None:
                raise AuthorizationError(
                    "The approved invocation is no longer reviewable."
                )
            context, key = await resolve_requester(
                key_hash=checkpoint.key_hash,
                requester_id=item.requester_id,
                workspace_id=item.workspace_id,
                request_id=request_id,
                keys=keys,
                workspaces=workspaces,
            )
            response = await resume(checkpoint, context, key)
            tool_calls = (
                response.steps[item.step_index - 1].tool_calls
                if len(response.steps) >= item.step_index
                else None
            )
            succeeded = bool(tool_calls and tool_calls[0].succeeded)
            answer, truncated = (
                sanitize_public_answer(response.answer)
                if response.answer
                else (None, False)
            )
            result: dict[str, object] = {
                "run_id": response.run_id,
                "status": response.status.value,
                "stop_reason": response.stop_reason.value,
                "answer": answer,
                "answer_truncated": truncated,
                "replay_available": response.replay_available,
                "completed_at": response.completed_at.isoformat()
                if response.completed_at
                else None,
                "approval_id": response.approval_id,
                "total_tokens": response.usage.total_tokens,
                # Internal counters let a paused task catch up after a restart.
                # The public approval projection remains unchanged.
                "step_count": max(response.last_step_index, len(response.steps)),
                "correction_count": sum(
                    event.correction is not None for event in response.events
                ),
            }
        except BaseException:
            await self._finish(item, actor, False, None)
            await self._close(item, StopReason.APPROVAL_FAILED)
            raise
        await self._finish(item, actor, succeeded, result)
        return await self.get(reviewer, item.id)

    async def _finish(
        self,
        item: ApprovalRecord,
        actor: APIKey,
        success: bool,
        result: dict[str, object] | None,
    ) -> None:
        if not await self._repository.finish(
            item.workspace_id,
            item.id,
            status="approved" if success else "failed",
            result=result,
        ):
            raise ConflictError("Approval state changed.")
        await self._record(item, "approved" if success else "failed", actor)
