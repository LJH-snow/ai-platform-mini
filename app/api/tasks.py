"""User-facing jobs share the existing workspace guard and business services."""

from collections.abc import Callable, Coroutine
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.api.agent import publish_agent_segment
from app.auth.dependencies import provide_api_key_service
from app.auth.models import APIKey
from app.auth.providers import provide_workspace_service
from app.core import container
from app.core.context import RequestContext
from app.core.settings import get_settings
from app.evals.prompt_comparison import PromptComparisonRunner
from app.exceptions.base import RateLimitError, ValidationError
from app.ratelimit.dependencies import require_rate_limit
from app.schemas.agent import AgentRunRequest, AgentRunResponse
from app.schemas.tasks import TaskDetail, TaskRequest, TaskSummary
from app.services.agent_service import AgentRunOutcome
from app.tasks.execution import TaskRunner
from app.tasks.models import Task, TaskKind
from app.tasks.postgres import PostgresTaskRepository
from app.tasks.repository import InMemoryTaskRepository, QueueFull, TaskRepository
from app.tasks.service import TaskCenter, WorkersUnavailable


class _TaskRoute(APIRoute):
    """FastAPI validation errors can otherwise echo the entire private input."""

    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[object, object, Response]]:
        handle = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError:
                raise ValidationError("Invalid background task request.") from None

        return guarded


router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"], route_class=_TaskRoute)


def build_task_center() -> TaskCenter:
    settings = get_settings()
    store: TaskRepository
    if settings.auth_storage == "postgres":
        store = PostgresTaskRepository(container.provide_session_factory())
    else:
        store = InMemoryTaskRepository()
    approvals = container.provide_approval_service()
    records = container.provide_agent_run_record_service()
    audit = container.provide_audit_service()
    agents = container.provide_agent_service()
    comparisons = PromptComparisonRunner(
        agents,
        container.provide_prompt_registry(),
        container.provide_prompt_comparison_repository(),
        container.provide_entitlement_service(),
        audit,
    )

    async def publish(
        outcome: AgentRunOutcome,
        request: AgentRunRequest,
        context: RequestContext,
        key: APIKey,
    ) -> tuple[AgentRunResponse, bool]:
        response = await publish_agent_segment(
            outcome, request, context, key, approvals, records, None
        )
        replay = False
        if records and key.workspace_id:
            replay = (
                await records.get_run(response.run_id, owner_scope=key.workspace_id)
                is not None
            )
        return response, replay

    runner = TaskRunner(
        provide_api_key_service(),
        provide_workspace_service(),
        agents,
        comparisons,
        publish,
    )
    return TaskCenter(
        store,
        runner,
        audit,
        approvals,
        workers=settings.task_workers,
        capacity=settings.task_queue_capacity,
    )


def _center(request: Request) -> TaskCenter:
    service = getattr(request.app.state, "task_center", None)
    if not isinstance(service, TaskCenter):
        raise HTTPException(status_code=503, detail="Background workers unavailable.")
    return service


Key = Annotated[APIKey, Depends(require_rate_limit)]
Center = Annotated[TaskCenter, Depends(_center)]
TaskId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


def _require(task: Task | None) -> Task:
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@router.post("", status_code=202)
async def submit_task(
    body: TaskRequest,
    request: Request,
    response: Response,
    key: Key,
    center: Center,
    token: Annotated[
        str | None, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_.:-]{1,128}$")
    ] = None,
) -> TaskSummary:
    if len(request.headers.getlist("Idempotency-Key")) > 1:
        raise ValidationError("Expected one Idempotency-Key header.")
    try:
        queued = await center.submit(key, body, token)
    except QueueFull:
        request.state.rate_limit_reset_after = 5
        raise RateLimitError("Workspace task queue is full.") from None
    except WorkersUnavailable:
        raise HTTPException(
            status_code=503, detail="Background workers unavailable."
        ) from None
    response.headers["Location"] = f"/api/v1/tasks/{queued.id}"
    return TaskSummary.model_validate(queued)


@router.get("")
async def list_tasks(
    key: Key,
    center: Center,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
    kind: TaskKind | None = None,
) -> list[TaskSummary]:
    return [
        TaskSummary.model_validate(item)
        for item in await center.list_tasks(key, limit, offset, kind)
    ]


@router.get("/{task_id}")
async def task_detail(task_id: TaskId, key: Key, center: Center) -> TaskDetail:
    return TaskDetail.model_validate(_require(await center.get(key, task_id)))


@router.post("/{task_id}/cancel")
async def cancel_task(task_id: TaskId, key: Key, center: Center) -> TaskSummary:
    return TaskSummary.model_validate(_require(await center.cancel(key, task_id)))
