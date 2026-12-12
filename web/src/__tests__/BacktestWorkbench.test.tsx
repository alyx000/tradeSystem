import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider, QueryClient } from '@tanstack/react-query'
import BacktestWorkbench from '../pages/BacktestWorkbench'

const id = 'bt-20261212T211930347546-623af8e838d7'
const id2 = 'bt-20261212T211944054084-edfa6911baf9'
const strategies = [
  {
    name: 'board-break',
    title: '断板反包',
    version: 'v2',
    stages: ['tail', 'open-review-5m', 'open-review'],
  },
  { name: 'daily-leaders', title: '每日最票候选稿', version: 'v2', stages: ['post-leaders'] },
]
const run = {
  run_id: id,
  title: '断板反包',
  operation: 'run',
  engine: 'rqalpha',
  entry: 'next-window',
  cohort: 'pk',
  top_k: 3,
  hold: 2,
  start: '2026-11-26',
  end: '2026-12-11',
  status: 'partial',
  coverage: 'partial',
  execution_status: 'complete',
  strategies: ['board-break'],
  signals: 17,
  selected: 8,
  t1_n: 6,
  t1_days: 3,
  signal_t1: 0.01,
  total_return: -0.0723,
  max_drawdown: -0.0943,
  final_equity: 927700,
  orders: 1,
  trades: 1,
  created_at: '2026-12-12T20:05:00+08:00',
  fees: 55,
}
const signal = {
  ...run,
  run_id: id2,
  engine: 'vectorbt',
  total_return: null,
  max_drawdown: null,
  trades: null,
  orders: null,
  execution_status: null,
  final_equity: null,
}
const versions = {
  'board-break': {
    adapter: 'board-replay-2',
    signal: ['v2'],
    pk_rules: [],
    scan_rules: [],
    mechanical_rules: [],
  },
}
const t1 = { mean: 0.01, n: 6, days: 3, ci: null }
const group = { title: '原榜 Top3', count: 8, metrics: { t1 }, key: 'pk3' }
const detail = {
  summary: run,
  metrics: {
    kind: 'portfolio',
    initial_cash: 1000000,
    benchmark_return: 0.044,
    excess: -0.1163,
    open_positions: 1,
    months: [{ period: '2026-12', days: 5, return: -0.032 }],
    warnings: ['样本仅供研究。'],
  },
  study: { selected: group, groups: [group], metrics: { t1: 'T+1' }, contrasts: [], pairs: {} },
  versions,
  frameworks: { rqalpha: '6.5.1' },
  coverage: {
    verified_batches: 3,
    batches: 10,
    unarchived: 4,
    open_days: 12,
    complete_signals: 15,
    partial_signals: 2,
    status_counts: { complete: 3, source_failed: 7 },
    by_slot: [{ day: '2026-12-07', stage: 'tail', state: 'source_failed', strategy: 'board-break' }],
    outcomes: { t1: { valid: 6, unavailable: 1, censored: 1 } },
    data_gaps: 2,
    execution_gaps: 0,
    missing_filters: 0,
    pending_orders: 1,
    notes: [],
    features: {},
  },
  params: { cohort: 'pk', entry: 'next-window', top_k: 3, hold: 2, stages: [], initial_cash: 1000000 },
  equity: [{ day: '2026-12-11', nav: 927700, drawdown: -0.0723, benchmark: 1044000, cash: 200000 }],
  trades: [
    {
      order_id: 1,
      day: '2026-12-10',
      side: 'buy',
      at: '2026-12-10T09:42:04+08:00',
      name: '示例股份',
      code: '600000.SH',
      qty: 100,
      price: 10,
      amount: 1000,
      cost: 5,
    },
  ],
  orders: [
    {
      order_id: 1,
      name: '示例股份',
      code: '600000.SH',
      status: 'rejected',
      at: '2026-12-10T09:42:04+08:00',
      reason: '停牌',
      filled: 0,
      side: 'buy',
    },
  ],
  code: { commit: 'abcd1234abcd', dirty: false },
  input_sha256: 'abc123',
  optimization: null,
}
const fetchMock = vi.fn()
const json = (d: unknown, status = 200) =>
  new Response(JSON.stringify(d), { status, headers: { 'content-type': 'application/json' } })
function renderPage() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  render(
    <MemoryRouter initialEntries={['/backtest']}>
      <QueryClientProvider client={qc}>
        <BacktestWorkbench />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
      unobserve() {}
    },
  )
  vi.stubGlobal('fetch', fetchMock)
  fetchMock.mockImplementation(async (url: string, opt?: RequestInit) => {
    if (url.endsWith('/strategies'))
      return json({
        strategies,
        frameworks: { vectorbt: '1.0.0', rqalpha: '6.5.1', pyarrow: '26.0.1' },
      })
    if (opt?.method === 'POST') return json(signal, 201)
    if (url.includes('/compare?'))
      return json({
        runs: [run, signal],
        versions: [versions, versions],
        params: [detail.params, detail.params],
        same_interval: true,
        same_universe: true,
        same_selected: null,
        same_code: false,
        same_inputs: false,
        same_execution: false,
        note: '研究与模拟分列',
      })
    if (url.includes(id2))
      return json({
        ...detail,
        summary: signal,
        metrics: { kind: 'signal', warnings: [] },
        equity: [],
        trades: [],
        orders: [],
      })
    if (url.includes(id)) return json(detail)
    return json({ runs: [run, signal], unverified: [] })
  })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  fetchMock.mockReset()
})

describe('本地回测工作台', () => {
  it('展示组合状态、覆盖缺口、分组和成交明细', async () => {
    renderPage()
    expect(await screen.findByText('-7.23%')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /完整报告/ })).toHaveAttribute(
      'href',
      '/api/backtest/runs/' + id + '/report',
    )
    expect(screen.getByText('-3.20%')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '模拟成交' }))
    expect(screen.getByText('示例股份')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /全部委托/ }))
    expect(screen.getByText('停牌')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '信号分组' }))
    expect(screen.getByText('原榜 Top3')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '覆盖与版本' }))
    expect(screen.getByRole('cell', { name: 'board-replay-2' })).toBeInTheDocument()
    expect(screen.getAllByText(/来源失败/).length).toBeGreaterThan(0)
  })
  it('切换信号研究后清除组合数值，可以对照实验版本', async () => {
    renderPage()
    await screen.findByText('-7.23%')
    fireEvent.change(screen.getByLabelText('实验记录'), { target: { value: id2 } })
    await waitFor(() => expect(screen.queryByText('-7.23%')).toBeNull())
    expect(await screen.findByText(/不模拟成交/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '对比实验' }))
    fireEvent.change(screen.getByLabelText('对照记录'), { target: { value: id } })
    expect(await screen.findByText('研究与模拟分列')).toBeInTheDocument()
    expect(screen.getByText('未核实')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '对比实验' }))
    expect(screen.queryByLabelText('对照记录')).toBeNull()
    expect(screen.queryByText('研究与模拟分列')).toBeNull()
    fireEvent.change(screen.getByLabelText('实验记录'), { target: { value: id } })
    await screen.findByText('-7.23%')
    expect(screen.queryByLabelText('对照记录')).toBeNull()
    expect(screen.queryByText('研究与模拟分列')).toBeNull()
  })
  it('多策略和网格由同一标准参数提交，不发送路径、推送选项或配置代码', async () => {
    renderPage()
    await screen.findByText('-7.23%')
    fireEvent.click(screen.getByRole('button', { name: /新建实验/ }))
    const form = screen.getByRole('form', { name: '新建回测' })
    fireEvent.click(within(form).getByLabelText(/每日最票候选稿/))
    fireEvent.click(within(form).getByLabelText(/参数验证/))
    fireEvent.click(within(form).getByRole('button', { name: '运行并归档' }))
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([, opt]) => opt?.method === 'POST')).toBe(true),
    )
    const req = fetchMock.mock.calls.find(([, opt]) => opt?.method === 'POST')!
    expect(req[0]).toBe('/api/backtest/runs')
    const body = JSON.parse(req[1].body)
    expect(body).toMatchObject({
      input_by: 'USER',
      job: {
        engine: 'rqalpha',
        operation: 'optimize',
        strategies: ['board-break', 'daily-leaders'],
        params: { cohort: 'all', entry: 'next-window', include_partial: false },
        grid: { axes: { hold: [1, 2, 3, 5] }, train_days: 6, test_days: 3 },
      },
    })
    expect(body.job.grid.axes.top_k).toBeUndefined()
    expect(req[1].body).not.toMatch(/push|source_root|output|command/)
    expect(await screen.findByText(/不模拟成交/)).toBeInTheDocument()
  })
  it('归档复查失败时清掉上一次的对照结论', async () => {
    renderPage()
    await screen.findByText('-7.23%')
    fireEvent.click(screen.getByRole('button', { name: '对比实验' }))
    fireEvent.change(screen.getByLabelText('对照记录'), { target: { value: id2 } })
    await screen.findByText('研究与模拟分列')
    const existing = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      url.includes('/compare?') ? json({ detail: '对照归档核验失败' }, 422) : existing(url, opt),
    )
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    await screen.findByRole('alert')
    expect(screen.queryByText('研究与模拟分列')).toBeNull()
    expect(screen.queryAllByText('相同')).toHaveLength(0)
  })
  it('对照记录消失时停用旧对比，保留有效反馈分母', async () => {
    renderPage()
    await screen.findByText('-7.23%')
    fireEvent.click(screen.getByRole('button', { name: '对比实验' }))
    fireEvent.change(screen.getByLabelText('对照记录'), { target: { value: id2 } })
    await screen.findByText('研究与模拟分列')
    expect(screen.getAllByText('有效 6 人次 · 3 日')).toHaveLength(2)
    const existing = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      url.includes('/runs?') ? json({ runs: [run], unverified: [id2] }) : existing(url, opt),
    )
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    await screen.findByText(/清单未通过/)
    expect(screen.queryByText('研究与模拟分列')).toBeNull()
    expect(screen.queryByLabelText('对照记录')).toBeNull()
  })
  it('入场窗口与多策略切换后实际生效的参数统一', async () => {
    renderPage()
    await screen.findByText('-7.23%')
    fireEvent.click(screen.getByRole('button', { name: /新建实验/ }))
    const form = within(screen.getByRole('form', { name: '新建回测' }))
    fireEvent.click(form.getByLabelText(/RQAlpha/))
    const entry = form.getByLabelText(/入场窗口/)
    fireEvent.change(entry, { target: { value: 'minute' } })
    const post = form.getByLabelText(/每日最票候选稿/)
    fireEvent.click(post)
    expect(entry).toBeDisabled()
    expect(entry).toHaveValue('next-window')
    fireEvent.click(post)
    expect(entry).toBeEnabled()
    expect(entry).toHaveValue('minute')
    fireEvent.click(post)
    fireEvent.click(form.getByRole('button', { name: '运行并归档' }))
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([, opt]) => opt?.method === 'POST')).toBe(true),
    )
    const payload = JSON.parse(fetchMock.mock.calls.find(([, opt]) => opt?.method === 'POST')![1].body)
    expect(payload.job.params.entry).toBe('next-window')
  })
  it('保留缺源和不可计算，不将旧网格、空结果或失败改成零收益', async () => {
    fetchMock.mockImplementation(async (url: string) =>
      url.includes('strategies')
        ? json({ strategies, frameworks: {} })
        : json({ runs: [{ ...run, status: 'superseded' }], unverified: ['bad'] }),
    )
    renderPage()
    expect(await screen.findByText(/清单未通过/)).toBeInTheDocument()
    expect(screen.queryByText('0.00%')).toBeNull()
    expect(screen.getByRole('form', { name: '新建回测' })).toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([u]) => u.includes(id))).toBe(false)
  })
  it('按归档编号标记入选和等价组，超额另列配对窗数', async () => {
    const { Grid } = await import('../components/backtest/Tables')
    const folds = [1, 2, 3].map((day) => ({
      train_start: run.start,
      train_end: '2026-12-03',
      test_start: '2026-12-0' + (day + 3),
      test_end: run.end,
      selected: 0,
      chosen_gap: null,
      eligible_return: 0.01,
      validation_status: { eligible: 2 },
    }))
    const row = {
      params: { hold: 1 },
      valid_folds: 3,
      paired_folds: 1,
      oos_mean: 0.01,
      oos_excess: 0.005,
      inactive_axes: [],
    }
    render(
      <Grid
        grid={{
          folds,
          trials: [
            { ...row, trial: 0, equivalent_to: null },
            { ...row, trial: 1, equivalent_to: 0 },
          ],
          effective_trials: 1,
          uncovered_tail_days: 0,
          stable_regions: [],
          warnings: [],
          sensitivity: {},
        }}
      />,
    )
    expect(screen.getAllByText('#0')).toHaveLength(5)
    expect(screen.getAllByText('配对 1 / 3 窗')).toHaveLength(2)
  })
  it('窗口过短不算零收益，参数敏感性按有效配置分母展示', async () => {
    const gridRun = { ...run, operation: 'optimize', trials: 2, stable: 0, scored_folds: 0 }
    const optimization = {
      effective_trials: 2,
      uncovered_tail_days: 0,
      stable_regions: [],
      warnings: ['窗口过短独立核验'],
      sensitivity: {
        hold: [
          { value: 1, n: 0, total: 1, median: null },
          { value: 2, n: 0, total: 1, median: null },
        ],
      },
      trials: [
        {
          trial: 0,
          params: { hold: 1 },
          valid_folds: 0,
          oos_mean: null,
          oos_excess: null,
          inactive_axes: [],
          equivalent_to: null,
        },
      ],
      folds: [
        {
          train_start: run.start,
          train_end: '2026-12-03',
          test_start: '2026-12-04',
          test_end: run.end,
          selected: null,
          eligible_return: null,
          validation_status: { window_too_short: 2 },
        },
      ],
    }
    fetchMock.mockImplementation(async (url: string) => {
      if (url.includes('/strategies')) return json({ strategies, frameworks: {} })
      if (url.includes(id)) return json({ ...detail, summary: gridRun, optimization })
      return json({ runs: [gridRun], unverified: [] })
    })
    renderPage()
    expect(await screen.findByText('窗口过短 2')).toBeInTheDocument()
    expect(screen.getByText('无合格配置')).toBeInTheDocument()
    expect(screen.getByText('参数敏感性')).toBeInTheDocument()
    expect(screen.getByText('#0')).toBeInTheDocument()
    expect(screen.getByText('配对窗未核实')).toBeInTheDocument()
    expect(screen.queryByText('0.00%')).toBeNull()
  })
})
