import { useEffect, useMemo, useRef, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useIsMutating, useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import { localDateString } from '../lib/date'
import type {
  PlanDiagnosticsItem,
  PlanDraftRecord,
  PlanFactCheck,
  PlanFactCheckResult,
  PlanJudgementCheck,
  PlanMarketView,
  PlanObservationRecord,
  PlanRecord,
  PlanReviewRecord,
  PlanSectorView,
  PlanWatchItem,
} from '../lib/types'

type Step = 'draft' | 'confirm' | 'diagnose' | 'review'

const planWriteKey = (date: string) => ['plan-write', date]

const STEPS: { key: Step; label: string }[] = [
  { key: 'draft', label: '草稿' },
  { key: 'confirm', label: '确认计划' },
  { key: 'diagnose', label: '诊断' },
  { key: 'review', label: '复盘' },
]

const BIAS_OPTIONS = ['主升', '震荡', '分歧', '退潮', '混沌']
const SUBJECT_TYPE_OPTIONS = [
  { value: 'stock', label: '个股' },
  { value: 'sector', label: '板块' },
  { value: 'market', label: '市场' },
  { value: 'index', label: '指数' },
]
const FACT_CHECK_OPTIONS = [
  'price_above_ma5',
  'price_above_ma10',
  'price_above_ma20',
  'ret_1d_gte',
  'ret_5d_gte',
  'announcement_exists',
  'sector_change_positive',
  'sector_limit_up_count_gte',
  'market_amount_gte_prev_day',
  'northbound_net_positive',
  'margin_balance_change_positive',
]
const JUDGEMENT_CHECK_TEMPLATES = [
  '主线确认',
  '是否具备带动性',
  '是否具备诚意反包',
  '首阴是否有价值',
  '情绪是否加强',
]

const FACT_CHECK_META: Record<
  string,
  {
    defaultLabel: string
    paramFields: Array<{ key: string; label: string; type: 'text' | 'number' }>
  }
> = {
  price_above_ma5: {
    defaultLabel: '站稳5日线',
    paramFields: [{ key: 'ts_code', label: '标的代码', type: 'text' }],
  },
  price_above_ma10: {
    defaultLabel: '站稳10日线',
    paramFields: [{ key: 'ts_code', label: '标的代码', type: 'text' }],
  },
  price_above_ma20: {
    defaultLabel: '站稳20日线',
    paramFields: [{ key: 'ts_code', label: '标的代码', type: 'text' }],
  },
  ret_1d_gte: {
    defaultLabel: '单日涨幅不低于阈值',
    paramFields: [
      { key: 'ts_code', label: '标的代码', type: 'text' },
      { key: 'value', label: '阈值', type: 'number' },
    ],
  },
  ret_5d_gte: {
    defaultLabel: '五日涨幅不低于阈值',
    paramFields: [
      { key: 'ts_code', label: '标的代码', type: 'text' },
      { key: 'value', label: '阈值', type: 'number' },
    ],
  },
  announcement_exists: {
    defaultLabel: '存在公告',
    paramFields: [{ key: 'ts_code', label: '标的代码', type: 'text' }],
  },
  sector_change_positive: {
    defaultLabel: '板块涨跌幅为正',
    paramFields: [{ key: 'sector_name', label: '板块名称', type: 'text' }],
  },
  sector_limit_up_count_gte: {
    defaultLabel: '板块涨停家数不少于阈值',
    paramFields: [
      { key: 'sector_name', label: '板块名称', type: 'text' },
      { key: 'value', label: '阈值', type: 'number' },
    ],
  },
  market_amount_gte_prev_day: {
    defaultLabel: '市场成交额不低于前一日',
    paramFields: [],
  },
  northbound_net_positive: {
    defaultLabel: '北向净流入为正',
    paramFields: [],
  },
  margin_balance_change_positive: {
    defaultLabel: '融资余额变化为正',
    paramFields: [],
  },
}

function factCheckMeta(type: string) {
  return Object.hasOwn(FACT_CHECK_META, type) ? FACT_CHECK_META[type] : { defaultLabel: '', paramFields: [] }
}

function normalizeFactCheck(check: Partial<PlanFactCheck> | undefined, nextType?: string): PlanFactCheck {
  const type = nextType || check?.check_type || 'ret_1d_gte'
  const meta = factCheckMeta(type)
  const params: Record<string, string | number> = { ...(check?.params || {}) }
  for (const field of meta.paramFields) {
    if (!(field.key in params)) {
      params[field.key] = field.type === 'number' ? 0 : ''
    }
  }
  return {
    ...check,
    check_type: type,
    label: check?.label || meta.defaultLabel,
    params,
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isNumeric(value: unknown) {
  if (typeof value === 'number') return Number.isFinite(value)
  return typeof value === 'string' && /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(value.trim()) &&
    Number.isFinite(Number(value))
}

function invalidThreshold(check: PlanFactCheck) {
  return factCheckMeta(check.check_type).paramFields.some(field =>
    field.type === 'number' && check.params != null && Object.hasOwn(check.params, field.key) &&
      !isNumeric(check.params[field.key])
  )
}

function hasInvalidThreshold(items: PlanWatchItem[]) {
  return items.some(item => item.fact_checks?.some(invalidThreshold))
}

// 高级编辑可直接粘贴 JSON。表单无法表示的条件不能当成空值或默认检查保存。
function canEditWatchItem(item: unknown) {
  if (!isRecord(item)) return false
  const {
    subject_type: type, fact_checks: facts = [], judgement_checks: judgements = [],
    trigger_conditions: triggers = [], invalidations = [],
  } = item
  return [type, item.subject_code, item.subject_name, item.reason].every(value => value == null || typeof value === 'string') &&
    (item.priority == null || isNumeric(item.priority)) &&
    [triggers, invalidations].every(list => Array.isArray(list) && list.every(value => typeof value === 'string')) &&
    Array.isArray(facts) && facts.every(check =>
      isRecord(check) && typeof check.check_type === 'string' && check.check_type.length > 0 &&
      (check.label == null || typeof check.label === 'string') &&
      (check.priority == null || isNumeric(check.priority)) &&
      (check.params == null || isRecord(check.params))
    ) &&
    Array.isArray(judgements) && judgements.every(check =>
      typeof check === 'string' || (isRecord(check) && typeof check.label === 'string' &&
        (check.notes == null || typeof check.notes === 'string'))
    )
}

function normalizeWatchItems(items: PlanWatchItem[]): PlanWatchItem[] {
  return items.map((item, index) => ({
    ...item,
    subject_type: item.subject_type || 'stock',
    priority: item.priority || index + 1,
    fact_checks: (item?.fact_checks || []).map((check, checkIndex: number) => ({
      ...normalizeFactCheck(check),
      priority: check.priority || checkIndex + 1,
    })),
    judgement_checks: (item?.judgement_checks || []).map((check) =>
      typeof check === 'string' ? { label: check, notes: '' } : { ...check, label: check.label || '', notes: check.notes || '' }
    ),
    trigger_conditions: item.trigger_conditions || [],
    invalidations: item.invalidations || [],
  }))
}

function moveItem<T>(items: T[], from: number, to: number) {
  const next = [...items]
  const [moved] = next.splice(from, 1)
  next.splice(to, 0, moved)
  return next
}

function FactCheckFields({
  prefix,
  check,
  onChange,
}: {
  prefix: string
  check: PlanFactCheck
  onChange: (next: PlanFactCheck) => void
}) {
  const meta = factCheckMeta(check.check_type)
  if (meta.paramFields.length === 0) return null

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-2 md:col-span-2">
      {meta.paramFields.map(field => (
        <input
          key={field.key}
          aria-label={`${prefix}-${field.key}`}
          value={check.params?.[field.key] ?? ''}
          onChange={e =>
            onChange({
              ...check,
              params: {
                ...(check.params || {}),
                // 键入 1.05 时需要保留 1. 和 1.0，直到数值转换不再改变输入。
                [field.key]: field.type === 'number' && isNumeric(e.target.value) &&
                  String(Number(e.target.value)) === e.target.value
                  ? Number(e.target.value) : e.target.value,
              },
            })
          }
          placeholder={field.label}
          className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
      ))}
    </div>
  )
}

const RESULT_CONFIG: Record<string, { label: string; className: string }> = {
  pass: { label: '通过', className: 'bg-green-100 text-green-800' },
  fail: { label: '未通过', className: 'bg-red-100 text-red-800' },
  missing_data: { label: '数据缺失', className: 'bg-orange-100 text-orange-800' },
  unsupported: { label: '暂不支持', className: 'bg-gray-100 text-gray-600' },
}

function StepIndicator({ current, planId }: { current: Step; planId?: string }) {
  const activeIdx = STEPS.findIndex(s => s.key === current)
  return (
    <div className="flex items-center gap-2 mb-6">
      {STEPS.map((s, i) => {
        const done = i < activeIdx
        const active = s.key === current
        const disabled = s.key === 'diagnose' && !planId
        return (
          <div key={s.key} className="flex items-center gap-2">
            <span
              className={`px-3 py-1 rounded-full text-sm font-medium ${
                active
                  ? 'bg-blue-600 text-white'
                  : done
                  ? 'bg-green-500 text-white'
                  : disabled
                  ? 'bg-gray-100 text-gray-400'
                  : 'bg-gray-200 text-gray-600'
              }`}
            >
              {s.label}
            </span>
            {i < STEPS.length - 1 && (
              <span className="text-gray-300 text-sm">›</span>
            )}
          </div>
        )
      })}
    </div>
  )
}

function DraftStep({
  date,
  onDraftCreated,
}: {
  date: string
  onDraftCreated: (draft: PlanDraftRecord) => void
}) {
  const [bias, setBias] = useState('混沌')
  const [themes, setThemes] = useState('')
  const [stocks, setStocks] = useState('')
  const [error, setError] = useState<string | null>(null)

  const createMutation = useMutation({
    mutationKey: planWriteKey(date),
    mutationFn: () =>
      api.createPlanDraft({
        trade_date: date,
        market_facts: { bias },
        sector_facts: {
          main_themes: themes
            .split(/[,，]/)
            .map(s => s.trim())
            .filter(Boolean),
        },
        stock_facts: stocks
          .split(/[,，]/)
          .map(s => s.trim())
          .filter(Boolean)
          .map(name => ({ subject_name: name, reason: '关注' })),
        judgements: [],
        input_by: 'web',
      }),
    onSuccess: (draft) => {
      setError(null)
      onDraftCreated(draft)
    },
    onError: (e: Error) => setError(e.message),
  })

  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold text-gray-800">填写观察输入，生成草稿</h2>
      <div className="grid grid-cols-1 gap-4 max-w-lg">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">大盘偏向</label>
          <select
            value={bias}
            onChange={e => setBias(e.target.value)}
            className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
          >
            {BIAS_OPTIONS.map(opt => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">
            主线板块（逗号分隔）
          </label>
          <input
            type="text"
            value={themes}
            onChange={e => setThemes(e.target.value)}
            placeholder="如：AI算力, 机器人"
            className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
          />
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">
            关注个股（逗号分隔，名称或代码）
          </label>
          <input
            type="text"
            value={stocks}
            onChange={e => setStocks(e.target.value)}
            placeholder="如：宁德时代, 英伟达"
            className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
          />
        </div>
      </div>
      {error && <p className="text-red-600 text-sm">{error}</p>}
      <button
        onClick={() => createMutation.mutate()}
        disabled={createMutation.isPending}
        className="px-4 py-2 bg-blue-600 text-white rounded-md text-sm font-medium hover:bg-blue-700 disabled:opacity-50"
      >
        {createMutation.isPending ? '生成中...' : '生成草稿'}
      </button>
    </div>
  )
}

function formatList(value?: string) {
  try {
    return JSON.stringify(JSON.parse(value ?? '[]'), null, 2)
  } catch {
    return value ?? '[]'
  }
}

function draftFields(draft: PlanDraftRecord) {
  return {
    summary: draft.summary ?? '',
    watchItemsText: formatList(draft.watch_items_json),
    factCandidatesText: formatList(draft.fact_check_candidates_json),
    judgementCandidatesText: formatList(draft.judgement_check_candidates_json),
  }
}

function parseList<T>(text: string, valid: (row: Record<string, unknown>) => boolean): T[] | null {
  try {
    const items: unknown = JSON.parse(text)
    return Array.isArray(items) && items.every(item => isRecord(item) && valid(item)) ? items : null
  } catch {
    return null
  }
}

function DraftView({
  draft,
  step,
  onConfirm,
  onUpdated,
}: {
  draft: PlanDraftRecord
  step: Step
  onConfirm: (plan: PlanRecord) => Promise<void>
  onUpdated: (draft: PlanDraftRecord) => Promise<void>
}) {
  const [error, setError] = useState<string | null>(null)
  const [conflict, setConflict] = useState(false)
  const saved = useMemo(() => draftFields(draft), [draft])
  const [form, setForm] = useState(saved)
  const { summary, watchItemsText, factCandidatesText, judgementCandidatesText } = form
  const dirty = summary !== saved.summary || watchItemsText !== saved.watchItemsText ||
    factCandidatesText !== saved.factCandidatesText || judgementCandidatesText !== saved.judgementCandidatesText
  const watchItems = useMemo(
    () => parseList<PlanWatchItem>(watchItemsText, canEditWatchItem),
    [watchItemsText],
  )
  const factCandidates = useMemo(
    () => parseList<PlanFactCheck>(factCandidatesText, item =>
      typeof item.check_type === 'string' && item.check_type.length > 0 &&
      typeof item.label === 'string' && (item.params == null || isRecord(item.params))
    ),
    [factCandidatesText],
  )
  const judgementCandidates = useMemo(
    () => parseList<PlanJudgementCheck>(judgementCandidatesText, item =>
      typeof item.label === 'string' && (item.notes == null || typeof item.notes === 'string')
    ),
    [judgementCandidatesText],
  )
  const invalidList = !watchItems ? '观察清单'
    : !factCandidates ? '候选客观检查项'
    : !judgementCandidates ? '候选主观判断项' : null
  const invalidNumber = hasInvalidThreshold(watchItems ?? []) || factCandidates?.some(invalidThreshold)
  const legacyJudgements = watchItems?.some(item => item.judgement_checks?.some(check => typeof check === 'string'))

  const marketView: PlanMarketView = (() => {
    try {
      return JSON.parse(draft.market_view_json || '{}') as PlanMarketView
    } catch {
      return {}
    }
  })()
  const sectorView: PlanSectorView = (() => {
    try {
      return JSON.parse(draft.sector_view_json || '{}') as PlanSectorView
    } catch {
      return {}
    }
  })()
  function syncDraftWatchItems(next: PlanWatchItem[]) {
    setForm({ ...form, watchItemsText: JSON.stringify(next, null, 2) })
  }

  function syncFactCandidates(next: PlanFactCheck[]) {
    setForm({ ...form, factCandidatesText: JSON.stringify(next, null, 2) })
  }

  function syncJudgementCandidates(next: PlanJudgementCheck[]) {
    setForm({ ...form, judgementCandidatesText: JSON.stringify(next, null, 2) })
  }

  function handleDraftError(e: Error) {
    if (e.message.startsWith('API 409:')) {
      setConflict(true)
      setError(null)
    } else {
      setError(e.message)
    }
  }

  const reloadMutation = useMutation({
    mutationKey: planWriteKey(draft.trade_date),
    mutationFn: () => api.getPlanDraft(draft.draft_id),
    onSuccess: (latest) => {
      setError(null)
      setConflict(false)
      setForm(draftFields(latest))
      return onUpdated(latest)
    },
    onError: (e: Error) => setError(e.message),
  })

  const confirmMutation = useMutation({
    mutationKey: planWriteKey(draft.trade_date),
    mutationFn: () =>
      api.confirmPlan(draft.draft_id, {
        expected_version: draft.draft_version,
        trade_date: draft.trade_date,
        input_by: 'web',
      }),
    onSuccess: (plan) => {
      setError(null)
      return onConfirm(plan)
    },
    onError: handleDraftError,
  })

  const updateMutation = useMutation({
    mutationKey: planWriteKey(draft.trade_date),
    mutationFn: () => {
      if (!watchItems || !factCandidates || !judgementCandidates || invalidNumber) throw new Error('请先修正草稿格式')
      return api.updatePlanDraft(draft.draft_id, {
        expected_version: draft.draft_version,
        summary,
        watch_items: watchItems.map(item => item.judgement_checks ? {
          ...item,
          judgement_checks: item.judgement_checks.map(check =>
            typeof check === 'string' ? { label: check, notes: '' } : check
          ),
        } : item),
        fact_check_candidates: factCandidates,
        judgement_check_candidates: judgementCandidates,
        input_by: 'web',
      })
    },
    onSuccess: (nextDraft) => {
      setError(null)
      setForm(draftFields(nextDraft))
      return onUpdated(nextDraft)
    },
    onError: handleDraftError,
  })

  // 切换步骤时保留当前草稿的输入，只有换草稿才按 draft_id 重建编辑器。
  if (step !== 'draft' && step !== 'confirm') return null
  const busy = updateMutation.isPending || confirmMutation.isPending || reloadMutation.isPending
  const blocked = busy || conflict || !draft.draft_version || !!invalidList || invalidNumber

  return (
    <fieldset className="min-w-0 space-y-4" disabled={busy}>
      <h2 className="text-lg font-semibold text-gray-800">{step === 'draft' ? '草稿详情' : '确认前核对'}</h2>
      <div className="bg-gray-50 rounded-lg p-4 space-y-2">
        <p className="text-sm">
          <span className="font-medium text-gray-600">标题：</span>
          {draft.title}
        </p>
        <div>
          <label className="block text-sm font-medium text-gray-600 mb-1">摘要：</label>
          <textarea
            value={summary}
            aria-label="草稿摘要"
            onChange={e => setForm({ ...form, summary: e.target.value })}
            rows={3}
            className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
          />
        </div>
        <p className="text-sm">
          <span className="font-medium text-gray-600">大盘偏向：</span>
          {marketView.bias || '—'}
        </p>
        <p className="text-sm">
          <span className="font-medium text-gray-600">主线板块：</span>
          {(sectorView.main_themes || []).join('、') || '—'}
        </p>
        <p className="text-sm">
          <span className="font-medium text-gray-600">草稿 ID：</span>
          <code className="text-xs bg-white px-1 py-0.5 rounded border">{draft.draft_id}</code>
        </p>
      </div>
      {watchItems && <div className="border rounded-lg bg-white p-3 space-y-3">
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium text-gray-700">草稿观察清单（{watchItems.length} 项）</p>
          <button
            type="button"
            onClick={() =>
              syncDraftWatchItems([
                ...watchItems,
                {
                  subject_type: 'stock',
                  subject_code: '',
                  subject_name: '',
                  reason: '',
                },
              ])
            }
            className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
          >
            新增观察项
          </button>
        </div>
        {watchItems.map((item, index: number) => (
          <div key={index} className="grid grid-cols-1 md:grid-cols-[1fr_1fr_2fr_auto] gap-2 items-center">
            <input
              aria-label={`draft-watch-item-code-${index}`}
              value={item.subject_code || ''}
              onChange={e => {
                const next = [...watchItems]
                next[index] = { ...item, subject_code: e.target.value }
                syncDraftWatchItems(next)
              }}
              placeholder="标的代码"
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
            <input
              aria-label={`draft-watch-item-name-${index}`}
              value={item.subject_name || ''}
              onChange={e => {
                const next = [...watchItems]
                next[index] = { ...item, subject_name: e.target.value }
                syncDraftWatchItems(next)
              }}
              placeholder="标的名称"
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
            <input
              aria-label={`draft-watch-item-reason-${index}`}
              value={item.reason || ''}
              onChange={e => {
                const next = [...watchItems]
                next[index] = { ...item, reason: e.target.value }
                syncDraftWatchItems(next)
              }}
              placeholder="观察理由"
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
            <button
              type="button"
              onClick={() => syncDraftWatchItems(watchItems.filter((_, i) => i !== index))}
              className="text-xs text-red-600 hover:underline"
            >
              删除
            </button>
          </div>
        ))}
        {watchItems.length === 0 && (
          <p className="text-xs text-gray-400">暂无草稿观察项</p>
        )}
      </div>}
      {factCandidates && <div className="border rounded-lg bg-white p-3 space-y-3">
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium text-gray-700">候选客观检查项</p>
          <button
            type="button"
            onClick={() =>
              syncFactCandidates([
                ...factCandidates,
                { check_type: 'ret_1d_gte', label: '', params: { value: 0 } },
              ])
            }
            className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
          >
            新增候选项
          </button>
        </div>
        {factCandidates.map((check, index: number) => (
          <div key={index} className="grid grid-cols-1 md:grid-cols-[1fr_1fr_auto] gap-2 items-start">
            <select
              aria-label={`draft-fact-check-type-${index}`}
              value={check.check_type || 'ret_1d_gte'}
              onChange={e => {
                const next = [...factCandidates]
                next[index] = normalizeFactCheck(check, e.target.value)
                syncFactCandidates(next)
              }}
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            >
              {!FACT_CHECK_OPTIONS.includes(check.check_type) && (
                <option value={check.check_type}>原有检查（{check.check_type}）</option>
              )}
              {FACT_CHECK_OPTIONS.map(opt => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
            <input
              aria-label={`draft-fact-check-label-${index}`}
              value={check.label || ''}
              onChange={e => {
                const next = [...factCandidates]
                next[index] = { ...check, label: e.target.value }
                syncFactCandidates(next)
              }}
              placeholder="标签"
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
            <button
              type="button"
              onClick={() => syncFactCandidates(factCandidates.filter((_, i) => i !== index))}
              className="text-xs text-red-600 hover:underline"
            >
              删除
            </button>
            <FactCheckFields
              prefix={`draft-fact-check-${index}`}
              check={normalizeFactCheck(check)}
              onChange={nextCheck => {
                const next = [...factCandidates]
                next[index] = nextCheck
                syncFactCandidates(next)
              }}
            />
          </div>
        ))}
        {factCandidates.length === 0 && (
          <p className="text-xs text-gray-400">暂无候选客观检查项</p>
        )}
      </div>}
      {judgementCandidates && <div className="border rounded-lg bg-white p-3 space-y-3">
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium text-gray-700">候选主观判断项</p>
          <button
            type="button"
            onClick={() =>
              syncJudgementCandidates([
                ...judgementCandidates,
                { label: '', notes: '' },
              ])
            }
            className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
          >
            新增候选判断
          </button>
        </div>
        {judgementCandidates.map((check, index: number) => (
          <div key={index} className="grid grid-cols-1 md:grid-cols-[1fr_2fr_auto] gap-2 items-center">
            <select
              aria-label={`draft-judgement-check-template-${index}`}
              value={check.label || ''}
              onChange={e => {
                const next = [...judgementCandidates]
                next[index] = { ...check, label: e.target.value }
                syncJudgementCandidates(next)
              }}
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            >
              <option value="">选择模板</option>
              {JUDGEMENT_CHECK_TEMPLATES.map(opt => (
                <option key={opt} value={opt}>
                  {opt}
                </option>
              ))}
            </select>
            <input
              aria-label={`draft-judgement-check-label-${index}`}
              value={check.label || ''}
              onChange={e => {
                const next = [...judgementCandidates]
                next[index] = { ...check, label: e.target.value }
                syncJudgementCandidates(next)
              }}
              placeholder="判断项"
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
            <input
              aria-label={`draft-judgement-check-notes-${index}`}
              value={check.notes || ''}
              onChange={e => {
                const next = [...judgementCandidates]
                next[index] = { ...check, notes: e.target.value }
                syncJudgementCandidates(next)
              }}
              placeholder="备注"
              className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
            <button
              type="button"
              onClick={() => syncJudgementCandidates(judgementCandidates.filter((_, i) => i !== index))}
              className="text-xs text-red-600 hover:underline"
            >
              删除
            </button>
          </div>
        ))}
        {judgementCandidates.length === 0 && (
          <p className="text-xs text-gray-400">暂无候选主观判断项</p>
        )}
      </div>}
      <details className="border rounded-lg bg-gray-50 p-3">
        <summary className="cursor-pointer text-sm font-medium text-gray-700">
          高级 JSON 编辑
        </summary>
        <div className="mt-3 space-y-3">
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">Draft Watch Items JSON</label>
            <textarea
              aria-label="Draft Watch Items JSON"
              value={watchItemsText}
              onChange={e => setForm({ ...form, watchItemsText: e.target.value })}
              rows={8}
              className="w-full border border-gray-300 rounded-md px-3 py-2 text-xs font-mono bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">Fact Check Candidates JSON</label>
            <textarea
              aria-label="Fact Check Candidates JSON"
              value={factCandidatesText}
              onChange={e => setForm({ ...form, factCandidatesText: e.target.value })}
              rows={6}
              className="w-full border border-gray-300 rounded-md px-3 py-2 text-xs font-mono bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">Judgement Check Candidates JSON</label>
            <textarea
              aria-label="Judgement Check Candidates JSON"
              value={judgementCandidatesText}
              onChange={e => setForm({ ...form, judgementCandidatesText: e.target.value })}
              rows={6}
              className="w-full border border-gray-300 rounded-md px-3 py-2 text-xs font-mono bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
            />
          </div>
        </div>
      </details>
      {conflict ? (
        <div role="alert" className="space-y-2 text-amber-800 text-sm">
          <p>草稿已在其他地方修改。本次操作未生效，请先复制要保留的输入，再载入最新草稿核对。</p>
          <button
            type="button"
            className="border rounded-md bg-white px-3 py-1.5"
            onClick={() => {
              if (!dirty || window.confirm('重新载入将丢弃本页未保存的输入。确定继续吗？')) reloadMutation.mutate()
            }}
          >
            重新载入最新草稿
          </button>
        </div>
      ) : !draft.draft_version ? (
        <p role="alert" className="text-red-600 text-sm">缺少草稿版本，请核对服务版本并重新打开草稿。</p>
      ) : invalidList ? (
        <p role="alert" className="text-red-600 text-sm">请在「高级 JSON 编辑」中修正{invalidList}的格式。</p>
      ) : invalidNumber ? (
        <p role="alert" className="text-red-600 text-sm">请将客观检查的阈值填写为有效数字。</p>
      ) : legacyJudgements ? (
        <p role="status" className="text-amber-700 text-sm">旧版主观判断是纯文本。请手动保存草稿，原文将保留为判断项标题，再核对确认。</p>
      ) : dirty ? (
        <p role="status" className="text-amber-700 text-sm">有未保存的修改，请先手动保存草稿。</p>
      ) : (
        <p className="text-sm text-gray-600">
          {step === 'draft'
            ? '草稿已保存。请进入下方「2. 确认计划」核对。'
            : `确认后将生成 ${draft.trade_date} 的正式计划。同日已有的已确认计划将退回草稿状态。`}
        </p>
      )}
      {error && <p className="text-red-600 text-sm">{error}</p>}
      <div className="flex gap-2">
        <button
          onClick={() => updateMutation.mutate()}
          disabled={blocked}
          className="px-4 py-2 bg-white border border-gray-300 text-gray-700 rounded-md text-sm font-medium hover:border-gray-400 disabled:opacity-50"
        >
          {updateMutation.isPending ? '保存中...' : '保存草稿'}
        </button>
        {step === 'confirm' && (
          <button
            onClick={() => confirmMutation.mutate()}
            disabled={blocked || dirty || legacyJudgements}
            className="px-4 py-2 bg-green-600 text-white rounded-md text-sm font-medium hover:bg-green-700 disabled:opacity-50"
          >
            {confirmMutation.isPending ? '确认中...' : '确认计划'}
          </button>
        )}
      </div>
    </fieldset>
  )
}

function PlanEditor({
  plan,
  onUpdated,
}: {
  plan: PlanRecord
  onUpdated: (plan: PlanRecord) => Promise<void>
}) {
  const [title, setTitle] = useState(plan.title || '')
  const [marketBias, setMarketBias] = useState(plan.market_bias || '混沌')
  const [initialText] = useState(() => formatList(plan.watch_items_json))
  const [watchItemsText, setWatchItemsText] = useState(initialText)
  const items = useMemo(
    () => parseList<PlanWatchItem>(watchItemsText, canEditWatchItem),
    [watchItemsText],
  )
  const [error, setError] = useState<string | null>(null)

  function syncWatchItems(nextItems: PlanWatchItem[]) {
    setWatchItemsText(JSON.stringify(normalizeWatchItems(nextItems), null, 2))
  }

  const updateMutation = useMutation({
    mutationKey: planWriteKey(plan.trade_date),
    mutationFn: (items: PlanWatchItem[]) =>
      api.updatePlan(plan.plan_id, {
        title,
        market_bias: marketBias,
        watch_items: items,
        input_by: 'web',
      }),
    onSuccess: (nextPlan) => {
      setError(null)
      setWatchItemsText(formatList(nextPlan.watch_items_json))
      return onUpdated(nextPlan)
    },
    onError: (e: Error) => setError(e.message),
  })

  if (!items && watchItemsText === initialText) {
    return <p role="alert" className="text-sm text-red-600">无法读取观察清单，已停用本次编辑，原计划保持不变。</p>
  }

  const watchItems = items ? normalizeWatchItems(items) : []
  const invalidNumber = items && hasInvalidThreshold(items)
  return (
    <fieldset disabled={updateMutation.isPending} className="min-w-0 bg-gray-50 rounded-lg p-4 space-y-3">
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">计划标题</label>
        <input
          value={title}
          onChange={e => setTitle(e.target.value)}
          className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
      </div>
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">大盘偏向</label>
        <select
          value={marketBias}
          onChange={e => setMarketBias(e.target.value)}
          className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
        >
          {BIAS_OPTIONS.map(opt => (
            <option key={opt} value={opt}>
              {opt}
            </option>
          ))}
        </select>
      </div>
      <div hidden={!items}>
        <div className="flex items-center justify-between mb-2">
          <h3 className="text-sm font-medium text-gray-700">观察清单</h3>
          <button
            type="button"
            onClick={() =>
              syncWatchItems([
                ...watchItems,
                {
                  subject_type: 'stock',
                  subject_code: '',
                  subject_name: '',
                  reason: '',
                  fact_checks: [],
                  judgement_checks: [],
                  trigger_conditions: [],
                  invalidations: [],
                  priority: watchItems.length + 1,
                },
              ])
            }
            className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
          >
            新增条目
          </button>
        </div>
        <div className="space-y-3">
          {watchItems.length === 0 && (
            <p className="text-xs text-gray-500">暂无观察对象，可新增条目。</p>
          )}
          {watchItems.map((item, index: number) => (
            <div key={index} className="border border-gray-200 rounded-lg bg-white p-3 space-y-2">
              <div className="flex items-center justify-between">
                <p className="text-xs font-semibold text-gray-700">条目 {index + 1}</p>
                <div className="flex items-center gap-3">
                  <label className="flex items-center gap-1 text-xs text-gray-500">
                    优先级
                    <input
                      aria-label={`watch-item-priority-${index}`}
                      type="number"
                      min={1}
                      value={item.priority || index + 1}
                      onChange={e => {
                        const next = [...watchItems]
                        next[index] = {
                          ...item,
                          priority: e.target.value === '' ? '' : Number(e.target.value),
                        }
                        syncWatchItems(next)
                      }}
                      className="w-16 border border-gray-300 rounded px-2 py-1 text-xs"
                    />
                  </label>
                  <button
                    type="button"
                    aria-label={`watch-item-move-up-${index}`}
                    disabled={index === 0}
                    onClick={() => syncWatchItems(moveItem(watchItems, index, index - 1))}
                    className="text-xs text-gray-600 hover:underline disabled:text-gray-300"
                  >
                    上移
                  </button>
                  <button
                    type="button"
                    aria-label={`watch-item-move-down-${index}`}
                    disabled={index === watchItems.length - 1}
                    onClick={() => syncWatchItems(moveItem(watchItems, index, index + 1))}
                    className="text-xs text-gray-600 hover:underline disabled:text-gray-300"
                  >
                    下移
                  </button>
                  <button
                    type="button"
                    onClick={() => syncWatchItems(watchItems.filter((_, i) => i !== index))}
                    className="text-xs text-red-600 hover:underline"
                  >
                    删除
                  </button>
                </div>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-3 md:items-end gap-2">
                <label className="flex min-w-0 flex-col gap-1 text-xs text-gray-600">
                  观察对象类型
                  <select
                    value={item.subject_type}
                    onChange={e => {
                      const next = [...watchItems]
                      next[index] = { ...item, subject_type: e.target.value }
                      syncWatchItems(next)
                    }}
                    className="min-w-0 border border-gray-300 rounded-md px-3 py-2 text-sm text-gray-800 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                  >
                    {item.subject_type && !SUBJECT_TYPE_OPTIONS.some(option => option.value === item.subject_type) && (
                      <option value={item.subject_type}>原有类型（{item.subject_type}）</option>
                    )}
                    {SUBJECT_TYPE_OPTIONS.map(option => (
                      <option key={option.value} value={option.value}>{option.label}</option>
                    ))}
                  </select>
                </label>
                <input
                  aria-label={`watch-item-code-${index}`}
                  value={item.subject_code || ''}
                  onChange={e => {
                    const next = [...watchItems]
                    next[index] = { ...item, subject_code: e.target.value }
                    syncWatchItems(next)
                  }}
                  placeholder="标的代码"
                  className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
                <input
                  aria-label={`watch-item-name-${index}`}
                  value={item.subject_name || ''}
                  onChange={e => {
                    const next = [...watchItems]
                    next[index] = { ...item, subject_name: e.target.value }
                    syncWatchItems(next)
                  }}
                  placeholder="标的名称"
                  className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                />
              </div>
              <textarea
                aria-label={`watch-item-reason-${index}`}
                value={item.reason || ''}
                onChange={e => {
                  const next = [...watchItems]
                  next[index] = { ...item, reason: e.target.value }
                  syncWatchItems(next)
                }}
                rows={2}
                placeholder="观察理由"
                className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
              <div className="text-xs text-gray-500">
                fact_checks: {(item.fact_checks || []).length} 项，judgement_checks: {(item.judgement_checks || []).length} 项
              </div>
              <div className="border-t pt-2 space-y-2">
                <div className="flex items-center justify-between">
                  <p className="text-xs font-medium text-gray-700">客观检查项</p>
                  <button
                    type="button"
                    onClick={() => {
                      const next = [...watchItems]
                      next[index] = {
                        ...item,
                        fact_checks: [
                          ...(item.fact_checks || []),
                          { check_type: 'ret_1d_gte', label: '', params: { value: 0 } },
                        ],
                      }
                      syncWatchItems(next)
                    }}
                    className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
                  >
                    新增检查项
                  </button>
                </div>
                {(item.fact_checks || []).length === 0 && (
                  <p className="text-xs text-gray-400">暂无 fact check</p>
                )}
                {(item.fact_checks || []).map((check, checkIndex: number) => (
                  <div key={checkIndex} className="grid grid-cols-1 md:grid-cols-[1fr_1fr_auto] gap-2 items-start">
                    <select
                      aria-label={`fact-check-type-${index}-${checkIndex}`}
                      value={check.check_type || 'ret_1d_gte'}
                      onChange={e => {
                        const next = [...watchItems]
                        const nextChecks = [...(item.fact_checks || [])]
                        nextChecks[checkIndex] = normalizeFactCheck(check, e.target.value)
                        next[index] = { ...item, fact_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                      className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    >
                      {!FACT_CHECK_OPTIONS.includes(check.check_type) && (
                        <option value={check.check_type}>原有检查（{check.check_type}）</option>
                      )}
                      {FACT_CHECK_OPTIONS.map(opt => (
                        <option key={opt} value={opt}>
                          {opt}
                        </option>
                      ))}
                    </select>
                    <input
                      aria-label={`fact-check-label-${index}-${checkIndex}`}
                      value={check.label || ''}
                      onChange={e => {
                        const next = [...watchItems]
                        const nextChecks = [...(item.fact_checks || [])]
                        nextChecks[checkIndex] = { ...check, label: e.target.value }
                        next[index] = { ...item, fact_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                      placeholder="标签"
                      className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const next = [...watchItems]
                        const nextChecks = (item.fact_checks || []).filter((_, i: number) => i !== checkIndex)
                        next[index] = { ...item, fact_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                      className="text-xs text-red-600 hover:underline"
                    >
                      删除
                    </button>
                    <div className="flex items-center gap-3 text-xs text-gray-500 md:col-span-3">
                      <label className="flex items-center gap-1">
                        检查项优先级
                        <input
                          aria-label={`fact-check-priority-${index}-${checkIndex}`}
                          type="number"
                          min={1}
                          value={check.priority || checkIndex + 1}
                          onChange={e => {
                            const next = [...watchItems]
                            const nextChecks = [...(item.fact_checks || [])]
                            nextChecks[checkIndex] = {
                              ...check,
                              priority: e.target.value === '' ? '' : Number(e.target.value),
                            }
                            next[index] = { ...item, fact_checks: nextChecks }
                            syncWatchItems(next)
                          }}
                          className="w-16 border border-gray-300 rounded px-2 py-1 text-xs"
                        />
                      </label>
                      <button
                        type="button"
                        aria-label={`fact-check-move-up-${index}-${checkIndex}`}
                        disabled={checkIndex === 0}
                        onClick={() => {
                          const next = [...watchItems]
                          const nextChecks = moveItem(item.fact_checks || [], checkIndex, checkIndex - 1)
                          next[index] = { ...item, fact_checks: nextChecks }
                          syncWatchItems(next)
                        }}
                        className="text-xs text-gray-600 hover:underline disabled:text-gray-300"
                      >
                        上移
                      </button>
                      <button
                        type="button"
                        aria-label={`fact-check-move-down-${index}-${checkIndex}`}
                        disabled={checkIndex === (item.fact_checks || []).length - 1}
                        onClick={() => {
                          const next = [...watchItems]
                          const nextChecks = moveItem(item.fact_checks || [], checkIndex, checkIndex + 1)
                          next[index] = { ...item, fact_checks: nextChecks }
                          syncWatchItems(next)
                        }}
                        className="text-xs text-gray-600 hover:underline disabled:text-gray-300"
                      >
                        下移
                      </button>
                    </div>
                    <FactCheckFields
                      prefix={`fact-check-${index}-${checkIndex}`}
                      check={normalizeFactCheck(check)}
                      onChange={nextCheck => {
                        const next = [...watchItems]
                        const nextChecks = [...(item.fact_checks || [])]
                        nextChecks[checkIndex] = nextCheck
                        next[index] = { ...item, fact_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                    />
                  </div>
                ))}
              </div>
              <div className="border-t pt-2 space-y-2">
                <div className="flex items-center justify-between">
                  <p className="text-xs font-medium text-gray-700">主观判断项</p>
                  <button
                    type="button"
                    onClick={() => {
                      const next = [...watchItems]
                      next[index] = {
                        ...item,
                        judgement_checks: [
                          ...(item.judgement_checks || []),
                          { label: '', notes: '' },
                        ],
                      }
                      syncWatchItems(next)
                    }}
                    className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
                  >
                    新增判断项
                  </button>
                </div>
                {(item.judgement_checks || []).length === 0 && (
                  <p className="text-xs text-gray-400">暂无 judgement check</p>
                )}
                {(item.judgement_checks || []).map((check, checkIndex: number) => (
                  <div key={checkIndex} className="grid grid-cols-1 md:grid-cols-[1fr_2fr_auto] gap-2 items-center">
                    <select
                      aria-label={`judgement-check-template-${index}-${checkIndex}`}
                      value={check.label || ''}
                      onChange={e => {
                        const next = [...watchItems]
                        const nextChecks = [...(item.judgement_checks || [])]
                        nextChecks[checkIndex] = { ...check, label: e.target.value }
                        next[index] = { ...item, judgement_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                      className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    >
                      <option value="">选择模板</option>
                      {JUDGEMENT_CHECK_TEMPLATES.map(opt => (
                        <option key={opt} value={opt}>
                          {opt}
                        </option>
                      ))}
                    </select>
                    <input
                      aria-label={`judgement-check-label-${index}-${checkIndex}`}
                      value={check.label || ''}
                      onChange={e => {
                        const next = [...watchItems]
                        const nextChecks = [...(item.judgement_checks || [])]
                        nextChecks[checkIndex] = { ...check, label: e.target.value }
                        next[index] = { ...item, judgement_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                      placeholder="判断项"
                      className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    <input
                      aria-label={`judgement-check-notes-${index}-${checkIndex}`}
                      value={check.notes || ''}
                      onChange={e => {
                        const next = [...watchItems]
                        const nextChecks = [...(item.judgement_checks || [])]
                        nextChecks[checkIndex] = { ...check, notes: e.target.value }
                        next[index] = { ...item, judgement_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                      placeholder="备注"
                      className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const next = [...watchItems]
                        const nextChecks = (item.judgement_checks || []).filter((_, i: number) => i !== checkIndex)
                        next[index] = { ...item, judgement_checks: nextChecks }
                        syncWatchItems(next)
                      }}
                      className="text-xs text-red-600 hover:underline"
                    >
                      删除
                    </button>
                  </div>
                ))}
              </div>
              <div className="border-t pt-2 space-y-2">
                <div className="flex items-center justify-between">
                  <p className="text-xs font-medium text-gray-700">触发条件</p>
                  <button
                    type="button"
                    onClick={() => {
                      const next = [...watchItems]
                      next[index] = {
                        ...item,
                        trigger_conditions: [...(item.trigger_conditions || []), ''],
                      }
                      syncWatchItems(next)
                    }}
                    className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
                  >
                    新增触发条件
                  </button>
                </div>
                {(item.trigger_conditions || []).length === 0 && (
                  <p className="text-xs text-gray-400">暂无 trigger condition</p>
                )}
                {(item.trigger_conditions || []).map((condition, conditionIndex: number) => (
                  <div key={conditionIndex} className="grid grid-cols-1 md:grid-cols-[1fr_auto] gap-2 items-center">
                    <input
                      aria-label={`trigger-condition-${index}-${conditionIndex}`}
                      value={condition}
                      onChange={e => {
                        const next = [...watchItems]
                        const nextConditions = [...(item.trigger_conditions || [])]
                        nextConditions[conditionIndex] = e.target.value
                        next[index] = { ...item, trigger_conditions: nextConditions }
                        syncWatchItems(next)
                      }}
                      placeholder="触发条件"
                      className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const next = [...watchItems]
                        const nextConditions = (item.trigger_conditions || []).filter((_, i: number) => i !== conditionIndex)
                        next[index] = { ...item, trigger_conditions: nextConditions }
                        syncWatchItems(next)
                      }}
                      className="text-xs text-red-600 hover:underline"
                    >
                      删除
                    </button>
                  </div>
                ))}
              </div>
              <div className="border-t pt-2 space-y-2">
                <div className="flex items-center justify-between">
                  <p className="text-xs font-medium text-gray-700">失效条件</p>
                  <button
                    type="button"
                    onClick={() => {
                      const next = [...watchItems]
                      next[index] = {
                        ...item,
                        invalidations: [...(item.invalidations || []), ''],
                      }
                      syncWatchItems(next)
                    }}
                    className="text-xs px-2 py-1 bg-white border border-gray-300 rounded hover:border-gray-400"
                  >
                    新增失效条件
                  </button>
                </div>
                {(item.invalidations || []).length === 0 && (
                  <p className="text-xs text-gray-400">暂无 invalidation</p>
                )}
                {(item.invalidations || []).map((condition, conditionIndex: number) => (
                  <div key={conditionIndex} className="grid grid-cols-1 md:grid-cols-[1fr_auto] gap-2 items-center">
                    <input
                      aria-label={`invalidation-${index}-${conditionIndex}`}
                      value={condition}
                      onChange={e => {
                        const next = [...watchItems]
                        const nextConditions = [...(item.invalidations || [])]
                        nextConditions[conditionIndex] = e.target.value
                        next[index] = { ...item, invalidations: nextConditions }
                        syncWatchItems(next)
                      }}
                      placeholder="失效条件"
                      className="border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const next = [...watchItems]
                        const nextConditions = (item.invalidations || []).filter((_, i: number) => i !== conditionIndex)
                        next[index] = { ...item, invalidations: nextConditions }
                        syncWatchItems(next)
                      }}
                      className="text-xs text-red-600 hover:underline"
                    >
                      删除
                    </button>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
      <details className="border rounded-lg bg-gray-50 p-3">
        <summary className="cursor-pointer text-sm font-medium text-gray-700">
          高级 JSON 编辑
        </summary>
        <div className="mt-3">
          <label className="block text-sm font-medium text-gray-700 mb-1">
            Watch Items JSON
          </label>
          <textarea
            aria-label="Watch Items JSON"
            value={watchItemsText}
            onChange={e => setWatchItemsText(e.target.value)}
            rows={12}
            className="w-full border border-gray-300 rounded-md px-3 py-2 text-xs font-mono bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
          />
          <p className="text-xs text-gray-500 mt-1">
            直接编辑执行清单，包含 `fact_checks` / `judgement_checks`。
          </p>
        </div>
      </details>
      {!items && <p role="alert" className="text-red-600 text-sm">watch_items JSON 格式无效</p>}
      {invalidNumber && <p role="alert" className="text-red-600 text-sm">请将客观检查的阈值填写为有效数字。</p>}
      {error && <p className="text-red-600 text-sm">{error}</p>}
      <button
        onClick={() => items && updateMutation.mutate(items)}
        disabled={updateMutation.isPending || !items || !!invalidNumber}
        className="px-4 py-2 bg-white border border-gray-300 text-gray-700 rounded-md text-sm font-medium hover:border-gray-400 disabled:opacity-50"
      >
        {updateMutation.isPending ? '保存中...' : '保存计划'}
      </button>
    </fieldset>
  )
}

function DiagnoseView({ plan }: { plan: PlanRecord }) {
  const { data: diagnostics, isFetching, isError } = useQuery({
    queryKey: ['plan-diagnostics', plan.plan_id],
    queryFn: () => api.getPlanDiagnostics(plan.plan_id),
  })

  if (isFetching) return <p className="text-sm text-gray-500">诊断加载中...</p>
  if (isError) return <p role="alert">诊断查询失败，请稍后重试。</p>
  if (!diagnostics) return <p className="text-sm text-gray-500">无诊断数据</p>

  const items: PlanDiagnosticsItem[] = diagnostics.items_json || []

  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold text-gray-800">诊断面板</h2>
      <div className="grid grid-cols-3 gap-3">
        <div className="bg-green-50 rounded-lg p-3 text-center">
          <p className="text-2xl font-bold text-green-700">{diagnostics.data_ready_count}</p>
          <p className="text-xs text-green-600 mt-1">数据就绪</p>
        </div>
        <div className="bg-orange-50 rounded-lg p-3 text-center">
          <p className="text-2xl font-bold text-orange-700">{diagnostics.missing_data_count}</p>
          <p className="text-xs text-orange-600 mt-1">数据缺失</p>
        </div>
        <div className="bg-gray-50 rounded-lg p-3 text-center">
          <p className="text-2xl font-bold text-gray-600">{diagnostics.unsupported_check_count}</p>
          <p className="text-xs text-gray-500 mt-1">暂不支持</p>
        </div>
      </div>

      {items.length > 0 && (
        <div className="space-y-3">
          <p className="text-sm font-medium text-gray-700">逐项诊断</p>
          {items.map((item, i: number) => {
            const factResults: PlanFactCheckResult[] = item.fact_check_results || []
            const judgementChecks: Array<PlanJudgementCheck | string> = item.judgement_checks || []
            const missingDependencies = item.missing_dependencies || []
            const unsupportedChecks = item.unsupported_checks || []
            return (
              <div key={i} className="border rounded-lg p-4 bg-white space-y-3">
                <div className="flex items-center gap-2">
                  <span
                    className={`w-2 h-2 rounded-full ${
                      item.data_ready ? 'bg-green-500' : 'bg-orange-400'
                    }`}
                  />
                  <span className="font-medium text-sm text-gray-800">
                    {item.subject_name || item.subject_code || `条目 ${i + 1}`}
                  </span>
                </div>

                {factResults.length > 0 && (
                  <div>
                    <p className="text-xs text-gray-500 mb-1 uppercase tracking-wide">
                      客观核查项
                    </p>
                    <div className="space-y-1">
                      {factResults.map((fc, j: number) => {
                        const cfg = RESULT_CONFIG[fc.result] ?? {
                          label: fc.result,
                          className: 'bg-gray-100 text-gray-600',
                        }
                        return (
                          <div key={j} className="flex items-center gap-2 text-sm">
                            <span className={`px-2 py-0.5 rounded text-xs font-medium ${cfg.className}`}>
                              {cfg.label}
                            </span>
                            <span className="text-gray-700">{fc.label}</span>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                )}

                {judgementChecks.length > 0 && (
                  <div>
                    <p className="text-xs text-gray-500 mb-1 uppercase tracking-wide">
                      主观判断项（需人工判断）
                    </p>
                    <div className="space-y-1">
                      {judgementChecks.map((jc, j: number) => (
                        <div key={j} className="flex items-center gap-2 text-sm">
                          <span className="px-2 py-0.5 rounded text-xs font-medium bg-purple-50 text-purple-700 border border-purple-200">
                            需人工判断
                          </span>
                          <span className="text-gray-700">{typeof jc === 'string' ? jc : jc.label}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {missingDependencies.length > 0 && (
                  <p className="text-xs text-orange-600">
                    缺失数据：{missingDependencies.join('、')}
                  </p>
                )}
                {unsupportedChecks.length > 0 && (
                  <p className="text-xs text-gray-500">
                    暂不支持：{unsupportedChecks.join('、')}
                  </p>
                )}
              </div>
            )
          })}
        </div>
      )}

      <div className="bg-blue-50 rounded p-3 text-xs text-blue-700">
        诊断生成于 {diagnostics.generated_at}，共 {diagnostics.watch_item_count} 个观察标的，
        客观核查项 {diagnostics.fact_check_count} 个，主观判断项 {diagnostics.judgement_check_count} 个。
      </div>
    </div>
  )
}

function ReviewStep({
  plan,
  active,
  onReviewed,
}: {
  plan: PlanRecord
  active: boolean
  onReviewed: (review: PlanReviewRecord) => Promise<void>
}) {
  const [summary, setSummary] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  const reviewMutation = useMutation({
    mutationKey: planWriteKey(plan.trade_date),
    mutationFn: () =>
      api.reviewPlan(plan.plan_id, {
        trade_date: plan.trade_date,
        outcome_summary: summary || '待补充',
        input_by: 'web',
      }),
    onSuccess: (review) => {
      setError(null)
      setDone(true)
      return onReviewed(review)
    },
    onError: (e: Error) => setError(e.message),
  })

  if (!active) return null
  if (done) {
    return (
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-gray-800">复盘</h2>
        <div className="bg-green-50 border border-green-200 rounded-lg p-4 text-green-800 text-sm">
          复盘已写入，计划状态已更新为「已复盘」。
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold text-gray-800">复盘</h2>
      <div className="bg-gray-50 rounded-lg p-4 text-sm space-y-1">
        <p>
          <span className="font-medium text-gray-600">计划 ID：</span>
          <code className="text-xs bg-white px-1 py-0.5 rounded border">{plan.plan_id}</code>
        </p>
        <p>
          <span className="font-medium text-gray-600">交易日：</span>
          {plan.trade_date}
        </p>
        <p>
          <span className="font-medium text-gray-600">状态：</span>
          {plan.status}
        </p>
      </div>
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">
          复盘总结（outcome_summary）
        </label>
        <textarea
          value={summary}
          onChange={e => setSummary(e.target.value)}
          disabled={reviewMutation.isPending}
          rows={4}
          placeholder="计划整体执行情况、命中/偏差、下次改进方向..."
          className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
      </div>
      {error && <p className="text-red-600 text-sm">{error}</p>}
      <button
        onClick={() => reviewMutation.mutate()}
        disabled={reviewMutation.isPending}
        className="px-4 py-2 bg-indigo-600 text-white rounded-md text-sm font-medium hover:bg-indigo-700 disabled:opacity-50"
      >
        {reviewMutation.isPending ? '提交中...' : '提交复盘'}
      </button>
    </div>
  )
}

function ObservationEditor({
  observation,
  onUpdated,
}: {
  observation: PlanObservationRecord
  onUpdated: (observation: PlanObservationRecord) => void
}) {
  const initialJudgements = (() => {
    try {
      const value = JSON.parse(observation.judgements_json || '[]')
      return Array.isArray(value) ? value.join('\n') : ''
    } catch {
      return ''
    }
  })()
  const [title, setTitle] = useState(observation.title || '')
  const [judgements, setJudgements] = useState(initialJudgements)
  const [error, setError] = useState<string | null>(null)

  const updateMutation = useMutation({
    mutationFn: () =>
      api.updatePlanObservation(observation.observation_id, {
        title,
        judgements: judgements
          .split('\n')
          .map(item => item.trim())
          .filter(Boolean),
        input_by: 'web',
      }),
    onSuccess: (nextObservation) => {
      setError(null)
      onUpdated(nextObservation)
    },
    onError: (e: Error) => setError(e.message),
  })

  return (
    <div className="bg-white border rounded-lg p-3 space-y-3">
      <p className="text-xs font-semibold text-gray-700">编辑 observation</p>
      <div>
        <label className="block text-xs font-medium text-gray-600 mb-1">标题</label>
        <input
          value={title}
          onChange={e => setTitle(e.target.value)}
          className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
      </div>
      <div>
        <label className="block text-xs font-medium text-gray-600 mb-1">判断项（每行一条）</label>
        <textarea
          value={judgements}
          onChange={e => setJudgements(e.target.value)}
          rows={4}
          className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
      </div>
      {error && <p className="text-red-600 text-xs">{error}</p>}
      <button
        onClick={() => updateMutation.mutate()}
        disabled={updateMutation.isPending}
        className="px-3 py-2 bg-white border border-gray-300 text-gray-700 rounded-md text-sm font-medium hover:border-gray-400 disabled:opacity-50"
      >
        {updateMutation.isPending ? '保存中...' : '保存 observation'}
      </button>
    </div>
  )
}

function RecentObjectsPanel({
  date,
  enabled,
  selectionLocked,
  onSelectDraft,
  onSelectPlan,
  onObservationUpdated,
}: {
  date: string
  enabled: boolean
  selectionLocked: boolean
  onSelectDraft: (draft: PlanDraftRecord) => void
  onSelectPlan: (plan: PlanRecord) => void
  onObservationUpdated: (observation: PlanObservationRecord) => void
}) {
  const [selectedObservation, setSelectedObservation] = useState<PlanObservationRecord | null>(null)
  const { data: observations } = useQuery({
    queryKey: ['plan-observations', date],
    queryFn: () => api.listPlanObservations(date, 8),
    enabled,
  })
  const { data: drafts } = useQuery({
    queryKey: ['plan-drafts', date],
    queryFn: () => api.listPlanDrafts(date, 8),
    enabled,
  })
  const { data: plans } = useQuery({
    queryKey: ['plans', date],
    queryFn: () => api.listPlans(date, 8),
    enabled,
  })

  return (
    <aside className="bg-gray-50 border border-gray-200 rounded-lg p-4 space-y-5">
      <div>
        <h2 className="text-sm font-semibold text-gray-800 mb-2">当日观察</h2>
        <div className="space-y-2">
          {(observations || []).length === 0 && <p className="text-xs text-gray-500">暂无 observation</p>}
          {(observations || []).map((obs) => (
            <button
              key={obs.observation_id}
              onClick={() => setSelectedObservation(obs)}
              className={`w-full text-left text-xs bg-white border rounded px-3 py-2 hover:border-blue-400 hover:bg-blue-50 ${
                selectedObservation?.observation_id === obs.observation_id ? 'border-blue-400 bg-blue-50' : ''
              }`}
            >
              <p className="font-medium text-gray-800">{obs.title || obs.source_type}</p>
              <p className="text-gray-500 mt-1">{obs.source_type}</p>
            </button>
          ))}
          {selectedObservation && (
            <ObservationEditor
              key={selectedObservation.observation_id}
              observation={selectedObservation}
              onUpdated={(nextObservation) => {
                setSelectedObservation(nextObservation)
                onObservationUpdated(nextObservation)
              }}
            />
          )}
        </div>
      </div>

      <div>
        <h2 className="text-sm font-semibold text-gray-800 mb-2">最近草稿</h2>
        <div className="space-y-2">
          {(drafts || []).length === 0 && <p className="text-xs text-gray-500">暂无 draft</p>}
          {(drafts || []).map((item) => (
            <button
              key={item.draft_id}
              disabled={selectionLocked}
              onClick={() => onSelectDraft(item)}
              className="w-full text-left text-xs bg-white border rounded px-3 py-2 hover:border-blue-400 hover:bg-blue-50"
            >
              <p className="font-medium text-gray-800">{item.title || item.draft_id}</p>
              <p className="text-gray-500 mt-1">{item.status}</p>
            </button>
          ))}
        </div>
      </div>

      <div>
        <h2 className="text-sm font-semibold text-gray-800 mb-2">最近计划</h2>
        <div className="space-y-2">
          {(plans || []).length === 0 && <p className="text-xs text-gray-500">暂无 plan</p>}
          {(plans || []).map((item) => (
            <button
              key={item.plan_id}
              disabled={selectionLocked}
              onClick={() => onSelectPlan(item)}
              className="w-full text-left text-xs bg-white border rounded px-3 py-2 hover:border-green-400 hover:bg-green-50"
            >
              <p className="font-medium text-gray-800">{item.title || item.plan_id}</p>
              <p className="text-gray-500 mt-1">{item.status}</p>
            </button>
          ))}
        </div>
      </div>
    </aside>
  )
}

export default function PlanWorkbench() {
  const { date } = useParams<{ date: string }>()
  const activeDate = date || localDateString()
  return <PlanWorkbenchDay key={activeDate} activeDate={activeDate} />
}

function PlanWorkbenchDay({ activeDate }: { activeDate: string }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const writePending = useIsMutating({ mutationKey: planWriteKey(activeDate) }) > 0

  const [step, setStep] = useState<Step>('draft')
  const [draft, setDraft] = useState<PlanDraftRecord | null>(null)
  const [plan, setPlan] = useState<PlanRecord | null>(null)
  const [loadSidebar, setLoadSidebar] = useState(false)
  const sidebarRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.IntersectionObserver === 'undefined') {
      queueMicrotask(() => setLoadSidebar(true))
      return
    }
    const observer = new window.IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            setLoadSidebar(true)
            observer.disconnect()
            break
          }
        }
      },
      { rootMargin: '240px 0px' }
    )
    if (sidebarRef.current) observer.observe(sidebarRef.current)
    return () => observer.disconnect()
  }, [])

  function handleDraftCreated(d: PlanDraftRecord) {
    setDraft(d)
    queryClient.invalidateQueries({ queryKey: ['plan-draft', activeDate] })
    queryClient.invalidateQueries({ queryKey: ['plan-observations', activeDate] })
    queryClient.invalidateQueries({ queryKey: ['plan-drafts', activeDate] })
  }

  // 先取消可能迟到的旧列表请求，再以保存回执更新当前表单与最近列表。
  async function handleDraftUpdated(updated: PlanDraftRecord) {
    const queryKey = ['plan-drafts', updated.trade_date]
    await queryClient.cancelQueries({ queryKey, exact: true })
    setDraft(current => current?.draft_id === updated.draft_id ? updated : current)
    queryClient.setQueryData<PlanDraftRecord[]>(queryKey, (rows = []) =>
      [updated, ...rows.filter(item => item.draft_id !== updated.draft_id)].slice(0, 8)
    )
  }

  async function handleConfirmed(p: PlanRecord) {
    const queryKey = ['plans', p.trade_date]
    await queryClient.cancelQueries({ queryKey, exact: true })
    // 确认回执先入列表。若用户立即复盘，取消后台刷新时仍能保留新计划。
    queryClient.setQueryData<PlanRecord[]>(queryKey, (rows = []) => [
      p,
      ...rows.filter(row => row.plan_id !== p.plan_id).map(row =>
        row.trade_date === p.trade_date && row.status === 'confirmed' ? { ...row, status: 'draft' } : row
      ),
    ].slice(0, 8))
    setPlan(p)
    setStep('diagnose')
    void queryClient.invalidateQueries({ queryKey, exact: true })
  }

  async function handlePlanUpdated(updated: PlanRecord) {
    const queryKey = ['plans', updated.trade_date]
    await queryClient.cancelQueries({ queryKey, exact: true })
    setPlan(current => current?.plan_id === updated.plan_id ? updated : current)
    queryClient.setQueryData<PlanRecord[]>(queryKey, (rows = []) =>
      [updated, ...rows.filter(item => item.plan_id !== updated.plan_id)].slice(0, 8)
    )
    const diagnosis = { queryKey: ['plan-diagnostics', updated.plan_id], exact: true }
    await queryClient.cancelQueries(diagnosis)
    await queryClient.invalidateQueries(diagnosis)
  }

  async function handleReviewed(review: PlanReviewRecord) {
    const queryKey = ['plans', activeDate]
    await queryClient.cancelQueries({ queryKey, exact: true })
    const markReviewed = (item: PlanRecord) =>
      item.plan_id === review.plan_id ? { ...item, status: 'reviewed' } : item
    setPlan(current => current && markReviewed(current))
    queryClient.setQueryData<PlanRecord[]>(queryKey, rows => rows?.map(markReviewed))
  }

  return (
    <div>
      <div className="flex items-center gap-4 mb-6">
        <h1 className="text-2xl font-bold text-gray-900">计划工作台</h1>
        <div className="flex items-center gap-2">
          <label className="text-sm text-gray-600">交易日：</label>
          <input
            type="date"
            aria-label="交易日"
            disabled={writePending}
            value={activeDate}
            onChange={e => {
              if (!writePending && e.target.value) navigate(`/plans/${e.target.value}`)
            }}
            className="border border-gray-300 rounded-md px-2 py-1 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
          />
        </div>
      </div>

      <StepIndicator current={step} planId={plan?.plan_id} />

      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_320px] gap-6">
        <fieldset disabled={writePending} className="min-w-0 bg-white rounded-lg border border-gray-200 p-6">
          {step === 'draft' && !draft && (
            <DraftStep date={activeDate} onDraftCreated={handleDraftCreated} />
          )}
          {draft && (
            <DraftView
              key={draft.draft_id}
              draft={draft}
              step={step}
              onUpdated={handleDraftUpdated}
              onConfirm={handleConfirmed}
            />
          )}
          {step === 'confirm' && !draft && (
            <p className="text-sm text-gray-500">
              请先在「草稿」步骤生成草稿。
            </p>
          )}
          {/* 同一计划切换步骤时保留编辑内容和提交状态，换计划时一起重建。 */}
          {plan && (step === 'diagnose' || step === 'review') && (
            <div key={plan.plan_id} className="space-y-4">
              <PlanEditor plan={plan} onUpdated={handlePlanUpdated} />
              {step === 'diagnose' && (
                <>
                  <DiagnoseView plan={plan} />
                  <button
                    onClick={() => setStep('review')}
                    className="px-4 py-2 bg-indigo-600 text-white rounded-md text-sm font-medium hover:bg-indigo-700"
                  >
                    进入复盘 →
                  </button>
                </>
              )}
              <ReviewStep plan={plan} active={step === 'review'} onReviewed={handleReviewed} />
            </div>
          )}
          {step === 'diagnose' && !plan && (
            <p className="text-sm text-gray-500">请先确认计划后再查看诊断。</p>
          )}
          {step === 'review' && !plan && (
            <p className="text-sm text-gray-500">请先确认计划后再提交复盘。</p>
          )}
        </fieldset>

        <div ref={sidebarRef}>
          <RecentObjectsPanel
            date={activeDate}
            enabled={loadSidebar}
            selectionLocked={writePending}
            onObservationUpdated={() => {
              queryClient.invalidateQueries({ queryKey: ['plan-observations', activeDate] })
            }}
            onSelectDraft={(selected) => {
              // 同一草稿的旧表单不能借用后台刷新后的版本号覆盖新内容。
              setDraft(current => current?.draft_id === selected.draft_id ? current : selected)
              setPlan(null)
              setStep('confirm')
            }}
            onSelectPlan={(selected) => {
              setPlan(selected)
              setDraft(null)
              setStep(selected.status === 'reviewed' ? 'review' : 'diagnose')
            }}
          />
        </div>
      </div>

      <div className="mt-4 flex gap-2">
        {STEPS.map((s, i) => {
          const canGo =
            s.key === 'draft' ||
            (s.key === 'confirm' && !!draft) ||
            (s.key === 'diagnose' && !!plan) ||
            (s.key === 'review' && !!plan)
          return (
            <button
              key={s.key}
              onClick={() => canGo && setStep(s.key)}
              disabled={!canGo || writePending}
              className={`text-xs px-3 py-1 rounded border transition-colors ${
                step === s.key
                  ? 'border-blue-500 text-blue-600 bg-blue-50'
                  : canGo
                  ? 'border-gray-300 text-gray-600 hover:border-gray-400'
                  : 'border-gray-200 text-gray-300 cursor-not-allowed'
              }`}
            >
              {i + 1}. {s.label}
            </button>
          )
        })}
      </div>
    </div>
  )
}
