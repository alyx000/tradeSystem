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
    strategies: ['demo'],
    visible_days: { volume: 11 },
    context: Object.fromEntries(days.map((day, i) => [day, { volume: labels[i] }])),
    rows: [
      {
        title: '样例',
        strategy: 'demo',
        cohort: 'all',
        daily,
        scopes: { observed: scope(52), strict: scope(40), partial: scope(12) },
      },
    ],
  }
  fixture.documentElement.innerHTML = template
  fixture.getElementById('payload')!.textContent = JSON.stringify({ doc, stocks: {} })
  const comparison = fixture.getElementById('comparison')!
  comparison.scrollIntoView = vi.fn()
  vi.stubGlobal('document', fixture)
  try {
    expect(Object.keys(sources)).toHaveLength(1)
    await Object.values(sources)[0]()
    expect(fixture.getElementById('cards')!.textContent).toContain('完整 40 次')
    expect(fixture.getElementById('cards')!.textContent).toContain('部分 12 次')
    fixture.querySelector<HTMLButtonElement>('[data-tab="fit"]')!.click()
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
