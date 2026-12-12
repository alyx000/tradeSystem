import type { ReactNode } from 'react'
import { translate } from './format'

export function Tag({ state }: { state: string | null }) {
  return (
    <span
      className={'bt-tag ' + (state === 'complete' ? 'ok' : state === 'partial' ? 'partial' : 'other')}
    >
      {translate(state)}
    </span>
  )
}

export function Metric({
  label,
  value,
  note,
  color = '',
}: {
  label: string
  value: string
  note?: ReactNode
  color?: string
}) {
  return (
    <div className="bt-stat">
      <div className="bt-faint">{label}</div>
      <strong className={color}>{value}</strong>
      {note != null && <div className="bt-muted">{note}</div>}
    </div>
  )
}

export function Section({
  title,
  aside,
  lead,
  children,
  className = '',
}: {
  title: string
  aside?: ReactNode
  lead?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section className={'bt-panel ' + className}>
      <div className="bt-between">
        <h3>{title}</h3>
        {aside}
      </div>
      {lead && <p className="bt-muted mt-1">{lead}</p>}
      <div className="bt-section">{children}</div>
    </section>
  )
}
export function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="bt-scroll" role="region" aria-label={head[0] + '表'} tabIndex={0}>
      <table>
        <thead>
          <tr>
            {head.map((h, i) => (
              <th key={i}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}
export function Notice({
  children,
  type = 'neutral',
}: {
  children: ReactNode
  type?: 'warning' | 'neutral' | 'error'
}) {
  return (
    <div role={type === 'error' ? 'alert' : 'status'} className={'bt-notice ' + type}>
      {children}
    </div>
  )
}
