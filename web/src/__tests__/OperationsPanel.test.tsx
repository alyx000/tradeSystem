import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { OperationsBody } from '../components/OperationsPanel'
import type { OperationsHealth } from '../lib/types'

const base: OperationsHealth = {
  date: '2026-12-11', checked_at: '2026-12-12T11:22:00+08:00',
  gate: '仅当日可补采', jobs: [], steps: [], coverage: null, repairs: [],
}

describe('运行健康', () => {
  it('does not turn missing receipts into successful zeroes', () => {
    render(<OperationsBody view={base} />)
    expect(screen.getByText('未计算')).toBeInTheDocument()
    expect(screen.getByText('未读到当日回执')).toBeInTheDocument()
    expect(screen.queryByText('0 项非零退出')).not.toBeInTheDocument()
    expect(screen.getByText('仅当日可补采')).toBeInTheDocument()
  })

  it('separates live checks, step exits, incomplete payloads and recorded attempts', () => {
    render(<OperationsBody view={{ ...base,
      jobs: [
        { name: 'today-post', state: '空闲', check: '一致', exit_code: 2 },
        { name: 'today-pre', state: '空闲', check: '一致', exit_code: 0 },
        { name: 'other', state: '运行中', check: '未核验', exit_code: null },
      ],
      steps: [{ name: 'market', exit_code: 0 }, { name: 'broad_etf', exit_code: 2 }],
      coverage: { status: '部分完成', verified: 20, expected: 21,
        issues: [{ stage: 'post_extended', interface: 'margin_detail', reason: '待披露', hold: '保留原状', last_success: '2026-12-10T20:15:31', success_date: '2026-12-09' }] },
      repairs: [{ name: 'adj_factor', status: 'failed', row_count: 0, started_at: '2026-12-11T20:45:00' }],
    }} />)
    expect(screen.getByText('2 / 3')).toBeInTheDocument()
    expect(screen.getByText('20 / 21')).toBeInTheDocument()
    expect(screen.getByText('待披露')).toBeInTheDocument()
    expect(screen.getByText('成功回执事实日 2026-12-09')).toBeInTheDocument()
    expect(screen.getByText('最近成功运行 2026-12-10 20:15:31')).toBeInTheDocument()
    expect(screen.getByText('1 项非零退出')).toBeInTheDocument()
    expect(screen.getByText(/adj_factor/)).not.toHaveTextContent('0 行')
    expect(screen.getByText('退出码未核验')).toBeInTheDocument()
    expect(screen.queryByText('today-pre')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('查看所有任务'))
    expect(screen.getByText('today-pre')).toBeInTheDocument()
  })
})
