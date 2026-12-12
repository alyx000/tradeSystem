import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { backtests, failure } from '../../lib/backtest'
import { num, translate } from './format'
import { Notice, Tag } from './Pieces'

export default function Scorecards() {
  const [chosen, setChosen] = useState('')
  const q = useQuery({ queryKey: ['bt', 'scorecards'], queryFn: backtests.scorecards })
  const items = q.data?.items ?? []
  const invalid = q.data?.invalid.length ?? 0
  const current = items.find((s) => s.score_id === chosen) ?? items[0]
  const different = chosen && current && current.score_id !== chosen
  return (
    <section className="bt-score" aria-label="策略每日成绩单">
      <div className="bt-between">
        <div className="bt-inline">
          <h2>策略每日成绩单</h2>
          {current && !q.error && <Tag state={current.status} />}
        </div>
        {!q.error && current && (
          <div className="bt-inline bt-score-nav">
            <label className="bt-select">
              成绩版本
              <select value={current.score_id} onChange={(event) => setChosen(event.target.value)}>
                {items.map((s) => (
                  <option key={s.score_id} value={s.score_id}>
                    {s.date} · {s.standard ? '标准日更' : '自选范围'} · {s.created_at.slice(11, 16)}{' '}
                    · {s.score_id.slice(-5)}
                  </option>
                ))}
              </select>
            </label>
            <a
              className="bt-report"
              target="_blank"
              rel="noreferrer"
              href={'/api/backtest/scorecards/' + encodeURIComponent(current.score_id) + '/report'}
            >
              查看成绩单 <span aria-hidden="true">↗</span>
            </a>
          </div>
        )}
      </div>
      {q.error ? (
        <Notice type="error">{failure(q.error)}</Notice>
      ) : q.isLoading ? (
        <p role="status" className="bt-muted">
          正在核验本地成绩单…
        </p>
      ) : (
        <>
          {invalid > 0 && (
            <Notice type="warning">
              {invalid} 份成绩单未通过文件校验，已隔离。只展示可核验版本。
            </Notice>
          )}
          {different && (
            <Notice type="warning">原选版本已不可用，当前显示 {current.date} 的可核验记录。</Notice>
          )}
          {current ? (
            <div className="bt-score-data">
              <div>
                <strong>
                  {current.start} 至 {current.date}
                </strong>
                <small>
                  {current.lookback} 个开放日 · {current.count} 个策略 · 最近 30 份归档
                </small>
              </div>
              <div>
                <strong>{num(current.today_signals)}</strong>
                <small>当日已核信号人次 · {translate(current.today_status)}</small>
              </div>
              <div>
                <strong>
                  量能 {current.visible_days.volume} 日 · 情绪 {current.visible_days.emotion} 日 ·
                  主线 {current.visible_days.lead} 日
                </strong>
                <small>盘前环境覆盖 · 信号收益未扣成本</small>
              </div>
            </div>
          ) : (
            <p className="bt-muted">
              {invalid
                ? '本地暂无通过校验的成绩单。'
                : '尚无本地成绩单。归档后可查看胜率、回撤、连续负反馈与环境对照。'}
            </p>
          )}
        </>
      )}
    </section>
  )
}
