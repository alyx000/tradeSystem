import type { Experiment, Mode, Value } from '../../lib/backtest'

export const words: Record<string, string> = {
  complete: '已核验',
  partial: '部分覆盖',
  source_failed: '来源失败',
  unverified: '未核实',
  skipped: '已跳过',
  missing_data: '缺数据',
  unarchived: '无归档',
  ambiguous: '同槽冲突',
  superseded: '旧版已停用',
  invalid: '估值中断',
  empty: '入选为空',
  filled: '成交',
  rejected: '未成交',
  pending: '待处理',
  open_position: '未平仓',
  signal_gap: '信号证据不足',
  window_too_short: '窗口过短',
  no_signal: '无入选',
  no_fill: '无成交',
  invalid_nav: '估值异常',
  evidence_gap: '证据不足',
  eligible: '计分',
  'open-review-5m': '09:35',
  'open-review': '09:40',
  tail: '14:50',
  'post-leaders': '盘后候选稿',
  'post-launch': '趋势启动',
  'post-emotion': '情绪二板',
  'board-break': '断板反包',
  'trend-leader': '趋势主升',
  'emotion-leader': '情绪核心',
  'daily-leaders': '每日最票',
  equal: '等权',
  fixed: '固定比例',
  'next-window': '次日量额窗口',
  minute: '下一完整分钟',
  signal: '信号触发',
  hold: '持有日',
  top_k: '前 K 名',
  stop_loss: '止损',
  participation: '参与率',
  slippage_bps: '滑点（基点）',
  commission_bps: '佣金（基点）',
  weight: '固定比例',
  max_exposure: '总仓位',
  allocation: '分配方式',
  min_amount_yi: '最低成交额（亿元）',
  index_ma: '上证均线',
  min_sector_pct: '最低板块涨幅（%）',
}
export const modes: Record<Mode, string> = {
  vectorbt: '信号研究',
  rqalpha: '组合模拟',
  optimize: '参数验证',
}
export const cohorts: Record<string, string> = {
  pk: '原榜 Top K',
  ranked: '同榜全体',
  all: '全部候选',
  mechanical: '纯量价 Top K',
  observed: '正式观察',
  'not-observed': '正式名单外',
  rejected: 'AI 明确不纳入',
}
export function translate(k?: string | null) {
  return k ? (words[k] ?? k) : '—'
}
export function modeOf(r: Experiment) {
  return modes[r.operation === 'optimize' ? 'optimize' : r.engine]
}
export function label(r: Experiment) {
  return (cohorts[r.cohort] ?? r.cohort).replace(' K', String(r.top_k))
}
export function option(r: Experiment) {
  return [
    r.created_at.slice(5, 16).replace('T', ' '),
    r.title,
    modeOf(r),
    label(r),
    r.run_id.slice(-6),
  ].join(' · ')
}
export function num(v?: Value, digits = 0) {
  return v == null || !Number.isFinite(v)
    ? '—'
    : v.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}
export function pct(v?: Value, digits = 2) {
  if (v == null || !Number.isFinite(v)) return '—'
  return (v > 0 ? '+' : '') + (v * 100).toFixed(digits) + '%'
}
export function tone(v?: Value) {
  return v == null || v === 0 ? '' : v > 0 ? 'bt-up' : 'bt-down'
}
export function span(ci?: [number, number] | null) {
  return ci ? ci.map((x) => pct(x)).join(' 至 ') : '—'
}
export function caption(k: string) {
  return (
    k
      .replace('完整 · ', '')
      .replace('部分 · ', '')
      .replace(/^(daily-leaders|board-break|emotion-leader|trend-leader)$/, (x) => translate(x)) +
    (k.startsWith('完整 · ') ? ' · 完整' : k.startsWith('部分 · ') ? ' · 部分' : '')
  )
}
export function shade(v: Value) {
  if (v == null || !Number.isFinite(v)) return undefined
  const opacity = 0.06 + Math.min(0.24, Math.abs(v) * 2)
  return {
    backgroundColor:
      'rgba(' + (v < 0 ? '5, 141, 112' : v > 0 ? '216, 65, 66' : '90,111,151') + ', ' + opacity + ')',
  }
}
export function formatAxis(k: string, x: Value | string) {
  if (x == null) return '关闭'
  if (typeof x === 'string') return translate(x)
  if (['max_exposure', 'weight', 'participation', 'stop_loss'].includes(k))
    return Number((x * 100).toFixed(4)) + '%'
  return String(x)
}
