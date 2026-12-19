"""Prompt comparisons use the real bounded runtime with no live model calls."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

import pytest

from app.agent_config.repository import InMemoryAgentDefinitionRepository
from app.agent_config.service import AgentDefinitionService
from app.auth.identity import IdentityContext
from app.auth.models import APIKey
from app.core.context import RequestContext
from app.exceptions.base import QuotaExceededError, ValidationError
from app.memory.memory_repository import InMemoryMemoryRepository
from app.memory.service import MemoryService
from app.memory.tenant import resolve_memory_owner_scope
from app.prompts.repository import InMemoryPromptRepository
from app.prompts.service import PromptRegistryService
from app.providers.mock import MockProvider
from app.quota.memory_repository import InMemoryQuotaRepository
from app.quota.models import QuotaConfig
from app.quota.service import QuotaService
from app.schemas.agent import AgentRunRequest
from app.services.agent_service import AgentService
from app.services.chat_service import ChatService
from app.tools import CalculatorTool, CodeExecutorTool, ToolRegistry
from app.usage.collector import UsageCollector
from app.usage.memory_repository import InMemoryUsageRepository
from app.usage.service import UsageService

_KEY = APIKey(key="key-hash", name="test", workspace_id="ws", user_id="user")
_IDENTITY = IdentityContext("user", "ws", None, "key-hash", "member")
_CONTEXT = RequestContext("req", _KEY.key, _KEY.name, _IDENTITY)
_CALCULATE = (
    '{"type":"tool_call","name":"calculator","call_id":"one",'
    '"arguments":{"expression":"5+6"}}'
)


class _Provider(MockProvider):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[object, object, str]] = []
        self.decision = '{"type":"final_answer","answer":"ok"}'
        self.before_reply: Callable[[], Awaitable[None]] | None = None

    async def chat(self, payload: dict[str, object]) -> dict[str, object]:
        messages = payload["messages"]
        options = payload["options"]
        assert isinstance(messages, list) and isinstance(options, dict)
        self.sent.append(
            (payload["model"], options.get("temperature"), messages[0]["content"])
        )
        if self.before_reply:
            await self.before_reply()
        return {
            "model": payload["model"],
            "message": {"role": "assistant", "content": self.decision},
            "done": True,
            "prompt_eval_count": 10,
            "eval_count": 5,
        }


@dataclass
class _Harness:
    service: AgentService
    definitions: AgentDefinitionService
    prompts: PromptRegistryService
    provider: _Provider
    usage: InMemoryUsageRepository
    memory: MemoryService
    agent_id: str


async def _harness(*, limit: int = 50000) -> _Harness:
    provider = _Provider()
    usage = InMemoryUsageRepository()
    memory = MemoryService(InMemoryMemoryRepository())
    prompts = PromptRegistryService(InMemoryPromptRepository())
    await prompts.seed("agent_protocol", "protocol-one", workspace_id="ws")
    await prompts.seed("editor", "live-instructions", workspace_id="ws")
    tools = ToolRegistry([CalculatorTool(), CodeExecutorTool()])
    definitions = AgentDefinitionService(
        InMemoryAgentDefinitionRepository(), tools, prompts
    )
    agent, _ = await definitions.create_agent(
        "ws", "Reviewer", "model-one", "editor@1", temperature=0.0, max_steps=1
    )
    service = AgentService(
        ChatService(provider),
        QuotaService(
            usage,
            InMemoryQuotaRepository(usage),
            QuotaConfig(daily_token_limit=limit, quota_scope="workspace"),
        ),
        UsageCollector(UsageService(usage)),
        tool_registry=tools,
        prompt_registry=prompts,
        agent_definition_service=definitions,
        memory_service=memory,
    )
    return _Harness(service, definitions, prompts, provider, usage, memory, agent.id)


async def test_evaluation_replaces_live_prompt_and_omits_private_memory() -> None:
    h = await _harness()
    owner = resolve_memory_owner_scope(_IDENTITY)
    memory = await h.memory.create_memory(owner, "private instructions about refunds")
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")
    assert config.tool_names == ("calculator",)
    assert "protocol-one" not in repr(config)
    outcome = await h.service.run_prompt_evaluation(
        config,
        prompt_name="editor",
        prompt_content="candidate",
        message="refunds",
        context=_CONTEXT,
        api_key=_KEY,
    )
    model, temperature, prompt = h.provider.sent[0]
    assert (model, temperature) == ("model-one", 0.0)
    assert prompt.startswith("candidate\n\nprotocol-one\n\n")
    assert "live-instructions" not in prompt and "private" not in prompt
    assert "calculator" in prompt and "code_executor" not in prompt
    assert (await h.memory.get_memory(owner, memory.id)).last_used_at is None
    assert (outcome.prompt_tokens, outcome.completion_tokens) == (10, 5)
    assert (
        await h.usage.get_summary_for_key(_KEY.key, workspace_id="ws")
    ).total_tokens == 15
    await h.service.run(
        AgentRunRequest(agent_id=h.agent_id, message="refunds"),
        context=_CONTEXT,
        api_key=_KEY,
    )
    live_prompt = h.provider.sent[-1][2]
    assert "candidate" not in live_prompt
    assert "live-instructions" in live_prompt and "private" in live_prompt


async def test_evaluation_freezes_model_parameters_and_protocol() -> None:
    h = await _harness()
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")
    await h.definitions.update_agent(
        h.agent_id, model="changed", temperature=1.0, max_steps=5
    )
    await h.prompts.create_version("agent_protocol", "new-live", workspace_id="ws")
    await h.prompts.activate("agent_protocol", 2, workspace_id="ws")
    h.provider.decision = _CALCULATE
    for name, content in [("editor", "variant"), ("agent_protocol", "variant")]:
        outcome = await h.service.run_prompt_evaluation(
            config,
            prompt_name=name,
            prompt_content=content,
            message="calculate",
            context=_CONTEXT,
            api_key=_KEY,
        )
        model, temperature, prompt = h.provider.sent[-1]
        assert (model, temperature) == ("model-one", 0.0)
        assert "new-live" not in prompt and "live-instructions" not in prompt
        assert prompt.count("variant") == 1
        assert ("protocol-one" in prompt) == (name == "editor")
        assert outcome.result.answer == "11"
        assert len(outcome.result.state.steps) == 1


@pytest.mark.parametrize("change", ["disabled", "removed", "tool", "workspace"])
async def test_evaluation_rechecks_scope_before_each_case(change: str) -> None:
    h = await _harness()
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")
    ctx = _CONTEXT
    if change == "disabled":
        await h.definitions.update_agent(h.agent_id, enabled=False)
    elif change == "removed":
        await h.definitions.delete_agent(h.agent_id)
    elif change == "tool":
        await h.definitions.set_tool_enabled("ws", "calculator", False)
    else:
        ctx = replace(_CONTEXT, identity=replace(_IDENTITY, workspace_id="other"))
    with pytest.raises((LookupError, ValidationError)):
        await h.service.run_prompt_evaluation(
            config,
            prompt_name="editor",
            prompt_content="candidate",
            message="test",
            context=ctx,
            api_key=_KEY,
        )
    assert not h.provider.sent


async def test_evaluation_never_expands_an_empty_tool_snapshot() -> None:
    h = await _harness()
    await h.definitions.set_tool_enabled("ws", "calculator", False)
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")
    assert config.tool_names == ()
    await h.definitions.set_tool_enabled("ws", "calculator", True)
    h.provider.decision = _CALCULATE
    outcome = await h.service.run_prompt_evaluation(
        config,
        prompt_name="editor",
        prompt_content="candidate",
        message="test",
        context=_CONTEXT,
        api_key=_KEY,
    )
    assert "calculator" not in h.provider.sent[0][2]
    assert not outcome.result.state.steps[0].tool_results[0].succeeded


async def test_access_revoked_during_model_call_blocks_tool_but_records_usage() -> None:
    h = await _harness()
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")

    async def revoke() -> None:
        await h.definitions.set_tool_enabled("ws", "calculator", False)

    h.provider.before_reply = revoke
    h.provider.decision = _CALCULATE
    with pytest.raises(ValidationError):
        await h.service.run_prompt_evaluation(
            config,
            prompt_name="editor",
            prompt_content="candidate",
            message="test",
            context=_CONTEXT,
            api_key=_KEY,
        )
    assert (
        await h.usage.get_summary_for_key(_KEY.key, workspace_id="ws")
    ).total_tokens == 15


async def test_bad_configuration_and_quota_prevent_provider_calls() -> None:
    h = await _harness(limit=1)
    with pytest.raises(LookupError):
        await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="other")
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")
    with pytest.raises(QuotaExceededError):
        await h.service.run_prompt_evaluation(
            config,
            prompt_name="editor",
            prompt_content="candidate",
            message="test",
            context=_CONTEXT,
            api_key=_KEY,
        )
    assert not h.provider.sent


@pytest.mark.parametrize("provider_returned", [False, True])
async def test_failed_evaluation_only_reports_known_usage(
    provider_returned: bool,
) -> None:
    h = await _harness()
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")

    async def unavailable() -> None:
        raise RuntimeError("secret-provider-message")

    if provider_returned:
        h.provider.decision = "secret-invalid-payload"
    else:
        h.provider.before_reply = unavailable

    outcome = await h.service.run_prompt_evaluation(
        config,
        prompt_name="editor",
        prompt_content="candidate",
        message="test",
        context=_CONTEXT,
        api_key=_KEY,
    )
    assert outcome.result.status.value == "failed"
    assert "secret" not in str(outcome.result.error)
    assert "secret" not in repr(outcome.result.events)
    assert (outcome.prompt_tokens, outcome.completion_tokens) == (
        (10, 5) if provider_returned else (None, None)
    )


async def test_evaluation_rejects_revocation_during_final_model_call() -> None:
    h = await _harness()
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")

    async def revoke() -> None:
        await h.definitions.update_agent(h.agent_id, enabled=False)

    h.provider.before_reply = revoke
    with pytest.raises(ValidationError):
        await h.service.run_prompt_evaluation(
            config,
            prompt_name="editor",
            prompt_content="candidate",
            message="test",
            context=_CONTEXT,
            api_key=_KEY,
        )


@pytest.mark.parametrize(
    ("model", "temperature", "max_steps", "enabled"),
    [
        ("m", 0.1, 21, True),
        ("m", 0.1, 1, False),
        ("", 0.1, 1, True),
        ("m", 2.1, 1, True),
    ],
)
async def test_invalid_agent_rejected_during_preparation(
    model: str, temperature: float, max_steps: int, enabled: bool
) -> None:
    h = await _harness()
    await h.definitions.update_agent(
        h.agent_id,
        model=model,
        temperature=temperature,
        max_steps=max_steps,
        enabled=enabled,
    )
    with pytest.raises(ValidationError):
        await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")
    assert not h.provider.sent


@pytest.mark.parametrize("timeout", [True, False])
async def test_missing_later_response_marks_only_evaluation_totals_unknown(
    timeout: bool,
) -> None:
    h = await _harness()
    await h.definitions.update_agent(h.agent_id, max_steps=2)
    config = await h.service.prepare_prompt_evaluation(h.agent_id, workspace_id="ws")

    async def second_call() -> None:
        if len(h.provider.sent) == 2:
            if timeout:
                raise TimeoutError
            h.provider.decision = "malformed"

    h.provider.before_reply = second_call
    h.provider.decision = _CALCULATE
    outcome = await h.service.run_prompt_evaluation(
        config,
        prompt_name="editor",
        prompt_content="candidate",
        message="calculate",
        context=_CONTEXT,
        api_key=_KEY,
    )

    assert outcome.result.status.value == "failed"
    assert outcome.result.state.steps[0].tool_results[0].succeeded
    assert (outcome.prompt_tokens, outcome.completion_tokens) == (
        (None, None) if timeout else (20, 10)
    )
    assert outcome.estimated_usage is timeout
    usage = await h.usage.get_summary_for_key(_KEY.key, workspace_id="ws")
    assert usage.total_tokens == (15 if timeout else 30)
