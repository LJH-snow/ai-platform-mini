"""Workspace-scoped prompt comparison execution and report history."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from app.audit.service import AuditActor
from app.auth.models import APIKey
from app.core.container import (
    provide_prompt_comparison_repository,
    provide_prompt_comparison_runner,
)
from app.core.context import RequestContext
from app.evals.prompt_comparison import PromptComparisonRunner, default_cases
from app.evals.prompt_comparison_repository import (
    PromptComparisonRecord,
    PromptComparisonRepository,
)
from app.exceptions.base import AuthorizationError
from app.ratelimit.dependencies import require_rate_limit
from app.schemas.prompt_comparison import (
    ComparisonDetail,
    ComparisonSummary,
    EvaluationCase,
    PromptComparisonRequest,
)

router = APIRouter(prefix="/prompt-comparisons")
Repository = Annotated[
    PromptComparisonRepository, Depends(provide_prompt_comparison_repository)
]


def _workspace_key(key: Annotated[APIKey, Depends(require_rate_limit)]) -> APIKey:
    if not key.workspace_id:
        raise AuthorizationError("A workspace is required for prompt comparisons.")
    return key


def _project[T: ComparisonSummary](
    record: PromptComparisonRecord, schema: type[T]
) -> T:
    return schema.model_validate(
        {
            **record.payload,
            "id": record.id,
            "created_at": record.created_at,
            "agent_id": record.agent_id,
            "prompt_name": record.prompt_name,
        }
    )


@router.get("/default-cases")
async def list_default_cases(
    _key: Annotated[APIKey, Depends(_workspace_key)],
) -> list[EvaluationCase]:
    return default_cases()


@router.post("", status_code=201)
async def compare_prompt_versions(
    body: PromptComparisonRequest,
    request: Request,
    key: Annotated[APIKey, Depends(_workspace_key)],
    runner: Annotated[
        PromptComparisonRunner, Depends(provide_prompt_comparison_runner)
    ],
) -> ComparisonDetail:
    context: RequestContext = request.state.context
    try:
        record = await runner.run(
            body,
            context=context,
            api_key=key,
            actor=AuditActor(
                workspace_id=key.workspace_id,
                api_key_hash=key.key,
                user_id=key.user_id,
                ip=request.client.host if request.client else None,
            ),
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=404, detail="Agent or prompt version not found."
        ) from exc
    return _project(record, ComparisonDetail)


@router.get("")
async def list_comparisons(
    key: Annotated[APIKey, Depends(_workspace_key)],
    repository: Repository,
    prompt_name: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    agent_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> list[ComparisonSummary]:
    assert key.workspace_id is not None
    records = await repository.list_runs(
        key.workspace_id,
        agent_id=str(agent_id) if agent_id else None,
        prompt_name=prompt_name,
        limit=limit,
    )
    return [_project(record, ComparisonSummary) for record in records]


@router.get("/{run_id}")
async def get_comparison(
    run_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    key: Annotated[APIKey, Depends(_workspace_key)],
    repository: Repository,
) -> ComparisonDetail:
    assert key.workspace_id is not None
    record = await repository.get_run(key.workspace_id, run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Prompt comparison not found.")
    return _project(record, ComparisonDetail)
