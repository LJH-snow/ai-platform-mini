export type PromptCase = {
  message: string
  expected_tool_calls?: string[] | null
  expected_answer_contains?: string | null
}

export type ComparisonRequest = {
  agent_id: string
  prompt_name: string
  baseline_version: number
  candidate_version: number
  cases?: PromptCase[]
}

export type ComparisonMetrics = {
  pass_rate: number
  task_completion_rate: number
  tool_call_accuracy: number | null
  average_steps: number | null
  average_latency_ms: number | null
  average_tokens: number | null
  total_tokens: number | null
}

export type ComparisonSummary = Omit<ComparisonRequest, 'cases'> & {
  id: number
  created_at: string
  agent_name: string
  model: string
  temperature: number
  max_steps: number
  tool_names: string[]
  task_set: 'default' | 'custom'
  dataset_id: string
  task_count: number
  regression_count: number
  improvement_count: number
  baseline: ComparisonMetrics
  candidate: ComparisonMetrics
  delta: ComparisonMetrics
}

export type CaseOutcome = {
  status: 'completed' | 'stopped' | 'error' | 'failed' | 'cancelled' | 'timed_out'
  passed: boolean
  tool_calls: string[]
  tools_matched: boolean | null
  answer_matched: boolean | null
  steps: number | null
  latency_ms: number
  total_tokens: number | null
  reason: string | null
}

export type ComparisonDetail = ComparisonSummary & {
  cases: {
    index: number
    expected_tool_calls: string[] | null
    check_answer: boolean
    change: 'regression' | 'improvement' | 'unchanged'
    baseline: CaseOutcome
    candidate: CaseOutcome
  }[]
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function strings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

const maybeNumber = (value: unknown): boolean => value === null || Number.isFinite(value)
const maybeBoolean = (value: unknown): boolean => value === null || typeof value === 'boolean'

function validMetrics(value: unknown): boolean {
  return (
    record(value) &&
    Number.isFinite(value.pass_rate) &&
    Number.isFinite(value.task_completion_rate) &&
    maybeNumber(value.tool_call_accuracy) &&
    maybeNumber(value.average_steps) &&
    maybeNumber(value.average_latency_ms) &&
    maybeNumber(value.average_tokens) &&
    maybeNumber(value.total_tokens)
  )
}

function validSummary(value: unknown): value is ComparisonSummary {
  return (
    record(value) &&
    Number.isSafeInteger(value.id) &&
    typeof value.prompt_name === 'string' &&
    typeof value.created_at === 'string' &&
    typeof value.agent_id === 'string' &&
    typeof value.agent_name === 'string' &&
    typeof value.model === 'string' &&
    Number.isFinite(value.temperature) &&
    Number.isInteger(value.max_steps) &&
    strings(value.tool_names) &&
    Number.isInteger(value.baseline_version) &&
    Number.isInteger(value.candidate_version) &&
    (value.task_set === 'default' || value.task_set === 'custom') &&
    typeof value.dataset_id === 'string' &&
    Number.isInteger(value.task_count) &&
    Number.isInteger(value.regression_count) &&
    Number.isInteger(value.improvement_count) &&
    validMetrics(value.baseline) &&
    validMetrics(value.candidate) &&
    validMetrics(value.delta)
  )
}

function validOutcome(value: unknown): boolean {
  return (
    record(value) &&
    typeof value.status === 'string' &&
    ['completed', 'stopped', 'error', 'failed', 'cancelled', 'timed_out'].includes(value.status) &&
    typeof value.passed === 'boolean' &&
    strings(value.tool_calls) &&
    maybeBoolean(value.tools_matched) &&
    maybeBoolean(value.answer_matched) &&
    maybeNumber(value.steps) &&
    Number.isFinite(value.latency_ms) &&
    maybeNumber(value.total_tokens) &&
    (value.reason === null || typeof value.reason === 'string')
  )
}

export function comparisonHistory(value: unknown): ComparisonSummary[] {
  if (!Array.isArray(value) || !value.every(validSummary))
    throw new Error('Invalid comparison history')
  return value
}

export function comparisonDetail(value: unknown): ComparisonDetail {
  if (
    !validSummary(value) ||
    !('cases' in value) ||
    !Array.isArray(value.cases) ||
    value.cases.length !== value.task_count ||
    !value.cases.every(
      (item: unknown) =>
        record(item) &&
        Number.isInteger(item.index) &&
        (item.expected_tool_calls === null || strings(item.expected_tool_calls)) &&
        typeof item.check_answer === 'boolean' &&
        (item.change === 'regression' ||
          item.change === 'improvement' ||
          item.change === 'unchanged') &&
        validOutcome(item.baseline) &&
        validOutcome(item.candidate),
    )
  ) {
    throw new Error('Invalid comparison detail')
  }
  return value as ComparisonDetail
}

// Null/omitted means skip the tool check. An empty array forbids all tool calls.
export function parsePromptCases(value: unknown): PromptCase[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > 10)
    throw new Error('评测集需要 1–10 条用例。')
  return value.map((item: unknown, index) => {
    const label = `用例 ${index + 1}`
    if (
      !record(item) ||
      typeof item.message !== 'string' ||
      !item.message.trim() ||
      [...item.message].length > 2000
    )
      throw new Error(`${label} 的问题需要 1–2000 个字符。`)
    if (
      Object.keys(item).some(
        (key) => !['message', 'expected_tool_calls', 'expected_answer_contains'].includes(key),
      )
    )
      throw new Error(`${label} 包含未知字段，请核对 JSON 格式。`)
    const data: PromptCase = { message: item.message }
    const answer = item.expected_answer_contains
    if (answer != null) {
      if (typeof answer !== 'string' || !answer.trim() || [...answer].length > 256)
        throw new Error(`${label} 的期望回答片段需要 1–256 个字符。`)
      data.expected_answer_contains = answer
    }
    const tools = item.expected_tool_calls
    if (tools != null) {
      if (
        !strings(tools) ||
        tools.length > 16 ||
        tools.some((tool) => !/^[A-Za-z0-9_.:-]{1,128}$/.test(tool)) ||
        new Set(tools).size !== tools.length
      )
        throw new Error(`${label} 最多指定 16 个不同工具，名称限 1–128 个字母、数字或 _ . : -。`)
      data.expected_tool_calls = tools
    }
    return data
  })
}
