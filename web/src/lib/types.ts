/** 趋势主升观察池行（只读 [判断]；不含价位，与后端白名单 DTO 一致）。 */
export interface TrendLeaderRow {
  code: string
  name: string
  sw_l2: string
  first_limit_date: string
  entered_date: string
  last_seen_date: string
  days_in_pool: number
  status: 'active' | 'exited'
  exit_date: string | null
  exit_reason: string | null
  entry_trigger: string | null // 涨停 / 双创15%加速（事件，非价位）
  branch_concepts: string[]
  // 在池信号命中布尔；null = 该行还停在 Pass1（入池未维护）→「待维护」。
  // Record 而非固定键：advisory 信号落地后无需改类型即可多出 chip（数据驱动）。
  signal_hits: Record<string, boolean> | null
}

export interface DailyMarket {
  date: string
  sh_index_close: number | null
  sh_index_change_pct: number | null
  sz_index_close: number | null
  sz_index_change_pct: number | null
  total_amount: number | null
  advance_count: number | null
  decline_count: number | null
  sh_above_ma5w: boolean | null
  sz_above_ma5w: boolean | null
  chinext_above_ma5w: boolean | null
  star50_above_ma5w: boolean | null
  avg_price_above_ma5w: boolean | null
  limit_up_count: number | null
  limit_down_count: number | null
  seal_rate: number | null
  broken_rate: number | null
  highest_board: number | null
  continuous_board_counts: string | null
  premium_10cm: number | null
  premium_20cm: number | null
  premium_30cm: number | null
  premium_second_board: number | null
  northbound_net: number | null
  margin_balance: number | null
}

export interface CommandDocItem {
  command: string
  description: string
}

export interface CommandDocSectionItem extends CommandDocItem {
  target: string
}

export interface CommandDocSection {
  title: string
  items: CommandDocSectionItem[]
}

export interface CommandIndexPayload {
  generated_by: string
  summary: string
  daily_quickstart: CommandDocItem[]
  sections: CommandDocSection[]
}

export interface IngestHealthFailedInterface {
  interface_name: string | null
  interface_label?: string | null
  interface_note?: string | null
  failure_count: number | null
  unresolved_count: number | null
  consecutive_failure_days?: number | null
  days_since_last_success?: number | null
  last_success_biz_date?: string | null
  last_failure_biz_date?: string | null
}

export interface IngestHealthDailyFailure {
  biz_date: string
  error_count: number | null
}

export interface IngestHealthSummary {
  start_date: string
  end_date: string
  days: number
  stage?: string | null
  total_runs: number | null
  total_failures: number | null
  unresolved_failures: number | null
  failed_interface_count: number | null
  never_succeeded_count: number | null
  coverage?: {
    status: string
    expected: number
    verified: number
    issues: { date: string; interface: string; stage: string; reason: string }[]
  } | null
  failure_rate: number | null
  status_label?: '未核验' | '休市' | '未到时点' | '未执行' | '待披露' | '部分完成' | '采集失败' | '稳定' | '有波动' | '承压' | '需处理' | null
  status_reason?: string | null
  top_failed_interfaces: IngestHealthFailedInterface[]
  daily_failures: IngestHealthDailyFailure[]
}

export interface OperationsHealth {
  date: string
  checked_at: string
  jobs: { name: string; state: string; check: string; exit_code: number | null }[]
  steps: { name: string; exit_code: number }[]
  coverage: {
    status: string
    verified: number
    expected: number
    issues: { interface: string; stage: string; reason: string; hold: string | null; last_success?: string | null; success_date?: string | null; detail?: string }[]
  } | null
  repairs: { name: string; status: string; row_count: number; started_at: string }[]
  gate: string | null
}

export interface IngestDashboardHealthSummary {
  core: IngestHealthSummary
  extended: IngestHealthSummary
}

export type SectorTab = 'industry' | 'concept' | 'fund_flow'
export type SortOrder = 'gain' | 'loss'

export interface MarketSection<T> {
  data: T[]
}

export interface MarketIndexEntry {
  close: number | null
  change_pct: number | null
}

// daily_market.raw_data.moving_averages 的单条:沪深含 ma5/10/20/5w,创业板/科创50/平均股价仅 ma5w。
// 平均股价(通达信 880003)当日数值未落库,只持久化 ma5w + above_ma5w。
export interface MarketMaEntry {
  ma5?: number | null
  ma10?: number | null
  ma20?: number | null
  ma5w?: number | null
  above_ma5?: boolean | null
  above_ma10?: boolean | null
  above_ma20?: boolean | null
  above_ma5w?: boolean | null
}

export interface SectorSnapshotRow {
  name?: string | null
  sector_name?: string | null
  change_pct?: number | null
  pct_change?: number | null
  /** 当前归档字段，单位为亿元。 */
  net_inflow_billion?: number | null
  /** 旧版板块快照的同单位字段，单位为亿元。 */
  net_inflow?: number | null
}

export interface DailyInfoRow {
  ts_code?: string | null
  ts_name?: string | null
  market?: string | null
  amount?: number | null
  total_mv?: number | null
  tr?: number | null
  vol?: number | null
}

export interface LimitStepRow {
  ts_code?: string | null
  name?: string | null
  nums?: string | number | null
}

export interface StrongestSectorRow {
  ts_code?: string | null
  rank?: number | null
  name?: string | null
  up_nums?: number | null
  cons_nums?: number | null
  pct_chg?: number | null
  up_stat?: string | null
}

export interface SectorMoneyflowThsRow {
  ts_code?: string | null
  industry?: string | null
  name?: string | null
  net_amount?: number | null
  pct_change?: number | null
  lead_stock?: string | null
}

export interface SectorMoneyflowDcRow {
  ts_code?: string | null
  name?: string | null
  content_type?: string | null
  net_amount?: number | null
  net_amount_yi?: number | null
  pct_change?: number | null
  buy_sm_amount_stock?: string | null
}

export interface MarketMoneyflowDcRow {
  net_amount?: number | null
  net_amount_rate?: number | null
  buy_elg_amount?: number | null
  buy_lg_amount?: number | null
}

export interface MarketMoneyflowSummary {
  netAmountYi: number | null
  netAmountRate: number | null
  superLargeYi: number | null
  largeYi: number | null
}

export interface BoardCountItem {
  board: number
  count: number
  stocks: string[]
}

export interface MarketFullData extends DailyMarket {
  daily_leaders_readiness?: {
    date: string
    state: 'ready' | 'blocked' | 'archive_gap' | 'unverified'
    latest: string | null
    source?: string
    reason?: string
    attempts?: number
  }
  available: boolean
  indices?: Record<string, MarketIndexEntry>
  moving_averages?: Record<string, MarketMaEntry>
  sector_industry?: SectorIndustryPrefill
  sector_concept?: SectorIndustryPrefill
  sector_fund_flow?: MarketSection<SectorSnapshotRow>
  sector_moneyflow_ths?: MarketSection<SectorMoneyflowThsRow>
  sector_moneyflow_dc?: MarketSection<SectorMoneyflowDcRow>
  market_moneyflow_dc?: MarketSection<MarketMoneyflowDcRow>
  daily_info?: MarketSection<DailyInfoRow>
  limit_step?: MarketSection<LimitStepRow>
  limit_cpt_list?: MarketSection<StrongestSectorRow>
  etf_flow?: EtfFlowRow[] | null
}

export interface EtfFlowRow {
  code?: string
  name?: string
  as_of_date: string | null
  prev_date: string | null
  is_lagged: boolean | null
  date_label: string
  shares_change_billion?: number | null
}

export interface MarketHistoryItem {
  date: string
  sh_index_close: number | null
  sh_index_change_pct: number | null
  sz_index_close: number | null
  sz_index_change_pct: number | null
  total_amount: number | null
  advance_count: number | null
  decline_count: number | null
  limit_up_count: number | null
  limit_down_count: number | null
  seal_rate: number | null
  broken_rate: number | null
  highest_board: number | null
  premium_10cm: number | null
  premium_20cm: number | null
  premium_30cm: number | null
  premium_second_board: number | null
  // 北向净额已下线（口径存疑）：/market/history 不再返回该字段（DailyMarket 全行仍保留列）。
}

export interface MarketChartItem extends MarketHistoryItem {
  date_short: string
}

// ── 成交额板块集中度趋势（盘面概览图表） ──
export interface ConcentrationSeriesPoint {
  date: string
  date_short: string
  cr3: number
  total_amount_billion: number
  market_share_pct: number | null
  sectors: Record<string, number>
}

export interface ConcentrationRotationNew {
  name: string
  industry: string
  change_pct: number | null
}

export interface ConcentrationSnapshot {
  date: string
  retention: { name: string; streak: number }[]
  rotation: { new: ConcentrationRotationNew[]; dropped: { name: string }[] }
}

export interface ConcentrationTrendPayload {
  requested_days: number
  series: ConcentrationSeriesPoint[]
  sector_keys: string[]
  snapshot: ConcentrationSnapshot | null
}

// 成交额前50 板块区间涨幅排名（5/10/20 日三档独立排名，供复盘使用）。
// 板块按板块内涨幅最大个股降序、平手比次大；全客观区间涨幅，不含价位目标。
export interface SectorGainStock {
  name: string
  code: string | null // 后端 universe 个别脏行可能缺 code（返 null）；前端列表 key 已 fallback 到 name
  gain: number
}

export interface SectorGainRow {
  industry: string
  max_gain: number | null
  stocks: SectorGainStock[]
}

export interface SectorGainPeriods {
  '5d': SectorGainRow[]
  '10d': SectorGainRow[]
  '20d': SectorGainRow[]
}

export interface SectorGainRankingPayload {
  date: string
  rankings: SectorGainPeriods            // 申万二级板块榜
  concept_rankings?: SectorGainPeriods   // 同花顺概念题材榜（多标签；旧记录可能缺）
}

// 申万二级每日趋势标签：读取 sector_crowding_daily 原始事实后按目标日现算。
export interface SectorResonanceEvidence {
  date: string
  close: number
  prior_close_high: number
  amount_billion: number
  prior_amount_high_billion: number
}

export interface SectorLabelItem {
  code: string
  name: string
  present_on_target: boolean
  close: number | null
  amount_billion: number | null
  half_year_ma: number | null
  above_half_year_ma: boolean | null
  year_ma: number | null
  above_year_ma: boolean | null
  recent_price_volume_resonance: boolean | null
  last_resonance: SectorResonanceEvidence | null
  resonance_age_snapshot_days: number | null
}

export interface SectorLabelsPayload {
  date: string
  available: boolean
  status: 'success' | 'partial' | 'missing_snapshot' | 'missing_l2'
  definitions: {
    half_year_ma_window: number
    year_ma_window: number
    resonance_lookback_days: number
    resonance_breakout_window: number
    resonance_rule: string
    window_unit: 'trading_snapshot_days'
  }
  summary: {
    total_l2: number
    missing_l2_count: number
    above_half_year_ma: number
    above_year_ma: number
    recent_resonance: number
    year_and_resonance: number
    half_year_ma_insufficient: number
    year_ma_insufficient: number
    resonance_insufficient: number
  }
  items: SectorLabelItem[]
}

// 两融余额与指数联动性（复盘「1.大盘」）：背离/水位趋势/领先滞后/同步相关四维。
export interface MicPairing {
  pair_key: string
  margin_key: string        // total / sse / szse
  index_code: string
  index_name: string
  group: string             // broad / cross
  margin_label?: string     // cross 口径中文标签（沪市两融/深市两融）
}
export interface MicLag {
  best_lag: number | null
  best_corr: number | null
  relation: string          // 两融领先/两融滞后/同步/样本不足
}
export interface MicSyncCell { corr: number | null; label: string }
export interface MicDivergence {
  index_cum: number | null
  margin_cum: number | null
  diverged: boolean
  type: string              // 涨指两融降/跌指两融升/无背离/日期缺口/样本不足/无法评估
  magnitude: number | null
}
export interface MicBalance {
  latest_yi: number | null
  dod_pct: number | null
  pctile_20d: number | null
  up_streak: number
  down_streak: number
  ma20: number | null
  vs_ma20: number | null
}
export interface MicBalanceHistory {
  available: boolean
  status: 'complete' | 'partial' | 'missing_data'
  days: number
  covered: number
  scope: string | null
  series: Array<{
    trade_date: string
    snapshot_date?: string | null
    total_yi: number | null
    sse_yi: number | null
    szse_yi: number | null
  }>
}
export interface MarginIndexCorrelationPayload {
  date: string
  available: boolean
  status?: string
  balance_history?: MicBalanceHistory
  data_trade_date?: string
  windows?: number[]
  indices?: MicPairing[]
  base_index?: string
  lag?: Record<string, MicLag>
  sync_corr?: Record<string, Record<string, MicSyncCell>>      // {pair_key: {window: cell}}
  divergence?: Record<string, Record<string, MicDivergence>>   // {pair_key: {window: div}}
  balance?: Record<string, MicBalance>                         // {total/sse/szse: balance}
  meta?: {
    source?: string
    market_scope?: string
    analysis_trade_date?: string
    stale?: boolean
    divergence_windows?: number[]
  }
}

export interface MainThemeItem {
  date?: string
  theme_name: string
  phase?: string | null
  duration_days?: number | null
  key_stocks?: string[] | string | null
  note?: string | null
  status?: string | null
}

export interface TeacherNoteAttachment {
  url?: string | null
  file_path?: string | null
  file_type?: string | null
  description?: string | null
}

export interface TeacherNote {
  id: number
  teacher_id: number
  teacher_name?: string
  date: string
  title: string
  core_view: string | null
  tags: string | null
  sectors: string | null
  key_points?: string | null
  position_advice?: string | null
  avoid?: string | null
  raw_content?: string | null
  /** 列表端点剔除 raw_content 后，用该布尔标记是否存在全文（展开时再按需拉取） */
  has_raw_content?: boolean
  /** 列表端点提供的 raw_content 前 200 字摘要，供列表页预览（详情端点不含此字段） */
  raw_content_preview?: string | null
  attachments?: TeacherNoteAttachment[]
  created_at: string
}

export interface TeacherRecord {
  id: number
  name: string
  platform?: string | null
}

export interface TeacherTimelineItem extends TeacherNote {
  platform?: string | null
}

export interface CalendarEvent {
  id: number
  date: string
  event: string
  impact: string | null
  category: string | null
  country?: string | null
  time?: string | null
}

export interface Holding {
  id: number
  stock_code: string
  stock_name: string
  entry_price: number | null
  current_price: number | null
  stop_loss?: number | null
  target_price?: number | null
  position_ratio?: number | null
  prefill_pnl_pct?: number | null
  shares: number | null
  status: string
  sector?: string | null
  entry_reason?: string | null
  note?: string | null
}

export interface HoldingSignalPriceSnapshot {
  entry_price: number | null
  current_price: number | null
  pnl_pct: number | null
  up_limit: number | null
  down_limit: number | null
  pre_close: number | null
}

export interface HoldingTechnicalSignals {
  ma5: number | null
  ma10: number | null
  ma20: number | null
  above_ma5: boolean | null
  above_ma10: boolean | null
  above_ma20: boolean | null
  volume_vs_ma5: '以上' | '以下' | null
  turnover_rate: number | null
  turnover_status: '活跃' | '正常' | '偏低' | null
  sector_change_pct: number | null
}

export interface HoldingThemeSignals {
  is_main_theme: boolean | null
  main_theme_name: string | null
  is_strongest_sector: boolean | null
  strongest_sector_name: string | null
  sector_flow_confirmed: boolean | null
  sector_flow_source: 'ths' | 'dc' | null
}

export interface HoldingEventSignals {
  has_recent_announcement: boolean
  recent_announcements: Array<{
    ann_date: string | null
    title: string | null
  }>
  has_disclosure_plan: boolean
  disclosure_dates: Array<{
    ann_date: string | null
    report_end: string | null
  }>
  is_st: boolean | null
  share_float_upcoming: Array<{
    ann_date?: string | null
    float_date?: string | null
    shares?: number | null
  }>
}

export interface HoldingRiskFlag {
  level: 'high' | 'medium' | 'low'
  label: string
  reason: string
}

export interface HoldingTaskItem {
  id?: number
  trade_date: string
  stock_code: string
  stock_name?: string | null
  action_plan: string
  source?: string | null
  status?: 'open' | 'done' | 'ignored' | null
}

export interface HoldingTaskUpdateInput {
  status?: 'open' | 'done' | 'ignored'
  action_plan?: string
}

export interface HoldingInfoSignals {
  investor_qa: Array<{ question?: string; answer?: string; date?: string }>
  research_reports: Array<{ institution?: string; rating?: string; target_price?: number; date?: string }>
  news: Array<{ title?: string; time?: string }>
}

export interface HoldingSignalItem {
  stock_code: string
  stock_name: string
  sector?: string | null
  price_snapshot: HoldingSignalPriceSnapshot
  technical_signals: HoldingTechnicalSignals
  theme_signals: HoldingThemeSignals
  event_signals: HoldingEventSignals
  info_signals?: HoldingInfoSignals
  latest_task?: HoldingTaskItem | null
  risk_flags: HoldingRiskFlag[]
}

export interface HoldingSignalsPayload {
  date: string
  items: HoldingSignalItem[]
}

export interface HoldingCreateInput {
  stock_code: string
  stock_name: string
  entry_price?: number
  shares?: number
  sector?: string
  stop_loss?: number
  target_price?: number
  position_ratio?: number
  entry_reason?: string
  note?: string
}

export interface HoldingUpdateInput {
  stop_loss?: number | null
  target_price?: number | null
  position_ratio?: number | null
  entry_reason?: string | null
  note?: string | null
}

export interface WatchlistItem {
  id: number
  stock_code: string
  stock_name: string
  tier: string
  sector: string | null
  add_reason: string | null
  status: string
  add_date?: string | null
  trigger_condition?: string | null
  entry_condition?: string | null
  role?: string | null
  note?: string | null
}

export interface WatchlistCreateInput {
  stock_code: string
  stock_name: string
  tier?: string
  sector?: string
  add_date?: string
  add_reason?: string
  trigger_condition?: string
  entry_condition?: string
  role?: string
  note?: string
}

/** 异动监管 API：Type1/2 来自 stock_regulatory_monitor；Type3 来自 stk_alert（重点监控） */
export interface RegulatoryMonitorRecord {
  id: number
  ts_code: string
  name: string
  regulatory_type: number
  risk_level: number
  reason: string
  publish_date: string
  source: string
  risk_score: number | null
  detail_json: string | Record<string, unknown> | null
  created_at?: string | null
  updated_at?: string | null
  /** regulatory_type=3 时有值：监控期起止（YYYY-MM-DD） */
  monitor_start_date?: string | null
  monitor_end_date?: string | null
  alert_type?: string | null
}

export interface PrefillData {
  date: string
  market: DailyMarket | null
  prev_market: DailyMarket | null
  avg_5d_amount: number | null
  avg_20d_amount: number | null
  teacher_notes: TeacherNote[]
  emotion_cycle: unknown
  main_themes: MainThemeItem[]
  holdings: Holding[]
  calendar_events: CalendarEvent[]
}

export type ReviewStepKey =
  | 'step1_market'
  | 'step2_sectors'
  | 'step3_emotion'
  | 'step4_style'
  | 'step5_leaders'
  | 'step6_nodes'
  | 'step7_positions'
  | 'step8_plan'

export type ReviewStepValue = Record<string, unknown>
export type ReviewFormData = Partial<Record<ReviewStepKey, ReviewStepValue>>

export type TrinityFactorCode =
  | 'market_node'
  | 'sector_rhythm'
  | 'style_regime'
  | 'leader_signal'

export interface TrinityFactorScore {
  factor_code: TrinityFactorCode
  model_scores?: Record<string, number>
  normalized_scores?: Record<string, number>
  evidence_quality?: number
  critical_missing?: boolean
  total_score?: number
  evidence_refs?: string[]
  counter_evidence_refs?: string[]
  t1_check_ids?: string[]
  reason?: string
}

export interface TrinitySectorScore {
  sector_key: string
  model_scores?: Record<string, number>
  normalized_scores?: Record<string, number>
  total_score: number
  tier: 'priority' | 'watch' | 'deprioritized'
  candidate_tier?: 'core'
  evidence_refs?: string[]
  counter_evidence_refs?: string[]
  t1_check_ids?: string[]
  reason?: string
}

export interface TrinitySystemRecommendation {
  primary: TrinityFactorScore | null
  supporting: TrinityFactorScore[]
  confidence?: 'high' | 'medium' | 'rule_only' | null
  undetermined_reason?: string | null
  recommendation_source: 'llm_program_recompute' | 'rule_fallback'
  failure_reason?: string | null
  sector_scores?: TrinitySectorScore[] | null
  sector_fallback?: string[]
  notice: string
  judgement_label?: '[判断]'
}

export interface TrinityFactorScoreRun {
  score_run_id: string
  trade_date: string
  retry_of_run_id?: string | null
  status: string
  cache_hit: boolean
  is_cacheable: boolean
  factor_scores: TrinityFactorScore[] | null
  sector_scores: TrinitySectorScore[] | null
  system_recommendation: TrinitySystemRecommendation
  rule_gate: Record<string, unknown>
  diagnostics: Record<string, unknown>
  provider: string
  requested_model: string
  prompt_versions: Record<string, string>
  schema_version: string
  ruleset_version: string
  created_at?: string | null
}

export interface ReviewFactorDecision {
  score_run_id: string
  status: 'accepted' | 'overridden' | 'undetermined'
  primary_factor?: TrinityFactorCode | null
  supporting_factors?: TrinityFactorCode[]
  override_reason?: string | null
  confirmed_at?: string
  input_by: string
}

export interface ReviewFactorEvaluation {
  evaluation_id: string
  score_run_id: string
  source_review_date: string
  evaluation_trade_date: string
  rule_top_code?: TrinityFactorCode | null
  llm_top_code?: TrinityFactorCode | null
  system_top_code?: TrinityFactorCode | null
  human_top_code?: TrinityFactorCode | null
  system_outcome: 'hit' | 'partial' | 'miss' | 'missing_data' | 'not_applicable'
  confirmed_outcome?: 'hit' | 'partial' | 'miss' | 'missing_data' | 'not_applicable' | null
  actual_evidence_json: Record<string, unknown>
  evaluation_note?: string | null
  input_by?: string
}

export interface ReviewFactorMetrics {
  days: number
  runs: number
  [key: string]: unknown
}

export interface ReviewEmotionCycle {
  date?: string
  phase?: string | null
  sub_cycle?: number | null
  strength_trend?: string | null
  confidence?: string | null
}

export interface ReviewPrevReview {
  date?: string
  step4_style?: string | null
}

export interface IndustryInfoItem {
  id?: number
  sector_name?: string | null
  date?: string | null
  title?: string | null
  content?: string | null
  info_type?: string | null
  confidence?: string | null
  timeliness?: string | null
  source?: string | null
}

export interface IndustryInfoCreateInput {
  date?: string
  sector_name: string
  info_type?: string
  content: string
  source?: string
  confidence?: string
  timeliness?: string
}

export interface TradeRecord {
  id: number
  trade_date?: string | null
  stock_code?: string | null
  stock_name?: string | null
  action?: string | null
  price?: number | null
  shares?: number | null
  note?: string | null
}

export interface TradeCreateInput {
  trade_date?: string
  stock_code?: string
  stock_name?: string
  action?: string
  price?: number
  shares?: number
  note?: string
}

export interface TeacherNoteCreateInput {
  teacher_id?: number
  teacher_name?: string
  title: string
  date: string
  core_view?: string
  raw_content?: string
  tags?: string[] | string
  sectors?: string[] | string
  key_points?: string[] | string
  position_advice?: string
  avoid?: string
  source_type?: string
  input_by?: string
}

export interface CalendarEventCreateInput {
  date: string
  event: string
  impact?: string
  category?: string
  country?: string
  time?: string
}

export interface PostMarketPayload {
  available: boolean
  t1_feedback_dates?: { source_trade_date: string; outcome_trade_date: string }
  [key: string]: unknown
}

export interface StyleFactorSeriesItem {
  date?: string
  metric?: string
  value?: number | null
  premium_first_open?: number | null
  premium_first_open_basis?: 'legacy_unsplit' | 'opened_only' | 'unverified'
  premium_first_open_count?: number | null
  premium_first_open_partial?: boolean
  premium_first_open_break_before?: boolean
  [key: string]: string | number | boolean | null | undefined
}

export interface SearchEntityItem {
  id?: number | string
  title?: string | null
  date?: string | null
  teacher_name?: string | null
  sector_name?: string | null
  event?: string | null
  core_view?: string | null
  content?: string | null
}

export type UnifiedSearchResult = Record<string, SearchEntityItem[]>

export interface IngestInterfaceRecord {
  interface_name: string
  provider_method?: string | null
  stage?: string | null
  stage_label?: string | null
  notes?: string | null
  enabled_by_default?: boolean | null
  enabled_by_default_label?: string | null
  params_policy?: string | null
  interface_label?: string | null
}

export interface IngestRunRecord {
  run_id: string
  interface_name?: string | null
  interface_label?: string | null
  interface_note?: string | null
  provider?: string | null
  provider_label?: string | null
  stage?: string | null
  stage_label?: string | null
  status?: string | null
  status_label?: string | null
  row_count?: number | null
  notes?: string | null
  started_at?: string | null
  finished_at?: string | null
  duration_ms?: number | null
}

export interface IngestErrorRecord {
  id: number | string
  run_id?: string | null
  interface_name?: string | null
  interface_label?: string | null
  interface_note?: string | null
  stage?: string | null
  stage_label?: string | null
  error_type?: string | null
  error_type_label?: string | null
  error_message?: string | null
  retryable?: number | null
  retryable_label?: string | null
  restriction_label?: string | null
  restriction_reason?: string | null
  action_hint?: string | null
}

export interface IngestInspectRecord {
  date?: string
  interface_name?: string | null
  run_count?: number
  error_count?: number
  runs?: IngestRunRecord[]
  errors?: IngestErrorRecord[]
}

export interface IngestRetryGroup {
  interface_name?: string | null
  interface_label?: string | null
  interface_note?: string | null
  biz_date?: string | null
  stage?: string | null
  stage_label?: string | null
  error_count?: number | null
}

export interface IngestRetrySummary {
  interface_name?: string | null
  retryable_count?: number
  groups?: IngestRetryGroup[]
}

export interface IngestReconcileInput {
  stale_minutes?: number
}

export interface IngestReconcileRun {
  run_id?: string | null
  interface_name?: string | null
  biz_date?: string | null
  stage?: string | null
  started_at?: string | null
  finished_at?: string | null
}

export interface IngestReconcileResult {
  stale_minutes: number
  reconciled_count?: number
  runs?: IngestReconcileRun[]
}

export interface IngestRetryRunInput {
  limit?: number
  input_by?: string
}

export interface IngestRetryRunResult {
  requested_groups?: number
  attempted_groups?: number
  resolved_errors?: number
  runs?: IngestRunRecord[]
}

export interface IngestRunStageInput {
  stage: string
  date: string
  input_by?: string
}

export interface IngestRunStageResult {
  stage: string
  stage_label?: string | null
  recorded_runs?: number
}

export interface IngestRunInterfaceInput {
  name: string
  date: string
  input_by?: string
}

export interface IngestRunInterfaceResult {
  name: string
  run: IngestRunRecord
}

export interface KnowledgeAssetRecord {
  asset_id: string
  asset_type?: string | null
  title?: string | null
  content?: string | null
  source?: string | null
  tags?: string[] | string | null
  created_at?: string | null
}

export interface KnowledgeAssetCreateInput {
  asset_type: string
  title: string
  content: string
  source?: string
  tags?: string[]
}

export interface KnowledgeDraftInput {
  trade_date?: string
  input_by?: string
}

export interface KnowledgeDraftResult {
  observation?: {
    observation_id?: string
    source_type?: string
  }
  draft: {
    draft_id?: string
    trade_date?: string
  }
  /** 从老师笔记生成草稿时返回，替代 asset */
  teacher_note?: Record<string, unknown>
}

export interface SectorIndustryPrefill {
  data?: SectorSnapshotRow[]
  bottom?: SectorSnapshotRow[]
}

export interface SectorRhythmCoverage {
  as_of: string
  expected: number
  observed: number
  missing_dates?: string[]
  calendar_issue?: string | null
  today_status: 'covered' | 'empty' | 'unavailable'
}

export interface RhythmWindowEvidence {
  status?: 'complete' | 'partial'
  ranking_status?: string
  ranking_source?: string | null
  missing_close_dates?: string[]
  start_close?: number | null
  end_close?: number | null
  reason?: string | null
  source?: string | null
  ts_code?: string | null
  start_date?: string | null
  end_date?: string | null
  observed_closes?: number
  expected_closes?: number
  ranked_dates?: string[]
  ranking_missing_dates?: string[]
}

export interface SectorRhythmMetrics {
  period_return_5d_pct?: number | null
  period_return_10d_pct?: number | null
  top30_sum_5d_pct?: number | null
  top30_sum_10d_pct?: number | null
  top30_days_5d?: number | null
  top30_days_10d?: number | null
  ranking_covered_days_5d?: number | null
  ranking_covered_days_10d?: number | null
  rhythm_window_evidence?: Partial<Record<'5d' | '10d', RhythmWindowEvidence>> & { schema?: string }
  cumulative_pct_5d?: number | null
  cumulative_pct_10d?: number | null
}

export interface SectorRhythmItem extends SectorRhythmMetrics {
  name?: string | null
  phase?: string | null
  change_today?: number | null
  rank_today?: number | null
  confidence?: string | null
  consecutive_in_top30?: number | null
  signals?: { consecutive_is_lower_bound?: boolean }
  top_stock_today?: string | null
}

export interface StyleFactorCapPreference {
  relative?: string | null
  csi300_chg?: number | null
  csi1000_chg?: number | null
  spread?: number | null
}

export interface StyleFactorBoardPreference {
  dominant_type?: string | null
  pct_10cm?: number | null
  pct_20cm?: number | null
  pct_30cm?: number | null
}

export interface StyleFactorPremiumSnapshotItem {
  premium_median?: number | null
}

export interface StyleFactorPremiumTrend {
  direction?: string | null
  first_board_median_5d?: Array<string | number>
  /** 与 first_board_median_5d 等长对齐的溢价实现日（most-recent-first）；前端展示时配合反转为旧→新。 */
  dates?: string[]
}

export interface ReviewStyleFactors {
  cap_preference?: StyleFactorCapPreference
  board_preference?: StyleFactorBoardPreference
  premium_snapshot?: Record<string, StyleFactorPremiumSnapshotItem>
  premium_trend?: StyleFactorPremiumTrend
  switch_signals?: string[]
}

export interface ReviewPrefillMarket extends Omit<MarketFullData, 'sector_industry'> {
  style_factors?: ReviewStyleFactors
  sector_industry?: SectorIndustryPrefill
  sector_rhythm_industry?: SectorRhythmItem[]
  sector_rhythm_concept?: SectorRhythmItem[]
  sector_rhythm_coverage?: Partial<Record<'industry' | 'concept', SectorRhythmCoverage>>
}

export interface ResearchCoverageRow {
  stock_code: string
  stock_name: string
  report_count: number
  // 「当日」面板对高信号 Top 标的的富化字段（后端 build_coverage_panel 产出，全 optional）。
  // 老数据 / 范围 tab 只有上面 3 个基础键 → 前端降级为纯药丸。
  expanded?: boolean
  rating_direction?: string  // 首次覆盖 / 上调 / 下调 / 维持
  viewpoint?: string         // 研报标题（后端已过红线）
}

export interface ResearchCoverageIndustryRow {
  industry: string       // 申万一级行业名；缺成分 → "未分类"
  stock_count: number    // 该行业在当前聚合结果（当日 / 近 N 日 Top-limit）内的覆盖股票数
  report_count: number   // 该行业总研报篇数（同上范围）
}

export interface ReviewMarketSignals {
  moneyflow_summary: {
    net_amount_yi: number | null
    net_amount_rate: number | null
    super_large_yi: number | null
    large_yi: number | null
  } | null
  market_structure_rows: Array<{
    name: string
    amount: string | number | null
    volume: string | number | null
    pe: number | null
    turnover_rate: number | null
    com_count: number | null
  }>
  research_coverage_top?: ResearchCoverageRow[]
  research_coverage_industry?: ResearchCoverageIndustryRow[]
}

export interface ReviewSectorSignals {
  strongest_rows: Array<{
    rank: number | null
    name: string
    up_nums: number | null
    cons_nums: number | null
    pct_chg: number | null
    up_stat: string | null
  }>
  industry_moneyflow_rows: Array<{
    name: string
    net_amount_yi: number | null
    pct_change: number | null
    lead_stock: string | null
  }>
  concept_moneyflow_rows: Array<{
    name: string
    net_amount_yi: number | null
    pct_change: number | null
    lead_stock: string | null
  }>
  projection_candidates?: ReviewProjectionCandidate[]
}

export interface ReviewProjectionCandidate {
  sector_key?: string
  sector_name: string
  sector_type?: 'industry' | 'concept'
  candidate_tier?: 'core' | 'watch' | 'context'
  data_status?: 'ok' | 'source_ok_empty' | 'missing' | 'source_failed' | 'rule_filtered_empty'
  rank_reason?: string
  source_tags: string[]
  facts: SectorRhythmMetrics & {
    phase_hint?: string | null
    duration_days?: number | null
    pct_chg?: number | null
    limit_up_count?: number | null
    emotion_leader?: string | null
    capacity_leader?: string | null
    lead_stock?: string | null
    net_amount_yi?: number | null
    teacher_note_refs?: Array<{
      note_id?: number | null
      teacher_name?: string | null
      title?: string | null
    }>
  }
  key_stocks?: string[]
  evidence_text?: string | null
  evidence_items?: Array<{
    evidence_id: string
    trade_date?: string
    source?: string
    source_status?: string
    category?: string
    objective?: boolean
    text?: string
    layer?: string
    kind?: 'fact' | 'judgement' | 'context' | string
    polarity?: 'support' | 'counter' | 'context' | string
    content?: unknown
  }>
}

export interface ReviewSectorProjection {
  sector_key?: string
  sector_name?: string
  sector_type?: string
  big_cycle_stage?: string
  connection_bias?: string
  market_fit?: string
  role_expectation?: string
  return_flow_view?: string
  fully_priced_risk?: string
  key_stocks?: string[]
  supporting_facts?: string[]
  logic_aesthetic?: string
  judgement_notes?: string
}

export interface ReviewNextDayFocus {
  sector_name?: string
  key_stocks?: string[]
  focus_reason?: string
}

/** /api/review/{date}/prefill 中的 `cognitions_by_step` 白名单字段（与后端
 * `scripts/api/routes/review.py::_COGNITION_FIELD_WHITELIST` 对齐）。 */
export interface CognitionSummary {
  cognition_id: string
  title: string
  category: string
  sub_category: string | null
  evidence_level: string
  confidence: number
  instance_count: number
  validated_count: number
  invalidated_count: number
  pattern: string | null
  conflict_group: string | null
  tags: string[] | null
}

/** 后端 `GET /api/review/{date}/prefill` 保证 8 个 `ReviewStepKey` 总是齐全，
 * 空步骤返回 `[]` 而非省略键；因此此处**不使用** `Partial`。 */
export type CognitionsByStep = Record<ReviewStepKey, CognitionSummary[]>

export interface ReviewEmotionSignals {
  ladder_rows: Array<{
    name: string
    nums: number | string | null
  }>
}

export interface ReviewPrefillSignals {
  market: ReviewMarketSignals
  sectors: ReviewSectorSignals
  emotion: ReviewEmotionSignals
}

export type ReviewHolding = Omit<Holding, 'id' | 'status'> & Partial<Pick<Holding, 'id' | 'status'>>

export interface ReviewPrefillData extends Omit<PrefillData, 'market' | 'main_themes' | 'emotion_cycle' | 'holdings'> {
  holdings: ReviewHolding[]
  holdings_source?: 'post_market' | 'quote_snapshot' | 'no_rows' | 'missing'
  market: ReviewPrefillMarket | null
  emotion_cycle?: ReviewEmotionCycle | null
  main_themes: MainThemeItem[]
  prev_review?: ReviewPrevReview | null
  industry_info?: IndustryInfoItem[]
  review_signals?: ReviewPrefillSignals
  holding_signals?: HoldingSignalsPayload
  is_trading_day?: boolean
  prev_trade_date?: string
  step5_leaders?: {
    top_leaders: Array<{
      stock: string
      stock_code?: string
      sector: string
      attribute_type: string
      attribute: string
      clarity: string
      position: string
      is_new: boolean
      is_prefilled: boolean
    }>
  } | null
  /** 各步骤的相关底层认知（仅 `status=active`），按 confidence/instance_count/updated_at/cognition_id
   * 排序并截取前 5 条；字段白名单见 `CognitionSummary`。 */
  cognitions_by_step?: CognitionsByStep
}

export interface ReviewRecord extends Partial<Record<ReviewStepKey, string | ReviewStepValue>> {
  exists: boolean
  ok?: boolean
}

export interface PlanFactCheck {
  check_type: string
  label?: string
  params?: Record<string, string | number>
  priority?: number | string
  result?: string
  evidence_json?: unknown
}

export interface PlanJudgementCheck {
  label: string
  notes?: string
}

export interface PlanWatchItem {
  subject_type?: string
  subject_code?: string
  subject_name?: string
  reason?: string
  priority?: number | string
  fact_checks?: PlanFactCheck[]
  judgement_checks?: PlanJudgementCheck[]
  trigger_conditions?: string[]
  invalidations?: string[]
}

export interface PlanMarketView {
  bias?: string
}

export interface PlanSectorView {
  main_themes?: string[]
}

export interface PlanDraftRecord {
  draft_version?: string
  draft_id: string
  trade_date: string
  title?: string
  summary?: string
  market_view_json?: string
  sector_view_json?: string
  stock_focus_json?: string
  watch_items_json?: string
  fact_check_candidates_json?: string
  judgement_check_candidates_json?: string
  status?: string
}

export interface PlanRecord {
  plan_id: string
  trade_date: string
  title?: string
  market_bias?: string
  status?: string
  watch_items_json?: string
}

export interface PlanFactCheckResult extends PlanFactCheck {
  result: string
}

export interface PlanDiagnosticsItem {
  subject_code?: string
  subject_name?: string
  data_ready?: boolean
  fact_check_results?: PlanFactCheckResult[]
  judgement_checks?: Array<PlanJudgementCheck | string>
  missing_dependencies?: string[]
  unsupported_checks?: string[]
}

export interface PlanDiagnosticsRecord {
  plan_id: string
  trade_date: string
  watch_item_count: number
  fact_check_count: number
  judgement_check_count: number
  data_ready_count: number
  missing_data_count: number
  unsupported_check_count: number
  summary_json?: unknown
  items_json?: PlanDiagnosticsItem[]
  generated_at?: string
}

export interface PlanReviewRecord {
  review_id?: string
  plan_id: string
}

export interface ReviewToDraftResult {
  review_date: string
  trade_date: string
  observation?: PlanObservationRecord
  draft: PlanDraftRecord
}

export interface PlanObservationRecord {
  observation_id: string
  title?: string
  source_type?: string
  judgements_json?: string
}

export interface PlanObservationUpdateInput {
  title?: string
  judgements?: string[]
  input_by?: string
}

export interface PlanDraftCreateInput {
  trade_date: string
  market_facts?: PlanMarketView
  sector_facts?: PlanSectorView
  stock_facts?: Array<Partial<PlanWatchItem>>
  judgements?: string[]
  input_by?: string
}

export interface PlanDraftUpdateInput {
  expected_version?: string
  summary?: string
  watch_items?: PlanWatchItem[]
  fact_check_candidates?: PlanFactCheck[]
  judgement_check_candidates?: PlanJudgementCheck[]
  input_by?: string
}

export interface PlanConfirmInput {
  expected_version?: string
  trade_date: string
  input_by?: string
}

export interface PlanUpdateInput {
  title?: string
  market_bias?: string
  watch_items?: PlanWatchItem[]
  input_by?: string
}

export interface PlanReviewInput {
  trade_date?: string
  outcome_summary?: string
  input_by?: string
}

// 大盘择时观察（market-timing 盘面概览面板）
export interface MarketTimingSignal {
  index_code: string
  index_name: string
  // 当日收盘/涨跌幅：daily_market 未采集的指数（中证2000/平均股价）由 market_timing 末根 bar 提供
  close: number | null
  change_pct: number | null
  swing_pivot_date: string | null
  swing_pivot_type: string | null
  swing_pivot_price: number | null
  fib_day_count: number | null
  fib_hit: number | null
  fib_near: number | null
  fractal_status: string
  fractal_low_date: string | null
  fractal_low_price: number | null
  fractal_confirm_date: string | null
}

export interface MarketTimingContext {
  market_amount_yi: number | null
  amount_pctile_20d: number | null
  advance: number | null
  decline: number | null
  limit_down_count: number | null
  limit_down_fact?: TimingLimitDownFact
  recorded_limit_down?: TimingLimitDownFact
}

interface TimingLimitDownFact {
  trade_date: string
  status: 'verified' | 'unknown' | 'legacy'
  count: number | null
  reason?: string
  source?: string
  coverage?: { active: number; quoted: number; suspended_without_quote: number }
}

export interface MarketRiskPanel {
  trade_date: string
  status: 'partial' | 'complete'
  alert: {
    tier: 'normal' | 'alarm' | 'unknown'
    margin_asof_date: string | null
    margin_change_pct: number | null
    index_change_pct: number | null
    scope: string | null
    reason: string | null
    sideways: boolean | null
  }
  confirm: { limit_down: boolean | null; seal_rate: boolean | null; board_collapse: boolean | null }
  environment: 'normal' | 'weak' | 'below' | 'unknown'
  reference: { volume_high_position: boolean | null }
}
export interface MarketTimingPayload {
  date: string
  available: boolean
  resonance_count: number | null
  context: MarketTimingContext
  signals: MarketTimingSignal[]
  risk_panel?: MarketRiskPanel
}

export interface MarketTimingHistoryPoint {
  date: string
  date_short: string
  resonance_count: number | null
  amount_pctile_20d: number | null
}

export interface MarketTimingHistoryPayload {
  requested_days: number
  series: MarketTimingHistoryPoint[]
}
