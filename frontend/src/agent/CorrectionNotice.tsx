import type { JSX } from 'react'
import { correctionReasons, type AgentCorrection } from './correction.ts'

export function CorrectionNotice({
  correction,
}: {
  correction?: AgentCorrection
}): JSX.Element | null {
  if (!correction) return null
  return (
    <p className="correctionNotice">
      <strong>
        自动纠错 {correction.attempt}/{correction.limit}
      </strong>
      <span>
        上一步<span>{correctionReasons[correction.reason]}</span>
      </span>
    </p>
  )
}
