import type { JSX } from 'react'
import type { WorkspaceSelection } from './workspace.ts'

export function WorkspaceSwitcher({
  workspaces,
  currentWorkspaceId,
  canSwitch,
  loading,
  switching,
  creating,
  error,
  onWorkspaceChange,
}: WorkspaceSelection): JSX.Element | null {
  if (!workspaces.length && !loading && !error) return null

  return (
    <div className="workspaceSwitcher">
      <span className="navSectionLabel">WORKSPACE</span>
      {loading && <span className="workspaceSwitcherHint">加载中…</span>}
      {currentWorkspaceId && (
        <select
          className="workspaceSelect"
          value={currentWorkspaceId}
          disabled={!canSwitch || switching || creating}
          onChange={(e) => void onWorkspaceChange(e.target.value)}
          aria-label="切换工作区"
        >
          {workspaces.map((ws) => (
            <option key={ws.id} value={ws.id}>
              {ws.name} ({ws.role})
            </option>
          ))}
        </select>
      )}
      {currentWorkspaceId && !canSwitch && (
        <span className="workspaceSwitcherHint">此 Key 仅限当前工作空间，请重新登录后切换。</span>
      )}
      {switching && (
        <span role="status" className="workspaceSwitcherHint">
          正在切换工作空间…
        </span>
      )}
      {error && (
        <span className="workspaceSwitcherHint" role="alert">
          {error}
        </span>
      )}
    </div>
  )
}
