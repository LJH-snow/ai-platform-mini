import type { AgentClientOptions } from '../agent/client.ts'
import { normalizeStopReason } from '../agent/adapter.ts'
import { MAX_AGENT_CORRECTIONS } from '../agent/correction.ts'
import type { ComparisonRequest } from '../platform/prompt-comparison.ts'

export const PAGE_SIZE = 20
export const stateLabels = {
  queued: '排队中',
  running: '执行中',
  cancelling: '正在取消',
  finalizing: '保存中',
  waiting_approval: '等待审批',
  resuming: '审批后执行中',
  completed: '已完成',
  stopped: '已停止',
  failed: '失败',
  timed_out: '已超时',
  cancelled: '已取消',
} as const

export const failureLabels = {
  access_revoked: '提交凭证、工作空间权限或评测权益不可用。',
  resource_missing: '所选 Agent 或 Prompt 版本已不可用。',
  quota_exceeded: '配额不足，任务已停止。',
  provider_failed: '模型或检索服务调用失败。',
  invalid_request: '任务配置已失效，请检查后重新提交。',
  interrupted: '执行意外中断，工具可能已经生效。请核实后再提交。',
  queue_expired: '排队已超过一小时，任务未执行。',
  execution_failed: '后台执行失败，请核实执行结果。',
} as const

const stages = ['pending', 'decision', 'tool', 'correction', 'answer', 'evaluation'] as const
export type TaskRequest =
  | { kind: 'agent_run'; input: { message: string; max_corrections?: number; preset?: 'rag' } }
  | { kind: 'prompt_comparison'; input: ComparisonRequest }
export type TaskKind = TaskRequest['kind']
export type TaskFilter = TaskKind | 'all'
export type TaskStatus = keyof typeof stateLabels
export type TaskSummary = {
  id: string
  kind: TaskKind
  status: TaskStatus
  error_code: keyof typeof failureLabels | null
  progress: {
    stage: (typeof stages)[number]
    current: number
    total: number | null
    corrections: number
  }
  created_at: string
  updated_at: string
  started_at: string | null
  finished_at: string | null
}
export type TaskResult = {
  run_id: string | null
  approval_id: string | null
  comparison_id: number | null
  stop_reason: string | null
  total_tokens: number | null
  answer: string | null
  answer_truncated: boolean
  replay_available: boolean
}
export type TaskDetail = TaskSummary & { result: TaskResult | null }
export type TaskClient = {
  list: (filter: TaskFilter, offset: number, signal: AbortSignal) => Promise<TaskSummary[]>
  get: (id: string, signal: AbortSignal) => Promise<TaskDetail>
  submit: (input: TaskRequest, token: string, signal: AbortSignal) => Promise<TaskSummary>
  cancel: (id: string, signal: AbortSignal) => Promise<TaskSummary>
}

const messages: Record<number, string> = {
  401: '请先登录或配置有效的用户凭证。',
  403: '当前凭证或工作空间角色没有此操作的权限。',
  404: '任务不存在，或已超出可查看范围。',
  409: '任务状态已变化或提交编号冲突，请刷新核实。',
  422: '请检查任务类型、输入长度和运行参数。',
  429: '队列已满或请求过于频繁，请稍后重试。',
  503: '后台任务服务暂不可用。',
}
export class TaskClientError extends Error {
  readonly status: number
  constructor(status = 0) {
    super(messages[status] ?? '无法确认任务状态，请到任务中心刷新核实。')
    this.status = status
  }
}
export const taskError = (error: unknown): string =>
  error instanceof TaskClientError ? error.message : new TaskClientError().message
export const isActive = (status: TaskStatus): boolean =>
  ['queued', 'running', 'cancelling', 'finalizing', 'waiting_approval', 'resuming'].includes(status)
const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const validId = (value: unknown): value is string =>
  typeof value === 'string' && /^[a-f0-9]{32}$/.test(value)
const count = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
const date = (value: unknown): value is string =>
  typeof value === 'string' && Number.isFinite(Date.parse(value))
const known = <T extends object>(choices: T, value: unknown): value is keyof T & string =>
  typeof value === 'string' && Object.hasOwn(choices, value)

function summary(value: unknown, expectedId?: string): TaskSummary {
  if (!record(value) || !record(value.progress)) throw new TaskClientError()
  const { id, kind, status, error_code, created_at, started_at, updated_at, finished_at } = value
  const { stage, current, total, corrections } = value.progress
  if (
    !validId(id) ||
    (expectedId !== undefined && id !== expectedId) ||
    (kind !== 'agent_run' && kind !== 'prompt_comparison') ||
    !known(stateLabels, status) ||
    (error_code !== null && !known(failureLabels, error_code)) ||
    !date(created_at) ||
    !date(updated_at) ||
    (started_at !== null && !date(started_at)) ||
    (finished_at !== null && !date(finished_at)) ||
    !stages.some((key) => key === stage) ||
    !count(current) ||
    (total !== null && (!count(total) || total < 1 || current > total)) ||
    !count(corrections) ||
    corrections > MAX_AGENT_CORRECTIONS
  )
    throw new TaskClientError()
  return {
    id,
    kind,
    status,
    error_code,
    created_at,
    updated_at,
    started_at,
    finished_at,
    progress: { stage: stage as (typeof stages)[number], current, total, corrections },
  }
}

function detail(value: unknown, id: string): TaskDetail {
  const item = summary(value, id)
  if (!record(value)) throw new TaskClientError()
  const result = value.result
  if (result === null && !['completed', 'waiting_approval', 'resuming'].includes(item.status))
    return { ...item, result: null }
  if (!record(result)) throw new TaskClientError()
  const {
    run_id,
    approval_id,
    comparison_id,
    stop_reason,
    total_tokens,
    answer,
    answer_truncated,
    replay_available,
  } = result
  if (
    (run_id !== null && !validId(run_id)) ||
    (approval_id !== null && !validId(approval_id)) ||
    (comparison_id !== null && (!count(comparison_id) || comparison_id === 0)) ||
    (item.kind === 'agent_run'
      ? run_id === null || comparison_id !== null
      : run_id !== null || comparison_id === null || answer !== null) ||
    (item.status === 'waiting_approval' || item.status === 'resuming'
      ? item.kind !== 'agent_run' ||
        approval_id === null ||
        answer !== null ||
        stop_reason !== (item.status === 'waiting_approval' ? 'approval_required' : null)
      : approval_id !== null) ||
    (answer !== null && (typeof answer !== 'string' || Array.from(answer).length > 1200)) ||
    (total_tokens !== null && !count(total_tokens)) ||
    (stop_reason !== null && typeof stop_reason !== 'string') ||
    typeof answer_truncated !== 'boolean' ||
    typeof replay_available !== 'boolean'
  )
    throw new TaskClientError()
  return {
    ...item,
    result: {
      run_id,
      approval_id,
      comparison_id,
      stop_reason: normalizeStopReason(stop_reason),
      total_tokens,
      answer,
      answer_truncated,
      replay_available,
    },
  }
}

export function createTaskClient(options: AgentClientOptions = {}): TaskClient {
  const fetchImpl = options.fetchImpl ?? fetch
  const base = (options.apiBaseUrl ?? '').replace(/\/$/, '') + '/api/v1/tasks'
  async function request(
    path: string,
    method: 'POST' | 'GET',
    signal: AbortSignal,
    submission?: { data: TaskRequest; token: string },
  ): Promise<unknown> {
    const response = await fetchImpl(base + path, {
      method,
      signal,
      cache: 'no-store',
      headers: {
        Accept: 'application/json',
        ...(options.apiKey ? { Authorization: 'Bearer ' + options.apiKey } : {}),
        ...(submission
          ? { 'Content-Type': 'application/json', 'Idempotency-Key': submission.token }
          : {}),
      },
      ...(submission ? { body: JSON.stringify(submission.data) } : {}),
    })
    if (!response.ok) throw new TaskClientError(response.status)
    return response.json()
  }
  return {
    async list(filter, offset, signal) {
      const params = new URLSearchParams({ limit: String(PAGE_SIZE + 1), offset: String(offset) })
      if (filter !== 'all') params.set('kind', filter)
      const list = await request('?' + params.toString(), 'GET', signal)
      if (!Array.isArray(list) || list.length > PAGE_SIZE + 1) throw new TaskClientError()
      const tasks = list.map((item: unknown) => summary(item))
      if (
        new Set(tasks.map((task) => task.id)).size !== tasks.length ||
        tasks.some((task) => filter !== 'all' && task.kind !== filter)
      )
        throw new TaskClientError()
      return tasks
    },
    async get(id, signal) {
      if (!validId(id)) throw new TaskClientError()
      return detail(await request('/' + id, 'GET', signal), id)
    },
    async submit(input, token, signal) {
      const item = summary(await request('', 'POST', signal, { data: input, token }))
      if (item.kind !== input.kind) throw new TaskClientError()
      return item
    },
    async cancel(id, signal) {
      if (!validId(id)) throw new TaskClientError()
      const item = summary(await request('/' + id + '/cancel', 'POST', signal), id)
      if (item.status !== 'cancelled' && item.status !== 'cancelling') throw new TaskClientError()
      return item
    },
  }
}
