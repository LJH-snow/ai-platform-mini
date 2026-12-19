"""Private continuation state. Never use these models as HTTP responses."""

import hashlib
import json
import uuid
from dataclasses import replace
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

from app.agents.models import AgentEvent, AgentState, ToolCall
from app.exceptions.base import ConflictError
from app.schemas.agent import AgentRunRequest
from app.tools import (
    RiskLevel,
    ToolContext,
    ToolExecutionResult,
    ToolExecutionStatus,
    ToolExecutor,
    ToolRegistry,
)


class AgentCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    request: AgentRunRequest = Field(repr=False)
    state: AgentState = Field(repr=False)
    events: tuple[AgentEvent, ...] = Field(repr=False)
    key_hash: str = Field(repr=False)
    signature: str = Field(repr=False)
    memory_ids: tuple[str, ...] = Field(repr=False)
    risk: RiskLevel
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    active_ms: float = Field(ge=0, allow_inf_nan=False)

    @field_serializer("request")
    def _request_fields(self, value: AgentRunRequest) -> dict[str, object]:
        # Omitted overrides must still resolve from the live agent on resume.
        return value.model_dump(mode="json", exclude_unset=True)

    @model_validator(mode="after")
    def validate_pending(self) -> Self:
        if (
            not self.state.steps
            or self.state.steps[-1].tool_results
            or len(self.state.steps[-1].decision.tool_calls) != 1
            or self.state.user_input != self.request.message
            or self.state.token_usage != self.prompt_tokens + self.completion_tokens
            or self.state.token_usage >= self.request.token_budget
            or self.risk == RiskLevel.LOW
        ):
            raise ValueError("Invalid pending invocation.")
        return self

    @property
    def call(self) -> ToolCall:
        return self.state.steps[-1].decision.tool_calls[0]


def policy_signature(
    registry: ToolRegistry,
    system_prompt: str,
    model: str,
    max_steps: int,
) -> str:
    """Fail closed on changes to the prompt, schemas, or permission requirements."""
    data = [
        system_prompt,
        model,
        max_steps,
        [
            (tool.name, tool.risk_level, tool.required_permissions)
            for tool in registry.list_descriptors()
        ],
    ]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def trace_snapshot(events: tuple[AgentEvent, ...]) -> tuple[AgentEvent, ...]:
    """Keep timing, not duplicate payloads, across a pause."""
    return tuple(
        replace(
            event,
            message=None,
            decision=None,
            tool_result=None,
            tool_call=replace(event.tool_call, arguments={})
            if event.tool_call
            else None,
        )
        for event in events
    )


class ApprovedToolExecutor(ToolExecutor):
    """A single execution grant bound to the server-side decision and step."""

    def __init__(
        self,
        registry: ToolRegistry,
        permissions: frozenset[str],
        checkpoint: AgentCheckpoint,
    ) -> None:
        super().__init__(registry, granted_permissions=permissions)
        self._checkpoint = checkpoint
        self._consumed = False
        descriptor = registry.get_descriptor(checkpoint.call.name)
        if (
            descriptor is None
            or descriptor.risk_level != checkpoint.risk
            or not self.requires_approval(
                checkpoint.call.name, checkpoint.call.arguments
            )
        ):
            raise ConflictError("Tool access changed while waiting for approval.")
        self._approved = ToolExecutor(
            registry,
            max_risk_level=checkpoint.risk,
            granted_permissions=permissions,
        )

    async def execute(
        self,
        tool_name: str,
        arguments: object,
        context: ToolContext,
        *,
        timeout_seconds: float | None = None,
    ) -> ToolExecutionResult:
        if self._consumed:
            return await super().execute(
                tool_name,
                arguments,
                context,
                timeout_seconds=timeout_seconds,
            )
        checkpoint = self._checkpoint
        if (
            context.run_id != checkpoint.state.run_id
            or context.step_index != checkpoint.state.steps[-1].index
            or tool_name != checkpoint.call.name
            or arguments != checkpoint.call.arguments
        ):
            raise ConflictError("Approved invocation does not match the checkpoint.")
        self._consumed = True
        result = await self._approved.execute(
            tool_name,
            checkpoint.call.arguments,
            context,
            timeout_seconds=timeout_seconds,
        )
        if tool_name == "code_executor" and result.output.startswith(
            "Code executor error:"
        ):
            return ToolExecutionResult(
                tool_name,
                ToolExecutionStatus.FAILED,
                "Approved calculation failed.",
                error_code="tool_execution_failed",
            )
        return result
