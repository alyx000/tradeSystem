import { fireEvent, render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeAll } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter } from 'react-router-dom'
import SearchCenter from '../pages/SearchCenter'

beforeAll(() => {
  globalThis.fetch = vi.fn().mockResolvedValue({
    ok: true,
    headers: new Headers({ 'content-type': 'application/json' }),
    json: () => Promise.resolve({ teacher_notes: [], industry_info: [], macro_info: [] }),
    text: () => Promise.resolve(''),
  })
})

function renderWithProviders(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <BrowserRouter>{ui}</BrowserRouter>
    </QueryClientProvider>
  )
}

describe('SearchCenter', () => {
  it('renders search input and button', () => {
    renderWithProviders(<SearchCenter />)
    expect(screen.getByPlaceholderText(/输入关键词/)).toBeInTheDocument()
    expect(screen.getByText('搜索')).toBeInTheDocument()
  })

  it('shows hint when no query', () => {
    renderWithProviders(<SearchCenter />)
    expect(screen.getByText(/输入关键词开始搜索/)).toBeInTheDocument()
  })

  it('按日期查询并显示结果，搜索本身不触发导出', async () => {
    vi.mocked(fetch).mockClear().mockResolvedValueOnce(Response.json({
      teacher_notes: [{ title: '机器人行业跟踪', date: '2026-12-23' }],
      industry_info: [],
      macro_info: [],
    }))
    const { container } = renderWithProviders(<SearchCenter />)
    const [from, to] = container.querySelectorAll('input[type="date"]')
    fireEvent.change(from, { target: { value: '2026-12-21' } })
    fireEvent.change(to, { target: { value: '2026-12-25' } })
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '机器人' } })
    fireEvent.click(screen.getByRole('button', { name: '搜索' }))

    expect(await screen.findByText('机器人行业跟踪')).toBeInTheDocument()
    const params = new URLSearchParams({ q: '机器人', from: '2026-12-21', to: '2026-12-25' })
    expect(fetch).toHaveBeenCalledWith(`/api/search/unified?${params}`, expect.anything())
    expect(fetch).toHaveBeenCalledTimes(1)
  })
})
