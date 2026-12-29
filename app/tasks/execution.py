"""Adapters for existing Agent and paired evaluation services."""

from collections.abc import Awaitable, Callable

from pydantic import ValidationError as SchemaError

from app.agents.models import RunStatus
from app.agents.runtime import AGENT_QUOTA_FAILURE
from app.api.redaction import sanitize_public_answer
from app.audit.service import AuditActor
from app.auth.deferred import resolve_requester
from app.auth.models import APIKey
from app.auth.service import APIKeyService
from app.auth.workspace_service import WorkspaceService
from app.core.context import RequestContext
from app.evals.prompt_comparison import PromptComparisonRunner
from app.exceptions.base import AuthorizationError, QuotaExceededError, ValidationError
from app.schemas.agent import AgentRunRequest, AgentRunResponse, ResumeResult
from app.schemas.prompt_comparison import ComparisonSummary
from app.schemas.tasks import AgentTask, task_request_adapter
from app.services.agent_service import AgentRunOutcome, AgentService
from app.tasks.models import Task, TaskResult, TaskScope, TaskStatus
from app.tasks.worker import Completion, Execution

type Publish = Callable[
    [AgentRunOutcome, AgentRunRequest, RequestContext, APIKey],
    Awaitable[AgentRunResponse],
]


def actor_for(task: Task) -> AuditActor:
    return AuditActor(
        workspace_id=task.scope.workspace_id,
        user_id=task.requester_id,
        api_key_hash=task.key_hash,
    )


def agent_result(
    response: AgentRunResponse | ResumeResult, replay: bool, *, clipped: bool = False
) -> TaskResult:
    answer, truncated = (
        sanitize_public_answer(response.answer) if response.answer else (None, False)
    )
    return TaskResult(
        run_id=response.run_id,
        stop_reason=response.stop_reason,
        approval_id=response.approval_id,
        answer=answer,
        answer_truncated=clipped or truncated,
        total_tokens=(
            response.usage.total_tokens
            if isinstance(response, AgentRunResponse)
            else response.total_tokens
        ),
        replay_available=replay,
    )


class TaskRunner:
    def __init__(
        self,
        keys: APIKeyService,
        workspaces: WorkspaceService,
        agents: AgentService,
        comparisons: PromptComparisonRunner,
        publish: Publish,
    ) -> None:
        self._keys = keys
        self._workspaces = workspaces
        self._agents = agents
        self._comparisons = comparisons
        self._publish = publish

    async def _identity(self, job: Task) -> tuple[RequestContext, APIKey]:
        context, key = await resolve_requester(
            keys=self._keys,
            workspaces=self._workspaces,
            request_id=job.id,
            key_hash=job.key_hash,
            workspace_id=job.scope.workspace_id,
            requester_id=job.requester_id,
        )
        if job.scope != TaskScope.from_key(key):
            raise AuthorizationError("Task owner changed.")
        return context, key

    async def __call__(self, job: Task, control: Execution) -> Completion:
        try:
            body = task_request_adapter.validate_python(job.payload)
        except SchemaError:
            raise ValidationError("Queued task has invalid input.") from None
        if body.kind != job.kind:
            raise ValidationError("Queued task kind changed.")
        context, key = await self._identity(job)

        async def recheck() -> None:
            await self._identity(job)

        control.recheck = recheck
        if isinstance(body, AgentTask):
            # Omitted settings must keep their Agent definition defaults.
            request = AgentRunRequest.model_validate(
                body.input.model_dump(mode="json", exclude_unset=True)
            )
            outcome = await self._agents.run_interactive(
                request,
                context=context,
                api_key=key,
                observer=control,
                cancel_event=control.cancel_event,
            )
            if outcome.result.error == AGENT_QUOTA_FAILURE:
                raise QuotaExceededError("Quota exceeded.")
            if outcome.result.status == RunStatus.CANCELLED:
                return Completion(TaskStatus.CANCELLED)
            await control.seal()
            response = await self._publish(outcome, request, context, key)
            return Completion(
                TaskStatus(response.status.value),
                agent_result(response, response.replay_available),
            )

        report = await self._comparisons.run(
            body.input,
            context=context,
            api_key=key,
            actor=actor_for(job),
            control=control,
        )
        summary = ComparisonSummary.model_validate(
            {
                **report.payload,
                "id": report.id,
                "created_at": report.created_at,
                "prompt_name": report.prompt_name,
                "agent_id": report.agent_id,
            }
        )
        a, b = summary.baseline.total_tokens, summary.candidate.total_tokens
        total = a + b if a is not None and b is not None else None
        return Completion(
            TaskStatus.COMPLETED,
            TaskResult(comparison_id=report.id, total_tokens=total),
        )
