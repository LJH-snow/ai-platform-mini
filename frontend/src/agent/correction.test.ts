import { expect, it, vi } from 'vitest'
import { AgentResponseError, createAgentClient } from './client.ts'
import { calculationPreview } from './correction.ts'
import { initialAgentStreamState, reduceAgentStream } from './reducer.ts'
import { AgentStreamFormatError, parseAgentStreamEvent, type AgentStreamEvent } from './stream.ts'

const signal = new AbortController().signal
it('only previews short arithmetic from a public calculator summary', () => {
  expect(calculationPreview('expression: 6 × 7')).toBe('6 × 7')
  expect(calculationPreview('expression: 6 * 7')).toBe('6 * 7')
  expect(calculationPreview('expression: secret=123')).toBeNull()
  expect(calculationPreview('expression: ' + '1234'.repeat(14))).toBeNull()
  expect(calculationPreview('parameters: 1')).toBeNull()
  expect(calculationPreview(null)).toBeNull()
})

const input = { message: 'test', history: [], maxCorrections: 2 }
const correction = { attempt: 1, limit: 2, reason: 'invalid_calculation' } as const
const fix = {
  event: 'correction_started',
  step_index: 2,
  run_id: 'r',
  sequence: 4,
  cumulative_token_usage: 15,
  correction,
} as const

const failure = {
  index: 1,
  decision_kind: 'tool_call',
  tool_names: ['calculator'],
  tool_succeeded: false,
  tool_calls: [
    {
      call_id: 'first',
      name: 'calculator',
      succeeded: false,
      truncated: false,
      error_code: 'invalid_calculation',
      error_message: null,
    },
  ],
}
const blocked = {
  run_id: 'r',
  status: 'stopped',
  stop_reason: 'repeated_tool_call',
  answer: null,
  steps: [
    failure,
    { index: 2, decision_kind: 'tool_call', tool_names: ['calculator'], tool_succeeded: null },
  ],
  events: [
    { kind: 'correction_started', step_index: 2, status: null, stop_reason: null, correction },
  ],
  usage: { prompt_tokens: 20, completion_tokens: 10, total_tokens: 30, estimated: false },
}

it('sends an optional bounded correction policy in both request formats', async () => {
  const fetchImpl = vi
    .fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(blocked))
    .mockResolvedValueOnce(
      new Response('event: correction_started\ndata: ' + JSON.stringify(fix) + '\n\n', {
        headers: { 'Content-Type': 'text/event-stream' },
      }),
    )
    .mockResolvedValueOnce(Response.json(blocked))
  const client = createAgentClient({ fetchImpl })
  const run = await client.runAgent(input, signal)
  const onEvent = vi.fn()
  await client.streamAgent!(input, { onEvent }, signal)
  await client.runAgent({ ...input, maxCorrections: 0 }, signal)
  const limits = fetchImpl.mock.calls.map(
    ([, options]) => JSON.parse(String(options?.body)).max_corrections,
  )
  expect(limits).toEqual([2, 2, undefined])
  expect(onEvent).toHaveBeenCalledWith(fix)
  expect(run.stopReason).toBe('repeated_tool_call')
  expect(run.steps[0]?.toolCalls[0]?.errorCode).toBe('invalid_calculation')
  expect(run.steps[1]?.events[0]?.correction).toEqual(correction)
  expect(run.steps[1]?.toolNames).toEqual(['calculator'])
  expect(run.steps[1]?.toolCalls).toEqual([])
  expect(run.steps.map((step) => step.status)).toEqual(['failed', 'stopped'])
})

it.each([-1, 4, 1.5, NaN, Infinity])(
  'rejects a correction limit of %s before fetch',
  async (maxCorrections) => {
    const fetchImpl = vi.fn<typeof fetch>()
    const client = createAgentClient({ fetchImpl })
    await expect(client.runAgent({ ...input, maxCorrections }, signal)).rejects.toThrow(RangeError)
    await expect(
      client.streamAgent!({ ...input, maxCorrections }, { onEvent: vi.fn() }, signal),
    ).rejects.toThrow(RangeError)
    expect(fetchImpl).not.toHaveBeenCalled()
  },
)

it.each([
  { correction: null },
  { correction: { ...correction, reason: 'private_error' } },
  { correction: { ...correction, reason: '__proto__' } },
  { correction: { ...correction, attempt: 0 } },
  { correction: { ...correction, attempt: 1.1 } },
  { correction: { ...correction, attempt: 3 } },
  { correction: { ...correction, limit: 4 } },
  { step_index: 1 },
  { step_index: null },
])('rejects malformed correction metadata %o', async (override) => {
  expect(() => parseAgentStreamEvent(fix.event, JSON.stringify({ ...fix, ...override }))).toThrow(
    AgentStreamFormatError,
  )
  const response = { ...blocked, events: [{ ...blocked.events[0], ...override }] }
  const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(Response.json(response))
  await expect(createAgentClient({ fetchImpl }).runAgent(input, signal)).rejects.toThrow(
    AgentResponseError,
  )
})

it('projects only safe correction fields and clears incomplete totals on interruption', () => {
  const parsed = parseAgentStreamEvent(
    fix.event,
    JSON.stringify({ ...fix, correction: { ...correction, feedback: 'private' } }),
  )
  expect(parsed).toEqual(fix)
  const events: AgentStreamEvent[] = [
    { event: 'step_planned', step_index: 1, run_id: 'r', sequence: 1, decision_kind: 'tool_call' },
    {
      event: 'tool_failed',
      step_index: 1,
      run_id: 'r',
      sequence: 2,
      tool_name: 'calculator',
      succeeded: false,
      error_code: 'invalid_calculation',
    },
    { event: 'step_completed', step_index: 1, run_id: 'r', sequence: 3 },
    fix,
    {
      event: 'run_timed_out',
      run_id: 'r',
      sequence: 5,
      stop_reason: 'deadline_exceeded',
      occurred_at: '2026-12-29T12:00:00Z',
    },
  ]
  const state = events.reduce(reduceAgentStream, initialAgentStreamState)
  expect(state.run?.steps.map((step) => step.status)).toEqual(['failed', 'timed_out'])
  expect(state.run?.steps[1]?.events[0]?.correction).toEqual(correction)
  expect(state.run?.steps[1]?.completedAt).toBeNull()
  expect(state.run?.steps[1]?.durationMs).toBeNull()
  expect(state.run?.usage).toMatchObject({ totalTokens: null, estimated: true })
})

it('retains the correction attempt once and never fabricates a blocked invocation', () => {
  const events: AgentStreamEvent[] = [
    fix,
    fix,
    {
      event: 'step_planned',
      step_index: 2,
      run_id: 'r',
      sequence: 5,
      decision_kind: 'tool_call',
      tool_names: ['calculator'],
    },
    {
      event: 'run_stopped',
      run_id: 'r',
      sequence: 6,
      stop_reason: 'repeated_tool_call',
      cumulative_token_usage: 30,
    },
  ]
  const state = events.reduce(reduceAgentStream, initialAgentStreamState)
  expect(state.run?.events.filter((event) => event.correction)).toHaveLength(1)
  expect(state.run?.steps[0]).toMatchObject({
    status: 'stopped',
    toolCalls: [],
    toolNames: ['calculator'],
  })
  expect(state.run?.usage.totalTokens).toBe(30)
})

it('keeps a budget-blocked corrected plan out of tool execution counts', async () => {
  const fetchImpl = vi
    .fn<typeof fetch>()
    .mockResolvedValue(Response.json({ ...blocked, stop_reason: 'token_budget_exceeded' }))
  const run = await createAgentClient({ fetchImpl }).runAgent(input, signal)
  expect(run.steps[1]?.toolCalls).toEqual([])
})
