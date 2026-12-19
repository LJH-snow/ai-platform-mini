import '@testing-library/jest-dom/vitest'

import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { StrictMode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import App from '../App.tsx'
import { USER_KEY_STORAGE } from '../admin/AdminDashboard.tsx'

const spaces = [
  { id: 'ws-b', name: 'Team B', role: 'member' },
  { id: 'ws-a', name: 'Team A', role: 'owner' },
]

const profile = (id: string, switchable = true): Response =>
  Response.json({
    user: { id: 'u', email: 'u@test.com', display_name: 'User', status: 'active' },
    workspaces: spaces,
    active_workspace_id: id,
    can_switch_workspace: switchable,
  })

interface RequestRecord {
  path: string
  method: string
  workspace: string | null
  headers: Headers
  signal?: AbortSignal | null
}

function serve(
  resolve: (request: RequestRecord) => Response | Promise<Response> | undefined = () => undefined,
): RequestRecord[] {
  sessionStorage.setItem(USER_KEY_STORAGE, 'sk-session')
  const calls: RequestRecord[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input)
    const headers = new Headers(init?.headers)
    const workspace = headers.get('X-Workspace-Id')
    const call = { path, method: init?.method ?? 'GET', workspace, headers, signal: init?.signal }
    calls.push(call)
    const response = resolve(call)
    if (response) return response
    if (path === '/api/v1/auth/me') return profile(workspace ?? 'ws-a')
    if (path === '/api/v1/workspaces') return Response.json(spaces)
    if (path === '/api/v1/conversations') {
      const id = workspace ?? 'ws-a'
      return Response.json([
        { thread_id: id, title: 'history-' + id, created_at: null, updated_at: null },
      ])
    }
    return Response.json([])
  })
  return calls
}

const select = (): Promise<HTMLElement> => screen.findByRole('combobox', { name: '切换工作区' })
const change = (element: HTMLElement, id: string): void => {
  fireEvent.change(element, { target: { value: id } })
}

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.unstubAllGlobals()
  delete window.__AI_PLATFORM_RUNTIME_CONFIG__
})

describe('WorkspaceSwitcher', () => {
  it('uses the authenticated workspace even when it is not the first membership', async () => {
    serve()
    render(<App />)
    expect(await select()).toHaveValue('ws-a')
  })

  it('hides silently for a legacy key', async () => {
    serve(({ path }) =>
      path.endsWith('/me') || path.endsWith('/workspaces')
        ? new Response(null, { status: 401 })
        : undefined,
    )
    render(<App />)
    await screen.findByText('history-ws-a')
    expect(screen.queryByText('加载工作区失败')).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
  })

  it('shows the error for non-401 failures', async () => {
    serve(({ path }) => (path.endsWith('/me') ? new Response(null, { status: 503 }) : undefined))
    render(<App />)
    expect(await screen.findByText('加载工作区失败')).toBeInTheDocument()
  })

  it('hides without a configured key', () => {
    render(<App />)
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
  })

  it('disables both switching and creation for a fixed workspace key', async () => {
    serve(({ path }) => (path.endsWith('/me') ? profile('ws-a', false) : undefined))
    render(<App />)
    expect(await select()).toBeDisabled()
    expect(screen.getByText(/请重新登录后切换/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '工作空间' }))
    await screen.findByText('Team A')
    expect(screen.queryByText('Team B')).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText('新工作空间名称')).not.toBeInTheDocument()
  })

  it.each(['denied', 'mismatch'])('keeps the previous data and selection on %s', async (reason) => {
    serve(({ path, workspace }) =>
      path.endsWith('/me') && workspace === 'ws-b'
        ? reason === 'denied'
          ? new Response(null, { status: 403 })
          : profile('ws-a')
        : undefined,
    )
    render(<App />)
    await screen.findByText('history-ws-a')
    change(await select(), 'ws-b')
    expect(await screen.findByText(/切换工作空间失败/)).toBeInTheDocument()
    expect(await select()).toHaveValue('ws-a')
    expect(screen.getByText('history-ws-a')).toBeInTheDocument()
  })

  it('closes the old stream, drops cached threads and scopes subsequent requests after confirmation', async () => {
    const calls = serve(({ path }) =>
      path.includes('/chat/completions') ? new Promise<Response>(() => {}) : undefined,
    )
    const view = render(<App />)
    await screen.findByText('history-ws-a')
    fireEvent.click(screen.getByRole('button', { name: '对话工作台' }))
    change(screen.getByLabelText('输入消息'), 'old prompt')
    fireEvent.click(screen.getByRole('button', { name: '发送消息' }))
    const oldStream = calls.find(({ path }) => path.includes('/chat/completions'))
    expect(oldStream?.signal?.aborted).toBe(false)
    const cache = [
      'ai-platform-thread-id',
      'ai-platform.workflow-thread',
      'ai-platform.workflow-last-thread',
    ]
    for (const name of cache) sessionStorage.setItem(name, 'old')
    change(await select(), 'ws-b')
    await screen.findByText('history-ws-b')
    expect(oldStream?.signal?.aborted).toBe(true)
    expect(screen.queryByText('history-ws-a')).not.toBeInTheDocument()
    expect(screen.queryByText('old prompt')).not.toBeInTheDocument()
    for (const name of cache) expect(sessionStorage.getItem(name)).toBeNull()
    change(screen.getByLabelText('输入消息'), 'new prompt')
    fireEvent.click(screen.getByRole('button', { name: '发送消息' }))
    const stream = calls.findLast(({ path }) => path.includes('/chat/completions'))
    expect(stream?.workspace).toBe('ws-b')
    expect(stream?.headers.get('Authorization')).toBe('Bearer sk-session')
    expect(stream?.headers.get('Content-Type')).toBe('application/json')
    view.unmount()
    calls.length = 0
    render(<App />)
    await screen.findByText('history-ws-b')
    expect(
      calls.some(({ workspace, path }) => path.endsWith('/conversations') && workspace !== 'ws-b'),
    ).toBe(false)
  })

  it('refreshes memberships when opening workspace management', async () => {
    const extra = { id: 'ws-new', name: 'New invite', role: 'member' }
    serve(({ path }) =>
      path === '/api/v1/workspaces' ? Response.json([...spaces, extra]) : undefined,
    )
    render(<App />)
    await select()
    fireEvent.click(screen.getByRole('button', { name: '工作空间' }))
    expect(await screen.findByRole('button', { name: /New invite/ })).toBeEnabled()
    expect(screen.getByRole('option', { name: /New invite/ })).toBeInTheDocument()
  })

  it('uses management selection for membership and user key requests', async () => {
    const calls = serve()
    render(<App />)
    await select()
    fireEvent.click(screen.getByRole('button', { name: '工作空间' }))
    fireEvent.click(await screen.findByRole('button', { name: /Team B/ }))
    await screen.findByText('history-ws-b')
    expect(calls.findLast(({ path }) => path.endsWith('/members'))?.workspace).toBe('ws-b')
    expect(calls.findLast(({ path }) => path.endsWith('/auth/keys'))?.workspace).toBe('ws-b')
  })

  it('does not report aborted membership or key requests on StrictMode effect replay', async () => {
    const calls = serve(({ path, workspace }) => {
      if (workspace !== 'ws-a') return
      if (path.endsWith('/members'))
        return Response.json([
          { user_id: 'member', email: 'member@a.test', display_name: 'One', role: 'member' },
        ])
      if (path.endsWith('/auth/keys'))
        return Response.json([
          { key_hash_prefix: '9a2b34c5', name: 'Alpha secret', status: 'active' },
        ])
    })
    render(
      <StrictMode>
        <App />
      </StrictMode>,
    )
    change(await select(), 'ws-b')
    await screen.findByText('history-ws-b')
    fireEvent.click(screen.getByRole('button', { name: '工作空间' }))
    change(await select(), 'ws-a')
    await screen.findByText('member@a.test')
    await screen.findByText('Alpha secret')
    expect(screen.queryAllByText(/网络连接失败/)).toHaveLength(0)
    expect(
      calls.some(
        ({ path, workspace, signal }) =>
          path.endsWith('/auth/keys') && workspace === 'ws-b' && signal?.aborted,
      ),
    ).toBe(true)
  })

  it('never falls back to the default workspace when saved membership has expired', async () => {
    let expired = false
    const calls = serve(({ path, workspace }) =>
      expired && path.endsWith('/me') && workspace === 'ws-b'
        ? new Response(null, { status: 403 })
        : undefined,
    )
    const view = render(<App />)
    change(await select(), 'ws-b')
    await screen.findByText('history-ws-b')
    view.unmount()
    expired = true
    calls.length = 0
    render(<App />)
    const reset = await screen.findByRole('button', { name: '返回默认工作空间' })
    expect(calls.some(({ path }) => path.endsWith('/conversations'))).toBe(false)
    fireEvent.click(reset)
    await screen.findByText('history-ws-a')
  })

  it('locks both selectors while creating a workspace and validates the created id', async () => {
    let finish!: (response: Response) => void
    const pending = new Promise<Response>((resolve) => {
      finish = resolve
    })
    const created = { id: 'ws-c', name: 'Fresh space', role: 'owner' }
    serve(({ path, workspace, method }) => {
      if (path.endsWith('/workspaces') && method === 'POST') return pending
      if (path.endsWith('/me') && workspace === 'ws-c') {
        return Response.json({
          active_workspace_id: 'ws-c',
          can_switch_workspace: true,
          workspaces: [...spaces, created],
        })
      }
    })
    render(<App />)
    await select()
    fireEvent.click(screen.getByRole('button', { name: '工作空间' }))
    change(screen.getByPlaceholderText('新工作空间名称'), created.name)
    fireEvent.click(screen.getByRole('button', { name: '创建工作空间' }))
    expect(await select()).toBeDisabled()
    expect(screen.getByRole('button', { name: /Team B/ })).toBeDisabled()
    await act(async () => finish(Response.json(created)))
    expect(await select()).toHaveValue('ws-c')
  })

  it.each(['fixed', 'manual', 'default'])(
    'does not revoke a %s key or fall back to runtime credentials after logout',
    async (source) => {
      window.__AI_PLATFORM_RUNTIME_CONFIG__ = { apiKey: 'sk-environment' }
      const calls = serve(({ path }) =>
        path.endsWith('/me') ? profile('ws-a', source !== 'fixed') : undefined,
      )
      if (source === 'default') sessionStorage.removeItem(USER_KEY_STORAGE)
      const view = render(<App />)
      await select()
      sessionStorage.setItem('ai-platform-thread-id', 'thread')
      calls.length = 0
      fireEvent.click(screen.getByRole('button', { name: '退出登录' }))
      expect(await screen.findByText('需要 API Key')).toBeInTheDocument()
      expect(sessionStorage.getItem('ai-platform-thread-id')).toBeNull()
      expect(sessionStorage.getItem(USER_KEY_STORAGE)).toBeNull()
      view.unmount()
      render(<App />)
      expect(screen.getByText('需要 API Key')).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: '保存并使用' }))
      fireEvent.click(screen.getByRole('button', { name: '清除' }))
      expect(screen.getByText('需要 API Key')).toBeInTheDocument()
      expect(calls.some(({ path }) => path.endsWith('/logout'))).toBe(false)
      expect(calls.some(({ headers }) => headers.has('Authorization'))).toBe(false)
      change(screen.getByLabelText('用户 API Key'), 'sk-manual')
      fireEvent.click(screen.getByRole('button', { name: '保存并使用' }))
      await select()
      expect(calls.findLast(({ path }) => path.endsWith('/me'))?.headers.get('Authorization')).toBe(
        'Bearer sk-manual',
      )
    },
  )

  it.each([200, 503, 403])(
    'revokes only a UI login key and reports logout failure (%i)',
    async (status) => {
      const calls = serve(({ path, headers }) => {
        if (
          status === 403 &&
          path.endsWith('/me') &&
          headers.get('Authorization') === 'Bearer sk-login'
        )
          return new Response(null, { status: 403 })
        if (path.endsWith('/login')) return Response.json({ api_key: 'sk-login' })
        if (path.endsWith('/logout')) return Response.json({ revoked: status === 200 }, { status })
      })
      render(<App />)
      change(await select(), 'ws-b')
      await screen.findByText('history-ws-b')
      fireEvent.click(screen.getByRole('button', { name: '登录 / 注册' }))
      change(screen.getByLabelText('邮箱'), 'user@test.com')
      change(screen.getByLabelText('密码'), 'password')
      fireEvent.click(screen.getByRole('button', { name: '登录' }))
      if (status === 403) await screen.findByText('加载工作区失败')
      else await select()
      expect(calls.find(({ path }) => path.endsWith('/login'))?.workspace).toBeNull()
      fireEvent.click(screen.getByRole('button', { name: '退出登录' }))
      await screen.findByText('需要 API Key')
      const logout = calls.filter(({ path }) => path.endsWith('/logout'))
      expect(logout).toHaveLength(status === 403 ? 0 : 1)
      if (status !== 403) expect(logout[0].headers.get('Authorization')).toBe('Bearer sk-login')
      expect(sessionStorage.getItem(USER_KEY_STORAGE)).toBeNull()
      if (status !== 200)
        expect(await screen.findByRole('alert')).toHaveTextContent(/服务端.*撤销失败/)
      else expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    },
  )

  it('ignores a late switch response after replacing the user key', async () => {
    let finish!: (response: Response) => void
    const response = new Promise<Response>((resolve) => {
      finish = resolve
    })
    const calls = serve(({ path, workspace }) =>
      path.endsWith('/me') && workspace === 'ws-b' ? response : undefined,
    )
    render(<App />)
    change(await select(), 'ws-b')
    await waitFor(() => expect(calls.some(({ workspace }) => workspace === 'ws-b')).toBe(true))
    change(screen.getByLabelText('用户 API Key'), 'sk-next')
    fireEvent.click(screen.getByRole('button', { name: '保存并使用' }))
    await act(async () => finish(profile('ws-b')))
    expect(await select()).toHaveValue('ws-a')
    expect(
      calls.findLast(({ path }) => path.endsWith('/conversations'))?.headers.get('Authorization'),
    ).toBe('Bearer sk-next')
  })
})
