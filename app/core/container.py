from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.conversations.memory_repository import InMemoryConversationRepository
from app.conversations.repository import ConversationRepository
from app.conversations.service import ConversationService
from app.core.settings import RAG_EMBEDDING_DIMENSIONS, get_settings
from app.memory.memory_repository import InMemoryMemoryRepository
from app.memory.repository import MemoryRepository
from app.memory.service import MemoryService
from app.providers.base import LLMProvider
from app.providers.factory import create_llm_provider
from app.quota.memory_repository import InMemoryQuotaRepository
from app.quota.models import QuotaConfig
from app.quota.repository import QuotaRepository
from app.quota.service import QuotaService
from app.ratelimit.base import RateLimiter
from app.ratelimit.memory import MemorySlidingWindowLimiter
from app.ratelimit.service import RateLimitService
from app.usage.collector import UsageCollector
from app.usage.memory_repository import InMemoryUsageRepository
from app.usage.repository import UsageRepository
from app.usage.service import UsageService
from app.workflows.repository import WorkflowRunRepository

if TYPE_CHECKING:
    from app.agent_config.service import AgentDefinitionService
    from app.approvals.service import ApprovalService
    from app.audit.service import AuditService
    from app.billing.entitlement import EntitlementService
    from app.billing.repository import BillingRepository
    from app.billing.service import PlanService
    from app.evals.agent_benchmark import AgentBenchmarkRunner
    from app.evals.multi_agent_compare import MultiAgentCompareRunner
    from app.evals.prompt_comparison import PromptComparisonRunner
    from app.evals.prompt_comparison_repository import PromptComparisonRepository
    from app.mcp.manager import MCPToolManager
    from app.prompts.service import PromptRegistryService
    from app.rag.embedder import Embedder
    from app.rag.ingestion import RAGIngestionService
    from app.rag.queue import RAGIngestionQueue
    from app.rag.service import RAGService
    from app.rag.vector_store import VectorStore
    from app.services.agent_run_record_service import AgentRunRecordService
    from app.services.agent_service import AgentService
    from app.services.chat_service import ChatService
    from app.services.multi_agent_config_service import MultiAgentConfigService
    from app.services.multi_agent_run_record_service import MultiAgentRunRecordService
    from app.services.workflow_service import PDFReportWorkflowService
    from app.tools.registry import ToolRegistry
    from app.workflow_builder.repository import (
        WorkflowRepository,
    )
    from app.workflow_builder.repository import (
        WorkflowRunRepository as BuilderWorkflowRunRepository,
    )
    from app.workflow_builder.service import WorkflowBuilderService
    from app.workflows.checkpointer import PostgresWorkflowCheckpointer
    from app.workflows.engine.executor import WorkflowEngine


@lru_cache
def provide_llm_provider() -> LLMProvider:
    return create_llm_provider()


@lru_cache
def provide_session_factory() -> async_sessionmaker[AsyncSession]:
    from app.db.session import create_async_session_factory

    return create_async_session_factory()


@lru_cache
def provide_agent_run_record_service() -> AgentRunRecordService | None:
    from app.db.init import get_engine
    from app.services.agent_run_record_service import AgentRunRecordService

    if get_engine() is None:
        return None
    return AgentRunRecordService(provide_session_factory())


@lru_cache
def provide_approval_service() -> ApprovalService:
    from app.approvals.repository import (
        ApprovalRepository,
        InMemoryApprovalRepository,
        PostgresApprovalRepository,
    )
    from app.approvals.service import ApprovalService

    settings = get_settings()
    repository: ApprovalRepository
    if settings.auth_storage == "postgres":
        repository = PostgresApprovalRepository(provide_session_factory())
    else:
        repository = InMemoryApprovalRepository()
    return ApprovalService(
        repository,
        provide_audit_service(),
        provide_agent_run_record_service(),
        settings.agent_approval_ttl_seconds,
    )


@lru_cache
def provide_multi_agent_run_record_service() -> MultiAgentRunRecordService | None:
    from app.db.init import get_engine
    from app.services.multi_agent_run_record_service import MultiAgentRunRecordService

    if get_engine() is None:
        return None
    return MultiAgentRunRecordService(provide_session_factory())


@lru_cache
def provide_multi_agent_config_service() -> MultiAgentConfigService | None:
    from app.db.init import get_engine
    from app.services.multi_agent_config_service import MultiAgentConfigService

    if get_engine() is None:
        return None
    return MultiAgentConfigService(provide_session_factory())


@lru_cache
def provide_usage_repository() -> UsageRepository:
    settings = get_settings()
    if settings.auth_storage == "postgres":
        from app.usage.postgres_repository import PostgresUsageRepository

        session_factory = provide_session_factory()
        return PostgresUsageRepository(session_factory)
    return InMemoryUsageRepository()


@lru_cache
def provide_usage_service() -> UsageService:
    return UsageService(repository=provide_usage_repository())


@lru_cache
def provide_usage_collector() -> UsageCollector:
    return UsageCollector(provide_usage_service())


@lru_cache
def provide_conversation_repository() -> ConversationRepository:
    settings = get_settings()
    if settings.conversation_storage == "postgres":
        from app.conversations.postgres_repository import (
            PostgresConversationRepository,
        )

        return PostgresConversationRepository(provide_session_factory())
    return InMemoryConversationRepository()


@lru_cache
def provide_conversation_service() -> ConversationService:
    settings = get_settings()
    return ConversationService(
        repository=provide_conversation_repository(),
        context_limit=settings.conversation_history_max_messages,
        context_max_prompt_tokens=settings.conversation_history_max_prompt_tokens,
        context_summary_max_chars=settings.conversation_history_summary_max_chars,
    )


@lru_cache
def provide_memory_repository() -> MemoryRepository:
    settings = get_settings()
    if settings.memory_storage == "postgres":
        from app.memory.postgres_repository import PostgresMemoryRepository

        return PostgresMemoryRepository(provide_session_factory())
    return InMemoryMemoryRepository()


@lru_cache
def provide_memory_service() -> MemoryService:
    settings = get_settings()
    return MemoryService(
        repository=provide_memory_repository(),
        context_limit=settings.memory_context_items,
        context_max_chars=settings.memory_context_max_chars,
    )


@lru_cache
def provide_rate_limiter() -> RateLimiter:
    settings = get_settings()
    return MemorySlidingWindowLimiter(
        limit=settings.rate_limit_per_minute,
        window_seconds=60,
    )


@lru_cache
def provide_rate_limit_service() -> RateLimitService:
    return RateLimitService(limiter=provide_rate_limiter())


@lru_cache
def provide_auth_ip_rate_limiter() -> RateLimiter:
    settings = get_settings()
    return MemorySlidingWindowLimiter(
        limit=settings.auth_ip_rate_limit_per_minute,
        window_seconds=60,
    )


@lru_cache
def provide_auth_ip_rate_limit_service() -> RateLimitService:
    return RateLimitService(limiter=provide_auth_ip_rate_limiter())


@lru_cache
def provide_quota_service() -> QuotaService:
    settings = get_settings()
    config = QuotaConfig(
        daily_token_limit=settings.quota_daily_tokens or None,
        monthly_token_limit=settings.quota_monthly_tokens or None,
        default_reserve_tokens=512,
        reservation_ttl_seconds=settings.quota_reservation_ttl_seconds,
        reservation_renewal_seconds=settings.quota_reservation_renewal_seconds,
        quota_scope=settings.quota_scope,
    )
    usage_repo = provide_usage_repository()
    if settings.auth_storage == "postgres":
        from app.quota.postgres_repository import PostgresQuotaRepository

        session_factory = provide_session_factory()
        quota_repo: QuotaRepository = PostgresQuotaRepository(
            session_factory, usage_repo
        )
    else:
        quota_repo = InMemoryQuotaRepository(usage_repo)
    return QuotaService(
        usage_repository=usage_repo,
        quota_repository=quota_repo,
        config=config,
        # E1a: subscription plan layer of the inheritance chain.  The
        # billing repository is injected from the container; billing
        # never depends on quota (no cycle).
        billing_repository=provide_billing_repository(),
    )


@lru_cache
def provide_embedder() -> Embedder | None:
    """Provide the embedding backend for RAG.

    The deterministic MockEmbedder backs the mock LLM provider so the
    E2E chain (PDF -> chunks -> retrieval -> answer) runs with zero
    external dependencies.
    """
    from app.rag.ollama_embedder import OllamaEmbedder

    settings = get_settings()
    if not settings.rag_enabled:
        return None
    if settings.llm_provider == "mock":
        from app.evals.mock_embedder import MockEmbedder

        return MockEmbedder(dimensions=settings.rag_embedding_dimensions)
    return OllamaEmbedder(
        base_url=settings.ollama_base_url,
        model=settings.rag_embedding_model,
        dimensions=settings.rag_embedding_dimensions,
        timeout_seconds=settings.rag_embedding_timeout_seconds,
    )


@lru_cache
def provide_vector_store() -> VectorStore | None:
    """Provide the active retriever according to RAG_SEARCH_MODE.

    ``vector`` returns the pure PgVectorStore (byte-identical legacy
    behavior); ``hybrid``/``keyword`` wrap it in a HybridRetriever that
    composes semantic + jieba keyword rankings via RRF.
    """
    from app.rag.hybrid import HybridRetriever
    from app.rag.pg_vector_store import PgVectorStore
    from app.rag.reranker import create_reranker

    settings = get_settings()
    if not settings.rag_enabled:
        return None
    session_factory = provide_session_factory()
    store = PgVectorStore(
        session_factory=session_factory,
        embedding_model=settings.rag_embedding_model,
        embedding_dimensions=RAG_EMBEDDING_DIMENSIONS,
        safety_mode=settings.rag_safety_mode,
    )
    if settings.rag_search_mode == "vector":
        return store
    reranker = create_reranker(
        settings.reranker_api_key.get_secret_value(),
        model=settings.reranker_model,
        timeout_seconds=settings.reranker_timeout_seconds,
    )
    return HybridRetriever(
        store,
        rrf_k=settings.rag_rrf_k,
        mode=settings.rag_search_mode,
        reranker=reranker,
    )


@lru_cache
def provide_rag_service() -> RAGService | None:
    from app.rag.service import RAGService

    embedder = provide_embedder()
    vector_store = provide_vector_store()
    if embedder is None or vector_store is None:
        return None
    settings = get_settings()
    chat_service = provide_chat_service()
    return RAGService(
        embedder=embedder,
        vector_store=vector_store,
        chat_service=chat_service,
        top_k=settings.rag_top_k,
        max_context_chars=settings.rag_max_context_chars,
        max_distance=settings.rag_max_distance,
    )


@lru_cache
def provide_rag_ingestion_service() -> RAGIngestionService | None:
    from app.rag.ingestion import RAGIngestionService

    embedder = provide_embedder()
    vector_store = provide_vector_store()
    if embedder is None or vector_store is None:
        return None
    settings = get_settings()
    return RAGIngestionService(
        embedder=embedder,
        vector_store=vector_store,
        embedding_model=settings.rag_embedding_model,
        embedding_dimensions=settings.rag_embedding_dimensions,
        chunk_size=settings.rag_chunk_size,
        chunk_overlap=settings.rag_chunk_overlap,
        max_pages=settings.rag_max_pdf_pages,
        max_text_characters=settings.rag_max_document_characters,
        safety_mode=settings.rag_safety_mode,
    )


@lru_cache
def provide_rag_ingestion_queue() -> RAGIngestionQueue | None:
    from app.rag.queue import RAGIngestionQueue

    ingestion_service = provide_rag_ingestion_service()
    if ingestion_service is None:
        return None
    return RAGIngestionQueue(ingestion_service)


@lru_cache
def provide_workflow_checkpointer() -> PostgresWorkflowCheckpointer:
    from app.workflows.checkpointer import PostgresWorkflowCheckpointer

    return PostgresWorkflowCheckpointer(get_settings().database_url.get_secret_value())


@lru_cache
def provide_workflow_run_repository() -> WorkflowRunRepository:
    settings = get_settings()
    if settings.workflow_storage == "postgres":
        from app.workflows.postgres_repository import PostgresWorkflowRunRepository

        return PostgresWorkflowRunRepository(provide_session_factory())
    from app.workflows.memory_repository import InMemoryWorkflowRunRepository

    return InMemoryWorkflowRunRepository()


@lru_cache
def provide_workflow_service() -> PDFReportWorkflowService | None:
    from langgraph.checkpoint.base import BaseCheckpointSaver

    from app.services.workflow_service import PDFReportWorkflowService
    from app.workflows.pdf_report import (
        PdfFileExtractor,
        PDFReportWorkflow,
        ProviderRouterReportModel,
        RagServiceReportRetriever,
    )

    settings = get_settings()
    rag_service = provide_rag_service()
    if rag_service is None:
        return None

    if settings.workflow_storage == "postgres":
        checkpointer: BaseCheckpointSaver = provide_workflow_checkpointer().saver
    else:
        from langgraph.checkpoint.memory import InMemorySaver

        from app.workflows.serde import create_workflow_serde

        checkpointer = InMemorySaver(serde=create_workflow_serde())

    workflow = PDFReportWorkflow(
        extractor=PdfFileExtractor(
            max_pages=settings.rag_max_pdf_pages,
            max_text_characters=settings.rag_max_document_characters,
        ),
        retriever=RagServiceReportRetriever(rag_service),
        model=ProviderRouterReportModel(provide_llm_provider()),
        checkpointer=checkpointer,
    )
    return PDFReportWorkflowService(
        workflow=workflow,
        checkpointer=checkpointer,
        run_repository=provide_workflow_run_repository(),
        work_dir=Path("output/workflows"),
        max_upload_bytes=settings.rag_max_upload_bytes,
    )


@lru_cache
def provide_mcp_manager() -> MCPToolManager:
    """Build the MCP manager from the explicit application allowlist."""

    from app.mcp.manager import MCPToolManager

    return MCPToolManager(get_settings().get_mcp_server_configs())


@lru_cache
def provide_chat_service() -> ChatService:
    from app.services.chat_service import ChatService

    return ChatService(provider=provide_llm_provider())


@lru_cache
def provide_agent_service() -> AgentService:
    from app.services.agent_service import AgentService
    from app.tools.calculator import CalculatorTool
    from app.tools.protocols import Tool
    from app.tools.registry import ToolRegistry

    mcp_manager = provide_mcp_manager()
    from app.tools.code_executor import CodeExecutorTool

    tools: list[Tool] = [CalculatorTool(), CodeExecutorTool()]
    rag_service = provide_rag_service()
    if rag_service is not None:
        from app.tools.knowledge_search import KnowledgeSearchTool

        tools.append(KnowledgeSearchTool(rag_service=rag_service))
    tools.extend(mcp_manager.list_tools())

    return AgentService(
        chat_service=provide_chat_service(),
        quota_service=provide_quota_service(),
        usage_collector=provide_usage_collector(),
        tool_registry=ToolRegistry(tools),
        granted_permissions=mcp_manager.granted_permissions(),
        prompt_registry=provide_prompt_registry(),
        agent_definition_service=provide_agent_definition_service(),
        memory_service=provide_memory_service(),
    )


@lru_cache
def provide_audit_service() -> AuditService:
    """Provide the audit log with the active storage backend."""
    from app.audit.service import (
        AuditService,
        InMemoryAuditRepository,
        PostgresAuditRepository,
    )

    settings = get_settings()
    from app.audit.service import AuditRepository

    repo: AuditRepository
    if settings.auth_storage == "postgres":
        repo = PostgresAuditRepository(provide_session_factory())
    else:
        repo = InMemoryAuditRepository()
    return AuditService(repository=repo)


@lru_cache
def provide_billing_repository() -> BillingRepository:
    """Provide the billing repository with the active storage backend."""

    settings = get_settings()
    if settings.auth_storage == "postgres":
        from app.billing.postgres_repository import PostgresBillingRepository

        repo: BillingRepository = PostgresBillingRepository(provide_session_factory())
    else:
        from app.billing.memory_repository import InMemoryBillingRepository

        repo = InMemoryBillingRepository()
    return repo


@lru_cache
def provide_plan_service() -> PlanService:
    """Provide PlanService (subscription assignment) over the billing repo."""
    from app.billing.service import PlanService

    return PlanService(repository=provide_billing_repository())


@lru_cache
def provide_entitlement_service() -> EntitlementService:
    """Provide EntitlementService (feature + resource ceilings)."""
    from app.billing.entitlement import EntitlementService

    return EntitlementService(repository=provide_billing_repository())


@lru_cache
def provide_prompt_registry() -> PromptRegistryService:
    """Provide the PromptRegistryService with appropriate storage backend."""
    from app.prompts.repository import (
        InMemoryPromptRepository,
        PostgresPromptRepository,
        PromptRepository,
    )
    from app.prompts.service import PromptRegistryService

    settings = get_settings()
    if settings.auth_storage == "postgres":
        repo: PromptRepository = PostgresPromptRepository(provide_session_factory())
    else:
        repo = InMemoryPromptRepository()
    return PromptRegistryService(repository=repo, audit=provide_audit_service())


@lru_cache
def provide_tool_registry() -> ToolRegistry:
    """Provide the single runtime ToolRegistry used by validation and tools.

    Built from the same seeds as the agent whitelist (calculator +
    code_executor + knowledge_search + MCP tools) so workflow-builder
    validation and the runtime tool surface can never drift apart. Must NOT
    call provide_agent_service() here to avoid a circular import.
    """
    from app.tools.calculator import CalculatorTool
    from app.tools.code_executor import CodeExecutorTool
    from app.tools.registry import ToolRegistry

    registry = ToolRegistry([CalculatorTool(), CodeExecutorTool()])
    rag_service = provide_rag_service()
    if rag_service is not None:
        from app.tools.knowledge_search import KnowledgeSearchTool

        registry.register(KnowledgeSearchTool(rag_service=rag_service))
    # MCP tools are also valid agent whitelist entries; register them so
    # create/update tool_names validation matches the runtime registry.
    # provide_mcp_manager() only depends on Settings, so no cycle here.
    for tool in provide_mcp_manager().list_tools():
        registry.register(tool)
    return registry


@lru_cache
def provide_agent_definition_service() -> AgentDefinitionService:
    """Provide AgentDefinitionService with appropriate storage backend."""
    from app.agent_config.repository import (
        AgentDefinitionRepository,
        InMemoryAgentDefinitionRepository,
        PostgresAgentDefinitionRepository,
    )
    from app.agent_config.service import AgentDefinitionService

    settings = get_settings()
    if settings.auth_storage == "postgres":
        repo: AgentDefinitionRepository = PostgresAgentDefinitionRepository(
            provide_session_factory()
        )
    else:
        repo = InMemoryAgentDefinitionRepository()
    return AgentDefinitionService(
        repository=repo,
        tool_registry=provide_tool_registry(),
        prompt_registry=provide_prompt_registry(),
        audit=provide_audit_service(),
        entitlement=provide_entitlement_service(),
    )


@lru_cache
def provide_prompt_comparison_repository() -> PromptComparisonRepository:
    from app.evals.prompt_comparison_repository import (
        InMemoryPromptComparisonRepository,
        PostgresPromptComparisonRepository,
    )

    if get_settings().auth_storage == "postgres":
        return PostgresPromptComparisonRepository(provide_session_factory())
    return InMemoryPromptComparisonRepository()


def provide_prompt_comparison_runner() -> PromptComparisonRunner:
    from app.evals.prompt_comparison import PromptComparisonRunner

    return PromptComparisonRunner(
        provide_agent_service(),
        provide_prompt_registry(),
        provide_prompt_comparison_repository(),
        provide_entitlement_service(),
        provide_audit_service(),
    )


@lru_cache
def provide_agent_benchmark_runner() -> AgentBenchmarkRunner:
    """Provide the AgentBenchmarkRunner backed by the real AgentService."""
    from app.evals.agent_benchmark import AgentBenchmarkRunner
    from app.evals.benchmark_repository import (
        InMemoryBenchmarkRunRepository,
        PostgresBenchmarkRunRepository,
    )

    settings = get_settings()
    from app.evals.benchmark_repository import BenchmarkRunRepository

    repo: BenchmarkRunRepository
    if settings.auth_storage == "postgres":
        repo = PostgresBenchmarkRunRepository(provide_session_factory())
    else:
        repo = InMemoryBenchmarkRunRepository()
    return AgentBenchmarkRunner(
        agent_service=provide_agent_service(),
        agent_definition_service=provide_agent_definition_service(),
        run_repository=repo,
        audit=provide_audit_service(),
    )


@lru_cache
def provide_multi_agent_compare_runner() -> MultiAgentCompareRunner:
    """Provide the M4 single vs multi-agent comparison runner."""
    from app.evals.benchmark_repository import (
        BenchmarkRunRepository,
        InMemoryBenchmarkRunRepository,
        PostgresBenchmarkRunRepository,
    )
    from app.evals.multi_agent_compare import MultiAgentCompareRunner
    from app.multi_agent.service import MultiAgentService

    settings = get_settings()
    repo: BenchmarkRunRepository
    if settings.auth_storage == "postgres":
        repo = PostgresBenchmarkRunRepository(provide_session_factory())
    else:
        repo = InMemoryBenchmarkRunRepository()
    agent_service = provide_agent_service()
    multi_agent_service = MultiAgentService(
        provide_chat_service(),
        agent_service=agent_service,
    )
    return MultiAgentCompareRunner(
        agent_service=agent_service,
        multi_agent_service=multi_agent_service,
        agent_definition_service=provide_agent_definition_service(),
        run_repository=repo,
    )


@lru_cache
def provide_workflow_builder_repositories() -> tuple[
    WorkflowRepository, BuilderWorkflowRunRepository
]:
    """Provide builder repositories (workflow + run) for the active backend."""
    from app.workflow_builder.repository import (
        InMemoryWorkflowRepository,
        InMemoryWorkflowRunRepository,
        PostgresWorkflowRepository,
        PostgresWorkflowRunRepository,
    )

    settings = get_settings()
    if settings.auth_storage == "postgres":
        session_factory = provide_session_factory()
        return PostgresWorkflowRepository(
            session_factory
        ), PostgresWorkflowRunRepository(session_factory)
    return InMemoryWorkflowRepository(), InMemoryWorkflowRunRepository()


@lru_cache
def provide_workflow_builder_engine() -> WorkflowEngine:
    """Provide the WorkflowEngine wired with the four real node executors.

    input/condition/output nodes are handled natively by the engine; the
    per-run workspace/api_key context flows to the executors through the
    ``WorkflowExecutionContext`` ContextVar (the engine's context argument
    is frozen to ``{}`` by P1 semantics).
    """
    from app.tools.code_executor import CodeExecutorTool
    from app.tools.executor import ToolExecutor
    from app.tools.models import ToolContext
    from app.workflow_builder.executors import (
        AgentNodeExecutor,
        CodeNodeExecutor,
        KnowledgeNodeExecutor,
        LlmNodeExecutor,
        ToolNodeExecutor,
    )
    from app.workflows.engine.executor import WorkflowEngine
    from app.workflows.engine.models import NodeType

    code_executor = CodeExecutorTool()

    async def _run_workflow_code(code: str) -> str:
        return await code_executor.execute(
            {"code": code},
            ToolContext(
                run_id="workflow-builder",
                step_index=0,
                request_id="workflow-builder",
                metadata={},
            ),
        )

    return WorkflowEngine(
        {
            NodeType.LLM: LlmNodeExecutor(provide_chat_service()),
            NodeType.KNOWLEDGE: KnowledgeNodeExecutor(provide_rag_service()),
            NodeType.TOOL: ToolNodeExecutor(
                ToolExecutor(
                    provide_tool_registry(),
                    granted_permissions=provide_mcp_manager().granted_permissions(),
                )
            ),
            NodeType.CODE: CodeNodeExecutor(_run_workflow_code),
            NodeType.AGENT: AgentNodeExecutor(
                provide_agent_service(),
                provide_agent_definition_service(),
            ),
        }
    )


@lru_cache
def provide_workflow_builder_service() -> WorkflowBuilderService:
    """Provide the WorkflowBuilderService with the real engine + storage."""
    from app.workflow_builder.service import WorkflowBuilderService

    workflow_repo, run_repo = provide_workflow_builder_repositories()
    return WorkflowBuilderService(
        workflow_repository=workflow_repo,
        run_repository=run_repo,
        engine=provide_workflow_builder_engine(),
        tool_registry=provide_tool_registry(),
        agent_definition_service=provide_agent_definition_service(),
        audit=provide_audit_service(),
    )


def clear_container_cache() -> None:
    """Clear all lru_cache'd provider factories across the application.

    Must be called after closing resources (embedder, provider, db)
    during lifespan shutdown to prevent a subsequent lifespan from
    reusing stale, already-closed objects.

    Clears caches in both ``app.core.container`` and
    ``app.auth.dependencies`` to ensure that services holding
    database session factories (e.g. APIKeyService in PostgreSQL
    mode) are not reused after the engine has been disposed.
    """
    from app.auth.dependencies import (
        _admin_key_hashes as auth_admin_key_hashes,
    )
    from app.auth.dependencies import (
        provide_api_key_service as auth_provide_api_key_service,
    )

    # Clear in reverse dependency order: dependents before their deps.
    provide_prompt_comparison_repository.cache_clear()
    provide_agent_benchmark_runner.cache_clear()
    provide_multi_agent_compare_runner.cache_clear()
    provide_workflow_builder_service.cache_clear()
    provide_workflow_builder_engine.cache_clear()
    provide_workflow_builder_repositories.cache_clear()
    provide_tool_registry.cache_clear()
    provide_agent_definition_service.cache_clear()
    provide_prompt_registry.cache_clear()
    provide_entitlement_service.cache_clear()
    provide_plan_service.cache_clear()
    provide_billing_repository.cache_clear()
    provide_audit_service.cache_clear()
    provide_memory_service.cache_clear()
    provide_memory_repository.cache_clear()
    provide_agent_service.cache_clear()
    provide_approval_service.cache_clear()
    provide_agent_run_record_service.cache_clear()
    provide_multi_agent_run_record_service.cache_clear()
    provide_workflow_service.cache_clear()
    provide_workflow_run_repository.cache_clear()
    provide_workflow_checkpointer.cache_clear()
    provide_mcp_manager.cache_clear()
    provide_rag_service.cache_clear()
    provide_rag_ingestion_queue.cache_clear()
    provide_rag_ingestion_service.cache_clear()
    provide_vector_store.cache_clear()
    provide_embedder.cache_clear()
    provide_chat_service.cache_clear()
    provide_quota_service.cache_clear()
    provide_rate_limit_service.cache_clear()
    provide_rate_limiter.cache_clear()
    provide_auth_ip_rate_limit_service.cache_clear()
    provide_auth_ip_rate_limiter.cache_clear()
    provide_usage_collector.cache_clear()
    provide_usage_service.cache_clear()
    provide_multi_agent_config_service.cache_clear()
    provide_usage_repository.cache_clear()
    provide_conversation_service.cache_clear()
    provide_conversation_repository.cache_clear()
    provide_session_factory.cache_clear()
    provide_llm_provider.cache_clear()
    # Auth module caches — may hold stale session factories after
    # dispose_db() in PostgreSQL mode.  Guard against None (e.g. if
    # the module was patched during testing).
    auth_provide_api_key_service_cache = getattr(
        auth_provide_api_key_service, "cache_clear", None
    )
    if auth_provide_api_key_service_cache is not None:
        auth_provide_api_key_service_cache()
    auth_admin_key_hashes_cache = getattr(auth_admin_key_hashes, "cache_clear", None)
    if auth_admin_key_hashes_cache is not None:
        auth_admin_key_hashes_cache()

    try:
        from app.api.auth import _clear_auth_service_caches

        _clear_auth_service_caches()
    except Exception:
        pass
