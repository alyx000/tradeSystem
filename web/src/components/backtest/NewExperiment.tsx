import { useState } from 'react'
import type { FormEvent } from 'react'
import type { Catalog, Experiment, Mode, Params, Task } from '../../lib/backtest'
import { cohorts, modes, translate } from './format'
import { Notice } from './Pieces'

const baseModes = Object.keys(modes) as Mode[]
const exitDays = [1, 2, 3, 5]
const topKs = [1, 3, 5]
const stops = [0, 3, 5, 7]
type Axis = 'hold' | 'top_k' | 'stop_loss'

function Numbers({
  name,
  label,
  initial,
  min = 0,
  max,
  step = 'any',
  optional = false,
}: {
  name: string
  label: string
  initial?: number
  min?: number
  max?: number
  step?: number | string
  optional?: boolean
}) {
  return (
    <label>
      {label}
      <input
        type="number"
        name={name}
        required={!optional}
        step={step}
        min={min}
        max={max}
        defaultValue={initial}
        placeholder={optional ? '不限制' : undefined}
      />
    </label>
  )
}

function Choices({
  name,
  options,
  suffix = '',
}: {
  name: Axis
  options: number[]
  suffix?: string
}) {
  return (
    <div className="bt-inline">
      <strong className="bt-axis-caption">{translate(name)}</strong>
      {options.map((n) => (
        <label key={n} className="bt-choice">
          <input type="checkbox" name={'axis-' + name} value={n} defaultChecked />
          {n ? n + suffix : '关闭'}
        </label>
      ))}
    </div>
  )
}

type Props = {
  catalog: Catalog
  previous?: Experiment
  busy: boolean
  issue?: string
  submit: (data: Task) => void
  cancel?: () => void
}
export default function NewExperiment({ catalog, previous, busy, issue, submit, cancel }: Props) {
  const [names, setNames] = useState(['board-break'])
  const [modelSearch, setModelSearch] = useState('')
  const [stages, setStages] = useState<string[]>([])
  const normalize = (v: string) => v.toLowerCase().replace(/[:：]/g, '')
  const keyword = normalize(modelSearch.trim())
  const visible = catalog.strategies.filter((s) =>
    normalize([s.title, s.name, ...s.stages, ...s.stages.map(translate)].join(' ')).includes(
      keyword,
    ),
  )
  const selected = catalog.strategies.filter((s) => names.includes(s.name))
  const extras = selected.filter((s) => s.standard_scorecard === false)
  const library = selected.length > 0 && selected.every((s) => s.signal_source === 'signals.sqlite3')
  const slots = [...new Set(selected.flatMap((s) => s.stages))]
  const filtered = selected.filter(
    (s) => stages.length > 0 && !s.stages.some((k) => stages.includes(k)),
  )

  function toggleModel(name: string, checked: boolean) {
    const updated = checked ? [...names, name] : names.filter((n) => n !== name)
    setNames(updated)
    if (!checked) {
      const remaining = catalog.strategies.filter((s) => updated.includes(s.name))
      setStages((current) => current.filter((k) => remaining.some((s) => s.stages.includes(k))))
    }
  }
  const [mode, setMode] = useState<Mode>('vectorbt')
  const [pool, setPool] = useState('pk')
  const [entryChoice, setEntryChoice] = useState('next-window')
  const [fixed, setFixed] = useState(false)
  const [problem, setProblem] = useState('')
  const [start, setStart] = useState(previous?.start ?? '')
  const [end, setEnd] = useState(previous?.end ?? '')
  const boardOnly = names.length === 1 && names[0] === 'board-break'
  const entry = boardOnly ? entryChoice : 'next-window'
  const cohort = boardOnly ? pool : 'all'
  const byRank = ['pk', 'mechanical'].includes(cohort)
  const isTrade = mode !== 'vectorbt'
  const isGrid = mode === 'optimize'
  const missing = ['vectorbt', 'pyarrow', 'scipy', ...(isTrade ? ['rqalpha'] : [])].filter(
    (k) => catalog.frameworks[k] === null,
  )

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!names.length || start > end || !start || !end) {
      setProblem('请选择策略和有效的起止日期。')
      return
    }
    const data = new FormData(event.currentTarget)
    const val = (key: string) => String(data.get(key) ?? '')
    const n = (key: string) => Number(val(key))
    const optional = (key: string) => (val(key) === '' ? null : n(key))
    const pct = (key: string) => n(key) / 100
    const params: Params = {
      cohort,
      top_k: byRank ? n('top_k') : 3,
      stages: data.getAll('stage').map(String),
      include_partial: data.has('partial'),
      min_amount_yi: optional('amount'),
      min_sector_pct: boardOnly ? optional('sector') : null,
      index_ma: n('ma'),
    }
    if (isTrade) {
      Object.assign(params, {
        initial_cash: n('capital'),
        hold: n('hold'),
        stop_loss: pct('stop') || null,
        allocation: fixed ? 'fixed' : 'equal',
        max_exposure: pct('cap'),
        entry,
        participation: pct('participation'),
        slippage_bps: n('slip'),
        commission_bps: n('fee'),
        minimum_fee: n('minimum'),
      })
      if (fixed) params.weight = pct('weight')
    }
    const job: Task['job'] = {
      strategies: names,
      start,
      end,
      engine: isTrade ? 'rqalpha' : 'vectorbt',
      operation: isGrid ? 'optimize' : 'run',
      params,
    }
    if (isGrid) {
      const values = (k: Axis) => data.getAll('axis-' + k).map(Number)
      const axes: NonNullable<Task['job']['grid']>['axes'] = {
        hold: values('hold'),
        stop_loss: values('stop_loss').map((v) => (v ? v / 100 : null)),
      }
      if (byRank) axes.top_k = values('top_k')
      if (Object.values(axes).some((v) => !v.length)) {
        setProblem('每个验证参数至少勾选一项。')
        return
      }
      job.grid = { train_days: n('train'), test_days: n('test'), axes }
    }
    setProblem('')
    submit({ input_by: 'USER', job })
  }

  return (
    <form className="bt-panel bt-form" aria-label="新建回测" onSubmit={onSubmit}>
      <div className="bt-between">
        <h3>新建实验</h3>
        <span className="bt-muted">上海时间 · {library ? '统一信号历史库' : '仅使用本地历史档案'}</span>
      </div>
      <fieldset disabled={busy}>
        <div className="bt-modes">
          {baseModes.map((k) => (
            <label key={k} className={mode === k ? 'chosen' : ''}>
              <input
                type="radio"
                value={k}
                name="mode"
                checked={mode === k}
                onChange={() => setMode(k)}
              />
              <span>
                {modes[k]}
                <small>
                  {k === 'vectorbt'
                    ? 'VectorBT · 独立反馈'
                    : k === 'rqalpha'
                      ? 'RQAlpha · 共享资金'
                      : '双引擎 · 滚动留出'}
                </small>
              </span>
            </label>
          ))}
        </div>
        <div className="bt-choose">
          <div className="bt-between">
            <strong>
              选股模型{' '}
              <small style={{ display: 'inline' }}>
                已选 {names.length} / {catalog.strategies.length} 项
              </small>
            </strong>
            <input
              aria-label="筛选模型"
              type="search"
              placeholder="搜索模型、时槽或策略编号"
              value={modelSearch}
              onChange={(e) => setModelSearch(e.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') event.preventDefault()
              }}
            />
          </div>
          {keyword && !visible.length && (
            <p className="bt-muted">没有匹配的模型。清空搜索可查看全部。</p>
          )}
          <div className="bt-filters">
            {visible.map((s) => (
              <label key={s.name} className="bt-choice">
                <input
                  type="checkbox"
                  checked={names.includes(s.name)}
                  onChange={(e) => toggleModel(s.name, e.target.checked)}
                />
                {s.title}
              </label>
            ))}
          </div>
          <p className="bt-muted" aria-live="polite">
            当前选择 · {selected.map((s) => s.title).join('、') || '尚未选择策略'}
          </p>
          {extras.length > 0 && (
            <p className="bt-muted">
              补充模型 · {extras.map((s) => s.title).join('、')}。可单独回测，不计入标准日更。
            </p>
          )}
          {stages.length > 0 && (
            <p className="bt-muted" aria-live="polite">
              生效时段 · {stages.map(translate).join('、')}
            </p>
          )}
          {filtered.length > 0 && (
            <Notice type="warning">
              时段不匹配，未纳入本次入选样本的模型有{filtered.map((s) => s.title).join('、')}
              。可在下方时段设置中调整。
            </Notice>
          )}
        </div>
        <div className="bt-fields">
          <label>
            开始日期
            <input type="date" required value={start} onChange={(e) => setStart(e.target.value)} />
          </label>
          <label>
            结束日期
            <input
              type="date"
              required
              min={start}
              value={end}
              onChange={(e) => setEnd(e.target.value)}
            />
          </label>
          <label>
            候选分组
            <select value={cohort} disabled={!boardOnly} onChange={(e) => setPool(e.target.value)}>
              {Object.entries(cohorts).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          {byRank && (
            <Numbers
              label="前 K 名（并列全留）"
              name="top_k"
              initial={3}
              min={1}
              max={500}
              step={1}
            />
          )}
          {isTrade && (
            <>
              <Numbers
                label="初始资金（元）"
                name="capital"
                initial={1000000}
                min={100}
                max={1e11}
              />
              <label>
                入场窗口
                <select
                  name="entry"
                  value={entry}
                  onChange={(e) => setEntryChoice(e.target.value)}
                  disabled={!boardOnly}
                >
                  <option value="next-window">次日 09:32–09:42</option>
                  <option value="minute">可用后首个完整分钟</option>
                </select>
              </label>
              <label>
                持有开放日
                <select name="hold" defaultValue={2}>
                  {exitDays.map((n) => (
                    <option key={n} value={n}>
                      {n} 日
                    </option>
                  ))}
                </select>
              </label>
              <label>
                收盘触发止损
                <select name="stop" defaultValue={0}>
                  {stops.map((n) => (
                    <option key={n} value={n}>
                      {n ? n + '%' : '关闭'}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                资金分配
                <select
                  value={fixed ? 'fixed' : 'equal'}
                  onChange={(e) => setFixed(e.target.value === 'fixed')}
                >
                  <option value="equal">等权分配</option>
                  <option value="fixed">固定比例</option>
                </select>
              </label>
              {fixed && (
                <Numbers name="weight" label="单只比例（%）" initial={10} min={0.01} max={100} />
              )}
              <Numbers label="总仓位上限（%）" name="cap" initial={80} min={0.01} max={100} />
            </>
          )}
        </div>
        {isGrid && (
          <div className="bt-grid-config">
            <strong>滚动验证参数</strong>
            <p className="bt-muted">
              上方配置用于单独模拟。下方勾选值构成网格，训练后按时间顺序留出验证。次日入场时，验证窗至少需要持有日数加两天。
            </p>
            <div className="bt-fields">
              <Numbers
                name="train"
                label="训练窗（开放日）"
                initial={6}
                min={3}
                max={1500}
                step={1}
              />
              <Numbers
                name="test"
                label="验证窗（开放日）"
                initial={3}
                min={2}
                max={1000}
                step={1}
              />
            </div>
            {byRank && <Choices name="top_k" options={topKs} />}
            <Choices name="hold" options={exitDays} suffix=" 日" />
            <Choices name="stop_loss" options={stops} suffix="%" />
          </div>
        )}
        <details>
          <summary>时段、过滤条件{isTrade ? '与交易成本' : ''}</summary>
          <div className="bt-inline mt-3">
            <strong>时段</strong>
            {slots.map((k) => (
              <label key={k} className="bt-choice">
                <input
                  type="checkbox"
                  name="stage"
                  value={k}
                  checked={stages.includes(k)}
                  onChange={(event) =>
                    setStages(
                      event.target.checked ? [...stages, k] : stages.filter((key) => key !== k),
                    )
                  }
                />
                {translate(k)}
              </label>
            ))}
            <span className="bt-muted">时段筛选对所有模型生效。不勾选表示所有时段</span>
          </div>
          <div className="bt-fields">
            <Numbers label="昨成交额下限（亿元）" name="amount" optional />
            <label>
              上证昨日均线
              <select name="ma" defaultValue={0}>
                <option value={0}>不限制</option>
                <option value={5}>不低于 MA5</option>
                <option value={20}>不低于 MA20</option>
              </select>
            </label>
            {boardOnly && (
              <Numbers label="行业中位涨幅下限（%）" name="sector" min={-100} max={100} optional />
            )}
            {isTrade && (
              <>
                <Numbers
                  name="participation"
                  label="成交量参与率（%）"
                  initial={1}
                  min={0.001}
                  max={100}
                />
                <Numbers name="slip" label="滑点（基点）" initial={5} max={1000} />
                <Numbers name="fee" label="佣金（基点）" initial={3} max={100} />
                <Numbers name="minimum" label="最低佣金（元）" initial={5} max={1000} />
              </>
            )}
          </div>
        </details>
        <label className="bt-choice">
          <input type="checkbox" name="partial" />
          纳入部分批次做敏感性实验，仍保留缺口标记
        </label>
      </fieldset>
      {!boardOnly && names.length > 0 && (
        <Notice>
          原始名单与收盘复算分别保留来源和时点。组合按次日窗口模拟，默认仅选完整批次。研究部分覆盖的策略时，可勾选纳入部分批次。
        </Notice>
      )}
      {missing.length > 0 && (
        <Notice type="error">研究环境缺少 {missing.join('、')}，请核对独立依赖。</Notice>
      )}
      {(problem || issue) && <Notice type="error">{problem || issue}</Notice>}
      <div className="bt-between">
        <span className="bt-muted">
          {busy
            ? '正在核验历史档案并计算，请勿重复提交。'
            : '请求者 USER · 只归档实验，不发消息，不改交易数据。'}
        </span>
        <div className="bt-inline">
          {cancel && (
            <button type="button" className="bt-button" disabled={busy} onClick={cancel}>
              取消
            </button>
          )}
          <button
            type="submit"
            className="bt-button primary"
            disabled={busy || !names.length || !!missing.length}
          >
            {busy ? '运行中…' : '运行并归档'}
          </button>
        </div>
      </div>
    </form>
  )
}
