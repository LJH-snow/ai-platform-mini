# AI Platform Mini

基于 **FastAPI + React** 的轻量级 LLM 应用平台：提供 OpenAI-compatible LLM
Gateway、有界 Agent Runtime（Tool Calling）、RAG 检索增强、长期记忆、多 Agent
编排、LangGraph/Workflow Builder 工作流、多租户（身份/工作空间/计费/审计）与完整可观测性。既是可用的产品原型，
也是可解释、可验证、经过 Code Review 的 Agent 工程演示。

## 目录

- [项目亮点](#项目亮点为什么这是一个强的-agent-工程演示)
- [技术栈](#技术栈)
- [架构总览](#架构总览)
- [核心能力](#核心能力)
- [Agent 人工审批](#agent-人工审批)
- [Agent 自我纠错](#agent-自我纠错)
- [异步任务中心](#异步任务中心)
- [Prompt 版本对比评测](#prompt-版本对比评测)
- [前端平台](#前端平台)
- [快速开始](#快速开始)
- [Docker 演示](#docker-演示)
- [质量门禁与 CI](#质量门禁与-ci)
- [API 一览](#api-一览)
- [关键契约与设计文档](#关键契约与设计文档)
- [配置](#配置)
- [目录结构](#目录结构)
- [设计原则](#设计原则)
- [项目规则](#项目规则)
- [开发历程](#开发历程)

## 项目亮点（为什么这是一个强的 Agent 工程演示）

这个项目不是只调用一次大模型 API 的聊天页面，而是一个可解释、可验证的 Agent
应用平台：

- **Agent Runtime**：模型决策、有限步数循环、工具执行、结果回填、超时、取消、
  配额和 Token 预算终态都有明确边界。
- **多 Agent 编排**：`/api/v1/multi-agent/runs` 先由 Supervisor 拆分任务，再由
  Orchestrator 按依赖、并发、失败策略、超时和总 Token 预算执行子任务；
  `/runs/stream` 以 SSE 推送真实生命周期事件（序号单调、错误码白名单），
  Run 脱敏投影落库并支持租户隔离的历史列表/详情回放。
- **多 Agent 对比评测**：M4 把子任务从普通 Chat 调用升级为真实
  `AgentService`/Runtime 调用，可带 `agent_id` 选择具体 Agent 定义；新增
  `/api/v1/multi-agent/benchmark` 运行单 Agent vs 多 Agent golden 对比，
  落库指标并在 Multi-Agent 页展示对比历史。
- **多 Agent 增量流**：M5 把子任务内部的 `answer_delta` 安全透传到
  `/runs/stream` 的 SSE，同一多 Agent 流里能看到 Research/Writer 子任务正在
  输出的增量文本，字段脱敏、长度有界且严格在 `subtask_completed` 前按序号发出。
- **多 Agent 事件级持久化与回放**：M6 把多 Agent 生命周期、子任务
  `answer_delta` 以及 Step/Tool 内部事件一并落库（单 run 1000 条 / 2MB 上限），
  提供租户隔离的 `GET /runs/{run_id}/events` 时间线回放；前端详情页优先按事件
  序列重建时间线，摘要仅作兜底。
- **多 Agent 编排画布**：M7 提供 ReactFlow 可视化 DAG 设计器，拖拽节点、连接边、配置 role/model/maxSteps，支持 failurePolicy/maxConcurrency/timeout 编排设置；`DecisionFactory` 把画布 DAG 直接转为 `SupervisorDecision` 跳过 Supervisor 拆分，配置持久化到 `MultiAgentConfigTable` 并支持 CRUD 管理。
- **真实 Tool Calling**：内置 `calculator`、`code_executor` 和
  `knowledge_search`，通过 Tool Registry/Executor 做 Schema 校验、权限边界、
  超时和输出截断。
- **可观察性**：Agent SSE 实时发送步骤计划、Tool Call、RAG 状态、回答增量和
  终态；前端 Trace 展示真实事件，不补造时间、来源或回答。
- **RAG 闭环**：文档入库（PDF/TXT/Markdown/DOCX/XLSX/HTML）→ 注入安全评估 →
  分块 → Embedding → pgvector 检索（hybrid/RRF + 可选 rerank）→ 安全来源投影 →
  Agent 回答。
- **安全与多租户**：API Key 哈希存储、scrypt 密码哈希、限流、Token 配额、
  计费计划、审计日志；RAG 文档按租户隔离；Prompt、原始 Tool payload、Provider
  响应和敏感信息不公开。
- 公开认证端点按 IP 限流（默认 20 次/分钟，可通过环境变量调整或关闭）。
- **工程质量**：后端 115 个测试文件、1459 个测试用例（默认 1384 通过、75 个
  PostgreSQL 集成用例按需启用）+ 前端 Vitest/Playwright/a11y 门禁、真实浏览器
  验证、失败/超时/断连回归、多 Python 版本 CI 和 Code Review 记录。

### 面向 HR 的建议演示路径

1. 打开 **平台概览**，展示 Provider、Agent Runtime 和 RAG 的真实状态。
2. 进入 **Agent 工作流**，运行 calculator，展开右侧 Trace，说明
   `step_planned → tool_started → tool_completed → final_answer`。
3. 进入 **知识库** 上传一份 PDF，再点击“去知识库问答”；入口会自动进入
   **Agent Run + RAG Agent preset**，不会误用普通 Chat SSE。
4. 展示真实来源卡片、`success_with_sources`/`no_relevant_sources` 状态和安全
   投影字段。
5. 打开 **长期记忆** 保存一条偏好，再运行 Agent，说明记忆只经显式 CRUD 写入、
   按用户/工作空间隔离，并在 Agent 上下文准备阶段检索注入。
6. 调用 **多 Agent Run** 演示 Supervisor 拆分、Orchestrator 执行子任务和结构化汇总。
7. 打开 **Run 历史** 回放一次 Agent Run，再查看 **用量仪表盘** 和
   **Billing / 计划**。
8. 打开管理员后台，展示 API Key、Token 用量、Agent Run 审计摘要和 Audit 日志。

> 普通 Chat SSE 只负责普通对话，不执行工具调用；知识库问答使用 Agent Run，
> 先检索再回答。两条链路在 UI 和 API 层均明确区分。

## 技术栈

- **后端**：Python 3.12–3.14（默认 3.14）、FastAPI、Pydantic v2、
  SQLAlchemy 2（async）、asyncpg、pgvector
- **LLM/Agent**：Ollama、OpenAI、自研 Agent Runtime、MultiAgentService
  （Supervisor + Orchestrator）、LangGraph（PDF 报告工作流参考实现）、MCP
  （stdio 客户端）
- **前端**：React 19 + TypeScript + Vite，Vitest/Playwright/axe
- **可观测性**：OpenTelemetry（OTLP trace + metrics）、Jaeger、结构化 JSON 日志
- **基础设施**：Docker Compose（5 服务）、GitHub Actions CI（5 个 job）

## 架构总览

```mermaid
flowchart TB
    subgraph Client["客户端"]
        FE["React 前端
平台壳层 / Agent / Memory / Workflow Builder"]
        SDK["OpenAI-compatible SDK / curl"]
    end

    FE -->|"/api/*"| NGINX["nginx 同源代理"]
    SDK -->|"/v1/chat/completions"| API
    NGINX --> API["FastAPI 应用"]

    API --> MW["ContextMiddleware / RequestLoggingMiddleware<br/>(request_id)"]
    MW --> GATE["Auth / Rate Limit / Quota / Entitlement"]
    GATE --> ROUTES["Router 层（22 routers）"]

    ROUTES --> CHAT["ChatService / OpenAIService"]
    ROUTES --> AGENTAPI["AgentService"]
    ROUTES --> MULTI["MultiAgentService"]
    ROUTES --> MEM["MemoryService"]
    ROUTES --> WFB["Workflow Builder Service"]
    ROUTES --> WF["LangGraph PDF Workflow"]

    MULTI --> SUP["Supervisor
任务拆分"]
    MULTI --> ORCH["Orchestrator
依赖 / 并发 / 预算"]
    ORCH --> CHAT
    AGENTAPI --> RUNTIME["AgentRuntime（有界循环）"]
    RUNTIME --> TOOLS["ToolRegistry / ToolExecutor"]
    RUNTIME --> MCPMGR["MCP Manager"]
    AGENTAPI --> RAGSRV["RAGService"]
    CHAT --> ADAPTER["OpenAIAdapter"]
    MEM --> AGENTAPI

    RAGSRV --> VECTOR[("pgvector")]
    RAGSRV --> EMBED["Ollama Embedder"]
    WFB --> WFE["通用 DAG Engine"]
    WF --> CKPT[("Checkpointer
内存 / PostgreSQL")]

    ADAPTER --> ROUTER["ProviderRouter"]
    ROUTER --> OLLAMA["OllamaProvider"]
    ROUTER --> OPENAI["OpenAIProvider"]
    ROUTER --> MOCK["MockProvider（测试）"]

    GATE --> DB[("PostgreSQL
用户 / Key / 用量 / 配额
Billing / Audit / Agent / Memory / Workflow")]
    MEM --> DB
    WFB --> DB
    CHAT --> OBS["OpenTelemetry
trace + metrics"]
    RUNTIME --> OBS
    RAGSRV --> OBS
```

## 核心能力

> 可交互 HTML 架构图见
> [`docs/architecture/ai-platform-mini-architecture.html`](docs/architecture/ai-platform-mini-architecture.html)；
> 同目录保留 Archify JSON 规格、visual-check 截图和校验 receipt。

### LLM Gateway

- OpenAI-compatible `POST /v1/chat/completions`，支持普通响应与 SSE 流式响应
- 原生 Chat、Models、Health、Readiness 和 Usage API
- 可替换的 `LLMProvider` Protocol、共享 HTTP 连接池和统一异常映射
- `ProviderRouter` 按模型自动选择 OpenAI 或 Ollama，Service 和公开端点无需感知
  Provider（默认模型 → Ollama，`gpt-*` → OpenAI，Mock 用于测试）
- `OpenAIAdapter` 无状态协议转换，将请求和非流式响应映射从 Service 提取到独立
  Adapter

### Agent Runtime 与工具系统

- 独立于 FastAPI 的有界 Agent Runtime：模型决策、Tool 调用、结果回填和多步循环
- 支持 `max_steps`、deadline/timeout、外部取消和 provider-reported Token budget；
  未知 Token 用量不会被伪装成 0
- `POST /api/v1/agent/runs`（同步）与 `POST /api/v1/agent/runs/stream`（SSE）：
  复用现有鉴权、限流、配额、Usage 和统一异常边界
- 工具注册表和执行器支持参数校验、超时、异常归一化、输出截断和 Schema 导出。
  `calculator` 与 `knowledge_search` 属于低风险工具。高风险的 `code_executor`
  在交互式 Agent 中须经人工审批，并且只接受有限的纯数值运算。
- MCP foundation：stdio JSON-RPC Client、工具发现、allowlist、
  `MCPToolAdapter`、生命周期 health/readiness 查询；不可用 Server 被隔离，
  不阻断其他 Server
- Agent 定义落库：`Agent = Model + Prompt(版本) + Tools(白名单)`，支持
  workspace 级工具启用开关、Prompt 版本激活/回滚/钉扎、Agent Benchmark
  （Tool Call Accuracy / Task Completion Rate / Average Steps / Latency）
- 长期记忆：显式保存事实/偏好/指令，按“用户 + 工作空间”严格隔离；Agent Run
  自动检索相关记忆并注入系统 Prompt，模型猜测不会自动写入永久记忆
- 多 Agent 编排：`POST /api/v1/multi-agent/runs` 先让 Supervisor 输出任务图，
  再由 Orchestrator 依据依赖、`max_concurrency`、`failure_policy`、
  `total_timeout` 和 `total_token_budget` 执行；子任务结果、错误、Token 用量和
  耗时以结构化响应返回；`POST /runs/stream` 推送真实 SSE 事件流，
  `GET /runs` 与 `GET /runs/{run_id}` 回放租户隔离的脱敏历史；
  `error_code` 由生产者声明、API 只透传，不再从错误文案反推；
  子任务支持可选 `agent_id` 走真实 Agent Runtime（工具/RAG/记忆/预算/取消），
  `POST /multi-agent/benchmark` 与 `GET /multi-agent/benchmark/runs` 提供
  单 Agent vs 多 Agent 对比评测

### Agent 人工审批

在 **对话工作台 → Agent Run** 发起任务。已绑定用户与工作空间的交互式运行遇到
有效的中高风险工具调用时，会在执行前暂停。只有注册表中可用、参数符合 Schema、
满足权限要求的工具才会进入审批。普通 Chat、PDF 工作流、多 Agent 子任务、
工作流节点和自动评测沿用原有执行策略，不能借审批接口提升权限。

**本地演示**

1. 用 `LLM_PROVIDER=mock` 启动后端，在页面注册一个账号，切换到 Agent Run。
2. 输入 `演示人工审批`，点击「运行 Agent」。模拟模型会请求计算 `sum([2, 3, 5])`。
3. 点击「查看审批」，核对工作空间、申请人、工具名、风险和参数，填写可选意见。
   点击「批准执行」后需再次确认。批准后系统执行本次计算并恢复原运行，
   答复应为「已执行获批计算，结果为 10。」。
4. 也可以在左侧「审批中心」中拒绝或查看历史。拒绝会终止本次运行，不会调用工具。
   本地演示只使用固定的示例表达式，不会把输入框的任意文本当成代码执行。

**权限与结果**

| 身份 | 可见范围 | 可执行操作 |
| --- | --- | --- |
| 使用登录凭证的空间所有者或管理员 | 本空间全部请求 | 查看可审核参数、批准或拒绝，可处理自己的请求 |
| 使用登录凭证的普通成员 | 自己发起的请求 | 查看进度、拒绝自己的请求 |
| 只读成员或固定的个人 Key | 自己发起的请求 | 查看状态 |
| 未绑定工作空间的 Key | 无 | 无法通过审批放行工具 |

每个请求只对应一个运行步骤和一次工具调用。同一工具再次出现时要重新审批。
客户端只可提交最多 500 字的 `feedback`。服务端恢复前重新校验发起者的 Key、
成员角色、Agent 状态、可用工具和提示词上下文，并把用量计回原申请人。
审批决定和运行结果分开显示。获批工具成功执行后，后续模型步骤仍可能失败或再次等待审批。

**保存与恢复**

- 等待期限由 `AGENT_APPROVAL_TTL_SECONDS` 控制，默认 900 秒，可设 1–86400 秒。
  等待期间不占用模型请求或配额预留。恢复沿用原 `run_id` 和剩余步数、Token、执行时间。
  暂停时不写入半段对话，恢复结束后才写入该轮消息。
- `AUTH_STORAGE=postgres` 时启动自动创建 `agent_approvals` 表，待处理请求可跨重启。
  需要同时保留会话和记忆时，请将 `CONVERSATION_STORAGE` 与 `MEMORY_STORAGE` 也设为
  `postgres`。内存模式仅适用于单进程，重启后不保留审批。
- 可恢复的私有检查点最多 1 MiB，包含请求上下文、前序工具结果、参数及凭证哈希。
  数据库以 JSON 存储，应限制数据库和备份的访问权限。列表、运行历史和审计不提供
  私有检查点。领取执行权、拒绝或过期后清除该检查点。已处理记录只保留审批信息和结果摘要。
- 参数预览长于 1200 字符、命中敏感信息规则、无法完整展示或检查点过大时，禁止批准。
  `code_executor` 额外限制为最多 256 个可打印 ASCII 字符的数值表达式，
  包括基本算术及 `sum`、`min`、`max`、`len` 对有限数列的聚合。该工具在同一进程的
  线程池执行，不提供进程级隔离。可以在 Tool Center 禁用。
- 服务端按工作空间原子领取执行权，重复处理返回 409，已过期返回 410。
  后台每 30 秒检查到期请求。若进程中断导致记录处于执行中超过 5 分钟，
  后台将其标为失败并禁止重放。外部操作可能已经生效，应先核实工具端状态。

### Agent 自我纠错

在 **对话工作台 → Agent Run 模式** 选择「自动纠错」。默认关闭，开启后每次运行
最多纠错 1 至 3 次。模型会收到一条针对上一步失败原因的简短提示，重新选择工具、
修改参数或直接说明限制。纠错需要额外的模型调用，每次占用原运行的一步。

**体验一次纠错**

1. 用 `LLM_PROVIDER=mock` 启动后端，在工作台将自动纠错设为「最多 2 次」。
2. 输入 `演示自动纠错` 并运行。模拟模型先向真实计算器提交 `6 × 7`，收到计算失败
   提示后改为 `6 * 7`。计算器返回 `42` 后，模型才给出答案。
3. 查看时间线中的失败步骤和「自动纠错 1/2」，点击「回放」核对两次实际调用。
   在模拟模型下，同步请求记 45 个 Token，流式请求另含回答生成，共 60 个。

同步 `POST /api/v1/agent/runs` 和流式 `POST /api/v1/agent/runs/stream`
接受相同的可选整数参数 `max_corrections`。省略或设为 `0` 关闭纠错，
超出 0 至 3 的范围或传入字符串、浮点数、布尔值会返回 HTTP 422。

```json
{"message":"演示自动纠错","max_corrections":2,"max_steps":4,"token_budget":8192}
```

| 运行中发生的情况 | 处理方式 |
| --- | --- |
| 决策格式无效、工具不存在、参数不匹配、计算表达式无效 | 提示模型重新决策。计算错误不会作为成功结果缓存或直接返回 |
| 知识库检索无匹配或查询无效 | 允许修改查询。空库、检索服务异常和截断结果不会触发查询纠错 |
| 重复提交已失败的工具和相同参数 | 在执行前停止，返回 `repeated_tool_call`，更换调用 ID 或调整对象键顺序无效 |
| 再次失败且已用完纠错次数 | 返回 `correction_limit_reached`。若下一步开始前已用完步数或 Token，优先返回对应的预算终态 |
| 权限不足、工具超时或执行结果不确定 | 停止纠错，工具失败可返回 `tool_failed`。取消、运行超时及配额限制仍按原规则处理 |

纠错沿用同一个 `run_id`、工作空间、工具权限、总步数、有效运行时间和 Token 预算。
重新规划的中高风险操作仍须[人工审批](#agent-人工审批)，批准后继续累计已用次数与用量。
提示仅供下一次决策使用。会话不写入纠错提示，回放事件只提供原因代码、当前次数和上限。
自动评测及多 Agent 子任务默认不启用此功能。实际模型能否给出有效修正取决于模型本身。

### 异步任务中心

使用工作空间账号登录后，可以把单次 Agent 运行或 Prompt 版本对比交给后台执行。
提交后可以离开页面或刷新。点击提交回执中的「查看任务」，或从左侧导航进入「任务中心」。
列表只显示当前空间内由你提交的任务。使用固定 Key 时，仅显示同一 Key 提交的任务。

**本地体验**

1. 用 `LLM_PROVIDER=mock` 启动后端。进入「对话工作台 → Agent Run 模式」，
   输入 `演示后台任务`，点击「后台运行」。模拟模型会等待 12 秒，便于观察执行中状态。
2. 保持默认单执行器，再提交一次任务。可以取消排队中的任务，也可以选择运行中的任务，
   点击「取消任务」并确认。等待「已取消」后再核对结果。已经发生的用量和外部操作无法撤销。
3. 输入 `演示人工审批` 可以查看等待审批、批准或拒绝后的状态。审批期间释放执行名额。
   在审批中心处理这类任务，批准后接续原运行，不重复执行此前的步骤。
4. 在「Prompt Studio → 版本对比评测」选好 Agent、版本和评测集，点击「后台对比」。
   每题分两次执行。任务详情显示已评测次数，完整评测完成后可以打开逐题报告。

后台 Agent 独立使用本次输入，保留知识库预设和纠错设置，不附带对话历史，也不修改当前会话。
如需继续多轮对话，请使用原「运行 Agent」按钮。文档入库仍沿用原有专用队列。

**存储与恢复**

- 默认内存模式只在单进程内有效。设置 `AUTH_STORAGE=postgres` 后，服务启动时创建
  `background_tasks` 表。待领取任务可跨重启保留，多个进程可以共享队列。
- 原始输入只在排队期间由任务队列暂存，PostgreSQL 模式会将其写入私有 JSON 字段。
  领取、取消或排队过期后清除该字段。请限制数据库和备份的访问权限。
- 已开始的任务因进程中断而失去联系时，系统会标记中断，不自动重放可能已生效的工具。
  确认实际执行情况后再决定是否重新提交。
- 任务中心的记录保留 7 天，排队有效期 1 小时。任务详情与 Run 回放中的回答均经过
  脱敏，最多显示 1,200 个字符。工作空间 Run 历史、评测报告和审批按各自原有权限访问。

请求示例、幂等键、并发和取消规则见[异步任务中心契约](docs/roadmap/2026-12-29-sprint-m23-async-task-center.md)。

### RAG 检索增强与安全

- 文档管线：Parser 工厂按扩展名路由
  PDF / TXT / Markdown / DOCX / XLSX / HTML（确定性解码、YAML frontmatter
  剥离、script/style 跳过），`ingest_document` 统一主路径：
  parse → safety → chunk → embed → 入库
- 检索：pgvector 余弦距离 + jieba 中文关键词（`to_tsvector`）+ RRF
  （`1/(60+rank)`）混合融合；`RAG_SEARCH_MODE=vector|hybrid|keyword`；
  可选 Jina rerank（失败自动降级，Cohere 预留同一 Protocol）
- **Prompt Injection 防护**：入库前确定性规则评估（中英文注入模式 + 指令轰炸
  启发）；`malicious` 拒绝入库（422），`suspicious` 按 `RAG_SAFETY_MODE`
  处理（strict 隐藏 / flag 标记 / off 关闭）；`SafetyReviewer` Protocol 预留
  LLM 复核扩展点
- **安全来源投影**：Agent Run 只向客户端公开稳定标识、分块索引、截断片段和
  真实 distance；不暴露查询文本、Tool 原始输入/输出、Prompt、Provider 响应、
  堆栈、密钥或内部路径（详见[关键契约](#agent-run-rag-公开契约)）

### LangGraph PDF 报告工作流

- 参考实现：`parse_pdf → retrieve_context → analyze → request_approval`
  （人工审批 human-in-the-loop；拒绝可带反馈重新分析，超过 `max_revisions`
  终止）
- Checkpointer 默认内存，`WORKFLOW_STORAGE=postgres` 切换
  `langgraph-checkpoint-postgres` 持久化，支持跨重启恢复和多 worker 部署
- HTTP API：创建 / 状态查询 / 审批 / 拒绝 / **历史列表**（`GET
  /api/v1/workflows`，按租户隔离）；前端 PDF 工作流页支持历史任务查看、
  显式反馈与回退到当前任务
- 不替换、不修改现有 `AgentRuntime` 与 Chat/Agent/OpenAI API；主 Agent 链路
  仍由自研 `AgentRuntime` 负责

### Workflow Builder（通用可视化编排）

- 通用串行 DAG 编排，与固定 PDF 工作流命名空间隔离：`app/workflows/engine/`
  负责定义校验与执行引擎，`app/workflow_builder/` 提供 API/双存储/真实节点
  执行器，React Flow 前端负责画布交互
- 节点类型：`input` / `llm` / `knowledge` / `tool` / `code` / `condition` /
  `agent` / `output`；保存前校验 DAG 无环、入边 ≤1、条件表达式三字面形式、
  模板引用存在性与拓扑序；`code` 节点复用受限 Python 沙箱执行器，并校验
  `code_executor` 在当前工作空间可用；发布冻结版本，试运行落 run 快照
- 前端入口：左侧导航 `Workflow Builder`，支持新建/编辑节点、画布连线、节点
  配置表单、本地校验、保存/发布/取消发布/删除，以及 JSON 试运行并查看
  `node_results` 时间线

### 多租户平台化：身份 / 工作空间 / 计费 / 审计

- **身份**：`POST /api/v1/auth/register`、`POST /api/v1/auth/login`、
  `GET /api/v1/auth/me`；密码使用标准库 `hashlib.scrypt` 加盐哈希（
  `hmac.compare_digest` 抗计时攻击），登录返回绑定的 API Key；存储由
  `AUTH_STORAGE=memory|postgres` 控制
- **工作空间**支持在侧栏或管理页切换。服务端按请求校验成员身份与角色，
  成功后页面重新加载该空间的数据，清除原空间的编辑内容、聊天和 PDF 任务引用。
  同一凭证可以在多个标签页中独立选择空间。详见[工作空间切换](#工作空间切换)。
- **配额**：日/月 Token 配额（key 或 workspace 共享维度），预占 + 续租 +
  结算生命周期，并发安全（PostgreSQL advisory lock），断连释放
- **Billing**：内置 free/pro/enterprise 计划种子，订阅继承链
  （workspace 显式覆盖 > 计划限额 > 全局默认）；无订阅 = legacy 模式，
  行为与现状完全一致，不隐式收紧
- **Entitlement**：feature 能力（reranker/benchmark）与资源上限
  （agent/document/member）职责分离，超限返回明确 422
- **Audit 审计**：`AuditService` 记录关键管理操作，`GET /admin/audit-events`
  支持 workspace/action 过滤与分页
- **Usage 仪表盘**：按日趋势 + 按模型/按 Key 排行（`GET
  /api/v1/usage/dashboard`），CSV/JSON 导出（`GET /api/v1/usage/export`）
- **Agent Run 回放**：`GET /api/v1/runs` 列表 + `GET /api/v1/runs/{run_id}`
  详情，按租户隔离，沿用安全投影；前端 Run 历史页展示步骤时间线

### 安全边界

- API Key 与 Admin Key 以 SHA-256 哈希存储，密钥字段均为 `SecretStr`，
  仅通过 `.env` 加载，绝不进入 Git
- 滑动窗口限流（Protocol 抽象，预留 Redis 切换）、Bearer 鉴权、租户隔离
  固化在 repository 查询条件中，避免 Service 层遗漏导致跨租户读取
- 公开认证端点（`/api/v1/auth/register`、`/api/v1/auth/login`）按 IP 限流，
  默认 20 次/分钟，可通过 `AUTH_IP_RATE_LIMIT_ENABLED` 调整或关闭
- Agent 公开契约只暴露有界安全摘要；RAG 内容作为不可信参考材料渲染，
  不执行其中的指令或 HTML
- 文档上传有大小/页数/字符数上限校验；`malicious` 注入文档拒绝入库

### 可观测性

- 结构化 JSON 日志（dictConfig）、完整 UUID4 Request ID（支持
  `X-Request-ID`）、请求方法/路径/状态/耗时
- 可选 OpenTelemetry：HTTP / LLM / Tool / RAG / Agent Run 边界 span +
  四类指标（http、llm、tool、rag）；`ParentBased(TraceIdRatioBased)` 采样，
  SSE 流式响应 span 覆盖完整响应体生命周期
- span 属性与指标标签不写入原始 Prompt、API Key、完整文档或堆栈；
  `api_key_hash` 只暴露前 8 个字符

### 评估与评测

- **Evaluation Foundation**：离线、确定性的 golden data contract 与顺序执行
  runner（JSONL 用例，可注入的 `run_case`，不调用真实 LLM）；汇总任务成功率、
  tool selection accuracy、平均步骤、p95 延迟和 Token 用量
- **RAG 评估**：`context_recall_at_k` / `document_recall_at_k` /
  `chunk_recall_at_k`、检索成功率、p95 延迟；`evaluate_rag.py --compare`
  对 vector 与 hybrid 做相对门禁（CI `rag-golden` job 执行，防平凡真）
- **RAG MRR@k**：`context/document/content MRR@k`（TREC first-hit 语义，
  1/首个命中位置，未命中为 0）；`context_mrr_at_k` 落
  `rag_evaluation_runs` 表持久化
- **CI 回归 + 报表持久化**：`rag_evaluation_runs` 表持久化每次评估结果，
  CI 断言检索成功率/召回阈值；默认不引入 RAGAS（确定性优先，LLM judge
  留作可选扩展）
- **Agent Benchmark**：通过真实 `AgentService` 逐任务执行 golden 任务集，
  四项指标落 `agent_benchmark_runs` 表，前端 Agent Studio 可运行与查看历史

### Prompt 版本对比评测

在激活新版本前，可以用同一个 Agent 对同一组问题分别运行两个已保存的版本。
报告列出通过率、完成率、工具命中率、平均步数、平均延迟、平均和总 Token，
并标出哪些用例从通过变成失败，哪些从失败变成通过。

1. 在 **Agent Studio** 准备一个已启用的 Agent，最大步数设为 1–20。
2. 在 **Prompt Studio → 编辑与版本** 选择模板，保存两个不同的版本。
   未激活的草稿也可以参与评测。若本空间存在版本，列表只显示本空间版本，
   否则读取全局版本。全局和本地的同号版本不会混用。
3. 打开 **版本对比评测**，选定 Agent、基准版、候选版。使用 3 条内置用例，
   或选择 **自定义 → 导入 JSON**，载入[中文示例](docs/examples/prompt-comparison.zh.json)。
   可以把内置用例复制为自定义用例，也可以将编辑后的用例导出到本地。
4. 点击 **运行对比**。每题分别运行两次 Agent，可能发起多次模型和工具调用。
   下方 **评测历史** 可回看当前模板最近 20 份报告。确认结果后，仍需手动激活版本。

**如何解读报告**

- 任务完成率统计运行状态为 `completed` 的比例。用例通过还要求工具调用成功、
  所有指定检查通过。工具命中率只统计明确设置了工具检查的题目。
  计算器报错、知识库无来源或检索失败均不算成功。
- 变化值按候选减基准计算，比例差以百分点显示。平均步数和平均延迟只统计已完成任务。
  Token 覆盖所有任务，任一题缺少完整用量时，对应版本的总量、均值及双方差值显示为
  `—`。平台仍记录已确认的实际用量。
- 每个版本在每题上运行一次。模型随机性和外部工具状态可能影响结果，
  单次比较不能证明该版本在所有场景中表现更好。

**评测范围和数据保留**

每次对比只读取一次待测版本内容，固定模型、温度、最大步数、可用工具和基础协议。
每题交替由基准版或候选版先执行。对 `agent_protocol` 直接替换决策协议，
对其他模板临时替换 Agent 的自定义提示词。评测不读取个人长期记忆、不写聊天历史，
不修改 Agent 定义或当前激活版本。工具仍受工作空间开关、权限和执行器风险级别限制。

自定义集包含 1–10 条用例，每条 `message` 最多 2000 个字符。
`expected_tool_calls` 省略或为 `null` 时跳过工具匹配，空数组要求不调用工具，
非空数组要求成功调用列出的所有工具（最多 16 个不同名称）。
`expected_answer_contains` 可选，按区分大小写的文本片段匹配，最多 256 个字符。
问题随运行发送到配置的模型服务。报告按序号记录检查结果、工具名、指标和失败原因，
不保存提示词正文、原题、预期回答片段、模型回答或工具参数。需要复用时请自行导出用例。

工作空间的 `viewer` 可以查看报告。发起评测需要写权限，并受已生效订阅的
`benchmark` 权益、限流和 Token 配额约束。无订阅的空间沿用现有开放策略。
`AUTH_STORAGE=postgres` 时启动自动创建 `prompt_comparison_runs` 表，
删除 Agent 后仍可回看报告。内存模式重启后历史清空。

## 前端平台

前端位于 `frontend/`，基于 Vite、React 19 和 TypeScript，生产构建由 nginx
托管（同源代理 API，无 CORS 问题）。导航包含：

- **平台概览**：Provider / Agent Runtime / RAG 真实状态
- **对话工作台**支持普通 Chat SSE、Agent Run、可选自动纠错和运行回放
- **任务中心**支持后台执行、进度查看、取消、审批跳转和评测报告回看
- **PDF 工作流**：上传 PDF → 人工审批 → 报告生成；历史任务查看、显式反馈、
  回退到当前任务
- **知识库**：文档上传（6 种格式）、任务状态、文档列表/删除/预览、
  RAG readiness 状态机
- **Prompt Studio** 支持版本保存、激活、回滚、双版本评测和逐题结果回看
- **审批中心** 支持中高风险工具的预览、确认、拒绝、历史和续跑结果查看。
- **Agent Studio**：Agent 定义（模型/Prompt 版本/工具勾选/步数/温度）、
  Benchmark 运行与历史
- **多 Agent 编排**：任务输入 + 运行配置（子任务数/并发/失败策略/超时/预算）、
  SSE 实时子任务时间线、脱敏截断汇总输出、同步模式兜底、Run 历史回放
- **Tool Center**：workspace 级工具启用开关 + JSON Schema 展示
- **用量仪表盘**：按日 Token 趋势 + 按模型/按 Key 排行，CSV/JSON 导出
- **Billing / 计划**：当前计划、月度用量与资源计数
- **Run 历史**：Agent Run 列表与步骤时间线回放（沿用后端安全投影）
- **模型目录**、**管理后台**（API Key、用量、配额、Audit）、**成员管理**

Agent Console 关键设计：

- 领域适配层稳定排序并去重步骤/事件，组件不直接依赖后端原始 JSON
- 仅展示后端公开的安全字段；缺失字段显示“后端未提供”，不补造时间、来源、
  Token 分项或回答
- 前端 Abort 只停止等待，只有收到真实 `run_cancelled` 才显示后端取消；
  网络断连与格式错误分别独立显示
- 键盘操作、`aria-expanded`/`aria-controls`、低频 live region 播报、
  320px–1440px 五档响应式；`npm run a11y:smoke` 真实浏览器 axe
  `violations=0`
- 开发期 Vite proxy：`AI_PLATFORM_DEV_API_BASE_URL` +
  `AI_PLATFORM_DEV_API_KEY` 只由 Node proxy 注入，不进入浏览器 bundle；
  生产入口通过 `window.__AI_PLATFORM_RUNTIME_CONFIG__` 注入

前端验证命令：

```bash
cd frontend
npm install
npm run format:check
npm run lint
npm run typecheck
npm run test
npm run build
```

## 快速开始

前置条件：Python `3.14` 和一个可访问的 Ollama 实例。默认配置使用内存存储，
无需 PostgreSQL。

```bash
python3.14 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn app.main:app --reload
```

启动后可访问：

- API documentation: `http://localhost:8000/docs`
- Liveness: `http://localhost:8000/api/v1/health`
- Readiness: `http://localhost:8000/api/v1/ready`

启动前端开发服务器（可选，本地 Ollama 会话）：

```bash
cd frontend
AI_PLATFORM_DEV_API_BASE_URL=http://127.0.0.1:8000 \
AI_PLATFORM_DEV_API_KEY=sk-your-dev-key \
npm run dev
```

## Docker 演示

```bash
# One-command demo: builds frontend (nginx) + backend + Ollama + Jaeger + Postgres
export INITIAL_API_KEY=sk-your-initial-key
export ADMIN_API_KEYS=sk-your-admin-key
./scripts/demo.sh
```

Compose stack（5 服务）：**frontend**（nginx 静态 + `/api` proxy，`:5173`）、
**app**（FastAPI，`:8000`）、**ollama**（entrypoint 预拉取
`OLLAMA_PRELOAD_MODELS`，默认 `qwen3:4b nomic-embed-text`，`:11434`）、
**jaeger**（OTLP 接收 + UI，`:16686`/`:4318`）、**postgres**（pgvector，
`:5432`）。前端通过 nginx 同源访问 API（无 CORS 问题）；
`TELEMETRY_ENABLED=true` 默认开启 trace 到 Jaeger。`INITIAL_API_KEY` /
`ADMIN_API_KEYS` 必填（compose 拒绝启动），Docker 模式自动使用 PostgreSQL
认证与持久化。

## 质量门禁与 CI

```bash
ruff format --check .
ruff check .
mypy app tests
pytest
# Includes PostgreSQL integration tests (Docker required)
INTEGRATION_TEST=1 pytest
```

GitHub Actions 在 `.github/workflows/ci.yml` 中配置了 5 项检查。

| Job | 内容 |
| --- | --- |
| `ci` | Python 3.14：ruff format/check + mypy + pytest（`INTEGRATION_TEST=1`） |
| `compatibility-312` | Python 3.12 兼容性测试 |
| `compatibility-313` | Python 3.13 兼容性测试 |
| `rag-golden` | pgvector 服务 + mock embedder 跑 hybrid `--compare` 门禁（防平凡真） |
| `e2e` | Playwright 端到端（注册 → Chat/Agent/RAG 流程，依赖 `ci`） |

## API 一览

### 平台与健康

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/v1/health` | Liveness probe |
| GET | `/api/v1/ready` | Readiness probe（Provider + PostgreSQL 多资源检查） |
| GET | `/api/v1/health/mcp` | MCP lifecycle/readiness status（启用时） |
| GET | `/api/v1/models` | 列出可用 LLM 模型 |

### Chat / Agent

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/v1/chat/completions` | OpenAI-compatible chat completions（支持 SSE 流式） |
| POST | `/api/v1/chat` | 原生 chat，按模型 Provider 路由 |
| POST | `/api/v1/chat/rag` | RAG 增强 chat（需 `RAG_ENABLED=true`） |
| POST | `/api/v1/agent/runs` | 有界 Agent Run（同步 JSON） |
| POST | `/api/v1/agent/runs/stream` | Agent SSE 流（生命周期事件 + 回答增量） |
| POST | `/api/v1/tasks` | 提交后台 Agent 或 Prompt 对比，返回 202，支持 `Idempotency-Key` |
| GET | `/api/v1/tasks` | 查询当前提交人的任务，支持 `kind`、`limit` 和 `offset` |
| GET | `/api/v1/tasks/{id}` | 获取进度、结果摘要、运行或评测报告编号 |
| POST | `/api/v1/tasks/{id}/cancel` | 取消排队任务或向执行中的任务发出取消请求 |
| GET | `/api/v1/agent/approvals` | 当前空间的可见审批，支持 `status` 和 `limit`，默认最近 50 条 |
| GET | `/api/v1/agent/approvals/{id}` | 审批详情、当前权限及受限参数预览 |
| POST | `/api/v1/agent/approvals/{id}/approve` | 领取一次执行权并同步续跑，返回审批详情及运行摘要 |
| POST | `/api/v1/agent/approvals/{id}/reject` | 拒绝并停止该次运行，可附带意见 |
| POST | `/api/v1/multi-agent/runs` | Supervisor 拆分 + Orchestrator 编排的同步多 Agent Run |
| POST | `/api/v1/multi-agent/runs/stream` | 多 Agent SSE 流（序号单调的生命周期事件 + 子任务时间线） |
| GET | `/api/v1/multi-agent/runs` | 租户多 Agent Run 列表（跨租户 404） |
| GET | `/api/v1/multi-agent/runs/{run_id}` | 多 Agent Run 安全回放详情（含脱敏截断汇总输出） |
| GET | `/api/v1/multi-agent/runs/{run_id}/events` | 多 Agent 事件级时间线回放（Step/Tool/answer_delta，租户隔离） |
| POST | `/api/v1/multi-agent/benchmark` | 运行单 Agent vs 多 Agent 对比评测（3 条 golden 任务） |
| GET | `/api/v1/multi-agent/benchmark/runs` | 多 Agent 对比评测历史（可选 `agent_id`） |
| GET | `/api/v1/runs` | 租户 Agent Run 列表（可选 `agent_id` 过滤） |
| GET | `/api/v1/runs/{run_id}` | Run 安全回放详情（跨租户 404） |

### 会话记忆

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/v1/conversations` | 租户会话线程列表（按最近更新排序） |
| GET | `/api/v1/conversations/{thread_id}/messages` | 线程历史（安全字段） |

### 身份 / 工作空间

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/api/v1/auth/register` | 注册（创建 workspace + 绑定 API Key） |
| POST | `/api/v1/auth/login` | 登录（返回绑定 API Key） |
| GET | `/api/v1/auth/me` | 当前身份、工作空间列表、`active_workspace_id` 和 `can_switch_workspace` |
| POST | `/api/v1/auth/logout` | 撤销当前用户凭证 |
| GET / POST | `/api/v1/auth/keys` | 列出可管理的 Key 或为当前空间创建固定 Key |
| POST | `/api/v1/workspaces` | 创建 workspace |
| GET | `/api/v1/workspaces` | 列出工作空间 |
| PUT | `/api/v1/workspaces/{workspace_id}` | 重命名工作空间（owner/admin） |
| POST | `/api/v1/workspaces/{workspace_id}/members` | 添加成员 |
| GET | `/api/v1/workspaces/{workspace_id}/members` | 列出成员 |
| PUT | `/api/v1/workspaces/{workspace_id}/members/{user_id}` | 更新成员角色 |
| DELETE | `/api/v1/workspaces/{workspace_id}/members/{user_id}` | 移除成员 |

### 工作空间切换

在网页注册或登录后，从左侧「切换工作区」选择目标，也可以在「工作空间」页新建或
选择空间。前端先请求 `GET /api/v1/auth/me` 核对身份和目标 ID。验证失败时保留原空间，
刷新时会重新验证当前标签页保存的选择。若已失去访问权限，可以手动返回默认空间。
切换成功会清空未保存的草稿并停止等待旧请求，已经提交到服务端的操作可能继续完成。

直接调用 API 时，在每个目标请求中附带一个 `X-Workspace-Id` 请求头，值取自
`/api/v1/auth/me` 返回的 `workspaces[].id`。省略时使用凭证绑定的空间，路径中
指定了工作空间的管理接口以路径为准。路径与请求头冲突、无成员身份或违反凭证
范围时返回 403，空值、重复头或非标准 UUID 返回 422。工作空间内的 `viewer`
仅可读取业务数据。成员管理和改名需要 `owner` 或 `admin`。

| 凭证 | 可以访问的空间 |
| --- | --- |
| M19 起注册或登录签发的凭证 | 本人仍是成员的空间，每次请求重新校验 |
| 手动创建的个人 Key、升级前已绑定的 Key | 仅绑定空间。如需切换，请重新登录 |
| 未绑定空间的旧 Key | 保留按 Key 隔离的访问方式，不能指定其他空间 |

`GET /api/v1/usage` 统计当前 Key 在所选空间的用量，仪表盘、导出和计费按空间汇总。
限额仍遵循 `QUOTA_SCOPE`，默认 `key` 维度跨空间累计，`workspace` 维度按空间共享。
退出登录会清掉当前标签页的选择。对于从本页面登录或注册取得的凭证，页面也会请求
服务端撤销，手动输入和环境提供的 Key 不会自动撤销。

**PostgreSQL 升级注意事项**

应用启动时自动为 `api_keys` 添加默认关闭的 `can_switch_workspace`，并把
`daily_usage` 唯一索引更新为按 Key、日期、模型和工作空间区分。旧记录保留原归属。
旧版用量写入语句与新索引不兼容，升级时应先停止旧版写入，再启动新版并确认迁移完成。

### Agent 配置 / Prompt / 工具 / Benchmark

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/v1/prompts` | Prompt 模板列表（含 active 版本） |
| GET | `/api/v1/prompts/{name}/versions` | 模板版本历史 |
| POST | `/api/v1/prompts/{name}/versions` | 创建新版本 |
| POST | `/api/v1/prompts/{name}/activate` | 激活版本（回滚 = 激活旧版本） |
| GET | `/api/v1/agents` | Agent 列表 |
| POST | `/api/v1/agents` | 创建 Agent |
| GET | `/api/v1/agents/{agent_id}` | Agent 详情 |
| PUT | `/api/v1/agents/{agent_id}` | 更新 Agent |
| DELETE | `/api/v1/agents/{agent_id}` | 删除 Agent（204） |
| GET | `/api/v1/tools` | 工具列表（含 workspace 生效状态） |
| PUT | `/api/v1/tools/{tool_name}` | 切换工具启用状态 |
| POST | `/api/v1/benchmarks/run` | 运行 golden 任务集（真实执行） |
| GET | `/api/v1/benchmarks/runs` | Benchmark 运行历史（可选 `agent_id`） |
| GET | `/api/v1/benchmarks/prompt-comparisons/default-cases` | 获取可编辑的内置用例 |
| POST | `/api/v1/benchmarks/prompt-comparisons` | 提交 `agent_id`、`prompt_name`、`baseline_version`、`candidate_version` 和可选 `cases`，返回完整报告 |
| GET | `/api/v1/benchmarks/prompt-comparisons` | 工作空间内的报告摘要，支持 `prompt_name`、`agent_id`、`limit`（默认 20，最多 50） |
| GET | `/api/v1/benchmarks/prompt-comparisons/{run_id}` | 报告详情，包含逐题结果，跨空间返回 404 |

### RAG / 工作流

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/api/v1/rag/documents` | 上传文档（202，异步任务；6 种格式） |
| GET | `/api/v1/rag/tasks/{task_id}` | 摄入任务状态 |
| GET | `/api/v1/rag/documents` | 文档元数据列表（不含原文/向量） |
| GET | `/api/v1/rag/documents/{document_id}/preview` | 文档预览 |
| DELETE | `/api/v1/rag/documents/{document_id}` | 删除文档 |
| POST | `/api/v1/workflows/pdf-report` | 创建 PDF 报告工作流（同步到首个 interrupt） |
| GET | `/api/v1/workflows` | 租户工作流历史（newest first） |
| GET | `/api/v1/workflows/{thread_id}` | 工作流状态 |
| POST | `/api/v1/workflows/{thread_id}/approve` | 批准并生成报告 |
| POST | `/api/v1/workflows/{thread_id}/reject` | 带反馈拒绝并重新分析 |
| POST | `/api/v1/workflow-builder/workflows` | 创建 Workflow Builder 草稿 |
| GET | `/api/v1/workflow-builder/workflows` | Workflow Builder 列表 |
| GET | `/api/v1/workflow-builder/workflows/{workflow_id}` | Workflow Builder 详情 |
| PUT | `/api/v1/workflow-builder/workflows/{workflow_id}` | 更新 Workflow Builder 草稿 |
| POST | `/api/v1/workflow-builder/workflows/{workflow_id}/publish` | 发布 Workflow Builder 版本 |
| POST | `/api/v1/workflow-builder/workflows/{workflow_id}/unpublish` | 取消发布 |
| POST | `/api/v1/workflow-builder/workflows/{workflow_id}/runs` | 试运行/运行工作流 |
| GET | `/api/v1/workflow-builder/workflows/{workflow_id}/runs` | Workflow Builder 运行历史 |
| GET | `/api/v1/workflow-builder/workflows/runs/{run_id}` | Workflow Builder 运行详情 |
| DELETE | `/api/v1/workflow-builder/workflows/{workflow_id}` | 删除草稿 |

### 短期会话记忆

- Chat、Agent Run 和 OpenAI-compatible 端点都会把服务端历史与客户端消息先
  合并，再按最近 `CONVERSATION_HISTORY_MAX_MESSAGES` 条消息和
  `CONVERSATION_HISTORY_MAX_PROMPT_TOKENS` prompt 预算裁剪上下文；更早的
  消息会压缩成确定性的摘要，并注入 system prompt
- Chat / Agent 端点把摘要合并到请求的 `system_prompt`；OpenAI-compatible
  端点把摘要合并到首条 system message，保持后续消息顺序不变
- 配置：`CONVERSATION_HISTORY_MAX_MESSAGES=12`、
  `CONVERSATION_HISTORY_MAX_PROMPT_TOKENS=4096`、
  `CONVERSATION_HISTORY_SUMMARY_MAX_CHARS=2000`

### 长期记忆

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/v1/memory` | 检索/列表长期记忆（`q` 可选） |
| POST | `/api/v1/memory` | 显式保存长期记忆 |
| GET | `/api/v1/memory/{memory_id}` | 长期记忆详情 |
| PATCH | `/api/v1/memory/{memory_id}` | 更新长期记忆 |
| DELETE | `/api/v1/memory/{memory_id}` | 删除长期记忆（204） |

### Usage / Billing

| Method | Path | Description |
| ------ | ---- | ----------- |
| GET | `/api/v1/usage` | 当前 Key 在当前空间的 Token 用量 |
| GET | `/api/v1/usage/dashboard` | 按日趋势 + 模型/Key 排行（`days=1..90`） |
| GET | `/api/v1/usage/export` | 用量导出（`format` 支持 csv/json，默认 csv） |
| GET | `/api/v1/billing` | 当前计划 + 月度用量 + 资源计数（legacy: plan=null） |

### Admin（管理员 API Key）

| Method | Path | Description |
| ------ | ---- | ----------- |
| POST | `/admin/api-keys` | 创建 API Key |
| GET | `/admin/api-keys` | 列出 API Key |
| DELETE | `/admin/api-keys/{key_hash_prefix}` | 按 hash 前缀吊销 |
| GET | `/admin/usage/daily` | 按 Key 日用量 |
| GET | `/admin/usage/monthly` | 按 Key 月用量 |
| GET | `/admin/agent-runs` | Agent Run 审计列表 |
| GET | `/admin/agent-runs/{run_id}` | Agent Run 审计详情 |
| GET | `/admin/workspaces/{workspace_id}/quota` | 读取 workspace 配额覆盖 |
| PUT | `/admin/workspaces/{workspace_id}/quota` | 写入/清除配额覆盖 |
| GET | `/admin/audit-events` | Audit 日志（workspace/action 过滤，limit 1-200） |
| POST | `/admin/workspaces/{workspace_id}/subscription` | 分配计划订阅 |
| GET | `/admin/subscriptions` | 订阅列表 |
| GET | `/admin/plans` | 计划列表 |

### Chat request example

```json
{
  "message": "Hello",
  "model": null,
  "system_prompt": null,
  "history": []
}
```

### Chat response example

```json
{
  "model": "qwen3:4b",
  "created_at": "2026-08-02T00:00:00Z",
  "message": { "role": "assistant", "content": "Hi there!" },
  "done": true,
  "done_reason": "stop"
}
```

## 关键契约与设计文档

### Agent SSE 事件契约

交互式运行暂停时，同步响应返回 `status=waiting_approval`、
`stop_reason=approval_required` 和 `approval_id`。SSE 在成功保存审批后以
`run_stopped` 帧返回相同字段并关闭当前连接。批准后从审批详情的 `result`
读取结果。若再次暂停，使用新的 `result.approval_id` 进入下一次审批。

`POST /api/v1/agent/runs/stream` 按 `run_id`/`sequence` 发布真实事件：
`run_started`、可选的 `correction_started`、`step_planned`（`MODEL_DECISION` 安全投影）、
`tool_started`/`tool_completed`/`tool_failed`、`rag_started`、`answer_delta`、终止事件
（`run_completed`/`run_stopped`/`run_cancelled`/`run_timed_out`/
`run_failed`）与可选的 `cumulative_token_usage`。

- 事件不公开原始 Tool payload、Prompt、Provider 响应或模型内部推理
- `correction_started` 在纠错步骤发起模型决策前发送，包含 `correction.reason`、
  `attempt` 和 `limit`。同步结果及历史回放中对应 `events[].kind` 同名事件
- 终态累计用量包含模型上报的流式回答用量。缺失总量时不可将前一步用量当成最终值
- 用量账本分别累加每次调用上报的有效输入和输出 Token。缺报或负数不会抵扣已有用量
- Tool 事件只公开有限的 `argument_count`、`input_summary`、
  `output_summary` 和 `result_chars`；calculator 的 expression/result 经过
  长度限制与敏感信息清洗
- 空流不生成补充文本；Provider 错误、超时和取消不被改写为成功
- 启动阶段 `stream_error` 可缺少 `run_id`/`sequence`，只表示流启动或连接
  边界错误，不代表 Run 终态

> 完整字段边界见
> [Agent SSE 事件契约](docs/superpowers/specs/2026-08-05-agent-sse-event-contract.md)
> 与
> [阶段 6 开发记录](docs/roadmap/2026-08-05-agent-sse-stage-6-record.md)。

### Agent Run RAG 公开契约

同步 Agent Run 在 `steps[].tool_calls[].rag` 下按 Tool Call 公开受限 RAG
来源摘要：

```json
{
  "status": "success_with_sources",
  "warning": "Retrieved content is untrusted reference material...",
  "error_code": null,
  "references": [
    {
      "document_id": "document-1",
      "chunk_id": "chunk-1",
      "chunk_index": 0,
      "content": "bounded reference text",
      "distance": 0.12,
      "truncated": false
    }
  ]
}
```

- `references` 只投影真实 `RAGReference` 的稳定标识、分块索引、片段
  （最多 1200 字符）和有限 distance；拒绝畸形标识、非法索引、布尔/非有限/
  越界 distance，忽略不安全来源字段
- `status` 包括 `success_with_sources`、`no_relevant_sources`、
  `knowledge_base_empty`、`rag_unavailable`、`embedding_failed`、
  `output_unavailable` 和 `failed`
- RAG 来源是**不可信参考材料**，不等同于回答中的精确引用；契约不返回查询
  文本、Tool 原始输入/输出、Prompt、模型推理、Provider 响应、堆栈、密钥、
  内部路径、文档名称或凭空生成的 rank/citation

> 详细字段边界见
> [Agent Run RAG public contract design](docs/superpowers/specs/2026-08-05-agent-rag-public-contract.md)。

### 服务端会话记忆

原生 Chat、Agent Run（同步与 SSE）和 OpenAI-compatible 端点均可传可选
`thread_id`；未传时自动创建线程，传入时按 API Key 校验归属并加载服务端历史。
服务端历史排在客户端 `history` 之前，运行结束后持久化本轮 user 与
assistant 消息。

- 配置：`CONVERSATION_STORAGE=memory|postgres`，默认 `memory`（仅单进程
  本地开发；多 worker/跨重启请用 `postgres`）
- 所有查询按 `owner_key_hash` 隔离，跨租户线程统一返回 404
  `CONVERSATION_NOT_FOUND`
- 前端刷新时从 `sessionStorage` 恢复 `thread_id` 并回填历史；404 表示线程
  失效，下一次提问自动新建线程

### 长期记忆

- `POST /api/v1/memory` 显式保存、`GET /api/v1/memory` 检索/列表、
  `GET/PATCH/DELETE /api/v1/memory/{memory_id}` 查看/更新/删除
- 记忆类型：`fact`（事实）、`preference`（偏好）、`instruction`（指令）；
  保留来源、置信度、最后使用时间与 JSON metadata
- 隔离键为 `sha256(workspace_id:user_id)`（工作空间用户）或 legacy API Key
  hash；跨用户/跨 Key/跨工作空间统一 404，Repository 层强制过滤
- Agent Service 在上下文准备阶段检索最多 `MEMORY_CONTEXT_ITEMS` 条记忆并
  注入 system prompt；默认不自动保存模型猜测，所有长期记忆来自显式写入口
- 配置：`MEMORY_STORAGE=memory|postgres`、`MEMORY_CONTEXT_ITEMS=5`、
  `MEMORY_CONTEXT_MAX_CHARS=3000`；前端左侧导航 `长期记忆` 提供管理入口

### Agent 定义与 Prompt Registry

- `Agent = Model + Prompt(版本) + Tools(白名单)` 落库；`POST
  /api/v1/agent/runs` 传 `{agent_id}` 时从定义解析，显式请求字段
  （Pydantic `model_fields_set`）覆盖定义
- Prompt 模板按 `(workspace_id, name)` 隔离，每名至多一个 active 版本，
  激活旧版本即回滚；`prompt_ref` 支持 `name@version` 版本钉扎——钉扎的
  agent 不受后续激活影响
- 启动时把内置常量与工具 schema 写入 `prompt_templates`/`tools` 表，
  seed 与运行时注册表零漂移；MCP 工具同样注册进定义校验注册表

### Agent Token Budget 语义

前端默认显式发送 `token_budget=8192`、`max_steps=4`、`timeout_seconds=60`，
后端 `AgentRunRequest` 使用相同默认值。服务端边界：
`token_budget <= 16384`、`max_steps <= 20`、`timeout_seconds <= 120`。
Runtime 把每轮模型调用的 `prompt_tokens + completion_tokens` 累加到
`state.token_usage`（多轮会重复发送完整 transcript，RAG 结果回填后下一轮
prompt 变长并再次计入）；真正超限仍返回 `stopped / token_budget_exceeded`
与真实 usage，不伪造回答或终态。

## 配置

复制 `.env.example` 为 `.env` 后按需调整：

```
APP_NAME=AI Platform Mini
DEBUG=false
LOG_LEVEL=INFO
LOG_FORMAT=json
# LOG_FILE=/var/log/ai-platform/app.log  (optional rotating file output)

LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_DEFAULT_MODEL=qwen3:4b
OLLAMA_TIMEOUT_SECONDS=120

# OpenAI Provider (non-default `gpt-*` models route here)
OPENAI_API_KEY=
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_DEFAULT_MODEL=gpt-4.1-mini
OPENAI_TIMEOUT_SECONDS=60

# API Key 鉴权与用户存储（memory 单进程开发；postgres 生产持久化）
API_KEYS=sk-test-key-1:development,sk-admin-key-1:admin
ADMIN_API_KEYS=sk-admin-key-1
AUTH_ENABLED=true
AUTH_STORAGE=memory
AGENT_APPROVAL_TTL_SECONDS=900
TASK_WORKERS=1
TASK_QUEUE_CAPACITY=20

# 会话 / 工作流存储
CONVERSATION_STORAGE=memory
WORKFLOW_STORAGE=memory

# Short-term conversation memory
CONVERSATION_HISTORY_MAX_MESSAGES=12
CONVERSATION_HISTORY_MAX_PROMPT_TOKENS=4096
CONVERSATION_HISTORY_SUMMARY_MAX_CHARS=2000

# Rate limiting
RATE_LIMIT_ENABLED=true
RATE_LIMIT_PER_MINUTE=60
# Public auth endpoints are IP-limited (register/login)
AUTH_IP_RATE_LIMIT_ENABLED=true
AUTH_IP_RATE_LIMIT_PER_MINUTE=20

# Token quota (0 = disabled)
QUOTA_DAILY_TOKENS=0
QUOTA_MONTHLY_TOKENS=0
# key = per-key limits (default); workspace = workspace-shared limits
QUOTA_SCOPE=key
QUOTA_RESERVATION_TTL_SECONDS=600
QUOTA_RESERVATION_RENEWAL_SECONDS=60

# Bootstrap (Docker/Postgres only)
DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/aiplatform
INITIAL_API_KEY=

# RAG (Retrieval-Augmented Generation)
RAG_ENABLED=false
RAG_EMBEDDING_MODEL=nomic-embed-text
RAG_EMBEDDING_DIMENSIONS=768
RAG_MAX_UPLOAD_BYTES=10000000
RAG_MAX_PDF_PAGES=100
RAG_MAX_DOCUMENT_CHARACTERS=1000000
RAG_CHUNK_SIZE=500
RAG_CHUNK_OVERLAP=50
RAG_TOP_K=5
RAG_MAX_CONTEXT_CHARS=10000
RAG_MAX_DISTANCE=0.35
RAG_EMBEDDING_TIMEOUT_SECONDS=60
# Hybrid search: vector-only by default (legacy byte-identical behavior)
RAG_SEARCH_MODE=vector
RAG_RRF_K=60
# Prompt-injection safety: strict hides suspicious docs; flag marks them; off disables
RAG_SAFETY_MODE=strict
# Reranker: set RERANKER_API_KEY in .env (never committed) to enable Jina reranking
RERANKER_API_KEY=
RERANKER_MODEL=jina-reranker-v2-base-multilingual
RERANKER_TIMEOUT_SECONDS=10

# MCP (disabled by default; JSON array of explicitly allowlisted servers)
MCP_ENABLED=false
MCP_SERVERS_JSON=

# OpenTelemetry (disabled by default; no collector dependency when off)
TELEMETRY_ENABLED=false
TELEMETRY_SERVICE_NAME=ai-platform-mini
TELEMETRY_EXPORTER=otlp
# TELEMETRY_SAMPLING_RATIO=1.0        # 0.0 (drop all) ~ 1.0 (keep all)
# TELEMETRY_METRICS_ENABLED=true
# OTLP endpoint may also be set via OTEL_EXPORTER_OTLP_ENDPOINT
TELEMETRY_OTLP_ENDPOINT=http://localhost:4318/v1/traces
```

> 注：用户注册/登录的存储由 `AUTH_STORAGE` 控制（与 API Key 同一开关）；
> 项目**不引入 JWT/bcrypt**——密码使用标准库 scrypt 加盐哈希，登录返回绑定
> 的 API Key。

### 关键配置说明

- `API_KEYS` 格式：`sk-xxx:name,sk-yyy:name2`（逗号分隔，name 可选）
- `ADMIN_API_KEYS` 必须也出现在 `API_KEYS`（或经 bootstrap 注册）
- `INITIAL_API_KEY` 启动时自动注册（幂等，`ON CONFLICT DO NOTHING`）
- `QUOTA_DAILY_TOKENS`/`QUOTA_MONTHLY_TOKENS`：`0` 禁用，必须 ≥ 0
- 配额使用 reserve/settle 模式：调用前预占、实际用量持久化后结算；
  `ReservationLifecycle` 对非流式与流式请求续租，续租失败或客户端断连时释放
- Billing：只有 `ACTIVE`/`TRIAL` 订阅参与限额解析（`EXPIRED`/`CANCELLED`
  回退到全局设置）；无订阅的 workspace 是 legacy 模式、完全开放

### RAG 配置说明

- `RAG_ENABLED=true` 需要 PostgreSQL + pgvector 扩展 + 可访问的 Ollama
  Embedding
- `RAG_EMBEDDING_DIMENSIONS` 当前锁定 `768`（MVP 固定 schema，变更需要
  数据库迁移）
- `RAG_MAX_DISTANCE` 使用余弦距离（0 = 完全相同，2 = 完全相反），超过阈值
  的结果被排除
- `RAG_TOP_K` 控制距离过滤前的候选数（≤ 50）；`RAG_MAX_CONTEXT_CHARS` 限制
  注入上下文总长度（≤ 100,000）
- 离线摄入：`python scripts/ingest.py <path-to-txt-file>`（TXT；需
  `RAG_ENABLED=true` + Ollama）；上传 API 与前端支持
  `.pdf/.txt/.md/.markdown/.docx/.xlsx/.html/.htm`
- 空知识库 → `KnowledgeBaseEmptyError`（404）；检索结果全部超过
  `RAG_MAX_DISTANCE` → `NoRelevantContextError`（404）

### MCP 配置说明

- `MCP_SERVERS_JSON` 必须是 JSON 数组，每项需要 `name` 与非空 `command`
  数组；可配置 `allowed_tools`、`max_risk_level`、超时和字符串环境变量
- MCP 工具启动时发现、关闭时清理；不可用 Server 被隔离，不阻断其他 Server
- 工具需要 `mcp:server:<server_name>` 权限，只授予成功发现的显式配置 Server，
  永不来自模型输出或用户输入
- 真实 stdio 工具必须提供显式 read-only/destructive 注解；未知风险元数据
  fail-closed 拒绝，重名工具隔离受影响 Server

### OpenTelemetry 说明

- `TELEMETRY_ENABLED=true` 启用 trace + metrics；关闭时全部为 no-op，
  不依赖外部 Collector
- `TELEMETRY_SAMPLING_RATIO`（0.0–1.0，默认 1.0）使用
  `ParentBased(TraceIdRatioBased)`，保证同一请求要么完整出现、要么完全不出现
- 指标：`http.requests`/`http.duration_ms`、`llm.calls`/`llm.duration_ms`、
  `llm.prompt_tokens`/`llm.completion_tokens`、`tool.executions`/
  `tool.duration_ms`、`rag.retrievals`/`rag.duration_ms`
- request_id 关联：HTTP 根 span 携带 `app.request_id`；流式响应体迭代期间
  重新绑定同一 request_id（async generator 不继承创建时的 contextvar）
- 本地查看：`TELEMETRY_ENABLED=true TELEMETRY_EXPORTER=console
  .venv/bin/uvicorn app.main:app --reload`；Docker 栈中 Jaeger 直接接收
  OTLP

## 目录结构

```
app/
├── adapters/        # 无状态协议转换（OpenAI-compatible 请求/响应映射）
├── agents/          # 框架无关的 Agent Runtime（state、protocols、loop、events）
├── agent_config/    # Agent 定义落库（model + prompt_ref + 工具白名单）
├── api/             # Router 层（chat/agent/openai/admin/health/models/...）
├── audit/           # Audit 审计服务
├── auth/            # 鉴权（API Key / 用户 / workspace / 租户隔离）
├── billing/         # 计费计划 / 订阅 / entitlement
├── core/            # 基础设施（settings/logging/exceptions/container/context）
├── conversations/   # 服务端会话记忆（memory/postgres）
├── db/              # 数据库（模型/session/init）
├── evals/           # Golden + RAG 评估（runner/JSONL/报告/基准）
├── exceptions/      # Provider 特定 + 领域异常
├── memory/          # 长期记忆（owner 隔离/repository/service/检索）
├── mcp/             # MCP stdio 客户端 / 工具适配 / 管理器
├── middleware/      # Context 中间件（request_id）
├── multi_agent/     # 多 Agent 编排（Supervisor / Orchestrator / shared context）
├── observability/   # OpenTelemetry（tracing + metrics + middleware）
├── prompts/         # Prompt Registry（版本/激活/回滚/seeds）
├── providers/       # LLM Provider 层（Protocol + Router + 实现）
├── quota/           # Token 配额（reserve/settle、repository、service）
├── rag/             # RAG（embedder/vector store/chunker/parsers/service/safety）
├── ratelimit/       # 限流（Protocol + memory 实现 + dependencies）
├── runs/            # Agent Run 记录与安全回放投影
├── schemas/         # Pydantic 请求/响应模型
├── services/        # 业务逻辑
├── tasks/           # 异步任务状态、队列、后台执行和审批同步
├── tools/           # Tool Protocol/Registry/Executor + 内置工具
├── usage/           # Token 用量（repository/service/collector）
├── workflow_builder/ # 通用 Workflow Builder API/双存储/真实节点执行器
├── workflows/       # 固定 PDF 工作流；engine/ 为通用编排引擎
└── main.py

frontend/
├── src/             # React 19 + TS（platform/admin/auth/agent/chat/workflow/
│                    #   workflow-builder + memory 长期记忆管理）
├── e2e/             # Playwright 端到端测试
└── scripts/         # a11y smoke（真实 Chromium + axe）

scripts/             # ingest / evaluate_rag / demo / 回填脚本
docs/                # 路线图、设计文档、开发日志
tests/               # 后端测试（115 个文件、1459 个用例）
```

## 设计原则

- **Pydantic schemas**（`app/schemas/`）— 类型化请求/响应，无原始 dict
- **Service 层** — Router 不直接调用 Provider；换 Provider 只改配置/Factory
- **Agent 边界** — `AgentRuntime` 只依赖类型化领域模型与 Protocol；
  `AgentService` 负责 Chat/Quota/Usage 集成
- **Adapter 层** — 无状态协议转换，纯职责提取不改变既有行为
- **Settings**（`app/core/settings.py`）— pydantic-settings 读取 `.env`，
  不硬编码配置；密钥字段均为 `SecretStr`
- **日志**（`app/core/logging.py`）— dictConfig JSON 日志 + request_id +
  方法/路径/状态/耗时
- **异常**（`app/core/exceptions.py`）— 全局错误处理，Router 内无 try/except
- **Lifespan**（`app/main.py`）— 启动初始化与关闭回滚；外部取消信号不被吞掉
- **租户隔离** — 固化在 repository 查询条件中，Service 层遗漏也会被约束
- **安全投影** — 公开契约只暴露有界安全字段，缺失显示“后端未提供”，
  不补造值

## 项目规则

- Python 版本：支持 `3.12`–`3.14`，默认 `3.14`（`.python-version` 与
  `pyproject.toml` 对齐，CI 验证所有支持版本）
- 风格：PEP 8，提交前通过 `ruff format --check .` 与 `ruff check .`
- 类型注解：新增/修改的生产函数、方法、类必须显式类型标注；
  提交前通过 `mypy app tests`
- Sprint 完成定义：`ruff format --check .`、`ruff check .`、
  `mypy app tests`、`pytest` 全绿，应用可通过
  `uvicorn app.main:app --reload` 启动
- Code Review：每个功能写完后展示给用户评审，修复评审意见后才能进入
  下一个任务
- Git：conventional commit、小而有意义的提交、push 到 GitHub 保留完整历史

## 开发历程

Sprint 1–M2 的逐条交付、学习总结与 Code Review 沉淀见
[开发日志（Sprint Log）](docs/DEVELOPMENT_LOG.md)。演进主线：

1. **Sprint 1–5**：FastAPI + Ollama 聊天端点 → 鉴权/限流/配额/Usage →
   可观测性与技术债清理
2. **Sprint 7**：Multi-LLM Gateway（OpenAIProvider、ProviderRouter、
   OpenAIAdapter）
3. **Sprint 8+**：RAG MVP → Agent Runtime → Tool Calling → MCP →
   Agent 配置层 → Agent SSE + 前端 Console
4. **Hardening B**：Prompt Injection 防护、Document Pipeline 6 格式、
   Docker 演示栈、Benchmark 前端
5. **Sprint D/E**：Run 回放与用量仪表盘、共享配额、Billing/计划/Audit、
   工作流历史、用量导出
6. **Sprint E2（已完成）**：Workflow Builder——P1 通用编排引擎、P2
   `/api/v1/workflow-builder` API + InMemory/Postgres 双存储 + 真实节点执行器、
   P3 React Flow 可视化编排全部完成（画布、节点配置、保存/发布/试运行、
   `node_results` 时间线）
7. **Sprint M1（已完成）**：长期记忆——内存/Postgres 双存储、显式 CRUD、
   用户/工作空间隔离、Agent 上下文检索注入、前端管理入口
8. **Sprint M2（已完成）**：多 Agent 编排——Supervisor JSON 任务拆分、
   Orchestrator 依赖/并发/失败策略/预算执行、`/api/v1/multi-agent/runs` 公开端点
9. **Sprint M2 收口（CI/E2E）**：修复 `types-openpyxl` stub pin、workflow builder
   测试 import 排序、Postgres integration contract，以及 Playwright webServer
   readiness / Vite E2E 绑定；GitHub Actions 的 `ci`、`compatibility-312`、
   `rag-golden`、`e2e` 全绿
10. **Sprint M3（已完成）**：多 Agent 编排收口——SSE 真实事件流（序号单调、
    文本脱敏截断、空流不补造）、Run 脱敏投影落库与租户隔离历史、同步响应与
    落库统一用脱敏截断版 `final_output`、Code Review 修掉子串反推
    `error_code`；P3 前端控制台（运行表单 + SSE 时间线 + 汇总输出 +
    历史回放 + Playwright 闭环 E2E）同步完成
11. **Sprint M4（已完成）**：真正 Agentic 的多 Agent——子任务可选 `agent_id`
    走真实 `AgentService`/Runtime（工具/RAG/记忆/预算/取消），新增
    `/api/v1/multi-agent/benchmark` 单 Agent vs 多 Agent golden 对比与历史；
    Multi-Agent 页新增“对比评测”指标卡和历史表，后端/前端门禁全绿
12. **短期会话记忆**：服务端会话在 Chat / Agent / OpenAI-compatible 三条链路上
   统一做短期上下文裁剪与摘要注入，支持最近消息窗口、prompt token 预算和
   可配置摘要长度；较早的历史被压缩为 deterministic summary 并合并到
   system prompt
13. **Sprint M6（已完成）**：多 Agent 事件级持久化与全量回放——生命周期、
    `answer_delta` 与子任务 Step/Tool 事件统一落 `multi_agent_run_events` 表
    （1000 条 / 2MB 上限、best-effort 写库），新增
    `GET /runs/{run_id}/events` 回放端点；前端详情页优先按事件序列回放并渲染
    Step/Tool 时间线，后端/前端门禁全绿（Postgres 集成用例按需启用）
14. **Sprint M7（已完成）**：多 Agent 编排画布——`MultiAgentConfigTable` 持久化
    DAG 配置、`DecisionFactory` 把画布 DAG 转成 `SupervisorDecision` 跳过
    Supervisor 拆分、`/api/v1/multi-agent/configs` 配置 CRUD；前端 ReactFlow
    画布支持拖拽节点、连接边、节点配置（role/model/maxSteps）、编排设置
    （failurePolicy/maxConcurrency/timeout）、保存/运行；后端/前端门禁全绿

15. **Sprint M8（已完成）**：OpenAI 适配器健壮性修复——
    `_parse_created_at()` 对无时区 ISO 时间戳强制解释为 UTC，避免主机时区偏移；
    `chat_completions_stream()` 空流 fallback 块使用已解析的 `model` 而非
    `default_model`，保证用户请求的模型名在空流回退时仍正确回填；
    后端门禁全绿

16. **Sprint M9（已完成）**：代码执行工具 `code_executor`——安全 Python 沙箱，
    支持算术、字符串、list/dict 推导与常用 math 函数，禁止 import、函数/类
    定义、with/try/raise、lambda/dunder 与超长/复杂 AST；print 输出和最后表达式
    结果统一返回，线程池 5 秒超时并标记为高风险工具；新增 13 个执行器测试并更新
    Agent 工具注册契约，后端门禁全绿
17. **Sprint M10（已完成）**：Workflow Builder `code` 节点——引擎新增
    `NodeType.CODE`，工作流节点可用 `code_template` 渲染任意前置节点输出后交给
    `CodeExecutorTool` 执行；服务层校验 `code_executor` 注册和工作空间启用状态，
    容器层统一工具注册表补入 `CodeExecutorTool`（避免 Agent/工作流工具面漂移）；
    前端画布支持拖入代码节点、配置 Python 代码模板和本地校验；后端/前端门禁全绿
18. **Sprint M11（已完成）**：公开认证端点 IP 限流——`register`/`login`
    按客户端 IP 使用独立滑动窗口限流，默认 20 次/分钟，可通过
    `AUTH_IP_RATE_LIMIT_ENABLED` 关闭；成功响应带 `X-RateLimit-*` 头，
    超出时返回 429 和 `Retry-After`
19. **Sprint M12（已完成）**：用户 API Key 退出/自我撤销——新增
    `POST /api/v1/auth/logout`，校验当前 Bearer 已绑定用户身份后吊销该 Key，
    旧凭证立即失效；后续 `/me` 等受保护端点返回 401
20. **Sprint M13（已完成）**：用户级 API Key 管理——新增
    `GET/POST /api/v1/auth/keys` 列出现有/创建当前用户新 Key，
    `DELETE /api/v1/auth/keys/{prefix}` 按 8 位哈希前缀撤销属于当前用户的 Key，
    并按 `user_id` 做租户隔离
21. **Sprint M14（已完成）**：用户 API Key 管理 UI——工作空间页接入
    `UserApiKeyManagement`，支持列出/创建/复制/撤销当前用户自己的 Key；前端
    API client 与类型定义覆盖 `listKeys`/`createKey`/`revokeKey`，新增组件与
    client/组件测试；前端 `typecheck`、`lint`、`test`、`build` 全绿
22. **Sprint M15（已完成）**：工作空间重命名——新增
    `PUT /api/v1/workspaces/{workspace_id}`，仅 owner/admin 可改名称，Repository
    层补齐内存/PostgreSQL 实现并记录 `workspace.rename` 审计；前端“工作空间”页
    在当前空间为 owner/admin 时显示重命名表单；后端 `pytest` 1111 passed，
    前端 vitest 315 passed 全绿
23. **Sprint M16（已完成）**：管理员后台订阅/计划管理 UI——admin client 新增
    `listPlans` / `listSubscriptions` / `assignSubscription`，
    AdminDashboard 展示计划列表/订阅列表，并支持给 Workspace 分配或变更
    订阅计划与状态；复用后端已有 admin billing API，无需修改后端
24. **Sprint M17（已完成）**：Workflow Builder 运行快照恢复——用户在运行历史
   中可阅读历史 node results，并可一键把该次运行的 definition 快照载回画布，
   同时把输入 JSON 一起回填，便于复现/继续调整同一次工作流；纯前端能力，
   复用了已有 `listRuns` 返回的不可变快照，无需修改后端
25. **Sprint M18（已完成）**：Prompt 列表补全无 active 模板的版本——
    `PromptRepository` 新增 `list_names()`，`list_versions()` 在 workspace 无本地
    版本时回退读取 global 版本，`GET /api/v1/prompts` 把“存在可见版本但无
    active 模板”的名字也以 `active_version = null` 一并返回；新增 5 个 API
    测试覆盖 active / 无 active / 空 workspace / 多版本 / global fallback
26. **Sprint M19 工作空间切换**引入请求级空间选择。侧栏、管理页和业务请求共享
    经服务端确认的空间，切换后重置会话和编辑状态。Agent 检索、工具开关、
    多 Agent 画布和用量统计均按选定空间隔离。
27. **Sprint M20 Prompt 版本对比评测**支持内置与自定义用例、双版本运行、逐题
    退步分析和工作空间历史。详见[使用说明](#prompt-版本对比评测)。
28. **Sprint M21 Agent 人工审批**支持工具执行前暂停、单次授权、拒绝、过期和跨重启恢复。
    入口与权限见[Agent 人工审批](#agent-人工审批)。
29. **Sprint M22 Agent 自我纠错**支持按失败原因重新决策、拦截重复调用、按原预算续跑
    并回放纠错步骤。演示和停止条件见[Agent 自我纠错](#agent-自我纠错)。
30. **Sprint M23 异步任务中心**支持单 Agent 和 Prompt 对比的后台排队、进度查询、
    取消、审批恢复和结果回看。详见[异步任务中心](#异步任务中心)。
