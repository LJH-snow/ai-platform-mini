# Agent SSE 事件契约

> 阶段 6，2026-08-05。M21 于 2026-12-19 增加工具审批暂停语义。
> M22 于 2026-12-29 增加可选纠错和流式回答用量结算。

## 范围

本契约新增 `POST /api/v1/agent/runs/stream`。它复用现有
`AgentRuntime`、`AgentService`、鉴权、限流、配额和 Request ID 边界；不复制一套
Agent 执行循环，也不改变同步 `POST /api/v1/agent/runs` 或普通 Chat SSE。

SSE 使用标准帧：

```text
event: <event-name>
data: <one JSON object>

```

除启动阶段的 `stream_error` 外，公开事件均来自 Runtime Observer。Runtime 内部的
`model_decision` 不会原样发送到客户端；它会被投影为安全的 `step_planned` 事件，
只公开步骤类型、工具名称、工具数量和安全摘要。

## 公共字段

正常 Run 事件包含：

| 字段 | 含义 |
| --- | --- |
| `event` | 事件名称，由 SSE `event:` 行和 JSON 中的 `event` 同时表达 |
| `run_id` | 当前 Run 的真实稳定标识 |
| `approval_id` | 仅等待审批的终止帧提供，用于读取本次工具调用的审批详情 |
| `thread_id` | 当前会话记忆线程 ID；未启用会话记忆或线程尚不可用时可能为 `null` |
| `request_id` | Middleware 生成的 Request ID；可能为 `null` |
| `sequence` | Runtime 事件序号；事件在 Observer 和 SSE 中按 FIFO 顺序发送 |
| `step_index` | 1 起始的 Step 序号；仅 Step/Tool/Answer 相关事件提供 |
| `correction` | 仅 `correction_started` 提供，由 `reason`、`attempt`、`limit` 组成 |
| `cumulative_token_usage` | 运行开始以来已知的 Token 累计用量。终态缺少此字段表示总量未知 |
| `call_id` | 模型真实 Tool Call ID；仅 Tool 事件提供 |
| `tool_name` | 真实工具名；不包含原始工具参数 |
| `decision_kind` | `step_planned` 的安全决策类型：`final_answer`、`tool_call` 或 `invalid` |
| `tool_names` | `step_planned` 中真实请求的工具名称列表 |
| `tool_count` | `step_planned` 中工具调用数量 |
| `summary` | 步骤或工具的有限安全摘要；不包含模型内部推理 |
| `argument_count` | Tool 参数对象的字段数量；不代表参数内容 |
| `input_summary` | Tool 输入的安全摘要；calculator 仅提供有界且脱敏的 expression，knowledge_search 不提供原始 query，未知工具只提供参数数量 |
| `output_summary` | Tool 输出的安全摘要；calculator 仅提供有界且脱敏的 result，knowledge_search 提供 RAG 状态摘要，未知工具不提供原始结果 |
| `result_chars` | Tool 结果的有界字符数量；不包含结果内容 |
| `status` | Run 或 Step 的公开状态 |
| `stop_reason` | 终止原因；只在终止事件出现 |
| `answer` | `assistant_message` 的完整真实回答；`answer_delta` 使用 `delta` 传递真实文本片段 |
| `succeeded` | Tool 是否成功 |
| `error_code` | 允许列表中的工具或 RAG 错误码 |
| `rag` | `knowledge_search` 的安全 RAG 投影 |

字段缺失或为 `null` 时，客户端必须按事件语义安全降级。服务端不会把 Prompt、
原始 Tool 输入/输出、Provider 原始响应、堆栈、内部路径、API Key 或模型内部决策
写入 SSE。

## 工具审批暂停（M21）

对于需要人工审批的交互式 Agent 调用，模型规划步骤后，服务端先保存待处理记录，
再用 `run_stopped` 结束本段 SSE。此帧包含 `status=waiting_approval`、
`stop_reason=approval_required` 和 `approval_id`。此时待批工具尚未执行，
客户端不能把 `step_completed` 或连接结束显示成工具成功。若存储失败，不发送待批帧。

从 `GET /api/v1/agent/approvals/{id}` 获取权限和详情。批准或拒绝通过单独的
POST 请求完成。批准后的结果沿用 `run_id`，原 SSE 不重开。
若后续步骤再次暂停，`result.approval_id` 对应新请求。原审批 ID 不能重复使用。
拒绝、过期和恢复失败在历史中分别以 `approval_rejected`、`approval_expired`、
`approval_failed` 标记。审核用的参数预览只出现在具备权限的审批详情中。

## 纠错与重新规划（M22）

同步和流式请求的 `max_corrections` 是 0 到 3 的整数，默认 0 关闭。
只有明确可修正的失败才产生纠错事件。该事件属于新的一步，发生在 `step_started`
之后、下一次模型决策之前。同步响应和运行历史中对应的 `kind` 为 `correction_started`。

```text
event: correction_started
data: {"event":"correction_started","run_id":"demo","sequence":8,"occurred_at":"2026-12-29T12:00:00Z","step_index":2,"correction":{"reason":"invalid_calculation","attempt":1,"limit":2},"cumulative_token_usage":15}

```

- `reason` 仅允许 `invalid_decision`、`invalid_tool_arguments`、`tool_not_found`、
  `invalid_calculation` 和 `no_relevant_context`。知识库查询无效归入参数错误。
  服务异常、权限拒绝、空库和截断结果不会发起纠错。
- `1 <= attempt <= limit <= 3`，并且 `attempt < step_index`。新决策占用原步数和预算，
  不延长超时时间。人工审批的等待时间沿用 M21 规则，恢复同一步不再发起纠错。
- 事件只说明开始了纠错。等待新决策时可能被取消或超时，届时不会出现 `step_planned`。
  客户端不得据此推断调用已经发生，或在日志和回放里加入原始模型输出、反馈提示或内部推理。
- 相同工具和失败参数在执行前被拦截，`run_stopped` 给出 `repeated_tool_call`。
  该步骤有计划，没有工具执行事件。再次出现可纠正错误但次数已用完时返回
  `correction_limit_reached`。不可重试的工具执行失败返回 `tool_failed`。
  若步数、截止时间或 Token 先耗尽，保留这些原有终态。
- 决策和流式回答分别计入实际用量。决策恰好用尽预算时，可通过 `assistant_message`
  返回已验证的最终答案，不再发起额外流式调用。纠错决策恰好用尽预算且仍需执行工具时，
  在执行前以 `token_budget_exceeded` 停止。流式回答结束后若总量超出预算，
  客户端用停止说明替换未完成的回答片段。终态未上报累计用量时，前端清除部分用量，
  账本分别保留各次调用已确认的输入和输出 Token。

## 事件生命周期

在正常执行中，顺序是 `run_started`，随后每个 Step 的
`step_started`、可选的 `correction_started`、`step_planned`、零个或多个 Tool 事件、`step_completed`，必要时在 Step 之间继续
下一个 Step；final answer 流会按 Runtime `sequence` 发送零个或多个 `answer_delta`，并在
Runtime 累计完整答案后结束；非 streaming/legacy 路径可以发送一次完整的
`assistant_message`。如果 Runtime 直接以工具结果完成（例如 calculator 捷径或最大步数回退）
且本次 Run 尚未发送任何 `answer_delta`，也会在终止事件前发送一次完整的
`assistant_message`。最后发送且只发送一个终止事件。`sequence` 是稳定的 Runtime 顺序，
不代表时间、耗时或精确 Token 计数。

| 事件 | 真实来源与负载 |
| --- | --- |
| `run_started` | Runtime 开始；有 `run_id`、`thread_id`、`request_id`、`sequence` |
| `step_started` | Runtime 开始一个真实 Step；有 `step_index` |
| `correction_started` | 在上一步出现可纠正错误后，提供新步骤的纠错原因、序号和上限 |
| `step_planned` | `MODEL_DECISION` 的安全投影；有 `step_index`、`decision_kind`、`tool_names`、`tool_count` 和有限 `summary`，不含模型原始决策或思维链 |
| `tool_started` | Runtime 开始真实工具调用；有 `step_index`、`call_id`、`tool_name`、`argument_count` 和安全 `input_summary` |
| `rag_started` | `knowledge_search` 的 `tool_started` 安全投影；`rag.status` 为 `loading`，来源为空 |
| `tool_completed` | 真实工具成功完成；有 Tool 关联字段、`succeeded: true`、安全 `output_summary` 和有界 `result_chars` |
| `tool_failed` | 真实工具失败；有安全 `error_code`，不含原始错误详情或原始输出 |
| `step_completed` | 步骤收尾。中断或受控停止时通过 `status` 说明实际状态，不能一律显示为成功 |
| `answer_delta` | 显式 Agent final-answer `ChatService.chat_stream()` provider chunk 提供的真实文本增量；按 `sequence` 顺序发送，不暴露模型 JSON，不补造 Token 数或 usage |
| `assistant_message` | legacy/非 streaming 兼容事件，携带一次完整真实回答；前端不得将其拆成伪造增量 |
| `run_completed` | `status=completed` 的真实终止事件 |
| `run_failed` | `status=failed` 的真实终止事件 |
| `run_timed_out` | `status=timed_out` 的真实终止事件 |
| `run_cancelled` | Runtime 确认外部取消后的真实终止事件 |
| `run_stopped` | 真实停止但不属于上述四类的终止事件，例如达到最大步数或 Token budget |
| `stream_error` | SSE 启动阶段错误帧；不代表 Runtime 已经产生 Run 终态 |

终止事件由 Runtime 的单次 `run_stopped` 映射而来，每个 Run 最多一个。Runtime 在
异常、超时或取消收尾时会补齐已开始但未完成的 `step_completed`，再发送终止事件。

`step_planned` 和 Tool 摘要字段均为可选新增字段，旧客户端可以忽略它们；旧的
`run_started`、`step_started`、Tool、Answer 和终止事件语义保持不变。

当前实现的 `stream_error` 最小负载为：

```json
{"event":"stream_error","thread_id":"...","error_code":"stream_setup_failed"}
```

它可能没有 `run_id` 或 `sequence`，因为 Runtime 可能尚未启动；`thread_id` 在会话
线程已解析时提供，未启用会话记忆时省略。前端解析器允许这种
启动阶段帧，缺失字段会归一化为内部安全值，客户端随后将其归类为
`AgentNetworkError`。普通 Run 事件仍要求真实的 `run_id` 和非负 `sequence`。
`stream_error` 只表示流无法启动或连接边界出错，不代表 Agent Run 已产生任何终态，
也不能替代 `run_failed`、`run_timed_out` 或 `run_cancelled`。

## Answer Delta 语义

`answer_delta.delta` 只能来自显式 final-answer `ChatService.chat_stream()` 消费到的
真实 provider chunk。Runtime 按事件顺序转发增量并累计完整回答；前端按 `sequence`
去重和拒绝乱序，不能从模型 JSON、完整回答或定时器自行拆分文本。空流不生成补充回答，
也不伪造 Token、usage、时间或耗时。Provider 在流中失败时，已收到的增量可以保留，
但终态必须反映真实失败；超时和取消同理，分别映射为 `run_timed_out` 或
`run_cancelled`，不能改写为成功。

增量内容与完整回答使用同一敏感字段清洗边界；SSE 不暴露 Prompt、模型 JSON、工具
原始输入/输出、Provider 原始响应、堆栈、内部路径、API Key 或其他内部决策数据。

## RAG 投影

`knowledge_search` 只复用同步 Agent API 已确认的安全投影。`rag_started` 表示真实
工具已经开始，状态为 `loading`；完成或失败事件携带 `rag` 时，状态可以是：

- `success_with_sources`
- `no_relevant_sources`
- `knowledge_base_empty`
- `rag_unavailable`
- `embedding_failed`
- `output_unavailable`
- `failed`

来源只包含安全边界内的 `document_id`、`chunk_id`、`chunk_index`、截断后的
`content`、真实 `distance` 和 `truncated`。服务不可用、空知识库、无相关结果、
Embedding 失败、输出截断或输出格式错误分别保留真实可区分状态；没有来源时不生成
文档名、URL、rank、引用编号或其他推断数据。检索内容仍是不可信参考材料。

## 取消、断连和错误

- 前端 `AbortController` 或“停止等待”只停止前端消费；除非收到真实
  `run_cancelled`，不得显示后端已取消。
- 服务端检测客户端断开后设置 Runtime 的 `cancel_event`。如果 Runtime 在断开前
  已发出终止事件，客户端可以按已收到的终止事件显示；断开本身不伪造终止事件。
- 网络中断显示 `connection_lost`，响应格式错误显示 `response_format_error`，
  二者都不等于 `failed` 或 `cancelled`。
- `stream_error` 只说明流无法启动，不说明 Agent 已运行、失败或取消。

## 不在阶段 6 范围

阶段 6 不实现精确 Token 统计/usage、回答内精确引用、MCP UI、持久化 Trace 查询、
复杂多 Agent 编排、事件历史回放或断线后的 Run 状态查询。`answer_delta` 是真实文本
增量，但不是精确 Token 计数；后端只提供经过边界控制的步骤和工具安全摘要，不提供
原始工具参数、原始工具输出、Provider 原始响应、模型内部推理、事件时间或耗时，前后端均不伪造这些数据。
