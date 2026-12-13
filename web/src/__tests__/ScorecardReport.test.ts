import { expect, it, vi } from 'vitest'
import template from '../../../scripts/backtest/scorecard/page.html?raw'

// 使用仓库内的同一份展示代码。测试数据放入 JSON 节点，不执行归档内容。
const sources = import.meta.glob('../../../scripts/backtest/scorecard/page.js')

it('每日成绩区分覆盖，按信号日分月、逐日剔除，缺失指数和环境不会补零', async () => {
  const fixture = document.implementation.createHTMLDocument()
  const days = [
    '2026-10-30',
    '2026-11-02',
    '2026-11-03',
    '2026-11-04',
    '2026-11-05',
    '2026-11-06',
    '2026-12-01',
    '2026-12-02',
    '2026-12-03',
    '2026-12-04',
    '2026-12-07',
    '2026-12-08',
  ]
  const labels = [
    '放量',
    '放量',
    '放量',
    '缩量',
    '缩量',
    '缩量',
    '放量',
    '放量',
    '缩量',
    '缩量',
    null,
    '放量',
  ]
  const gains = [0.1, 0.02, 0.04, 0, 0, 0, -0.04, 0, 0.02, 0.02, 0.9, null]
  const daily = days.map((day, i) => ({
    day,
    state: i === 0 ? 'partial' : 'complete',
    n: i === 0 ? 12 : 4,
    horizons: {
      1: {
        avg: gains[i],
        index: i === 0 || i === 6 ? null : 0.01,
        state: i === 11 ? 'pending' : 'ok',
        n: i === 0 ? 12 : 4,
      },
    },
  }))
  const buckets = [
    {
      bucket: '放量',
      delta: 0.016,
      days: 5,
      n: 28,
      rate: 0.5,
      enough: true,
      mean_daily: 0.024,
      other_days: 5,
      other_n: 20,
      other_mean: 0.008,
      partial_days: 1,
    },
    {
      bucket: '缩量',
      delta: -0.016,
      days: 5,
      n: 20,
      enough: true,
      mean_daily: 0.008,
      other_days: 5,
      other_n: 28,
      other_mean: 0.024,
    },
    { bucket: '平量', days: 0, n: 0 },
    { bucket: null, days: 1, n: 4, mean_daily: 0.9 },
  ]
  const scope = (n: number) => ({
    horizons: { 1: { n, days: 11, excluded_n: 0, missing_n: 0 } },
    groups: { volume: buckets },
    windows: { 5: {}, 10: {}, 20: {} },
  })
  const doc = {
    date: days.at(-1),
    days,
    strategies: ['ma-breakout'],
    visible_days: { volume: 11 },
    context: Object.fromEntries(days.map((day, i) => [day, { volume: labels[i] }])),
    rows: [
      {
        title: '均线突破 · 历史龙头',
        strategy: 'ma-breakout',
        origin: 'archive',
        cohort: 'all',
        daily,
        scopes: { observed: scope(52), strict: scope(40), partial: scope(12) },
      },
    ],
  }
  fixture.documentElement.innerHTML = template
  const previous = {
    days: 5,
    n: 20,
    wins: 10,
    rate_pct: 50,
    mean_pct: 2,
    partial_days: 1,
    excluded_n: 0,
    enough: true,
  }
  const comparisonRow = {
    before: previous,
    recent: { ...previous, wins: 8, rate_pct: 40, mean_pct: -1 },
    direction: '走弱',
    loss_run: 2,
  }
  const insufficient = {
    ...comparisonRow, direction: '样本不足',
    recent: { ...previous, days: 1, wins: 0, rate_pct: 0, n: 4, mean_pct: -5, enough: false },
  }
  const threeDay = {
    before: { ...previous, n: 12, days: 3, wins: 3, rate_pct: 25, mean_pct: -3 },
    recent: { ...previous, n: 12, days: 3, wins: 9, rate_pct: 75, mean_pct: 4 },
    direction: '走强',
  }
  const history = {
    auto: 3,
    windows: { 3: threeDay, 5: comparisonRow },
    loss_run: 2,
    total: { n: 40, wins: 24, days: 10, mean_pct: 1.2, rate_pct: 60, last: '2026-12-07' },
  }
  const sparse = { ...history, auto: 5, windows: { 3: insufficient, 5: insufficient } }
  const trends = [{ observed: history, strict: sparse, partial: sparse }]
  fixture.getElementById('payload')!.textContent = JSON.stringify({ doc, stocks: {}, trends })
  const comparison = fixture.getElementById('comparison')!
  comparison.scrollIntoView = vi.fn()
  vi.stubGlobal('document', fixture)
  try {
    expect(Object.keys(sources)).toHaveLength(1)
    await Object.values(sources)[0]()
    expect(fixture.getElementById('cards')!.textContent).toContain('完整 40 次')
    expect(fixture.getElementById('cards')!.textContent).toContain('部分 12 次')
    const click = (sel: string) => fixture.querySelector<HTMLButtonElement>(sel)!.click()
    click('[data-tab="trends"]')
    const overview = fixture.getElementById('trends')!
    expect(overview.hidden).toBe(false)
    const card = () => overview.querySelector('.trend-card')!
    expect(card().textContent).toContain('4日均线拐头')
    expect(card().textContent).toContain('3日')
    expect(card().textContent).toContain('走强')
    expect(card().textContent).toContain('75.0%')
    expect(card().querySelectorAll('[data-date]')).toHaveLength(6)
    expect(overview.querySelector('[data-period="10"]')).toBeNull()
    expect(overview.querySelector('[data-period="auto"]')?.getAttribute('aria-pressed')).toBe('true')
    click('[data-period="5"]')
    expect(overview.querySelector('[data-period="5"]')?.getAttribute('aria-pressed')).toBe('true')
    expect(overview.textContent).toContain('11-02')
    expect(overview.textContent).toContain('12-07')
    expect(overview.querySelector('.trend-card')!.textContent).toContain('走弱')
    expect(overview.textContent).toContain('40.0%')
    expect(overview.textContent).toContain('-1.00%')
    expect(overview.textContent).toContain('连跌2天')
    expect(overview.querySelectorAll('[data-date]')).toHaveLength(10)
    expect(overview.querySelector('[data-date="2026-12-08"]')).toBeNull()
    expect(overview.querySelector('[data-date="2026-10-30"]')).toBeNull()
    click('[data-source="recomputed"]')
    expect(overview.querySelector('.trend-card')).toBeNull()
    click('[data-source="archive"]')
    expect(card().querySelectorAll('[data-date]')).toHaveLength(10)
    click('[data-period="auto"]')
    expect(card().querySelectorAll('[data-date]')).toHaveLength(6)
    const select = fixture.getElementById('scope') as HTMLSelectElement
    select.value = 'strict'
    select.dispatchEvent(new Event('change'))
    expect(overview.querySelector('.trend-card')!.textContent).toContain('样本不足')
    expect(overview.querySelector('.trend-card')!.textContent).not.toContain('走弱')
    expect(card().textContent).toContain('24/40')
    expect(card().querySelectorAll('[data-date]')).toHaveLength(10)
    select.value = 'observed'
    select.dispatchEvent(new Event('change'))
    const input = fixture.getElementById('search') as HTMLInputElement
    for (const alias of ['4 日均线拐头', 'ma4', '均线突破', 'ma-breakout']) {
      input.value = alias
      input.dispatchEvent(new Event('input'))
      expect(card().textContent).toContain('走强')
    }
    input.value = '不匹配'
    input.dispatchEvent(new Event('input'))
    expect(overview.querySelector('.trend-card')).toBeNull()
    input.value = ''
    input.dispatchEvent(new Event('input'))
    click('[data-tab="fit"]')
    fixture.querySelector<HTMLButtonElement>('[data-cell="0,0"]')!.click()
    const tableRows = Array.from(
      comparison.querySelectorAll('.months tbody tr'),
      (r) => r.textContent,
    )
    expect(tableRows).toHaveLength(3)
    expect(tableRows[0]).toContain('2026-10')
    expect(tableRows[0]).toContain('—')
    expect(tableRows[1]).toContain('+3.00 个百分点')
    expect(tableRows[2]).toContain('-4.00 个百分点')
    expect(comparison.textContent).toContain('逐次剔除一个信号日')
    expect(comparison.textContent).toContain('-0.30 至 +3.20 个百分点')
    expect(comparison.textContent).toContain('本组 3 日')
    expect(comparison.textContent).toContain('+1.00%')
    expect(comparison.textContent).not.toContain('90.00%')
    fixture.querySelector<HTMLButtonElement>('[data-cell="0,3"]')!.click()
    expect(comparison.querySelector('.months')).toBeNull()
    expect(comparison.textContent).not.toContain('逐次剔除')
  } finally {
    vi.unstubAllGlobals()
  }
})

it('昨日二板股今日表现按原名单显示二进三，区分晋级、零和未核实', async () => {
  const fixture = document.implementation.createHTMLDocument()
  fixture.documentElement.innerHTML = template
  const days = ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11']
  const daily = days.map((day, i) => ({
    day, n: i === 0 ? 16 : 6, state: 'partial',
    horizons: {
      1: {
        state: i === 0 ? 'missing_data' : i < 4 ? 'ok' : 'pending',
        n: i === 0 ? 16 : 6, avg: i === 0 ? null : 0.0596, wins: i === 0 ? null : 5,
        promoted_to_three: [1, 0, null, 3, undefined][i],
      },
      3: { state: 'pending' },
      5: { state: 'pending' },
    },
  }))
  const scope = {
    horizons: { 1: { n: 18, days: 3, missing_n: 0, excluded_n: 0 } },
    windows: { 5: {}, 10: {}, 20: {} }, groups: {},
  }
  const doc = {
    days, strategies: ['emotion-leader'],
    context: Object.fromEntries(days.map(day => [day, {}])),
    rows: [{ title: '情绪核心新增二连板', strategy: 'emotion-leader',
      stage: 'post-emotion', origin: 'archive', cohort: 'all', daily,
      scopes: { observed: scope, partial: scope, strict: scope } }],
  }
  fixture.getElementById('payload')!.textContent = JSON.stringify({ doc, stocks: {}, trends: [] })
  const dialog = fixture.querySelector('dialog')!
  dialog.showModal = vi.fn()
  vi.stubGlobal('document', fixture)
  try {
    vi.resetModules()
    await Object.values(sources)[0]()
    const board = fixture.getElementById('standings')!
    const input = fixture.getElementById('search') as HTMLInputElement
    for (const alias of ['新增二连板', '二进三', '昨日二板股今日表现']) {
      input.value = alias
      input.dispatchEvent(new Event('input'))
      expect(board.textContent).toContain('昨日二板股今日表现')
    }
    expect(board.textContent).toContain('仅新入选股')
    expect(board.textContent).toContain('二进三晋级率 50.0%（3/6）')
    board.querySelector<HTMLButtonElement>('.name')!.click()
    const dates = Array.from(dialog.querySelectorAll('#daily-logs tbody tr'), r => r.textContent)
    expect(dates[0]).not.toContain('晋级率')
    expect(dates[1]).toContain('二进三晋级率 50.0%（3/6）')
    expect(dates[2]).toContain('二进三晋级率未核实')
    expect(dates[3]).toContain('二进三晋级率 0.0%（0/6）')
    expect(dates[4]).toContain('缺行情')
    expect(dates[4]).toContain('二进三晋级率 6.3%（1/16）')
    const select = fixture.getElementById('scope') as HTMLSelectElement
    select.value = 'strict'
    select.dispatchEvent(new Event('change'))
    expect(board.textContent).not.toContain('晋级率')
  } finally {
    vi.unstubAllGlobals()
    vi.resetModules()
  }
})
