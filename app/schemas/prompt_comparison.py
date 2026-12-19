"""Input constraints and safe persisted projections for paired prompt evaluations."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.models import RunStatus

ToolName = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
]
Version = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=2000)
    expected_tool_calls: list[ToolName] | None = Field(default=None, max_length=16)
    expected_answer_contains: str | None = Field(
        default=None, min_length=1, max_length=256
    )

    @field_validator("message", "expected_answer_contains")
    @classmethod
    def non_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Expected non-blank text.")
        return value

    @field_validator("expected_tool_calls")
    @classmethod
    def unique_tools(cls, names: list[str] | None) -> list[str] | None:
        if names is not None and len(set(names)) != len(names):
            raise ValueError("Expected tool names must be unique.")
        return names


class PromptComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: UUID
    prompt_name: str = Field(min_length=1, max_length=128, pattern=r"\S")
    baseline_version: Version
    candidate_version: Version
    cases: list[EvaluationCase] | None = Field(
        default=None, min_length=1, max_length=10
    )

    @model_validator(mode="after")
    def distinct_versions(self) -> Self:
        if self.baseline_version == self.candidate_version:
            raise ValueError("Select two different versions.")
        return self


class EvaluationOutcome(BaseModel):
    status: RunStatus | Literal["error"]
    passed: bool
    tool_calls: list[str]
    tools_matched: bool | None
    answer_matched: bool | None
    steps: int | None
    latency_ms: float
    total_tokens: int | None
    reason: str | None


class PairedOutcome(BaseModel):
    index: int
    expected_tool_calls: list[str] | None
    check_answer: bool
    change: Literal["regression", "improvement", "unchanged"]
    baseline: EvaluationOutcome
    candidate: EvaluationOutcome


class EvaluationMetrics(BaseModel):
    pass_rate: float
    task_completion_rate: float
    tool_call_accuracy: float | None
    average_steps: float | None
    average_latency_ms: float | None
    average_tokens: float | None
    total_tokens: int | None


class ComparisonSummary(BaseModel):
    id: int
    created_at: datetime
    agent_id: str
    agent_name: str
    model: str
    temperature: float
    max_steps: int
    tool_names: list[str]
    prompt_name: str
    baseline_version: int
    candidate_version: int
    task_set: Literal["default", "custom"]
    dataset_id: str
    task_count: int
    regression_count: int
    improvement_count: int
    baseline: EvaluationMetrics
    candidate: EvaluationMetrics
    delta: EvaluationMetrics


class ComparisonDetail(ComparisonSummary):
    cases: list[PairedOutcome]
