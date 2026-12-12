import type {
  CalendarEvent,
  CalendarEventCreateInput,
  CommandIndexPayload,
  Holding,
  HoldingCreateInput,
  HoldingUpdateInput,
  HoldingTaskItem,
  HoldingTaskUpdateInput,
  HoldingSignalsPayload,
  IngestErrorRecord,
  IngestDashboardHealthSummary,
  IngestInspectRecord,
  IngestInterfaceRecord,
  IngestRetrySummary,
  IngestReconcileInput,
  IngestReconcileResult,
  IngestRetryRunInput,
  IngestRetryRunResult,
  IngestHealthSummary,
  OperationsHealth,
  IngestRunRecord,
  IngestRunInterfaceInput,
  IngestRunInterfaceResult,
  IngestRunStageInput,
  IngestRunStageResult,
  IndustryInfoCreateInput,
  IndustryInfoItem,
  KnowledgeAssetCreateInput,
  KnowledgeAssetRecord,
  KnowledgeDraftInput,
  KnowledgeDraftResult,
  MarginIndexCorrelationPayload,
  MarketChartItem,
  MarketFullData,
  MainThemeItem,
  PlanConfirmInput,
  PlanDiagnosticsRecord,
  PlanDraftCreateInput,
  PlanDraftRecord,
  PlanObservationRecord,
  PlanObservationUpdateInput,
  PlanRecord,
  PlanReviewInput,
  PlanReviewRecord,
  PlanUpdateInput,
  PlanDraftUpdateInput,
  PostMarketPayload,
  ReviewFormData,
  ReviewFactorEvaluation,
  ReviewFactorMetrics,
  ReviewPrefillData,
  ReviewRecord,
  TrinityFactorScoreRun,
  ReviewToDraftResult,
  StyleFactorSeriesItem,
  UnifiedSearchResult,
  TeacherNote,
  TeacherNoteCreateInput,
  TeacherRecord,
  TeacherTimelineItem,
  TradeCreateInput,
  TradeRecord,
  WatchlistCreateInput,
  WatchlistItem,
  RegulatoryMonitorRecord,
  ConcentrationTrendPayload,
  SectorGainRankingPayload,
  SectorLabelsPayload,
  ResearchCoverageIndustryRow,
  MarketTimingPayload,
  MarketTimingHistoryPayload,
  TrendLeaderRow,
} from './types'

const BASE = '/api'

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${url}`, {
    headers: { 'Content-Type': 'application/json', ...init?.headers },
    ...init,
  })
  if (!res.ok) {
    const detail = await res.text().catch(() => res.statusText)
    throw new Error(`API ${res.status}: ${detail}`)
  }
  const ct = res.headers.get('content-type') || ''
  if (ct.includes('application/json')) return res.json()
  return res.text() as unknown as T
}

export const api = {
  // Meta
  getCommandIndex: () => request<CommandIndexPayload>('/meta/commands'),

  // Trend Leader（趋势主升观察池，只读）
  getTrendLeaders: (status?: 'active' | 'exited') =>
    request<TrendLeaderRow[]>(`/trend-leaders${status ? `?status=${status}` : ''}`),

  // Review
  getReview: (date: string) => request<ReviewRecord>(`/review/${date}`),
  getPrefill: (date: string) => request<ReviewPrefillData>(`/review/${date}/prefill`),
  saveReview: (date: string, data: ReviewFormData) =>
    request<ReviewRecord>(`/review/${date}`, { method: 'PUT', body: JSON.stringify(data) }),
  reviewToDraft: (date: string, data?: { trade_date?: string; input_by?: string }) =>
    request<ReviewToDraftResult>(`/review/${date}/to-draft`, { method: 'POST', body: JSON.stringify(data || {}) }),
  scoreReviewFactors: (
    date: string,
    data: {
      steps?: ReviewFormData
      no_llm?: boolean
      retry_of_run_id?: string
      input_by: string
    },
  ) => request<TrinityFactorScoreRun>(`/review-factors/${date}/score`, {
    method: 'POST',
    body: JSON.stringify(data),
  }),
  getReviewFactorEvaluation: (
    date: string,
    params?: { source_date?: string; score_run_id?: string },
  ) => {
    const sp = new URLSearchParams()
    if (params?.source_date) sp.set('source_date', params.source_date)
    if (params?.score_run_id) sp.set('score_run_id', params.score_run_id)
    const query = sp.toString()
    return request<ReviewFactorEvaluation>(
      `/review-factors/${date}/evaluation${query ? `?${query}` : ''}`,
    )
  },
  confirmReviewFactorEvaluation: (
    date: string,
    data: {
      source_date?: string
      score_run_id?: string
      confirmed_outcome: ReviewFactorEvaluation['system_outcome']
      evaluation_note?: string
      input_by: string
    },
  ) => request<ReviewFactorEvaluation>(`/review-factors/${date}/evaluation`, {
    method: 'PUT',
    body: JSON.stringify(data),
  }),
  getReviewFactorMetrics: (days = 20) =>
    request<ReviewFactorMetrics>(`/review-factors/metrics?days=${days}`),

  // Search
  unifiedSearch: (q: string, params?: Record<string, string>) => {
    const sp = new URLSearchParams({ q, ...params })
    return request<UnifiedSearchResult>(`/search/unified?${sp}`)
  },
  exportSearch: (q: string) => request<string>(`/search/export?q=${encodeURIComponent(q)}`),

  // Style factors
  getStyleFactors: (metrics: string, from: string, to: string) =>
    request<StyleFactorSeriesItem[]>(`/style-factors/series?metrics=${metrics}&from=${from}&to=${to}`),

  // Teachers
  getTeachers: () => request<TeacherRecord[]>('/teachers'),
  getTeacherTimeline: (id: number) => request<TeacherTimelineItem[]>(`/teachers/${id}/timeline`),

  // Notes
  getNotes: (params?: Record<string, string>) => {
    const sp = new URLSearchParams(params || {})
    return request<TeacherNote[]>(`/teacher-notes?${sp}`)
  },
  /** 单条笔记详情（含 raw_content 全文）；列表端点已剔除 raw_content，展开时按需拉取 */
  getNote: (id: number) => request<TeacherNote>(`/teacher-notes/${id}`),
  createNote: (data: TeacherNoteCreateInput) =>
    request<{ id: number }>('/teacher-notes', { method: 'POST', body: JSON.stringify(data) }),
  /** 老师观点与 createNote 相同，写入 teacher_notes（唯一事实源） */
  createTeacherNote: (data: TeacherNoteCreateInput) =>
    request<{ id: number }>('/teacher-notes', { method: 'POST', body: JSON.stringify(data) }),
  deleteNote: (id: number) =>
    request<{ ok?: boolean }>(`/teacher-notes/${id}`, { method: 'DELETE' }),

  // Holdings
  getHoldings: () => request<Holding[]>('/holdings'),
  getHoldingSignals: (date: string) =>
    request<HoldingSignalsPayload>(`/holdings/signals?date=${encodeURIComponent(date)}`),
  listHoldingTasks: (date?: string, status = 'open') => {
    const sp = new URLSearchParams()
    if (date) sp.set('date', date)
    if (status) sp.set('status', status)
    return request<HoldingTaskItem[]>(`/holdings/tasks?${sp}`)
  },
  updateHoldingTask: (id: number, data: HoldingTaskUpdateInput) =>
    request<{ ok?: boolean }>(`/holdings/tasks/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  createHolding: (data: HoldingCreateInput) =>
    request<Holding>('/holdings', { method: 'POST', body: JSON.stringify(data) }),
  updateHolding: (id: number, data: HoldingUpdateInput) =>
    request<{ ok?: boolean }>(`/holdings/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteHolding: (id: number) =>
    request<{ ok?: boolean }>(`/holdings/${id}`, { method: 'DELETE' }),

  // Watchlist
  getWatchlist: (tier?: string) => {
    const sp = tier ? `?tier=${tier}` : ''
    return request<WatchlistItem[]>(`/watchlist${sp}`)
  },
  createWatchlistItem: (data: WatchlistCreateInput) =>
    request<WatchlistItem>('/watchlist', { method: 'POST', body: JSON.stringify(data) }),
  deleteWatchlistItem: (id: number) =>
    request<{ ok?: boolean }>(`/watchlist/${id}`, { method: 'DELETE' }),

  // Regulatory monitor (read-only)
  getRegulatoryMonitor: (date: string, type: 'all' | '1' | '2' | '3' = 'all') => {
    const sp = new URLSearchParams({ date, type })
    return request<RegulatoryMonitorRecord[]>(`/regulatory-monitor?${sp}`)
  },

  // Calendar
  getCalendarRange: (from: string, to: string) =>
    request<CalendarEvent[]>(`/calendar/range?from=${from}&to=${to}`),
  createCalendarEvent: (data: CalendarEventCreateInput) =>
    request<CalendarEvent>('/calendar', { method: 'POST', body: JSON.stringify(data) }),

  // Market
  getMarket: (date: string) => request<MarketFullData>(`/market/${date}`),
  getMarketHistory: (days: number = 20, toDate?: string) =>
    request<MarketChartItem[]>(`/market/history?days=${days}${toDate ? `&to_date=${toDate}` : ''}`),
  getConcentrationHistory: (days: number = 30, toDate?: string) =>
    request<ConcentrationTrendPayload>(`/market/concentration/history?days=${days}${toDate ? `&to_date=${toDate}` : ''}`),
  getSectorGainRanking: (date: string) =>
    request<SectorGainRankingPayload>(`/market/sector-gain-ranking/${date}`),
  getSectorLabels: (date: string) =>
    request<SectorLabelsPayload>(`/market/sector-labels/${date}`),
  getMarginIndexCorrelation: (date: string) =>
    request<MarginIndexCorrelationPayload>(`/market/margin-index-correlation/${date}`),
  getMarketTiming: (date: string) => request<MarketTimingPayload>(`/market/timing/${date}`),
  getMarketTimingHistory: (days: number = 30, toDate?: string) =>
    request<MarketTimingHistoryPayload>(
      `/market/timing/history?days=${days}${toDate ? `&to_date=${toDate}` : ''}`,
    ),
  getResearchCoverage: (days: number = 5, toDate?: string) => request<{ days: number; covered_days: number; items: Array<{ stock_code: string; stock_name: string; report_count: number }>; industry: ResearchCoverageIndustryRow[] }>(`/market/research-coverage?days=${days}${toDate ? `&to_date=${toDate}` : ''}`),
  getPostMarket: (date: string) => request<PostMarketPayload>(`/post-market/${date}`),
  getMainThemes: (toDate?: string) => request<MainThemeItem[]>(`/main-themes${toDate ? `?to_date=${toDate}` : ''}`),

  // Industry info
  getIndustryInfo: (params?: Record<string, string>) => {
    const sp = new URLSearchParams(params || {})
    return request<IndustryInfoItem[]>(`/industry?${sp}`)
  },
  createIndustryInfo: (data: IndustryInfoCreateInput) =>
    request<IndustryInfoItem>('/industry', { method: 'POST', body: JSON.stringify(data) }),
  deleteIndustryInfo: (id: number) =>
    request<{ ok?: boolean }>(`/industry/${id}`, { method: 'DELETE' }),

  // Trades
  getTrades: (params?: Record<string, string>) => {
    const sp = new URLSearchParams(params || {})
    return request<TradeRecord[]>(`/trades?${sp}`)
  },
  createTrade: (data: TradeCreateInput) =>
    request<TradeRecord>('/trades', { method: 'POST', body: JSON.stringify(data) }),

  // Planning
  listPlanObservations: (date?: string, limit = 20) =>
    request<PlanObservationRecord[]>(`/plans/observations?${new URLSearchParams(date ? { date, limit: String(limit) } : { limit: String(limit) })}`),
  updatePlanObservation: (observationId: string, data: PlanObservationUpdateInput) =>
    request<PlanObservationRecord>(`/plans/observations/${observationId}`, { method: 'PUT', body: JSON.stringify(data) }),
  listPlanDrafts: (date?: string, limit = 20) =>
    request<PlanDraftRecord[]>(`/plans/drafts?${new URLSearchParams(date ? { date, limit: String(limit) } : { limit: String(limit) })}`),
  createPlanDraft: (data: PlanDraftCreateInput) =>
    request<PlanDraftRecord>('/plans/drafts', { method: 'POST', body: JSON.stringify(data) }),
  getPlanDraft: (draftId: string) =>
    request<PlanDraftRecord>(`/plans/drafts/${draftId}`),
  updatePlanDraft: (draftId: string, data: PlanDraftUpdateInput) =>
    request<PlanDraftRecord>(`/plans/drafts/${draftId}`, { method: 'PUT', body: JSON.stringify(data) }),
  confirmPlan: (draftId: string, data: PlanConfirmInput) =>
    request<PlanRecord>(`/plans/${draftId}/confirm`, { method: 'POST', body: JSON.stringify(data) }),
  listPlans: (date?: string, limit = 20) =>
    request<PlanRecord[]>(`/plans?${new URLSearchParams(date ? { date, limit: String(limit) } : { limit: String(limit) })}`),
  getPlan: (planId: string) =>
    request<PlanRecord>(`/plans/${planId}`),
  updatePlan: (planId: string, data: PlanUpdateInput) =>
    request<PlanRecord>(`/plans/${planId}`, { method: 'PUT', body: JSON.stringify(data) }),
  getPlanDiagnostics: (planId: string) =>
    request<PlanDiagnosticsRecord>(`/plans/${planId}/diagnostics`),
  reviewPlan: (planId: string, data: PlanReviewInput) =>
    request<PlanReviewRecord>(`/plans/${planId}/review`, { method: 'POST', body: JSON.stringify(data) }),

  // Ingest
  getOperationsHealth: (date: string) =>
    request<OperationsHealth>(`/ingest/operations?date=${encodeURIComponent(date)}`),
  listIngestInterfaces: () =>
    request<IngestInterfaceRecord[]>('/ingest/interfaces'),
  inspectIngest: (date: string, interfaceName?: string | null, stage?: string | null) => {
    const sp = new URLSearchParams({ date })
    if (interfaceName) sp.set('interface', interfaceName)
    if (stage) sp.set('stage', stage)
    return request<IngestInspectRecord>(`/ingest/inspect?${sp}`)
  },
  listIngestRuns: (date: string, interfaceName?: string | null, stage?: string | null) => {
    const sp = new URLSearchParams({ date })
    if (interfaceName) sp.set('interface', interfaceName)
    if (stage) sp.set('stage', stage)
    return request<IngestRunRecord[]>(`/ingest/runs?${sp}`)
  },
  listIngestErrors: (date: string, interfaceName?: string | null, stage?: string | null) => {
    const sp = new URLSearchParams({ date })
    if (interfaceName) sp.set('interface', interfaceName)
    if (stage) sp.set('stage', stage)
    return request<IngestErrorRecord[]>(`/ingest/errors?${sp}`)
  },
  runIngestStage: (data: IngestRunStageInput) =>
    request<IngestRunStageResult>('/ingest/run', { method: 'POST', body: JSON.stringify(data) }),
  runIngestInterface: (data: IngestRunInterfaceInput) =>
    request<IngestRunInterfaceResult>('/ingest/run-interface', { method: 'POST', body: JSON.stringify(data) }),
  getIngestRetrySummary: (interfaceName?: string | null, stage?: string | null) => {
    const sp = new URLSearchParams()
    if (interfaceName) sp.set('interface', interfaceName)
    if (stage) sp.set('stage', stage)
    return request<IngestRetrySummary>(`/ingest/retry${sp.toString() ? `?${sp}` : ''}`)
  },
  getIngestHealthSummary: (date: string, days = 7, stage?: string | null) => {
    const sp = new URLSearchParams({ date, days: String(days) })
    if (stage) sp.set('stage', stage)
    return request<IngestHealthSummary>(`/ingest/health?${sp}`)
  },
  getIngestDashboardHealthSummary: (date: string, days = 7) => {
    const sp = new URLSearchParams({ date, days: String(days) })
    return request<IngestDashboardHealthSummary>(`/ingest/health/dashboard?${sp}`)
  },
  reconcileIngestRuns: (data: IngestReconcileInput = {}) =>
    request<IngestReconcileResult>('/ingest/reconcile', { method: 'POST', body: JSON.stringify(data) }),
  retryIngestGroups: (data: IngestRetryRunInput = {}) =>
    request<IngestRetryRunResult>('/ingest/retry-run', { method: 'POST', body: JSON.stringify(data) }),

  // Knowledge
  createKnowledgeAsset: (data: KnowledgeAssetCreateInput) =>
    request<KnowledgeAssetRecord>('/knowledge/assets', { method: 'POST', body: JSON.stringify(data) }),
  listKnowledgeAssets: (
    params: {
      limit?: number
      offset?: number
      asset_type?: string
      keyword?: string
      created_from?: string
      created_to?: string
    } = {},
  ) => {
    const sp = new URLSearchParams()
    if (params.limit != null) sp.set('limit', String(params.limit))
    if (params.offset != null) sp.set('offset', String(params.offset))
    if (params.asset_type) sp.set('asset_type', params.asset_type)
    if (params.keyword) sp.set('keyword', params.keyword)
    if (params.created_from) sp.set('created_from', params.created_from)
    if (params.created_to) sp.set('created_to', params.created_to)
    const q = sp.toString()
    return request<KnowledgeAssetRecord[]>(q ? `/knowledge/assets?${q}` : '/knowledge/assets')
  },
  draftFromAsset: (assetId: string, data: KnowledgeDraftInput) =>
    request<KnowledgeDraftResult>(`/knowledge/assets/${assetId}/draft`, { method: 'POST', body: JSON.stringify(data) }),
  draftFromTeacherNote: (noteId: number, data: KnowledgeDraftInput) =>
    request<KnowledgeDraftResult>(`/knowledge/teacher-notes/${noteId}/draft`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  deleteKnowledgeAsset: (assetId: string) =>
    request<{ ok?: boolean }>(`/knowledge/assets/${assetId}`, { method: 'DELETE' }),
}

// ===== 交易认知（只读）=====

export interface CognitionItem {
  cognition_id: string
  category: string
  sub_category: string | null
  title: string
  description: string | null
  pattern: string | null
  time_horizon: string | null
  action_template: string | null
  position_template: string | null
  conditions_json: unknown
  exceptions_json: unknown
  invalidation_conditions_json: unknown
  evidence_level: string
  conflict_group: string | null
  first_source_note_id: number | null
  first_observed_date: string | null
  version: number
  supersedes: string | null
  instance_count: number
  validated_count: number
  invalidated_count: number
  confidence: number
  status: string
  tags: unknown
  created_at: string
  updated_at: string
}

export interface InstanceItem {
  instance_id: string
  cognition_id: string
  observed_date: string | null
  source_type: string | null
  source_note_id: number | null
  teacher_id: number | null
  teacher_name_snapshot: string | null
  context_summary: string | null
  regime_tags_json: unknown
  time_horizon: string | null
  action_bias: string | null
  position_cap: string | null
  avoid_action: string | null
  market_regime: string | null
  cross_market_anchor: string | null
  consensus_key: string | null
  parameters_json: unknown
  teacher_original_text: string | null
  outcome: string
  outcome_detail: string | null
  outcome_fact_source: string | null
  outcome_fact_refs_json: unknown
  outcome_date: string | null
  lesson: string | null
  created_at: string
}

export interface ReviewItem {
  review_id: string
  period_type: string
  review_scope: string | null
  regime_label: string | null
  period_start: string | null
  period_end: string | null
  active_cognitions_json: unknown
  validation_stats_json: unknown
  teacher_participation_json: unknown
  key_lessons_json: unknown
  user_reflection: string | null
  action_items_json: unknown
  status: string
  generated_at: string | null
  confirmed_at: string | null
  [key: string]: unknown
}

export interface CognitionListFilters {
  category?: string
  sub_category?: string
  status?: string
  evidence_level?: string
  conflict_group?: string
  keyword?: string
  limit?: number
  offset?: number
}

export interface InstanceListFilters {
  cognition_id?: string
  outcome?: string
  teacher_id?: number
  source_type?: string
  date_from?: string
  date_to?: string
  limit?: number
  offset?: number
}

export interface ReviewListFilters {
  period_type?: string
  review_scope?: string
  status?: string
  date_from?: string
  date_to?: string
  limit?: number
  offset?: number
}

function buildCognitionQuery(filters: Record<string, unknown>): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(filters)) {
    if (v == null) continue
    const s = String(v)
    if (s === '') continue
    sp.set(k, s)
  }
  const q = sp.toString()
  return q ? `?${q}` : ''
}

export async function listCognitions(
  filters: CognitionListFilters = {},
): Promise<{ total: number; cognitions: CognitionItem[] }> {
  return request<{ total: number; cognitions: CognitionItem[] }>(
    `/cognition/cognitions${buildCognitionQuery(filters as Record<string, unknown>)}`,
  )
}

export async function getCognitionById(
  id: string,
): Promise<{ status?: string; message?: string; cognition: CognitionItem }> {
  return request<{ status?: string; message?: string; cognition: CognitionItem }>(
    `/cognition/cognitions/${encodeURIComponent(id)}`,
  )
}

export async function listInstances(
  filters: InstanceListFilters = {},
): Promise<{ total: number; instances: InstanceItem[] }> {
  return request<{ total: number; instances: InstanceItem[] }>(
    `/cognition/instances${buildCognitionQuery(filters as Record<string, unknown>)}`,
  )
}

export async function listReviews(
  filters: ReviewListFilters = {},
): Promise<{ total: number; reviews: ReviewItem[] }> {
  return request<{ total: number; reviews: ReviewItem[] }>(
    `/cognition/reviews${buildCognitionQuery(filters as Record<string, unknown>)}`,
  )
}

export async function getCognitionReview(
  id: string,
): Promise<{ status?: string; message?: string; review: ReviewItem }> {
  return request<{ status?: string; message?: string; review: ReviewItem }>(
    `/cognition/reviews/${encodeURIComponent(id)}`,
  )
}
