import { useState } from 'react'
import {
  ResponsiveContainer, ComposedChart, Bar, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend,
} from 'recharts'
import type { MarketTimingPayload, MarketTimingHistoryPayload, MarketTimingSignal, MarketRiskPanel } from '../../lib/types'
import { FRACTAL_LABEL, fibTextFull, fibTone, pivotText } from './marketTimingFormat'

function fmtPctile(v: number | null): string {
  if (v == null) return '—'
  return `${Math.round(v * 100)}%`
}

function RiskObservation({ panel }: { panel: MarketRiskPanel }) {
  const { alert, confirm, environment, reference } = panel
  const tier = { unknown: '杠杆背离待核验', normal: '未见杠杆背离', alarm: '杠杆背离命中' }[alert.tier]
  const trend = {
    weak: '五周线下方且均线向下', below: '五周线下方', normal: '五周线上方', unknown: '周线状态待核验',
  }[environment]
  const condition = (label: string, hit: boolean | null) =>
    label + (hit == null ? '待核验' : hit ? '命中' : '未命中')
  return (
    <section className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold text-slate-800">市场风险观察 [判断]</h3>
        <span className={alert.tier === 'alarm' ? 'font-medium text-amber-800' : ''}>{tier}</span>
        {panel.status === 'partial' && <span className="text-amber-700">部分证据缺失</span>}
      </div>
      <div className="mt-2 grid gap-2 sm:grid-cols-3">
        <div>
          <div className="text-slate-500">杠杆与上证指数 · 近 5 日</div>
          <div className="mt-1">{alert.reason ?? (
            <>两融 {alert.margin_change_pct}% · 上证 {alert.index_change_pct}%</>
          )}</div>
          {alert.margin_asof_date && <div className="mt-1 text-slate-500">
            两融截至 {alert.margin_asof_date} {alert.scope === 'SSE+SZSE' ? '（沪深）' : ''}
          </div>}
        </div>
        <div>
          <div className="text-slate-500">同步确认</div>
          <div className="mt-1 leading-5">{condition('跌停家数', confirm.limit_down)} · {condition('封板率', confirm.seal_rate)} · {condition('连板高度', confirm.board_collapse)}</div>
        </div>
        <div>
          <div className="text-slate-500">上证周线环境</div>
          <div className="mt-1">{trend}</div>
        </div>
      </div>
      <details className="mt-2 border-t border-slate-200 pt-2">
        <summary className="cursor-pointer">判定依据和参考项</summary>
        <p className="mt-2 leading-5">两融余额跌幅超过 1% 且同期观察的上证指数涨跌幅高于 −2% 时标记背离。各取最近 6 个连续开放日，两融最多滞后两个开放日。同步确认分别看非 ST 收盘跌停超过 100 家、封板率低于 50%、前两日最高连板至少 6 板且当日不超过 3 板。</p>
        <p className="mt-1">{condition('高位缩量', reference.volume_high_position)} · {condition('两融同窗横盘背离', alert.sideways)}。这两项仅作参考，不改变背离判断。现有归档可能含事后补录。</p>
      </details>
    </section>
  )
}

// 「确认」日线底分型的高亮行（事实段按存在性拼接，整行作为单文本节点）。
// 仅用于 fractal_status==='confirmed' 的信号——文案写死「确认（放量中阳突破）」，
// 故函数名锁死语义，禁止复用到 forming/invalid（否则会给非确认状态打绿标脏文案）。
function confirmedFractalLine(s: MarketTimingSignal): string {
  const parts = [`🟢 ${s.index_name} 日线底分型确认（放量中阳突破）`]
  if (s.fractal_confirm_date) parts.push(`确认日 ${s.fractal_confirm_date}`)
  if (s.fractal_low_date) {
    parts.push(`结构低点 ${s.fractal_low_date}${s.fractal_low_price != null ? `（${s.fractal_low_price}）` : ''}`)
  }
  return parts.join(' · ')
}

// 仅当一组信号共享同一结构低点日期时返回它，否则 null（避免拿一个日期冒充全部）
function uniformLowDate(sigs: MarketTimingSignal[]): string | null {
  const dates = new Set(sigs.map((s) => s.fractal_low_date).filter(Boolean))
  return dates.size === 1 ? ([...dates][0] as string) : null
}

/**
 * 大盘择时「汇总条」：逐指数变盘窗口已上移到顶部指数卡片，这里只承载非单指数 /
 * 场外指数信息——共振、成交额分位、未上卡片的指数（cardCodes 之外）、日线底分型摘要、
 * 全指数明细（折叠）、共振/地量趋势。守红线：全 [判断]，不预判方向、不出价位。
 */
export default function MarketTimingPanel({
  payload,
  history,
  asOfDate,
  cardCodes = [],
}: {
  payload: MarketTimingPayload
  history?: MarketTimingHistoryPayload
  asOfDate?: string
  cardCodes?: string[]
}) {
  const [expanded, setExpanded] = useState(false)

  if (!payload.available) {
    return (
      <div className="bg-white rounded-lg shadow p-4">
        <h2 className="text-sm font-semibold text-gray-700 mb-2">大盘择时观察 [判断]</h2>
        <div className="text-sm text-gray-400">
          暂无 {payload.date} 的大盘择时数据（先执行 <code className="bg-gray-50 px-1 rounded">python3 main.py market-timing daily --date {payload.date}</code>）
        </div>
      </div>
    )
  }

  const { context, signals, resonance_count } = payload
  const down = context.limit_down_fact
  const recorded = context.recorded_limit_down
  const downVerified = down?.trade_date === payload.date && down.status === 'verified' && down.count != null
  const lowVolume = context.amount_pctile_20d != null && context.amount_pctile_20d <= 0.2
  // 防前瞻偏差：复盘历史日期时只展示该日及之前的趋势（后端 to_date 已限窗，此处前端兜底）
  const series = (history?.series ?? []).filter((p) => !asOfDate || p.date <= asOfDate)
  // 场外指数：变盘窗口未上顶部卡片的（如中证2000 微盘代理、平均股价）
  const offCard = signals.filter((s) => !cardCodes.includes(s.index_code))

  // 日线底分型：成型/确认/破坏分桶，确认/破坏醒目，成型仅计数（沿用折叠摘要决策）
  const forming = signals.filter((s) => s.fractal_status === 'forming')
  const confirmed = signals.filter((s) => s.fractal_status === 'confirmed')
  const invalid = signals.filter((s) => s.fractal_status === 'invalid')
  const formingLowDate = uniformLowDate(forming)  // 成型组统一的结构低点日（不一致则 null）

  return (
    <div className="bg-white rounded-lg shadow p-4 space-y-3">
      <div>
        <h2 className="text-sm font-semibold text-gray-700">大盘择时观察 · {payload.date} [判断]</h2>
        <p className="text-xs text-gray-500 mt-1">
          逐指数变盘窗口见上方指数卡片；以下为 <span className="font-medium">[判断]</span> 汇总，
          <span className="font-medium">不构成买卖建议、不预测方向、不出价位</span>。
        </p>
      </div>

      {/* 汇总行：共振 + 成交额分位 + 场外指数变盘窗口（文案预拼成单节点便于阅读与测试） */}
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-sm">
        <span className="text-gray-700 font-medium">{resonance_count == null
          ? '共振指数数待核验' : `共振变盘点 ${resonance_count} 个指数`}</span>
        <span className={lowVolume ? 'text-amber-600 font-medium' : 'text-gray-700'}>
          {`成交额 ${context.market_amount_yi != null ? `${Math.round(context.market_amount_yi)} 亿` : '—'}（分位 ${fmtPctile(context.amount_pctile_20d)}${lowVolume ? ' 地量' : ''}）`}
        </span>
        <span className="text-gray-700">
          {downVerified ? `非 ST 收盘跌停 ${down.count} 家（盘后归档核验）`
            : `非 ST 收盘跌停待核验（${down?.reason ?? '缺少同日逐股价格证据'}）`}
        </span>
        {recorded?.trade_date === payload.date && recorded.count != null && (
          recorded.status === 'legacy' ||
          (recorded.status === 'verified' && (!downVerified || recorded.count !== down?.count))
        ) && (
          <span className="text-gray-500">
            {recorded.status === 'legacy'
              ? `择时留存 ${recorded.count} 家（旧榜，ST 口径未核验）`
              : `择时留存非 ST 收盘跌停 ${recorded.count} 家（运行时核验）`}
          </span>
        )}
        {recorded?.trade_date === payload.date && recorded.status === 'unknown' && downVerified && (
          <span className="text-gray-500">择时留存待核验</span>
        )}
        {offCard.length > 0 && (
          <span className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-gray-500">场外：</span>
            {offCard.map((s) => (
              <span key={s.index_code} className={fibTone(s)}>{`${s.index_name} ${fibTextFull(s)}`}</span>
            ))}
          </span>
        )}
      </div>

      <p className="text-xs text-gray-400 leading-relaxed">
        变盘点 = 从最近拐点起算的交易日数命中斐波那契数（5/8/13/21/34/55），时间上大概率方向转折的窗口；
        只标「时间到位」，<span className="font-medium">不预判涨跌</span>，需结合多指数共振 / 日线底分型 / 成交额综合看。
      </p>

      {payload.risk_panel?.trade_date === payload.date && <RiskObservation panel={payload.risk_panel} />}
      {/* 日线底分型摘要 + 确认/破坏高亮 */}
      <div>
        <p className="text-sm text-gray-700">
          {`🔻 日线底分型：${forming.length} 成型${formingLowDate ? `（低点 ${formingLowDate}）` : ''} · ${confirmed.length} 确认 · ${invalid.length} 破坏`}
        </p>
        <p className="text-xs text-gray-400 mt-1">本模块只使用日线数据，不含 60 分钟 K 线确认。</p>
        <div className="space-y-1 mt-1">
          {confirmed.map((s) => (
            <div key={s.index_code} className="text-sm text-green-700">{confirmedFractalLine(s)}</div>
          ))}
          {invalid.map((s) => (
            <div key={s.index_code} className="text-sm text-gray-500">{`⚪ ${s.index_name} 结构破坏`}</div>
          ))}
        </div>
      </div>

      {/* 全部指数明细（折叠，不丢信息） */}
      <div>
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          className="text-sm text-blue-600 hover:text-blue-700"
        >
          {expanded ? '▾ 收起明细' : `▸ 展开全部 ${signals.length} 指数明细`}
        </button>
        {expanded && (
          <div className="overflow-x-auto mt-2">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="text-left text-gray-500 border-b">
                  <th className="py-1 pr-4">指数</th>
                  <th className="py-1 pr-4">起算拐点 [事实]</th>
                  <th className="py-1 pr-4">距今</th>
                  <th className="py-1 pr-4">变盘点判断</th>
                  <th className="py-1 pr-4">日线底分型</th>
                  <th className="py-1 pr-4">结构低点 [事实]</th>
                  <th className="py-1">确认日</th>
                </tr>
              </thead>
              <tbody>
                {signals.map((s) => (
                  <tr key={s.index_code} className="border-b last:border-0">
                    <td className="py-1.5 pr-4 text-gray-800">{s.index_name}</td>
                    <td className="py-1.5 pr-4 text-gray-600">{pivotText(s)}</td>
                    <td className="py-1.5 pr-4 text-gray-800">{s.fib_day_count ?? '—'}</td>
                    <td className={`py-1.5 pr-4 ${fibTone(s)}`}>{fibTextFull(s)}</td>
                    <td className="py-1.5 pr-4">{FRACTAL_LABEL[s.fractal_status] ?? s.fractal_status}</td>
                    <td className="py-1.5 pr-4 text-gray-600">
                      {s.fractal_low_date ? `${s.fractal_low_date}${s.fractal_low_price != null ? `（${s.fractal_low_price}）` : ''}` : '—'}
                    </td>
                    <td className="py-1.5 text-gray-800">{s.fractal_confirm_date ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 趋势图 */}
      {series.length > 0 && (
        <div className="border-t pt-3">
          <h3 className="text-sm font-medium text-gray-700 mb-2">共振 / 成交额地量分位 趋势 [判断]</h3>
          <ResponsiveContainer width="100%" height={260}>
            <ComposedChart data={series} margin={{ top: 5, right: 8, left: 0, bottom: 4 }}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="date_short" tick={{ fontSize: 11 }} />
              <YAxis yAxisId="res" orientation="left" tick={{ fontSize: 11 }} allowDecimals={false} />
              <YAxis yAxisId="pct" orientation="right" tick={{ fontSize: 11 }} domain={[0, 1]}
                tickFormatter={(v) => `${Math.round(v * 100)}%`} />
              <Tooltip formatter={(v, name) => (name === '地量分位' ? `${Math.round(Number(v) * 100)}%` : v)} />
              {/* 图例移到 X 轴标签下方留白，避免与 06-09… 刻度重叠 */}
              <Legend verticalAlign="bottom" iconSize={10} wrapperStyle={{ fontSize: 12, paddingTop: 12 }} />
              <Bar yAxisId="res" dataKey="resonance_count" name="共振指数数" fill="#8b5cf6" opacity={0.6} />
              <Line yAxisId="pct" dataKey="amount_pctile_20d" name="地量分位" stroke="#f59e0b"
                strokeWidth={2} dot={{ r: 2 }} connectNulls />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  )
}
