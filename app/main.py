import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI

from app.api.admin import router as admin_router
from app.api.admin_billing import router as admin_billing_router
from app.api.agent import router as agent_router
from app.api.agents import router as agents_router
from app.api.approvals import router as approvals_router
from app.api.auth import router as auth_router
from app.api.benchmarks import router as benchmarks_router
from app.api.billing import router as billing_router
from app.api.chat import router as chat_router
from app.api.conversations import router as conversations_router
from app.api.health import router as health_router
from app.api.memory import router as memory_router
from app.api.models import router as models_router
from app.api.multi_agent import router as multi_agent_router
from app.api.openai import router as openai_router
from app.api.prompts import router as prompts_router
from app.api.rag import router as rag_router
from app.api.runs import router as runs_router
from app.api.tasks import build_task_center
from app.api.tasks import router as tasks_router
from app.api.tools import router as tools_router
from app.api.usage import router as usage_router
from app.api.workflow_builder import router as workflow_builder_router
from app.api.workflows import router as workflows_router
from app.api.workspaces import router as workspaces_router
from app.core.container import (
    clear_container_cache,
    provide_embedder,
    provide_llm_provider,
    provide_mcp_manager,
    provide_rag_ingestion_queue,
    provide_workflow_checkpointer,
)
from app.core.exceptions import register_exception_handlers
from app.core.logging import RequestLoggingMiddleware, setup_logging
from app.core.settings import Settings, get_settings
from app.middleware.context import ContextMiddleware
from app.observability import (
    TelemetryMiddleware,
    setup_metrics,
    setup_telemetry,
    shutdown_metrics,
    shutdown_telemetry,
)

if TYPE_CHECKING:
    from app.providers.base import LLMProvider
    from app.rag.embedder import Embedder
    from app.rag.queue import RAGIngestionQueue
    from app.workflows.checkpointer import PostgresWorkflowCheckpointer

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Startup initialisation happens here (not in create_app) so the
    # application module stays free of import-time side effects.
    setup_logging(
        settings.log_level,
        log_format=settings.log_format,
        log_file=settings.log_file,
    )
    setup_telemetry(settings)
    setup_metrics(settings)

    provider: LLMProvider | None = None
    embedder: Embedder | None = None
    mcp_manager = None
    ingestion_queue: RAGIngestionQueue | None = None
    workflow_checkpointer: PostgresWorkflowCheckpointer | None = None
    approval_worker: asyncio.Task[None] | None = None
    task_center = None
    db_initialized = False

    try:
        provider = provide_llm_provider()

        if settings.rag_enabled:
            database_url = settings.database_url.get_secret_value()
            if not database_url.startswith("postgresql+asyncpg://"):
                raise ValueError(
                    "RAG_ENABLED=true requires a PostgreSQL asyncpg database_url"
                )

        if (
            settings.auth_storage == "postgres"
            or settings.conversation_storage == "postgres"
            or settings.memory_storage == "postgres"
            or settings.rag_enabled
            or settings.workflow_storage == "postgres"
        ):
            from app.db.init import init_db

            await init_db(
                settings.database_url.get_secret_value(),
                echo=settings.debug,
                include_rag=settings.rag_enabled,
            )
            db_initialized = True
            logger.info("PostgreSQL connection initialized.")

        if settings.rag_enabled:
            embedder = provide_embedder()
            if embedder is not None:
                logger.info(
                    "RAG enabled: model=%s, dimensions=%d",
                    settings.rag_embedding_model,
                    settings.rag_embedding_dimensions,
                )
            ingestion_queue = provide_rag_ingestion_queue()
            if ingestion_queue is not None:
                await ingestion_queue.start()
                logger.info("RAG ingestion worker started.")

        if settings.workflow_storage == "postgres":
            workflow_checkpointer = provide_workflow_checkpointer()
            await workflow_checkpointer.open()
            logger.info("Workflow checkpointer initialized.")

        if settings.mcp_enabled:
            mcp_manager = provide_mcp_manager()
            mcp_tools = await mcp_manager.discover_tools()
            logger.info(
                "MCP enabled: servers=%d, tools=%d",
                len(settings.get_mcp_server_configs()),
                len(mcp_tools),
            )

        await _bootstrap_keys(settings)
        task_center = build_task_center()
        await task_center.pool.start()
        app.state.task_center = task_center
        approval_worker = asyncio.create_task(_expire_approvals())
        yield
    except Exception:
        logger.exception("Application startup failed")
        raise
    finally:
        # clear_container_cache MUST always run, even if resource
        # closing is interrupted by CancelledError or other
        # BaseException.  Use a nested try/finally to guarantee it.
        cancellation: asyncio.CancelledError | None = None
        try:
            if task_center is not None:
                app.state.task_center = None
                try:
                    await task_center.pool.stop()
                except asyncio.CancelledError as exc:
                    cancellation = exc
                except Exception:
                    logger.exception("Failed to stop background tasks.")
            if approval_worker is not None:
                approval_worker.cancel()
                try:
                    await asyncio.gather(approval_worker, return_exceptions=True)
                except asyncio.CancelledError as exc:
                    cancellation = exc
            if ingestion_queue is not None:
                try:
                    await ingestion_queue.stop()
                except asyncio.CancelledError as exc:
                    cancellation = exc
                    logger.warning("RAG ingestion worker stop was cancelled.")
                except Exception:
                    logger.exception("Failed to stop RAG ingestion worker.")
            if embedder is not None:
                try:
                    await embedder.close()
                except asyncio.CancelledError as exc:
                    cancellation = exc
                    logger.warning("RAG embedder close was cancelled.")
                except Exception:
                    logger.exception("Failed to close RAG embedder.")
            if settings.rag_enabled:
                try:
                    from app.core.container import provide_vector_store

                    store = provide_vector_store()
                    close = getattr(store, "close", None)
                    if close is not None:
                        await close()
                except asyncio.CancelledError as exc:
                    cancellation = cancellation or exc
                    logger.warning("Vector store close was cancelled.")
                except Exception:
                    logger.exception("Failed to close vector store.")
            if db_initialized:
                try:
                    from app.db.init import dispose_db

                    await dispose_db()
                except asyncio.CancelledError as exc:
                    cancellation = cancellation or exc
                    logger.warning("Database disposal was cancelled.")
                except Exception:
                    logger.exception("Failed to dispose database engine.")
            if provider is not None:
                try:
                    await provider.close()
                except asyncio.CancelledError as exc:
                    cancellation = cancellation or exc
                    logger.warning("LLM provider close was cancelled.")
                except Exception:
                    logger.exception("Failed to close LLM provider.")
            if mcp_manager is not None:
                try:
                    await mcp_manager.close()
                except asyncio.CancelledError as exc:
                    cancellation = cancellation or exc
                    logger.warning("MCP manager close was cancelled.")
                except Exception:
                    logger.exception("Failed to close MCP manager.")
            if workflow_checkpointer is not None:
                try:
                    await workflow_checkpointer.close()
                except asyncio.CancelledError as exc:
                    cancellation = cancellation or exc
                    logger.warning("Workflow checkpointer close was cancelled.")
                except Exception:
                    logger.exception("Failed to close workflow checkpointer.")
        finally:
            clear_container_cache()
        shutdown_telemetry()
        shutdown_metrics()
        if cancellation is not None:
            raise cancellation


async def _expire_approvals() -> None:
    from app.core.container import provide_approval_service

    while True:
        await asyncio.sleep(30)
        try:
            await provide_approval_service().expire_due()
        except Exception:
            logger.error("Approval expiry sweep failed")


async def _bootstrap_keys(settings: Settings) -> None:
    from app.auth.dependencies import provide_api_key_service

    service = provide_api_key_service()

    raw_key = settings.initial_api_key.get_secret_value()
    if raw_key:
        await service.ensure_initial_key(raw_key, name="bootstrap-key")

    for entry in _parse_admin_keys(settings.admin_api_keys.get_secret_value()):
        await service.ensure_initial_key(entry, name=f"admin-{entry[:8]}")

    # Seed built-in prompt templates and tools
    await _bootstrap_seeds()


def _parse_admin_keys(raw: str) -> list[str]:
    if not raw:
        return []
    return [k.strip() for k in raw.split(",") if k.strip()]


async def _bootstrap_seeds() -> None:
    """Seed built-in prompt templates and tool definitions."""
    logger.info("Seeding prompt registry and tool definitions...")
    try:
        from app.core.container import (
            provide_agent_definition_service,
            provide_prompt_registry,
        )
        from app.prompts.seeds import seed_prompt_registry
        from app.tools.calculator import CalculatorTool
        from app.tools.code_executor import CodeExecutorTool
        from app.tools.knowledge_search import KnowledgeSearchTool

        registry = provide_prompt_registry()
        await seed_prompt_registry(registry)

        agent_svc = provide_agent_definition_service()
        # Export tool schemas from the tool classes so the seed and the
        # runtime registry can never drift apart.
        for tool in (CalculatorTool, CodeExecutorTool, KnowledgeSearchTool):
            await agent_svc.seed_tool(
                name=tool.name,
                description=tool.description,
                parameters_schema=dict(tool.input_schema),
                enabled_by_default=True,
                owner="builtin",
            )
        await _seed_billing_plans()
        logger.info("Seeds bootstrap complete.")
    except Exception:
        logger.error(
            "Seed bootstrap FAILED — tool/prompt surfaces fall back to in-code "
            "constants until a successful restart seeds the DB.",
            exc_info=True,
        )


async def _seed_billing_plans() -> None:
    """Idempotently seed the three built-in plans (free/pro/enterprise)."""
    from app.billing.seeds import seed_billing_plans
    from app.core.container import provide_billing_repository

    await seed_billing_plans(provide_billing_repository())


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        debug=settings.debug,
        lifespan=lifespan,
    )
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(ContextMiddleware)
    if settings.telemetry_enabled:
        app.add_middleware(TelemetryMiddleware)
    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(workspaces_router)
    app.include_router(prompts_router)
    app.include_router(agents_router)
    app.include_router(tools_router)
    app.include_router(usage_router)
    app.include_router(benchmarks_router)
    app.include_router(models_router)
    app.include_router(chat_router)
    app.include_router(conversations_router)
    app.include_router(memory_router)
    app.include_router(multi_agent_router)
    app.include_router(agent_router)
    app.include_router(approvals_router)
    app.include_router(tasks_router)
    app.include_router(openai_router)
    app.include_router(rag_router)
    app.include_router(runs_router)
    app.include_router(workflows_router)
    app.include_router(workflow_builder_router)
    app.include_router(billing_router)
    app.include_router(admin_router)
    app.include_router(admin_billing_router)
    return app


app = create_app()
