import { request } from './api'

export type Value = number | null
export type Mode = 'vectorbt' | 'rqalpha' | 'optimize'
export type Experiment = {
  run_id: string
  created_at: string
  start: string
  end: string
  operation: 'run' | 'optimize'
  engine: 'vectorbt' | 'rqalpha'
  title: string
  strategies: string[]
  entry: string | null
  status: string
  coverage: string
  signal_source?: string
  execution_status: string | null
  cohort: string
  top_k: number
  hold: Value
  selected: number
  signals: number
  signal_t1: Value
  t1_days: number
  t1_n: number
  total_return: Value
  max_drawdown: Value
  final_equity: Value
  trades: Value
  orders: Value
  fees: Value
  trials: Value
  stable: Value
  scored_folds: Value
  result_sha256: string
}
export type Strategy = {
  name: string
  title: string
  stages: string[]
  version: string
  signal_source?: string
  standard_scorecard?: boolean
}
export type Catalog = { strategies: Strategy[]; frameworks: Record<string, string | null> }
export type VersionMap = Record<
  string,
  {
    adapter: string
    signal: string[]
    scan_rules: string[]
    pk_rules: string[]
    mechanical_rules: string[]
  }
>
export type Params = {
  cohort: string
  top_k: number
  stages: string[]
  include_partial: boolean
  initial_cash?: number
  entry?: string
  hold?: number
  allocation?: string
  weight?: number
  max_exposure?: number
  stop_loss?: Value
  participation?: number
  slippage_bps?: number
  min_amount_yi?: Value
  min_sector_pct?: Value
  index_ma?: number
  commission_bps?: number
  minimum_fee?: number
}
export type Task = {
  input_by: string
  job: {
    engine: 'vectorbt' | 'rqalpha'
    operation: 'run' | 'optimize'
    strategies: string[]
    start: string
    end: string
    params: Params
    grid?: { train_days: number; test_days: number; axes: Record<string, Value[]> }
  }
}
export type Estimate = { n: number; days: number; mean: Value; ci: [number, number] | null }
export type Group = { key: string; title: string; count: number; metrics: Record<string, Estimate> }
export type Study = {
  groups: Group[]
  selected: Group
  contrasts: { title: string; metrics: Record<string, Estimate> }[]
  metrics: Record<string, string>
  pairs: Record<string, Record<string, Estimate>>
}
export type Equity = {
  day: string
  nav: Value
  cash: Value
  benchmark: Value
  drawdown: Value
  exposure: Value
}
export type Order = {
  order_id: number
  name: string | null
  code: string
  day: string
  strategy: string
  at: string
  side: string
  status: string
  qty: number
  filled: number
  reason: string | null
  price: Value
  cost: Value
  amount?: Value
  realized?: Value
  trigger?: string
  available_at: string
}
export type Validation = {
  effective_trials: number
  warnings: string[]
  sensitivity: Record<string, { value: Value | string; median: Value; n: number; total: number }[]>
  uncovered_tail_days: number | string[]
  folds: {
    train_start: string
    train_end: string
    test_start: string
    test_end: string
    selected: Value
    eligible_return: Value
    chosen_gap: string | null
    validation_status: Record<string, number>
  }[]
  trials: {
    params: Record<string, Value | string>
    trial: number
    valid_folds: number
    paired_folds?: Value
    oos_mean: Value
    oos_excess: Value
    inactive_axes: string[]
    equivalent_to: Value
  }[]
  stable_regions: { axis: string; low: number; high: number }[]
}
export type Coverage = {
  status: string
  verified_signals: number
  complete_signals: number
  partial_signals: number
  open_days: number
  unarchived: number
  batches: number
  verified_batches: number
  complete_batches: number
  data_gaps: number
  execution_gaps: number
  missing_filters: number
  pending_orders: number
  status_counts: Record<string, number>
  by_slot: {
    strategy: string
    day: string
    state: string
    stage: string
    verified: number
    candidates: Value
  }[]
  notes: string[]
  outcomes: Record<string, { valid: number; censored: number; unavailable: number }>
}
export type Metrics = {
  kind: 'signal' | 'portfolio'
  initial_cash: number
  benchmark_return: Value
  excess: Value
  annualized: Value
  win_rate: Value
  sharpe: Value
  sortino: Value
  calmar: Value
  payoff: Value
  profit_factor: Value
  avg_hold: Value
  round_trips: Value
  failure_rate: Value
  utilization: Value
  turnover: Value
  slippage: Value
  open_positions: number
  final_cash: Value
  max_losing_streak: Value
  months: { period: string; days: number; return: Value }[]
  warnings: string[]
}
export type Details = {
  summary: Experiment
  versions: VersionMap
  params: Params
  frameworks: Catalog['frameworks']
  code: { commit: string | null; dirty: boolean | null; source_sha256: string }
  input_sha256: string
  metrics: Metrics
  study: Study
  coverage: Coverage
  optimization: Validation | null
  equity: Equity[]
  orders: Order[]
  trades: Order[]
}
export type Difference = {
  runs: Experiment[]
  same_interval: boolean
  same_universe: boolean
  same_selected: boolean | null
  same_code: boolean
  same_inputs: boolean
  same_execution: boolean | null
  versions: VersionMap[]
  params: Params[]
  note: string
}

export type ScorecardBrief = {
  score_id: string
  date: string
  start: string
  created_at: string
  status: string
  today_status: string
  today_signals: Value
  signals: number
  visible_days: { volume: number; emotion: number; lead: number }
  count: number
  lookback: number
  standard: boolean
}
type ScoreIndex = { items: ScorecardBrief[]; invalid: string[] }

const validCount = (value: number) => Number.isSafeInteger(value) && value >= 0
const validDay = (value: string) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)
const scoreStates = ['complete', 'partial', 'missing_data', 'source_failed']

function validBrief(s: ScorecardBrief) {
  return (
    s != null &&
    validDay(s.date) &&
    validDay(s.start) &&
    s.start <= s.date &&
    typeof s.score_id === 'string' &&
    /^sc-\d{8}-[0-9a-f]{24}$/.test(s.score_id) &&
    s.date.replaceAll('-', '') === s.score_id.slice(3, 11) &&
    typeof s.created_at === 'string' &&
    Number.isFinite(Date.parse(s.created_at)) &&
    typeof s.standard === 'boolean' &&
    scoreStates.includes(s.status) &&
    scoreStates.includes(s.today_status) &&
    validCount(s.signals) &&
    (s.today_signals === null || (validCount(s.today_signals) && s.today_signals <= s.signals)) &&
    validCount(s.count) &&
    s.count > 0 &&
    validCount(s.lookback) &&
    s.lookback > 0 &&
    [s.visible_days?.volume, s.visible_days?.emotion, s.visible_days?.lead].every(
      (value) => validCount(value) && value <= s.lookback,
    )
  )
}

// 旧版服务可能把未知的 GET 改写为工作台 HTML，错误只在成绩卡内呈现。
async function scorecards() {
  const data = await request<ScoreIndex>('/backtest/scorecards?limit=30')
  if (
    !Array.isArray(data?.items) ||
    !Array.isArray(data.invalid) ||
    !data.invalid.every((key) => typeof key === 'string') ||
    !data.items.every(validBrief)
  ) {
    throw new Error('成绩目录格式异常')
  }
  return data
}

export const backtests = {
  scorecards,
  catalog: () => request<Catalog>('/backtest/strategies'),
  runs: () => request<{ runs: Experiment[]; unverified: string[] }>('/backtest/runs?limit=500'),
  detail: (id: string) => request<Details>('/backtest/runs/' + encodeURIComponent(id)),
  compare: (a: string, b: string) =>
    request<Difference>(
      '/backtest/compare?' +
        new URLSearchParams([
          ['runs', a],
          ['runs', b],
        ]),
    ),
  create: (data: Task) =>
    request<Experiment & { view_errors?: string[] }>('/backtest/runs', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
}

export function failure(e: Error) {
  try {
    const detail = JSON.parse(e.message.replace(/^API \d+: /, '')).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail))
      return (
        '请核对参数。' +
        detail
          .slice(0, 3)
          .map((issue) => issue.loc?.slice(1).join(' / '))
          .filter(Boolean)
          .join('、')
      )
  } catch {
    /* 本地服务离线时没有 HTTP 响应 */
  }
  return '未能核实响应。请检查本机回测服务，刷新实验记录后再试。'
}
