import '@testing-library/jest-dom/vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from '../App.tsx'
import { USER_KEY_STORAGE } from '../admin/AdminDashboard.tsx'
import { createAgentClient } from '../agent/client.ts'
import { ApprovalCenter } from './ApprovalCenter.tsx'
import { createApprovalClient } from './client.ts'

const path = '/api/v1/agent/approvals'
const id = '1'.repeat(32)
const secondId = '2'.repeat(32)
const runId = '3'.repeat(32)
const pending = {
  id,
  run_id: runId,
  step_index: 2,
  tool_name: 'code_executor',
  risk_level: 'high',
  status: 'pending',
  requester_id: 'requester-1',
  created_at: new Date().toISOString(),
  expires_at: new Date(Date.now() + 900000).toISOString(),
  decided_by: null,
  decided_at: null,
  can_approve: true,
  can_reject: true,
  argument_preview: 'sum([2, 3, 5])',
  feedback: null,
  result: null,
}
const approved = {
  ...pending,
  status: 'approved',
  can_approve: false,
  can_reject: false,
  decided_by: 'reviewer-2',
  decided_at: new Date().toISOString(),
  argument_preview: null,
  result: {
    run_id: runId,
    status: 'completed',
    stop_reason: 'direct_answer',
    answer: '计算结果为 10。',
    approval_id: null,
    total_tokens: 30,
  },
}
const paused = {
  run_id: runId,
  status: 'waiting_approval',
  stop_reason: 'approval_required',
  approval_id: id,
  answer: null,
  steps: [
    { index: 2, decision_kind: 'tool_call', tool_names: ['code_executor'], tool_succeeded: null },
  ],
  events: [],
  usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, estimated: false },
}
const stream = [
  { event: 'run_started' },
  { event: 'step_started', step_index: 2 },
  {
    event: 'step_planned',
    step_index: 2,
    decision_kind: 'tool_call',
    tool_count: 1,
    tool_names: ['code_executor'],
  },
  { event: 'step_completed', step_index: 2 },
  {
    event: 'run_stopped',
    status: 'waiting_approval',
    stop_reason: 'approval_required',
    approval_id: id,
  },
]
  .map(
    (event, sequence) =>
      `event: ${event.event}\ndata: ${JSON.stringify({ ...event, sequence, run_id: runId })}\n\n`,
  )
  .join('')

type Entry = {
  url: string
  method: string
  headers: Headers
  body: unknown
  signal?: AbortSignal | null
}

function serve(reply?: (request: Entry) => Response | Promise<Response> | undefined): Entry[] {
  sessionStorage.setItem(USER_KEY_STORAGE, 'sk-session')
  const calls: Entry[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const headers = new Headers(init?.headers)
    const request = {
      url,
      headers,
      method: init?.method ?? 'GET',
      body: init?.body ? JSON.parse(String(init.body)) : null,
      signal: init?.signal,
    }
    calls.push(request)
    const custom = reply?.(request)
    if (custom) return custom
    if (url.endsWith('/auth/me'))
      return Response.json({
        active_workspace_id: headers.get('X-Workspace-Id') ?? 'ws-a',
        can_switch_workspace: true,
        workspaces: [
          { id: 'ws-a', name: 'A', role: 'owner' },
          { id: 'ws-b', name: 'B', role: 'member' },
        ],
      })
    if (url.endsWith('/agent/runs/stream')) return new Response(stream)
    if (url.endsWith('/agent/runs')) return Response.json(paused)
    if (url === path || url.startsWith(path + '?')) return Response.json([pending])
    if (url === path + '/' + id) return Response.json(pending)
    if (url === path + '/' + id + '/approve') return Response.json(approved)
    return Response.json([])
  })
  return calls
}

const button = (name: string): HTMLElement => screen.getByRole('button', { name })
const click = (name: string): void => {
  fireEvent.click(button(name))
}
const launch = (): void => {
  click('对话工作台')
  click('Agent Run 模式')
  fireEvent.change(screen.getByLabelText('输入消息'), { target: { value: '演示人工审批' } })
  click('运行 Agent')
}
const renderCenter = (): void => {
  const client = createApprovalClient({ apiKey: 'sk-session' })
  render(<ApprovalCenter client={client} initial={null} onReviewed={() => {}} />)
}
const openCenter = async (): Promise<void> => {
  renderCenter()
  await screen.findByText(pending.argument_preview)
}

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.unstubAllGlobals()
})

describe('Agent approval', () => {
  it.each(['stream', 'sync'])(
    'keeps %s paused runs distinct from completed tool executions',
    async (mode) => {
      const calls = serve()
      const sync = createAgentClient({ apiKey: 'sk-session' })
      render(<App agentClient={mode === 'sync' ? { runAgent: sync.runAgent } : undefined} />)
      launch()
      const open = await screen.findByRole('button', { name: '查看审批' })
      expect(screen.getByRole('status')).toHaveTextContent('等待审批')
      expect(screen.getByText(/工具调用：实际 0 次/)).toBeVisible()
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(button('运行 Agent')).toBeDisabled()
      expect(screen.queryByText('工具调用成功')).not.toBeInTheDocument()
      expect(screen.queryByText('工具调用失败')).not.toBeInTheDocument()
      fireEvent.click(open)
      await screen.findByText(pending.argument_preview)
      expect(calls.some((call) => call.url === path + '/' + id)).toBe(true)
      click('批准执行')
      expect(calls.some((call) => call.url.endsWith('/approve'))).toBe(false)
      click('确认批准')
      await screen.findByText('计算结果为 10。')
      expect(calls.filter((call) => call.url.endsWith('/approve'))).toHaveLength(1)
      click('对话工作台')
      expect(
        within(screen.getByRole('list', { name: '消息列表' })).getByText('计算结果为 10。'),
      ).toBeVisible()
      expect(screen.queryByRole('button', { name: '查看审批' })).not.toBeInTheDocument()
      expect(calls.filter((call) => call.url.includes('/agent/runs'))).toHaveLength(1)
    },
  )

  it('requires confirmation and sends only trimmed feedback once', async () => {
    let finish!: (response: Response) => void
    const response = new Promise<Response>((resolve) => {
      finish = resolve
    })
    const calls = serve(({ url }) => (url.endsWith('/reject') ? response : undefined))
    await openCenter()
    expect(screen.getByText('requester-1')).toBeVisible()
    fireEvent.change(screen.getByLabelText('审批意见（选填）'), {
      target: { value: '  请核实来源  ' },
    })
    click('拒绝请求')
    click('取消')
    expect(calls.some((call) => call.method === 'POST')).toBe(false)
    click('拒绝请求')
    const confirm = button('确认拒绝')
    fireEvent.click(confirm)
    fireEvent.click(confirm)
    const post = calls.filter((call) => call.method === 'POST')
    expect(post).toHaveLength(1)
    expect(post[0].url).toBe(path + '/' + id + '/reject')
    expect(post[0].body).toEqual({ feedback: '请核实来源' })
    expect(post[0].headers.get('Authorization')).toBe('Bearer sk-session')
    await act(async () =>
      finish(
        Response.json({ ...approved, status: 'rejected', result: null, feedback: '请核实来源' }),
      ),
    )
    expect(screen.getByText('请核实来源')).toBeVisible()
    expect(screen.getByText('reviewer-2')).toBeVisible()
    expect(screen.queryByText(pending.argument_preview)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
  })

  it('checks detail permissions, preview, and expiry before letting an operator approve', async () => {
    const hidden = { ...pending, argument_preview: null, can_approve: false }
    serve(({ url }) => (url === path + '/' + id ? Response.json(hidden) : undefined))
    renderCenter()
    expect(await screen.findByRole('button', { name: '拒绝请求' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
  })

  it.each([
    { expires_at: new Date(Date.now() - 1000).toISOString() },
    { argument_preview: null },
    { argument_preview: ' ' },
    { can_approve: false, can_reject: false },
  ])('does not approve invalid or restricted details %o', async (patch) => {
    serve(({ url }) =>
      url === path + '/' + id ? Response.json({ ...pending, ...patch }) : undefined,
    )
    renderCenter()
    await screen.findByText('requester-1')
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
  })

  it('explains a correction stop after approval without offering another execution', async () => {
    const calls = serve(({ url }) => {
      if (url.endsWith('/approve'))
        return Response.json({
          ...approved,
          result: {
            ...approved.result,
            status: 'stopped',
            stop_reason: 'correction_limit_reached',
            answer: null,
            total_tokens: 45,
          },
        })
    })
    renderCenter()
    await screen.findByRole('button', { name: '批准执行' })
    click('批准执行')
    click('确认批准')
    expect(await screen.findByText(/已达到自动纠错上限/)).toBeVisible()
    expect(screen.getByText('已停止 · 45 Token')).toBeVisible()
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1)
  })

  it('treats preview as plain text, never sends it, and opens the next approval', async () => {
    const preview = '<img src=x onerror="alert(1)">'
    const calls = serve(({ url }) => {
      if (url === path + '/' + id) return Response.json({ ...pending, argument_preview: preview })
      if (url.endsWith('/approve'))
        return Response.json({
          ...approved,
          result: {
            ...approved.result,
            status: 'waiting_approval',
            stop_reason: 'approval_required',
            answer: null,
            approval_id: secondId,
          },
        })
      if (url === path + '/' + secondId)
        return Response.json({
          ...pending,
          id: secondId,
          step_index: 3,
          argument_preview: 'next operation',
        })
    })
    renderCenter()
    await screen.findByText(preview)
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    click('批准执行')
    click('确认批准')
    fireEvent.click(await screen.findByRole('button', { name: '查看下一次审批' }))
    await screen.findByText('next operation')
    expect(calls.find((call) => call.method === 'POST')?.body).toEqual({})
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1)
  })

  it.each([403, 409, 410, 500])(
    'blocks resubmission on status %s and refreshes with no raw errors',
    async (status) => {
      let stale = false
      const calls = serve(({ url }) => {
        if (url.endsWith('/approve')) {
          stale = true
          return Response.json({ detail: 'PRIVATE_CREDENTIAL' }, { status })
        }
        if (stale && url === path + '/' + id) return Response.json(approved)
      })
      await openCenter()
      click('批准执行')
      click('确认批准')
      await screen.findByRole('alert')
      expect(screen.queryByText(/PRIVATE_CREDENTIAL/)).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
      click('刷新')
      await screen.findByText('计算结果为 10。')
      expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1)
    },
  )

  it('never shows another record when a different approval was requested', async () => {
    serve(({ url }) =>
      url === path + '/' + id ? Response.json({ ...pending, id: secondId }) : undefined,
    )
    renderCenter()
    await screen.findByRole('alert')
    expect(screen.queryByText(pending.argument_preview)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
  })

  it('drops the old workspace response and scopes later reads to the selected workspace', async () => {
    let finish!: (response: Response) => void
    const response = new Promise<Response>((resolve) => {
      finish = resolve
    })
    const calls = serve(({ url, headers }) => {
      if (url.startsWith(path) && headers.get('X-Workspace-Id') === 'ws-b') return Response.json([])
      if (url === path + '/' + id) return response
    })
    render(<App />)
    click('审批中心')
    const picker = await screen.findByRole('combobox', { name: '切换工作区' })
    await waitFor(() => expect(calls.some((call) => call.url === path + '/' + id)).toBe(true))
    fireEvent.change(picker, { target: { value: 'ws-b' } })
    await screen.findByText('暂无待处理审批。')
    await act(async () => finish(Response.json(pending)))
    expect(screen.queryByText(pending.argument_preview)).not.toBeInTheDocument()
    expect(
      calls.some(
        (call) => call.url.startsWith(path) && call.headers.get('X-Workspace-Id') === 'ws-b',
      ),
    ).toBe(true)
  })

  it('links a paused history replay to the original review without re-running the agent', async () => {
    const record = { run_id: runId, status: 'waiting_approval', model: 'mock', response: paused }
    const calls = serve(({ url }) => {
      if (url === '/api/v1/runs') return Response.json([record])
      if (url === '/api/v1/runs/' + runId) return Response.json(record)
    })
    render(<App />)
    click('Run 历史')
    fireEvent.click(await screen.findByRole('button', { name: '回放' }))
    fireEvent.click(await screen.findByRole('button', { name: '查看审批' }))
    await screen.findByText(pending.argument_preview)
    expect(calls.some((call) => call.method === 'POST')).toBe(false)
  })

  it('does not let a late waiting detail override history when switching tabs', async () => {
    let finish!: (response: Response) => void
    const delayed = new Promise<Response>((resolve) => {
      finish = resolve
    })
    const last = { ...approved, id: secondId }
    const calls = serve(({ url }) => {
      if (url === path) return Response.json([pending, last])
      if (url === path + '/' + id) return delayed
      if (url === path + '/' + secondId) return Response.json(last)
    })
    renderCenter()
    await waitFor(() => expect(calls.some((call) => call.url === path + '/' + id)).toBe(true))
    click('审批历史')
    await screen.findByText('计算结果为 10。')
    await act(async () => finish(Response.json(pending)))
    expect(screen.queryByText(pending.argument_preview)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
  })

  it('does not accept a nested approval that redirects to itself', async () => {
    serve(({ url }) =>
      url === path + '/' + id
        ? Response.json({
            ...approved,
            result: {
              ...approved.result,
              status: 'waiting_approval',
              approval_id: id,
              stop_reason: 'approval_required',
              answer: null,
            },
          })
        : undefined,
    )
    renderCenter()
    await screen.findByRole('alert')
    expect(screen.queryByRole('button', { name: '查看下一次审批' })).not.toBeInTheDocument()
  })

  it('never gives a different approval the previous selection’s confirmation', async () => {
    const other = {
      ...pending,
      id: secondId,
      tool_name: 'second_tool',
      argument_preview: 'other input',
    }
    const calls = serve(({ url }) => {
      if (url.startsWith(path + '?')) return Response.json([pending, other])
      if (url === path + '/' + secondId) return Response.json(other)
    })
    await openCenter()
    click('批准执行')
    fireEvent.click(screen.getByRole('button', { name: /second_tool/ }))
    await screen.findByText('other input')
    expect(screen.queryByRole('button', { name: '确认批准' })).not.toBeInTheDocument()
    expect(calls.some((call) => call.method === 'POST')).toBe(false)
  })

  it('refuses an approval fetched from the workbench when the run does not match', async () => {
    serve(({ url }) =>
      url === path + '/' + id ? Response.json({ ...pending, run_id: 'foreign-run' }) : undefined,
    )
    render(<App />)
    launch()
    fireEvent.click(await screen.findByRole('button', { name: '查看审批' }))
    await screen.findByRole('alert')
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
    expect(screen.queryByText(pending.argument_preview)).not.toBeInTheDocument()
  })

  it('keeps approval controls locked if completion arrived after its workspace list was fetched', async () => {
    serve(({ url }) => (url === path + '/' + id ? Response.json(approved) : undefined))
    renderCenter()
    await screen.findByText('计算结果为 10。')
    const list = screen.getByRole('complementary', { name: '审批列表' })
    expect(within(list).queryByRole('button', { name: /code_executor/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '批准执行' })).not.toBeInTheDocument()
  })

  it('shows a failed resume without offering to repeat a possibly executed call', async () => {
    serve(({ url }) =>
      url.endsWith('/approve')
        ? Response.json({ ...approved, status: 'failed', result: null })
        : undefined,
    )
    render(<App />)
    launch()
    fireEvent.click(await screen.findByRole('button', { name: '查看审批' }))
    fireEvent.click(await screen.findByRole('button', { name: '批准执行' }))
    click('确认批准')
    await screen.findByText(/避免重复操作/)
    click('对话工作台')
    expect(screen.getByText('停止原因：approval_failed')).toBeVisible()
    expect(screen.getByRole('list', { name: '消息列表' })).toHaveTextContent('审批后恢复失败')
    expect(screen.queryByRole('button', { name: /重新运行|查看审批/ })).not.toBeInTheDocument()
  })
})
