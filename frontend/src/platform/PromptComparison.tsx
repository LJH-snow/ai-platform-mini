import { useEffect, useState, type JSX } from 'react'
import {
  ConfigApiError,
  type AgentSummary,
  type ConfigClient,
  type PromptSummary,
} from './config-client.ts'
import { PromptCases } from './PromptCases.tsx'
import { PromptComparisonResult } from './PromptComparisonResult.tsx'
import { TaskSubmit, type TaskTarget } from '../tasks/TaskSubmit.tsx'
import {
  parsePromptCases,
  type ComparisonDetail,
  type ComparisonRequest,
  type ComparisonSummary,
  type PromptCase,
} from './prompt-comparison.ts'

function messageFor(error: unknown): string {
  if (!(error instanceof ConfigApiError)) return '评测服务暂时不可用，请稍后再试。'
  if (error.status === 403) return '当前角色或订阅没有评测权限。'
  if (error.status === 422) return '请核对 Agent 状态、模板版本、用例格式和计划权限。'
  if (error.status === 429) return '请求频率或 Token 配额已达上限，请稍后再试。'
  return error.message
}

function validated(cases: PromptCase[]): PromptCase[] | string {
  try {
    return parsePromptCases(
      cases.map((item) => ({
        ...item,
        expected_tool_calls: item.expected_tool_calls?.map((name) => name.trim()),
      })),
    )
  } catch (caught) {
    return caught instanceof Error ? caught.message : '请检查用例格式。'
  }
}

type Props = {
  client: ConfigClient
  prompt: PromptSummary
  running: boolean
  onRunning: (running: boolean) => void
  taskTarget?: TaskTarget
}

export function PromptComparison({
  client,
  prompt,
  running,
  onRunning,
  taskTarget,
}: Props): JSX.Element {
  const versions = prompt.versions
    .filter((v) => v.version > 0)
    .sort((a, b) => b.version - a.version)
  const initial =
    versions.find((v) => v.is_active)?.version ?? versions[1]?.version ?? versions[0]?.version
  const [baseline, setBaseline] = useState(initial)
  const [candidate, setCandidate] = useState(versions.find((v) => v.version !== initial)?.version)
  const [agents, setAgents] = useState<AgentSummary[]>([])
  const [agentId, setAgentId] = useState('')
  const [defaults, setDefaults] = useState<PromptCase[]>([])
  const [custom, setCustom] = useState(false)
  const [cases, setCases] = useState<PromptCase[]>([{ message: '' }])
  const [importing, setImporting] = useState(false)
  const [history, setHistory] = useState<ComparisonSummary[]>([])
  const [report, setReport] = useState<ComparisonDetail | null>(null)
  const [reading, setReading] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadErrors, setLoadErrors] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [queueing, setQueueing] = useState(false)
  const busy = running || reading || loading || importing || queueing
  const agent = agents.find((a) => a.id === agentId)
  const checked = validated(cases)
  const count = custom ? cases.length : defaults.length
  const runnable =
    agent &&
    !!baseline &&
    !!candidate &&
    baseline !== candidate &&
    (custom ? typeof checked !== 'string' : count > 0)

  useEffect(() => {
    let current = true
    setLoading(true)
    void Promise.allSettled([
      client.listAgents(),
      client.getDefaultPromptCases(),
      client.listPromptComparisons(prompt.name),
    ]).then(([agentList, defaultList, historyList]) => {
      if (!current) return
      const failures: string[] = []
      const enabled =
        agentList.status === 'fulfilled' ? agentList.value.filter((item) => item.enabled) : []
      setAgents(enabled)
      setAgentId((id) => (enabled.some((item) => item.id === id) ? id : (enabled[0]?.id ?? '')))
      if (agentList.status === 'rejected') failures.push('Agent 列表加载失败。')
      setDefaults(defaultList.status === 'fulfilled' ? defaultList.value : [])
      if (defaultList.status === 'rejected') failures.push('内置用例加载失败，仍可使用自定义用例。')
      setHistory(
        historyList.status === 'fulfilled'
          ? historyList.value.filter((item) => item.prompt_name === prompt.name)
          : [],
      )
      if (historyList.status === 'rejected') failures.push('历史记录加载失败。')
      setLoadErrors(failures)
      setLoading(false)
    })
    return () => {
      current = false
    }
  }, [client, prompt.name, refresh])

  const request: ComparisonRequest | null =
    runnable && candidate && baseline
      ? {
          agent_id: agentId,
          prompt_name: prompt.name,
          baseline_version: baseline,
          candidate_version: candidate,
          ...(custom && typeof checked !== 'string' ? { cases: checked } : {}),
        }
      : null

  const run = async (): Promise<void> => {
    if (busy || !request) return
    onRunning(true)
    setError(null)
    setReport(null)
    try {
      const result = await client.comparePrompts(request)
      if (
        result.prompt_name !== prompt.name ||
        result.agent_id !== agentId ||
        result.baseline_version !== baseline ||
        result.candidate_version !== candidate
      )
        throw new ConfigApiError('评测结果与所选配置不一致，请刷新历史记录。', 0)
      setHistory((previous) =>
        [result, ...previous.filter((item) => item.id !== result.id)].slice(0, 20),
      )
      setReport(result)
    } catch (caught) {
      setError(messageFor(caught))
    } finally {
      onRunning(false)
    }
  }

  const read = async (id: number): Promise<void> => {
    if (busy) return
    setError(null)
    setReport(null)
    if (!id) return
    setReading(true)
    try {
      const result = await client.getPromptComparison(id)
      if (result.id !== id || result.prompt_name !== prompt.name)
        throw new ConfigApiError('历史记录与所选模板不一致，请刷新后重试。', 0)
      setReport(result)
    } catch (caught) {
      setError(messageFor(caught))
    } finally {
      setReading(false)
    }
  }

  const options = versions.map((v) => (
    <option key={v.version} value={v.version}>
      v{v.version}
      {v.is_active ? ' · 当前' : ''}
    </option>
  ))
  return (
    <div className="pcPanel">
      <section className="pcPaper" aria-label="评测配置">
        <div className="pcRow">
          <h3>{prompt.name}</h3>
          <button
            type="button"
            disabled={busy}
            className="pcText"
            onClick={() => setRefresh((n) => n + 1)}
          >
            刷新列表
          </button>
        </div>
        <p className="pcHint">
          本次仅替换{prompt.name === 'agent_protocol' ? '决策协议' : 'Agent 的自定义提示词'}
          ，不激活模板或修改 Agent 配置。
        </p>
        {prompt.active_version !== null && !versions.some((item) => item.is_active) && (
          <p className="pcMessage">
            当前用全局 v{prompt.active_version}，下方只显示本空间版本。同号的本地版本尚未激活。
          </p>
        )}
        {loading && <p role="status">正在加载评测配置…</p>}
        {loadErrors.length > 0 && (
          <p role="alert" className="inlineError">
            {loadErrors.join(' ')}
          </p>
        )}
        {versions.length < 2 && (
          <p className="pcMessage">请在「编辑与版本」中至少保存两个不同版本，再运行评测。</p>
        )}
        {!loading && agents.length === 0 && (
          <p className="pcMessage">没有可用的 Agent，请先到 Agent Studio 创建并启用一个 Agent。</p>
        )}
        <fieldset disabled={busy} className="pcForm">
          <div className="pcInputs">
            <label className="pcAgent">
              评测 Agent
              <select value={agentId} onChange={(e) => setAgentId(e.target.value)}>
                {!agent && <option value="">暂无可用 Agent</option>}
                {agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              基准版本
              <select value={baseline ?? ''} onChange={(e) => setBaseline(Number(e.target.value))}>
                {options}
              </select>
            </label>
            <button
              type="button"
              disabled={versions.length < 2}
              className="pcSecondary pcSwap"
              aria-label="交换版本"
              title="交换版本"
              onClick={() => {
                if (candidate) {
                  setBaseline(candidate)
                  setCandidate(baseline)
                }
              }}
            >
              ⇄
            </button>
            <label>
              候选版本
              <select
                value={candidate ?? ''}
                disabled={versions.length < 2}
                onChange={(e) => setCandidate(Number(e.target.value))}
              >
                {!candidate && <option value="">暂无候选</option>}
                {options}
              </select>
            </label>
          </div>
          {baseline === candidate && baseline !== undefined && (
            <p className="pcBad">请选择不同的基准版本和候选版本。</p>
          )}
          {agent && (
            <p className="pcHint">
              模型 {agent.model} · 温度 {agent.temperature} · 最多 {agent.max_steps} 步 ·
              两版使用相同的工具配置
            </p>
          )}
          <div className="pcRow pcSection">
            <strong>评测集</strong>
            <div className="pcMode" role="radiogroup" aria-label="评测集">
              <label>
                <input
                  type="radio"
                  name="dataset"
                  checked={!custom}
                  onChange={() => setCustom(false)}
                />
                内置用例
              </label>
              <label>
                <input
                  type="radio"
                  name="dataset"
                  checked={custom}
                  onChange={() => setCustom(true)}
                />
                自定义
              </label>
            </div>
          </div>
          {custom ? (
            <>
              <PromptCases
                cases={cases}
                onChange={setCases}
                exportCases={typeof checked === 'string' ? null : checked}
                onImporting={setImporting}
              />
              {typeof checked === 'string' && <p className="pcBad">{checked}</p>}
            </>
          ) : (
            defaults.length > 0 && (
              <>
                <ol className="pcDefaults">
                  {defaults.map((item, i) => (
                    <li key={i}>
                      <span>{item.message}</span>
                      <code>
                        {item.expected_tool_calls?.join('、') ||
                          (item.expected_tool_calls ? '禁止工具' : '不限工具')}
                      </code>
                    </li>
                  ))}
                </ol>
                <button
                  type="button"
                  className="pcText"
                  onClick={() => {
                    setCases(defaults)
                    setCustom(true)
                  }}
                >
                  复制为自定义用例
                </button>
              </>
            )
          )}
          <p className="pcHint">任务完成、所有工具调用成功且满足指定检查才算通过。</p>
          <div className="pcRow pcSection">
            <p className="pcCost">
              {count > 0 && (
                <strong>
                  {count} 题 × 2 个版本，共 {count * 2} 次 Agent 运行
                </strong>
              )}
              <span>会调用模型和工具，消耗实际 Token 配额。</span>
            </p>
            {taskTarget && (
              <TaskSubmit
                {...taskTarget}
                label="后台对比"
                request={request ? { kind: 'prompt_comparison', input: request } : null}
                disabled={busy}
                onBusy={setQueueing}
              />
            )}
            <button type="button" disabled={!runnable || busy} onClick={() => void run()}>
              {running ? '评测中…' : '运行对比'}
            </button>
          </div>
        </fieldset>
        {running && (
          <p role="status" className="pcHint">
            正在逐题运行两个版本，请勿重复提交。离开后可在评测历史中查看已完成的结果。
          </p>
        )}
        {error && (
          <p role="alert" className="inlineError">
            {error}
          </p>
        )}
      </section>
      <section className="pcPaper">
        <label>
          评测历史
          <select
            disabled={busy || history.length === 0}
            value={report?.id ?? ''}
            onChange={(e) => void read(Number(e.target.value))}
          >
            <option value="">
              {history.length ? '选择记录回看 · 最近 20 次' : '暂无评测记录'}
            </option>
            {history.map((item) => (
              <option key={item.id} value={item.id}>
                #{item.id} · v{item.baseline_version} → v{item.candidate_version} ·{' '}
                {item.agent_name} · {item.task_count} 题 ·{' '}
                {new Date(item.created_at).toLocaleString('zh-CN')}
              </option>
            ))}
          </select>
        </label>
        {reading && <p role="status">正在读取历史记录…</p>}
      </section>
      {report && <PromptComparisonResult report={report} />}
    </div>
  )
}
