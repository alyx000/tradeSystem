import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'

import { backtests, failure } from '../lib/backtest'
import type { Details, Difference, Experiment } from '../lib/backtest'
import { label, modeOf, num, option, pct, tone, translate } from '../components/backtest/format'
import { Metric, Notice, Section, Table, Tag } from '../components/backtest/Pieces'
import Scorecards from '../components/backtest/Scorecards'
import NewExperiment from '../components/backtest/NewExperiment'
import { Feedback, Portfolio } from '../components/backtest/Charts'
import { Evidence, Groups, Grid, TradeLog } from '../components/backtest/Tables'
import '../components/backtest/workbench.css'

function Matching({ diff: d }: { diff: Difference }) {
  const flags: { title: string; ok: boolean | null }[] = [
    { title: '日期区间', ok: d.same_interval },
    { title: '候选全集', ok: d.same_universe },
    { title: '入选样本', ok: d.same_selected },
    { title: '成交假设', ok: d.same_execution },
    { title: '数据指纹', ok: d.same_inputs },
    { title: '代码版本', ok: d.same_code },
  ]
  return (
    <div className="bt-stack">
      <div className="bt-flags">
        {flags.map(({ title, ok }) => (
          <div key={title}>
            {title}
            <strong className={ok ? 'same' : ''}>
              {ok == null ? '未核实' : ok ? '相同' : '不同'}
            </strong>
          </div>
        ))}
      </div>
      <Table head={['实验', '区间与候选', '信号 T+1', '组合收益', '最大回撤', '适配器与策略版本']}>
        {d.runs.map((r, i) => (
          <tr key={r.run_id}>
            <td>
              {modeOf(r)} · {r.run_id.slice(-6)}
              <small>
                {r.title} · {translate(r.status)}
              </small>
            </td>
            <td>
              {r.start} 至 {r.end}
              <small>
                {label(r)} · {r.selected} 人次
              </small>
            </td>
            <td>
              {pct(r.signal_t1)}
              <small>
                有效 {num(r.t1_n)} 人次 · {num(r.t1_days)} 日
              </small>
            </td>
            <td>{pct(r.total_return)}</td>
            <td>{pct(r.max_drawdown)}</td>
            <td className="bt-wrap">
              {Object.entries(d.versions[i]).map(([n, v]) => (
                <div key={n}>
                  {translate(n)} · {v.adapter}
                  <small>{v.signal.join('、') || '—'}</small>
                </div>
              ))}
            </td>
          </tr>
        ))}
      </Table>
      <p className="bt-muted">{d.note}</p>
      <details>
        <summary>两个实验的配置与规则摘要</summary>
        <pre>
          {JSON.stringify(
            d.params.map((p, i) => ({ run: d.runs[i].run_id, params: p, versions: d.versions[i] })),
            null,
            2,
          )}
        </pre>
      </details>
    </div>
  )
}
function Compare({ id, rows }: { id: string; rows: Experiment[] }) {
  const [chosen, setOther] = useState('')
  const other = rows.some((r) => r.run_id === chosen && chosen !== id) ? chosen : ''
  const q = useQuery({
    queryKey: ['bt', 'compare', id, other],
    queryFn: () => backtests.compare(id, other),
    enabled: !!other,
  })
  return (
    <Section title="对比实验" lead="当前实验与下列记录逐文件校验后比较。">
      <label className="bt-select">
        对照记录
        <select value={other} onChange={(e) => setOther(e.target.value)}>
          <option value="">选择另一条记录</option>
          {rows
            .filter((r) => r.run_id !== id)
            .map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {option(r)}
              </option>
            ))}
        </select>
      </label>
      {q.error && <Notice type="error">{failure(q.error)}</Notice>}
      {q.isFetching && <p className="bt-muted">核验两份归档中…</p>}
      {other &&
        q.isSuccess &&
        !q.isFetching &&
        q.data.runs.length === 2 &&
        [id, other].every((key) => q.data.runs.some((r) => r.run_id === key)) && (
          <Matching diff={q.data} />
        )}
    </Section>
  )
}

function Headline({ run }: { run: Details }) {
  const r = run.summary
  const m = run.metrics
  const c = run.coverage
  const opt = run.optimization
  const isPortfolio = m.kind === 'portfolio'
  const valid = run.study.selected.metrics.t1
  const partial = r.status !== 'complete'
  return (
    <div className="bt-panel bt-summary">
      <div className="bt-between">
        <div>
          <div className="bt-inline">
            <h2>{r.title}</h2>
            <Tag state={r.status} />
          </div>
          <div className="bt-info">
            <span>
              {modeOf(r)} · {r.start} 至 {r.end}
            </span>
            <span>
              {label(r)}
              {r.hold != null ? ' · 持有 ' + r.hold + ' 日' : ''}
            </span>
            {r.signal_source === 'signals.sqlite3' && <span>名单来源 · 统一信号历史库</span>}
            {r.signal_source === 'legacy_archives' && <span>名单来源 · 指定目录的旧版原档</span>}
          </div>
        </div>
        <a
          className="bt-report"
          href={'/api/backtest/runs/' + encodeURIComponent(r.run_id) + '/report'}
          target="_blank"
          rel="noreferrer"
        >
          完整报告 <span aria-hidden="true">↗</span>
        </a>
      </div>
      <div className="bt-stats">
        {opt ? (
          <>
            <Metric
              label="参数组合"
              value={num(r.trials)}
              note={opt.effective_trials + ' 种不同规则'}
            />
            <Metric
              label="滚动验证窗"
              value={num(opt.folds.length)}
              note={'合格计分 ' + num(r.scored_folds) + ' 窗'}
            />
            <Metric label="相邻稳定区间" value={num(r.stable)} note="按预设条件统计" />
            <Metric
              label="基础组合收益"
              value={pct(r.total_return)}
              color={tone(r.total_return)}
              note="独立模拟 · 非样本外"
            />
          </>
        ) : isPortfolio ? (
          <>
            <Metric
              label="模拟组合收益"
              value={pct(r.total_return)}
              color={tone(r.total_return)}
              note={'期末 ' + num(r.final_equity, 2) + ' 元'}
            />
            <Metric
              label="最大回撤"
              value={pct(r.max_drawdown)}
              color={tone(r.max_drawdown)}
              note={'未平仓 ' + num(m.open_positions) + ' 只'}
            />
            <Metric
              label="同窗上证指数"
              value={pct(m.benchmark_return)}
              color={tone(m.benchmark_return)}
              note={'超额 ' + (m.excess == null ? '—' : num(m.excess * 100, 2) + ' 个百分点')}
            />
            <Metric
              label="成交 / 委托"
              value={num(r.trades) + ' / ' + num(r.orders)}
              note={'显性费用 ' + num(r.fees, 2) + ' 元'}
            />
          </>
        ) : (
          <>
            <Metric
              label="核验候选"
              value={num(r.signals)}
              note={'覆盖 ' + c.open_days + ' 个开放日'}
            />
            <Metric label="本次入选" value={num(r.selected)} note={label(r)} />
            <Metric
              label="入选信号 T+1"
              value={pct(valid.mean, 3)}
              color={tone(valid.mean)}
              note={'有效 ' + valid.n + ' 人次 · ' + valid.days + ' 日'}
            />
            <Metric
              label="入选信号 T+5"
              value={pct(run.study.selected.metrics.t5?.mean)}
              color={tone(run.study.selected.metrics.t5?.mean)}
              note={'有效 ' + num(run.study.selected.metrics.t5?.n) + ' 人次'}
            />
          </>
        )}
      </div>
      <div className="bt-strip">
        <span className={'bt-dot ' + (partial ? 'amber' : '')} />
        档案核验通过 {c.verified_batches} / {c.batches} 批
        <span>
          完整信号 {c.complete_signals} · 部分 {c.partial_signals}
        </span>
        <span>{c.unarchived} 个时段未归档</span>
        {r.execution_status && <span>成交核验 · {translate(r.execution_status)}</span>}
      </div>
      {partial && (
        <div className="bt-caution">
          {r.status === 'partial'
            ? '部分来源或成交证据不完整。结果只覆盖可核实样本，不能据此确认策略有效。'
            : translate(r.status) + '，请核对来源和实验条件。'}
        </div>
      )}
    </div>
  )
}

function Result({ run }: { run: Details }) {
  const opt = run.optimization
  const cash = run.metrics.kind === 'portfolio'
  const [view, setView] = useState(opt ? '参数验证' : '结果概览')
  const tabs = [
    ...(opt ? ['参数验证'] : []),
    '结果概览',
    '信号分组',
    ...(cash ? ['模拟成交'] : []),
    '覆盖与版本',
  ]
  return (
    <>
      <Headline run={run} />
      <div className="bt-tabs" role="group" aria-label="分析视图">
        {tabs.map((k) => (
          <button type="button" key={k} aria-pressed={view === k} onClick={() => setView(k)}>
            {k}
          </button>
        ))}
      </div>
      {view === '结果概览' && (cash ? <Portfolio run={run} /> : <Feedback s={run.study} />)}
      {view === '信号分组' && <Groups study={run.study} />}
      {view === '模拟成交' && <TradeLog run={run} />}
      {view === '参数验证' && opt && <Grid grid={opt} />}
      {view === '覆盖与版本' && <Evidence run={run} />}
    </>
  )
}

export default function BacktestWorkbench() {
  const qc = useQueryClient()
  useEffect(() => {
    const previous = document.title
    document.title = '量化回测 · 交易复盘系统'
    return () => {
      document.title = previous
    }
  }, [])
  const [url, setUrl] = useSearchParams()
  const [panel, setPanel] = useState<'new' | 'compare' | null>(null)
  const catalog = useQuery({ queryKey: ['bt', 'catalog'], queryFn: backtests.catalog })
  const list = useQuery({ queryKey: ['bt', 'runs'], queryFn: backtests.runs })
  const rows = list.data?.runs ?? []
  const visible = rows.filter((r) => r.status !== 'superseded')
  const id = url.get('run') ?? visible[0]?.run_id ?? ''
  const previous = visible.find((r) => r.run_id === id)
  const detail = useQuery({
    queryKey: ['bt', 'detail', id],
    queryFn: () => backtests.detail(id),
    enabled: !!id,
  })
  const launch = useMutation({
    mutationFn: backtests.create,
    retry: false,
    onSuccess: (r) => {
      setUrl({ run: r.run_id })
      setPanel(null)
      void qc.invalidateQueries({ queryKey: ['bt', 'runs'] })
    },
  })
  const creating = panel === 'new' || (!!list.data && !id)
  const error = catalog.error || list.error
  const invalid = list.data?.unverified.length ?? 0
  function refresh() {
    void qc.invalidateQueries({ queryKey: ['bt'] })
  }
  return (
    <div className="bt-workbench" lang="zh-CN">
      <div className="bt-between bt-page-head">
        <div>
          <h1>量化回测</h1>
          <p className="bt-muted">本地历史实验 · 与实盘和交易计划隔离</p>
        </div>
        <div className="bt-inline">
          <button
            type="button"
            className="bt-button"
            onClick={refresh}
            disabled={launch.isPending || list.isFetching}
          >
            刷新
          </button>
          <button
            type="button"
            className="bt-button primary"
            disabled={launch.isPending || !catalog.data}
            onClick={() => {
              launch.reset()
              setPanel('new')
            }}
          >
            ＋ 新建实验
          </button>
        </div>
      </div>
      <Scorecards />
      {launch.data?.run_id === id && launch.data.view_errors?.includes('experiments.html') && (
        <Notice type="warning">实验已归档。本机看板的实验列表未刷新，当前记录可查看，无需重复运行。</Notice>
      )}
      {error && <Notice type="error">{failure(error)}</Notice>}
      {(list.isLoading || catalog.isLoading) && (
        <p className="bt-muted" role="status">
          读取本地记录…
        </p>
      )}
      {invalid > 0 && <Notice type="warning">{invalid} 份清单未通过校验，已隔离。</Notice>}
      {visible.length > 0 && (
        <div className="bt-toolbar">
          <label className="bt-select">
            实验记录
            <select
              value={id}
              disabled={launch.isPending}
              onChange={(e) => {
                setUrl({ run: e.target.value })
                setPanel(null)
              }}
            >
              {!previous && <option value={id}>{id}</option>}
              {visible.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {option(r)}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="bt-button"
            aria-pressed={panel === 'compare'}
            disabled={
              launch.isPending || !previous || visible.length < 2 || !!list.error || !!detail.error
            }
            onClick={() => setPanel(panel === 'compare' ? null : 'compare')}
          >
            对比实验
          </button>
          <span className="bt-muted">
            {visible.length} 条记录
            {rows.length > visible.length
              ? ' · 已隔离 ' + (rows.length - visible.length) + ' 份旧版网格'
              : ''}
          </span>
        </div>
      )}
      {creating && catalog.data && (
        <NewExperiment
          catalog={catalog.data}
          previous={previous}
          busy={launch.isPending}
          submit={(data) => launch.mutate(data)}
          issue={launch.error ? failure(launch.error) : undefined}
          cancel={id ? () => setPanel(null) : undefined}
        />
      )}
      {panel === 'compare' && previous && visible.length > 1 && !list.error && !detail.error && (
        <Compare key={'compare-' + id} id={id} rows={visible} />
      )}
      {id && detail.isLoading && <Notice>正在核验清单与全部结果文件…</Notice>}
      {detail.error && <Notice type="error">{failure(detail.error)}</Notice>}
      {detail.data && !detail.error && <Result key={'result-' + id} run={detail.data} />}
      <footer>仅供研究。横线表示数据缺失、未成熟或不适用。实验使用上海时间，不触发推送。</footer>
    </div>
  )
}
