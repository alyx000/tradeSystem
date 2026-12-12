import { useState } from 'react'
import type { Details, Estimate, Order, Study, Validation } from '../../lib/backtest'
import { caption, formatAxis, num, pct, shade, span, tone, translate } from './format'
import { Notice, Section, Table } from './Pieces'

function EstimateRow({
  title,
  estimate: e,
  count,
}: {
  title: string
  estimate?: Estimate
  count?: number
}) {
  return (
    <tr>
      <td>{title}</td>
      {count !== undefined && <td>{count}</td>}
      <td>{num(e?.n)}</td>
      <td>{num(e?.days)}</td>
      <td className={tone(e?.mean)}>{pct(e?.mean)}</td>
      <td>{span(e?.ci)}</td>
    </tr>
  )
}
const pairNames: Record<string, string> = {
  '0935-0940': '09:35 − 09:40',
  '0935-tail': '09:35 − 尾盘',
  '0940-tail': '09:40 − 尾盘',
}
export function Groups({ study }: { study: Study }) {
  const [metric, setMetric] = useState('t1')
  const head = ['有效样本', '日数', '均值 / 比例', '95% 日期簇区间']
  const pairs = Object.entries(study.pairs).filter(([, g]) => g[metric] != null)
  return (
    <div className="bt-stack">
      <Section
        title="信号分组"
        aside={
          <label className="bt-inline">
            反馈期
            <select value={metric} onChange={(e) => setMetric(e.target.value)}>
              {Object.entries(study.metrics).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
        }
        lead="完整与部分批次分别统计。每组先按日内人次等权，再按日期等权。组间可能重叠，不相加。"
      >
        <Table head={['分组', '候选人次', ...head]}>
          {[study.selected, ...study.groups].map((g, i) => (
            <EstimateRow
              key={i}
              title={i === 0 ? '本次参数入选' : caption(g.title)}
              count={g.count}
              estimate={g.metrics[metric]}
            />
          ))}
        </Table>
      </Section>
      {study.contrasts.length > 0 && (
        <Section
          title="同榜差值"
          lead="仅在整榜反馈齐全的批次中配对。有效数按榜计，涨跌幅的差异按百分点解读。"
        >
          <Table head={['同一候选范围', ...head]}>
            {study.contrasts.map((g) => (
              <EstimateRow key={g.title} title={g.title} estimate={g.metrics[metric]} />
            ))}
          </Table>
          {pairs.length > 0 && (
            <>
              <h4 className="bt-subheading">同日同股的时段差值</h4>
              <Table head={['比较时段', '同股配对', ...head.slice(1)]}>
                {pairs.map(([k, g]) => (
                  <EstimateRow key={k} title={pairNames[k] ?? k} estimate={g[metric]} />
                ))}
              </Table>
            </>
          )}
        </Section>
      )}
    </div>
  )
}

function reason(row: Order) {
  if (row.reason?.includes('not enough money')) return '预算不足，按可用资金撮合'
  if (row.reason?.includes('volume')) return '触及成交量参与上限'
  return row.reason ?? '—'
}
const size = 20
export function TradeLog({ run }: { run: Details }) {
  const [tab, setTab] = useState<'trades' | 'orders' | 'failed'>('trades')
  const [text, setText] = useState('')
  const [page, setPage] = useState(0)
  const executed = tab === 'trades'
  const rows = run[executed ? 'trades' : 'orders'].filter(
    (r) =>
      (tab !== 'failed' || r.filled === 0) &&
      ((r.name ?? '') + r.code).toLowerCase().includes(text.trim().toLowerCase()),
  )
  const pages = Math.max(1, Math.ceil(rows.length / size))
  return (
    <Section
      title="模拟成交"
      lead="仅展示本次实验账户。委托量受可用现金、手数、成交量和历史限价约束，停牌及缺源保留原因。"
    >
      <div className="bt-between mb-4">
        <div className="bt-toggle">
          {(['trades', 'orders', 'failed'] as const).map((t, i) => (
            <button
              type="button"
              key={t}
              aria-pressed={tab === t}
              onClick={() => {
                setPage(0)
                setTab(t)
              }}
            >
              {['逐笔成交', '全部委托', '未成交'][i]}
            </button>
          ))}
        </div>
        <input
          type="search"
          aria-label="筛选股票"
          placeholder="名称或代码"
          value={text}
          onChange={(e) => {
            setText(e.target.value)
            setPage(0)
          }}
        />
      </div>
      {rows.length ? (
        <Table
          head={[
            '证券',
            '成交 / 委托时间',
            '策略',
            '方向',
            executed ? '股数' : '委托量',
            '成交价',
            '费用（元）',
            ...(executed ? ['金额（元）', '已实现盈亏'] : ['成交量', '状态', '原因']),
          ]}
        >
          {rows.slice(page * size, (page + 1) * size).map((r) => (
            <tr key={r.order_id}>
              <td>
                <b>{r.name || '—'}</b>
                <small>{r.code}</small>
              </td>
              <td>
                {r.at.slice(5, 19).replace('T', ' ')}
                <small>
                  {r.available_at ? '可用 ' + r.available_at.slice(5, 19).replace('T', ' ') : ''}
                </small>
              </td>
              <td>{translate(r.strategy)}</td>
              <td className={r.side === 'buy' ? 'bt-up' : 'bt-down'}>
                {r.side === 'buy' ? '买入' : r.trigger === 'stop' ? '止损退出' : '到期退出'}
              </td>
              <td>{num(r.qty)}</td>
              <td>{num(r.price, 2)}</td>
              <td>{num(r.cost, 2)}</td>
              {executed ? (
                <>
                  <td>{num(r.amount, 2)}</td>
                  <td className={tone(r.realized)}>{num(r.realized, 2)}</td>
                </>
              ) : (
                <>
                  <td>{num(r.filled)}</td>
                  <td>{r.status === 'partial' ? '部分成交' : translate(r.status)}</td>
                  <td className="bt-wrap" title={r.reason ?? ''}>
                    {reason(r)}
                  </td>
                </>
              )}
            </tr>
          ))}
        </Table>
      ) : (
        <Notice>当前条件下没有可显示的记录。</Notice>
      )}
      <div className="bt-between mt-4">
        <span className="bt-muted">{rows.length} 条记录</span>
        <div className="bt-inline">
          <button
            type="button"
            className="bt-button small"
            disabled={!page}
            onClick={() => setPage(page - 1)}
          >
            上一页
          </button>
          {page + 1} / {pages}
          <button
            type="button"
            className="bt-button small"
            disabled={page + 1 >= pages}
            onClick={() => setPage(page + 1)}
          >
            下一页
          </button>
        </div>
      </div>
    </Section>
  )
}

export function Grid({ grid: g }: { grid: Validation }) {
  return (
    <div className="bt-stack">
      <Section
        title="滚动样本外验证"
        lead="每个训练窗选择参数后固定到下一验证窗。因缺源、未平仓或窗口过短而失去资格的原始模拟值不参与评分。"
      >
        <Table head={['训练期', '验证期', '训练选中', '样本外净收益', '验证期各配置状态']}>
          {g.folds.map((f) => (
            <tr key={f.test_start}>
              <td>
                {f.train_start} 至 {f.train_end}
              </td>
              <td>
                {f.test_start} 至 {f.test_end}
              </td>
              <td>{f.selected == null ? '无合格配置' : '#' + f.selected}</td>
              <td className={tone(f.eligible_return)}>
                {pct(f.eligible_return)}
                {f.chosen_gap && <small>{translate(f.chosen_gap)}</small>}
              </td>
              <td className="bt-wrap">
                {Object.entries(f.validation_status)
                  .map(([k, n]) => translate(k) + ' ' + n)
                  .join(' · ')}
              </td>
            </tr>
          ))}
        </Table>
        <p className="bt-muted mt-3">
          等价项合并后有 {g.effective_trials} 种规则，识别出 {g.stable_regions.length}{' '}
          个相邻稳定区间。末尾未满一个滚动验证窗的开放日有 {g.uncovered_tail_days} 天。
        </p>
      </Section>
      <Section
        title="参数敏感性"
        lead="每格为该参数取值下，各有效配置样本外均值的中位数。小字为可统计配置数 / 总配置数。灰格无有效结果。"
      >
        {Object.entries(g.sensitivity).map(([k, rows]) => (
          <div className="bt-heat-row" key={k}>
            <strong>{translate(k)}</strong>
            <div>
              {rows.map((r, i) => (
                <div key={i} className={'bt-heat ' + tone(r.median)} style={shade(r.median)}>
                  <small>{formatAxis(k, r.value)}</small>
                  <b>{pct(r.median)}</b>
                  <small>
                    {r.n} / {r.total}
                  </small>
                </div>
              ))}
            </div>
          </div>
        ))}
      </Section>
      <Section
        title="全部参数组"
        aside={<span className="bt-muted">{g.trials.length} 组 · 沿用归档编号，从 0 开始</span>}
      >
        <Table head={['序号', '参数', '有效窗', '均值', '相对对照组', '等价配置', '不生效的参数']}>
          {g.trials.map((r) => (
            <tr key={r.trial}>
              <td>#{r.trial}</td>
              <td className="bt-wrap">
                {Object.entries(r.params)
                  .map(([k, v]) => translate(k) + ' ' + formatAxis(k, v))
                  .join(' · ')}
              </td>
              <td>
                {r.valid_folds} / {g.folds.length}
              </td>
              <td className={tone(r.oos_mean)}>{pct(r.oos_mean)}</td>
              <td>
                {pct(r.oos_excess)}
                <small>
                  {r.paired_folds == null
                    ? '配对窗未核实'
                    : '配对 ' + r.paired_folds + ' / ' + g.folds.length + ' 窗'}
                </small>
              </td>
              <td>{r.equivalent_to == null ? '—' : '#' + r.equivalent_to}</td>
              <td>{r.inactive_axes.map(translate).join('、') || '—'}</td>
            </tr>
          ))}
        </Table>
        <ul className="bt-notes">
          {g.warnings.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      </Section>
    </div>
  )
}

export function Evidence({ run: r }: { run: Details }) {
  const c = r.coverage
  const [all, setAll] = useState(false)
  const slots = c.by_slot.filter((t) => all || t.state !== 'complete')
  return (
    <div className="bt-stack">
      <Section
        title="日期与时段覆盖"
        aside={
          <label className="bt-choice">
            <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
            显示完整时段
          </label>
        }
        lead={Object.entries(c.status_counts)
          .map(([k, v]) => translate(k) + ' ' + v + ' 批')
          .join('　')}
      >
        {slots.length ? (
          <Table head={['日期', '策略', '时段', '来源状态', '核验通过批次', '原候选']}>
            {slots.map((t, i) => (
              <tr key={i}>
                <td>{t.day}</td>
                <td>{translate(t.strategy)}</td>
                <td>{translate(t.stage)}</td>
                <td>{translate(t.state)}</td>
                <td>{num(t.verified)}</td>
                <td>{num(t.candidates)}</td>
              </tr>
            ))}
          </Table>
        ) : (
          <p className="bt-muted">当前筛选下没有缺口记录。</p>
        )}
        <ul className="bt-notes">
          {c.notes.map((x, i) => (
            <li key={i}>{x}</li>
          ))}
        </ul>
      </Section>
      <Section
        title="全体已核验信号的反馈覆盖"
        lead={
          '过滤缺项 ' +
          c.missing_filters +
          ' 条，市场和预热缺口 ' +
          c.data_gaps +
          ' 项，成交证据缺口 ' +
          c.execution_gaps +
          ' 项，待处理信号 ' +
          c.pending_orders +
          ' 条。'
        }
      >
        <Table head={['反馈期', '可核验', '区间未成熟', '其余缺失或不适用']}>
          {Object.entries(c.outcomes).map(([k, v]) => (
            <tr key={k}>
              <td>{r.study.metrics[k] ?? k}</td>
              <td>{v.valid}</td>
              <td>{v.censored}</td>
              <td>{v.unavailable}</td>
            </tr>
          ))}
        </Table>
      </Section>
      <Section title="策略与代码版本" lead={'实验编号 ' + r.summary.run_id}>
        <Table head={['策略', '适配器版本', '信号版本', 'PK 规则摘要']}>
          {Object.entries(r.versions).map(([name, v]) => (
            <tr key={name}>
              <td>{translate(name)}</td>
              <td>{v.adapter}</td>
              <td className="bt-wrap">{v.signal.join('、') || '—'}</td>
              <td>{v.pk_rules.map((h) => h.slice(0, 10)).join(' / ') || '—'}</td>
            </tr>
          ))}
        </Table>
        <p className="bt-muted mt-4">
          代码 {r.code.commit?.slice(0, 12) ?? '未取得'} ·{' '}
          {r.code.dirty === false ? '已提交' : r.code.dirty ? '含本地修改' : '状态未知'} · VectorBT{' '}
          {r.frameworks.vectorbt ?? '未安装'} · RQAlpha {r.frameworks.rqalpha ?? '未安装'}
        </p>
        <details>
          <summary>实验参数和完整指纹</summary>
          <pre>
            {JSON.stringify(
              {
                params: r.params,
                code: r.code,
                strategies: r.versions,
                inputs: r.input_sha256,
                result: r.summary.result_sha256,
              },
              null,
              2,
            )}
          </pre>
        </details>
      </Section>
    </div>
  )
}
