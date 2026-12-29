"""Evaluate two immutable prompt versions using paired, independent agent runs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from statistics import fmean
from typing import Literal, Protocol

from app.agents.models import RunStatus, StopReason, ToolResult
from app.audit.service import AuditActor, AuditService
from app.auth.models import APIKey
from app.billing.entitlement import EntitlementService
from app.core.context import RequestContext
from app.evals.agent_benchmark import GOLDEN_TASKS
from app.evals.prompt_comparison_repository import (
    PromptComparisonRecord,
    PromptComparisonRepository,
)
from app.exceptions.base import (
    AuthorizationError,
    ProviderError,
    RAGError,
    ValidationError,
)
from app.prompts.service import PromptRegistryService
from app.schemas.prompt_comparison import (
    EvaluationCase,
    EvaluationMetrics,
    EvaluationOutcome,
    PairedOutcome,
    PromptComparisonRequest,
)
from app.services.agent_service import (
    AgentRunOutcome,
    AgentService,
    PromptEvaluationConfig,
)

_STOP_REASONS = {
    StopReason.MAX_STEPS: "达到最大步数",
    StopReason.DEADLINE_EXCEEDED: "运行超时",
    StopReason.EXTERNAL_CANCELLED: "运行已取消",
    StopReason.MODEL_ERROR: "模型调用失败",
    StopReason.INVALID_DECISION: "模型决策格式无效",
    StopReason.TOKEN_BUDGET_EXCEEDED: "超出 Token 预算",
}


def default_cases() -> list[EvaluationCase]:
    return [
        EvaluationCase(
            message=task.message, expected_tool_calls=task.expected_tool_calls
        )
        for task in GOLDEN_TASKS["default"]
    ]


def _dataset_id(workspace_id: str, cases: list[EvaluationCase]) -> str:
    """Identify the same ordered inputs without retaining custom text."""
    data = json.dumps(
        [workspace_id, [case.model_dump() for case in cases]], sort_keys=True
    )
    return hashlib.sha256(data.encode()).hexdigest()[:16]


def _tool_succeeded(result: ToolResult) -> bool:
    """Built-in tools may return a domain error over a successful transport."""
    if not result.succeeded:
        return False
    if result.name == "calculator":
        try:
            return math.isfinite(float(result.content))
        except ValueError:
            return False
    if result.name == "knowledge_search":
        try:
            data = json.loads(result.content)
        except ValueError:
            return False
        if not isinstance(data, dict) or data.get("ok") is not True:
            return False
        references = data.get("results")
        return isinstance(references, list) and bool(references)
    return True


def _score(
    case: EvaluationCase,
    outcome: AgentRunOutcome,
    allowed_tools: tuple[str, ...],
    latency_ms: float,
) -> EvaluationOutcome:
    result = outcome.result
    calls = [
        call.name for step in result.state.steps for call in step.decision.tool_calls
    ]
    results = [tool for step in result.state.steps for tool in step.tool_results]
    successful = [tool.name for tool in results if _tool_succeeded(tool)]
    tool_failure = len(successful) != len(calls)
    expected = case.expected_tool_calls
    tools_matched = None
    if expected is not None:
        tools_matched = set(expected).issubset(successful) if expected else not calls
        if not calls and result.status != RunStatus.COMPLETED:
            tools_matched = False
    target = case.expected_answer_contains
    answer_matched = target in (result.answer or "") if target is not None else None
    reasons: list[str] = []
    if result.status != RunStatus.COMPLETED:
        reasons.append(_STOP_REASONS.get(result.stop_reason, "运行未完成"))
    if tool_failure:
        reasons.append("工具调用失败")
    if tools_matched is False:
        if expected and not set(expected).issubset(allowed_tools):
            reasons.append("预期工具不在可用工具列表中")
        elif expected or calls:
            reasons.append("未成功调用预期工具" if expected else "预期不调用工具")
    if answer_matched is False and result.answer is not None:
        reasons.append("回答未包含预期文本")
    total = None
    if (
        not outcome.estimated_usage
        and outcome.prompt_tokens is not None
        and outcome.completion_tokens is not None
    ):
        total = outcome.prompt_tokens + outcome.completion_tokens
    return EvaluationOutcome(
        status=result.status,
        passed=not reasons,
        # Model-produced names are untrusted unless present in this snapshot.
        tool_calls=[name if name in allowed_tools else "未授权工具" for name in calls],
        tools_matched=tools_matched,
        answer_matched=answer_matched,
        steps=len(result.state.steps),
        latency_ms=latency_ms,
        total_tokens=total,
        reason="；".join(reasons) or None,
    )


def _metrics(outcomes: list[EvaluationOutcome]) -> EvaluationMetrics:
    completed = [out for out in outcomes if out.status == RunStatus.COMPLETED]
    steps = [out.steps for out in completed if out.steps is not None]
    checked = [out.tools_matched for out in outcomes if out.tools_matched is not None]
    tokens = [out.total_tokens for out in outcomes if out.total_tokens is not None]
    total = sum(tokens) if len(tokens) == len(outcomes) else None
    return EvaluationMetrics(
        pass_rate=sum(out.passed for out in outcomes) / len(outcomes),
        task_completion_rate=len(completed) / len(outcomes),
        tool_call_accuracy=fmean(checked) if checked else None,
        average_steps=fmean(steps) if steps else None,
        average_latency_ms=fmean(out.latency_ms for out in completed)
        if completed
        else None,
        average_tokens=total / len(outcomes) if total is not None else None,
        total_tokens=total,
    )


def _difference[T: (float, int)](baseline: T | None, candidate: T | None) -> T | None:
    return None if baseline is None or candidate is None else candidate - baseline


def _delta(a: EvaluationMetrics, b: EvaluationMetrics) -> EvaluationMetrics:
    return EvaluationMetrics(
        pass_rate=b.pass_rate - a.pass_rate,
        task_completion_rate=b.task_completion_rate - a.task_completion_rate,
        tool_call_accuracy=_difference(a.tool_call_accuracy, b.tool_call_accuracy),
        average_steps=_difference(a.average_steps, b.average_steps),
        average_latency_ms=_difference(a.average_latency_ms, b.average_latency_ms),
        average_tokens=_difference(a.average_tokens, b.average_tokens),
        total_tokens=_difference(a.total_tokens, b.total_tokens),
    )


def _change(
    a: EvaluationOutcome, b: EvaluationOutcome
) -> Literal["regression", "improvement", "unchanged"]:
    if a.passed == b.passed:
        return "unchanged"
    return "regression" if a.passed else "improvement"


class ComparisonControl(Protocol):
    """Optional batch lifecycle for a caller that owns cancellation."""

    @property
    def cancel_event(self) -> asyncio.Event: ...

    async def report(self, completed: int, total: int) -> None: ...

    async def seal(self) -> None: ...


class PromptComparisonRunner:
    def __init__(
        self,
        agents: AgentService,
        prompts: PromptRegistryService,
        repository: PromptComparisonRepository,
        entitlement: EntitlementService,
        audit: AuditService,
    ) -> None:
        self._agents = agents
        self._prompts = prompts
        self._repository = repository
        self._entitlement = entitlement
        self._audit = audit

    async def run(
        self,
        body: PromptComparisonRequest,
        *,
        context: RequestContext,
        api_key: APIKey,
        actor: AuditActor,
        control: ComparisonControl | None = None,
    ) -> PromptComparisonRecord:
        identity = context.identity
        if identity is None or not identity.workspace_id:
            raise AuthorizationError("A workspace is required for prompt comparison.")
        workspace = identity.workspace_id
        if not await self._entitlement.check_feature(workspace, "benchmark"):
            raise AuthorizationError("This plan does not include benchmark access.")
        config = await self._agents.prepare_prompt_evaluation(
            str(body.agent_id), workspace_id=workspace
        )
        prompts = await self._prompts.comparison_pair(
            body.prompt_name,
            body.baseline_version,
            body.candidate_version,
            workspace_id=workspace,
        )
        if not all(prompt.strip() for prompt in prompts):
            raise ValidationError("Prompt content cannot be empty.")
        cases = body.cases if body.cases is not None else default_cases()
        pairs: list[PairedOutcome] = []
        total = 2 * len(cases)
        if control:
            await control.report(0, total)
        for index, case in enumerate(cases, 1):
            # Alternate which version runs first to spread cold-start latency.
            outcomes = []
            for prompt in prompts if index % 2 else prompts[::-1]:
                outcomes.append(
                    await self._evaluate(
                        config,
                        body.prompt_name,
                        prompt,
                        case,
                        context,
                        api_key,
                        control.cancel_event if control else None,
                    )
                )
                if control:
                    await control.report(2 * len(pairs) + len(outcomes), total)
            a, b = outcomes if index % 2 else outcomes[::-1]
            pairs.append(
                PairedOutcome(
                    index=index,
                    expected_tool_calls=case.expected_tool_calls,
                    check_answer=case.expected_answer_contains is not None,
                    change=_change(a, b),
                    baseline=a,
                    candidate=b,
                )
            )

        baseline = _metrics([pair.baseline for pair in pairs])
        candidate = _metrics([pair.candidate for pair in pairs])
        labels: dict[str, object] = {
            "baseline_version": body.baseline_version,
            "candidate_version": body.candidate_version,
            "task_set": "custom" if body.cases is not None else "default",
            "dataset_id": _dataset_id(workspace, cases),
            "task_count": len(cases),
            "regression_count": sum(pair.change == "regression" for pair in pairs),
            "improvement_count": sum(pair.change == "improvement" for pair in pairs),
        }
        # Keep the persistence boundary allowlisted. Never dump the request,
        # the runtime state, model answers, tool payloads or prompt layers.
        if control:
            await control.seal()
        saved = await self._repository.save(
            PromptComparisonRecord(
                workspace_id=workspace,
                agent_id=config.agent_id,
                prompt_name=body.prompt_name,
                payload={
                    **labels,
                    "agent_name": config.agent_name,
                    "model": config.model,
                    "temperature": config.temperature,
                    "max_steps": config.max_steps,
                    "tool_names": list(config.tool_names),
                    "baseline": baseline.model_dump(),
                    "candidate": candidate.model_dump(),
                    "delta": _delta(baseline, candidate).model_dump(),
                    "cases": [pair.model_dump(mode="json") for pair in pairs],
                },
            )
        )
        await self._audit.record(
            action="prompt.compare",
            resource_type="prompt_comparison",
            resource_id=str(saved.id),
            actor=actor,
            after={
                **labels,
                "agent_id": config.agent_id,
                "prompt_name": body.prompt_name,
            },
        )
        return saved

    async def _evaluate(
        self,
        config: PromptEvaluationConfig,
        name: str,
        content: str,
        case: EvaluationCase,
        context: RequestContext,
        api_key: APIKey,
        cancel_event: asyncio.Event | None = None,
    ) -> EvaluationOutcome:
        start = time.monotonic()
        try:
            outcome = await self._agents.run_prompt_evaluation(
                config,
                prompt_name=name,
                prompt_content=content,
                message=case.message,
                context=context,
                api_key=api_key,
                cancel_event=cancel_event,
            )
        except (ProviderError, RAGError, TimeoutError):
            # Provider failures count as a failed case. Permission, quota,
            # cancellation and storage errors must stop the entire comparison.
            return EvaluationOutcome(
                status="error",
                passed=False,
                tool_calls=[],
                steps=None,
                tools_matched=False if case.expected_tool_calls is not None else None,
                answer_matched=False
                if case.expected_answer_contains is not None
                else None,
                latency_ms=(time.monotonic() - start) * 1000,
                total_tokens=None,
                reason="模型或检索服务调用失败",
            )
        # The runtime normalizes task cancellation into a terminal result.
        # Propagate it across the enclosing batch before the next paid call.
        if outcome.result.status == RunStatus.CANCELLED:
            raise asyncio.CancelledError
        return _score(
            case, outcome, config.tool_names, (time.monotonic() - start) * 1000
        )
