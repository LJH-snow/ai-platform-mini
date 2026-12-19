import { type FormEvent, type JSX, useEffect, useState } from 'react'
import { type AuthClient } from './client.ts'
import type { WorkspaceSelection } from './workspace.ts'
import { MemberManagement } from './MemberManagement.tsx'
import { UserApiKeyManagement } from './UserApiKeyManagement.tsx'

interface WorkspaceManagementProps {
  client: AuthClient
  apiKey: string
  selection: WorkspaceSelection
}

export function WorkspaceManagement({
  client,
  apiKey,
  selection,
}: WorkspaceManagementProps): JSX.Element {
  const {
    workspaces,
    currentWorkspaceId,
    canSwitch,
    switching,
    creating,
    setCreating,
    loading,
    onWorkspaceChange,
    onWorkspacesUpdated,
  } = selection

  // Create workspace form state
  const [newWorkspaceName, setNewWorkspaceName] = useState('')
  const [renameName, setRenameName] = useState('')
  const [renaming, setRenaming] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  useEffect(() => {
    if (!canSwitch) return
    let cancelled = false
    void client
      .listWorkspaces(apiKey)
      .then((spaces) => {
        if (!cancelled && spaces.some((space) => space.id === currentWorkspaceId))
          onWorkspacesUpdated(spaces)
      })
      .catch(() => {
        if (!cancelled) setMessage('刷新工作空间列表失败')
      })
    return () => {
      cancelled = true
    }
  }, [client, apiKey, canSwitch, currentWorkspaceId, onWorkspacesUpdated])

  const selectedWorkspace = workspaces.find((ws) => ws.id === currentWorkspaceId) ?? null
  const canRename =
    selectedWorkspace !== null &&
    (selectedWorkspace.role === 'owner' || selectedWorkspace.role === 'admin')

  const handleCreate = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!canSwitch || switching || creating || !newWorkspaceName.trim()) return
    setCreating(true)
    setMessage(null)
    try {
      const ws = await client.createWorkspace(apiKey, newWorkspaceName.trim())
      setMessage(`已创建工作空间 "${ws.name}"`)
      setNewWorkspaceName('')
      onWorkspacesUpdated([...workspaces, ws])
      await onWorkspaceChange(ws.id)
    } catch (err: unknown) {
      setMessage(err instanceof Error ? err.message : '创建工作空间失败')
    } finally {
      setCreating(false)
    }
  }

  const handleRename = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!currentWorkspaceId || !renameName.trim() || !selectedWorkspace) return
    setRenaming(true)
    setMessage(null)
    try {
      const updated = await client.renameWorkspace(apiKey, currentWorkspaceId, renameName.trim())
      setMessage('工作空间名称已更新')
      setRenameName('')
      onWorkspacesUpdated(workspaces.map((space) => (space.id === updated.id ? updated : space)))
    } catch (err: unknown) {
      setMessage(err instanceof Error ? err.message : '重命名工作空间失败')
    } finally {
      setRenaming(false)
    }
  }

  return (
    <div className="workspaceManagement">
      <section className="workspaceManagementSection">
        <h3>我的工作空间</h3>
        {message ? (
          <p className={message.includes('失败') ? 'authError' : 'authSuccess'} role="status">
            {message}
          </p>
        ) : null}
        {loading ? (
          <p>加载工作空间列表…</p>
        ) : (
          <ul className="workspaceList">
            {workspaces.map((ws) => (
              <li
                key={ws.id}
                className={
                  ws.id === currentWorkspaceId
                    ? 'workspaceItem workspaceItemActive'
                    : 'workspaceItem'
                }
              >
                <button
                  type="button"
                  className="workspaceSelectButton"
                  aria-current={ws.id === currentWorkspaceId ? 'true' : undefined}
                  disabled={!canSwitch || switching || creating || ws.id === currentWorkspaceId}
                  onClick={() => void onWorkspaceChange(ws.id)}
                >
                  <span>{ws.name}</span>
                  <span className="workspaceRole">{ws.role}</span>
                </button>
              </li>
            ))}
          </ul>
        )}

        {canSwitch && (
          <form className="createWorkspaceForm" onSubmit={handleCreate}>
            <input
              type="text"
              placeholder="新工作空间名称"
              value={newWorkspaceName}
              onChange={(e) => setNewWorkspaceName(e.target.value)}
              required
              disabled={creating || switching}
            />
            <button type="submit" disabled={creating || switching || !newWorkspaceName.trim()}>
              {creating ? '创建中…' : '创建工作空间'}
            </button>
          </form>
        )}
      </section>

      {canRename ? (
        <section className="workspaceManagementSection">
          <h3>重命名当前工作空间</h3>
          <form className="renameWorkspaceForm" onSubmit={handleRename}>
            <label htmlFor="workspace-rename">新名称</label>
            <input
              id="workspace-rename"
              type="text"
              placeholder={selectedWorkspace.name}
              value={renameName}
              onChange={(e) => setRenameName(e.target.value)}
              required
              disabled={renaming}
            />
            <button type="submit" disabled={renaming || !renameName.trim()}>
              {renaming ? '保存中…' : '保存名称'}
            </button>
          </form>
        </section>
      ) : null}

      {currentWorkspaceId ? (
        <MemberManagement
          client={client}
          apiKey={apiKey}
          workspaceId={currentWorkspaceId}
          currentUserRole={selectedWorkspace?.role ?? 'member'}
        />
      ) : null}

      <UserApiKeyManagement client={client} apiKey={apiKey} />
    </div>
  )
}
