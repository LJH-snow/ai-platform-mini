import '@testing-library/jest-dom/vitest'
import { createTaskClient } from '../tasks/client.ts'
import type { TaskTarget } from '../tasks/TaskSubmit.tsx'

import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PromptStudio } from './PromptStudio.tsx'
import { createConfigClient } from './config-client.ts'

const base = '/api/v1/benchmarks/prompt-comparisons'
const prompt = 'issue triage'
const versions = [
  { version: 4, is_active: false },
  { version: 2, is_active: true },
]
const agent = {
  id: 'a1',
  workspace_id: 'w1',
  name: '客服助手',
  model: 'qwen3',
  temperature: 0.3,
  prompt_ref: 'other@1',
  max_steps: 4,
  enabled: true,
  tool_names: ['calculator'],
}
const defaultCases = [
  { message: '2 + 2', expected_tool_calls: ['calculator'] },
  { message: '3 + 3', expected_tool_calls: ['calculator'] },
  { message: 'Search', expected_tool_calls: ['knowledge_search'] },
]
const metrics = {
  pass_rate: 1,
  task_completion_rate: 1,
  tool_call_accuracy: 1,
  average_steps: 2,
  average_latency_ms: 100,
  average_tokens: 15,
  total_tokens: 15,
}
const summary = {
  id: 12,
  created_at: '2026-12-18T08:00:00Z',
  agent_id: agent.id,
  agent_name: agent.name,
  model: agent.model,
  temperature: agent.temperature,
  max_steps: agent.max_steps,
  tool_names: agent.tool_names,
  prompt_name: prompt,
  baseline_version: 2,
  candidate_version: 4,
  task_set: 'custom',
  dataset_id: 'dataset-1',
  task_count: 1,
  regression_count: 1,
  improvement_count: 0,
  baseline: metrics,
  candidate: {
    ...metrics,
    pass_rate: 0,
    average_latency_ms: 75,
    average_tokens: null,
    total_tokens: null,
  },
  delta: {
    pass_rate: -1,
    task_completion_rate: 0,
    tool_call_accuracy: 0,
    average_steps: 0,
    average_latency_ms: -25,
    average_tokens: null,
    total_tokens: null,
  },
}
const outcome = {
  status: 'completed',
  passed: true,
  tool_calls: ['calculator'],
  tools_matched: true,
  answer_matched: true,
  steps: 2,
  latency_ms: 100,
  total_tokens: 15,
  reason: null,
}
const detail = {
  ...summary,
  cases: [
    {
      index: 1,
      expected_tool_calls: ['calculator'],
      check_answer: true,
      change: 'regression',
      baseline: outcome,
      candidate: {
        ...outcome,
        passed: false,
        answer_matched: false,
        total_tokens: null,
        latency_ms: 75,
        reason: '回答未包含期望内容',
      },
    },
  ],
}

type Wire = { path: string; method: string; init?: RequestInit }

async function openComparison(
  extra?: (call: Wire) => Response | Promise<Response> | undefined,
  taskTarget?: TaskTarget,
): Promise<Wire[]> {
  const calls: Wire[] = []
  const client = createConfigClient({
    apiKey: 'sk-test',
    fetchImpl: async (input, init) => {
      const call = { path: String(input), method: init?.method ?? 'GET', init }
      calls.push(call)
      const response = extra?.(call)
      if (response) return response
      if (call.path === '/api/v1/prompts')
        return Response.json([
          { name: prompt, active_version: 2, versions },
          { name: 'single', active_version: null, versions: [versions[0]] },
        ])
      if (call.path.endsWith('/versions'))
        return Response.json(
          versions.map((item) => ({
            ...item,
            name: prompt,
            content: '',
          })),
        )
      if (call.path === '/api/v1/agents')
        return Response.json([{ ...agent, id: 'disabled', name: '已停用', enabled: false }, agent])
      if (call.path === base + '/default-cases') return Response.json(defaultCases)
      if (call.path.startsWith(base + '?')) return Response.json([])
      if (call.path === base && call.method === 'POST')
        return Response.json(detail, { status: 201 })
      return new Response(null, { status: 404 })
    },
  })
  render(<PromptStudio client={client} onUsePrompt={() => {}} taskTarget={taskTarget} />)
  await screen.findByRole('button', { name: /issue triage/ })
  fireEvent.click(screen.getByRole('button', { name: '版本对比评测' }))
  return calls
}

function deferred(): { promise: Promise<Response>; resolve: (reply: Response) => void } {
  let resolve!: (reply: Response) => void
  const promise = new Promise<Response>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

const submit = (): HTMLElement => screen.getByRole('button', { name: '运行对比' })
const select = (name: string, value: string): void => {
  fireEvent.change(screen.getByLabelText(name), { target: { value } })
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('Prompt Studio comparisons', () => {
  it('queues exactly the selected pair without a second foreground run', async () => {
    const id = '1'.repeat(32)
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      Response.json(
        {
          id,
          kind: 'prompt_comparison',
          status: 'queued',
          progress: { stage: 'pending', current: 0, total: null, corrections: 0 },
          created_at: '2026-12-29T12:00:00Z',
          updated_at: '2026-12-29T12:00:00Z',
          started_at: null,
          finished_at: null,
          error_code: null,
        },
        { status: 202 },
      ),
    )
    const onOpen = vi.fn()
    const calls = await openComparison(undefined, {
      client: createTaskClient({ fetchImpl }),
      onOpen,
    })
    await screen.findByRole('option', { name: /客服助手/ })
    fireEvent.click(screen.getByRole('button', { name: '后台对比' }))
    fireEvent.click(await screen.findByRole('button', { name: '查看任务' }))
    expect(onOpen).toHaveBeenCalledWith(id)
    expect(JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))).toEqual({
      kind: 'prompt_comparison',
      input: { agent_id: agent.id, prompt_name: prompt, baseline_version: 2, candidate_version: 4 },
    })
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(0)
  })
  it('uses actual versions, enabled agents and an explicit run without changing the live template', async () => {
    const calls = await openComparison(({ path, method }) =>
      path === base && method === 'POST' ? new Response(null, { status: 429 }) : undefined,
    )
    await screen.findByRole('option', { name: /客服助手/ })
    expect(screen.queryByRole('option', { name: /已停用/ })).not.toBeInTheDocument()
    expect(screen.getByLabelText('基准版本')).toHaveValue('2')
    expect(screen.getByLabelText('候选版本')).toHaveValue('4')
    expect(await screen.findByText(/6 次 Agent/)).toBeVisible()
    expect(calls.filter((c) => c.method !== 'GET')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '交换版本' }))
    fireEvent.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent(/配额|频率/)
    const writes = calls.filter((c) => c.method !== 'GET')
    expect(writes).toHaveLength(1)
    expect(writes[0].path).toBe(base)
    expect(new Headers(writes[0].init?.headers).get('Authorization')).toBe('Bearer sk-test')
    expect(JSON.parse(String(writes[0].init?.body))).toEqual({
      agent_id: 'a1',
      prompt_name: prompt,
      baseline_version: 4,
      candidate_version: 2,
    })
  })

  it('evaluates a custom case and presents real regression reasons, token gaps and signed differences', async () => {
    const calls = await openComparison()
    await screen.findByRole('option', { name: /客服助手/ })
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))
    expect(submit()).toBeDisabled()
    select('用例 1 问题', '2 + 2')
    select('用例 1 回答应包含', '4')
    select('用例 1 工具检查', 'include')
    select('用例 1 期望工具', 'calculator, calculator')
    expect(submit()).toBeDisabled()
    select('用例 1 期望工具', 'calculator')
    fireEvent.click(submit())
    const table = await screen.findByRole('table', { name: '指标对比' })
    expect(screen.getByRole('heading', { name: '对比结果' })).toHaveFocus()
    expect(JSON.parse(String(calls.find((c) => c.method === 'POST')?.init?.body))).toEqual({
      agent_id: 'a1',
      prompt_name: prompt,
      baseline_version: 2,
      candidate_version: 4,
      cases: [
        { message: '2 + 2', expected_answer_contains: '4', expected_tool_calls: ['calculator'] },
      ],
    })
    expect(within(table).getByText(/-100 个百分点/)).toBeVisible()
    expect(within(table).getByText('-25 ms')).toBeVisible()
    expect(within(table).getByRole('row', { name: /总 Token/ })).toHaveTextContent('—')
    expect(screen.getByText('回答未包含期望内容')).toBeVisible()
    expect(screen.getByText('退步')).toBeVisible()
    expect(screen.getByLabelText('评测历史')).toHaveValue('12')
    expect(within(table).queryByText('2 + 2')).not.toBeInTheDocument()
  })

  it('does not start another run while a request is pending or show untrusted error text', async () => {
    const pending = deferred()
    const calls = await openComparison(({ method }) =>
      method === 'POST' ? pending.promise : undefined,
    )
    await waitFor(() => expect(submit()).toBeEnabled())
    fireEvent.click(submit())
    expect(screen.getByLabelText('评测 Agent')).toBeDisabled()
    expect(screen.getByRole('button', { name: /评测中/ })).toBeDisabled()
    await act(async () =>
      pending.resolve(Response.json({ detail: 'secret message' }, { status: 422 })),
    )
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1)
    expect(screen.getByRole('alert')).not.toHaveTextContent('secret message')
    expect(submit()).toBeEnabled()
  })

  it('shows saved snapshots without a live agent and drops old responses after switching templates', async () => {
    const late = deferred()
    const calls = await openComparison(({ path }) => {
      if (path === '/api/v1/agents') return Response.json([])
      if (
        path.startsWith(base + '?') &&
        new URL(path, 'http://test').searchParams.get('prompt_name') === prompt
      )
        return Response.json([summary, { ...summary, id: 11 }])
      if (path === base + '/12') return Response.json(detail)
      if (path === base + '/11') return late.promise
    })
    await screen.findByText(/Agent Studio/)
    expect(submit()).toBeDisabled()
    select('评测历史', '12')
    expect(await screen.findByRole('table', { name: '指标对比' })).toBeInTheDocument()
    select('评测历史', '11')
    fireEvent.click(screen.getByRole('button', { name: /single/ }))
    await act(async () => late.resolve(Response.json({ ...detail, id: 11 })))
    expect(await screen.findByText(/至少.*两个/)).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: '指标对比' })).not.toBeInTheDocument()
    expect(calls.every((call) => call.method === 'GET')).toBe(true)
  })

  it('can edit the default cases and distinguish no tool checks from requiring no tools', async () => {
    const calls = await openComparison(({ method }) =>
      method === 'POST' ? new Response(null, { status: 403 }) : undefined,
    )
    await screen.findByRole('option', { name: /客服助手/ })
    fireEvent.click(await screen.findByRole('button', { name: '复制为自定义用例' }))
    expect(screen.getByLabelText('用例 3 问题')).toHaveValue('Search')
    select('用例 1 工具检查', 'none')
    select('用例 2 工具检查', 'skip')
    fireEvent.click(screen.getByRole('button', { name: '删除用例 3' }))
    fireEvent.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent(/权限|角色/)
    const body = JSON.parse(String(calls.find((c) => c.method === 'POST')?.init?.body))
    expect(body.cases).toEqual([
      { message: '2 + 2', expected_tool_calls: [] },
      { message: '3 + 3' },
    ])
  })

  it('imports local JSON and refuses malformed datasets before sending anything', async () => {
    const user = userEvent.setup()
    const calls = await openComparison()
    await screen.findByRole('option', { name: /客服助手/ })
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))
    const upload = async (payload: unknown): Promise<void> => {
      const file = new File([JSON.stringify(payload)], 'cases.json', { type: 'application/json' })
      await user.upload(screen.getByLabelText('导入 JSON'), file)
    }
    await upload([{ message: '  ' }])
    expect(await screen.findByRole('alert')).toHaveTextContent(/问题/)
    await upload([{ message: 'hello', expected_answer_contains: 'Hi', expected_tool_calls: [] }])
    await waitFor(() => expect(screen.getByLabelText('用例 1 问题')).toHaveValue('hello'))
    expect(screen.getByLabelText('用例 1 工具检查')).toHaveValue('none')
    expect(screen.getByLabelText('用例 1 回答应包含')).toHaveValue('Hi')
    expect(calls.every((call) => call.method === 'GET')).toBe(true)
  })

  it('exports only the edited cases as reusable JSON', async () => {
    const calls = await openComparison()
    await screen.findByRole('option', { name: /客服助手/ })
    fireEvent.click(screen.getByRole('radio', { name: '自定义' }))
    select('用例 1 问题', 'hello')
    select('用例 1 回答应包含', 'OK')
    select('用例 1 工具检查', 'include')
    select('用例 1 期望工具', 'calculator, knowledge_search')
    let output: Blob | undefined
    vi.stubGlobal(
      'URL',
      class extends URL {
        static createObjectURL(blob: Blob): string {
          output = blob
          return 'blob:cases'
        }
        static revokeObjectURL(): void {}
      },
    )
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    fireEvent.click(screen.getByRole('button', { name: '导出 JSON' }))
    expect(output).toBeDefined()
    const text = await new Promise<string>((resolve) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result))
      reader.readAsText(output!)
    })
    expect(JSON.parse(text)).toEqual([
      {
        message: 'hello',
        expected_answer_contains: 'OK',
        expected_tool_calls: ['calculator', 'knowledge_search'],
      },
    ])
    expect(calls.every((call) => call.method === 'GET')).toBe(true)
  })

  it('distinguishes the global fallback from a local draft with the same version number', async () => {
    await openComparison(({ path }) =>
      path === '/api/v1/prompts'
        ? Response.json([
            {
              name: prompt,
              active_version: 1,
              versions: [
                { version: 1, is_active: false },
                { version: 2, is_active: false },
              ],
            },
          ])
        : undefined,
    )
    expect(screen.getByRole('button', { name: /issue triage/ })).toHaveTextContent('当前用全局 v1')
    expect(screen.getByText(/只显示本空间版本/)).toBeVisible()
    expect(screen.getByLabelText('基准版本')).toHaveValue('1')
    expect(screen.getByLabelText('候选版本')).toHaveValue('2')
    expect(screen.getByLabelText('基准版本')).not.toHaveTextContent('当前')
    await waitFor(() => expect(submit()).toBeEnabled())
    select('候选版本', '1')
    expect(submit()).toBeDisabled()
  })

  it('rejects a malformed result instead of inventing zero metrics', async () => {
    await openComparison(({ method }) =>
      method === 'POST' ? Response.json({ ...detail, baseline: {} }) : undefined,
    )
    await waitFor(() => expect(submit()).toBeEnabled())
    fireEvent.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent(/格式/)
    expect(screen.queryByRole('table', { name: '指标对比' })).not.toBeInTheDocument()
  })
})
