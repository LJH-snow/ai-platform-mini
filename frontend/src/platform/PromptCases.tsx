import { useState, type ChangeEvent, type JSX } from 'react'
import { parsePromptCases, type PromptCase } from './prompt-comparison.ts'

type Props = {
  cases: PromptCase[]
  onChange: (cases: PromptCase[]) => void
  onImporting: (importing: boolean) => void
  exportCases: PromptCase[] | null
}

function download(cases: PromptCase[]): void {
  const blob = new Blob([JSON.stringify(cases, null, 2)], {
    type: 'application/json',
  })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = 'prompt-cases.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function PromptCases({ cases, onChange, onImporting, exportCases }: Props): JSX.Element {
  const [error, setError] = useState<string | null>(null)

  const importFile = (event: ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    if (file.size > 512 * 1024) {
      setError('JSON 文件不能超过 512 KB。')
      return
    }
    setError(null)
    onImporting(true)
    const reader = new FileReader()
    reader.onload = () => {
      try {
        onChange(parsePromptCases(JSON.parse(String(reader.result))))
      } catch (caught) {
        setError(
          caught instanceof SyntaxError || !(caught instanceof Error)
            ? '无法解析 JSON，请检查格式。'
            : caught.message,
        )
      }
    }
    reader.onerror = () => setError('读取文件失败，请重新选择。')
    reader.onloadend = () => onImporting(false)
    reader.readAsText(file)
  }

  const update = (index: number, patch: Partial<PromptCase>): void => {
    setError(null)
    onChange(cases.map((item, i) => (i === index ? { ...item, ...patch } : item)))
  }

  return (
    <div className="pcCases">
      <div className="pcRow">
        <strong>{cases.length} / 10 条用例</strong>
        <div className="pcActions">
          <label className="pcFile">
            导入 JSON
            <input
              type="file"
              aria-label="导入 JSON"
              accept=".json,application/json"
              onChange={importFile}
            />
          </label>
          <button
            type="button"
            className="pcSecondary"
            disabled={!exportCases}
            onClick={() => exportCases && download(exportCases)}
          >
            导出 JSON
          </button>
        </div>
      </div>
      <details className="pcFormat">
        <summary>JSON 格式与输入限制</summary>
        <p>
          导入会替换当前用例。文件不超过 512 KB，包含 1–10 条用例。问题最多 2000
          字，回答检查区分大小写，最多 256 字。
        </p>
        <pre>
          {JSON.stringify(
            [
              {
                message: '计算 2 + 2',
                expected_tool_calls: ['calculator'],
                expected_answer_contains: '4',
              },
            ],
            null,
            2,
          )}
        </pre>
        <p>
          省略 expected_tool_calls 会跳过工具检查，空数组要求不调用工具。可指定至多 16
          个不同的工具名。省略 expected_answer_contains 会跳过回答检查。
        </p>
      </details>
      {error && (
        <p role="alert" className="inlineError">
          {error}
        </p>
      )}
      {cases.map((item, i) => {
        const title = `用例 ${i + 1}`
        const tools = item.expected_tool_calls
        const mode = tools == null ? 'skip' : tools.length === 0 ? 'none' : 'include'
        return (
          <div className="pcCase" key={i}>
            <div className="pcRow">
              <strong>{title}</strong>
              <button
                type="button"
                className="pcText"
                aria-label={`删除${title}`}
                disabled={cases.length === 1}
                onClick={() => onChange(cases.filter((_, n) => i !== n))}
              >
                删除
              </button>
            </div>
            <label>
              问题
              <textarea
                aria-label={`${title} 问题`}
                rows={2}
                value={item.message}
                placeholder="输入要交给 Agent 的任务"
                onChange={(event) => update(i, { message: event.target.value })}
              />
            </label>
            <div className="pcChecks">
              <label>
                工具检查
                <select
                  aria-label={`${title} 工具检查`}
                  value={mode}
                  onChange={(event) =>
                    update(i, {
                      expected_tool_calls:
                        event.target.value === 'skip'
                          ? undefined
                          : event.target.value === 'none'
                            ? []
                            : [''],
                    })
                  }
                >
                  <option value="skip">跳过检查</option>
                  <option value="none">禁止调用工具</option>
                  <option value="include">必须成功调用</option>
                </select>
              </label>
              {mode === 'include' && (
                <label>
                  期望工具
                  <input
                    aria-label={`${title} 期望工具`}
                    value={tools?.join(',')}
                    placeholder="用逗号分隔工具名"
                    onChange={(event) =>
                      update(i, { expected_tool_calls: event.target.value.split(/[,，]/) })
                    }
                  />
                </label>
              )}
              <label>
                回答应包含
                <input
                  aria-label={`${title} 回答应包含`}
                  value={item.expected_answer_contains ?? ''}
                  placeholder="选填，区分大小写"
                  onChange={(event) =>
                    update(i, { expected_answer_contains: event.target.value || undefined })
                  }
                />
              </label>
            </div>
          </div>
        )
      })}
      <button
        type="button"
        className="pcSecondary"
        disabled={cases.length >= 10}
        onClick={() => onChange([...cases, { message: '' }])}
      >
        添加用例
      </button>
      <p className="pcHint">
        提交后会把问题发送给模型。历史按用例序号展示，不保存问题和回答正文。请勿输入秘密信息，离开前可导出用例。
      </p>
    </div>
  )
}
