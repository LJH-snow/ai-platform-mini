import { isAgentRunApiStatus, isApprovalId } from './api-types.ts'
import { adaptAgentRunResponse } from './adapter.ts'
import { MAX_AGENT_CORRECTIONS, readCorrection } from './correction.ts'
import { AgentStreamFormatError, readAgentSse, type AgentStreamEvent } from './stream.ts'
import type {
  AgentRagApiErrorCode,
  AgentRagApiStatus,
  AgentRunApiRequest,
  AgentRunApiResponse,
  AgentToolApiErrorCode,
} from './api-types.ts'
import {
  DEFAULT_AGENT_MAX_STEPS,
  DEFAULT_AGENT_TIMEOUT_SECONDS,
  DEFAULT_AGENT_TOKEN_BUDGET,
  MAX_AGENT_MAX_STEPS,
  MAX_AGENT_TIMEOUT_SECONDS,
  MAX_AGENT_TOKEN_BUDGET,
  MIN_AGENT_MAX_STEPS,
  MIN_AGENT_TOKEN_BUDGET,
  type AgentRun,
  type AgentRunInput,
} from './types.ts'

export type AgentClientOptions = {
  apiBaseUrl?: string
  apiKey?: string
  fetchImpl?: typeof fetch
}

export type AgentClient = {
  runAgent: (input: AgentRunInput, signal: AbortSignal) => Promise<AgentRun>
  streamAgent?: (
    input: AgentRunInput,
    handlers: { onEvent: (event: AgentStreamEvent) => void },
    signal: AbortSignal,
  ) => Promise<void>
}

export class AgentBackendError extends Error {
  readonly status: number
  readonly code: string | null
  readonly threadId: string | null

  constructor(
    message: string,
    status: number,
    code: string | null,
    threadId: string | null = null,
  ) {
    super(message)
    this.name = 'AgentBackendError'
    this.status = status
    this.code = code
    this.threadId = threadId
  }
}

export class AgentNetworkError extends Error {
  readonly threadId: string | null

  constructor(message = '无法连接 Agent 服务，请检查网络后重试。', threadId: string | null = null) {
    super(message)
    this.name = 'AgentNetworkError'
    this.threadId = threadId
  }
}

export class AgentResponseError extends Error {
  constructor(message = 'Agent 服务返回了无法识别的响应。') {
    super(message)
    this.name = 'AgentResponseError'
  }
}

type ErrorPayload = { code?: unknown; thread_id?: unknown }

const joinUrl = (baseUrl: string | undefined, path: string): string => {
  if (!baseUrl) {
    return path
  }
  return `${baseUrl.replace(/\/$/, '')}${path}`
}

const assertAgentRunParameters = (input: AgentRunInput): void => {
  if (
    input.tokenBudget !== undefined &&
    (!Number.isInteger(input.tokenBudget) ||
      input.tokenBudget < MIN_AGENT_TOKEN_BUDGET ||
      input.tokenBudget > MAX_AGENT_TOKEN_BUDGET)
  ) {
    throw new RangeError(
      `token_budget 必须是 ${MIN_AGENT_TOKEN_BUDGET} 到 ${MAX_AGENT_TOKEN_BUDGET} 之间的整数。`,
    )
  }
  if (
    input.maxSteps !== undefined &&
    (!Number.isInteger(input.maxSteps) ||
      input.maxSteps < MIN_AGENT_MAX_STEPS ||
      input.maxSteps > MAX_AGENT_MAX_STEPS)
  ) {
    throw new RangeError(
      `max_steps 必须是 ${MIN_AGENT_MAX_STEPS} 到 ${MAX_AGENT_MAX_STEPS} 之间的整数。`,
    )
  }
  if (
    input.maxCorrections !== undefined &&
    (!Number.isInteger(input.maxCorrections) ||
      input.maxCorrections < 0 ||
      input.maxCorrections > MAX_AGENT_CORRECTIONS)
  ) {
    throw new RangeError(`max_corrections 必须是 0 到 ${MAX_AGENT_CORRECTIONS} 之间的整数。`)
  }
  if (
    input.timeoutSeconds !== undefined &&
    (typeof input.timeoutSeconds !== 'number' ||
      !Number.isFinite(input.timeoutSeconds) ||
      input.timeoutSeconds <= 0 ||
      input.timeoutSeconds > MAX_AGENT_TIMEOUT_SECONDS)
  ) {
    throw new RangeError(
      `timeout_seconds 必须是大于 0 且不超过 ${MAX_AGENT_TIMEOUT_SECONDS} 的数字。`,
    )
  }
}

const agentRequestBody = (input: AgentRunInput): AgentRunApiRequest => {
  assertAgentRunParameters(input)
  return {
    message: input.message,
    history: input.history,
    ...(input.threadId ? { thread_id: input.threadId } : {}),
    token_budget: input.tokenBudget ?? DEFAULT_AGENT_TOKEN_BUDGET,
    max_steps: input.maxSteps ?? DEFAULT_AGENT_MAX_STEPS,
    ...(input.maxCorrections ? { max_corrections: input.maxCorrections } : {}),
    timeout_seconds: input.timeoutSeconds ?? DEFAULT_AGENT_TIMEOUT_SECONDS,
    ...(input.preset ? { preset: input.preset } : {}),
  }
}

const safeBackendMessage = (status: number): string => {
  if (status === 401 || status === 403) {
    return 'Agent 请求未通过鉴权，请检查运行时凭据。'
  }
  if (status === 408 || status === 504) {
    return 'Agent 请求超时，请稍后重试。'
  }
  if (status === 429) {
    return 'Agent 请求过于频繁，请稍后重试。'
  }
  if (status >= 500) {
    return 'Agent 服务暂时不可用，请稍后重试。'
  }
  return `Agent 请求失败（HTTP ${status}）。`
}

const getErrorPayload = async (response: Response): Promise<ErrorPayload> => {
  try {
    const value = (await response.json()) as ErrorPayload
    return value
  } catch {
    return {}
  }
}

const isNullableString = (value: unknown): value is string | null =>
  typeof value === 'string' || value === null

const isOptionalNullableString = (value: unknown): value is string | null | undefined =>
  value === undefined || isNullableString(value)

const isNullableNumber = (value: unknown): value is number | null =>
  (typeof value === 'number' && Number.isFinite(value) && value >= 0) || value === null

const isOptionalNullableNumber = (value: unknown): value is number | null | undefined =>
  value === undefined || isNullableNumber(value)

const ragStatuses = new Set<AgentRagApiStatus>([
  'loading',
  'success_with_sources',
  'no_relevant_sources',
  'knowledge_base_empty',
  'rag_unavailable',
  'embedding_failed',
  'output_unavailable',
  'failed',
])
const ragErrorCodes = new Set<AgentRagApiErrorCode>([
  'invalid_query',
  'no_relevant_context',
  'knowledge_base_empty',
  'rag_storage_unavailable',
  'embedding_unavailable',
  'embedding_failed',
  'rag_unavailable',
  'output_truncated',
  'output_malformed',
  'failed',
])
const toolErrorCodes = new Set<AgentToolApiErrorCode>([
  'invalid_calculation',
  'invalid_tool_arguments',
  'tool_permission_denied',
  'tool_timeout',
  'tool_output_too_large',
  'tool_not_found',
  'tool_execution_failed',
])

const isNullableBoolean = (value: unknown): value is boolean | null =>
  typeof value === 'boolean' || value === null

const isOptionalNullableBoolean = (value: unknown): value is boolean | null | undefined =>
  value === undefined || isNullableBoolean(value)

const isApiRagReference = (value: unknown): boolean => {
  if (typeof value !== 'object' || value === null) return false
  const reference = value as Record<string, unknown>
  return (
    isOptionalNullableString(reference.document_id) &&
    isOptionalNullableString(reference.chunk_id) &&
    isOptionalNullableNumber(reference.chunk_index) &&
    (reference.chunk_index === undefined ||
      reference.chunk_index === null ||
      (typeof reference.chunk_index === 'number' &&
        Number.isInteger(reference.chunk_index) &&
        reference.chunk_index <= 1_000_000)) &&
    isOptionalNullableString(reference.content) &&
    isOptionalNullableNumber(reference.distance) &&
    (reference.distance === undefined ||
      reference.distance === null ||
      (typeof reference.distance === 'number' && reference.distance <= 2)) &&
    isOptionalNullableBoolean(reference.truncated)
  )
}

const isApiRag = (value: unknown): boolean => {
  if (typeof value !== 'object' || value === null) return false
  const rag = value as Record<string, unknown>
  return (
    typeof rag.status === 'string' &&
    ragStatuses.has(rag.status as AgentRagApiStatus) &&
    isOptionalNullableString(rag.warning) &&
    (rag.error_code === undefined ||
      rag.error_code === null ||
      (typeof rag.error_code === 'string' &&
        ragErrorCodes.has(rag.error_code as AgentRagApiErrorCode))) &&
    Array.isArray(rag.references) &&
    rag.references.every(isApiRagReference)
  )
}

const isApiToolCall = (value: unknown): boolean => {
  if (typeof value !== 'object' || value === null) return false
  const call = value as Record<string, unknown>
  const ragIsAllowed =
    call.name === 'knowledge_search'
      ? call.rag === undefined || call.rag === null || isApiRag(call.rag)
      : call.rag === undefined || call.rag === null
  return (
    typeof call.call_id === 'string' &&
    typeof call.name === 'string' &&
    isNullableBoolean(call.succeeded) &&
    isNullableBoolean(call.truncated) &&
    (typeof call.error_code === 'string' || call.error_code === null) &&
    (call.error_code === null || toolErrorCodes.has(call.error_code as AgentToolApiErrorCode)) &&
    (typeof call.error_message === 'string' || call.error_message === null) &&
    ragIsAllowed
  )
}

const isApiStep = (value: unknown): boolean => {
  if (typeof value !== 'object' || value === null) return false
  const step = value as Record<string, unknown>
  return (
    typeof step.index === 'number' &&
    Number.isInteger(step.index) &&
    step.index >= 1 &&
    ['final_answer', 'tool_call', 'invalid'].includes(String(step.decision_kind)) &&
    Array.isArray(step.tool_names) &&
    step.tool_names.every((name) => typeof name === 'string') &&
    (typeof step.tool_succeeded === 'boolean' || step.tool_succeeded === null) &&
    (step.tool_calls === undefined ||
      step.tool_calls === null ||
      (Array.isArray(step.tool_calls) && step.tool_calls.every(isApiToolCall)))
  )
}

const isApiEvent = (value: unknown): boolean => {
  if (typeof value !== 'object' || value === null) return false
  const event = value as Record<string, unknown>
  const stepIndex = event.step_index
  return (
    typeof event.kind === 'string' &&
    (event.kind !== 'correction_started' || readCorrection(event.correction, stepIndex) !== null) &&
    (stepIndex === null ||
      (typeof stepIndex === 'number' && Number.isInteger(stepIndex) && stepIndex >= 1)) &&
    (event.status === null || isAgentRunApiStatus(event.status)) &&
    isNullableString(event.stop_reason)
  )
}

const isApiResponse = (value: unknown): value is AgentRunApiResponse => {
  if (typeof value !== 'object' || value === null) {
    return false
  }
  const response = value as Record<string, unknown>
  const usage = response.usage
  if (typeof usage !== 'object' || usage === null) {
    return false
  }
  const usageRecord = usage as Record<string, unknown>
  return (
    typeof response.run_id === 'string' &&
    isOptionalNullableString(response.thread_id) &&
    isAgentRunApiStatus(response.status) &&
    (response.status !== 'waiting_approval' ||
      (isApprovalId(response.approval_id) && response.stop_reason === 'approval_required')) &&
    isNullableString(response.answer) &&
    typeof response.stop_reason === 'string' &&
    Array.isArray(response.steps) &&
    response.steps.every(isApiStep) &&
    Array.isArray(response.events) &&
    response.events.every(isApiEvent) &&
    isNullableNumber(usageRecord.prompt_tokens) &&
    isNullableNumber(usageRecord.completion_tokens) &&
    isNullableNumber(usageRecord.total_tokens) &&
    typeof usageRecord.estimated === 'boolean'
  )
}

export function createAgentClient(options: AgentClientOptions = {}): AgentClient {
  const fetchImpl = options.fetchImpl ?? fetch

  return {
    async runAgent(input, signal) {
      const body = agentRequestBody(input)

      let response: Response
      try {
        response = await fetchImpl(joinUrl(options.apiBaseUrl, '/api/v1/agent/runs'), {
          method: 'POST',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            ...(options.apiKey ? { Authorization: `Bearer ${options.apiKey}` } : {}),
          },
          body: JSON.stringify(body),
          signal,
        })
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') {
          throw error
        }
        throw new AgentNetworkError()
      }

      if (!response.ok) {
        const payload = await getErrorPayload(response)
        throw new AgentBackendError(
          safeBackendMessage(response.status),
          response.status,
          typeof payload.code === 'string' ? payload.code : null,
          typeof payload.thread_id === 'string' ? payload.thread_id : null,
        )
      }

      let payload: unknown
      try {
        payload = (await response.json()) as unknown
      } catch {
        throw new AgentResponseError()
      }
      if (!isApiResponse(payload)) {
        throw new AgentResponseError()
      }
      return adaptAgentRunResponse(payload)
    },
    async streamAgent(input, handlers, signal) {
      const body = agentRequestBody(input)
      let response: Response
      try {
        response = await fetchImpl(joinUrl(options.apiBaseUrl, '/api/v1/agent/runs/stream'), {
          method: 'POST',
          headers: {
            Accept: 'text/event-stream',
            'Content-Type': 'application/json',
            ...(options.apiKey ? { Authorization: `Bearer ${options.apiKey}` } : {}),
          },
          body: JSON.stringify(body),
          signal,
        })
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') throw error
        throw new AgentNetworkError()
      }
      if (!response.ok) {
        const payload = await getErrorPayload(response)
        throw new AgentBackendError(
          safeBackendMessage(response.status),
          response.status,
          typeof payload.code === 'string' ? payload.code : null,
          typeof payload.thread_id === 'string' ? payload.thread_id : null,
        )
      }
      if (!response.body) throw new AgentStreamFormatError()
      try {
        for await (const event of readAgentSse(response)) {
          if (event.event === 'stream_error') {
            throw new AgentNetworkError(undefined, event.thread_id ?? null)
          }
          handlers.onEvent(event)
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') throw error
        if (error instanceof AgentStreamFormatError) throw error
        if (error instanceof AgentNetworkError) throw error
        throw new AgentNetworkError()
      }
    },
  }
}
