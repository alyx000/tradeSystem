import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../lib/api'
import type { OperationsHealth } from '../lib/types'
import { stageLabel, statusLabel } from '../lib/ingestLabels'

const stepLabels: Record<string, string> = {
  market: '盘后主流程', core_minutes: '核心股分钟', opening_auction: '开盘竞价',
  board_events: '封开板事件', theme_breadth: '题材扩散', theme_minutes: '题材分钟',
  cross_market: '跨市场', broad_etf: '宽基 ETF', domestic_futures: '股指期货',
  bank_broker: '银行与券商', chinext_weights: '创业板权重',
}

function Metric({ title, value, note, warn }: {
  title: string; value: string; note: string; warn: boolean
}) {
  return (
    <div className="min-w-0 rounded-lg bg-slate-50 px-3 py-3">
      <div className="text-xs text-slate-600">{title}</div>
      <strong className={warn ? 'text-lg text-amber-800' : 'text-lg text-slate-900'}>{value}</strong>
      <p className="text-xs leading-5 text-slate-500">{note}</p>
    </div>
  )
}

function JobList({ jobs }: Pick<OperationsHealth, 'jobs'>) {
  const [all, setAll] = useState(false)
  const attention = jobs.filter(j => j.check !== '一致' || j.exit_code !== 0 || j.state === '未核验')
  if (!jobs.length) return <p className="text-sm text-amber-800">本机任务列表不可用，未核验。</p>
  return (
    <details className="text-sm">
      <summary className="cursor-pointer py-2 font-medium">当前调度 · {jobs.length} 项，{attention.length} 项需核对</summary>
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 text-xs text-slate-600">
        最近退出码来自本机当前会话，不能证明所选日的数据完整。
        <button className="rounded border border-slate-300 px-2 py-1 text-blue-700" onClick={() => setAll(!all)}>
          {all ? '只看需核对' : '查看所有任务'}
        </button>
      </div>
      {!all && !attention.length && <p className="text-xs">当前没有待核对任务</p>}
      <ul className="max-h-72 overflow-auto divide-y divide-gray-100">
        {(all ? jobs : attention).map(job => (
          <li key={job.name} className="grid grid-cols-3 gap-1 py-2 text-xs sm:grid-cols-[2fr_1fr_1fr_1fr]">
            <code className="col-span-3 break-all sm:col-span-1">{job.name}</code>
            <span>{job.check === '一致' ? '入口与时钟一致' : job.check}</span>
            <span>{job.state}</span>
            <span className={job.exit_code === 0 ? 'text-slate-600' : 'text-amber-800'}>
              {job.exit_code == null ? '退出码未核验' : '最近退出 ' + job.exit_code}
            </span>
          </li>
        ))}
      </ul>
    </details>
  )
}

export function OperationsBody({ view }: { view: OperationsHealth }) {
  const { coverage, jobs, steps, repairs, gate } = view
  const issues = coverage?.issues ?? []
  const eligible = issues.filter(item => !item.hold).length
  const aligned = jobs.filter(j => j.check === '一致').length
  const abnormal = steps.filter(step => step.exit_code !== 0)
  return (
    <>
      <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
        <Metric title="入口与时钟" value={jobs.length ? aligned + ' / ' + jobs.length : '未核验'}
          note="当前已安装的定时任务" warn={!jobs.length || aligned !== jobs.length} />
        <Metric title="盘后步骤" value={steps.length ? abnormal.length + ' 项非零退出' : '未核验'}
          note={steps.length ? '已读到 ' + steps.length + ' 个步骤回执' : '未读到当日回执'} warn={!steps.length || !!abnormal.length} />
        <Metric title="默认接口核验" value={coverage?.expected ? coverage.verified + ' / ' + coverage.expected : '未计算'}
          note={coverage?.status ?? '采集库未核验'} warn={coverage?.status !== '稳定'} />
        <Metric title="定向补采" value={gate ? '暂停' : eligible + ' 项符合条件'}
          note={gate ?? ('当日已尝试 ' + repairs.length + ' 项')} warn={!coverage || eligible > 0} />
      </div>
      {!!issues.length && (
        <ul className="divide-y divide-slate-100 text-sm">
          {issues.map(item => (
            <li key={item.stage + item.interface} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
              <span className="text-xs text-slate-500">{stageLabel(item.stage)}</span>
              <code className="break-all">{item.interface}</code>
              <strong className="text-amber-800">{item.reason}</strong>
              {item.detail && <span className="text-xs">{item.detail}</span>}
              {item.success_date && <span className="text-xs text-slate-500">成功回执事实日 {item.success_date}</span>}
              <span className="text-xs text-slate-500">最近成功运行 {item.last_success?.slice(0, 19).replace('T', ' ') ?? '未核验'}</span>
              <span className="text-xs text-slate-600">{item.hold ?? '符合单项补采条件'}</span>
            </li>
          ))}
        </ul>
      )}
      {!!repairs.length && <div className="text-sm">
        <h3 className="font-medium">当日补采回执</h3>
        {repairs.map(r => <p key={r.name + r.started_at} className="break-words text-xs leading-6">
          {r.started_at.slice(11, 19)} · {r.name} · {statusLabel(r.status)}
          {['success', 'partial', 'empty'].includes(r.status) && ' · ' + r.row_count + ' 行'}
        </p>)}
      </div>}
      {!!steps.length && (
        <details className="text-sm">
          <summary className="cursor-pointer py-2 font-medium">
            盘后步骤回执{abnormal.length ? ' · ' + abnormal.map(s => stepLabels[s.name] ?? s.name).join('、') + ' 需核对' : ''}
          </summary>
          <div className="flex flex-wrap gap-2">
            {steps.map(s => <span key={s.name} className={'rounded px-2 py-1 text-xs ' +
              (s.exit_code === 0 ? 'bg-slate-100' : 'bg-amber-50 text-amber-900')}>
              {stepLabels[s.name] ?? s.name} · 退出 {s.exit_code}
            </span>)}
          </div>
        </details>
      )}
      <JobList jobs={jobs} />
    </>
  )
}

export default function OperationsPanel({ date }: { date: string }) {
  const query = useQuery({
    queryKey: ['ingest-operations', date],
    queryFn: () => api.getOperationsHealth(date),
    enabled: !!date,
    refetchInterval: 60_000,
    retry: false,
  })
  const data = query.data
  return (
    <section aria-label="运行健康" className="space-y-3 rounded-lg border border-slate-200 bg-white p-4 text-slate-800">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-semibold">运行健康 · {date}</h2>
          <p className="text-xs text-slate-500">盘后两阶段合计 · 仅查看，刷新不会执行补采</p>
        </div>
        <button onClick={() => void query.refetch()} disabled={query.isFetching || !date}
          className="rounded border border-slate-200 px-3 py-1 text-xs text-blue-700 disabled:text-slate-500">
          {query.isFetching ? '核验中…' : '刷新运行状态'}
        </button>
      </div>
      {query.isError || (!query.isPending && data?.date !== date)
        ? <p role="status" className="text-sm text-amber-800">运行状态未核验，请检查本机服务。</p>
        : data && <OperationsBody view={data} />}
      {data?.date === date && !query.isError && <p className="text-xs text-slate-500">
        本次核验 {data.checked_at.slice(0, 19).replace('T', ' ')}（上海时间）
      </p>}
    </section>
  )
}
