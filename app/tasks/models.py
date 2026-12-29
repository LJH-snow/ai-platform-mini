"""Task lifecycle and the small public data allowed to survive execution."""

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.models import MAX_CORRECTIONS, StopReason
from app.auth.models import APIKey
from app.exceptions.base import AuthorizationError


class TaskKind(StrEnum):
    AGENT_RUN = "agent_run"
    PROMPT_COMPARISON = "prompt_comparison"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    FINALIZING = "finalizing"
    WAITING_APPROVAL = "waiting_approval"
    RESUMING = "resuming"
    COMPLETED = "completed"
    STOPPED = "stopped"
    TIMED_OUT = "timed_out"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE = frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLING, TaskStatus.FINALIZING})
OCCUPIED = ACTIVE | {TaskStatus.QUEUED}
TERMINAL = (
    frozenset(TaskStatus)
    - OCCUPIED
    - {TaskStatus.WAITING_APPROVAL, TaskStatus.RESUMING}
)


class TaskError(StrEnum):
    ACCESS_REVOKED = "access_revoked"
    RESOURCE_MISSING = "resource_missing"
    QUOTA_EXCEEDED = "quota_exceeded"
    PROVIDER_FAILED = "provider_failed"
    INVALID_REQUEST = "invalid_request"
    INTERRUPTED = "interrupted"
    QUEUE_EXPIRED = "queue_expired"
    EXECUTION_FAILED = "execution_failed"


type TaskStage = Literal[
    "pending", "decision", "tool", "correction", "answer", "evaluation"
]


class TaskProgress(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: TaskStage = "pending"
    current: int = Field(default=0, ge=0)
    total: int | None = Field(default=None, ge=1)
    corrections: int = Field(default=0, ge=0, le=MAX_CORRECTIONS)


class TaskResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    approval_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    comparison_id: int | None = Field(default=None, gt=0)
    stop_reason: StopReason | None = None
    total_tokens: int | None = Field(default=None, ge=0)
    answer: str | None = Field(default=None, max_length=1200, repr=False)
    answer_truncated: bool = False
    replay_available: bool = False


@dataclass(frozen=True)
class TaskScope:
    workspace_id: str
    owner: str

    @classmethod
    def from_key(cls, key: APIKey) -> "TaskScope":
        if not key.workspace_id or not key.user_id:
            raise AuthorizationError(
                "A workspace user is required for background tasks."
            )
        # Refreshed logins retain access, but a project key stays isolated.
        owner = f"user:{key.user_id}" if key.can_switch_workspace else f"key:{key.key}"
        return cls(key.workspace_id, owner)


@dataclass(frozen=True)
class Task:
    id: str
    scope: TaskScope = field(repr=False)
    kind: TaskKind
    requester_id: str
    key_hash: str = field(repr=False)
    created_at: datetime
    updated_at: datetime
    payload: dict[str, object] | None = field(default=None, repr=False)
    dedupe_key: str | None = field(default=None, repr=False)
    fingerprint: str | None = field(default=None, repr=False)
    status: TaskStatus = TaskStatus.QUEUED
    started_at: datetime | None = None
    finished_at: datetime | None = None
    progress: TaskProgress = field(default_factory=TaskProgress)
    result: TaskResult | None = None
    error_code: TaskError | None = None

    def without_input(self) -> "Task":
        return replace(self, payload=None) if self.payload is not None else self
