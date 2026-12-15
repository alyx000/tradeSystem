import { expect, it, vi } from 'vitest'
import template from '../../../scripts/backtest/signals/page.html?raw'

const sources = import.meta.glob('../../../scripts/backtest/signals/page.js')

it.each([
  { scenario: '无完整批次', complete: null, strict: ['—', '—'] },
  { scenario: '完整空名单', complete: 0, strict: ['0', '0'] },
  { scenario: '完整和部分名单重合', complete: 1, strict: ['1', '0'] },
])('仅完整批次同步筛选信号人次和多模型股日 · $scenario', async ({ complete, strict }) => {
  const fixture = document.implementation.createHTMLDocument()
  fixture.documentElement.innerHTML = template
  const day = '2026-12-01'
  const batches = [
    [1, day, 'a', '甲', 'archive', 'close', 'partial', 1],
    [2, day, 'b', '乙', 'supplement', 'close', 'partial', 1],
  ]
  if (complete !== null) batches.push([3, day, 'c', '丙', 'archive', 'close', 'complete', complete])
  const rows = batches.filter(b => b[7]).map(b => [
    b[0], '600000', '样本', null, '依据', null, null, null, null, null, [],
  ])
  fixture.getElementById('data')!.textContent = JSON.stringify({
    days: { [day]: [] }, batches, rows, end: day, created: day,
  })
  const counts = () => Array.from(fixture.querySelectorAll('#summary b'), el => el.textContent)
  const initial = [String(rows.length), '1', String(batches.length), '0']
  vi.resetModules()
  vi.stubGlobal('document', fixture)
  try {
    await Object.values(sources)[0]()
    expect(counts()).toEqual(initial)
    fixture.getElementById('complete')!.click()
    expect(counts()).toEqual([...strict, ...initial.slice(2)])
    expect(fixture.querySelectorAll('#body tr')).toHaveLength(complete ?? 0)
    fixture.getElementById('reset')!.click()
    expect(counts()).toEqual(initial)
  } finally {
    vi.unstubAllGlobals()
  }
})
