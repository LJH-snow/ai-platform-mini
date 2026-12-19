import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { AuthApiError, createAuthClient } from './client.ts'
import type { MeResponse, WorkspaceSummary } from './types.ts'

export const WORKSPACE_STORAGE = 'ai-platform-workspace-id'

export interface WorkspaceSelection {
  workspaces: WorkspaceSummary[]
  currentWorkspaceId: string | null
  canSwitch: boolean
  loading: boolean
  switching: boolean
  creating: boolean
  setCreating: (creating: boolean) => void
  error: string | null
  onWorkspaceChange: (id: string) => Promise<void>
  onWorkspacesUpdated: (spaces: WorkspaceSummary[]) => void
}

function useRequestLifetime(): RefObject<AbortController | null> {
  const lifetime = useRef<AbortController | null>(null)
  useLayoutEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => controller.abort()
  }, [])
  return lifetime
}

function matchesSelection(profile: MeResponse, expectedId: string | null): boolean {
  const active = profile.active_workspace_id
  return Boolean(
    active &&
      (!expectedId || active === expectedId) &&
      profile.workspaces.some((space) => space.id === active),
  )
}

// All clients in a mounted workspace share one lifetime, including SSE
// and multipart uploads. A request's own cancellation must still work.
export function useWorkspaceFetch(workspaceId: string | null, scope: AbortSignal): typeof fetch {
  return useMemo<typeof fetch>(
    () => async (input, init) => {
      const headers = new Headers(init?.headers)
      if (workspaceId && headers.has('Authorization')) {
        headers.set('X-Workspace-Id', workspaceId)
      }
      const signal = init?.signal ? AbortSignal.any([scope, init.signal]) : scope
      signal.throwIfAborted()
      const response = await fetch(input, { ...init, headers, signal })
      signal.throwIfAborted()
      return response
    },
    [workspaceId, scope],
  )
}

export function useWorkspaceSelection(
  apiBaseUrl: string | undefined,
  apiKey: string | undefined,
  savedId: string | null,
  confirmed: MeResponse | null,
  onConfirmed: (profile: MeResponse) => void,
): WorkspaceSelection {
  const client = useMemo(() => createAuthClient({ apiBaseUrl }), [apiBaseUrl])
  const [profile, setProfile] = useState(confirmed)
  const [loading, setLoading] = useState(Boolean(apiKey && !confirmed))
  const [switching, setSwitching] = useState(false)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const lifetime = useRequestLifetime()

  useEffect(() => {
    if (!apiKey || confirmed) return
    const controller = new AbortController()
    void client
      .me(apiKey, savedId, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return
        if (!matchesSelection(result, savedId)) {
          setError('加载工作区失败')
          return
        }
        setProfile(result)
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted) return
        if (savedId || !(caught instanceof AuthApiError && caught.status === 401)) {
          setError('加载工作区失败')
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [apiKey, client, confirmed, savedId])

  const currentWorkspaceId = profile?.active_workspace_id ?? null
  const canSwitch = profile?.can_switch_workspace === true
  const workspaces = profile?.workspaces ?? []

  const onWorkspaceChange = async (id: string): Promise<void> => {
    const controller = lifetime.current
    if (
      !controller ||
      controller.signal.aborted ||
      !apiKey ||
      !canSwitch ||
      id === currentWorkspaceId ||
      switching
    )
      return
    setSwitching(true)
    setError(null)
    try {
      const result = await client.me(apiKey, id, controller.signal)
      if (controller.signal.aborted) return
      if (!matchesSelection(result, id)) {
        throw new Error('Workspace mismatch')
      }
      onConfirmed(result)
    } catch {
      if (!controller.signal.aborted) setError('切换工作空间失败，已保留原工作空间。')
    } finally {
      if (!controller.signal.aborted) setSwitching(false)
    }
  }

  const onWorkspacesUpdated = useCallback((spaces: WorkspaceSummary[]): void => {
    setProfile((previous) => (previous ? { ...previous, workspaces: spaces } : previous))
  }, [])

  return {
    workspaces: canSwitch
      ? workspaces
      : workspaces.filter((space) => space.id === currentWorkspaceId),
    currentWorkspaceId,
    canSwitch,
    loading,
    switching,
    creating,
    setCreating,
    error,
    onWorkspaceChange,
    onWorkspacesUpdated,
  }
}
