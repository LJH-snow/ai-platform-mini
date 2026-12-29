"""Explicit, bounded input and output schemas for background work."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.agents.models import MAX_CORRECTIONS
from app.schemas.agent import (
    DEFAULT_AGENT_MAX_STEPS,
    DEFAULT_AGENT_TIMEOUT_SECONDS,
    DEFAULT_AGENT_TOKEN_BUDGET,
    MAX_AGENT_MAX_STEPS,
    MAX_AGENT_TIMEOUT_SECONDS,
    MAX_AGENT_TOKEN_BUDGET,
)
from app.schemas.prompt_comparison import PromptComparisonRequest
from app.tasks.models import TaskError, TaskKind, TaskProgress, TaskResult, TaskStatus


class AgentTaskInput(BaseModel):
    """Standalone runs cannot mutate an existing conversation or inject history."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    message: str = Field(min_length=1, max_length=8000, pattern=r"\S")
    agent_id: UUID | None = None
    preset: Literal["rag"] | None = None
    max_corrections: int = Field(default=0, strict=True, ge=0, le=MAX_CORRECTIONS)
    max_steps: int = Field(
        default=DEFAULT_AGENT_MAX_STEPS, strict=True, ge=1, le=MAX_AGENT_MAX_STEPS
    )
    timeout_seconds: float = Field(
        default=DEFAULT_AGENT_TIMEOUT_SECONDS,
        strict=True,
        gt=0,
        le=MAX_AGENT_TIMEOUT_SECONDS,
    )
    token_budget: int = Field(
        default=DEFAULT_AGENT_TOKEN_BUDGET, strict=True, gt=0, le=MAX_AGENT_TOKEN_BUDGET
    )


class AgentTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["agent_run"]
    input: AgentTaskInput


class ComparisonTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["prompt_comparison"]
    input: PromptComparisonRequest


TaskRequest = Annotated[AgentTask | ComparisonTask, Field(discriminator="kind")]
task_request_adapter: TypeAdapter[TaskRequest] = TypeAdapter(TaskRequest)


class TaskSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: TaskKind
    status: TaskStatus
    progress: TaskProgress
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_code: TaskError | None


class TaskDetail(TaskSummary):
    result: TaskResult | None
