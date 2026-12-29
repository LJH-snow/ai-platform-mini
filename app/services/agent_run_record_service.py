from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.models import (
    MAX_CORRECTIONS,
    AgentEventKind,
    CorrectionReason,
    RunStatus,
    StopReason,
)
from app.api.redaction import sanitize_public_answer
from app.auth.models import APIKey
from app.core.context import RequestContext
from app.db.models import AgentRunRecordTable
from app.schemas.admin import AgentRunRecordResponse, AgentRunRecordSummary
from app.schemas.agent import (
    MAX_AGENT_MAX_STEPS,
    AgentEventSummary,
    AgentRunRequest,
    AgentRunResponse,
    AgentUsage,
)


def _protect_answer(payload: dict[str, object]) -> None:
    answer = payload.get("answer")
    clipped = payload.pop("answer_truncated", False) is True
    if isinstance(answer, str):
        payload["answer"], truncated = sanitize_public_answer(answer)
        if clipped or truncated:
            payload["answer_truncated"] = True
    elif answer is not None:
        payload.pop("answer", None)


class AgentRunRecordService:
    """Persist safe Agent Run projections for the administrator console."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def save(
        self,
        response: AgentRunResponse,
        request: AgentRunRequest,
        context: RequestContext,
        api_key: APIKey,
        model: str | None = None,
        *,
        agent_id: str | None = None,
        prompt_ref: str | None = None,
        prompt_version: int | None = None,
    ) -> None:
        payload: dict[str, object] = response.model_dump(mode="json")
        _protect_answer(payload)
        # Audit trail for the Agent definition that produced this run
        # (roadmap B5: record prompt name/version in the audit payload).
        payload["agent_id"] = agent_id
        payload["prompt_ref"] = prompt_ref
        payload["prompt_version"] = prompt_version
        identity = context.identity
        workspace_id = identity.workspace_id if identity else None
        row = AgentRunRecordTable(
            run_id=response.run_id,
            request_id=context.request_id,
            api_key_hash=api_key.key,
            api_key_name=api_key.name,
            workspace_id=workspace_id,
            model=model or request.model or "default",
            status=response.status,
            stop_reason=response.stop_reason,
            started_at=response.started_at,
            completed_at=response.completed_at,
            duration_ms=response.duration_ms,
            total_tokens=response.usage.total_tokens,
            payload=payload,
        )
        async with self._session_factory() as session:
            await session.merge(row)
            await session.commit()

    async def close_waiting(
        self,
        workspace_id: str,
        run_id: str,
        approval_id: str,
        reason: StopReason,
        at: datetime,
    ) -> None:
        """Close only the current paused segment; waiting time is not runtime."""
        if reason in (StopReason.APPROVAL_EXPIRED, StopReason.APPROVAL_REJECTED):
            status = RunStatus.STOPPED
        elif reason == StopReason.APPROVAL_FAILED:
            status = RunStatus.FAILED
        else:
            raise ValueError("Expected a terminal approval reason.")
        if at.utcoffset() is None:
            raise ValueError("Approval timestamps must include a timezone.")
        at = at.astimezone(UTC)
        table = AgentRunRecordTable
        statement = (
            select(table)
            .where(
                table.workspace_id == workspace_id,
                table.run_id == run_id,
                table.status == RunStatus.WAITING_APPROVAL,
                table.payload["approval_id"].as_string() == approval_id,
            )
            .with_for_update()
        )
        async with self._session_factory.begin() as session:
            row = await session.scalar(statement)
            if row is None:
                return
            terminal = AgentEventSummary(
                kind=AgentEventKind.RUN_STOPPED.value,
                occurred_at=at,
                status=status,
                stop_reason=reason,
            ).model_dump(mode="json")
            history = row.payload.get("events")
            events = list(history) if isinstance(history, list) else []
            if (
                events
                and isinstance(events[-1], dict)
                and events[-1].get("kind") == AgentEventKind.RUN_STOPPED
            ):
                events.pop()
            events.append(terminal)
            row.status = status.value
            row.stop_reason = reason.value
            row.completed_at = at
            payload = dict(row.payload)
            payload.pop("approval_id", None)
            if reason == StopReason.APPROVAL_FAILED:
                # Continuation may have incurred additional charges before it
                # failed. Preserve ledger entries, but don't show a partial sum.
                row.total_tokens = None
                payload["usage"] = AgentUsage(estimated=True).model_dump(mode="json")
            payload.update(
                status=status.value,
                stop_reason=reason.value,
                completed_at=terminal["occurred_at"],
                events=events,
            )
            row.payload = payload

    async def list_runs(
        self,
        limit: int = 50,
        status: str | None = None,
        *,
        owner_scope: str | None = None,
        agent_id: str | None = None,
    ) -> list[AgentRunRecordTable]:
        """List runs, optionally scoped to one tenant owner.

        ``owner_scope`` matches workspace-bound rows by workspace_id and
        legacy rows (workspace_id IS NULL) by api_key_hash, so both key
        generations see exactly their own runs.
        """
        async with self._session_factory() as session:
            stmt = select(AgentRunRecordTable).order_by(
                desc(AgentRunRecordTable.started_at),
                desc(AgentRunRecordTable.created_at),
            )
            if status is not None:
                stmt = stmt.where(AgentRunRecordTable.status == status)
            if owner_scope is not None:
                stmt = stmt.where(
                    or_(
                        AgentRunRecordTable.workspace_id == owner_scope,
                        and_(
                            AgentRunRecordTable.workspace_id.is_(None),
                            AgentRunRecordTable.api_key_hash == owner_scope,
                        ),
                    )
                )
            if agent_id is not None:
                stmt = stmt.where(
                    AgentRunRecordTable.payload["agent_id"].as_string() == agent_id
                )
            result = await session.scalars(stmt.limit(limit))
            return list(result)

    async def get_run(
        self, run_id: str, *, owner_scope: str | None = None
    ) -> AgentRunRecordTable | None:
        """Fetch one run; with ``owner_scope`` cross-tenant reads return None."""
        async with self._session_factory() as session:
            row = await session.get(AgentRunRecordTable, run_id)
            if row is None or owner_scope is None:
                return row
            if row.workspace_id == owner_scope:
                return row
            if row.workspace_id is None and row.api_key_hash == owner_scope:
                return row
            return None


def public_run_payload(row: AgentRunRecordTable) -> Mapping[str, Any]:
    """Build a JSON-safe admin projection without the raw API key hash."""

    response = dict(row.payload)
    _protect_answer(response)
    return {
        "run_id": row.run_id,
        "request_id": row.request_id,
        "api_key_prefix": row.api_key_hash[:8],
        "api_key_name": row.api_key_name,
        "model": row.model,
        "status": row.status,
        "stop_reason": row.stop_reason,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "duration_ms": row.duration_ms,
        "total_tokens": row.total_tokens,
        "response": response,
    }


def public_run_summary(payload: Mapping[str, Any]) -> AgentRunRecordSummary:
    """Build the tenant-safe run summary projection (shared by admin + user APIs)."""

    response = payload.get("response")
    if not isinstance(response, dict):
        response = {}
    tool_count = sum(
        len(step.get("tool_calls", []) or [])
        for step in response.get("steps", [])
        if isinstance(step, dict)
    )
    rag_reference_count = 0
    for step in response.get("steps", []):
        if not isinstance(step, dict):
            continue
        for tool in step.get("tool_calls", []) or []:
            if not isinstance(tool, dict):
                continue
            rag = tool.get("rag")
            if isinstance(rag, dict):
                references = rag.get("references", [])
                if isinstance(references, list):
                    rag_reference_count += len(references)
    return AgentRunRecordSummary(
        run_id=str(payload["run_id"]),
        request_id=str(payload["request_id"]),
        api_key_prefix=str(payload["api_key_prefix"]),
        api_key_name=str(payload["api_key_name"]),
        model=str(payload["model"]),
        status=str(payload["status"]),
        stop_reason=str(payload["stop_reason"]),
        started_at=payload.get("started_at"),
        completed_at=payload.get("completed_at"),
        duration_ms=payload.get("duration_ms"),
        total_tokens=payload.get("total_tokens"),
        tool_count=tool_count,
        rag_reference_count=rag_reference_count,
    )


# Public projection allowlists — mirrors app/schemas/agent.py's
# AgentStepSummary / AgentToolCallSummary.  Anything outside these keys
# (raw tool arguments, results, provider payloads) is dropped at the
# user-facing boundary even if it ever leaks into stored payloads.
# Top-level response allowlist — mirrors AgentRunResponse.  Any other
# key (raw prompts, requests, provider payloads) is dropped at the
# user-facing boundary.
_RESPONSE_ALLOWED_KEYS = frozenset(
    {
        "run_id",
        "thread_id",
        "status",
        "answer",
        "answer_truncated",
        "stop_reason",
        "started_at",
        "completed_at",
        "duration_ms",
        "steps",
        "events",
        "usage",
    }
)
_STEP_ALLOWED_KEYS = frozenset(
    {
        "index",
        "decision_kind",
        "tool_names",
        "tool_count",
        "summary",
        "started_at",
        "completed_at",
        "duration_ms",
        "tool_succeeded",
        "tool_calls",
    }
)
_TOOL_ALLOWED_KEYS = frozenset(
    {
        "call_id",
        "name",
        "succeeded",
        "truncated",
        "cached",
        "started_at",
        "completed_at",
        "duration_ms",
        "argument_count",
        "input_summary",
        "output_summary",
        "result_chars",
        "error_code",
        "error_message",
        "rag",
    }
)


def project_run_response(
    payload: Mapping[str, object],
) -> AgentRunRecordResponse:
    """Project a stored run payload onto the public step/tool allowlists.

    The user-facing replay endpoint must never expose raw tool arguments,
    results, or provider responses even if they exist in the stored
    payload; this boundary enforces the same safe projection the schema
    guarantees at construction time.
    """
    response = payload.get("response")
    projected_response: dict[str, object] = {}
    if isinstance(response, dict):
        projected_response = {
            key: value
            for key, value in response.items()
            if key in _RESPONSE_ALLOWED_KEYS
        }
        _protect_answer(projected_response)
        approval_id = response.get("approval_id")
        if (
            response.get("status") == RunStatus.WAITING_APPROVAL
            and isinstance(approval_id, str)
            and re.fullmatch(r"[0-9a-f]{32}", approval_id)
        ):
            projected_response["approval_id"] = approval_id
        events = response.get("events")
        if isinstance(events, list):
            projected_response["events"] = [
                _project_event(event) for event in events if isinstance(event, dict)
            ]
        steps = response.get("steps")
        if isinstance(steps, list):
            projected_response["steps"] = [
                _project_step(step) for step in steps if isinstance(step, dict)
            ]
    return AgentRunRecordResponse(
        run_id=str(payload["run_id"]),
        request_id=str(payload["request_id"]),
        api_key_prefix=str(payload["api_key_prefix"]),
        api_key_name=str(payload["api_key_name"]),
        model=str(payload["model"]),
        status=str(payload["status"]),
        stop_reason=str(payload["stop_reason"]),
        started_at=_optional_datetime(payload.get("started_at")),
        completed_at=_optional_datetime(payload.get("completed_at")),
        duration_ms=_optional_float(payload.get("duration_ms")),
        total_tokens=_optional_int(payload.get("total_tokens")),
        response=projected_response,
    )


def _project_event(event: dict[str, object]) -> dict[str, object]:
    safe = {
        key: value
        for key, value in event.items()
        if key in AgentEventSummary.model_fields and key != "correction"
    }
    correction = event.get("correction")
    if event.get("kind") == AgentEventKind.CORRECTION_STARTED and isinstance(
        correction, dict
    ):
        attempt, limit = correction.get("attempt"), correction.get("limit")
        step_index = event.get("step_index")
        reason = correction.get("reason")
        if (
            type(attempt) is int
            and type(limit) is int
            and type(step_index) is int
            and attempt < step_index <= MAX_AGENT_MAX_STEPS
            and 1 <= attempt <= limit <= MAX_CORRECTIONS
            and isinstance(reason, str)
            and reason in CorrectionReason
        ):
            safe["correction"] = {"attempt": attempt, "limit": limit, "reason": reason}
    return safe


def _project_step(step: dict[str, object]) -> dict[str, object]:
    projected = {key: value for key, value in step.items() if key in _STEP_ALLOWED_KEYS}
    calls = step.get("tool_calls")
    if isinstance(calls, list):
        projected["tool_calls"] = [
            {key: value for key, value in call.items() if key in _TOOL_ALLOWED_KEYS}
            for call in calls
            if isinstance(call, dict)
        ]
    return projected


def _optional_datetime(value: object) -> datetime | None:
    return value if isinstance(value, datetime) else None


def _optional_float(value: object) -> float | None:
    return (
        value
        if isinstance(value, int | float) and not isinstance(value, bool)
        else None
    )


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
