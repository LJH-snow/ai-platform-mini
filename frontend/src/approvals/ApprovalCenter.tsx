import { useEffect, useRef, useState, type JSX } from 'react'

import { formatAgentTimestamp } from '../agent/time.ts'
import { correctionStopMessage } from '../agent/correction.ts'
import { localizeToolName } from '../agent/tool-name.ts'
import {
  ApprovalError,
  type ApprovalClient,
  type ApprovalDetail,
  type ApprovalStatus,
  type ApprovalTarget,
  type ApprovalSummary,
  type Decision,
} from './client.ts'
import './approvals.css'

type Props = {
  client: ApprovalClient
  initial: ApprovalTarget | null
  onReviewed: (detail: ApprovalDetail) => void
}

const statusLabels: Record<ApprovalStatus, string> = {
  pending: '待处理',
  executing: '执行中',
  approved: '已批准',
  rejected: '已拒绝',
  expired: '已过期',
  failed: '处理失败',
}
const runLabels = {
  completed: '已完成',
  waiting_approval: '等待下一次审批',
  stopped: '已停止',
  cancelled: '已取消',
  timed_out: '已超时',
  failed: '执行失败',
}

function message(error: unknown): string {
  return error instanceof ApprovalError ? error.message : '无法确认审批状态，请刷新后核实。'
}

function Risk({ level }: { level: ApprovalSummary['risk_level'] }): JSX.Element {
  return <span className={'apRisk apRisk-' + level}>{level === 'high' ? '高风险' : '中风险'}</span>
}

function reviewable(detail: ApprovalDetail): boolean {
  return detail.can_approve && !!detail.argument_preview?.trim()
}

type ReviewProps = {
  detail: ApprovalDetail
  saving: boolean
  onDecide: (action: Decision, feedback: string) => void
}

function ReviewForm({ detail, saving, onDecide }: ReviewProps): JSX.Element {
  const [action, setAction] = useState<Decision | null>(null)
  const [feedback, setFeedback] = useState('')
  const deadline = Date.parse(detail.expires_at)
  const [expired, setExpired] = useState(() => Date.now() >= deadline)
  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), Math.max(0, deadline - Date.now()))
    return () => clearTimeout(timer)
  }, [deadline])

  if (expired && !saving) return <p className="apNotice">审批期限已到，请刷新查看最新状态。</p>

  const allow = reviewable(detail)
  const approve = action === 'approve'
  return (
    <>
      <section className="apPreview">
        <h4>参数预览</h4>
        {detail.argument_preview?.trim() ? (
          <pre>{detail.argument_preview}</pre>
        ) : (
          <p>无法查看完整参数，本次请求不能批准。</p>
        )}
      </section>
      {!allow && !detail.can_reject ? (
        <p className="apNotice">
          当前账号仅能查看此请求。批准需要工作空间所有者或管理员的登录凭证。
        </p>
      ) : (
        <>
          {!allow && (
            <p className="apNotice">你可以拒绝此请求。批准需由有权限的审批人核对完整参数。</p>
          )}
          <label className="apFeedback">
            审批意见（选填）
            <textarea
              value={feedback}
              disabled={saving || !!action}
              maxLength={500}
              rows={3}
              placeholder="最多 500 字，请勿填写密钥或其他敏感信息。"
              onChange={(e) => setFeedback(e.target.value)}
            />
          </label>
          {action === null ? (
            <div className="apActions">
              {detail.can_reject && (
                <button className="apReject" type="button" onClick={() => setAction('reject')}>
                  拒绝请求
                </button>
              )}
              {allow && (
                <button type="button" onClick={() => setAction('approve')}>
                  批准执行
                </button>
              )}
            </div>
          ) : (
            <div className="apConfirm" role="group" aria-label="确认审批决定">
              <strong>{approve ? '确认执行这一次工具调用？' : '确认拒绝这一次工具调用？'}</strong>
              <p>
                {approve
                  ? '请先核对工具和参数。批准后将立即尝试执行，可能产生外部影响和模型用量。'
                  : '拒绝后本次运行将停止，不会执行该调用。'}
              </p>
              <div className="apActions">
                <button
                  className="secondaryButton"
                  type="button"
                  disabled={saving}
                  onClick={() => setAction(null)}
                >
                  取消
                </button>
                <button
                  type="button"
                  className={approve ? '' : 'apReject'}
                  disabled={saving}
                  onClick={() => {
                    if (Date.now() >= deadline) {
                      setExpired(true)
                      return
                    }
                    onDecide(action, feedback.trim())
                  }}
                >
                  {saving ? '正在处理…' : approve ? '确认批准' : '确认拒绝'}
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </>
  )
}

function DecisionResult({
  detail,
  openNext,
}: {
  detail: ApprovalDetail
  openNext: (id: string) => void
}): JSX.Element {
  const result = detail.result
  const correctionStop =
    result?.status === 'stopped' ? correctionStopMessage(result.stop_reason) : null
  const nextId = result?.status === 'waiting_approval' ? result.approval_id : null
  return (
    <>
      {detail.feedback && (
        <div className="apPreview">
          <h4>审批意见</h4>
          <p>{detail.feedback}</p>
        </div>
      )}
      {detail.status === 'rejected' && <p className="apNotice">请求已拒绝，本次工具调用未执行。</p>}
      {detail.status === 'expired' && <p className="apNotice">请求已过期，本次工具调用未执行。</p>}
      {detail.status === 'executing' && (
        <p role="status" className="apNotice">
          请求已受理，正在执行。请稍后刷新查看结果，无需再次提交。
        </p>
      )}
      {detail.status === 'failed' && (
        <p className="apNotice">处理失败。请先核实工具执行状态，避免重复操作。</p>
      )}
      {result && (
        <section className="apResult">
          <h3>恢复结果</h3>
          <p>
            {runLabels[result.status]} ·{' '}
            {result.total_tokens === null ? 'Token 用量未报告' : result.total_tokens + ' Token'}
          </p>
          {result.answer && <p className="apAnswer">{result.answer}</p>}
          {correctionStop && <p className="apNotice">{correctionStop}</p>}
          {nextId && (
            <button type="button" onClick={() => openNext(nextId)}>
              查看下一次审批
            </button>
          )}
        </section>
      )}
    </>
  )
}

export function ApprovalCenter({ client, initial, onReviewed }: Props): JSX.Element {
  const [pendingOnly, setPendingOnly] = useState(true)
  const [items, setItems] = useState<ApprovalSummary[]>([])
  const [listError, setListError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState(initial)
  const [detail, setDetail] = useState<ApprovalDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [saving, setSaving] = useState(false)
  const sending = useRef(false)
  const rows = items.filter(
    (item) => item.id !== detail?.id || (detail.status === 'pending') === pendingOnly,
  )
  if (
    detail &&
    (detail.status === 'pending') === pendingOnly &&
    !rows.some((item) => item.id === detail.id)
  )
    rows.unshift(detail)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setListError(null)
    void client
      .list(pendingOnly, controller.signal)
      .then((rows) => {
        if (controller.signal.aborted) return
        setItems(rows)
        setSelected((previous) => previous ?? rows[0] ?? null)
      })
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) setListError(message(caught))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [client, pendingOnly, refresh])

  useEffect(() => {
    if (!selected) return
    const controller = new AbortController()
    void client
      .get(selected.id, controller.signal)
      .then((value) => {
        if (controller.signal.aborted) return
        if (value.run_id !== selected.run_id)
          throw new ApprovalError('审批所属的运行与所选请求不符。')
        setDetail(value)
        if (value.status !== 'pending' && pendingOnly)
          setItems((previous) => previous.filter((item) => item.id !== value.id))
      })
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) setError(message(caught))
      })
    return () => controller.abort()
  }, [client, selected, refresh, pendingOnly])

  useEffect(() => {
    if (detail && detail.status !== 'pending' && detail.status !== 'executing') onReviewed(detail)
  }, [detail, onReviewed])

  const open = (target: ApprovalTarget | null): void => {
    if (sending.current || selected?.id === target?.id) return
    setSelected(target)
    setDetail(null)
    setError(null)
  }

  const changeTab = (pending: boolean): void => {
    if (sending.current || pending === pendingOnly) return
    setPendingOnly(pending)
    setItems([])
    open(null)
  }

  const decide = async (action: Decision, feedback: string): Promise<void> => {
    if (sending.current || !detail || error || detail.status !== 'pending') return
    if (action === 'approve' ? !reviewable(detail) : !detail.can_reject) return
    sending.current = true
    setSaving(true)
    try {
      const updated = await client.decide(detail.id, action, feedback)
      if (
        updated.run_id !== detail.run_id ||
        updated.step_index !== detail.step_index ||
        updated.tool_name !== detail.tool_name
      )
        throw new ApprovalError('审批响应与所选请求不符，请刷新核实结果。')
      setDetail(updated)
      setItems((rows) => rows.filter((item) => item.id !== updated.id))
    } catch (caught) {
      // A failed response does not imply that the tool never executed.
      setError(message(caught))
      setDetail(null)
    } finally {
      sending.current = false
      setSaving(false)
    }
  }

  return (
    <section className="platformPage approvalCenter">
      <header className="apHeader">
        <div>
          <h2>审批中心</h2>
          <p>核对当前工作空间的 Agent 工具调用。每次批准只对当前这一步生效。</p>
        </div>
        <button
          type="button"
          className="secondaryButton"
          disabled={saving || loading}
          onClick={() => {
            setError(null)
            setDetail(null)
            setRefresh((n) => n + 1)
          }}
        >
          刷新
        </button>
      </header>
      <div className="apLayout">
        <aside aria-label="审批列表" className="apList">
          <div className="apTabs">
            <button
              type="button"
              aria-pressed={pendingOnly}
              disabled={saving}
              onClick={() => changeTab(true)}
            >
              待处理
            </button>
            <button
              type="button"
              aria-pressed={!pendingOnly}
              disabled={saving}
              onClick={() => changeTab(false)}
            >
              审批历史
            </button>
          </div>
          {loading ? (
            <p role="status">正在加载审批…</p>
          ) : listError ? (
            <p role="alert" className="inlineError">
              {listError}
            </p>
          ) : (
            <>
              {rows.length === 0 && <p>{pendingOnly ? '暂无待处理审批。' : '暂无审批历史。'}</p>}
              {rows.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  disabled={saving}
                  className="apItem"
                  aria-current={item.id === selected?.id ? 'true' : undefined}
                  onClick={() => open(item)}
                >
                  <span className="apLine">
                    <strong>{item.tool_name}</strong>
                    <Risk level={item.risk_level} />
                  </span>
                  <span>
                    {statusLabels[item.status]} · 步骤 {item.step_index} · #{item.id.slice(0, 8)}
                  </span>
                  <time dateTime={item.created_at}>{formatAgentTimestamp(item.created_at)}</time>
                </button>
              ))}
            </>
          )}
        </aside>
        <article className="apDetail" aria-label="审批详情" aria-busy={saving}>
          {error ? (
            <p role="alert" className="inlineError">
              {error}
            </p>
          ) : detail ? (
            <>
              <header className="apLine">
                <div>
                  <h3>{localizeToolName(detail.tool_name)}</h3>
                  <code>{detail.tool_name}</code>
                </div>
                <div className="apActions">
                  <Risk level={detail.risk_level} />
                  <strong>{statusLabels[detail.status]}</strong>
                </div>
              </header>
              <dl>
                <div>
                  <dt>Run ID</dt>
                  <dd>{detail.run_id}</dd>
                </div>
                <div>
                  <dt>审批 ID</dt>
                  <dd>{detail.id}</dd>
                </div>
                <div>
                  <dt>申请人</dt>
                  <dd>{detail.requester_id}</dd>
                </div>
                <div>
                  <dt>步骤</dt>
                  <dd>第 {detail.step_index} 步</dd>
                </div>
                <div>
                  <dt>提交时间</dt>
                  <dd>{formatAgentTimestamp(detail.created_at)}</dd>
                </div>
                <div>
                  <dt>截止时间</dt>
                  <dd>{formatAgentTimestamp(detail.expires_at)}</dd>
                </div>
                {detail.decided_by && (
                  <div>
                    <dt>审批人</dt>
                    <dd>{detail.decided_by}</dd>
                  </div>
                )}
                {detail.decided_at && (
                  <div>
                    <dt>处理时间</dt>
                    <dd>{formatAgentTimestamp(detail.decided_at)}</dd>
                  </div>
                )}
              </dl>
              {detail.status === 'pending' ? (
                <ReviewForm
                  key={detail.id}
                  detail={detail}
                  saving={saving}
                  onDecide={(action, feedback) => void decide(action, feedback)}
                />
              ) : (
                <DecisionResult
                  detail={detail}
                  openNext={(id) => open({ id, run_id: detail.run_id })}
                />
              )}
            </>
          ) : selected ? (
            <p role="status">正在读取审批详情…</p>
          ) : (
            <p>从列表选择一条请求查看详情。</p>
          )}
        </article>
      </div>
    </section>
  )
}
