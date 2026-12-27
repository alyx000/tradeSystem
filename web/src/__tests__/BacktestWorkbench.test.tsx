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
    by_slot: [
      { day: '2026-12-07', stage: 'tail', state: 'source_failed', strategy: 'board-break' },
    ],
    outcomes: { t1: { valid: 6, unavailable: 1, censored: 1 } },
    data_gaps: 2,
    execution_gaps: 0,
    missing_filters: 0,
    pending_orders: 1,
    notes: [],
    features: {},
  },
  params: {
    cohort: 'pk',
    entry: 'next-window',
    top_k: 3,
    hold: 2,
    stages: [],
    initial_cash: 1000000,
  },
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
const score = {
  score_id: 'sc-20261211-123451234512345123451234',
  date: '2026-12-11',
  start: '2026-10-23',
  created_at: '2026-12-11T23:23:45+08:00',
  status: 'partial',
  today_status: 'partial',
  today_signals: 501,
  signals: 18720,
  visible_days: { volume: 21, emotion: 22, lead: 34 },
  count: 27,
  lookback: 36,
  standard: true,
}
const older = {
  ...score,
  score_id: 'sc-20261210-123451234512345123451234',
  date: '2026-12-10',
  created_at: '2026-12-10T23:23:45+08:00',
  status: 'missing_data',
  today_status: 'missing_data',
  today_signals: null,
  standard: false,
}
const scoresUrl = '/api/backtest/scorecards?limit=30'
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
    if (url === scoresUrl) return json({ items: [score, older], invalid: [] })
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
  it('按本次回执展示信号来源，单独标识补充模型并保留旧档读法', async () => {
    const existing = fetchMock.getMockImplementation()!
    const models = [
      ...strategies.map((model) => ({ ...model, standard_scorecard: true })),
      { name: 'board-break-close', title: '断板反包 · 盘后', version: 'v1', stages: ['close'], standard_scorecard: false },
    ].map((model) => ({ ...model, signal_source: 'signals.sqlite3' }))
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) => {
      if (url.endsWith('/strategies')) return json({ strategies: models, frameworks: {} })
      if (url.endsWith('/' + id))
        return json({ ...detail, summary: { ...run, signal_source: 'signals.sqlite3' } })
      return existing(url, opt)
    })
    renderPage()
    expect(await screen.findByText('名单来源 · 统一信号历史库')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('实验记录'), { target: { value: id2 } })
    await screen.findByText(/不模拟成交/)
    expect(screen.queryByText('名单来源 · 统一信号历史库')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /新建实验/ }))
    const form = within(screen.getByRole('form', { name: '新建回测' }))
    expect(form.getByText(/上海时间 · 统一信号历史库/)).toBeInTheDocument()
    expect(form.queryByLabelText(/历史新高/)).toBeNull()
    fireEvent.click(form.getByLabelText('断板反包 · 盘后'))
    expect(form.getByText(/补充模型.*断板反包 · 盘后/)).toBeInTheDocument()
    expect(form.getByLabelText('盘后')).toBeInTheDocument()
  })

  it('核验本地成绩单切换和缺失值，刷新失败时不复用旧入口', async () => {
    renderPage()
    const block = within(await screen.findByRole('region', { name: '策略每日成绩单' }))
    await block.findByText('501')
    expect(block.getByRole('link', { name: /查看成绩单/ })).toHaveAttribute(
      'href',
      '/api/backtest/scorecards/' + score.score_id + '/report',
    )
    expect(block.getByText(/量能 21/)).toBeInTheDocument()
    expect(block.getByText(/情绪 22/)).toBeInTheDocument()
    expect(block.getByText(/主线 34/)).toBeInTheDocument()
    fireEvent.change(block.getByLabelText('成绩版本'), { target: { value: older.score_id } })
    expect(block.getByText('—')).toBeInTheDocument()
    expect(block.queryByText('501')).toBeNull()
    expect(block.getByRole('link')).toHaveAttribute(
      'href',
      '/api/backtest/scorecards/' + older.score_id + '/report',
    )
    const existing = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      url === scoresUrl ? json({ detail: '成绩目录不可用' }, 409) : existing(url, opt),
    )
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    expect(await block.findByRole('alert')).toHaveTextContent('成绩目录不可用')
    expect(block.queryByRole('link')).toBeNull()
    expect(screen.getByText('-7.23%')).toBeInTheDocument()
    expect(
      fetchMock.mock.calls
        .filter(([url]) => url.includes('scorecards'))
        .every(([url, opt]) => url === scoresUrl && (!opt?.method || opt.method === 'GET')),
    ).toBe(true)
  })
  it.each([
    ['旧版 HTML', '<html></html>'],
    ['缺校验结果', { items: [score] }],
    ['缺覆盖', { items: [{ ...score, visible_days: {} }], invalid: [] }],
    ['记录为空', { items: [null], invalid: [] }],
    ['数值错误', { items: [{ ...score, today_signals: -2 }], invalid: [] }],
    ['目录错配', { items: [{ ...score, date: '2026-12-10' }], invalid: [] }],
  ])('成绩单格式异常仅在局部报错，仍可查看其他实验 %s', async (_, bad) => {
    const existing = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      url === scoresUrl
        ? typeof bad === 'string'
          ? new Response(bad, { status: 200, headers: { 'content-type': 'text/html' } })
          : json(bad)
        : existing(url, opt),
    )
    renderPage()
    const block = within(await screen.findByRole('region', { name: '策略每日成绩单' }))
    expect(await block.findByRole('alert')).toHaveTextContent(/核实|成绩目录/)
    expect(block.queryByRole('link')).toBeNull()
    expect(await screen.findByText('-7.23%')).toBeInTheDocument()
  })

  it('缺少可读成绩单时区分无档和文件校验异常', async () => {
    const existing = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      url === scoresUrl ? json({ items: [], invalid: [score.score_id] }) : existing(url, opt),
    )
    renderPage()
    const block = within(await screen.findByRole('region', { name: '策略每日成绩单' }))
    expect(await block.findByText(/1 份成绩单未通过/)).toBeInTheDocument()
    expect(block.queryByRole('link')).toBeNull()
    expect(block.queryByText('0')).toBeNull()
  })
  it('成绩单可读时不混用自选版本与标准日更，已核空名单明确为零', async () => {
    const existing = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      url === scoresUrl
        ? json({ items: [{ ...older, today_status: 'complete', today_signals: 0 }], invalid: [] })
        : existing(url, opt),
    )
    renderPage()
    const block = within(await screen.findByRole('region', { name: '策略每日成绩单' }))
    expect(await block.findByText('0')).toBeInTheDocument()
    expect(block.getByText(/自选范围/)).toBeInTheDocument()
    expect(block.queryByText(/标准日更/)).toBeNull()
  })
  it('筛选模型保留已有选择，反包时槽带中文名称和原阶段键', async () => {
    const existing = fetchMock.getMockImplementation()!
    const models = [
      ...strategies,
      {
        name: 'course-yin-variant',
        title: '涨停次日放量大阴线突破 · 次日反包',
        version: '1',
        stages: ['yin-variant-0935', 'yin-variant-1400', 'yin-variant-2015'],
      },
      {
        name: 'course-yin-live',
        title: '大阴线盘中突破',
        version: '1',
        stages: ['yin-live-0935', 'yin-live-1400'],
      },
    ]
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      url.endsWith('/strategies')
        ? json({ strategies: models, frameworks: {} })
        : existing(url, opt),
    )
    renderPage()
    await screen.findByText('-7.23%')
    fireEvent.click(screen.getByRole('button', { name: /新建实验/ }))
    const f = within(screen.getByRole('form', { name: '新建回测' }))
    const search = f.getByRole('searchbox', { name: '筛选模型' })
    expect(f.queryByLabelText(/突破、反包与回踩复算/)).toBeNull()
    for (const text of ['0935', '09:35', '09：35']) {
      fireEvent.change(search, { target: { value: text } })
      expect(f.getByLabelText('大阴线盘中突破')).not.toBeChecked()
    }
    fireEvent.change(search, { target: { value: 'yin-variant-2015' } })
    expect(f.queryByLabelText('每日最票候选稿')).toBeNull()
    fireEvent.click(f.getByLabelText('涨停次日放量大阴线突破 · 次日反包'))
    fireEvent.change(search, { target: { value: '' } })
    expect(f.getByLabelText('断板反包')).toBeChecked()
    const first = f.getByLabelText('涨停次日放量大阴线突破 · 次日反包收盘')
    fireEvent.click(first)
    expect(f.getByText(/时段不匹配，未纳入.*断板反包/)).toBeInTheDocument()
    expect(f.getByText(/生效时段.*次日反包收盘/)).toBeInTheDocument()
    fireEvent.click(f.getByLabelText('涨停次日放量大阴线突破 · 次日反包'))
    expect(f.queryByText(/时段不匹配/)).toBeNull()
    fireEvent.click(f.getByLabelText('涨停次日放量大阴线突破 · 次日反包'))
    expect(f.getByLabelText('涨停次日放量大阴线突破 · 次日反包收盘')).not.toBeChecked()
    fireEvent.click(f.getByLabelText('涨停次日放量大阴线突破 · 次日反包收盘'))
    fireEvent.click(f.getByLabelText(/纳入部分批次/))
    fireEvent.click(f.getByRole('button', { name: '运行并归档' }))
    await waitFor(() =>
      expect(fetchMock.mock.calls.find(([, opt]) => opt?.method === 'POST')).toBeDefined(),
    )
    const posted = JSON.parse(
      fetchMock.mock.calls.find(([, opt]) => opt?.method === 'POST')![1].body,
    )
    expect(posted.job.strategies).toEqual(['board-break', 'course-yin-variant'])
    expect(posted.job.params).toMatchObject({
      cohort: 'all',
      stages: ['yin-variant-2015'],
      include_partial: true,
    })
  })

  it('原档保存成功后单独提示列表异常，无需重复计算', async () => {
    const existing = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, opt?: RequestInit) =>
      opt?.method === 'POST'
        ? json({ ...signal, view_errors: ['experiments.html'] }, 201)
        : existing(url, opt),
    )
    renderPage()
    await screen.findByText('-7.23%')
    fireEvent.click(screen.getByRole('button', { name: /新建实验/ }))
    const form = screen.getByRole('form', { name: '新建回测' })
    fireEvent.click(within(form).getByRole('button', { name: '运行并归档' }))
    expect(await screen.findByText(/本机看板的实验列表未刷新/)).toBeInTheDocument()
    expect(fetchMock.mock.calls.filter(([, opt]) => opt?.method === 'POST')).toHaveLength(1)
    fireEvent.change(screen.getByLabelText('实验记录'), { target: { value: id } })
    expect(screen.queryByText(/本机看板的实验列表未刷新/)).toBeNull()
  })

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
    const payload = JSON.parse(
      fetchMock.mock.calls.find(([, opt]) => opt?.method === 'POST')![1].body,
    )
    expect(payload.job.params.entry).toBe('next-window')
  })
  it('保留缺源和不可计算，不将旧网格、空结果或失败改成零收益', async () => {
    fetchMock.mockImplementation(async (url: string) =>
      url === scoresUrl
        ? json({ items: [], invalid: [] })
        : url.includes('strategies')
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
      if (url === scoresUrl) return json({ items: [], invalid: [] })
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
