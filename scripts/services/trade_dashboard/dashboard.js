'use strict'
;(() => {
  const data = JSON.parse(document.getElementById('evidence').textContent)
  const root = document.getElementById('app')
  function tag(kind, text, cls) {
    const n = document.createElement(kind)
    if (cls) n.className = cls
    if (text != null) n.textContent = text
    return n
  }
  const num = (n, unit = '', digits = 2) =>
    Number.isFinite(n) ? n.toLocaleString('zh-CN', {maximumFractionDigits: digits}) + unit : '待核验'
  const pct = n => num(n, '%')
  const mark = x => x == null ? '未计算' : x ? '命中' : '未命中'
  const state = s => ({partial: '部分覆盖', source_failed: '来源异常', missing_data: '缺少资料',
    complete: '已核对'})[s] || '待核验'
  const panel = (title, note) => {
    const wrap = tag('section')
    wrap.append(tag('h2', title), tag('p', note, 'note'))
    root.append(wrap)
    return wrap
  }
  function table(head, rows) {
    const wrap = tag('div', null, 'table')
    const t = tag('table')
    const h = t.createTHead().insertRow()
    for (const col of head) h.append(tag('th', col))
    const b = t.createTBody()
    for (const row of rows) {
      const tr = b.insertRow()
      for (const v of row) tr.insertCell().textContent = v ?? '待核验'
    }
    wrap.append(t)
    return wrap
  }
  const fact = data.market.at(-1)
  const header = tag('header')
  header.append(tag('small', '仅限本机   /   离线复核'), tag('h1', '个人交易看板'),
    tag('p', '事实日 ' + data.fact + '　复核日 ' + data.report + '　' + state(data.status)))
  const metrics = tag('div', null, 'metrics')
  for (const [label, value] of [['上证涨跌', pct(fact.sh)], ['上涨占比', pct(fact.breadth)],
    ['非 ST 涨停', num(fact.up, ' 家')], ['核验跌停', num(fact.down, ' 家')]]) {
    const cell = tag('div')
    cell.append(tag('small', label), tag('strong', value))
    metrics.append(cell)
  }
  header.append(metrics)
  root.append(header)
  const plans = panel('盘前计划与盘面 [事实]', '近一个自然月。仅列当日 09:15 前可核验的人工确认版本。不读取实盘账本，未检查执行结果。')
  const select = tag('select')
  select.setAttribute('aria-label', '查看开放日')
  for (const day of data.market.toReversed ? data.market.toReversed() : [...data.market].reverse()) {
    const option = tag('option', day.day)
    option.value = day.day
    select.append(option)
  }
  const detail = tag('div')
  function updateDay() {
    const m = data.market.find(x => x.day === select.value)
    const p = data.plans.find(x => x.day === select.value)
    detail.replaceChildren(tag('p', '行情' + state(m.status) + '　上证 ' + pct(m.sh) +
      '　深成 ' + pct(m.sz) + '　上涨 ' + num(m.advance, ' 家') + '　下跌 ' + num(m.decline, ' 家') +
      '　成交额 ' + num(m.amount, ' 亿元') + '　最高连板 ' + num(m.height, ' 板')))
    detail.append(tag('p', '计划' + state(p.status) + '　可验证 ' + num(p.eligible, ' 份') +
      '　排除 ' + num(p.excluded, ' 份'), 'note'))
    if (p.items.length) detail.append(table(['对象', '代码', '原计划条件', '失效条件', '事实核验项', '有主观判断'],
      p.items.map(r => [r.name, r.code || '—', r.trigger || '未列', r.invalid || '未列', r.checks, r.subjective ? '有' : '无'])))
    const members = (m.ladder || []).filter(r => r.height != null && r.height > 1)
    if (members.length) detail.append(tag('p', '连板记录　' + members.map(r => r.name + ' ' + r.code + ' · ' + r.height + '板').join('　')))
  }
  select.addEventListener('change', updateDay)
  plans.append(select, detail)
  updateDay()
  const series = tag('details')
  series.append(tag('summary', '展开近月逐日数据'),
    table(['开放日', '上证', '深成', '成交额变化', '上涨占比', '非 ST 涨停', '核验跌停', '归档'],
      [...data.market].reverse().map(x => [x.day, pct(x.sh), pct(x.sz), pct(x.flow), pct(x.breadth),
        num(x.up), num(x.down), x.timely ? state(x.status) : '时点待核验'])))
  plans.append(series)
  const cross = data.cross_asset
  const assets = panel('跨资产共振 [判断]', '仅比较行情日一致的收盘值。A50 仅用 XIN9，恒科仅用指数，离岸人民币与中债收益率方向翻转。缺日不补值。')
  assets.append(tag('h3', cross.resonance.evaluated ? cross.summary.resonance_line : '六类资产均缺同日可比证据'))
  assets.append(table(['资产', '当日变化', '方向标记', '5 日对照上证', '20 日对照上证'],
    Object.entries(cross.resonance.details).map(([k, item]) => {
      const w = cross.divergence[k].windows
      return [item.name, num(item.change_value, item.change_kind === 'bps' ? ' bp' : '%'), item.stance, w[5].type, w[20].type]
    })))
  const trends = panel('趋势形态 [判断]', '只核对指定证券。以 61 个连续开放日的行情与复权因子计算，不改变评分、选股或观察池。')
  if (!data.trends.length) trends.append(tag('p', '未指定代码，形态未计算。'))
  else trends.append(table(['证券', '均线与量额', '串阳出坑', '双底首次放量突破', '覆盖'],
    data.trends.map(t => [[t.code, t.name].filter(Boolean).join(' '), mark(t.signals?.technical),
      mark(t.signals?.string_yang), mark(t.signals?.double_bottom), t.reason || state(t.status)])))
  const a = data.samples
  const history = panel('历史相似日 [判断]', '比较沪深涨跌、量能变化、上涨占比、涨停数与连板高度。先按距离选定互不重叠的区间，再观察上证反馈。')
  history.append(tag('p', a.reason || ('可比较 ' + a.valid + ' / ' + a.total + ' 日　入样 ' + a.selected.length + ' 日')))
  if (a.selected.length) history.append(table(['相似日', '距离', '次日', '第 3 日', '第 5 日'],
    a.selected.map(r => [r.day, num(r.distance), pct(r.path[1]), pct(r.path[3]), pct(r.path[5])])))
  root.append(tag('footer', '来源为本机盘后归档、交易日历、计划与行情快照。可能含事后补录。个人研究记录请勿外传。'))
})()
