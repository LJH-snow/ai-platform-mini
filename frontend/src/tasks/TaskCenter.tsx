import { useEffect, useState, type JSX } from 'react'
import { formatAgentTimestamp } from '../agent/time.ts'
import {
  PAGE_SIZE,
  TaskClientError,
  isActive,
  stateLabels,
  taskError,
  type TaskClient,
  type TaskFilter,
  type TaskSummary,
} from './client.ts'
import { TaskPanel, type TaskActions } from './TaskPanel.tsx'
import './tasks.css'

type Props = TaskActions & {
  focusId: string | null
  onAgent: () => void
  onCompare: () => void
}
const filters = [
  ['all', '全部'],
  ['agent_run', 'Agent 运行'],
  ['prompt_comparison', 'Prompt 对比'],
] as const

type QueueState = { rows: TaskSummary[]; more: boolean; missingReceipt: boolean }

function useTaskList(
  client: TaskClient,
  kind: TaskFilter,
  offset: number,
  focusId: string | null,
  version: number,
): {
  data: QueueState | null
  error: string | null
  refreshing: boolean
  acknowledge: (item: TaskSummary) => void
} {
  const [data, setData] = useState<QueueState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    let loading = false
    let poll = false
    const read = async (): Promise<void> => {
      if (loading || controller.signal.aborted) return
      loading = true
      window.clearTimeout(timer)
      try {
        const items = await client.list(kind, offset, controller.signal)
        if (controller.signal.aborted) return
        const rows = items.slice(0, PAGE_SIZE)
        let missingReceipt = false
        // A receipt can refer to a task outside the first page.
        if (focusId && !rows.some((row) => row.id === focusId)) {
          try {
            const selected = await client.get(focusId, controller.signal)
            rows.unshift(selected)
          } catch (error) {
            if (!(error instanceof TaskClientError && error.status === 404)) throw error
            missingReceipt = true
          }
          if (controller.signal.aborted) return
        }
        poll = rows.some((row) => isActive(row.status))
        setData({ rows, more: items.length > PAGE_SIZE, missingReceipt })
        setError(null)
      } catch (caught) {
        if (!controller.signal.aborted) {
          if (caught instanceof TaskClientError && (caught.status === 401 || caught.status === 403))
            setData(null)
          setError(taskError(caught))
          poll = false
        }
      } finally {
        loading = false
        if (!controller.signal.aborted) {
          setRefreshing(false)
          if (poll && !document.hidden) timer = window.setTimeout(() => void read(), 3000)
        }
      }
    }
    const visibility = (): void => {
      window.clearTimeout(timer)
      if (!document.hidden) void read()
    }
    document.addEventListener('visibilitychange', visibility)
    setRefreshing(true)
    void read()
    return () => {
      document.removeEventListener('visibilitychange', visibility)
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [client, kind, offset, focusId, version])
  const acknowledge = (item: TaskSummary): void => {
    setData(
      (previous) =>
        previous && {
          ...previous,
          rows: previous.rows.map((row) =>
            row.id === item.id && (row.status === 'running' || row.status === 'queued')
              ? item
              : row,
          ),
        },
    )
  }
  return { data, error, refreshing, acknowledge }
}

function TaskBrowser({
  kind,
  offset,
  focusId,
  onOffset,
  version,
  onRefresh,
  ...actions
}: TaskActions & {
  kind: TaskFilter
  offset: number
  focusId: string | null
  onOffset: (value: number) => void
  version: number
  onRefresh: () => void
}): JSX.Element {
  const { client } = actions
  const { data, error, refreshing, acknowledge } = useTaskList(
    client,
    kind,
    offset,
    focusId,
    version,
  )
  const [selectedId, setSelectedId] = useState(focusId)
  const selected = data?.rows.find((row) => row.id === selectedId) ?? data?.rows[0]
  const active = data?.rows.some((row) => isActive(row.status))
  return (
    <>
      {error && (
        <p className="taskAlert" role="alert">
          {error}
        </p>
      )}
      {!data && !error && <p role="status">正在读取任务…</p>}
      {data?.missingReceipt && (
        <p role="status" className="taskMuted">
          原任务已不可用，正在显示当前任务列表。
        </p>
      )}
      {data && (
        <div className="taskLayout">
          <section className="taskInbox" aria-label="任务列表">
            <div className="taskRow taskInboxTitle">
              <h3>
                任务列表 <small className="taskPageCount">本页 {data.rows.length} 项</small>
              </h3>
              <span className={active && !error ? 'taskLive' : ''}>
                {refreshing
                  ? '刷新中…'
                  : error
                    ? '更新失败'
                    : active
                      ? '自动刷新'
                      : '按提交时间排列'}
              </span>
            </div>
            {data.rows.length === 0 && (
              <p className="taskMuted">
                暂无{kind === 'all' ? '' : kind === 'agent_run' ? ' Agent 运行' : ' Prompt 对比'}
                任务
              </p>
            )}
            <ol className="taskRows">
              {data.rows.map((task) => (
                <li key={task.id}>
                  <button
                    type="button"
                    aria-current={selected?.id === task.id ? 'true' : undefined}
                    onClick={() => setSelectedId(task.id)}
                  >
                    <span className="taskRow">
                      <strong>{task.kind === 'agent_run' ? 'Agent 运行' : 'Prompt 对比'}</strong>
                      <span className={'taskState taskState-' + task.status}>
                        {stateLabels[task.status]}
                      </span>
                    </span>
                    <span className="taskRow taskListMeta">
                      <code>#{task.id.slice(0, 8)}</code>
                      <time dateTime={task.created_at}>
                        {formatAgentTimestamp(task.created_at).slice(5, 19)}
                      </time>
                    </span>
                  </button>
                </li>
              ))}
            </ol>
            {(offset > 0 || data.more) && (
              <div className="taskPagination">
                <button
                  className="taskSecondary"
                  type="button"
                  disabled={offset === 0}
                  onClick={() => onOffset(Math.max(0, offset - PAGE_SIZE))}
                >
                  上一页
                </button>
                <span>第 {1 + offset / PAGE_SIZE} 页</span>
                <button
                  className="taskSecondary"
                  type="button"
                  disabled={!data.more}
                  onClick={() => onOffset(offset + PAGE_SIZE)}
                >
                  下一页
                </button>
              </div>
            )}
          </section>
          {selected ? (
            <TaskPanel
              key={selected.id}
              {...actions}
              task={selected}
              refresh={(item) => {
                if (item) acknowledge(item)
                onRefresh()
              }}
              version={version}
            />
          ) : (
            <section className="taskEmpty">
              <h3>还没有可查看的任务</h3>
              <p>
                在对话工作台选择「后台运行」，或在 Prompt Studio
                提交「后台对比」。提交后可离开页面，稍后回来查看结果。
              </p>
            </section>
          )}
        </div>
      )}
    </>
  )
}

export function TaskCenter({ focusId, onAgent, onCompare, ...actions }: Props): JSX.Element {
  const [kind, setKind] = useState<TaskFilter>('all')
  const [offset, setOffset] = useState(0)
  const [version, setVersion] = useState(0)
  const refresh = (): void => setVersion((current) => current + 1)
  return (
    <section className="taskCenter" aria-labelledby="task-title">
      <header className="taskHeader">
        <div>
          <h2 id="task-title">任务中心</h2>
          <p>查看你在当前工作空间提交的任务，离开页面后任务会继续执行。</p>
        </div>
        {!actions.readOnly && (
          <div className="taskActions">
            <button type="button" className="taskSecondary" onClick={onCompare}>
              对比 Prompt
            </button>
            <button type="button" onClick={onAgent}>
              新建 Agent 任务
            </button>
          </div>
        )}
      </header>
      <div className="taskRow taskToolbar">
        <div role="group" aria-label="任务类型" className="taskFilter">
          {filters.map(([id, label]) => (
            <button
              type="button"
              key={id}
              aria-pressed={kind === id}
              onClick={() => {
                setKind(id)
                setOffset(0)
              }}
            >
              {label}
            </button>
          ))}
        </div>
        <button type="button" className="taskSecondary" aria-label="刷新任务" onClick={refresh}>
          刷新<span>任务</span>
        </button>
      </div>
      <TaskBrowser
        key={kind + offset}
        kind={kind}
        offset={offset}
        onOffset={setOffset}
        focusId={kind === 'all' && offset === 0 ? focusId : null}
        version={version}
        onRefresh={refresh}
        {...actions}
      />
    </section>
  )
}
