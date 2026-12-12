import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { type StepProps, Section, Row, PrefillBanner, Metric, SelectField, TextField, NumberField, TextareaField, TeacherNotesPanel } from './widgets'
import CognitionPanel from './CognitionPanel'
import MarginIndexCorrelation from './MarginIndexCorrelation'
import { get, set } from './formState'
import { api } from '../../lib/api'
import type { ResearchCoverageRow, ResearchCoverageIndustryRow } from '../../lib/types'

const TREND = [
  { value: '主升', label: '主升' },
  { value: '震荡', label: '震荡' },
  { value: '下降', label: '下降' },
]
const MA5W = [
  { value: '线上', label: '5周均线上' },
  { value: '线下', label: '5周均线下' },
]
const VOL_CHANGE = [
  { value: '放量', label: '放量' },
  { value: '缩量', label: '缩量' },
  { value: '持平', label: '持平' },
]
const VOL_VS = [
  { value: '高于', label: '高于' },
  { value: '低于', label: '低于' },
  { value: '持平', label: '持平' },
]
const POSITION = [
  { value: '空仓', label: '空仓' },
  { value: '1成', label: '1成' },
  { value: '2成', label: '2成' },
  { value: '3成', label: '3成' },
  { value: '5成', label: '5成' },
  { value: '7成', label: '7成' },
  { value: '满仓', label: '满仓' },
]

const AMOUNT_THRESHOLD = 0.05
const INDUSTRY_DISPLAY_CAP = 8  // 行业热度条展示上限（与后端 collector.INDUSTRY_DISPLAY_CAP 对齐）

function deriveVolChange(cur: number | null | undefined, prev: number | null | undefined): string {
  if (cur == null || prev == null || prev === 0) return ''
  const ratio = (cur - prev) / prev
  if (ratio > AMOUNT_THRESHOLD) return '放量'
  if (ratio < -AMOUNT_THRESHOLD) return '缩量'
  return '持平'
}

function deriveVolVs(cur: number | null | undefined, avg: number | null | undefined): string {
  if (cur == null || avg == null || avg === 0) return ''
  const ratio = (cur - avg) / avg
  if (ratio > AMOUNT_THRESHOLD) return '高于'
  if (ratio < -AMOUNT_THRESHOLD) return '低于'
  return '持平'
}

const RANGE_OPTIONS = [
  { label: '当日', days: 0 },
  { label: '近5日', days: 5 },
  { label: '近10日', days: 10 },
  { label: '近30日', days: 30 },
] as const

// 成交量较昨日徽章（A股色：红=放量/热，绿=缩量/冷，灰=持平）。与「成交量对比·较昨日」字段同源 deriveVolChange。
const VOL_BADGE: Record<string, string> = {
  放量: 'bg-red-100 text-red-600',
  缩量: 'bg-green-100 text-green-600',
  持平: 'bg-gray-100 text-gray-500',
}

// 评级方向徽章（A股色：红=利好/上调，绿=利空/下调）。无 icon 的「维持」走中性灰。
const DIRECTION_BADGE: Record<string, { icon: string; cls: string }> = {
  首次覆盖: { icon: '🆕', cls: 'bg-amber-100 text-amber-700' },
  上调: { icon: '📈', cls: 'bg-red-100 text-red-600' },
  下调: { icon: '📉', cls: 'bg-green-100 text-green-600' },
  维持: { icon: '', cls: 'bg-gray-100 text-gray-500' },
}

function CoveragePill({ row }: { row: ResearchCoverageRow }) {
  return (
    <span className="inline-flex items-center gap-1 px-2 py-1 rounded-full bg-blue-50 text-xs text-blue-700">
      <span className="font-medium">{row.stock_name || row.stock_code}</span>
      <span className="text-blue-400">{row.report_count}篇</span>
    </span>
  )
}

function IndustryHeatBar({ rows }: { rows: ResearchCoverageIndustryRow[] }) {
  if (!rows.length) return null
  const shown = rows.slice(0, INDUSTRY_DISPLAY_CAP)
  const extra = rows.length - shown.length
  return (
    <div className="mb-2 pb-2 border-b border-gray-100">
      <div className="text-xs font-medium text-gray-500 mb-1">行业热度</div>
      <div className="text-xs text-gray-600 leading-relaxed">
        {shown.map((b, i) => (
          <span key={b.industry}>
            {i > 0 && <span className="text-gray-300"> · </span>}
            <span className="text-gray-700">{b.industry}</span>
            <span className="text-gray-400"> {b.stock_count}只/{b.report_count}篇</span>
          </span>
        ))}
        {extra > 0 && <span className="text-gray-400"> …还有 {extra} 个</span>}
      </div>
    </div>
  )
}

function ResearchCoveragePanel({ date, todayItems, todayIndustry }: {
  date: string
  todayItems?: ResearchCoverageRow[]
  todayIndustry?: ResearchCoverageIndustryRow[]
}) {
  const [rangeDays, setRangeDays] = useState(0)
  const [result, setResult] = useState<{
    date: string
    days: number
    data: Awaited<ReturnType<typeof api.getResearchCoverage>> | null
  } | null>(null)
  useEffect(() => {
    if (rangeDays === 0) return
    let cancelled = false
    api.getResearchCoverage(rangeDays, date)
      .then(data => { if (!cancelled) setResult({ date, days: rangeDays, data }) })
      .catch(() => { if (!cancelled) setResult({ date, days: rangeDays, data: null }) })
    return () => { cancelled = true }
  }, [date, rangeDays])
  const current = result?.date === date && result.days === rangeDays ? result : null
  const rangeData = current?.data
  const loading = rangeDays > 0 && !current

  const items: ResearchCoverageRow[] = rangeDays === 0 ? (todayItems || []) : (rangeData?.items || [])
  const industry = rangeDays === 0 ? (todayIndustry || []) : (rangeData?.industry || [])
  const subtitle = rangeDays === 0
    ? '当日'
    : `近${rangeDays}日${rangeData ? `（${rangeData.covered_days}日有数据）` : ''}`

  if (rangeDays === 0 && !items.length) return null

  return (
    <PrefillBanner>
      <div className="flex items-center justify-between mb-2">
        <div className="text-xs font-medium text-gray-600">
          研报覆盖排行
          <span className="ml-1 text-gray-400 font-normal">{subtitle}</span>
        </div>
        <div className="flex gap-1">
          {RANGE_OPTIONS.map(opt => (
            <button
              key={opt.days}
              onClick={() => setRangeDays(opt.days)}
              className={`px-2 py-0.5 text-xs rounded ${rangeDays === opt.days ? 'bg-blue-600 text-white' : 'bg-gray-100 text-gray-500 hover:bg-gray-200'}`}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>
      {loading ? (
        <div className="text-xs text-gray-400 py-2">加载中...</div>
      ) : current && !rangeData ? (
        <div className="text-xs text-gray-400 py-2">研报覆盖数据暂不可用</div>
      ) : items.length ? (
        (() => {
          // 仅「当日」tab 富化：展开项（评级方向徽章+观点）排前，长尾仍是紧凑药丸。
          // 范围 tab / 老数据：无 expanded 项 → 全部走药丸（向后兼容）。
          const expanded = items.filter((r) => r.expanded)
          const pills = items.filter((r) => !r.expanded)
          return (
            <div className="space-y-2">
              <IndustryHeatBar rows={industry} />
              {expanded.length > 0 && (
                <div className="space-y-1.5">
                  {expanded.map((row) => {
                    const badge = row.rating_direction ? DIRECTION_BADGE[row.rating_direction] : undefined
                    return (
                      <div key={row.stock_code} className="flex flex-col gap-0.5">
                        <div className="flex items-center gap-2 text-xs">
                          {row.rating_direction && (
                            <span className={`px-1.5 py-0.5 rounded ${badge?.cls ?? 'bg-gray-100 text-gray-500'}`}>
                              {badge?.icon ? `${badge.icon} ` : ''}{row.rating_direction}
                            </span>
                          )}
                          <span className="font-medium text-gray-700">{row.stock_name || row.stock_code}</span>
                          <span className="text-gray-400">{row.report_count}篇</span>
                        </div>
                        {row.viewpoint && (
                          <div className="text-xs text-gray-500 pl-1 leading-snug">· {row.viewpoint}</div>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}
              {pills.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {pills.map((row) => (
                    <CoveragePill key={row.stock_code} row={row} />
                  ))}
                </div>
              )}
            </div>
          )
        })()
      ) : (
        <div className="text-xs text-gray-400 py-2">暂无数据</div>
      )}
    </PrefillBanner>
  )
}

export default function StepMarket({ data, onChange, prefill }: StepProps) {
  const d = data || {}
  const m = prefill?.market
  const pm = prefill?.prev_market
  const marketSignals = prefill?.review_signals?.market

  const teacherNotes = prefill?.teacher_notes || []

  const g = <T = string,>(p: string, fb?: T) => {
    const fallback = (fb ?? '') as T
    const val = get<T | undefined>(d, p, undefined)
    if (val !== undefined && val !== '') return val

    if (m) {
      if (p === 'volume.vs_yesterday') return deriveVolChange(m.total_amount, pm?.total_amount) as T
      if (p === 'volume.vs_5day_avg') return deriveVolVs(m.total_amount, prefill?.avg_5d_amount) as T
      if (p === 'volume.vs_20day_avg') return deriveVolVs(m.total_amount, prefill?.avg_20d_amount) as T
      if (p === 'direction.ma5w') return (m.sh_above_ma5w ? '线上' : m.sh_above_ma5w === false ? '线下' : '') as T
    }
    if (p === 'notes' && teacherNotes.length) {
      const views = teacherNotes
        .map((n) => n.core_view)
        .filter((view): view is string => Boolean(view))
      if (views.length) return views.map((v, i) => `【${teacherNotes[i].teacher_name}】${v}`).join('\n') as T
    }
    return fallback
  }
  const s = (p: string, v: unknown) => onChange(set(d, p, v))

  const fmtAmount = (v: number | null | undefined) =>
    v != null ? (v >= 10000 ? `${(v / 10000).toFixed(2)}万亿` : `${v.toFixed(0)}亿`) : '-'
  const fmtSignedYi = (v: number | null | undefined) => {
    if (v == null) return '-'
    const sign = v >= 0 ? '+' : ''
    return `${sign}${v.toFixed(2)}亿`
  }
  const fmtPercent = (v: number | null | undefined) => (v != null ? `${v.toFixed(2)}%` : '-')

  return (
    <div className="space-y-6">
      {prefill?.is_trading_day === false && (
        <div className="rounded-lg bg-amber-50 border border-amber-200 p-3 mb-4">
          <p className="text-sm text-amber-800 font-medium">当前日期为非交易日，市场数据可能为空或不准确</p>
        </div>
      )}
      <CognitionPanel
        stepKey="step1_market"
        cognitions={prefill?.cognitions_by_step?.step1_market}
      />
      <TeacherNotesPanel notes={teacherNotes} fields={['core_view']} />
      {m && (
        <PrefillBanner>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <Metric label="上证" value={m.sh_index_close} change={m.sh_index_change_pct} />
            <Metric label="深证" value={m.sz_index_close} change={m.sz_index_change_pct} />
            {(() => {
              const volChange = deriveVolChange(m.total_amount, pm?.total_amount)
              return (
                <div>
                  <div className="text-xs text-gray-400">成交额</div>
                  <div className="text-sm font-medium text-gray-700">
                    {fmtAmount(m.total_amount)}
                    {volChange && (
                      <span className={`ml-1 px-1.5 py-0.5 rounded text-xs font-normal ${VOL_BADGE[volChange]}`}>{volChange}</span>
                    )}
                  </div>
                </div>
              )
            })()}
            {/* 北向净额已下线:沪深交易所 2024-08-16 起停更每日净额,tushare north_money 口径存疑(个股净额全 0/聚合非 0)。 */}
          </div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-2">
            <Metric label="创业板指" value={m.indices?.chinext?.close} change={m.indices?.chinext?.change_pct} />
            <Metric label="科创50" value={m.indices?.star50?.close} change={m.indices?.star50?.change_pct} />
            {/* 平均股价当日数值未落库,只显示 5 周线 ma5w + 线上/线下。
                采集器(collectors/market.py)对 ma5w 与 above_ma5w 同处写入(above_ma5w=avg_close>ma5w,必为 bool),
                故此分支已 gate ma5w!=null,above_ma5w 不会是 null —— 无需额外的 null 三态处理。 */}
            {m.moving_averages?.avg_price?.ma5w != null && (
              <div>
                <div className="text-xs text-gray-400">平均股价</div>
                <div className="text-sm font-medium text-gray-700">
                  {m.moving_averages.avg_price.ma5w}
                  <span className={`ml-1 ${m.moving_averages.avg_price.above_ma5w ? 'text-red-500' : 'text-green-600'}`}>
                    {m.moving_averages.avg_price.above_ma5w ? '线上' : '线下'}
                  </span>
                </div>
                <div className="text-[10px] text-gray-400">5周线</div>
              </div>
            )}
          </div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-2">
            <Metric label="涨" value={m.advance_count} />
            <Metric label="跌" value={m.decline_count} />
            <Metric label="涨停" value={m.limit_up_count} />
            <Metric label="跌停" value={m.limit_down_count} />
          </div>
          {(prefill?.avg_5d_amount || prefill?.avg_20d_amount) && (
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-2">
              <Metric label="5日均额" value={fmtAmount(prefill.avg_5d_amount)} />
              <Metric label="20日均额" value={fmtAmount(prefill.avg_20d_amount)} />
            </div>
          )}
          {prefill?.date && (
            <div className="mt-2 text-right">
              <Link to={`/market/${prefill.date}`} className="text-xs text-blue-500 hover:text-blue-700">
                查看完整市场数据 &rarr;
              </Link>
            </div>
          )}
        </PrefillBanner>
      )}

      {marketSignals?.moneyflow_summary && (
        <PrefillBanner>
          <div className="text-xs font-medium text-gray-600 mb-2">主力资金流向</div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <Metric label="主力净额" value={fmtSignedYi(marketSignals.moneyflow_summary.net_amount_yi)} />
            <Metric label="净占比" value={fmtPercent(marketSignals.moneyflow_summary.net_amount_rate)} />
            <Metric label="超大单" value={fmtSignedYi(marketSignals.moneyflow_summary.super_large_yi)} />
            <Metric label="大单" value={fmtSignedYi(marketSignals.moneyflow_summary.large_yi)} />
          </div>
        </PrefillBanner>
      )}

      {prefill?.date && <ResearchCoveragePanel
        date={prefill.date}
        todayItems={marketSignals?.research_coverage_top}
        todayIndustry={marketSignals?.research_coverage_industry}
      />}

      <MarginIndexCorrelation date={prefill?.date} />

      {Array.isArray(m?.etf_flow) && m.etf_flow.length > 0 && (
        <PrefillBanner>
          <div className="text-xs font-medium text-gray-600 mb-2">重点 ETF 份额变动</div>
          <ul className="space-y-1 text-xs text-gray-600">
            {m.etf_flow.map((row, index) => (
              <li key={row.code ?? index}>
                {row.name || row.code || 'ETF'}
                {' · '}{row.shares_change_billion == null
                  ? '份额缺失'
                  : `${row.shares_change_billion > 0 ? '+' : ''}${row.shares_change_billion.toFixed(2)} 亿份`}
                {' · '}{row.date_label}
                {row.prev_date && ` · 对比数据日 ${row.prev_date}`}
              </li>
            ))}
          </ul>
        </PrefillBanner>
      )}

      <Section title="成交量对比">
        {m && (
          <p className="text-xs text-amber-600 mb-2">
            已根据行情数据自动推算，可直接修改
          </p>
        )}
        <Row cols={3}>
          <SelectField label="较昨日" value={g('volume.vs_yesterday')} onChange={v => s('volume.vs_yesterday', v)} options={VOL_CHANGE} />
          <SelectField label="较5日均量" value={g('volume.vs_5day_avg')} onChange={v => s('volume.vs_5day_avg', v)} options={VOL_VS} />
          <SelectField label="较20日均量" value={g('volume.vs_20day_avg')} onChange={v => s('volume.vs_20day_avg', v)} options={VOL_VS} />
        </Row>
      </Section>

      <Section title="大盘方向">
        <Row cols={4}>
          <SelectField label="趋势" value={g('direction.trend')} onChange={v => s('direction.trend', v)} options={TREND} />
          <SelectField label="5周均线" value={g('direction.ma5w')} onChange={v => s('direction.ma5w', v)} options={MA5W} />
          <NumberField label="支撑位" value={g('direction.support', null)} onChange={v => s('direction.support', v)} />
          <NumberField label="压力位" value={g('direction.resistance', null)} onChange={v => s('direction.resistance', v)} />
        </Row>
      </Section>

      <Section title="节点判断">
        <Row>
          <TextField label="当前节点" value={g('node.current')} onChange={v => s('node.current', v)} placeholder="止跌反弹 / 突破 / 回踩 / 高位震荡..." />
          <TextField label="下一步预期" value={g('node.expectation')} onChange={v => s('node.expectation', v)} />
        </Row>
      </Section>

      <Section title="仓位锚定">
        <Row>
          <SelectField label="建议仓位" value={g('position.suggested')} onChange={v => s('position.suggested', v)} options={POSITION} />
          <TextField label="原因" value={g('position.reason')} onChange={v => s('position.reason', v)} />
        </Row>
      </Section>

      <TextareaField label="补充备注" value={g('notes')} onChange={v => s('notes', v)} placeholder="其他大盘观察..." rows={2} />
    </div>
  )
}
