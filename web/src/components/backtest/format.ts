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
  'board-break-close': '断板反包 · 盘后',
  'new-high': '前复权历史新高',
  'course-0811': '0811 · 梯量和二波',
  'course-0823': '0823 · 平台首破初筛',
  'course-0323': '0323 · 正式盘后选股',
  'course-0408-weak': '0408 · 弱转强事前名单',
  'course-0408-volume': '0408 · 均量线事前名单',
  'course-0408-string': '0408 · 串阳首阴事前名单',
  close: '盘后',
  ladder: '梯量缩量观察',
  wave: '二波',
  weekly: '周线双突破',
  monthly: '完成月再启动',
  earnings: '低位业绩拐点',
  prepared: '事前观察名单',
  '2015': '20:15 初筛',
  'trend-leader': '趋势主升',
  'emotion-leader': '情绪核心',
  'daily-leaders': '每日最票',
  'course-macd-cyq': '课程一 · MACD 与筹码涨停',
  'course-macd-next': '课程一 · 次日状态全样本',
  'course-amp-20cm': '课程二 · 20cm 尾盘高振幅',
  'course-yin-break': '涨停次日放量大阴线突破 · 收盘首次突破最高价',
  'course-yin-live': '涨停次日放量大阴线突破 · 盘中突破最高价（待收盘确认）',
  'course-yin-variant': '涨停次日放量大阴线突破 · 次日反包',
  'course-yin-doji': '涨停次日放量大阴线突破 · 突破后缩量十字星',
  'trend-breakout': '趋势突破 · 全市场复算',
  'weekly-dip': '周线回撤 · 复算',
  'course-amp-close': '课程二 · 20cm 收盘复算',
  'course-yin-pool': '涨停次日放量大阴线突破 · 当日新增待突破名单复算',
  'course-yin-close': '涨停次日放量大阴线突破 · 突破、反包与回踩复算',
  'volume-record': '历史天量',
  'monthly-focus': '月线模式 · 专池重点层',
  'volume-buildup': '持续堆量 · 最终 A',
  'limit-contraction': '板后高量再缩量 · 最终 C',
  'limit-contraction-close': '板后高量再缩量 · C 复算',
  'limit-shrink': '涨停后缩量 · 最终 B',
  'tgb-wide-range': '宽幅震荡 · MA30',
  'ma-breakout': '均线突破 · 历史龙头',
  'string-yang': '串阳首阴',
  'pattern-scan': '形态篇四条件共振',
  'tail-scan': '尾盘强势股',
  'no-new-low': '七天横盘 · 全候选',
  'opening-large-bearish': '开盘过大阴',
  'macd-cyq-2015': '课程一 · MACD 与筹码涨停 20:15',
  'macd-next-0935': '课程一 · 次日状态 09:35',
  'macd-next-1400': '课程一 · 次日状态 14:00',
  'amp-20cm-1450': '课程二 · 20cm 高振幅 14:50',
  'yin-break-2015': '涨停次日放量大阴线突破 · 收盘首次突破最高价',
  'yin-live-0935': '涨停次日放量大阴线突破 · 盘中突破最高价 09:35',
  'yin-live-1400': '涨停次日放量大阴线突破 · 盘中突破最高价 14:00',
  'yin-variant-0935': '涨停次日放量大阴线突破 · 次日反包 09:35',
  'yin-variant-1400': '涨停次日放量大阴线突破 · 次日反包 14:00',
  'yin-variant-2015': '涨停次日放量大阴线突破 · 次日反包收盘',
  'yin-doji-2015': '涨停次日放量大阴线突破 · 突破后缩量十字星',
  'weekly-closed': '周线回撤 · 金叉周已收',
  'weekly-forming': '周线回撤 · 金叉周未收',
  'yin-pool': '涨停次日放量大阴线突破 · 当日新增待突破名单复算',
  'yin-first': '涨停次日放量大阴线突破 · 收盘首次突破最高价复算',
  'yin-variant': '涨停次日放量大阴线突破 · 次日反包复算',
  'yin-doji': '涨停次日放量大阴线突破 · 缩量十字星复算',
  'record-volume': '历史天量 · 成交量',
  'record-amount': '历史天量 · 成交额',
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
      .replace(/^[a-z][\w-]*$/, (x) => translate(x)) +
    (k.startsWith('完整 · ') ? ' · 完整' : k.startsWith('部分 · ') ? ' · 部分' : '')
  )
}
export function shade(v: Value) {
  if (v == null || !Number.isFinite(v)) return undefined
  const opacity = 0.06 + Math.min(0.24, Math.abs(v) * 2)
  return {
    backgroundColor:
      'rgba(' +
      (v < 0 ? '5, 141, 112' : v > 0 ? '216, 65, 66' : '90,111,151') +
      ', ' +
      opacity +
      ')',
  }
}
export function formatAxis(k: string, x: Value | string) {
  if (x == null) return '关闭'
  if (typeof x === 'string') return translate(x)
  if (['max_exposure', 'weight', 'participation', 'stop_loss'].includes(k))
    return Number((x * 100).toFixed(4)) + '%'
  return String(x)
}
