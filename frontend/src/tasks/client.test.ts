import { describe, expect, it, vi } from 'vitest'
import { createTaskClient, TaskClientError } from './client.ts'

const id = 'a'.repeat(32)
const time = '2026-12-29T13:00:00Z'
const job = {
  id,
  kind: 'agent_run',
  status: 'queued',
  created_at: time,
  updated_at: time,
  started_at: null,
  finished_at: null,
  error_code: null,
  progress: { stage: 'pending', current: 0, total: null, corrections: 0 },
}
const result = {
  run_id: 'b'.repeat(32),
  approval_id: null,
  comparison_id: null,
  stop_reason: 'direct_answer',
  total_tokens: 15,
  answer: 'done',
  answer_truncated: false,
  replay_available: true,
}
const finished = { ...job, started_at: time, finished_at: time, status: 'completed', result }
const signal = new AbortController().signal

describe('background task client', () => {
  it('uses the configured fetch, scopes list filters and never returns private fields', async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json(job, { status: 202 }))
      .mockResolvedValueOnce(
        Response.json([{ ...job, payload: { message: 'PRIVATE' }, result: { answer: 'PRIVATE' } }]),
      )
      .mockResolvedValueOnce(
        Response.json({ ...finished, result: { ...result, checkpoint: 'PRIVATE' } }),
      )
      .mockResolvedValueOnce(Response.json({ ...job, status: 'cancelled', finished_at: time }))
    const client = createTaskClient({ apiBaseUrl: 'http://local/', apiKey: 'secret', fetchImpl })
    const data = { kind: 'agent_run', input: { message: 'hello', max_corrections: 1 } } as const
    await client.submit(data, 'key-1', signal)
    const list = await client.list('agent_run', 20, signal)
    const detail = await client.get(id, signal)
    await client.cancel(id, signal)
    expect(list).toEqual([job])
    expect(detail).toEqual(finished)
    const [create, query, read, cancel] = fetchImpl.mock.calls
    expect(create[0]).toBe('http://local/api/v1/tasks')
    expect(create[1]).toMatchObject({
      method: 'POST',
      headers: { Authorization: 'Bearer secret', 'Idempotency-Key': 'key-1' },
      body: JSON.stringify(data),
      signal,
    })
    const url = new URL(String(query[0]))
    expect(url.searchParams.get('offset')).toBe('20')
    expect(url.searchParams.get('kind')).toBe('agent_run')
    expect(url.searchParams.get('limit')).toBe('21')
    expect(read[0]).toBe('http://local/api/v1/tasks/' + id)
    expect(cancel[0]).toBe('http://local/api/v1/tasks/' + id + '/cancel')
    expect(cancel[1]?.method).toBe('POST')
    expect(cancel[1]?.body).toBeUndefined()
  })

  it.each([
    { ...finished, id: 'b'.repeat(32) },
    { ...finished, kind: 'unsupported' },
    { ...finished, status: 'unknown' },
    { ...finished, status: 'waiting_approval' },
    { ...finished, result: { ...result, approval_id: 'c'.repeat(32) } },
    { ...finished, result: { ...result, run_id: '../wrong' } },
    { ...finished, result: { ...result, total_tokens: -2 } },
    { ...finished, result: { ...result, comparison_id: 4 } },
    { ...finished, progress: { ...job.progress, current: 3, total: 2 } },
    { ...finished, progress: { ...job.progress, current: -1 } },
    { ...finished, created_at: 'invalid' },
  ])('rejects inconsistent task metadata %#', async (value) => {
    const client = createTaskClient({ fetchImpl: vi.fn().mockResolvedValue(Response.json(value)) })
    await expect(client.get(id, signal)).rejects.toThrow(TaskClientError)
  })

  it.each([401, 403, 404, 409, 422, 429, 503])(
    'does not echo server errors on HTTP %i',
    async (status) => {
      const client = createTaskClient({
        fetchImpl: vi
          .fn()
          .mockResolvedValue(Response.json({ detail: 'PRIVATE_PROVIDER_ERROR' }, { status })),
      })
      await expect(client.cancel(id, signal)).rejects.toMatchObject({
        status,
        message: expect.not.stringContaining('PRIVATE'),
      })
    },
  )

  it('refuses an untrusted task path before sending credentials', async () => {
    const fetchImpl = vi.fn<typeof fetch>()
    const client = createTaskClient({ fetchImpl })
    await expect(client.get('../groups', signal)).rejects.toThrow(TaskClientError)
    await expect(client.cancel('../groups', signal)).rejects.toThrow(TaskClientError)
    expect(fetchImpl).not.toHaveBeenCalled()
  })
})

it('keeps a valid approval link during a resuming operation', async () => {
  const response = {
    ...job,
    status: 'resuming',
    result: {
      ...result,
      stop_reason: null,
      approval_id: 'c'.repeat(32),
      answer: null,
      total_tokens: null,
    },
  }
  const client = createTaskClient({ fetchImpl: vi.fn().mockResolvedValue(Response.json(response)) })
  expect(await client.get(id, signal)).toEqual(response)
})
