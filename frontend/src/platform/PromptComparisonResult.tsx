import { useEffect, useRef, type JSX } from 'react'
import type { CaseOutcome, ComparisonDetail, ComparisonMetrics } from './prompt-comparison.ts'

const metrics: [keyof ComparisonMetrics, string, 'rate' | 'ms' | 'count'][] = [
  ['pass_rate', '用例通过率', 'rate'],
  ['task_completion_rate', '任务完成率', 'rate'],
  ['tool_call_accuracy', '工具命中率', 'rate'],
  ['average_steps', '平均步数', 'count'],
  ['average_latency_ms', '平均延迟', 'ms'],
  ['average_tokens', '平均 Token', 'count'],
  ['total_tokens', '总 Token', 'count'],
]

const status: Record<CaseOutcome['status'], string> = {
  completed: '已完成',
  stopped: '已停止',
  failed: '执行失败',
  error: '执行出错',
  cancelled: '已取消',
  timed_out: '已超时',
}

const changes = { regression: '退步', improvement: '改善', unchanged: '持平' }
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })

function metric(value: number | null, unit: 'rate' | 'ms' | 'count', delta = false): string {
  if (value === null) return '—'
  const formatted = number.format(unit === 'rate' ? value * 100 : value)
  const suffix = unit === 'rate' ? (delta ? ' 个百分点' : '%') : unit === 'ms' ? ' ms' : ''
  return (delta && value > 0 ? '+' : '') + formatted + suffix
}

function CaseSide({ version, outcome }: { version: number; outcome: CaseOutcome }): JSX.Element {
  return (
    <div className="pcSide">
      <div className="pcActions">
        <b>v{version}</b>
        <strong className={outcome.passed ? 'pcGood' : 'pcBad'}>
          {outcome.passed ? '通过' : '未通过'}
        </strong>
        <span>{status[outcome.status]}</span>
      </div>
      {outcome.reason && <p className="pcBad">{outcome.reason}</p>}
      <p>实际调用 {outcome.tool_calls.join('、') || '无'}</p>
      <p>
        {outcome.steps ?? '—'} 步 · {metric(outcome.latency_ms, 'ms')} ·{' '}
        {outcome.total_tokens ?? '—'} Token
      </p>
    </div>
  )
}

export function PromptComparisonResult({ report }: { report: ComparisonDetail }): JSX.Element {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    heading.current?.focus()
  }, [report.id])

  return (
    <section className="pcPaper pcResult" aria-label="对比结果">
      <div className="pcRow">
        <h3 ref={heading} tabIndex={-1}>
          对比结果
        </h3>
        <span className="pcHint">
          #{report.id} · {report.task_set === 'default' ? '内置用例' : '自定义用例'} ·{' '}
          {report.task_count} 题
        </span>
      </div>
      <p className="pcSnapshot">
        {report.agent_name} · {report.model} · 温度 {report.temperature} · 最多 {report.max_steps}{' '}
        步
      </p>
      <details className="pcFormat">
        <summary>评测配置</summary>
        <p>
          模板 {report.prompt_name} · 可用工具 {report.tool_names.join('、') || '无'}
        </p>
        <p>
          评测集标识 <code>{report.dataset_id}</code>
        </p>
        <p>评测时间 {new Date(report.created_at).toLocaleString('zh-CN')}</p>
      </details>
      <div className="pcStats">
        <span>
          基准 v{report.baseline_version} 通过率
          <strong>{metric(report.baseline.pass_rate, 'rate')}</strong>
        </span>
        <span>
          候选 v{report.candidate_version} 通过率
          <strong>{metric(report.candidate.pass_rate, 'rate')}</strong>
        </span>
        <span>
          退步用例
          <strong className={report.regression_count ? 'pcBad' : ''}>
            {report.regression_count}
          </strong>
        </span>
        <span>
          改善用例
          <strong className={report.improvement_count ? 'pcGood' : ''}>
            {report.improvement_count}
          </strong>
        </span>
      </div>
      <table aria-label="指标对比">
        <thead>
          <tr>
            <th scope="col">指标</th>
            <th scope="col">基准 v{report.baseline_version}</th>
            <th scope="col">候选 v{report.candidate_version}</th>
            <th scope="col">变化</th>
          </tr>
        </thead>
        <tbody>
          {metrics.map(([key, label, unit]) => {
            const value = report.delta[key]
            const trend =
              value === null || value === 0 || unit !== 'rate' ? '' : value > 0 ? 'pcGood' : 'pcBad'
            return (
              <tr key={key}>
                <th scope="row">{label}</th>
                <td>{metric(report.baseline[key], unit)}</td>
                <td>{metric(report.candidate[key], unit)}</td>
                <td className={trend}>{metric(value, unit, true)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="pcHint">
        变化按候选减基准计算。步数和延迟仅统计已完成的任务。Token 统计覆盖全部任务。—
        表示未报告或不适用。
      </p>
      <h4>逐题结果</h4>
      {report.cases.map((item) => (
        <article key={item.index} className="pcCase">
          <div className="pcRow">
            <strong>用例 {item.index}</strong>
            <span
              className={
                item.change === 'regression'
                  ? 'pcBad'
                  : item.change === 'improvement'
                    ? 'pcGood'
                    : 'pcHint'
              }
            >
              {changes[item.change]}
            </span>
          </div>
          <p className="pcHint">
            {item.expected_tool_calls === null
              ? '不限工具'
              : item.expected_tool_calls.length
                ? `须调用 ${item.expected_tool_calls.join('、')}`
                : '禁止调用工具'}{' '}
            · {item.check_answer ? '检查回答片段' : '不检查回答片段'}
          </p>
          <div className="pcSides">
            <CaseSide outcome={item.baseline} version={report.baseline_version} />
            <CaseSide outcome={item.candidate} version={report.candidate_version} />
          </div>
        </article>
      ))}
    </section>
  )
}
