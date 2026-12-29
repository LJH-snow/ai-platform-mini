import { useEffect, useRef, useState, type JSX } from 'react'
import { taskError, type TaskClient, type TaskRequest } from './client.ts'
import './tasks.css'

export type TaskTarget = { client: TaskClient; onOpen: (id: string) => void }

type Props = TaskTarget & {
  label: string
  request: TaskRequest | null
  disabled?: boolean
  onBusy?: (busy: boolean) => void
  onAccepted?: () => void
}

export function TaskSubmit({
  client,
  label,
  request,
  disabled,
  onOpen,
  onBusy,
  onAccepted,
}: Props): JSX.Element {
  const active = useRef<AbortController | null>(null)
  const retry = useRef<{ input: string; key: string } | null>(null)
  const [sending, setSending] = useState(false)
  const [receipt, setReceipt] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(
    () => () => {
      if (active.current) {
        active.current.abort()
        active.current = null
        onBusy?.(false)
      }
    },
    [client, onBusy],
  )

  const submit = async (): Promise<void> => {
    if (disabled || active.current || !request) return
    const controller = new AbortController()
    active.current = controller
    const input = JSON.stringify(request)
    // A lost response must not start another paid run on an identical retry.
    if (retry.current?.input !== input) retry.current = { input, key: crypto.randomUUID() }
    setReceipt(null)
    setSending(true)
    setError(null)
    onBusy?.(true)
    try {
      const item = await client.submit(request, retry.current.key, controller.signal)
      if (controller.signal.aborted) return
      retry.current = null
      setReceipt(item.id)
      onAccepted?.()
    } catch (error) {
      if (!controller.signal.aborted) setError(taskError(error))
    } finally {
      if (active.current === controller) {
        active.current = null
        setSending(false)
        onBusy?.(false)
      }
    }
  }

  return (
    <div className="taskSubmit">
      <button
        type="button"
        className="taskSecondary"
        disabled={sending || disabled || !request}
        onClick={() => void submit()}
      >
        {sending ? '正在提交…' : label}
      </button>
      {receipt && (
        <span className="taskReceipt" role="status">
          已提交{' '}
          <button type="button" onClick={() => onOpen(receipt)}>
            查看任务
          </button>
        </span>
      )}
      {error && (
        <span role="alert" className="taskFailure">
          {error}
        </span>
      )}
    </div>
  )
}
