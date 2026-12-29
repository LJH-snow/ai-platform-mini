import { useEffect, useRef, useState, type JSX } from 'react'
import { formatAgentTimestamp } from '../agent/time.ts'
import { correctionStopMessage } from '../agent/correction.ts'
import { PromptComparisonResult } from '../platform/PromptComparisonResult.tsx'
import type { ConfigClient } from '../platform/config-client.ts'
import type { ComparisonDetail } from '../platform/prompt-comparison.ts'
import {
  failureLabels,
  isActive,
  stateLabels,
  taskError,
  type TaskClient,
  type TaskSummary,
  type TaskDetail,
} from './client.ts'

export type TaskActions = {
  client: TaskClient
  config: Pick<ConfigClient, 'getPromptComparison'>
  onOpenApproval: (id: string, runId: string) => void
  onOpenRun: (id: string) => void
  readOnly: boolean
}
type Props = TaskActions & {
  task: TaskSummary
  refresh: (receipt?: TaskSummary) => void
  version: number
}

function Report({ config, id }: { config: TaskActions['config']; id: number }): JSX.Element {
  const [report, setReport] = useState<ComparisonDetail | null>(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    let active = true
    void config
      .getPromptComparison(id)
      .then((value) => {
        if (!active) return
        if (value.id === id) setReport(value)
        else setError(true)
      })
      .catch(() => {
        if (active) setError(true)
      })
    return () => {
      active = false
    }
  }, [config, id])
  if (error)
    return (
      <p className="taskAlert" role="alert">
        无法读取评测报告，请重新打开。
      </p>
    )
  return report ? <PromptComparisonResult report={report} /> : <p role="status">正在读取报告…</p>
}

function progressHint(job: TaskSummary): string {
  if (job.error_code) return failureLabels[job.error_code]
  switch (job.status) {
    case 'queued':
      return '等待空闲的执行名额。任务开始前可以取消。'
    case 'cancelling':
      return '已发送取消请求，正在等待当前步骤结束。'
    case 'cancelled':
      return job.started_at
        ? '已停止后续执行。已产生的用量和工具操作会保留。'
        : '任务已在排队时取消，没有开始执行。'
    case 'waiting_approval':
      return '工具尚未执行，请在审批中心核对请求或拒绝执行。'
    case 'resuming':
      return '审批已受理，正在恢复原任务，请勿重复操作。'
    case 'finalizing':
      return '正在保存结果，此时不能取消。'
    case 'completed':
      return job.kind === 'prompt_comparison' ? '评测已完成，报告已保存。' : '执行已完成。'
    case 'timed_out':
      return '已达到运行时间上限。'
    case 'failed':
      return '任务未能完成，请核实工具执行状态。'
    case 'stopped':
      return '运行已停止。'
    case 'running':
      switch (job.progress.stage) {
        case 'tool':
          return '正在调用工具'
        case 'correction':
          return '正在重新规划'
        case 'decision':
          return '正在生成决策'
        case 'evaluation':
          return '正在对比两个版本'
        case 'answer':
          return '正在整理回答'
        default:
          return '正在准备运行'
      }
  }
}

function stopMessage(reason: string | null): string | null {
  switch (reason) {
    case 'approval_expired':
      return '审批已过期，待批工具未执行。'
    case 'approval_rejected':
      return '审批已拒绝，待批工具未执行。'
    case 'approval_failed':
      return '审批后恢复失败，请先核实工具实际执行情况。'
    case 'token_budget_exceeded':
      return 'Token 预算耗尽或用量不完整，运行已停止。'
    case 'max_steps':
      return '已达到最大运行步数。'
    default:
      return correctionStopMessage(reason)
  }
}

export function TaskPanel({
  client,
  config,
  task,
  version,
  refresh,
  readOnly,
  onOpenRun,
  onOpenApproval,
}: Props): JSX.Element {
  const [detail, setDetail] = useState<TaskDetail | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [saving, setSaving] = useState(false)
  const [showReport, setShowReport] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const decision = useRef<AbortController | null>(null)
  const needsResult =
    !isActive(task.status) || task.status === 'waiting_approval' || task.status === 'resuming'

  useEffect(() => {
    if (!needsResult) return
    const controller = new AbortController()
    setFailure(null)
    void client
      .get(task.id, controller.signal)
      .then((value) => {
        if (controller.signal.aborted) return
        if (value.kind !== task.kind || value.id !== task.id) throw new Error()
        setDetail(value)
      })
      .catch((error) => {
        if (controller.signal.aborted) return
        setDetail(null)
        setFailure(taskError(error))
      })
    return () => controller.abort()
  }, [client, task.id, task.kind, task.status, task.updated_at, needsResult, version])

  useEffect(() => () => decision.current?.abort(), [])
  const job = task
  const result =
    detail?.updated_at === task.updated_at && detail.status === task.status ? detail.result : null
  const cancel = async (): Promise<void> => {
    if (decision.current || readOnly) return
    const controller = new AbortController()
    decision.current = controller
    setSaving(true)
    setActionError(null)
    let receipt: TaskSummary | undefined
    try {
      receipt = await client.cancel(job.id, controller.signal)
    } catch (error) {
      if (!controller.signal.aborted) setActionError(taskError(error))
    } finally {
      if (!controller.signal.aborted) {
        decision.current = null
        setSaving(false)
        setConfirm(false)
        refresh(receipt)
      }
    }
  }
  const canCancel = !readOnly && (job.status === 'queued' || job.status === 'running')
  const progress = job.progress
  const reason = stopMessage(result?.stop_reason ?? null)
  return (
    <article className="taskPanel" aria-label="任务详情">
      <div className="taskRow">
        <h3>{job.kind === 'agent_run' ? 'Agent 运行' : 'Prompt 版本对比'}</h3>
        <span className={'taskState taskState-' + job.status}>{stateLabels[job.status]}</span>
      </div>
      <p className="taskIdentifier">
        任务编号 <code>{job.id}</code>
      </p>
      <div className="taskProgress" role="status" aria-live="polite">
        {job.kind === 'agent_run' && progress.current > 0 && (
          <div className="taskRow">
            <strong>第 {progress.current} 步</strong>
            {progress.corrections > 0 && <span>已纠错 {progress.corrections} 次</span>}
          </div>
        )}
        {job.kind === 'prompt_comparison' && progress.total !== null && (
          <>
            <span>
              已评测{' '}
              <strong>
                {progress.current} / {progress.total}
              </strong>{' '}
              次
            </span>
            <progress aria-label="版本评测进度" value={progress.current} max={progress.total} />
          </>
        )}
        <span>{reason ?? progressHint(job)}</span>
      </div>
      <dl className="taskFacts">
        <div>
          <dt>提交时间</dt>
          <dd>{formatAgentTimestamp(job.created_at)}</dd>
        </div>
        {job.started_at && (
          <div>
            <dt>开始时间</dt>
            <dd>{formatAgentTimestamp(job.started_at)}</dd>
          </div>
        )}
        {job.finished_at && (
          <div>
            <dt>结束记录</dt>
            <dd>{formatAgentTimestamp(job.finished_at)}</dd>
          </div>
        )}
        {result && (
          <div>
            <dt>Token 用量</dt>
            <dd>{result.total_tokens ?? '未完整上报'}</dd>
          </div>
        )}
      </dl>
      {failure && (
        <p className="taskAlert" role="alert">
          {failure}
        </p>
      )}
      {actionError && (
        <p className="taskAlert" role="alert">
          {actionError}
        </p>
      )}
      {result?.answer && (
        <section className="taskAnswer">
          <h4>{result.answer_truncated ? '回答摘要' : '最终回答'}</h4>
          <p>{result.answer}</p>
        </section>
      )}
      {canCancel && confirm ? (
        <div role="group" aria-label="确认取消任务" className="taskConfirm">
          <p>取消后不再执行后续步骤。已发生的工具操作和 Token 用量不会撤销。</p>
          <div className="taskActions">
            <button
              type="button"
              className="taskSecondary"
              disabled={saving}
              onClick={() => setConfirm(false)}
            >
              继续执行
            </button>
            <button
              type="button"
              className="taskDanger"
              disabled={saving}
              onClick={() => void cancel()}
            >
              {saving ? '正在提交…' : '确认取消'}
            </button>
          </div>
        </div>
      ) : (
        <div className="taskActions">
          {canCancel && (
            <button type="button" className="taskCancel" onClick={() => setConfirm(true)}>
              取消任务
            </button>
          )}
          {result?.approval_id && result.run_id && (
            <button
              type="button"
              onClick={() => onOpenApproval(result.approval_id!, result.run_id!)}
            >
              查看审批
            </button>
          )}
          {result?.run_id && result.replay_available && (
            <button
              type="button"
              className="taskSecondary"
              onClick={() => onOpenRun(result.run_id!)}
            >
              查看运行回放
            </button>
          )}
          {result?.comparison_id && (
            <button
              type="button"
              aria-expanded={showReport}
              onClick={() => setShowReport((open) => !open)}
            >
              {showReport ? '收起评测报告' : '查看评测报告'}
            </button>
          )}
        </div>
      )}
      {showReport && result?.comparison_id && (
        <div className="promptStudio">
          <Report config={config} id={result.comparison_id} />
        </div>
      )}
    </article>
  )
}
