import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type {
  MainThemeItem,
  MarketChartItem,
  MarketFullData,
  MarketTimingSignal,
  PostMarketPayload,
  SectorTab,
  SortOrder,
} from '../lib/types'
import { fibTextCompact, fibTone } from '../components/market/marketTimingFormat'
import LimitStatsPanel from '../components/market/LimitStatsPanel'
import MarketSummaryCards from '../components/market/MarketSummaryCards'
import SectorRankingPanel from '../components/market/SectorRankingPanel'
import StatusSignalPanel from '../components/market/StatusSignalPanel'
import ThemeRhythmPanel from '../components/market/ThemeRhythmPanel'
import {
  extractIndex,
  getEmotionSignals,
  getLimitStepRows,
  getMarketMoneyflowSummary,
  getMarketSignals,
  getSectorData,
  getSectorMoneyflowRows,
  getStrongestSectorRows,
  parseBoardCounts,
} from '../components/market/marketSelectors'

const MarketChartsPanel = lazy(() => import('../components/market/MarketChartsPanel'))
const ConcentrationTrendPanel = lazy(() => import('../components/market/ConcentrationTrendPanel'))
const MarketTimingPanel = lazy(() => import('../components/market/MarketTimingPanel'))

function fmtPct(v: number | null | undefined) {
  if (v == null) return '-'
  const sign = v > 0 ? '+' : ''  // 平盘(0) 不加 + 号
  return `${sign}${v.toFixed(2)}%`
}

function pctColor(v: number | null | undefined) {
  if (v == null) return 'text-gray-500'
  if (v === 0) return 'text-gray-500'  // A 股口径：平盘中性，不标红
  return v > 0 ? 'text-red-600' : 'text-green-600'
}

// 顶部指数卡片对应的 market-timing 指数代码（变盘窗口内嵌到卡片；6 指数全上卡 → 汇总条无「场外」段）
// 前 4 个收盘价来自 daily_market；通达信微盘股/平均股价 daily_market 未采集，点位取自 market-timing 末根 bar
const TIMING_CARD_CODES = ['000001.SH', '399001.SZ', '399006.SZ', '000688.SH', 'avg_price']

function IndexCard({
  label,
  close,
  pct,
  timing,
  aboveMa5w,
}: {
  label: string
  close: number | null | undefined
  pct: number | null | undefined
  timing?: MarketTimingSignal
  aboveMa5w?: boolean | null
}) {
  return (
    <div className="bg-white rounded-lg shadow p-4">
      <div className="text-xs text-gray-500 mb-1">{label}</div>
      <div className="text-lg font-semibold text-gray-800">{close ?? '-'}</div>
      <div className={`text-sm font-medium ${pctColor(pct)}`}>{fmtPct(pct)}</div>
      {timing && <div className={`text-xs mt-1.5 ${fibTone(timing)}`}>{fibTextCompact(timing)}</div>}
      {aboveMa5w != null && (
        <div className="text-xs mt-0.5">
          <span className="text-gray-400">5周线 </span>
          <span className={aboveMa5w ? 'text-red-600 font-medium' : 'text-green-600 font-medium'}>
            {aboveMa5w ? '线上' : '线下'}
          </span>
        </div>
      )}
    </div>
  )
}

type MarketViewTab = 'summary' | 'envelope'

export default function MarketOverview() {
  const { date } = useParams<{ date: string }>()
  const navigate = useNavigate()
  const [sectorTab, setSectorTab] = useState<SectorTab>('industry')
  const [viewTab, setViewTab] = useState<MarketViewTab>('summary')
  const [sortOrder, setSortOrder] = useState<SortOrder>('gain')
  const [showAllSectors, setShowAllSectors] = useState(false)
  const [loadCharts, setLoadCharts] = useState(false)
  const chartsRef = useRef<HTMLDivElement | null>(null)

  const { data: market, isLoading } = useQuery({
    queryKey: ['market-full', date],
    queryFn: () => api.getMarket(date!),
    enabled: !!date,
  })

  const { data: recentDates } = useQuery({
    queryKey: ['market-history'],
    queryFn: () => api.getMarketHistory(20),
  })

  const { data: history } = useQuery({
    queryKey: ['market-history', date],
    queryFn: () => api.getMarketHistory(20, date),
    enabled: !!date,
  })

  const { data: postEnvelope, isLoading: envelopeLoading } = useQuery({
    queryKey: ['post-market-envelope', date],
    queryFn: () => api.getPostMarket(date!),
    enabled: !!date && viewTab === 'envelope',
  })

  const { data: mainThemes } = useQuery({
    queryKey: ['main-themes', date],
    queryFn: () => api.getMainThemes(date),
    enabled: !!date,
  })

  const { data: concentration } = useQuery({
    queryKey: ['concentration-history', date],
    queryFn: () => api.getConcentrationHistory(30, date),
    enabled: !!date,
  })

  const { data: marketTiming } = useQuery({
    queryKey: ['market-timing', date],
    queryFn: () => api.getMarketTiming(date!),
    enabled: !!date,
  })

  const { data: marketTimingHistory } = useQuery({
    queryKey: ['market-timing-history', date],
    queryFn: () => api.getMarketTimingHistory(30, date),
    enabled: !!date,
  })

  const chartData: MarketChartItem[] = (history || [])
    .slice()
    .sort((a, b) => a.date.localeCompare(b.date))
    .map((d) => ({
      ...d,
      date_short: d.date.slice(5),
    }))

  // 图表区在「行情趋势」或「集中度趋势」任一有数据时展示(二者均来自盘后采集,通常同时具备)
  const hasChartData = chartData.length > 0 || (concentration?.series.length ?? 0) > 0

  useEffect(() => {
    if (loadCharts || !hasChartData) return
    if (typeof window === 'undefined' || typeof window.IntersectionObserver === 'undefined') {
      queueMicrotask(() => setLoadCharts(true))
      return
    }
    const node = chartsRef.current
    if (!node) return
    const observer = new window.IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            setLoadCharts(true)
            observer.disconnect()
            break
          }
        }
      },
      { rootMargin: '240px 0px' }
    )
    observer.observe(node)
    return () => observer.disconnect()
  }, [hasChartData, loadCharts])

  if (isLoading) {
    return <div className="text-center py-12 text-gray-400">加载中...</div>
  }

  const hasSummary = market?.available === true
  const m: MarketFullData | null = hasSummary ? market : null
  const boards = m ? parseBoardCounts(m.continuous_board_counts) : []
  const maxBoardCount = boards.length > 0 ? Math.max(...boards.map(b => b.count)) : 1
  const sectorData = m ? getSectorData(m, sectorTab, sortOrder) : []
  const visibleSectors = showAllSectors ? sectorData : sectorData.slice(0, 10)
  const activeThemes: MainThemeItem[] = (mainThemes || []).filter((t) => t.status === 'active')
  const strongestSectors = m ? getStrongestSectorRows(m) : []
  const highMarkRows = m ? getLimitStepRows(m) : []
  const thsMoneyflowRows = m ? getSectorMoneyflowRows(m, 'ths') : []
  const dcMoneyflowRows = m ? getSectorMoneyflowRows(m, 'dc') : []
  const marketMoneyflow = m ? getMarketMoneyflowSummary(m) : null
  const marketSignals = m ? getMarketSignals(m, history || []) : []
  const emotionSignals = m ? getEmotionSignals(m, strongestSectors, highMarkRows) : []
  const timingByCode = new Map((marketTiming?.signals ?? []).map((s) => [s.index_code, s] as const))
  // 通达信微盘股/平均股价 daily_market 未采集，点位与变盘窗口均取自 market-timing
  const microcap = timingByCode.get('880823.TDX')
  // 历史代理仍显示原名；只有实际微盘股数据才使用通达信标签。
  const smallCap = microcap ?? timingByCode.get('932000.CSI')
  const smallCapLabel = smallCap?.index_code === '932000.CSI' ? '中证2000' : '通达信微盘股'
  const avgPrice = timingByCode.get('avg_price')

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-bold text-gray-800">市场数据</h1>
        <input type="date" value={date} onChange={e => navigate(`/market/${e.target.value}`)}
          className="border rounded px-2 py-1 text-sm" />
        {recentDates && recentDates.length > 0 && (
          <select
            value={date}
            onChange={e => navigate(`/market/${e.target.value}`)}
            className="border rounded px-2 py-1 text-sm text-gray-700 max-w-[11rem]"
          >
            {date && !recentDates.some(h => h.date === date) && (
              <option value={date}>历史 {date}</option>
            )}
            {recentDates.map((h) => (
              <option key={h.date} value={h.date}>历史 {h.date}</option>
            ))}
          </select>
        )}
        <div className="flex rounded-lg border border-gray-200 overflow-hidden text-sm">
          <button
            type="button"
            onClick={() => setViewTab('summary')}
            className={`px-3 py-1.5 ${viewTab === 'summary' ? 'bg-blue-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}
          >
            摘要看板
          </button>
          <button
            type="button"
            onClick={() => setViewTab('envelope')}
            className={`px-3 py-1.5 border-l border-gray-200 ${viewTab === 'envelope' ? 'bg-blue-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}
          >
            盘后信封
          </button>
        </div>
      </div>

      {viewTab === 'envelope' && (
        <PostMarketEnvelopePanel
          date={date!}
          loading={envelopeLoading}
          data={postEnvelope}
        />
      )}

      {viewTab === 'summary' && !hasSummary && (
        <div className="bg-white rounded-lg shadow p-8 text-center">
          <div className="text-gray-400 text-lg mb-4">暂无 {date} 的摘要看板数据（daily_market）</div>
          <div className="text-sm text-gray-500 space-y-1">
            <p>可在「盘后信封」查看分项或复制完整 JSON，也可通过 CLI 采集。</p>
            <code className="block bg-gray-50 rounded px-4 py-2 text-xs text-gray-700 mt-2">
              cd scripts && python3 main.py post --date {date}
            </code>
          </div>
        </div>
      )}

      {viewTab === 'summary' && hasSummary && m && (
      <>
      {/* 指数概览（变盘窗口内嵌）。通达信微盘股/平均股价 daily_market 未采集，点位取自 market-timing 末根 bar */}
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-4">
        <IndexCard label="上证指数" close={m.sh_index_close} pct={m.sh_index_change_pct} timing={timingByCode.get('000001.SH')} aboveMa5w={m.sh_above_ma5w} />
        <IndexCard label="深证成指" close={m.sz_index_close} pct={m.sz_index_change_pct} timing={timingByCode.get('399001.SZ')} aboveMa5w={m.sz_above_ma5w} />
        <IndexCard label="创业板指" close={extractIndex(m, 'chinext', 'close')} pct={extractIndex(m, 'chinext', 'pct')} timing={timingByCode.get('399006.SZ')} aboveMa5w={m.chinext_above_ma5w} />
        <IndexCard label="科创50" close={extractIndex(m, 'star50', 'close')} pct={extractIndex(m, 'star50', 'pct')} timing={timingByCode.get('000688.SH')} aboveMa5w={m.star50_above_ma5w} />
        <IndexCard label={smallCapLabel} close={smallCap?.close} pct={smallCap?.change_pct} timing={smallCap} />
        <IndexCard label="平均股价" close={avgPrice?.close} pct={avgPrice?.change_pct} timing={avgPrice} aboveMa5w={m.avg_price_above_ma5w} />
      </div>

      <StatusSignalPanel title="市场状态观察" signals={marketSignals} />

      <StatusSignalPanel title="情绪状态观察" signals={emotionSignals} />

      {marketTiming && (
        <Suspense fallback={<ChartLoadingFallback />}>
          <MarketTimingPanel payload={marketTiming} history={marketTimingHistory} asOfDate={date} cardCodes={[...TIMING_CARD_CODES, smallCap?.index_code ?? '880823.TDX']} />
        </Suspense>
      )}

      <MarketSummaryCards
        market={m}
        marketMoneyflow={marketMoneyflow}
      />

      <LimitStatsPanel
        market={m}
        boards={boards}
        maxBoardCount={maxBoardCount}
        highMarkRows={highMarkRows}
      />

      <ThemeRhythmPanel activeThemes={activeThemes} />

      <SectorRankingPanel
        sectorTab={sectorTab}
        sortOrder={sortOrder}
        showAllSectors={showAllSectors}
        strongestSectors={strongestSectors}
        thsMoneyflowRows={thsMoneyflowRows}
        dcMoneyflowRows={dcMoneyflowRows}
        sectorData={sectorData}
        visibleSectors={visibleSectors}
        onSectorTabChange={(tab) => {
          setSectorTab(tab)
          setShowAllSectors(false)
        }}
        onSortOrderChange={setSortOrder}
        onToggleShowAll={() => setShowAllSectors((v) => !v)}
      />

      {hasChartData && (
        <div ref={chartsRef}>
          {loadCharts ? (
            <Suspense fallback={<ChartLoadingFallback />}>
              <MarketChartsPanel chartData={chartData} />
              {concentration && <ConcentrationTrendPanel payload={concentration} />}
            </Suspense>
          ) : (
            <DeferredChartPlaceholder />
          )}
        </div>
      )}
      </>
      )}
    </div>
  )
}

function PostMarketEnvelopePanel({
  date,
  loading,
  data,
}: {
  date: string
  loading: boolean
  data: PostMarketPayload | null | undefined
}) {
  const [manualCopy, setManualCopy] = useState<{ source: PostMarketPayload; text: string } | null>(null)
  if (loading) {
    return <div className="text-center py-12 text-gray-400">加载盘后信封…</div>
  }
  if (!data?.available) {
    return (
      <div className="bg-white rounded-lg shadow p-8 text-center text-gray-500 text-sm">
        暂无 {date} 的盘后信封（需先执行 post 采集并写入 DB 或 daily/post-market.yaml）
      </div>
    )
  }
  const feedbackDates = data.t1_feedback_dates
  const previewKeys = Object.keys(data).filter(key => key !== 'available' && key !== 'raw_data')

  return (
    <div className="space-y-4">
      {feedbackDates && (
        <p className="text-sm text-gray-600">
          次日反馈使用 {feedbackDates.outcome_trade_date} 的行情，核验 {feedbackDates.source_trade_date} 的观察对象。
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="text-sm px-3 py-1.5 rounded-md bg-gray-800 text-white hover:bg-gray-700"
          onClick={async () => {
            const payload: Record<string, unknown> = { ...data }
            delete payload.available
            const text = JSON.stringify(payload, null, 2)
            try {
              await navigator.clipboard.writeText(text)
              setManualCopy(null)
            } catch {
              setManualCopy({ source: data, text })
            }
          }}
        >
          复制完整 JSON
        </button>
      </div>
      {manualCopy?.source === data && (
        <label className="block text-sm">
          剪贴板不可用，请手动复制完整 JSON。
          <textarea aria-label="手动复制完整 JSON" readOnly rows={8} value={manualCopy.text}
            onFocus={event => event.currentTarget.select()} className="w-full text-xs font-mono" />
        </label>
      )}
      <div className="space-y-2">
        {previewKeys.map(k => (
          <details key={k} className="bg-white rounded-lg shadow border border-gray-100 open:shadow-md">
            <summary className="cursor-pointer px-4 py-2 text-sm font-medium text-gray-800 border-b border-gray-100">
              {k}
            </summary>
            <pre className="text-xs p-4 overflow-auto max-h-80 text-gray-700 bg-gray-50/80">
              {JSON.stringify(data[k], null, 2)}
            </pre>
          </details>
        ))}
      </div>
    </div>
  )
}

function ChartLoadingFallback() {
  return (
    <div className="bg-white rounded-lg shadow p-4 text-center text-sm text-gray-400">
      图表加载中...
    </div>
  )
}

function DeferredChartPlaceholder() {
  return (
    <div className="bg-white rounded-lg shadow p-4 text-center text-sm text-gray-400">
      图表将在滚动到此区域后加载
    </div>
  )
}
