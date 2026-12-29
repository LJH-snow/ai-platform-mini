import { MAX_AGENT_MAX_STEPS } from './types.ts'

export const MAX_AGENT_CORRECTIONS = 3

export const correctionReasons = {
  invalid_decision: '模型决策格式无效',
  invalid_tool_arguments: '工具参数不匹配',
  invalid_calculation: '计算表达式无效',
  tool_not_found: '请求的工具不可用',
  no_relevant_context: '没有找到相关资料',
} as const

export type AgentCorrection = {
  attempt: number
  limit: number
  reason: keyof typeof correctionReasons
}

export function calculationPreview(summary: string | null): string | null {
  if (!summary) return null
  return /^expression: ([0-9 +*/().%×÷^−-]{1,42})$/u.exec(summary)?.[1]?.trim() || null
}

// Project the same three fields from live events, synchronous runs and saved history.
export function readCorrection(value: unknown, stepIndex: unknown): AgentCorrection | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  const { attempt, limit, reason } = value as Record<string, unknown>
  if (
    typeof stepIndex !== 'number' ||
    !Number.isInteger(stepIndex) ||
    stepIndex > MAX_AGENT_MAX_STEPS ||
    typeof attempt !== 'number' ||
    !Number.isInteger(attempt) ||
    attempt < 1 ||
    attempt >= stepIndex ||
    typeof limit !== 'number' ||
    !Number.isInteger(limit) ||
    attempt > limit ||
    limit > MAX_AGENT_CORRECTIONS ||
    typeof reason !== 'string' ||
    !Object.hasOwn(correctionReasons, reason)
  )
    return null
  return { attempt, limit, reason: reason as AgentCorrection['reason'] }
}

export function correctionStopMessage(reason: string | null): string | null {
  switch (reason) {
    case 'correction_limit_reached':
      return '已达到自动纠错上限。请检查输入或工具配置后再运行。'
    case 'repeated_tool_call':
      return '模型再次选择了相同的工具和参数，系统已拦截这次调用。'
    case 'tool_failed':
      return '工具调用失败，已停止自动纠错。请核对工具权限和执行结果。'
    default:
      return null
  }
}
