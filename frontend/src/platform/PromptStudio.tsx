import { useEffect, useState, type JSX } from 'react'

import {
  ConfigApiError,
  type ConfigClient,
  type PromptSummary,
  type PromptVersion,
} from './config-client.ts'
import { PromptComparison } from './PromptComparison.tsx'
import type { TaskTarget } from '../tasks/TaskSubmit.tsx'
import './prompt-studio.css'

type PromptStudioProps = {
  client: ConfigClient
  taskTarget?: TaskTarget
  onUsePrompt: (prompt: string) => void
}

function versionLabel(prompt: PromptSummary): string {
  if (prompt.active_version === null) return '未激活'
  return prompt.versions.some((item) => item.is_active)
    ? `当前 v${prompt.active_version}`
    : `当前用全局 v${prompt.active_version}`
}

export function PromptStudio({ client, onUsePrompt, taskTarget }: PromptStudioProps): JSX.Element {
  const [prompts, setPrompts] = useState<PromptSummary[]>([])
  const [selectedName, setSelectedName] = useState<string | null>(null)
  const [versions, setVersions] = useState<PromptVersion[]>([])
  const [draft, setDraft] = useState('')
  const [loading, setLoading] = useState(true)
  const [loadingVersions, setLoadingVersions] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [compare, setCompare] = useState(false)
  const [running, setRunning] = useState(false)
  const selected = prompts.find((item) => item.name === selectedName)
  const busy = saving || running

  useEffect(() => {
    let current = true
    void client
      .listPrompts()
      .then((items) => {
        if (!current) return
        setPrompts(items)
        setSelectedName(items[0]?.name ?? null)
      })
      .catch((caught: unknown) => {
        if (current)
          setError(caught instanceof ConfigApiError ? caught.message : 'Prompt 列表加载失败。')
      })
      .finally(() => {
        if (current) setLoading(false)
      })
    return () => {
      current = false
    }
  }, [client])

  useEffect(() => {
    if (!selectedName) return
    let current = true
    setLoadingVersions(true)
    setVersions([])
    setDraft('')
    setError(null)
    void client
      .getPromptVersions(selectedName)
      .then((items) => {
        if (!current) return
        setVersions(items)
        setDraft(items.find((item) => item.is_active)?.content ?? items[0]?.content ?? '')
      })
      .catch((caught: unknown) => {
        if (current)
          setError(caught instanceof ConfigApiError ? caught.message : '版本列表加载失败。')
      })
      .finally(() => {
        if (current) setLoadingVersions(false)
      })
    return () => {
      current = false
    }
  }, [client, selectedName])

  const saveOrActivate = async (version?: number): Promise<void> => {
    if (!selectedName || busy || (version === undefined && !draft.trim())) return
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      if (version === undefined) {
        await client.createPromptVersion(selectedName, draft)
        setNotice('新版本已保存。')
      } else {
        await client.activatePrompt(selectedName, version)
        setNotice(`版本 v${version} 已设为当前版本。`)
      }
      const [items, templates] = await Promise.all([
        client.getPromptVersions(selectedName),
        client.listPrompts(),
      ])
      setVersions(items)
      setDraft(items.find((item) => item.is_active)?.content ?? items[0]?.content ?? '')
      setPrompts(templates)
    } catch (caught) {
      setError(caught instanceof ConfigApiError ? caught.message : '保存或刷新版本失败。')
    } finally {
      setSaving(false)
    }
  }

  const activeContent = versions.find((item) => item.is_active)?.content ?? ''
  return (
    <section className="platformPage promptStudio">
      <header className="pcRow pcTitle">
        <h2>Prompt Studio</h2>
        <div className="pcMode" role="group" aria-label="模板操作">
          <button
            type="button"
            disabled={busy}
            aria-pressed={!compare}
            onClick={() => setCompare(false)}
          >
            编辑与版本
          </button>
          <button
            type="button"
            disabled={busy || !selected}
            aria-pressed={compare}
            onClick={() => setCompare(true)}
          >
            版本对比评测
          </button>
        </div>
      </header>
      {loading && <p>加载中…</p>}
      {error && !compare && (
        <p className="inlineError" role="alert">
          {error}
        </p>
      )}
      {notice && !compare && (
        <p className="inlineNotice" role="status">
          {notice}
        </p>
      )}
      {!loading && prompts.length === 0 && error === null && (
        <p>暂无 Prompt 模板。请先在后端 seed 内置模板（应用启动时自动完成）。</p>
      )}
      {prompts.length > 0 && (
        <div className="promptStudioLayout">
          <aside className="promptLibrary" aria-label="Prompt 模板列表">
            <div className="promptLibraryHeader">
              <h3>模板</h3>
              <strong>{prompts.length}</strong>
            </div>
            <div className="promptTemplateList">
              {prompts.map((prompt) => (
                <button
                  key={prompt.name}
                  type="button"
                  disabled={busy}
                  className={
                    prompt.name === selectedName
                      ? 'promptTemplate promptTemplateActive'
                      : 'promptTemplate'
                  }
                  aria-current={prompt.name === selectedName ? 'true' : undefined}
                  onClick={() => {
                    setSelectedName(prompt.name)
                    setNotice(null)
                  }}
                >
                  <strong>{prompt.name}</strong>
                  <span>{versionLabel(prompt)}</span>
                </button>
              ))}
            </div>
          </aside>
          {selected &&
            (compare ? (
              <PromptComparison
                key={selected.name}
                client={client}
                prompt={selected}
                running={running}
                onRunning={setRunning}
                taskTarget={taskTarget}
              />
            ) : (
              <div className="promptEditorCard">
                <h3>{selected.name}</h3>
                <p className="pcHint">
                  保存会创建一个新版本。点击「设为当前版本」切换或回滚，激活前可先对比评测。
                </p>
                <textarea
                  aria-label="Prompt 内容"
                  rows={8}
                  disabled={saving || loadingVersions}
                  value={draft}
                  placeholder="输入新版本的提示词"
                  onChange={(e) => setDraft(e.target.value)}
                />
                <div className="promptEditorActions">
                  <button
                    type="button"
                    disabled={saving || loadingVersions || !draft.trim()}
                    onClick={() => void saveOrActivate()}
                  >
                    保存为新版本
                  </button>
                  <button
                    type="button"
                    disabled={saving || !activeContent}
                    className="secondaryButton"
                    onClick={() => onUsePrompt(activeContent)}
                  >
                    使用当前版本
                  </button>
                </div>
                <h4>版本历史</h4>
                {selected.active_version !== null &&
                  !selected.versions.some((item) => item.is_active) && (
                    <p className="pcHint">
                      当前用全局 v{selected.active_version}
                      ，这里只显示本空间版本。相同序号的本地版本仍需手动激活。
                    </p>
                  )}
                {loadingVersions && <p>加载版本中…</p>}
                <ul className="pcVersions">
                  {versions.map((item) => (
                    <li className="pcRow" key={item.version}>
                      <span>
                        v{item.version}
                        {item.is_active ? '（当前）' : ''}
                      </span>
                      <button
                        type="button"
                        className="pcText"
                        disabled={item.is_active || saving}
                        onClick={() => void saveOrActivate(item.version)}
                      >
                        设为当前版本
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
        </div>
      )}
    </section>
  )
}
