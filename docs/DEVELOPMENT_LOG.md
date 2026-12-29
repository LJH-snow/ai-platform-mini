# 开发日志（Sprint Log）

本文件是 `README.md` 的配套开发日志，记录每个 Sprint 的交付内容、学习总结与
Code Review 沉淀。README 只保留面向使用者/面试官的当前能力概览；历史演进细节
统一归档在这里。

> 从 Sprint 1 到当前最新 Sprint 的逐条记录与「学习总结」均保留，供 Code Review
> 与面试复盘使用。

## Sprint log

### Sprint 1 (Day 1–3)

- FastAPI scaffold with health check and Ollama chat endpoint
- Pydantic schemas (`ChatRequest`, `ChatResponse`, `ChatMessage`)
- Service layer (`OllamaService`) with dependency injection via `Depends`
- API versioned under `/api/v1`
- Full test suite (6 tests) + ruff + mypy green
- Code Review flow established; deferred optimizations documented in AGENTS.md

### Sprint 1 (Day 4)

- Configuration management: `config.py` → `settings.py` with pydantic-settings + `.env`
- Structured logging: `RequestLoggingMiddleware` + `setup_logging()` in core layer
- `@lru_cache` on `get_settings()` to avoid re-reading `.env` per request
- `.env.example` committed; `.env` gitignored for secret safety

### Sprint 1 (Day 5)

- Global exception handlers: `register_exception_handlers()` with `@app.exception_handler`
- Standard error response: `ErrorCode` (StrEnum) + `ErrorResponse` (Pydantic) in `schemas/error.py`
- Request ID middleware: `X-Request-ID` header support, auto-generates full UUID4 hex
- Router simplified: removed try/except, exceptions handled globally
- Logging middleware: 500 errors also logged with traceback via try/except/raise
- Middleware order verified: RequestId → Logging → Router

### Sprint 2 (Day 1)

- Models API: `GET /api/v1/models` listing available LLM models
- Protocol translation: Ollama `/api/tags` → unified `ModelsResponse` format
- `ModelInfo` schema with `object="model"` for future OpenAI compatibility
- `list_models()` + `_get_json()` in OllamaService
- Warning log for skipped non-dict model entries

### Sprint 2 (Day 2)

- Extract HTTP logic from Service to Provider Layer (`app/providers/`)
- OllamaProvider: pure HTTP + error handling, no business logic
- ChatService/ModelService: own payload construction, response parsing, schema building
- Add `ProviderChatResult`/`ProviderModelEntry` dataclasses (frozen) replacing magic-string dicts
- Move exceptions to `app/exceptions/ollama.py`, removing Provider→Service reverse dependency
- Unify `_request()` method replacing `_get_json/_post_json`

### Sprint 2 (Day 3)

- Add `LLMProvider` Protocol defining Provider interface (chat, list_models, default_model)
- Add `MockProvider` for architecture validation — zero HTTP, zero Service changes
- Add `get_llm_provider()` factory with `LLM_PROVIDER` env switch (ollama/mock)
- Service layer depends on abstraction (Protocol), not concrete OllamaProvider
- Dependency Inversion: high-level modules depend on abstractions, not implementations

### Sprint 2 (Day 4)

- OpenAI-compatible API: `POST /v1/chat/completions`
- Bidirectional protocol translation: OpenAI Request ⇄ ChatRequest ⇄ ChatResponse ⇄ OpenAI Response
- OpenAIService wraps ChatService — protocol layer separated from business layer
- `model` in response uses actual provider model (not request model name)
- `created` parsed from Ollama `created_at` ISO8601 timestamp
- `stream=true` returns 501 (Streaming support coming in Day 5)

### Sprint 2 (Day 5)

- OpenAI-compatible streaming (SSE): `POST /v1/chat/completions?stream=true`
- Provider layer: OllamaProvider.chat_stream() yielding NDJSON chunks, MockProvider.chat_stream() yielding tokens
- ChatService.chat_stream(): async generator converting Provider chunks → ProviderChatResult
- OpenAIService.chat_completions_stream(): ProviderChatResult → OpenAI SSE format (role chunk → content chunks → [DONE])
- Stream chunk schemas: OpenAIStreamDelta, OpenAIStreamChoice, OpenAIStreamChunk
- Router: stream=true returns StreamingResponse with text/event-stream
- _parse_stream_chunk: lenient parsing (invalid chunks skipped with None), distinct from strict _parse_chat_response

### Sprint 2 (Day 6)

- Dependency Injection refactor: FastAPI `Depends()` manages Service/Provider lifecycle
- Provider Container (`app/core/container.py`): `provide_llm_provider()` with `@lru_cache` singleton
- Provider Factory: `create_llm_provider()` with clear semantics, unsupported provider raises ValueError
- ChatService/ModelService/OpenAIService: factory functions use `Depends(provide_llm_provider)` injection
- OllamaProvider: owns shared `httpx.AsyncClient` (connection reuse), `close()` for graceful shutdown
- FastAPI lifespan: calls `provider.close()` on shutdown
- LLMProvider Protocol: added `close()` method
- Readiness probe: `GET /api/v1/ready` — checks downstream availability, returns 503 on failure
- Bugfix: temperature/max_tokens now passed through ChatRequest → Ollama options (`num_predict`)
- Bugfix: stream first chunk uses `result.model` (actual provider model, not request model)
- Bugfix: OllamaProvider stream catches `httpx.HTTPStatusError`
- Bugfix: SSE response includes `Cache-Control: no-cache` and `Connection: keep-alive`
- Bugfix: `OpenAIChatRequest.model` defaults to `None` (provider decides default model)

### Sprint 2 (Day 7)

- Test suite: 25 tests covering ChatService, OpenAIService, Provider Factory, Exception Handlers, and API endpoints
- Async tests with pytest-asyncio (`asyncio_mode=auto`)
- MockProvider-based integration tests (no Ollama dependency)
- Provider factory tests: mock/ollama switch, unsupported provider ValueError, singleton guarantee
- Exception handler tests: ProviderUnavailable→502, ProviderError→502, ModelNotFound→404, validation→422
- Parameter validation: temperature `ge=0, le=2`, max_tokens `gt=0, le=32768`
- Exception hierarchy refactor: `AppError → ProviderError → ProviderUnavailableError/ModelNotFoundError/ProviderRequestError`
- Ollama exceptions inherit Provider base classes (multi-inheritance for catchability)
- ErrorCode: `OLLAMA_ERROR` → `PROVIDER_ERROR` (provider-agnostic)
- Stream fallback: if Provider yields zero tokens, emit role+finish chunk before [DONE]
- ChatService.default_model property for stream fallback model name
- OpenAPI descriptions on all endpoints
- Docker: Dockerfile + docker-compose (app + Ollama) + .dockerignore

### Sprint 3 (Day 1)

- API Key authentication: `Authorization: Bearer sk-xxx` on all LLM endpoints
- `app/auth/` module: models (APIKey dataclass), service (APIKeyService), dependencies (require_api_key)
- API keys configured via `API_KEYS` env var (format: `sk-xxx:name,sk-yyy:name2`)
- `AUTH_ENABLED` env var: set `false` to disable auth (development mode)
- health/ready endpoints exempt from auth
- `AuthenticationError(AppError)` → 401 + `WWW-Authenticate: Bearer`
- `ErrorCode.AUTHENTICATION_ERROR`
- `APIKeyService.validate()` raises `AuthenticationError` (unified exception hierarchy)
- Tests: no key → 401, wrong key → 401, valid key → pass, no keys configured → 401 (fail-closed), auth disabled → pass, health/ready bypass

### Sprint 3 (Day 2)

- Token usage tracking: `ProviderChatResult` now includes `prompt_tokens`/`completion_tokens`
- ChatService parses Ollama `prompt_eval_count`/`eval_count` → token fields
- ChatResponse schema: added `prompt_tokens`/`completion_tokens`
- OpenAI response `usage` now populated with real token counts from provider
- `app/usage/` module: models (UsageRecord, UsageSummary), service (UsageService), middleware (UsageMiddleware)
- UsageMiddleware records request_id, model, tokens, latency_ms, api_key_name per request
- UsageService keeps last 1000 records in memory, aggregates by model
- `GET /api/v1/usage` endpoint returns aggregated usage statistics (requires auth)
- Router layer writes `request.state.usage_data` and `request.state.api_key_name` for middleware

### Sprint 3 (Day 3)

- API Key management: Admin CRUD for creating, listing, and revoking keys
- `POST /admin/api-keys` — create key, raw_key returned only once
- `GET /admin/api-keys` — list keys, returns `APIKeyMetadata` (no key_hash exposed)
- `DELETE /admin/api-keys/{key_hash_prefix}` — revoke key (soft delete, status → "revoked")
- Admin authentication: `ADMIN_API_KEYS` env var, `require_admin_key` dependency
- `require_admin_rate_limit` — admin-specific rate limiting, no double auth validation
- Bootstrap: `INITIAL_API_KEY` and `ADMIN_API_KEYS` auto-registered on startup via `ensure_initial_key()`
- PostgreSQL upsert: `ON CONFLICT DO NOTHING` for concurrent-safe bootstrap
- Prefix query safety: 8-char lowercase hex validation, conflict detection on multiple matches
- Error responses: `ValidationError→422`, `ConflictError→409`, `AuthorizationError→403`, `AuthenticationError→401`
- Docker Compose: `INITIAL_API_KEY` and `ADMIN_API_KEYS` required via `${VAR:?message}`
- `APIKeyMetadata` public model with `key_hash_prefix` (never full hash)
- `APIKeyRecord` audit record retained after revoke (status tracking)
- 6 PostgreSQL integration tests (testcontainers, `INTEGRATION_TEST=1`)

### Sprint 3 (Day 4)

- Unified error protocol: `ValidationError(422)`, `ConflictError(409)` use `ErrorResponse` with `code` + `request_id`
- Prefix validation consolidated into Service layer (`find_hash_by_prefix` raises domain exceptions)
- Admin route simplified: no redundant regex validation, relies on Service exceptions
- PostgreSQL integration test suite: create, find, ensure_key idempotency, revoke, prefix query, touch_last_used
- `testcontainers` integration for real PostgreSQL verification
- Configuration documentation in `.env.example` and README

### Sprint 4 (Day 1)

- Usage persistence: `UsageRepository` Protocol + `InMemoryUsageRepository` + `PostgresUsageRepository`
- `DailyUsageTable` with `ON CONFLICT DO UPDATE` upsert (unique constraint on api_key_hash, usage_date, model)
- `UsageService` refactored to accept `UsageRepository`, all methods now async
- `UsageCollector.record_chat()` / `record_stream()` now async (await service.record)
- Token quota: `QuotaConfig` (daily_token_limit, monthly_token_limit, default_reserve_tokens)
- Independent `quota_reservations` table tracks active reservations separately from persisted `DailyUsageTable` usage
- `QuotaService.reserve()`: atomic pre-check + token reservation before LLM calls in Chat/OpenAI routes
- `QuotaService.settle()`: removes a reservation only after actual usage is persisted
- `QuotaExceededError` with computed `retry_after`: daily → seconds until next UTC day, monthly → seconds until next month
- Chat/OpenAI routes: Auth → RateLimit → route-level reservation before LLM call
- `QUOTA_DAILY_TOKENS` / `QUOTA_MONTHLY_TOKENS` settings with `Field(ge=0)` validation
- InMemory `_daily` cleanup: prunes entries older than 90 days
- Usage query API: `GET /admin/usage/daily`, `GET /admin/usage/monthly` (admin only)

### Sprint 4 (Day 2)

- Shared `UsageRepository` singleton prevents memory-mode quota from losing persisted usage.
- PostgreSQL reservation creation uses a same-API-key transaction advisory lock; CI runs its Testcontainers integration suite with `INTEGRATION_TEST=1`.
- `ReservationLifecycle` renews reservations for native Chat, OpenAI non-streaming, and OpenAI streaming calls; renewal failure cancels the active operation and returns a 503 `QUOTA_UNAVAILABLE` error where an HTTP response is still possible.
- Streaming usage is persisted before settling; client disconnects and renewal failures explicitly release the reservation.
- Quota reservations include a conservative prompt-token estimate plus maximum completion tokens, and repositories report the exact daily or monthly limit that rejected a request.
- Settled reservations are deleted, authenticated usage summaries are isolated by API key, and admin month parameters require canonical `YYYY-MM` values.
- Request cancellation propagates to the active provider operation, while streaming model and token state is saved before yielding the final provider result.

### Sprint 4 学习总结

配额预留口径必须覆盖输入与最大输出，否则并发请求仍可突破按总 token 计费的限制。累计用量与在途预留应分开存储，但必须共享同一按 API Key 隔离的用量视图。异步生成器可能在 `yield` 后被调用方关闭，因此结算所需状态必须在交出结果前保存。将续租、取消、结算和释放集中在生命周期对象后，所有调用路径可以采用同一一致性规则。并发、事务和流式收尾逻辑需要通过真实 PostgreSQL 与服务层消费测试持续验证。

### Sprint 5

- 结构化日志：`dictConfig` + JSON Formatter，`RequestLogger` adapter 注入 `request_id`、`latency_ms`、`status_code` 为独立字段
- 敏感信息保护：`api_keys`、`admin_api_keys`、`initial_api_key`、`database_url` 迁移为 `SecretStr`，所有调用点适配 `.get_secret_value()`
- 生命周期加固：provider 在 try 块内赋值，`db_initialized` flag 守卫关闭顺序，启动失败正确回滚
- Readiness 多资源检查：provider ping + PostgreSQL `SELECT 1`，返回 `{"status":"ready","checks":{"provider":"ok","database":"ok"}}`
- 内存泄漏修复：`MemorySlidingWindowLimiter._queues` 旧 key 自然耗尽后删除条目；`APIKeyService._touch_cache` revoke 后清理
- UsageCollector DI 统一：`provide_usage_collector()` 注入，消除 `chat.py` 中内联 `UsageCollector(usage_service)` 构造
- `import time` 提升到模块级
- 测试：新增 3 个 readiness probe 测试（provider OK / provider 失败 / memory 模式无 DB 检查）

### Sprint 5 学习总结

敏感配置使用 `SecretStr` 的代价是调用点需要适配 `.get_secret_value()`，但相比手写 `mask_secret` 函数的"依赖人记得调用"模式，编译器/类型检查器强制保护更可靠。结构化日志的价值不在于 JSON 格式本身，而在于让 `latency_ms`、`status_code` 成为独立可查询字段——这要求在 middleware 中使用 `extra={}` 而非字符串拼接。内存泄漏的修复陷阱在于：简单的 `del` 方案可能因为保留本地引用而导致新请求拿到全新计数器，正确做法是用 `is_new` 标志区分两条路径。

### Sprint 6

- Request ID 使用完整 UUID4 hex，避免大规模跨实例日志聚合中的实际碰撞风险
- Token usage 解析显式拒绝布尔值，避免 Python `bool` 是 `int` 子类带来的错误计数
- Ollama 流式响应将非 JSON 行按流汇总为单条 warning，仅记录模型、数量和最大行长度
- 新增回归测试，覆盖完整 UUID4、公开 token 解析路径、日志限量和敏感内容保护

### Sprint 6 学习总结

防御性类型检查需要考虑 Python 类型继承关系，而不能只依赖直观语义。流式协议中的坏行可以跳过，但诊断日志必须同时控制敏感内容和放大风险。跨实例追踪标识符应按系统生命周期内的累计请求量评估碰撞概率，而不是只看单实例流量。

### Sprint 7.1

- 新增 OpenAIProvider，支持非流式 Chat Completions、SSE 流式响应和模型列表
- OpenAI API Key 使用 `SecretStr`，共享 `httpx.AsyncClient` 负责连接复用和生命周期关闭
- 新增 OpenAI 类型化异常，区分网络故障、模型不存在、HTTP 请求错误和协议错误
- 流式解析使用显式终止状态，严格限制 terminal、usage-only、`[DONE]` 和 EOF 的顺序
- 所有 usage token 字段统一执行非负整数校验，并按字段合并跨帧部分统计
- Sprint 7.1 保持现有 DI、路由和公开 API 不变，ProviderRouter 将在 Sprint 7.2 实现

### Sprint 7.1 学习总结

OpenAI SSE 转换不仅需要字段映射，还需要状态机验证终止帧与 usage-only 帧的顺序。统一校验 token 字段可以阻止负数、布尔值和显式 `null` 污染用量与配额统计。部分 usage 必须逐字段合并，避免后续帧的字段缺失清除已有计数。将文本边界和类型化异常收敛在 Provider 层，可以让上游协议错误在进入业务层前被明确识别。

### Sprint 7.2

- 新增 ProviderRouter，默认模型优先使用 Ollama，其余 `gpt-*` 模型路由至 OpenAI
- Factory 在 Ollama 模式下创建 Router，现有 FastAPI DI 无需改动即可获得多 Provider 路由
- Router 实现完整 `LLMProvider` Protocol，非流式和流式请求都保持原始 payload
- Models 与 Readiness 继续使用默认 Provider，避免未配置 OpenAI 时影响默认 Ollama 部署
- Router 生命周期在异常或取消时仍会关闭全部唯一 Provider，并通过异常组保留多项关闭失败
- 新增默认模型优先级、路由、Factory、Protocol、取消和多关闭失败回归测试

### Sprint 7.2 学习总结

将路由实现为 `LLMProvider` 可以在不修改 Service 和端点的情况下接入多模型选择。默认模型的精确匹配必须优先于名称前缀，避免本地模型名触发意外外部请求。生命周期聚合对象必须在异常或取消时继续清理全部资源，并保留所有关闭故障。通过 Factory 返回 Router，现有缓存和 FastAPI 依赖注入边界可以保持稳定。

### Sprint 7.3

- 新增 `app/adapters/openai_adapter.py`，将请求转换和非流式响应转换从 `OpenAIService` 提取到无状态 `OpenAIAdapter`
- Adapter 不持有运行时依赖：`completion_id` 和 `fallback_created` 由 Service 生成并显式传入
- `OpenAIService` 通过构造函数注入 Adapter，`get_openai_service()` 负责创建和注入
- 流式 SSE 组装和上游 `OpenAIProvider` 状态机保持原位，不在本次提取范围内
- 新增 18 个 Adapter 单元测试，覆盖请求映射、响应映射、usage 边界和时间解析
- 增强流式回归测试：完整 SSE 帧序列验证、公共字段一致性、空流 fallback
- 增强 history 顺序测试：多前置消息断言完整 role/content 顺序
- 三轮 Code Review 发现并修正了时间戳语义变更和取消信号泄漏问题

### Sprint 7.3 学习总结

纯职责提取必须严格保持既有行为，即使是"改进"也应拆分为独立 Sprint。本次最初将 naive `created_at` 强制解释为 UTC，改变了非 UTC 部署环境的公开 API 输出，违反了"重构不改变行为"原则。`BaseExceptionGroup` 在混合 `CancelledError` 时不会降级为 `ExceptionGroup`，lifespan 的 `except Exception` 无法捕获——但用 `except BaseException` 修复会吞掉取消信号，破坏编排平台的取消传播语义。正确的做法是保持 `except Exception`，将 `BaseExceptionGroup` 泄漏问题留给专门的生命周期修复 Sprint。

### Sprint 7.4

- 修复 `ProviderRouter.close()` 的 `BaseExceptionGroup` 泄漏：Provider 内部 `CancelledError` 包装为 `RuntimeError`，确保所有非外部取消异常都是 `Exception` 子类
- 区分外部取消和 Provider 内部取消：通过 `current_task().cancelling() > 0` 检测外部取消，保存原始 `CancelledError` 并在所有 Provider 关闭后重新抛出
- 外部取消信号继续传播到 Uvicorn/编排平台，不被 `except Exception` 吞掉
- Provider 内部取消与普通关闭异常并存时，外部取消优先传播，其他异常记入日志
- 新增外部取消回归测试：真实 `task.cancel()` 场景验证取消传播和 Provider 全部关闭
- 新增双 CancelledError Provider 测试、重复关闭测试、lifespan 捕获 ExceptionGroup 回归测试

### Sprint 7.4 学习总结

`asyncio.CancelledError` 既是 Provider 可能主动抛出的异常，也是外部任务取消的信号，两种来源不能无差别处理。`current_task().cancelling()` 是 Python 3.11+ 提供的可靠方式区分当前任务是否正在被外部取消。资源清理代码必须尝试关闭所有组件，但外部取消应优先传播，其他关闭异常至少通过日志保留。`BaseExceptionGroup` 在全部子异常都是 `Exception` 时自动降级为 `ExceptionGroup`，混合 `CancelledError` 时则不会降级——包装为 `RuntimeError` 可以避免类型泄漏。

### Sprint 7.5

- RAG MVP：检索增强生成端点 `POST /api/v1/chat/rag`
- `app/rag/` 模块：OllamaEmbedder（调用 Ollama `/api/embed`）、PgVectorStore（pgvector 余弦距离检索）、Chunker（固定窗口 + 重叠切分）、RAGService（两阶段 prepare/answer）
- 相似度阈值 `RAG_MAX_DISTANCE`：过滤余弦距离超过阈值的检索结果，区分空知识库（`KnowledgeBaseEmptyError`）与全部不相关（`NoRelevantContextError`）
- 上下文注入使用随机 UUID 边界标记 + 内容净化，防止恶意文档伪造边界或注入指令
- 配置上限：`RAG_TOP_K ≤ 50`、`RAG_MAX_CONTEXT_CHARS ≤ 100000`、`RAG_MAX_DISTANCE ≤ 2.0`
- `scripts/ingest.py`：离线文档摄入脚本，支持 SHA-256 去重、同路径文档替代、事务级 advisory lock
- 数据库模型：`rag_documents`（文档元信息）+ `rag_document_chunks`（分块 + pgvector embedding 列）
- RAG 路由：认证→限流→RAG 服务→配额预占→LLM 调用→结算，配额估算包含 RAG 上下文 token
- `RAG_ENABLED=false` 时 RAG 端点返回 503，不暴露给未认证调用者

### Sprint 7.5 学习总结

RAG 两阶段设计（prepare/answer）将检索与生成解耦，允许在配额预占前获得完整的 token 估算——包括注入的上下文。余弦距离阈值需要区分两种"无结果"语义：知识库为空 vs 全部不相关，否则调用方无法判断是应该补充文档还是调整查询。pgvector 检索不应在 SQL 层硬编码距离上限，应返回原始距离交给服务层按配置阈值过滤，否则阈值变更需要同时修改应用代码和 SQL 查询。

### Sprint 8

- 新增 `app/agents/` 领域层：`AgentState`、`AgentDecision`、`AgentStep`、`AgentEvent`、`AgentRunResult` 及 `AgentModel`/`AgentTool` Protocol
- 实现独立于 FastAPI 的有界 Agent Runtime：模型决策、Tool 调用、结果回填和多步循环
- 支持 `max_steps`、deadline/timeout、外部取消和 provider-reported Token budget；未知 Token 用量不会被伪装成 0
- 新增 `POST /api/v1/agent/runs`，通过 `AgentService` 复用现有 ChatService、鉴权、限流、Quota、Usage 和统一异常边界
- API 只返回步骤和事件安全摘要，不暴露原始工具参数、原始工具输出或 Provider 原始响应
- 本 Sprint 不声称已经完成通用 Tool Registry、RAG Tool、MCP、Memory、Multi-Agent、Agent SSE 或前端 Agent UI

### Sprint 8 学习总结

Agent Runtime 不应直接依赖 FastAPI 或具体模型客户端，而应通过 `AgentModel` 和 `AgentTool` Protocol 保持领域层可独立测试。应用层适配现有 `ChatService` 时，模型输出采用受限 JSON 决策协议，解析失败必须进入受控失败路径。Token 用量缺失时保留 `None` 并显式标记估算状态，避免把未知数据误报为精确统计。最大步数、deadline、取消和工具输出边界共同保证 Agent 不会以不可观测的无限循环运行。

### Sprint 9

- 新增 `app/tools/`，建立 `Tool` Protocol、`ToolDescriptor`、`ToolRegistry` 和 `ToolExecutor`。
- `ToolRegistry` 负责工具注册、重名拒绝、查询和稳定的模型函数 Schema 导出。
- `ToolExecutor` 在工具实现前执行对象 Schema 校验，并统一处理超时、普通异常、未知工具和输出截断。
- `AgentService` 默认只注册低风险 `calculator`，`AgentRuntime` 支持 `ToolExecutor` 注入，同时保留 Sprint 8 的 Mapping 工具兼容路径。
- `calculator` 使用 AST 白名单实现 `+ - * / % **`，不提供任意文件、网络、Shell、MCP 或 RAG Tool。

### Sprint 9 学习总结

Tool Registry 解决“有哪些工具”，Tool Executor 解决“能否安全执行”，Agent Runtime 继续负责 Run/Step 循环，三者分工比把所有逻辑塞进 Chat API 更容易测试和演进。参数 Schema 必须在工具实现前校验，异常和输出也要经过统一边界，避免把内部细节直接暴露给模型。Calculator 使用 AST 白名单而不是 `eval()`，在保留演示价值的同时把执行面控制在低风险范围内。通过保留原有 Mapping 工具注入路径，本 Sprint 可以增量引入治理能力而不破坏 Sprint 8 Runtime。

> [Sprint 9 Tool System 设计说明](docs/superpowers/specs/2026-08-04-tool-system-design.md)

### Sprint 10

- 新增 `KnowledgeSearchTool`，通过现有 `ToolRegistry`/`ToolExecutor` 接入 Agent Runtime。
- Tool 只调用 `RAGService.prepare`，不直接依赖 Agent Runtime，也不重复实现 embedding、pgvector 检索、距离过滤或上下文截断。
- `PreparedRAGRequest` 新增结构化 `RAGReference`，向 Agent 返回实际纳入上下文的内容、文档/分块来源、距离和不可信内容提示。
- 空知识库、无相关上下文、RAG 存储不可用和 embedding 失败映射为稳定错误码，未知异常仍由 ToolExecutor 安全归一化。
- 容器仅在 RAG 服务可用时注册 `knowledge_search`；RAG 关闭时 Agent 继续保持 `calculator` 默认能力。
- 新增普通 Agent + Knowledge Search 集成测试，并保留 `/api/v1/chat/rag` 兼容链路。

### Sprint 11（MCP foundation 已完成，生产化切片待后续）

本轮完成 MCP foundation 的最小验收闭环：

- 增加基于 stdio 的 JSON-RPC MCP Client，支持 initialize、tools/list 和 tools/call；
- 增加 `MCPToolManager`，负责 Server 生命周期、工具发现、allowlist 和不可用 Server 隔离；
- 增加 `MCPToolAdapter`，将 MCP Tool 映射为现有内部 Tool Protocol；
- 默认通过 `mcp:server:<server_name>` 权限拒绝未授权调用；应用容器仅向 Agent runtime 授予已发现 Server 的服务端权限；
- 真实 stdio 工具必须声明只读/破坏性风险元数据，未知风险 fail-closed；重复工具名会隔离对应 Server；
- 已覆盖 fake client、不可用 Server、权限边界、真实子进程协议和 Agent 端到端调用测试。

本轮已完成受控 Settings 配置、FastAPI lifespan 接入、只读 MCP Agent 调用链、MCP Server 生命周期健康/就绪边界，以及发现完成后的运行时失败归一化测试。`/api/v1/health` 保持原有语义，`/api/v1/ready` 复用 MCP Manager 的就绪状态，并新增 `/api/v1/health/mcp`；测试 fixture 不依赖外网或第三方 MCP SDK，也没有注册到生产默认配置。当前仍未承诺 HTTP/SSE、重连、主动远端探活、生产部署、指标和追踪等能力，这些属于后续生产化切片。

#### Sprint 11 当前切片学习总结

MCP foundation 的关键是把外部协议限制在 Client 和 Adapter 边界内，Agent Runtime 继续只依赖内部 Tool Protocol。健康边界复用 Manager 生命周期状态，既能表达启动失败、部分 Server 可用和关闭状态，也不在本 Sprint 引入主动探活或重连。通过不依赖外网的 stdio fixture 验证运行时断线和单 Tool 失败归一化，确认失败不会污染其他工具或应用关闭流程；生产化仍需补充真实部署、探活、观测和恢复策略。

### Sprint 10 学习总结

RAG Tool 化的关键不是复制一套检索代码，而是把现有 `RAGService.prepare` 作为唯一检索入口，再通过结构化引用把结果交给 Agent。将来源、距离和清洗后的内容一起返回，既便于模型使用，也为后续引用展示和评测保留证据。容器根据 RAG 能力是否可用动态注册工具，使功能开关不会改变默认 Agent 的安全边界。通过区分可预期的知识库、存储和 embedding 错误与未知异常，Tool 层可以给模型稳定反馈，同时避免暴露内部实现细节。

> [Sprint 10 RAG Tool 化设计说明](docs/superpowers/specs/2026-08-04-rag-tool-design.md)

### Run Trace Foundation（当前切片）

本切片新增 `app/runs/`，基于现有 `AgentEvent` 和 `AgentRunResult` 生成安全的 Run Trace，当前仅支持**单 run 的脱敏内存 Recorder**以及 JSONL 导出/读取。Trace 会保留 run_id、可选 request_id/model、状态、停止原因、token usage、步数、工具摘要、耗时和经过截断的错误/消息摘要；默认不保存完整 prompt、API key、原始 tool arguments、完整 tool output、RAG 原文或 MCP 原文。

`AgentService` 的 Recorder 注入边界是可选的 `recorder_factory`：工厂必须为每次 `runtime.run()` 返回新的单 run Recorder；未配置时保持原有 Agent 行为。单个 `InMemoryRunTraceRecorder` 不得跨 run 复用，同一个 `AgentRuntime` 并发执行多个 run 时应使用 `recorder_factory` 隔离各自 trace，避免 request_id、事件和终态互相污染。

当前切片已覆盖直接回答、工具成功/失败、max steps、timeout/cancel、model error、Recorder 异常隔离、脱敏截断、JSONL round-trip 以及并发 request_id 隔离测试。后续 Sprint 13 的 PostgreSQL 持久化、SSE 推送和公开查询 API 均未实现，本切片也不提供这些能力。

#### Run Trace Foundation 学习总结

Run Trace 应该从 Runtime 已有事件和终态结果派生，而不是复制一套 Agent Loop。单 run Recorder 加上显式 `recorder_factory` 边界，可以在保持简单的同时避免并发状态污染。脱敏和截断必须位于记录边界，默认不保存 prompt、工具参数和外部检索原文。持久化、实时推送和查询接口应作为后续 Sprint 的独立能力演进。

### 阶段 5 / Agent Console 收口与阶段 6 浏览器验收

- 完成键盘可访问性、单独低频 live region、非颜色状态表达、Step/Tool/RAG disclosure、Request ID/Run ID 复制反馈、Chat/Agent 错误恢复和旧 Run 隔离。
- 阶段 6 初始前端五项门禁通过：format、lint、typecheck、7 个测试文件中的 79 个测试和 build；后续收口扩展为 13 个测试文件、141 个测试；真实浏览器已通过开发期 Vite proxy 验证 Agent `answer_delta` 增量、实时 Trace、calculator 两步真实 Tool Call、停止等待后的“后端终态未知”、offline 后 `connection_lost`、恢复网络后的重试成功，以及 `Shift+Enter` 多行和 `Ctrl+Enter` 运行。
- 真实浏览器已验证 320/375/768/1024/1440 五档无横向溢出，并核对 Agent 模式展示。`npm run a11y:smoke` 使用真实 Chromium、Vite proxy 和真实后端 Agent/RAG 路径通过：初始空态与真实 Agent/RAG 状态 axe `violations=0`；初始空态有 1 个 `incomplete` color-contrast（`.emptyIcon` 内容过短无法判断），不是 violation，也不能写成 axe 完全无 incomplete。4 个 disclosure 的 `aria-expanded`/`aria-controls`/`hidden` 关系、Space 后焦点保持、live region 非逐字播报和 320px 无横向溢出通过。Ollama 已安装 `nomic-embed-text`，真实调用 `/api/embed` 返回 1 个 768 维向量；PostgreSQL/pgvector 空库的 Agent SSE 路径已观察到 `RAG loading` → `knowledge_base_empty` → `run_completed`。随后使用仓库已有 `docs/superpowers/specs/2026-08-04-agent-runtime-design.md` 真实 ingest 53 个 chunks，浏览器真实来源路径显示 `success_with_sources` 和 5 条真实来源，公开字段为 `document_id`、`chunk_id`、`chunk_index`、`distance`、`content` 的安全投影；该次 UI Run 后续因 `token_budget_exceeded` 停止。另一次直接真实 SSE 请求使用 `token_budget=8192`、`max_steps=3`，收到 `rag_started`、`tool_completed`（`success_with_sources`，5 条 refs）、多个真实 `answer_delta`，并以唯一 `run_timed_out`（`deadline_exceeded`）终止，因此不能把该次请求记录为 `run_completed`。当前默认 `RAG_ENABLED=false`；以上 RAG 浏览器验证使用显式启用的真实本地依赖，不能将测试或安全投影写成伪造来源。完整 VoiceOver/NVDA/Orca 仍未验证，浏览器 DOM、键盘、ARIA、live region 和五档响应式已验证。
- 保留阶段 2—5 的 Chat SSE、同步 Agent Trace、Tool 状态和 RAG 来源契约；阶段 6 已实现 Agent SSE、实时 Trace 和实时 RAG 状态投影，持久化查询和回答内精确引用仍未实现。

#### 阶段 5 学习总结

本阶段确认可访问性状态应与视觉增量渲染分离，避免 SSE 内容更新造成过度播报；真实浏览器验证也必须覆盖代理、断连、重试和停止等待等状态边界。开发期 Vite proxy 让浏览器能够在不把 key 注入 bundle 的前提下观察真实 `answer_delta`、Trace 和 Tool Call；RAG 已通过真实 embedding、空库查询、53 个 chunks ingest、5 条安全来源和真实超时终止路径验证。成功来源那次 UI Run 因 `token_budget_exceeded` 停止，直接 SSE 验证则以唯一 `run_timed_out(deadline_exceeded)` 终止，不能改写为成功完成。浏览器 DOM、键盘、ARIA、live region 和五档响应式已验证，但完整屏幕阅读器仍受环境限制未完成；阶段 7 未进入，当前等待人工 Code Review。

### 阶段 6 Review 修复收口（待人工 Code Review）

- 将 Agent SSE 的“仍在执行”状态与最后展示事件状态分离，`tool_completed`/`tool_failed` 后不会误启用输入或覆盖活动请求。
- 每次新的 Agent Run 都重置流式 reducer，保证 sequence、terminal、run_id、回答和 Trace 不跨 Run 污染。
- Run 启动后发生 prompt quota 扩展或 reservation 续期失败时，Runtime、Service 和 SSE 统一以唯一 `run_failed` 终态收口；setup failure 只保留给 Run 尚未启动的初始化失败。
- Agent SSE producer 发生未预期异常时，根据是否已观察到 `run_started` 选择 `stream_setup_failed` 或合成唯一 `run_failed`，避免已启动 Run 被错误伪装成 setup error。
- Agent SSE 显式把 `X-RateLimit-Limit`、`X-RateLimit-Remaining` 和 `X-RateLimit-Reset` 传入实际的 `StreamingResponse`。
- 第三轮阶段 6 修复后的基线为后端 478 passed、28 skipped，前端 7 个测试文件 83 passed；后续 RAG preset、预算和布局收口后，前端测试扩展为 13 个文件、141 个测试，另有 1 个既有 Starlette/httpx 弃用警告。

#### 阶段 6 Review 修复学习总结

这轮修复确认了 SSE 的生命周期真相不能由最后一个展示事件推导，必须单独维护流是否仍在执行。流式 reducer 的 terminal 状态属于单个 Run，下一次执行前必须显式初始化，而不能依赖上次终态自然覆盖。配额续期失败通过带有领域异常标记的任务取消传递给 Runtime，并由 Service 统一记录用量、释放 reservation 和输出唯一失败终态，同时保留普通 Chat SSE 的既有异常语义。实际响应 Header 必须写入最终返回的 `StreamingResponse`，不能只修改 FastAPI 注入的临时 `Response`。此外，SSE producer 的异常分类必须依赖已观察到的生命周期事件，而不能仅依赖是否已经观察到终止事件。

### 管理员后台与 HR RAG 演示

当前前后端已支持管理员控制台：管理员登录后可以创建普通用户 API Key（原始 Key 只在创建成功时显示）、查看普通 Key 状态、撤销普通 Key、按北京时间查看 Token 用量，以及查询 Agent Run、工具调用和 RAG 来源的安全摘要。普通用户可在前端“用户 API Key”区域粘贴普通 Key，不需要在前端启动时注入用户 Key；开发环境代理仍可通过 `AI_PLATFORM_DEV_API_KEY` 提供可选的本地 fallback。

认证 Key 使用 PostgreSQL 持久化时请设置 `AUTH_STORAGE=postgres`，RAG 演示请设置 `RAG_ENABLED=true` 并确保 PostgreSQL/pgvector 与 Ollama 可用。完整 HR 演示流程、提示词和常见问题见 [管理员、API Key 与 HR RAG 演示说明](docs/admin-rag-demo.md)。

### 产品化前端平台壳层（2026-08-06）

前端默认进入 **AI Platform Mini · 平台概览**，不再直接把工程控制台作为首页。平台导航现在包含：

- 平台概览：展示 API Gateway、Model Provider、Agent Runtime 和 RAG 的真实配置状态，以及四条 HR 演示路径。
- 对话工作台：保留真实 Chat SSE、Agent SSE、Agent Trace、Tool Call、RAG 来源、Request ID 和重试/停止行为。
- Prompt Studio：提供代码审查、技术总结、面试模拟和知识库问答模板；模板编辑和保存使用浏览器 `localStorage`，可一键带入真实对话。
- 模型目录：通过现有 `/api/v1/models` 读取真实模型列表，不伪造模型启停或删除能力。
- 管理员后台：继续复用 API Key、Token 用量和 Agent Run 审计页面。

本轮只扩展展示层，没有新增虚假统计和不存在的后端接口。默认首页不配置普通用户 Key 时会明确显示 `Key required`，模型目录也会提示先配置普通用户 Key。HR 演示建议按“平台概览 → Agent 工作流 → Trace/RAG 来源 → Prompt Studio → 管理员审计”的顺序进行。

### Sprint 12（PDF 文档入库已完成）

- 新增 `POST /api/v1/rag/documents`：接收 multipart PDF，执行签名校验、大小/页数/文本长度限制、`pypdf` 文本提取、分块、Ollama Embedding 和 pgvector 入库。
- 新增 `GET /api/v1/rag/documents`：只返回文档元数据、分块数、文本字符数、Embedding 模型和创建时间，不返回原文或向量。
- 上传接口返回 `202` 和任务状态；通过 `GET /api/v1/rag/tasks/{task_id}` 查询 queued/processing/completed/failed 状态。worker 仅在进程内暂存 PDF bytes，不保存原始 PDF 文件。
- 文档和 chunks 使用 UUID；文档按 API Key 的 SHA-256 hash 隔离。新增 `DELETE /api/v1/rag/documents/{document_id}` 和 `GET /api/v1/rag/documents/{document_id}/preview`，仅允许所属 Key 访问。
- 新增知识库页面：支持选择/拖拽 PDF、显示真实入库状态、列出已索引文档，并能跳转到 RAG 问答工作台。
- 新增稳定错误边界：无效 PDF 返回 `RAG_DOCUMENT_INVALID`，超出上传限制返回 `RAG_DOCUMENT_TOO_LARGE`，存储和 Embedding 故障继续返回 503 类错误。
- 新增 `pypdf` 和 `python-multipart` 依赖，以及上传大小、页数和文本字符数配置项。

### Sprint 12 学习总结

这次把 RAG 从“已有检索能力”延伸到“可演示的文档入库闭环”，前端展示的每个状态都对应真实后端阶段，没有伪造上传进度。PDF 解析只把受限的纯文本交给分块和 Embedding，API 返回安全元数据和有界文本预览，避免把向量或原始文件暴露给浏览器。文档列表复用 pgvector 元数据和分块聚合结果，并通过 API Key hash 实现租户隔离。

> 当前队列是单进程内存实现，重启后未完成任务不会恢复；文档数据本身按 API Key hash 隔离。同名 PDF 上传会返回冲突，不会静默覆盖已有文档。

### RAG readiness、Agent preset 与 HR 演示收口（2026-08-06）

- `/api/v1/ready` 现在返回稳定的顶层 `rag` 能力状态：是否启用、数据库状态、Embedding 状态、模型名和安全原因码；前端启动时读取真实状态，不再把缺失的 runtime config 误判为 RAG 关闭。
- 知识库页面区分检查中、已就绪、空知识库、数据库不可用、Embedding 不可用和健康检查失败；文档数量只来自当前 API Key，失败时显示“不可用”而不是猜测数量。
- `AgentRunRequest.preset="rag"` 是受限能力：只由知识库入口设置，要求先执行 `knowledge_search`；普通 Agent 和 Chat SSE 不受影响。没有来源时显示真实 `no_relevant_sources`，不把模型常识包装成知识库答案。
- Chat SSE 与 Agent Run 在 UI 上有独立模式标识。Chat 模式不展示 Tool/RAG Trace；Agent 模式展示真实步骤、工具、来源和终态。
- 桌面端使用固定视口和独立滚动容器，会话区、Trace 区和平台导航不会被长回答互相撑开；移动端恢复单列自然滚动并保持无横向溢出。

#### 本阶段学习总结

本阶段把“能调用模型”推进为“能解释模型如何完成任务”：通过受限 preset 将 RAG 约束放在服务端，而不是依赖前端提示词；通过 readiness 契约让前端展示真实基础设施状态；通过独立滚动容器解决长对话的可用性问题。验证覆盖普通 Chat、Agent Tool Call、真实 RAG 来源、无相关来源、页面滚动和移动端布局，并保留未验证的屏幕阅读器边界。

### Agent 预算与 RAG 回答修复（2026-08-06）

- 前端和后端统一安全默认值：`token_budget=8192`、`max_steps=4`、`timeout_seconds=60`，并保留服务端上限。
- Runtime 仍会真实执行 Token budget 检查；超限时返回 `stopped/token_budget_exceeded`，不伪造最终回答。SSE 增加真实累计 Token，前端能展示预算超限时的实际用量。
- RAG 工具输出有界截断，并保护 `document_id`、`chunk_id` 等来源标识；没有来源或回答时，UI 不生成假回答或假引用。
- 真实验证：知识库问题完成 `knowledge_search → final_answer`，返回真实来源和 `completed/direct_answer`；预算超限、超时和无相关来源路径也分别通过测试覆盖。

#### 本阶段学习总结

本阶段定位并修复了 RAG 检索成功但最终回答未生成的预算问题，同时没有通过删除预算检查来“修好”页面。通过显式请求参数、前后端边界校验、真实 SSE usage 和有界工具输出，解决了可用性问题并保留了 Agent 的失败真实性。后续仍可独立优化多轮预算语义和 Ollama `num_ctx`，不把它们隐藏成已完成能力。

### Sprint 13（LangGraph PDF Workflow API 化）

- 新增 `PDFReportWorkflowService`，封装 `PDFReportWorkflow` 的构建、执行、resume
  和状态读取；复用 `RAGService.prepare`、`ProviderRouter` 和
  `app/rag/pdf_extractor.py`，不复制业务逻辑。
- 新增 workflow API：上传创建、状态查询、approve、reject 四个端点；上传同步执行
  到第一个 interrupt 或完成，返回 `thread_id`、阶段、草稿摘要/报告与安全错误信息。
- 新增 PostgreSQL checkpointer（`langgraph-checkpoint-postgres`）和
  `workflow_runs` 运行元数据表；默认 `WORKFLOW_STORAGE=memory`，单进程本地开发
  无需 PostgreSQL；显式设置 `WORKFLOW_STORAGE=postgres` 后服务重启可恢复同一
  `thread_id` 并继续审批/生成。
- 鉴权与隔离：所有查询/审批沿用 Bearer API Key，按 `owner_key_hash` 隔离，
  缺失、跨租户、非法 id 统一返回 `404 WORKFLOW_NOT_FOUND`。
- 测试覆盖 service interrupt/approve/reject/max revisions、同一 store 新实例
  resume、API 鉴权与跨租户 404，以及 Testcontainers 真实 PostgreSQL 跨“重启”
  恢复；测试不调用真实 LLM、不访问外网。
- 本轮不改动 `AgentRuntime`、现有 Chat/Agent/OpenAI API 与 SSE 契约；任务队列、
  SSE 进度推送和历史任务列表留待后续。

#### Sprint 13 学习总结

把 LangGraph 工作流接成 API 的关键是把 checkpointer、运行元数据和服务边界拆开：
LangGraph 负责线程状态恢复，`workflow_runs` 负责租户归属与安全状态投影，Service
统一处理失败记录和 404 语义。PostgreSQL checkpointer 使用独立 psycopg 连接池，
避免与 SQLAlchemy 引擎生命周期混在一起，并通过 serde 定制解决
`RAGReference` 的 msgpack 序列化警告。同步执行到 interrupt 的模型让前端可以先
拿到 `thread_id` 再异步审批，同时把任务队列和 SSE 留给后续切片。

#### Sprint 13 Review 修复

- 默认 `WORKFLOW_STORAGE` 从 `postgres` 改为 `memory`，与 README Quick Start
  的“无需 PostgreSQL”保持一致；无 DB 环境可直接启动，不再卡在连接重试。
- `topic` 超过 `VARCHAR(1024)` 时先截断到 1000 字符，避免 DB 插入 500。
- `start()` 的 PDF 写入和 `repository.create()` 纳入同一个 `try/finally`，
  任何一步失败都会清理磁盘临时文件。
- `approve`/`reject` 引入 CAS 原子状态迁移（`pending_approval → running` 条件
  `UPDATE`），防止并发竞争导致重复生成或决策覆盖；已完成后再审批返回 409。
- README 四处默认值表述同步更新，新增 3 个自动化测试覆盖截断、清理和 CAS 路径。

#### Sprint 13 Review 学习总结

默认配置与文档不一致会让新用户直接踩坑，这是最容易被忽视但影响最大的 P1。
引入 CAS 原子状态迁移替代先读后写，是因为并发 approve/reject 会导致同一
checkpoint 被重复消费；PostgreSQL `UPDATE ... WHERE status = expected RETURNING`
天然支持这一点，内存实现也做了同样检查。PDF 清理必须和业务逻辑在同一个
`try/finally` 中，否则部分失败会留下磁盘垃圾。测试命名必须精确反映行为，
`concurrent` 和 `double` 在 async 代码里语义完全不同。

### Sprint 14（Workflow 前端面板）

- 新增 `frontend/src/workflow/client.ts`：封装 workflow API 调用，支持
  `AbortSignal` 以在面板卸载/重置时取消 in-flight 请求；错误处理覆盖
  401/403/404/409/413/429/5xx，统一 safeErrorMessage 不暴露内部字段。
- 新增 `frontend/src/workflow/WorkflowPanel.tsx`：PDF 上传、状态轮询、
  pending_approval 审批/拒绝、报告展示；轮询使用 setTimeout 链式调用 +
  `isFetchingRef` 锁避免重叠请求；可访问性包含 `aria-live`、`role=alert`、
  `aria-label`、`aria-describedby`。
- 接入 `App.tsx` 导航：复用现有 `effectiveApiKey` 与运行时配置，新增
  `'workflow'` 页面，与 dashboard/console/knowledge 等风格一致。
- 响应式样式：`900px` 以下双栏变单栏，`560px` 以下 meta 单列；状态标签
  颜色+文字并存，不依赖颜色作为唯一信息源。
- 新增 20 个前端自动化测试（8 client + 12 component），覆盖上传解析、
  状态流转、审批/拒绝/失败/网络错误/鉴权错误、轮询、重置面板；
  不访问真实后端和真实 LLM。

#### Sprint 14 学习总结

前端 client 必须支持 `AbortSignal`，否则组件卸载时的轮询请求会继续执行并
触发已卸载组件的 setState。`setTimeout` 链式调用比 `setInterval` 更适合
后端请求轮询，因为它天然防止重叠：上次响应回来后才排下次。可访问性不能
事后补，要从设计阶段就纳入：屏幕阅读器区域 (`aria-live`)、错误提示
(`role="alert"`) 和按钮语义 (`aria-label`) 缺一不可。测试命名要精确，
`concurrent` 和 `double` 在 async 代码里语义完全不同。

### Sprint 15（RAG 评估升级：CI 回归 + 报表持久化）

- 新增 `rag_evaluation_runs` 表：持久化每次评估的 dataset、retriever、模型、
  各项指标、用例数和 created_at；注册到 `_CORE_TABLES`，默认随 init_db 创建。
- 新增 `app/evals/repository.py` + `memory_repository.py` +
  `postgres_repository.py`：内存模式用于本地开发和测试，PostgreSQL 模式用于
  生产环境持久化；`list_recent` 支持分页查询最近 N 条记录。
- `scripts/evaluate_rag.py` 运行结束后自动写入一条 `RAGEvaluationRun` 记录；
  数据库不可用时降级为 `InMemoryRAGEvaluationRepository`，脚本不失败。
- 新增 `test_rag_ci_regression_meets_thresholds`：对 `rag_golden.jsonl` 用
  fake retriever 跑完整评估，断言 retrieval_success_rate >= 0.5、
  context_recall_at_k >= 0.4、answer_correctness_accuracy == 1.0 等阈值；
  离线、确定性、不调用真实 LLM。
- 新增 repository 测试：验证内存 save/list_recent 行为；脚本测试验证
  run 记录写入。
- **不默认引入 RAGAS**：LLM-as-a-judge 虽然能评估答案相关性和忠实度，但
  依赖外部模型调用、成本高、结果非确定性、引入额外依赖；当前评估以
  确定性指标（recall@k、retrieval success rate、latency）为主，
  answer_correctness 通过 `expected_answer_contains` 字符串匹配完成；
  后续如需 LLM judge，将以可选模块形式独立引入，不影响现有 CI 回归路径。

#### Sprint 15 学习总结

从命令行工具升级为可回归的平台能力，关键是把"评估结果"也当作持久化实体：
  `rag_evaluation_runs` 让团队能追踪每次评估的指标趋势，而不是每次都看
  本地 JSON 文件。CI 回归阈值不是越低越好，而是要贴近 fixture 的真实行为，
  过高会导致无害的波动触发失败，过低则失去回归意义。
  `InMemoryRAGEvaluationRepository` 降级策略保证了脚本在无 DB 环境也能跑完，
  这是工具类脚本和生产代码的重要区别——工具失败不应阻塞整个流程。

### Sprint 16（OpenTelemetry 指标、采样与 request_id 关联）

- 新增 `app/observability/metrics.py`：HTTP、LLM、Tool、RAG 四类服务的 counter
  与 histogram 指标，通过 `PeriodicExportingMetricReader` 每 5s 分批导出；提供
  `InMemoryMetricReader` 作为 test seam。
- 新增 `TELEMETRY_METRICS_ENABLED` 配置项，可独立关闭指标而保留 trace；
  OTLP endpoint 支持只写 base URL，trace exporter 自动补全 `/v1/traces`，
  metrics exporter 自动补全 `/v1/metrics`。
- 新增 `TELEMETRY_SAMPLING_RATIO`（0.0–1.0，默认 1.0）控制根 span 采样率；
  使用 `ParentBased(TraceIdRatioBased)`，子 span 跟随父 span 决策，保证
  同一请求要么完整出现、要么完全不出现。
- 新增 `app/observability/context.py`：基于 `contextvars.ContextVar` 的
  request_id 桥接层，在 LLM/Tool/RAG/Agent 子 span 上显式附加当前请求 ID；
  SSE/流式响应体迭代期间通过 `_instrument_stream` 重新绑定同一 request_id，
  修复 async generator 不继承创建时 contextvar 的问题。
- 新增 `AliasChoices` 支持标准环境变量 `OTEL_EXPORTER_OTLP_ENDPOINT`；
  `telemetry_sampling_ratio` 带 `[0.0, 1.0]` 范围校验。
- 修复 `_instrument_stream` 错误路径 status_code bug：取消和异常时 metrics
  分别记录 499 和 500，不再统一记录 200。
- 新增 662 个测试，覆盖 sampling ratio、metrics 指标、request_id 跨 span
  关联（含流式路径）、敏感字段不泄露、metrics 可独立关闭；`_instrument_stream`
  修复后全部通过。

#### Sprint 16 学习总结

OpenTelemetry metrics 与 traces 应共用同一配置入口（`TELEMETRY_ENABLED`），但允许
  `TELEMETRY_METRICS_ENABLED` 独立关闭指标——这在小规模部署中很实用，可以只保留
  trace 而不承担指标存储成本。`ParentBased` 采样对 LLM 可观测性至关重要：如果根
  span 被采样而子 span 独立决策，会导致 trace 中出现不完整的请求片段。contextvar
  桥接解决了 async generator 不继承创建时 context 的 Python 运行时限制，确保流式
  响应中的 LLM/Tool span 也能关联到正确的 request_id。`_instrument_stream` 的
  status_code bug 是典型的"正常路径和异常路径走同一 finally 分支但只用正常路径
  变量"的陷阱，修复方案用局部变量追踪有效状态，在 finally 中按条件分支。

### Sprint E2 P1（Workflow Builder 引擎）

- 新增 `app/workflows/engine/` 新引擎包（通用编排，与现有固定 PDF 工作流
  `app/workflows/` 平级且完全独立）：`models.py`（`NodeType`/`WorkflowNode`/
  `WorkflowEdge`/`WorkflowDefinition` + `from_dict`/`to_dict`、`NodeResult`、
  `WorkflowRunResult`、`truncate_summary` 摘要截断纯函数）、`validation.py`
  （`validate_definition` 中文错误消息、Kahn 拓扑无环、入边 ≤1、condition
  branches 校验、模板引用存在性 + 拓扑序早于引用者、条件表达式三字面形式
  正则校验；`render_template`/`evaluate_condition` 纯函数）、`executor.py`
  （`NodeExecutor` Protocol 注入边界、`WorkflowEngine` 拓扑序串行执行、
  condition 分支选择后仅执行选中目标、节点失败即停、output 节点值作为最终
  输出）。
- 分支边裁定：条件节点分支只由 `config.branches` 表达，不重复出现在
  `edges`；校验与拓扑排序把 branch target 计入图边，若分支边重复出现在
  edges 会因目标节点入边 >1 在校验期被拒绝——双源不一致在定义期拦截。
- 引擎零依赖：不 import 任何服务实现（ChatService/RAGService/ToolExecutor/
  AgentService 均不出现），所有外部能力经 `NodeExecutor` Protocol 注入；
  未注册节点类型 → failed run + 中文报错。
- 新增 `tests/test_workflow_engine.py` 30 个测试（14 校验 + 3 模板 + 5 条件 +
  7 引擎 + roundtrip/truncate），全套 941 passed 基线零变化；ruff/mypy 全绿。

#### Sprint E2 P1 学习总结

工作流编排的第一波重点是"把不确定性挡在校验期"：拓扑排序、模板引用存在性、
条件表达式白名单都在执行前 fail-fast，运行时只剩确定性执行路径。条件分支用
`branches` 单一事实源、edges 只放无条件边，靠入边 ≤1 校验天然拒绝"两处都写"
的不一致，比运行时检查更早暴露错误。引擎与服务的解耦通过 Protocol 注入完成，
fake executor 让全部执行语义（分支选择、失败停止、摘要截断）都可以无外部依赖
单测。摘要截断按字符而非字节计算，保证 CJK 文本 256 字符边界安全；截断标记
`...[truncated]` 让审计记录可读且不落原始大 payload。

### Sprint E2 P2（Workflow Builder API + 双存储 + 真实执行器）

- 新增 `app/workflow_builder/` 业务包：`models.py`（WorkflowRecord /
  WorkflowRunRecord）、`repository.py`（InMemory + Postgres 双实现，
  `workflows` 与 `workflow_builder_runs` 两表，避开固定 PDF 流程的
  `workflow_runs` 表）、`service.py`（CRUD / publish / unpublish / delete /
  run + 审计）、`executors.py`（LLM / Knowledge / Tool / Agent 四类真实
  NodeExecutor）、`execution_context.py`（用 ContextVar 注入单次运行的
  workspace/api_key/request 上下文，引擎保持纯注入边界）。
- 新增 `/api/v1/workflow-builder/workflows` 路由：创建/列表/详情/更新/
  发布/取消发布/删除/试运行/运行历史；独立前缀避免与既有 PDF
  `/api/v1/workflows` 路由的 `GET /{thread_id}` 冲突。
- 发布即冻结：publish 校验后递增版本并保存快照，published 状态禁止直接
  编辑/删除；每次运行在 `workflow_builder_runs` 落定义快照，后续编辑不
  影响历史记录；`CancelledError` 持久化为 cancelled 后重新抛出。
- Tool/Agent 节点在保存前做 workspace 级校验（工具注册表、工具启用状态、
  Agent 存在性与启用状态），把运行期失败提前到定义期拦截。
- 新增 `tests/test_workflow_builder.py` 与 `tests/test_workflow_builder_api.py`，
  fakes 统一放 `tests/workflow_builder_fakes.py`（与 `tests/workflow_fakes.py`
  同约定），覆盖 InMemory 仓储、真实执行器、服务语义、API 隔离/409/422、
  发布快照与审计。

#### Sprint E2 P2 学习总结

通用 Workflow Builder 的关键教训是命名空间隔离：路由前缀用
`/workflow-builder`，运行表用 `workflow_builder_runs`，从入口到存储都不与
固定 PDF 流程抢地址。发布态冻结 + 运行快照把“定义可变”和“历史可回溯”分开，
试运行始终有当时的定义可审计。把 Tool/Agent 的工作空间校验移到保存期，能
提前拦截跨租户引用和禁用工具，而不是等执行时失败。真实执行器通过 ContextVar
拿运行上下文，既守住引擎纯注入边界，又让每个 run 带上正确的 workspace/api_key。
fakes 与 `workflow_fakes` 一样放进 `tests/`，避免根目录散落测试辅助模块。

### Sprint E2 P3（Workflow Builder React Flow 前端）

- 新增 `frontend/src/workflow-builder/`：`WorkflowBuilder.tsx` /
  `WorkflowBuilder.css` / `canvas.ts` / `client.ts` / `types.ts`，并在
  `frontend/src/App.tsx` 接入 `Workflow Builder` 导航与页面分支；安装
  `@xyflow/react@12.11.5`。
- 画布支持 7 种节点拖拽/点击添加、连线校验、选中节点配置表单（LLM /
  知识库 / 工具 / 条件 / Agent / 输出）、删除节点，以及本地
  `validateDefinitionForSave` 拦截缺模板、入边 >1、条件分支冲突和环。
- 页面支持新建/保存草稿、更新、发布、取消发布、删除、JSON 试运行、运行历史
  和 `node_results` 时间线；发布态在 UI 内禁止直接修改/删除，行为与后端一致。
- 新增前端测试 `WorkflowBuilder.test.tsx` / `canvas.test.ts` / `client.test.ts`，
  当前前端 21 个测试文件、257 个测试全部通过；TypeScript、Oxlint、Prettier、
  Vite build 全绿。
- 真实验证：使用内存后端完成注册 → CRUD → publish v2 → run completed →
  history/detail → unpublish → delete；Playwright 桌面 1440x1000 与移动端
  390x844 完成注册/新建/保存/发布/试运行，无横向溢出、无 console 警告。
- 修复引擎摘要缺陷：`input` 节点未显式设置 `input_summary` 时会把
  `canvas_position` 配置写成输入摘要；现在 input 节点摘要显示真实试运行输入，
  并在 `tests/test_workflow_engine.py` 增加回归测试。

#### Sprint E2 P3 学习总结

P3 的关键是把后端确定的图模型映射为 React Flow 画布而不引入第二套执行语义：
`canvas.ts` 负责定义与画布互转，`WorkflowBuilder` 只做交互和本地校验。条件节点
保持设计决策，分支只通过 `config.branches` 配置，普通连线校验会把入边和分支
目标冲突挡在保存前。试运行时间线直接展示后端 `node_results`，节点完成、失败和
摘要都来自真实 run，不在前端补造状态。浏览器回归发现 input 节点摘要会落成
`canvas_position` 配置而不是用户输入，根因在引擎默认摘要策略，修复放在后端并
补单测，避免让 UI 侧掩盖数据语义。最终用真实 API + 桌面/移动端 Playwright
全链路验证保存、发布、试运行和历史回看，证明前端只是编排能力的可视化边界。

### Sprint M1（长期记忆）

- 新增 `app/memory/`：`models.py` / `repository.py` /
  `memory_repository.py` / `postgres_repository.py` / `service.py` /
  `tenant.py`，实现事实/偏好/指令三类记忆的内存与 PostgreSQL 双存储。
- 新增 `MemoryItemTable`、`/api/v1/memory` CRUD 与检索端点；隔离键取
  `sha256(workspace_id:user_id)`，legacy API Key 仍按 key hash 隔离，
  Repository 查询强制 owner 过滤。
- Agent Service 在上下文准备阶段通过 `MemoryService.retrieve_for_agent`
  做确定性关键词召回，并把相关记忆注入 `_ChatServiceAgentModel` 的
  system prompt；`MEMORY_CONTEXT_ITEMS` / `MEMORY_CONTEXT_MAX_CHARS` 控制
  上下限，模型猜测默认不会自动写入永久记忆。
- 前端新增 `frontend/src/memory/`：`MemoryPanel` 支持检索、列表、保存、
  编辑、删除和置信度设置；`App.tsx` 左侧导航新增 `长期记忆` 页面。
- 新增测试：后端服务/API/租户隔离/Agent 接入，前端 client/panel；全量
  pytest、Ruff、mypy、Vite typecheck/lint/test/build 全绿。

#### Sprint M1 学习总结

长期记忆最容易犯错的是把“记忆”做成会话历史的副本，因此先定义了显式来源、
类型、置信度和最后使用时间，让写入语义与 Agent 自动上下文清晰分开。隔离既
要满足用户级要求，又不能破坏 legacy API Key 行为，最终采用“用户 + 工作空间”
hash 作为 owner_scope，Repository 层只按该键查询。检索没有引入 embedding，
先用可测试的词典与中文二元组召回，保证离线、确定性和 prompt 长度有界。Agent
接入被放在 `AgentService` 上下文准备阶段，而不是 Runtime 内部，避免运行时
与存储耦合。前端管理页只是真实 CRUD 的边界，不伪造记忆来源或使用状态。


### Sprint M2（多 Agent 编排）

- 新增 `app/multi_agent/`：`models.py` 定义 AgentRole、Subtask、
  SupervisorDecision、共享上下文、失败策略、配置与终态结果；`supervisor.py`
  通过 LLM 生成 JSON 任务拆分，支持 Markdown code block 提取、最大子任务数
  截断和单任务 fallback；`orchestrator.py` 执行依赖就绪的子任务，支持有限并发、
  fail-fast / continue-on-error、总超时和总 Token 预算；`service.py` 作为应用边界
  串联拆分与执行。
- 新增 `/api/v1/multi-agent/runs`：复用现有 ChatService / ProviderRouter /
  RequestContext，公开 `max_subtasks`、`max_concurrency`、`failure_policy`、
  `total_timeout` 和 `total_token_budget`，返回 run 级状态、最终汇总、子任务
  输出/错误/角色/Token/耗时。
- Orchestrator 不引入新的 Provider 抽象，也不复制 Agent Runtime；子任务执行
  仍通过既有 ChatService 边界完成，当前切片先交付后端同步 MVP，不承诺 SSE、
  持久化 Trace、跨进程队列或多 Agent 前端编排。
- 修复阶段恢复时发现的格式门禁问题：`app/multi_agent/supervisor.py` fallback
  分支缩进由 `ruff format` 归一化；同时将月配额 retry-after 测试从
  “必须大于一天”改为“0 到 31 天内”，避免 2026-08-31 这类月末 UTC 时间导致
  用例偶发失败。
- 新增/保留 Archify 总体架构图：`docs/architecture/ai-platform-mini-architecture.html`
  展示 Chat、Agent/Multi-Agent、RAG、Memory、Workflow Builder、ProviderRouter 和
  PostgreSQL/pgvector 的主链路；showcase validation 9/9 通过，visual-check 覆盖
  1440×900 到 2048×1320 的明暗主题截图且无溢出。

#### Sprint M2 学习总结

多 Agent MVP 的重点不是再造一套运行时，而是在既有 ChatService / ProviderRouter
边界上增加可测试的拆分与编排层。Supervisor 输出必须被当作不可信模型结果解析，
所以需要 JSON 提取、数量上限和 fallback；Orchestrator 则把并发、依赖、失败策略、
超时和预算都收敛在一个状态机里。月配额 retry-after 的回归提醒我们：时间相关测试
不能假设“离下月一定超过一天”，必须覆盖月末/年末边界。架构图采用主链路 + 侧卡片
表达，避免把所有内部类都画成节点，既保留可读性也能随 Sprint 演进更新。

### Sprint M2 收口（CI/E2E）

- 修复 CI 中的环境敏感失败：`types-openpyxl` stub pin、workflow builder 测试 import 排序、Postgres integration contract，以及 Playwright E2E 的 webServer readiness 误判。
- Playwright 配置改为 backend 显式 `port`、frontend 显式 `--host 127.0.0.1` + `url`，避免 GitHub Actions 上的 `npm run dev -- --port 5174 --strictPort` 被错误判定为未就绪。
- 最新 GitHub Actions 运行已确认 `ci`、`compatibility-312`、`rag-golden`、`e2e` 四个 job 全绿，业务逻辑无额外变更。

#### Sprint M2 收口学习总结

这轮收口最大的教训是：CI 失败往往不是业务代码错了，而是测试和启动方式默认了本地开发环境。stub 版本、数据库契约和 webServer readiness 这三类问题都说明，稳定性要靠显式约束而不是隐式假设。把 frontend 启动绑定到明确 host/url 后，Playwright 在本地和 GitHub Actions 的行为一致了，也验证了 pipeline hardening 只是在收紧环境边界，没有改变产品语义。


### 短期会话记忆（2026-08-31）

- 新增 `ConversationService.build_short_term_context()`：先按 `CONVERSATION_HISTORY_MAX_MESSAGES`
  保留最近消息，再按 `CONVERSATION_HISTORY_MAX_PROMPT_TOKENS` 裁剪 prompt 预算；被
  挤出的旧消息会压缩为确定性的摘要，并受 `CONVERSATION_HISTORY_SUMMARY_MAX_CHARS`
  约束。
- Chat / Agent / OpenAI-compatible 三条链路都接入了摘要注入：Chat 与 Agent
  把摘要并入请求 `system_prompt`，OpenAI-compatible 则把摘要合并到首条 system
  message，保持原有消息顺序和租户隔离不变。
- 新增配置项与测试覆盖，已通过 `ruff format --check .`、`ruff check .`、
  `mypy app tests` 和 `pytest` 全量门禁。

#### 短期会话记忆学习总结

短期记忆不是把完整历史一直喂给模型，而是把“最近窗口 + 可解释摘要”作为服务端
契约，这样 prompt 预算、摘要长度和消息顺序都能被稳定测试。把摘要注入 system
prompt 比在客户端拼接更安全，因为它保留了现有请求语义，也能让 OpenAI-compatible
路径继续遵循消息角色边界。最容易忽略的是 token 预算和摘要长度是两个独立约束，
所以实现里同时做了窗口裁剪、预算裁剪和摘要截断。

### OpenAI 流式空流 fallback 修复（2026-09-01）

- 修复 `OpenAIService.chat_completions_stream()` 的空流 fallback：当上游没有产生任何
  chunk 时，fallback chunk 的 `model` 现在使用已经解析后的请求模型，而不是退回到
  provider 默认模型。
- 新增回归测试，覆盖显式 `model="gpt-4o"` 且 provider 返回空流的场景。
- 该修复保持现有 usage、终止语义和 [DONE] 结尾不变，只更正 fallback chunk 的
  公开模型字段。

#### OpenAI 流式空流 fallback 学习总结

流式 API 的空流不是“没模型可用”，而是“模型已经被请求方指定，只是上游没有产出
任何 chunk”，所以 fallback 的公开字段应忠实反映请求语义。把 fallback 模型改成已
解析模型后，消费者看到的第一个 chunk 就不会和请求体中的 model 冲突。这个修复很小，
但它说明空流路径也必须和正常路径一样遵守公开契约。


### Sprint M3（多 Agent 编排收口，2026-09-06）

- 新增 `app/multi_agent/events.py`：多 Agent 生命周期事件模型、错误码白名单和
  安全投影；文本统一走共享 `app/api/redaction.py`（从 agent API 纯移动，行为不变）。
- 新增 `POST /api/v1/multi-agent/runs/stream`：SSE 按 `run_id`/`sequence`
  单调发布真实事件，覆盖拆分子任务、子任务开始/完成/失败/跳过和所有终态；
  客户端断连通过 `cancel_event` 传播，只有真实 `run_cancelled` 才落终态。
- 新增 `multi_agent_run_records` 持久化与历史 API：`GET /runs` 列表和
  `GET /runs/{run_id}` 详情按 workspace 原始 id（legacy 按 key hash）做租户
  隔离，详情读取存储 payload 的白名单投影，无 DB 时返回 503。
- 新增 `frontend/src/multiagent/` 控制台：运行表单、SSE 实时子任务时间线、
  脱敏截断汇总输出、同步模式兜底和 Run 历史回放；接入应用导航和 Playwright
  闭环 E2E。
- Code Review 修复：`error_code` 由生产者声明、API 只透传，不再从错误文案
  反推；同步响应、SSE 与落库统一使用脱敏截断版 `final_output`；历史租户
  scope 改用原始 workspace id；详情类型允许缺省 `subtask_count`。
- 全量门禁通过：后端默认 pytest 1042 passed / 39 skipped，前端
  prettier / oxlint / typecheck / vitest / build 全绿；GitHub Actions 的
  `ci`、`compatibility-312`、`rag-golden`、`e2e` 四个 job 全绿。

#### Sprint M3 学习总结

M3 的核心是把“可演示的多 Agent 编排”推进成有真实观察和持久化边界的产品能力，
所以事件不是补造的 UI 动画，而是由执行层在真实边界点发出的领域事件。持久化与
SSE 共用同一套安全投影和错误码，避免同一份数据在不同通道上出现不一致的公开
语义。租户隔离的教训是 scope 计算必须与写入端同源：workspace 记录只能按原始
id 匹配，查询端再做一次摘要反而会让合法数据永远查不到。前端回放校验要严格按
后端详情实际形态建模，不能复用列表字段继承出后端并不返回的字段。最后，SSE
的终止语义只能来自真实取消、超时、预算或执行结果，断连或空流都不能被改写成成功。

### Sprint M4（真正 Agentic 的多 Agent + 对比评测，2026-09-07）

- P1 子任务 Agent 化：`Subtask` 增加可选 `agent_id`，Supervisor 解析透传；
  `Orchestrator` 注入 `AgentService` 后，带 `context/api_key` 的子任务改走
  `AgentService.run()`，复用 max_steps、Tool Registry、RAG、Token 预算、quota
  与取消语义；无 `AgentService`/上下文时保持 M3 Chat fallback 兼容。
- P2 对比评测：新增 `app/evals/multi_agent_compare.py`，用 3 条 golden 任务
  （calculator、knowledge_search、故意无来源）分别跑真实单 Agent 与多 Agent，
  复用 `agent_benchmark_runs` 落库，`metric_payload` 包含 single/multi outcomes
  和 judgement；新增 `POST /api/v1/multi-agent/benchmark` 与
  `GET /api/v1/multi-agent/benchmark/runs`，按 workspace 隔离。
- P3 前端：Multi-Agent 页新增“对比评测”区块，可输入 Agent ID 运行 golden
  对比，展示单 Agent 工具准确率、多 Agent 完成率、完成数指标卡和历史表；
  前端 client 新增 `runBenchmark`/`listBenchmarkRuns`。
- 新增/更新测试：`tests/test_multi_agent_agent_runtime.py` 覆盖 AgentService
  执行、`agent_id` 透传、stopped 映射与 fallback；`tests/test_multi_agent_compare.py`
  覆盖 runner 指标聚合、跨 workspace 拒绝以及 benchmark API。
- 门禁：后端 `ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest -q -p no:warnings` 全绿；前端 `typecheck`、`lint`、聚焦和全量
  `vitest` 全绿。受仓库既有文件影响，全项目 prettier check 仍会列出无关旧文件；
  本次改动的前端文件均已通过 prettier check。

#### Sprint M4 学习总结

M4 最重要的边界是不把 Orchestrator 改写成第二套 Agent Runtime：子任务只是
真正调用现有 `AgentService`，编排层保留依赖、并发、失败策略和预算聚合。评测
端同样复用既有 benchmark 仓库而不是另建一套持久化，因此租户隔离、列表和落库
语义都和单 Agent Benchmark 一致。前端“最小对比界面”只放指标卡和历史表，不
扩展编排画布，保证 M4 能先形成可复盘的量化证据而不是继续堆可演示但不可评估
的界面。

### Sprint M5（子任务 answer_delta 透传到多 Agent SSE，2026-09-08）

- 新增 `MultiAgentEventKind.SUBTASK_ANSWER_DELTA` 与 `MultiAgentEvent` 的
  `agent_event_kind`/`step_index` 字段；`MultiAgentStreamEvent` 同步扩展。
- Orchestrator 新增 `_SubtaskAnswerDeltaObserver`：在走 `AgentService` 且存在
  observer（SSE 路径）时开启 `streaming=True`，把子任务内部 `ANSWER_DELTA`
  安全透传为 `subtask_answer_delta`，并在 `subtask_completed` 前 drain 保证
  单调顺序；同步 `/runs` 行为不变。
- 每个 delta 的 `output_summary` 走脱敏 + 长度有界，仍只暴露
  `task_id`/`agent_role`/`agent_event_kind`/`step_index` 等安全字段。
- 新增/更新测试：事件投影、Orchestrator 透传顺序、SSE 投影新字段。
- 前端 `frontend/src/multiagent/`：`stream.ts` 纳入 `subtask_answer_delta`，
  `reducer.ts` 把增量追加到子任务 `answerDeltas`，`MultiAgentPanel` 时间线
  渲染增量段落；同步/历史适配器补 `answerDeltas: []` 保持类型一致。
- 门禁：后端 `ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest -q -p no:warnings` 全绿；前端 `npm run typecheck`、`npm run lint`、
  `npm test -- --run`（299 passed）、`npm run build` 全绿。

#### Sprint M5 学习总结

M5 的难点不是“多一个事件类型”，而是把 Agent Runtime 的同步 `observe` 桥接到
多 Agent 的异步 `on_event`，同时保住单调顺序：用 `asyncio.create_task` 调度，
再在 `subtask_completed` 前统一 `drain`，避免 delta 晚于子任务结束事件。安全
边界也顺着 M3/M4 的规则走——透传只发生在 SSE 路径，同步端点不改变行为，且
每个 delta 仍然脱敏和有界。

### Sprint M6（多 Agent 事件级持久化与全量回放，2026-09-07）

- 新增 `multi_agent_run_events` 事件表与幂等迁移，一行一个已脱敏的公开事件；
  `MultiAgentRunEventTable` 覆盖多 Agent 生命周期、`answer_delta` 与子任务
  Step/Tool 事件字段。
- `MultiAgentEvent` 补齐 `subtask_step_*` / `subtask_tool_*` 与
  `tool_name`/`call_id`，Orchestrator 用通用子任务事件转发器取代原来的
  `answer_delta` 专用观察者。
- `MultiAgentService.run` 用 `ComposedObserver` + `BestEffortObserver` +
  `SequencedObserver` 组合，让 SSE 与持久化共享同一递增序号，互不拖垮；
  `MultiAgentEventRecorder` 带 1000 条 / 2MB 上限，写库失败只记日志。
- 新增 `GET /api/v1/multi-agent/runs/{run_id}/events` 时间线回放端点，
  租户隔离 404、无 DB 503；前端新增 `getRunEvents`，详情页优先按事件序列
  重建时间线，摘要仅作兜底，并在时间线渲染 Step/Tool 条目。
- 门禁：后端 `ruff format --check .`、`ruff check .`、`mypy app tests` 全绿，
  `pytest` 全量 1063 passed / 41 skipped；前端 `lint`、`typecheck`、
  `test`（304 passed）、`build` 全绿。新增 Postgres 集成用例
  `tests/test_multi_agent_events_replay.py` 默认跳过。

#### Sprint M6 学习总结

M6 的关键取舍是“持久化必须与 SSE 共用同一安全边界的同一个递增序号”，否则回放
口径会和实时流漂移；为此把记录器做成与 SSE bridge 平级的 best-effort observer。
真正的难点是把 Agent Runtime 里的 Step/Tool 事件映射进多 Agent 事件模型而不
泄露工具参数和原始 payload，落库字段从安全投影直接取，回放接口再复用同一投影，
保证三处（事件模型、SSE、持久化）始终对齐。

### Sprint M7（多 Agent 编排画布，2026-09-08）

- 新增 `MultiAgentConfigTable` 持久化 DAG 配置，`/api/v1/multi-agent/configs`
  配置 CRUD；`DecisionFactory` 把画布 DAG 直接转为 `SupervisorDecision`
  跳过 Supervisor 拆分。
- 前端 ReactFlow 画布：拖拽节点、连接边、节点配置（role/model/maxSteps）、
  编排设置（failurePolicy/maxConcurrency/timeout）、保存/运行。
- 门禁：后端 `ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest` 全绿；前端 `lint`、`typecheck`、`test`、`build` 全绿。

#### Sprint M7 学习总结

M7 的核心取舍是把"画布 DAG"和"Supervisor 拆分"两条路径统一到同一个
`SupervisorDecision` 模型：画布只是另一种决策输入，不引入第二套执行语义。
前端 ReactFlow 画布保持"配置即代码"——节点/边的视觉表达与后端配置表一一对应，
避免把所有内部类都画成节点，既保留可读性也能随 Sprint 演进更新。

### Sprint M8（OpenAI 适配器健壮性修复，2026-09-09）

- `_parse_created_at()` 对无时区 ISO 时间戳强制解释为 UTC：
  `datetime.fromisoformat()` 遇到 naive 时间戳会返回 naive datetime，
  直接 `.timestamp()` 会按主机时区偏移；现在 `dt.tzinfo is None` 时
  显式 `dt.replace(tzinfo=UTC)` 再取时间戳。
- `chat_completions_stream()` 空流 fallback 块使用已解析的 `model` 而非
  `self._chat_service.default_model`：当 provider 返回空流时，fallback
  块原来总是填 default_model，导致用户显式请求的模型名丢失；现在与正常
  流第一分支保持一致，使用 `chat_request.model or default_model`。
- 新增/更新测试：`test_naive_created_at_uses_utc` 覆盖 naive/aware 两种
  时间戳；`test_stream_empty_provider_uses_requested_model_for_fallback_chunk`
  覆盖空流回退模型字段。
- 门禁：后端 `ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest` 全量 1063 passed / 41 skipped。

#### Sprint M8 学习总结

M8 的修复都属于"边界条件与时区/模型语义正确性"：naive created_at 在
非 UTC 主机场景下会悄悄偏移，空流 fallback 则让用户请求的模型名被
default_model 覆盖。两个修复都只需要改一行核心逻辑，但都需要独立的
回归测试来锁住行为——尤其是时区问题，测试必须同时覆盖 naive 和 aware
两种输入，否则换个时区部署就会回归。


### Sprint M9（代码执行工具 code_executor，2026-09-09）

- 新增 `app/tools/code_executor.py`：`CodeExecutorTool` 在受限 Python 沙箱中
  执行 `code` 参数，支持基础容器操作、字符串/数值运算、list/dict 推导和常用
  math 函数；结果统一返回最后表达式 `repr()` 或 print 输出，单次输出上限
  2000 字符，代码长度上限 1000 字符，AST 节点上限 200。
- 安全边界：AST 校验禁止 `import`/`from`、`with`/`try`/`raise`/`assert`、
  `lambda`/`yield`/`await`、函数/类定义等节点，禁止 `__dunder__` 名称；
  builtins 仅暴露 `_ALLOWED_BUILTINS` 安全子集，不开放文件、网络、Shell 或
  attribute access。
- 资源限制：使用单 worker `ThreadPoolExecutor` 执行，5 秒超时；语法错误、
  执行异常和安全违规统一返回可读错误文本，不外泄 traceback。
- 工具注册：`app/core/container.py` 将 `CodeExecutorTool()` 加入 Agent 默认
  ToolRegistry，`app/tools/__init__.py` 同步导出，`risk_level = HIGH`。
- 测试：`tests/test_code_executor.py` 新增 13 个用例，覆盖成功计算、print、
  syntax error、禁用 import/函数定义/类定义、非字符串参数、超长代码、
  复杂 AST 与字典操作；`tests/test_agent_rag_integration.py` 更新工具列表断言。
- 门禁：`ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest` 全量 1076 passed / 41 skipped。

#### Sprint M9 学习总结

M9 的取舍是把“代码执行能力”做成工具而不是新的执行器抽象：Agent 仍然通过
ToolRegistry/Executor 走同一套参数校验、超时、输出截断和权限边界，代码沙箱
只在工具内部承担安全执行职责。安全校验放在执行前的 AST 白名单/黑名单检查，
而不是依赖 `eval/exec` 名称猜测，能显著降低 import 和对象内省滥用；同时用
明确的上限（代码长度、AST 节点数、执行时长）让异常行为可预测。最后结果与
print 输出统一返回，是为了让 Agent 拿到结构化、可回填的计算结果，又不丢失
用户可见的中间输出。


### Sprint M10（Workflow Builder code 节点，2026-09-09）

- `NodeType.CODE = "code"` 加入通用工作流引擎，`code` 节点通过
  `code_template` 渲染前置节点输出和 input 变量，再把代码交给
  `CodeExecutorTool` 执行；最后表达式结果或 print 输出会成为节点 `output`。
- 新增 `CodeNodeExecutor`（`app/workflow_builder/executors.py`）：接受窄的
  `Callable[[str], Awaitable[str]]` runner，便于测试替换；沙箱错误统一转为
  中文节点错误，保持 `WorkflowEngine` 的 fail-fast 语义。
- `_validate_with_workspace` 对 `code` 节点要求 `code_template` 非空，并要求
  `code_executor` 已在运行时 ToolRegistry 注册且当前工作空间启用。
- 容器层修复工具注册漂移：`provide_tool_registry()` 补入 `CodeExecutorTool()`
  （此前只有 calculator + knowledge_search + MCP），避免 Agent 默认工具表与
  Workflow Builder 校验/工具中心视图不一致。
- 前端 `Workflow Builder`：节点面板新增“代码”节点，画布支持拖入；选中后配置
  Python 代码模板文本域，保存前本地校验缺少 `code_template`。
- 测试：新增 `CodeNodeExecutor` 渲染/缺模板/错误透传 3 个用例，工作流服务
  验证缺模板和 code 节点试运行 2 个用例；前端 canvas 测试覆盖 code 节点本地
  校验。后端全量 `pytest` 1095 passed / 47 skipped；前端 `typecheck`、
  `lint`、全量 `vitest`（304 passed）和 `build` 全绿。

#### Sprint M10 学习总结

M10 的价值是把 M9 的代码执行能力从“Agent 工具”接到“可编排工作流”，复用同一
个沙箱边界而不用为 workflow 再造一套执行器。新增节点时最需要防的是工具面漂移：
workflow-builder 校验用的是运行时 ToolRegistry，而 Agent 默认 tool list 先加了
`code_executor`，如果两个注册表不一致，画布会校验出与运行时不匹配的结果。把
`provide_tool_registry()` 和 AgentService 的 seed 保持同源，是这次顺手补掉的关键
一致性缺口；前端也保持“画布类型、标签、默认 config、本地校验”四处同步，避免出现
后端已支持但 UI 无法编辑的半成品节点。


### Sprint M11（公开认证端点 IP 限流，2026-09-09）

- 新增 `provide_auth_ip_rate_limiter()` / `provide_auth_ip_rate_limit_service()`
  独立于 API Key 限流的滑动窗口实例；`RateLimitService.check_and_record_key()`
  按 key/name 记录与拒绝，超出时抛统一 `RateLimitError`。
- `require_auth_ip_rate_limit` FastAPI dependency 读取
  `AUTH_IP_RATE_LIMIT_ENABLED`，默认开启；key 使用 `auth_ip:{client_ip}`，
  成功时把 remaining/limit/reset_after 写回 `request.state`。
- 路由接入：`/api/v1/auth/register`、`/api/v1/auth/login` 都先执行 IP 限流；
  成功响应带 `X-RateLimit-Limit` / `X-RateLimit-Remaining` /
  `X-RateLimit-Reset`，429 响应带 `Retry-After`。
- 测试：`check_and_record_key` 的放行/拒绝/key 隔离 3 个用例；auth register
  超过 IP 阈值返回 429，关闭 `AUTH_IP_RATE_LIMIT_ENABLED` 后不受限制 2 个用例。
- 门禁：`ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest` 全量 1100 passed / 47 skipped。

#### Sprint M11 学习总结

公开认证端点没有 API Key 可绑定，所以不能复用现有 `require_rate_limit` 的
API Key 口径；本次只新增了一个按 IP 的 service provider 和 dependency，仍然复用
同一个 `RateLimiter` Protocol / `MemorySlidingWindowLimiter`，没有引入第二套
限流抽象。auth IP 限流放在路由依赖层执行，天然覆盖 register 和 login 在进入业务
逻辑前的一致边界；成功响应补 `X-RateLimit-*`、失败响应补 `Retry-After`，让客户端
在正反向都能感知配额，而不是只看到 429。


### Sprint M12（用户 API Key 退出/自我撤销，2026-09-09）

- 新增 `POST /api/v1/auth/logout`：当前 Bearer 必须绑定用户身份，成功后将
  该 API Key 标记为 `revoked`，旧凭证立即失效。
- 复用现有 `APIKeyService.revoke_key()`，不新增撤销抽象；非用户绑定 Key
  返回 400，未携带鉴权头返回 401。
- 测试：`logout` 成功撤销当前注册用户 Key 后 `/me` 返回 401；未带鉴权头
  调用 `logout` 返回 401。
- 门禁：`ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest` 全量 1102 passed / 47 skipped。
- 后续可在此基础上扩展用户级 Key 管理（列出/撤销自己的其他 Key），当前先封闭
  “这只 Key 不想要了”的自助退出路径。

#### Sprint M12 学习总结

接口 Key 是无状态 Bearer，没有服务端会话；对一个任务型 API Key 平台来说，
“退出”最诚实的语义是撤销当前凭证，而不是只删前端 localStorage。Sprint M12
保持了最小改动：沿用 `require_api_key` 鉴权、`IdentityContext.user_id`
做用户绑定校验、`APIKeyService.revoke_key()` 做状态变更，因此无状态授权链
不引入新的 session/JWT 概念。真正要紧的约束是“只能撤销当前用户自己的 Key”，
读到的 identity 必须来自当前请求，不能用前端传参指定要撤销谁。


### Sprint M13（用户级 API Key 管理，2026-09-09）

- 新增 `GET /api/v1/auth/keys` 列出当前用户自己的 API Key，`POST
  /api/v1/auth/keys` 创建绑定当前用户/工作空间的新 Key，
  `DELETE /api/v1/auth/keys/{key_hash_prefix}` 按 8 位哈希前缀撤销自己的 Key。
- Repository 层为 `APIKeyRepository` 增加 `find_by_key_hash_prefix_for_user` /
  `list_keys_for_user`，内存与 PostgreSQL 实现都按 `user_id` 过滤，防止跨用户
  读取或撤销。
- Service 层增加 `list_keys_for_user`、`find_hash_by_prefix_for_user` 和
  `revoke_key_for_user`；`revoke_key_for_user` 先校验 record 归属，再复用既有
  `revoke_key`，不新增撤销抽象。
- 测试新增：用户列表/创建/撤销自有 Key、不能撤销他人 Key、未鉴权 401，以及
  service 层的 owner scoped 列表/前缀查找/撤销校验。
- 门禁：`ruff format --check .`、`ruff check .`、`mypy app tests`、
  `pytest` 全量 1109 passed / 47 skipped。

#### Sprint M13 学习总结

用户级 Key 管理的关键不是“能创建/撤销 Key”，而是“任何 Key 操作都必须绑定到当前
identity”。因此 Sprint M13 没有走 admin 的全量 Key 表视图，而是在 repository
查询里直接用 `user_id` 过滤，服务层撤销前还做二次归属校验。这个约束放得越早，
后续加前端入口时越不容易出现“看到别人的 Key / 撤销别人的 Key”的越权漏洞。


### Sprint M14（用户 API Key 管理 UI，2026-09-09）

- 前端新增 `UserApiKeyManagement` 组件并接入工作空间页：列出当前用户自己的
  API Key，显示 key hash 前缀与状态；支持创建新 Key 并复制完整密钥；支持按
  前缀撤销自己的 Key，撤销前需确认。
- `auth/types.ts` 增加 `UserApiKeySummary` / `CreatedUserApiKey` 类型，
  `auth/client.ts` 封装 `listKeys` / `createKey` / `revokeKey`，与 M13 的
  `GET/POST /api/v1/auth/keys`、`DELETE /api/v1/auth/keys/{prefix}` 对齐。
- `App.css` 补充工作空间 section 与 Key 创建表单的布局，保持现有页面风格。
- 测试：`client.test.ts` 覆盖列表/创建/撤销请求契约；`UserApiKeyManagement.test.tsx`
  覆盖列表渲染、创建流程、复制、撤销确认与错误回退。
- 门禁：前端 `npm run typecheck`、`npm run lint`、`npm run format:check`、
  全量 vitest（312 passed）和 `npm run build` 全绿。

#### Sprint M14 学习总结

API Key 管理 UI 的核心是不要让前端越权：组件只消费当前用户自己的 Key 列表和撤销
入口，权限边界仍由后端 owner scoped 查询保证。创建 Key 的唯一完整明文只在服务端
响应中出现一次，所以 UI 在成功后立即展示并可复制，不设计成再次查询明文。撤销操作
属于不可逆动作，前端用确认交互兜底；接口层面继续复用已有 REST 设计，没有引入新的
状态管理或额外 API，保持前端与后端契约一一对应。


### Sprint M15（工作空间重命名，2026-09-09）

- Repository 层为 `WorkspaceRepository` 增加 `update_workspace()`，内存与
  PostgreSQL 实现均更新 `name` 与 `updated_at`，返回最新 workspace record。
- `WorkspaceService.rename_workspace()` 只允许 owner/admin 管理成员角色执行，
  校验名称非空/长度后落库，并记录 `workspace.rename` 审计事件（before/after name）。
- 新增 `PUT /api/v1/workspaces/{workspace_id}` 用户端点：沿用现有
  `require_api_key` + `_require_identity` 边界，返回 `{id, name, role}`。
- `auth/client.ts` 增加 `renameWorkspace()`，`WorkspaceManagement` 在当前工作空间
  为 owner/admin 时显示“重命名当前工作空间”表单，成功保存后刷新列表。
- 测试：后端 `test_workspaces.py` 覆盖 owner 重命名成功和 viewer 无权改名（403）；
  前端 `WorkspaceManagement.test.tsx` 覆盖 owner 提交改名、member 不显示表单，
  `client.test.ts` 覆盖 PUT 请求契约。
- 门禁：`ruff format --check .`、`ruff check .`、`mypy app tests`、`pytest`
  全量 1111 passed / 47 skipped；前端 `typecheck`、`lint`、`format:check`、
  全量 vitest（315 passed）和 `build` 全绿。

#### Sprint M15 学习总结

工作空间改名看似是简单 CRUD，但必须绑定“谁有权限改”：后端复用 owner/admin 的
成员管理角色边界，而不是只校验登录态，避免 member/viewer 把共享工作空间名称改掉。
这次把更新能力放到现有 `WorkspaceRepository` 协议里，让内存和 PostgreSQL 行为保持
一致，并在服务层记录 before/after，方便后续 Admin 审计直接看到谁改了什么。前端只在
当前角色允许时渲染表单，避免把权限判断散落到不可见的禁用态里。


### Sprint M16（管理员后台订阅/计划管理 UI，2026-09-09）

- `frontend/src/admin/types.ts` 增加 `PlanAdmin` / `SubscriptionAdmin` 类型，与
  `GET /admin/plans`、`GET /admin/subscriptions` 的响应字段对齐。
- `frontend/src/admin/client.ts` 增加 `listPlans()`、`listSubscriptions()`
  （支持 `plan_id` / `status` / `limit` 查询参数）和 `assignSubscription()`
  （`POST /admin/workspaces/{workspace_id}/subscription`，workspace id 做 path
  encode，body 为 `{ plan_id, status }`）。
- `AdminDashboard` 新增“订阅与计划管理”区域：展示可用计划（日/月限额、Agents、
  文档、成员、feature 概览）、订阅列表（Workspace、计划、状态、开始/到期时间），
  并提供 Workspace + 计划 + 状态表单进行分配/变更；登录和刷新后台时会同步加载
  billing 数据。
- `App.css` 补充 billing 表单、计划卡片、内联错误/通知等样式，沿用现有管理员后台
  `.panel/.adminCard/.keyTable` 视觉体系，没有引入嵌套卡片。
- 测试：`frontend/src/admin/client.test.ts` 新增 `listPlans`、
  `listSubscriptions` query params、`assignSubscription` POST body + path encode
  三个请求契约测试。

#### Sprint M16 学习总结

管理员后台接入 billing 时，前端应该沿用现有 admin client 的统一 `request()` 封装，
而不是在组件里直接拼 `fetch`，这样认证头、错误映射和 query 构造都只有一份实现。
计划卡片的展示重点是让运营者一眼看到限额边界，因此把 Nullable 限额统一转成占位符，
feature 集合按启用项降噪输出。分配订阅表单把 Workspace、Plan、Status 三个字段放在
同一行，能让高频的“给某个工作空间换计划”操作保持紧凑；后端仍承担 404 与状态枚举
校验，前端只负责请求契约和交互反馈。


### Sprint M17（Workflow Builder 运行快照恢复，2026-09-09）

- `WorkflowBuilder` 运行详情区新增“载入快照到画布”按钮：选中任意历史 Run 后，
  一键把该 Run 的 `definition` 快照通过既有 `definitionToCanvas` 载回画布，
  并把 `inputs` 一起回填到试运行输入框，便于复现或继续调整同一次工作流。
- 若当前画布属于已发布流程，载入快照后提示“发布流程需先取消发布再保存”，
  避免用户误以为已发布状态可以直接原地修改；保存草稿仍走原有发布流程约束。
- `WorkflowBuilder.css` 补充运行详情内的快照按钮布局，保持现有 run facts/timeline
  视觉一致。
- 新增组件测试：打开工作流、选中历史 Run、点击载入，断言提示语和输入 JSON 都按
  快照恢复。

#### Sprint M17 学习总结

运行历史里保存的 definition 是不可变快照，天然适合作为回放/恢复画布的输入源，
不需要再引入独立的版本表。把“载入快照”做成显式动作，比自动覆盖画布更安全：
用户先查看 node results，再决定是否回到那次运行的定义继续调整。对已发布流程，
前端只提示边界而不绕过后端的取消发布约束，保持发布即冻结的既有语义。


### Sprint M18（Prompt 列表补全无 active 模板的版本，2026-09-09）

- `PromptRepository` 协议新增 `list_names(workspace_id)`，返回当前工作空间可见
  的全部模板名（workspace 记录 + global fallback），InMemory 与 PostgreSQL 实现
  都按 `workspace_id = :ws OR workspace_id IS NULL` 合并去重。
- `PromptRegistryService.list_versions()` 在 workspace 没有本地版本时回退读取
  global 版本，保证“仅存在全局版本”的模板也能在列表里展示。
- `GET /api/v1/prompts` 在返回 active 模板之外，额外遍历 `list_names()` 中尚未
  出现的名字：只要该名字存在可见版本，就以 `active_version = null` 一并返回，
  彻底收掉原来 `# TODO: list_versions without having an active template`。
- 新增 `tests/test_prompt_registry_api.py`：覆盖 active 模板、无 active 但存在
  版本、空 workspace、多版本回滚、global fallback 五个场景，使用
  `PromptSummaryResponse.model_validate()` 做类型化断言。
- 门禁：`ruff format --check .`、`ruff check .`、`mypy app tests`、`pytest`
  全量 1116 passed / 47 skipped。

#### Sprint M18 学习总结

M18 的要点是把“模板可见性”从“是否 active”放宽为“是否存在可见版本”：原来
`list_prompts()` 只遍历 active templates，导致仅有未激活版本或仅存在全局旧版本
的模板在 Prompt Studio 列表里消失。修复分三层落地——repository 提供可见名、
service 在版本查询里补 global fallback、API 把无 active 的名字也拼进返回——
避免只在 API 层硬编码名字列表。测试上特别加入了“空 workspace 返回 []”和
“global fallback 也带版本”两条，防止把可见性放宽做成越权泄漏。

### Sprint M19（工作空间切换，2026-12-19）

- 注册和登录签发可切换的凭证。其他 Key 默认保持固定范围，升级前已绑定的 Key
  不会自动获得新权限。`GET /api/v1/auth/me` 返回当前工作空间和切换能力。
- 服务端校验 `X-Workspace-Id`、路径中的空间 ID、成员关系和当前角色。
  工作空间只读角色无法写入业务资源。被移除的成员下次请求即失去该空间访问权。
- 侧栏和管理页共用选择状态。切换成功后停止等待旧请求，重置界面与会话缓存。
  刷新时重新校验目标，失败时允许用户明确返回默认空间。页面登录和手动 Key
  分开处理，退出不会自动进入环境默认 Key 的空间。
- Agent 检索和文档入库使用同一租户范围，工具开关按空间生效，画布查询排除无归属记录。
  用量区分当前 Key 在不同空间的记录，修正内存共享配额续租检查。
- PostgreSQL 启动迁移增加 `api_keys.can_switch_workspace`，替换 `daily_usage`
  唯一索引。旧版本的写入语句不兼容新索引，升级前需停止旧版写入。
- 使用 Python 3.14 本地验证。Ruff 格式与静态检查、mypy 均通过，默认 pytest
  1131 通过、50 跳过，启用 PostgreSQL 集成测试后 1181 通过。前端格式、
  lint、类型检查和构建通过，Vitest 336 通过，Playwright 8 通过。
- 以临时 PostgreSQL 16、pgvector 和模拟模型启动 `uvicorn app.main:app --reload`，
  健康与就绪检查均返回 200。用同一凭证并发选择两个工作空间共 16 次，
  另验证了会话、记忆、文档、Agent 来源、用量、计费和退出撤销。
- 远端首次检查发现 SQLAlchemy 2.1 与本地 2.0 对多列查询的泛型标注不同。
  文档摘要查询改为标注公共的 `Select` 类型，保留原查询及空间过滤条件。
  SQLAlchemy 2.0.51 / mypy 2.3.1 和 2.1.10 / mypy 2.5.0 两组类型检查均通过。

#### Sprint M19 学习总结

同一凭证可以同时访问多个空间，服务端需要为每次请求独立确定工作空间，保留原始 Key 用于审计。
只在前端切换名称会让新建的 Agent 写入错误的空间，浏览器回归测试因此直接核对创建响应和切换后的列表。
原来的用量唯一索引缺少空间维度，加入空间并兼容旧记录的空值后，同一 Key 的用量可以分别统计。
前端把中止旧请求的时机放在确认切换之后，避免开发模式重复挂载时误报网络错误。

### Sprint M20（Prompt 版本对比评测，2026-12-19）

- Prompt Studio 增加「版本对比评测」，支持选择两个已保存版本、交换基准与候选、
  复制 3 条内置用例、自定义 1–10 条用例以及 JSON 导入和导出。
  [中文评测集](examples/prompt-comparison.zh.json)可直接导入。
- 评测从同一可见范围读取两个版本，固定 Agent 的模型、温度、步数上限、可用工具
  和基础协议。两个版本逐题交替先后顺序，独立执行并复用限流、配额和用量统计。
  不激活模板、不改 Agent、不读取个人记忆、不写入会话和正常 Benchmark 历史。
- 报告分别展示用例通过率、任务完成率、工具命中率、平均步数、平均延迟、平均及总
  Token。逐题列出实际工具、状态、失败原因和改善或退步。知识库空结果和计算器错误
  不计为成功。取消、配额不足或 Agent 权限失效会中止对比，不保存残缺报告。
- 新增 `/api/v1/benchmarks/prompt-comparisons` 的默认用例、执行、历史和详情接口。
  `prompt_comparison_runs` 按空间保存独立快照，内存和 PostgreSQL 存储均支持。
  审计动作是 `prompt.compare`。运行授权使用现有 `benchmark` 权益。
- 本地 Python 3.14 的 Ruff、mypy 和 pytest 通过，默认 1179 通过、53 跳过，
  启用 PostgreSQL 集成测试后 1232 通过。前端格式、lint、类型检查及构建通过，
  Vitest 345 通过，Playwright 9 通过。
- 用临时 PostgreSQL 16、pgvector 和模拟模型验证热重载启动及网页保存草稿、
  对比、退步定位、历史回读、跨空间拒绝和用量归属。未调用付费模型。

#### Sprint M20 学习总结

模型正常结束不代表满足用户要求，评测需要分别记录任务完成与检查通过。
把两个版本放在同一个配置快照中执行，可以避免切换在线模板影响其他请求。
工具返回正常也可能代表检索为空或计算出错，评分需要检查实际结果。
后续模型调用缺少用量时保留已确认的计费记录，将整题总量显示为未知。

### Sprint M21（Agent 人工审批，2026-12-19）

- 对话工作台的单 Agent 同步和 SSE 调用在执行中高风险工具前暂停。工具本身的
  注册、权限、参数校验和工作空间开关仍生效。原自动评测、批处理与 PDF 审批路径不变。
- 「审批中心」支持待处理、历史、风险及参数预览、审批意见、二次确认和结果回看。
  允许使用登录凭证的空间所有者或管理员批准，普通成员可以拒绝自己的请求。
  固定 Key 无审批决定权限。当前政策允许所有者和管理员审批自己的请求。
- 内存与 PostgreSQL 存储都按空间过滤并原子领取待批步骤。审批前复核申请人凭证、
  角色和工具权限，恢复时按原顺序重新加载记忆并核对上下文。等待期默认 15 分钟，
  过期后不能执行。执行中断导致状态不明时，后台标记失败，不自动重放工具。
- 恢复沿用原运行 ID 和剩余预算，分段结算、累计展示，避免重复计费和重复写会话。
  记录请求、领取、批准、拒绝、过期或失败等审计事件。领取后清除私有检查点。
- 代码执行器在工具中心可禁用。交互审批只允许有界的纯数值表达式，打印输出改为
  每次调用独立捕获。执行仍在同一进程内进行，不能替代操作系统级隔离。
- PostgreSQL 16 联调覆盖跨重启恢复、并发抢占、过期拒绝和原申请人的用量归属。
  用模拟模型及固定计算示例验证了热重载启动和浏览器中的批准、拒绝及历史查看。
  详细操作见 [README](../README.md#agent-人工审批)。

#### Sprint M21 学习总结

人审等待期间无需保留模型连接和配额预留，只需要保存可验证的运行状态。
恢复时应执行原来待批的那一步，重复请求和后续相同调用都不能复用这次授权。
直接重做记忆检索可能改变上下文顺序，保存记忆 ID 并按原序读取可以避免这种偏差。
如果进程在领取后退出，外部工具可能已经生效，因此保留失败记录并要求人工核实更稳妥。

### Sprint M22（Agent 自我纠错，2026-12-29）

- 为单 Agent 同步和流式运行增加可选的 `max_corrections`，默认关闭，上限 3 次。
  在原有运行循环内分类失败原因，只把固定的纠错建议交给下一次模型决策。
- 计算器明确区分计算错误和有效答案。工具执行前校验模型决策的可序列化性和字段上限。
  相同的失败调用会被拦截，未经授权或执行结果不明确的工具不自动重试。
- 保留原步数、时间、Token 预算和审批约束。新增 PostgreSQL 重启用例，验证审批前后
  的纠错计数、用量、单次执行和回放脱敏。流式回答在同一异步任务中消费和关闭，
  计入模型上报的回答用量，缺少完整数据时不展示虚假的累计值。
- 工作台支持选择次数、查看失败和修正，运行回放保留每次纠错的原因和次数。
  使用模拟模型和真实计算器核对浏览器工作台、刷新回放、会话消息与用量账本。
  复现步骤见 [README](../README.md#agent-自我纠错)。

#### Sprint M22 提交前自查

- 规范检查修复了 3 处展示问题。流式回答超预算后不再将片段作为最终答案，缺少工具明细的旧记录
  依据原有成功标志显示状态，步骤结束时间只取自对应的步骤事件。另把工具输入错误的分类移至
  工具层，让直接调用和注册表执行使用同一种类型。
- 契约检查修复了 5 处边界问题。每次调用已知的输入和输出用量分别累计，模型异常时不把上一步
  用量当成总量。纠错后的工具计划恰好耗尽预算时优先停止，回放核对次数与步骤的关系，
  中断时依据决策与工具事件区分未收到决策和已开始执行。
- 另用脚本交叉检查了 10,368 组决策序列、步数、纠错上限与 Token 预算。
  关闭纠错时，拒绝无效决策曾导致终态计数回退。现在先累计有效用量再判定是否停止，
  并为缺报、负数和流式回答补充回归用例。

#### Sprint M22 学习总结

计算器以前把错误作为普通字符串返回，导致失败结果可能被缓存成答案。
让工具明确区分成功和失败后，运行时就能按原因决定下一步。
重新决策需要消耗预算，所以纠错次数和已用 Token 必须随审批检查点一起保存。
端到端测试还发现了流式用量遗漏和未执行工具被计数的问题，分别用真实终态和执行事件校准。

### Sprint M23（异步任务中心，2026-12-29）

- 单 Agent 运行和 Prompt 版本对比可以后台排队。任务中心支持按类型筛选、分页、进度查询、二次确认取消、审批跳转和回看结果。原同步和流式入口保持可用。
- 内存与 PostgreSQL 实现共用状态转换规则。PostgreSQL 按工作空间串行检查名额，使用行锁领取任务。领取时清除队列输入。尚未领取的工作可跨进程恢复，已开始的外部操作不自动重放。
- 按工作空间与提交人限制访问。任务开始、版本评测之间和发布前再次验证凭证与权限。后台 Agent 复用原始运行预算、纠错和人工审批路径，完整对比才保存报告。
- 补齐 Python 3.13 兼容性检查。CI 覆盖 Python 3.12、3.13 和 3.14，保留 Python 3.14 为默认运行时。
- 两个独立应用进程连接同一 PostgreSQL，12 个相同幂等提交只生成一项任务与一条用量记录。验证跨进程取消、同一次审批只能领取一次、队列容量和输入清理。联调使用模拟模型与真实工具。
- 浏览器测试覆盖刷新后回放、切换工作空间、取消、审批续跑和打开评测报告。用 Chromium 检查任务中心和报告在 320 至 1,500 像素下的布局，自动无障碍扫描未发现违规。操作流程见[使用说明](../README.md#异步任务中心)和[任务契约](roadmap/2026-12-29-sprint-m23-async-task-center.md)。

#### Sprint M23 提交前自查

- 规范检查修复了回放敏感回答、外部中断被当作用户取消、长回答截断标志丢失、队列异常绕过统一响应四个问题。另对数据库异常隐藏参数，同步与后台评测共用工厂。
- 契约检查覆盖审批后发布前权限变化、停机与保存并发、未知用量、模型失败前已进入的步骤以及截断摘要。任务中心和运行回放均按真实结果展示。审批状态批量读取，不加载私有检查点。
- 测试中还发现按钮在部分桌面宽度下挤压、刷新失败后丢失取消回执、权限失效后仍显示旧答案。均补充了对应回归用例。
- 回放存储不可用时，任务中心保留已完成的回答和审批引用，只隐藏不可用的回放入口。审批恢复失败而未返回完整用量时，任务详情与 Run 记录均不沿用审批前的部分用量。

#### Sprint M23 学习总结

任务被受理、开始执行和保存结果是不同的时刻，客户端需要区分这些状态。
取消和保存结果可能同时发生，用数据库原子转换决定哪一方先成功，可以避免取消后又发出审批。
失联的执行器可能已经调用了外部工具，保留中断状态比自动重放更安全。
进度以实际步骤和评测次数为准，缺少完整用量时保留已知账单并将总量标成未知。
