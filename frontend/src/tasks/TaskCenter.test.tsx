import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import App from '../App.tsx'
import { USER_KEY_STORAGE } from '../admin/AdminDashboard.tsx'
import { WORKSPACE_STORAGE } from '../auth/workspace.ts'
import { TaskCenter } from './TaskCenter.tsx'
import { TaskSubmit } from './TaskSubmit.tsx'
import { TaskClientError, type TaskClient, type TaskSummary, type TaskDetail } from './client.ts'

const time = '2026-12-29T12:00:00Z'
const id = '1'.repeat(32)
const second = '2'.repeat(32)
const runId = '3'.repeat(32)
const approval = '4'.repeat(32)
const pending: TaskSummary = {
  id,
  kind: 'agent_run',
  status: 'queued',
  progress: { stage: 'pending', current: 0, total: null, corrections: 0 },
  error_code: null,
  created_at: time,
  updated_at: time,
  started_at: null,
  finished_at: null,
}
const live: TaskSummary = {
  ...pending,
  status: 'running',
  progress: { stage: 'correction', current: 2, corrections: 1, total: null },
  started_at: time,
}
const done: TaskSummary = { ...live, status: 'completed', finished_at: time }
const detail: TaskDetail = {
  ...done,
  result: {
    run_id: runId,
    approval_id: null,
    comparison_id: null,
    total_tokens: 45,
    stop_reason: 'direct_answer',
    answer: '<b>done</b>',
    replay_available: true,
    answer_truncated: false,
  },
}
const config = { getPromptComparison: vi.fn() }
const button = (name: string): HTMLElement => screen.getByRole('button', { name })
function props(rows: TaskSummary[] = [live]) {
  const client: TaskClient = {
    list: vi.fn().mockResolvedValue(rows),
    get: vi.fn().mockResolvedValue(detail),
    cancel: vi.fn().mockResolvedValue({ ...live, status: 'cancelling' }),
    submit: vi.fn().mockResolvedValue(pending),
  }
  return {
    client,
    config,
    focusId: null,
    onOpenApproval: vi.fn(),
    onOpenRun: vi.fn(),
    onAgent: vi.fn(),
    onCompare: vi.fn(),
    readOnly: false,
  }
}
afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('displays actual Agent counters and confirms cancellation only once', async () => {
  const p = props()
  let resolve!: (item: TaskSummary) => void
  p.client.cancel = vi.fn(
    () =>
      new Promise<TaskSummary>((r) => {
        resolve = r
      }),
  )
  const view = render(<TaskCenter {...p} />)
  const panel = await screen.findByRole('article', { name: '任务详情' })
  expect(panel).toHaveTextContent('第 2 步')
  expect(panel).toHaveTextContent('已纠错 1 次')
  fireEvent.click(button('取消任务'))
  expect(p.client.cancel).not.toHaveBeenCalled()
  fireEvent.click(button('继续执行'))
  expect(p.client.cancel).not.toHaveBeenCalled()
  fireEvent.click(button('取消任务'))
  const confirm = button('确认取消')
  fireEvent.click(confirm)
  fireEvent.click(confirm)
  expect(p.client.cancel).toHaveBeenCalledTimes(1)
  vi.mocked(p.client.list).mockResolvedValue([{ ...live, status: 'cancelling' }])
  await act(async () => resolve({ ...live, status: 'cancelling' }))
  await waitFor(() => expect(panel).toHaveTextContent('正在取消'))
  expect(screen.queryByRole('button', { name: '取消任务' })).not.toBeInTheDocument()
  view.unmount()
  expect(p.client.cancel).toHaveBeenCalledTimes(1)
})

it('refreshes a running comparison until a terminal status and stops polling', async () => {
  vi.useFakeTimers()
  const item: TaskSummary = {
    ...live,
    kind: 'prompt_comparison',
    progress: { current: 3, total: 8, stage: 'evaluation', corrections: 0 },
  }
  const p = props([item])
  await act(async () => {
    render(<TaskCenter {...p} />)
  })
  expect(screen.getByRole('progressbar', { name: '版本评测进度' })).toHaveAttribute('value', '3')
  expect(screen.getByRole('progressbar')).toHaveAttribute('max', '8')
  const cancelled = { ...item, status: 'cancelled', finished_at: time } as const
  vi.mocked(p.client.list).mockResolvedValue([cancelled])
  vi.mocked(p.client.get).mockResolvedValue({ ...cancelled, result: null })
  await act(() => vi.advanceTimersByTimeAsync(4000))
  const count = vi.mocked(p.client.list).mock.calls.length
  expect(count).toBeGreaterThan(1)
  expect(screen.getByRole('article', { name: '任务详情' })).toHaveTextContent('已取消')
  await act(() => vi.advanceTimersByTimeAsync(16000))
  expect(p.client.list).toHaveBeenCalledTimes(count)
})

it('never replaces a newer selection with an old detail or exposes raw markup', async () => {
  const p = props([done, { ...done, id: second }])
  let resolve!: (value: TaskDetail) => void
  vi.mocked(p.client.get)
    .mockImplementationOnce(
      () =>
        new Promise<TaskDetail>((r) => {
          resolve = r
        }),
    )
    .mockResolvedValue({ ...detail, id: second })
  render(<TaskCenter {...p} />)
  await waitFor(() => expect(p.client.get).toHaveBeenCalledTimes(1))
  fireEvent.click(screen.getByRole('button', { name: /22222222/ }))
  expect(await screen.findByText('<b>done</b>')).toBeVisible()
  await act(async () => resolve({ ...detail, result: { ...detail.result!, answer: 'OLD_ANSWER' } }))
  expect(screen.queryByText('OLD_ANSWER')).not.toBeInTheDocument()
  expect(vi.mocked(p.client.get).mock.calls[0][1].aborted).toBe(true)
  fireEvent.click(button('查看运行回放'))
  expect(p.onOpenRun).toHaveBeenCalledWith(runId)
})

it('hands a paused job over to the existing approval inbox without re-execution', async () => {
  const waiting = { ...live, status: 'waiting_approval' } as const
  const p = props([waiting])
  vi.mocked(p.client.get).mockResolvedValue({
    ...waiting,
    result: {
      ...detail.result!,
      approval_id: approval,
      stop_reason: 'approval_required',
      answer: null,
    },
  })
  render(<TaskCenter {...p} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看审批' }))
  expect(p.onOpenApproval).toHaveBeenCalledWith(approval, runId)
  expect(screen.queryByRole('button', { name: '取消任务' })).not.toBeInTheDocument()
  expect(p.client.submit).not.toHaveBeenCalled()
})

it('keeps read-only actions disabled and reloads after a rejected cancellation', async () => {
  const p = props()
  const { rerender } = render(<TaskCenter {...p} readOnly />)
  await screen.findByRole('article', { name: '任务详情' })
  expect(screen.queryByRole('button', { name: '取消任务' })).not.toBeInTheDocument()
  rerender(<TaskCenter {...p} />)
  vi.mocked(p.client.cancel).mockRejectedValue(new TaskClientError(409))
  vi.mocked(p.client.list).mockResolvedValue([done])
  fireEvent.click(button('取消任务'))
  fireEvent.click(button('确认取消'))
  expect(await screen.findByText('<b>done</b>')).toBeVisible()
  expect(p.client.cancel).toHaveBeenCalledOnce()
})

it('reuses the idempotency key for an ambiguous transport failure, changes it for new input', async () => {
  const { client } = props()
  const open = vi.fn()
  vi.mocked(client.submit).mockRejectedValueOnce(new Error('PRIVATE')).mockResolvedValue(pending)
  const submit = (message: string) => (
    <TaskSubmit
      client={client}
      request={{ kind: 'agent_run', input: { message } }}
      onOpen={open}
      label="后台运行"
    />
  )
  const { rerender } = render(submit('one'))
  fireEvent.click(button('后台运行'))
  expect(await screen.findByRole('alert')).not.toHaveTextContent('PRIVATE')
  fireEvent.click(button('后台运行'))
  fireEvent.click(await screen.findByRole('button', { name: '查看任务' }))
  expect(open).toHaveBeenCalledWith(id)
  rerender(submit('two'))
  fireEvent.click(button('后台运行'))
  await waitFor(() => expect(client.submit).toHaveBeenCalledTimes(3))
  const keys = vi.mocked(client.submit).mock.calls.map((call) => call[1])
  expect(keys[0]).toBeTruthy()
  expect(keys[1]).toBe(keys[0])
  expect(keys[2]).not.toBe(keys[0])
})

it('queues only the current Agent draft with workspace and correction settings', async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = []
  sessionStorage.setItem(USER_KEY_STORAGE, 'sk-session')
  sessionStorage.setItem(WORKSPACE_STORAGE, 'ws-a')
  vi.stubGlobal('fetch', async (input: string, init?: RequestInit) => {
    const url = String(input)
    calls.push({ url, init })
    if (url.endsWith('/auth/me'))
      return Response.json({
        active_workspace_id: 'ws-a',
        can_switch_workspace: true,
        workspaces: [{ id: 'ws-a', name: 'A', role: 'owner' }],
      })
    if (url.endsWith('/tasks')) return Response.json(pending, { status: 202 })
    if (url.includes('/tasks?')) return Response.json([done])
    if (url.endsWith('/tasks/' + id)) return Response.json(detail)
    return Response.json([])
  })
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '对话工作台' }))
  expect(screen.queryByRole('button', { name: '后台运行' })).not.toBeInTheDocument()
  fireEvent.click(button('Agent Run 模式'))
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '异步计算' } })
  fireEvent.change(screen.getByRole('combobox', { name: '自动纠错' }), { target: { value: '2' } })
  fireEvent.click(button('后台运行'))
  const view = await screen.findByRole('button', { name: '查看任务' })
  const submissions = calls.filter(
    (call) => call.url.endsWith('/tasks') && call.init?.method === 'POST',
  )
  expect(submissions).toHaveLength(1)
  const request = submissions[0].init!
  expect(new Headers(request.headers).get('X-Workspace-Id')).toBe('ws-a')
  expect(JSON.parse(String(request.body))).toEqual({
    kind: 'agent_run',
    input: { message: '异步计算', max_corrections: 2 },
  })
  expect(calls.some((call) => call.url.includes('/agent/runs'))).toBe(false)
  fireEvent.click(view)
  const panel = await screen.findByRole('article', { name: '任务详情' })
  expect(await within(panel).findByText('<b>done</b>')).toBeVisible()
})

it('keeps approval execution live and labels an abbreviated result as a summary', async () => {
  vi.useFakeTimers()
  const resuming = { ...live, status: 'resuming' } as const
  const p = props([resuming])
  vi.mocked(p.client.get).mockResolvedValue({
    ...resuming,
    result: {
      ...detail.result!,
      approval_id: approval,
      stop_reason: null,
      total_tokens: null,
      answer: null,
    },
  })
  await act(async () => {
    render(<TaskCenter {...p} />)
  })
  const view = screen.getByRole('article', { name: '任务详情' })
  expect(view).toHaveTextContent('审批后执行中')
  expect(view).not.toHaveTextContent('工具尚未执行')
  expect(screen.queryByRole('button', { name: '取消任务' })).not.toBeInTheDocument()
  vi.mocked(p.client.list).mockResolvedValue([done])
  vi.mocked(p.client.get).mockResolvedValue({
    ...detail,
    result: { ...detail.result!, answer_truncated: true },
  })
  await act(() => vi.advanceTimersByTimeAsync(4000))
  expect(view).toHaveTextContent('回答摘要')
  expect(view).not.toHaveTextContent('最终回答')
})

it.each([401, 403])('clears cached answers when refreshing returns HTTP %d', async (status) => {
  const p = props([done])
  render(<TaskCenter {...p} />)
  expect(await screen.findByText('<b>done</b>')).toBeVisible()
  vi.mocked(p.client.list).mockRejectedValueOnce(new TaskClientError(status))
  fireEvent.click(button('刷新任务'))
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.queryByText('<b>done</b>')).not.toBeInTheDocument()
  expect(screen.queryByRole('article', { name: '任务详情' })).not.toBeInTheDocument()
})

it('still lists current tasks if a selected receipt expired', async () => {
  const p = props([done])
  vi.mocked(p.client.get).mockImplementation(async (requested) => {
    if (requested === second) throw new TaskClientError(404)
    return detail
  })
  render(<TaskCenter {...p} focusId={second} />)
  expect(await screen.findByText('<b>done</b>')).toBeVisible()
  expect(screen.getByText(/原任务已不可用/)).toBeVisible()
})

it('keeps a cancelled receipt visible when the following refresh fails', async () => {
  const p = props([pending])
  vi.mocked(p.client.cancel).mockResolvedValue({
    ...pending,
    status: 'cancelled',
    finished_at: time,
  })
  render(<TaskCenter {...p} />)
  const view = await screen.findByRole('article', { name: '任务详情' })
  vi.mocked(p.client.list).mockRejectedValueOnce(new TaskClientError(503))
  fireEvent.click(button('取消任务'))
  fireEvent.click(button('确认取消'))
  await screen.findByRole('alert')
  expect(view).toHaveTextContent('已取消')
  expect(screen.queryByRole('button', { name: '取消任务' })).not.toBeInTheDocument()
})
