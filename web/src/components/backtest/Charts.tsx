import { useState } from 'react'
import {
  Area,
  AreaChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { Details, Estimate, Metrics, Study } from '../../lib/backtest'
import { caption, num, pct, shade, span, tone } from './format'
import { Notice, Section, Table } from './Pieces'

const valueAxis = { fontSize: 11, fill: '#64748b' }
const dateAxis = (d: string) => (d === '期初' ? d : d.slice(5))
const tooltipStyle = {
  fontSize: 12,
  borderRadius: 8,
  borderColor: '#e1e7f2',
  boxShadow: '0 4px 20px #122d5412',
}
function NavChart({ run }: { run: Details }) {
  const [focus, setFocus] = useState<'nav' | 'cash'>('nav')
  const m = run.metrics
  const hasIndex = run.equity.some((r) => r.benchmark != null)
  const data = [
    { day: '期初', net: 1, index: hasIndex ? 1 : null, weight: 0, dd: 0 },
    ...run.equity.map((r) => ({
      ...r,
      net: r.nav == null ? null : r.nav / m.initial_cash,
      index: r.benchmark == null ? null : r.benchmark / m.initial_cash,
      weight: r.exposure == null ? null : r.exposure * 100,
      dd: r.drawdown == null ? null : r.drawdown * 100,
    })),
  ]
  const nav = focus === 'nav'
  const names = nav ? ['模拟组合', '上证指数'] : ['收盘仓位']
  const unit = nav ? '' : '%'
  const dots = data.length <= 2 ? { r: 3 } : false
  return (
    <Section
      title={nav ? '累计净值' : '资金利用'}
      aside={
        <div className="bt-toggle">
          <button type="button" aria-pressed={nav} onClick={() => setFocus('nav')}>
            净值
          </button>
          <button type="button" aria-pressed={!nav} onClick={() => setFocus('cash')}>
            仓位
          </button>
        </div>
      }
    >
      <div className="bt-legend">
        <span>{names[0]}</span>
        {nav && (hasIndex ? <span className="index">{names[1]}</span> : <small>同窗指数缺失</small>)}
        <small>{nav ? '期初 = 1.00' : '持仓市值 / 权益'}</small>
      </div>
      <div className="bt-plot" role="img" aria-label={nav ? '收盘净值与同窗上证指数' : '每日收盘仓位'}>
        <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 320, height: 215 }}>
          <LineChart data={data} syncId="backtest" margin={{ top: 9, right: 16, bottom: 0, left: 0 }}>
            <CartesianGrid vertical={false} stroke="#e7ebf2" strokeDasharray="3 4" />
            <XAxis
              dataKey="day"
              tickFormatter={dateAxis}
              tick={valueAxis}
              axisLine={false}
              tickLine={false}
              minTickGap={25}
            />
            <YAxis
              width={60}
              domain={
                nav
                  ? [(lo: number) => Math.min(lo, 1) - 0.005, (hi: number) => Math.max(hi, 1) + 0.005]
                  : [0, 100]
              }
              tickFormatter={(n: number) => n.toFixed(nav ? 3 : 0) + unit}
              tick={valueAxis}
              tickLine={false}
              axisLine={false}
            />
            {nav && <ReferenceLine y={1} stroke="#bdc9d9" strokeDasharray="4 4" />}
            <Tooltip
              contentStyle={tooltipStyle}
              formatter={(v) => num(Number(v), nav ? 4 : 1) + unit}
            />
            {nav && hasIndex && (
              <Line
                name={names[1]}
                type="linear"
                dataKey="index"
                stroke="#778698"
                strokeDasharray="5 4"
                strokeWidth={1.8}
                dot={dots}
                isAnimationActive={false}
              />
            )}
            <Line
              name={names[0]}
              type="linear"
              dataKey={nav ? 'net' : 'weight'}
              stroke="#235ccc"
              strokeWidth={2.5}
              dot={dots}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <div className="bt-between bt-subheading">
        <strong>回撤</strong>
        <span className="bt-muted">相对历史最高净值</span>
      </div>
      <div className="bt-plot small" role="img" aria-label="每日回撤">
        <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 320, height: 110 }}>
          <AreaChart syncId="backtest" data={data} margin={{ top: 5, right: 16, bottom: 0, left: 0 }}>
            <CartesianGrid vertical={false} stroke="#e7ebf2" strokeDasharray="3 4" />
            <XAxis
              dataKey="day"
              tickFormatter={dateAxis}
              tick={valueAxis}
              axisLine={false}
              tickLine={false}
              minTickGap={25}
            />
            <YAxis
              width={60}
              domain={[(lo: number) => Math.min(-0.5, lo), 0]}
              tickCount={3}
              tickFormatter={(v: number) => num(v, 1) + '%'}
              tick={valueAxis}
              axisLine={false}
              tickLine={false}
            />
            <Tooltip contentStyle={tooltipStyle} formatter={(v) => num(Number(v), 2) + '%'} />
            <Area
              name="回撤"
              type="linear"
              dataKey="dd"
              stroke="#0c8070"
              fill="#ceeee6"
              fillOpacity={0.7}
              strokeWidth={1.8}
              dot={dots}
              baseValue={0}
              isAnimationActive={false}
            />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </Section>
  )
}

function MonthMap({ m }: { m: Metrics }) {
  const years = [...new Set(m.months.map((r) => r.period.slice(0, 4)))]
  return (
    <Section title="月度收益" lead="首尾月按实验实际覆盖日统计。横线表示无样本。">
      {years.length === 0 ? (
        <p className="bt-muted">没有可计算的月度收益。</p>
      ) : (
        years.map((year) => (
          <div key={year} className="bt-months">
            <strong>{year}</strong>
            <div>
              {Array.from({ length: 12 }, (_, i) => {
                const item = m.months.find(
                  (r) => r.period === year + '-' + String(i + 1).padStart(2, '0'),
                )
                const v = item?.return ?? null
                return (
                  <div
                    key={i}
                    className={'bt-heat ' + tone(v)}
                    style={shade(v)}
                    title={item ? item.days + ' 个开放日' : '区间无样本'}
                  >
                    <small>{i + 1} 月</small>
                    <b>{pct(v)}</b>
                    {item && <small>{item.days} 日</small>}
                  </div>
                )
              })}
            </div>
          </div>
        ))
      )}
    </Section>
  )
}

function Evaluation({ run }: { run: Details }) {
  const m = run.metrics
  const stats = [
    ['完整平仓', num(m.round_trips)],
    ['胜率', m.win_rate == null ? '—' : num(m.win_rate * 100, 1) + '%'],
    ['盈亏比', num(m.payoff, 2)],
    ['盈利因子', num(m.profit_factor, 2)],
    ['最长连续亏损', num(m.max_losing_streak)],
    ['平均持有日', num(m.avg_hold, 1)],
    ['换手率', m.turnover == null ? '—' : num(100 * m.turnover, 1) + '%'],
    ['资金利用率', m.utilization == null ? '—' : num(100 * m.utilization, 1) + '%'],
    ['显性费用（元）', num(run.summary.fees, 2)],
    ['滑点成本（元）', num(m.slippage, 2)],
    ['年化收益', pct(m.annualized)],
    ['夏普比率', num(m.sharpe, 2)],
    ['Sortino', num(m.sortino, 2)],
    ['Calmar', num(m.calmar, 2)],
  ]
  return (
    <Section title="组合统计" aside={<span className="bt-muted">已计成本</span>}>
      <dl className="bt-keylist">
        {stats.map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      <ul className="bt-notes">
        {m.warnings.map((w, i) => (
          <li key={i}>{w}</li>
        ))}
      </ul>
    </Section>
  )
}

export function Portfolio({ run }: { run: Details }) {
  const show = run.equity.length > 0 && run.summary.total_return != null
  return (
    <div className="bt-portfolio">
      <div className="bt-stack">
        {show ? (
          <NavChart run={run} />
        ) : (
          <Notice type="warning">没有可确认的区间净值，请核对成交和估值缺口。</Notice>
        )}
        <MonthMap m={run.metrics} />
      </div>
      <Evaluation run={run} />
    </div>
  )
}

function estimates(study: Study, key: string) {
  return study.groups
    .filter(
      (g) =>
        g.count > 0 &&
        ([
          'ranked',
          'all',
          'partial',
          'pk1',
          'pk3',
          'pk5',
          'mechanical1',
          'mechanical3',
          'mechanical5',
          'observed',
          'not-observed',
          'tail',
          'open-review',
          'open-review-5m',
        ].includes(g.key) ||
          g.key.startsWith('daily-leaders') ||
          g.key.startsWith('trend-leader') ||
          g.key.startsWith('emotion-leader')),
    )
    .map((g) => ({ title: caption(g.title), v: g.metrics[key] }))
    .filter((g) => g.v?.mean != null)
}

function Position({ v, max }: { v: Estimate; max: number }) {
  const offset = (n: number) => 50 + (48 * n) / max + '%'
  return (
    <div className="bt-interval" title={'95% 区间 ' + span(v.ci)}>
      {v.ci && (
        <span style={{ left: offset(v.ci[0]), width: (48 * (v.ci[1] - v.ci[0])) / max + '%' }} />
      )}
      <i className={v.ci ? 'solid' : ''} style={{ left: offset(v.mean ?? 0) }} />
    </div>
  )
}

export function Feedback({ s }: { s: Study }) {
  const entries = Object.entries(s.metrics)
  const groups = estimates(s, 't1')
  const max = Math.max(
    0.001,
    ...groups.flatMap(({ v }) => [Math.abs(v.mean ?? 0), ...(v.ci ?? []).map(Math.abs)]),
  )
  return (
    <div className="bt-stack">
      <Notice>
        信号研究不模拟成交，不扣成本。每个信号日先按人次等权，再按日期等权。未成熟和无法核验的反馈留空。
      </Notice>
      {groups.length > 0 && (
        <Section
          title="T+1 分组反馈"
          lead="纵线为零。圆点为各组均值，横线为 95% 日期簇区间。少于五日仅显示空心点，各组可能重叠。"
        >
          <div className="bt-dotchart">
            {groups.map(({ title, v }) => (
              <div key={title}>
                <span>{title}</span>
                <Position v={v} max={max} />
                <b className={tone(v.mean)}>{pct(v.mean)}</b>
                <small>
                  {v.n} 人次 · {v.days} 日
                </small>
              </div>
            ))}
          </div>
        </Section>
      )}
      <Section
        title="入选信号的各期反馈"
        lead="分钟从实际可用后的首个完整分钟开盘起算。跨日以截止价为基准，按同一复权口径计算。"
      >
        <Table head={['观察期', '有效人次', '日期数', '均值或比例', '95% 日期簇区间']}>
          {entries.map(([k, title]) => {
            const v = s.selected.metrics[k]
            return (
              <tr key={k}>
                <td>{title}</td>
                <td>{v.n}</td>
                <td>{v.days}</td>
                <td className={tone(v.mean)}>
                  {k.startsWith('next_') && v.mean != null ? num(v.mean * 100, 2) + '%' : pct(v.mean)}
                </td>
                <td>{span(v.ci)}</td>
              </tr>
            )
          })}
        </Table>
      </Section>
    </div>
  )
}
