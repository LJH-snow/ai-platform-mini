import { isAgentRunApiStatus, isApprovalId, type AgentRunApiStatus } from '../agent/api-types.ts'
import type { AgentClientOptions } from '../agent/client.ts'

const statuses = ['pending', 'executing', 'approved', 'rejected', 'expired', 'failed'] as const
export type ApprovalStatus = (typeof statuses)[number]
export type Decision = 'approve' | 'reject'

export interface ApprovalSummary {
  id: string
  run_id: string
  step_index: number
  tool_name: string
  risk_level: 'medium' | 'high'
  status: ApprovalStatus
  requester_id: string
  created_at: string
  expires_at: string
  decided_by: string | null
  decided_at: string | null
  can_approve: boolean
  can_reject: boolean
}

export type ApprovalTarget = Pick<ApprovalSummary, 'id' | 'run_id'>

interface ResumeResult {
  run_id: string
  status: AgentRunApiStatus
  stop_reason: string
  answer: string | null
  approval_id: string | null
  total_tokens: number | null
}

export interface ApprovalDetail extends ApprovalSummary {
  argument_preview: string | null
  feedback: string | null
  result: ResumeResult | null
}

export interface ApprovalClient {
  list: (pendingOnly: boolean, signal: AbortSignal) => Promise<ApprovalSummary[]>
  get: (id: string, signal: AbortSignal) => Promise<ApprovalDetail>
  decide: (id: string, action: Decision, feedback: string) => Promise<ApprovalDetail>
}

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const text = (value: unknown): value is string => typeof value === 'string' && !!value.trim()
const nullable = (value: unknown): value is string | null =>
  value === null || typeof value === 'string'
const timestamp = (value: unknown): boolean => text(value) && Number.isFinite(Date.parse(value))

function validSummary(value: unknown): value is ApprovalSummary {
  return (
    record(value) &&
    isApprovalId(value.id) &&
    text(value.run_id) &&
    typeof value.step_index === 'number' &&
    Number.isSafeInteger(value.step_index) &&
    value.step_index > 0 &&
    text(value.tool_name) &&
    (value.risk_level === 'medium' || value.risk_level === 'high') &&
    statuses.some((status) => status === value.status) &&
    text(value.requester_id) &&
    timestamp(value.created_at) &&
    timestamp(value.expires_at) &&
    nullable(value.decided_by) &&
    (value.decided_at === null || timestamp(value.decided_at)) &&
    typeof value.can_approve === 'boolean' &&
    typeof value.can_reject === 'boolean'
  )
}

function validResult(value: unknown, runId: string): value is ResumeResult {
  return (
    record(value) &&
    value.run_id === runId &&
    isAgentRunApiStatus(value.status) &&
    text(value.stop_reason) &&
    nullable(value.answer) &&
    (value.status === 'waiting_approval'
      ? isApprovalId(value.approval_id) && value.stop_reason === 'approval_required'
      : value.approval_id == null) &&
    (value.total_tokens === null ||
      (typeof value.total_tokens === 'number' &&
        Number.isSafeInteger(value.total_tokens) &&
        value.total_tokens >= 0))
  )
}

export class ApprovalError extends Error {}

function detail(value: unknown, id: string): ApprovalDetail {
  if (
    !record(value) ||
    !validSummary(value) ||
    value.id !== id ||
    !nullable(value.argument_preview) ||
    !nullable(value.feedback) ||
    !(value.result === null || validResult(value.result, value.run_id)) ||
    value.result?.approval_id === id
  ) {
    throw new ApprovalError('审批详情不完整或与所选请求不符，请刷新。')
  }
  return {
    ...value,
    argument_preview: value.argument_preview,
    feedback: value.feedback,
    result: value.result,
  }
}

const errors: Record<number, string> = {
  401: '请登录后查看审批。',
  403: '当前账号没有此审批权限，请检查工作空间和登录凭证。',
  404: '审批请求不存在或当前工作空间无法访问。',
  409: '该请求已处理或正在执行，请刷新查看最新状态。',
  410: '审批已过期，无法继续操作。',
  422: '请检查审批意见和工具权限。',
  429: '请求频率或用量已达上限，请刷新检查审批状态。',
}

export function createApprovalClient(options: AgentClientOptions): ApprovalClient {
  const fetchImpl = options.fetchImpl ?? fetch
  const base = (options.apiBaseUrl ?? '').replace(/\/$/, '') + '/api/v1/agent/approvals'
  const request = async (
    suffix: string,
    signal?: AbortSignal,
    body?: { feedback?: string },
  ): Promise<unknown> => {
    const response = await fetchImpl(base + suffix, {
      method: body ? 'POST' : 'GET',
      signal,
      headers: {
        Accept: 'application/json',
        ...(options.apiKey ? { Authorization: 'Bearer ' + options.apiKey } : {}),
        ...(body ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
    })
    if (!response.ok)
      throw new ApprovalError(errors[response.status] ?? '审批服务暂不可用，请刷新核实结果。')
    return response.json()
  }
  return {
    async list(pendingOnly, signal) {
      const data = await request(pendingOnly ? '?status=pending' : '', signal)
      if (!Array.isArray(data) || !data.every(validSummary))
        throw new ApprovalError('审批列表格式无效。')
      return data.filter((item) => pendingOnly === (item.status === 'pending'))
    },
    async get(id, signal) {
      return detail(await request('/' + encodeURIComponent(id), signal), id)
    },
    async decide(id, action, feedback) {
      const value = detail(
        await request(
          '/' + encodeURIComponent(id) + '/' + action,
          undefined,
          feedback ? { feedback } : {},
        ),
        id,
      )
      if (value.status === 'pending') throw new ApprovalError('审批尚未确认，请刷新核实结果。')
      return value
    },
  }
}
