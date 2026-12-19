import '@testing-library/jest-dom/vitest'

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { AuthClient } from './client.ts'
import { WorkspaceManagement } from './WorkspaceManagement.tsx'
import type { WorkspaceSummary } from './types.ts'
import type { WorkspaceSelection } from './workspace.ts'

type WorkspaceClient = Pick<
  AuthClient,
  'listWorkspaces' | 'renameWorkspace' | 'listMembers' | 'listKeys'
>

const sampleWorkspace: WorkspaceSummary = {
  id: 'ws-1',
  name: 'Team Alpha',
  role: 'owner',
  member_count: 1,
}

const selection: WorkspaceSelection = {
  workspaces: [sampleWorkspace],
  currentWorkspaceId: 'ws-1',
  canSwitch: true,
  switching: false,
  creating: false,
  setCreating: vi.fn(),
  loading: false,
  error: null,
  onWorkspaceChange: vi.fn(),
  onWorkspacesUpdated: vi.fn(),
}

const createClient = (overrides: Partial<WorkspaceClient> = {}): AuthClient =>
  ({
    listWorkspaces: vi.fn(async () => [sampleWorkspace]),
    renameWorkspace: vi.fn(),
    listMembers: vi.fn(async () => []),
    listKeys: vi.fn(async () => []),
    ...overrides,
  }) as AuthClient

afterEach(() => {
  cleanup()
})

describe('WorkspaceManagement rename', () => {
  it('renames the current workspace when the owner saves a new name', async () => {
    const renameWorkspace = vi.fn(async () => ({
      ...sampleWorkspace,
      name: 'Team Renamed',
    }))
    const onWorkspacesUpdated = vi.fn()
    render(
      <WorkspaceManagement
        client={createClient({ renameWorkspace })}
        apiKey="sk-user"
        selection={{ ...selection, onWorkspacesUpdated }}
      />,
    )

    fireEvent.change(await screen.findByLabelText('新名称'), {
      target: { value: 'Team Renamed' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存名称' }))

    expect(await screen.findByText('工作空间名称已更新')).toBeInTheDocument()
    expect(renameWorkspace).toHaveBeenCalledWith('sk-user', 'ws-1', 'Team Renamed')
    expect(onWorkspacesUpdated).toHaveBeenCalledWith([{ ...sampleWorkspace, name: 'Team Renamed' }])
  })

  it('does not show the rename form for members', async () => {
    render(
      <WorkspaceManagement
        client={createClient()}
        apiKey="sk-user"
        selection={{ ...selection, workspaces: [{ ...sampleWorkspace, role: 'member' }] }}
      />,
    )

    await screen.findByText('Team Alpha')
    expect(screen.queryByLabelText('新名称')).not.toBeInTheDocument()
  })
})
