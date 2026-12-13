"use strict";
const $ = (id) => document.getElementById(id);
const { doc, stocks, trends } = JSON.parse($("payload").textContent);
const all = doc.rows,
  primary = all.filter((x) => x.cohort === "all");
const escape = (v) =>
  String(v ?? "—").replace(
    /[&<>"']/g,
    (ch) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        ch
      ],
  );
const size = (v) => (v == null ? "—" : v.toLocaleString("zh-CN"));
const pct = (x, d = 2) =>
  x == null ? "—" : `${x > 0 ? "+" : ""}${(x * 100).toFixed(d)}%`;
const rate = (x) => (x == null ? "—" : `${(x * 100).toFixed(1)}%`);
const delta = (x) =>
  x == null ? "—" : `${x > 0 ? "+" : ""}${(x * 100).toFixed(2)} 个百分点`;
const tone = (x) =>
  x == null || Math.abs(x) < 1e-10 ? "" : x > 0 ? "pos" : "neg";
const paint = (x) => `<b class="${tone(x)}">${pct(x)}</b>`;
const buttons = (key, value) =>
  document
    .querySelectorAll(`[data-${key}]`)
    .forEach((x) =>
      x.setAttribute("aria-pressed", String(x.dataset[key] === value)),
    );
const days = doc.days;
const labels = {
  unarchived: "无归档",
  ambiguous: "批次冲突",
  source_failed: "来源失败",
  unverified: "未核实",
  other_version: "其他规则",
  skipped: "未运行",
  complete: "完整",
  partial: "部分",
  missing_data: "缺选股数据",
  ok: "到期",
  pending: "待到期",
  empty: "空名单",
};
const feedbackLabels = { ...labels, missing_data: "缺行情" };
const dim = { volume: "量能", emotion: "情绪代理", lead: "主线代理" };
const axisLabels = {
  volume: ["放量", "缩量", "平量"],
  emotion: ["冰点", "高潮", "退潮", "分化"],
  lead: ["主线强", "主线弱", "主线分化"],
};
const state = {
  scope: "observed",
  step: "1",
  tab: "scores",
  source: "archive",
  period: "auto",
  order: "days",
  direction: -1,
  axis: "volume",
  query: "",
  empty: false,
};
const displayTitle = (r) => {
  if (r.strategy === "ma-breakout")
    return r.title.replace("均线突破", "4日均线拐头");
  if (r.stage === "post-emotion")
    return r.title.replace("情绪核心新增二连板", "昨日二板股今日表现");
  return r.title;
};
const normalize = (s) => s.toLowerCase().replace(/\s+/g, "");
const shown = (r) =>
  [
    r.title, displayTitle(r), r.strategy,
    r.strategy === "ma-breakout" ? "MA4" : "",
    r.stage === "post-emotion" ? "二进三晋级率" : "",
  ]
    .some((s) => normalize(s).includes(state.query));
const scope = (r) => r.scopes[state.scope];
const summary = (r) => scope(r).horizons[state.step];
const allowed = (r) =>
  (r.state === "complete" && state.scope !== "partial") ||
  (r.state === "partial" && state.scope !== "strict");
const due = (d, h) => allowed(d) && d.horizons[h]?.state === "ok";
const datestr = (s) => (s ? s.slice(5) : "—");
const titlebtn = (r) =>
  `<button class="name" data-open="${all.indexOf(r)}">${escape(displayTitle(r))}</button>`;
const dataBadge = (r) => {
  if (r.origin === "recomputed") return "收盘复算";
  return r.stage === "post-emotion" ? "原始名单 · 仅新入选股" : "原始名单";
};
const empty = (text) => `<div class="none">${text}</div>`;
const table = (headers, rows, kind = "") =>
  `<div class="scroll ${kind}"><table><thead><tr>${headers.map((x) => `<th>${x}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
const td = (v) => `<td>${v}</td>`;
const tr = (cells, cls = "") =>
  `<tr class="${cls}">${cells.map(td).join("")}</tr>`;
const stat = (r, h = "1") => scope(r).horizons[h];
function today(d) {
  if (d.n == null) return `<span class="muted">${labels[d.state]}</span>`;
  if (!allowed(d)) return `<span class="muted">已过滤</span>`;
  if (d.state === "partial")
    return `<span class="tag-alt">${d.n ? size(d.n) + " · 部分" : "部分未见"}</span>`;
  return `<span class="tag">${size(d.n)}</span>`;
}
const matured = (r) => r.daily.at(-1 - Number(state.step));
function promotion(h) {
  if (!("promoted_to_three" in h)) return "";
  const count = h.promoted_to_three;
  if (!Number.isInteger(count) || count < 0 || count > h.n || !(h.n > 0))
    return "<small>二进三晋级率未核实</small>";
  const perMille = Math.round((count * 1000) / h.n);
  return `<small>二进三晋级率 ${(perMille / 10).toFixed(1)}%（${count}/${h.n}）</small>`;
}
function recent(r) {
  const d = matured(r);
  if (!d) return "—";
  if (d.n == null || !allowed(d)) return today(d);
  const h = d.horizons[state.step];
  if (h.state === "missing_data") {
    const extra = promotion(h);
    return `<button data-open="${all.indexOf(r)}" data-date="${d.day}">缺证 ${h.missing} / ${h.n}<small>${extra ? "涨跌未计" : "整日不计"}</small>${extra}</button>`;
  }
  if (h.state !== "ok")
    return h.state === "empty"
      ? d.state === "partial"
        ? "部分未见"
        : "空名单"
      : feedbackLabels[h.state];
  return `<button data-open="${all.indexOf(r)}" data-date="${d.day}">${paint(h.avg)}<small>${d.state === "partial" ? "部分 · " : ""}涨 ${size(h.wins)} / ${size(h.n)}</small>${promotion(h)}</button>`;
}
function linechart(values, w = 102, h = 28) {
  let equity = 1,
    high = 1,
    low = 1;
  const series = values.map((x) => {
    if (x === null) return null;
    equity *= 1 + x;
    high = Math.max(high, equity);
    low = Math.min(low, equity);
    return equity;
  });
  if (!series.some((x) => x != null)) return "—";
  const y = (v) =>
    high === low ? h / 2 : 4 + ((h - 8) * (high - v)) / (high - low);
  const points = series.map((v, i) =>
    v == null
      ? null
      : `${(3 + ((w - 6) * (i + 1)) / series.length).toFixed(1)},${y(v).toFixed(1)}`,
  );
  const color = equity >= 1 ? "#b84139" : "#087862";
  const segments = points
    .map((p, i) => (p ? `${i > 0 && points[i - 1] ? "L" : "M"}${p}` : ""))
    .join(" ");
  const dots = points
    .map((p, i) =>
      p && (!points[i - 1] || !points[i + 1])
        ? `<circle cx="${p.split(",")[0]}" cy="${p.split(",")[1]}" r="${h > 40 ? 2.4 : 1.5}" fill="${color}"/>`
        : "",
    )
    .join("");
  return `<svg viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" preserveAspectRatio="none" role="img" aria-label="有效日复利曲线 ${pct(equity - 1)}"><line x1="0" x2="${w}" y1="${y(1)}" y2="${y(1)}" stroke="#abbfc4" stroke-dasharray="3 3"/><path d="${segments}" stroke="${color}" stroke-width="${h > 40 ? 2 : 1.6}" stroke-linejoin="round" fill="none" vector-effect="non-scaling-stroke"/>${dots}</svg>`;
}
const dailyValues = (r) =>
  r.daily.slice(0, -1).map((d) => (due(d, "1") ? d.horizons["1"].avg : null));
function cards() {
  const valid = primary
    .map((r) => r.daily.at(-2))
    .filter((d) => d && due(d, "1"));
  const n = valid.reduce((a, b) => a + b.n, 0);
  const counted = primary.filter((r) => stat(r).n > 0);
  const sc =
    state.scope === "observed"
      ? "含部分批次"
      : state.scope === "partial"
        ? "仅部分批次"
        : "仅完整批次";
  const now = primary.map((r) => r.daily.at(-1)).filter(allowed);
  const total = now.length ? now.reduce((a, d) => a + d.n, 0) : null;
  const countByScope = (k) =>
    size(primary.reduce((a, r) => a + r.scopes[k].horizons["1"].n, 0));
  const kpi = (title, value, subtitle) =>
    `<div class="kpi"><span>${title}</span><strong>${value}</strong><small>${subtitle}</small></div>`;
  $("cards").innerHTML =
    kpi("当日已核信号", size(total), `${now.length} 份名单 · ${sc}`) +
    kpi(
      "今日到期可计分",
      n ? size(n) : "—",
      `${datestr(days.at(-2))} 信号的 T+1 人次`,
    ) +
    kpi(
      "T+1 可计分策略",
      `${new Set(counted.map((r) => r.strategy)).size} / ${doc.strategies.length}`,
      state.scope === "observed" && counted.length
        ? `完整 ${countByScope("strict")} 次 · 部分 ${countByScope("partial")} 次`
        : "有可计分的 T+1 样本",
    ) +
    kpi(
      "T+1 已计分人次",
      counted.length ? size(counted.reduce((a, r) => a + stat(r).n, 0)) : "—",
      `整日剔除 ${size(primary.reduce((a, r) => a + stat(r).excluded_n, 0))} 次，其中缺证 ${size(primary.reduce((a, r) => a + stat(r).missing_n, 0))} 次`,
    );
  const losses = counted
    .filter((r) => stat(r).loss_run >= 2)
    .sort((a, b) => stat(b).loss_run - stat(a).loss_run);
  const contrasts = counted.flatMap((r) =>
    Object.values(scope(r).groups)
      .flat()
      .filter((x) => x.enough && x.interval?.[0] * x.interval?.[1] > 0)
      .map((x) => ({ r, x })),
  );
  contrasts.sort((a, b) => Math.abs(b.x.delta) - Math.abs(a.x.delta));
  let focus = "暂无连续两日负反馈且当前记录可核的策略。缺证日会中断计数。";
  if (losses.length)
    focus =
      losses
        .slice(0, 3)
        .map((r) => `${titlebtn(r)} 连续 ${stat(r).loss_run} 日`)
        .join("，") + "。按已到期日均小于零统计。";
  const item = contrasts[0];
  let observation =
    "暂无同时满足样本门槛且重抽区间未跨零的组。查看环境对照可核对每一组的样本量。";
  if (item) {
    const { x, r } = item;
    observation = `${titlebtn(r)} 在${x.bucket}的 ${x.days} 日平均 ${paint(x.mean_daily)}，其他已知环境 ${x.other_days} 日平均 ${paint(x.other_mean)}。${x.partial_days ? `该组有 ${x.partial_days} 日仅部分覆盖。` : ""}窗内筛选的差异仍需后续样本验证。`;
  }
  $("findings").innerHTML =
    `<div><span class="eyebrow">[事实] 连续负反馈 · 全候选</span><p>${focus}</p></div><div><span class="eyebrow">[判断] 值得继续核验的环境差异</span><p>${observation}</p></div>`;
}
function header(label, key) {
  const active = state.order === key;
  return `<button data-order="${key}">${label} ${active ? (state.direction < 0 ? "↓" : "↑") : "↕"}</button>`;
}
function sorted(rows) {
  const field = (r) =>
    state.order === "title"
      ? displayTitle(r)
      : state.order === "today"
        ? allowed(r.daily.at(-1))
          ? r.daily.at(-1).n
          : null
        : state.order === "recent"
          ? matured(r) && due(matured(r), state.step)
            ? matured(r).horizons[state.step].avg
            : null
          : summary(r)[state.order];
  return [...rows].sort((a, b) => {
    const x = field(a),
      y = field(b);
    if (x == null || y == null) return Number(x == null) - Number(y == null);
    return (
      state.direction *
      (typeof x === "string" ? x.localeCompare(y, "zh-CN") : x - y)
    );
  });
}
const directions = ["走强", "走弱", "分化", "单项变化", "持平", "样本不足"];

const periodKeys = Object.keys(trends[0]?.observed.windows || {}).filter((key) => 2 * Number(key) < days.length);
for (const key of periodKeys) {
  const button = document.createElement("button");
  button.dataset.period = key;
  button.textContent = key + "日";
  $("trend-periods").appendChild(button);
}

function dateSpan(part) {
  if (!part.length) return "无记录";
  return part.length === 1 ? datestr(part[0]) : `${datestr(part[0])} 至 ${datestr(part.at(-1))}`;
}

function trendBars(r, n) {
  const history = r.daily.slice(-2 * n - 1, -1);
  const values = history.map((d) => (due(d, "1") ? d.horizons["1"].avg : null));
  const scale = Math.max(0.00001, ...values.map((x) => Math.abs(x ?? 0)));
  const bars = history.map((day, i) => {
    const v = values[i];
    const status = !allowed(day) && day.n != null
      ? "已过滤"
      : day.state === "partial" && day.n === 0
        ? "部分覆盖，未见可核入选"
        : feedbackLabels[day.horizons["1"]?.state] || labels[day.state];
    const desc = escape(`${day.day} 入选 · 次日 ${v == null ? status : pct(v)}`);
    const bar = v == null
      ? "—"
      : `<i class="${tone(v)}" style="height:${Math.max(2, (Math.abs(v) * 48) / scale)}%"></i>`;
    return `<button data-open="${all.indexOf(r)}" data-date="${escape(day.day)}" title="${desc}" aria-label="${desc}">
      <span>${bar}</span>${escape(day.day.slice(-2))}</button>`;
  });
  const group = (title, slice, dates) =>
    `<div><small>${title}　${escape(dateSpan(dates.map((d) => d.day)))}</small>
      <div class="trend-bars">${slice.join("")}</div></div>`;
  return `<div class="trend-days${n > 5 ? " stacked" : ""}">
    ${group("前段", bars.slice(0, -n), history.slice(0, -n))}
    ${group("近段", bars.slice(-n), history.slice(-n))}</div>`;
}

function trendCard({ r, t, period, view }) {
  const a = t.before, b = t.recent;
  const diff = (key, digits) => {
    if (!a.enough || !b.enough) return "";
    const change = b[key] - a[key];
    return `<small class="${tone(change)}">${change > 0 ? "+" : ""}${change.toFixed(digits)} 个百分点</small>`;
  };
  const picks = (x) => `${size(x.days)}天 · ${size(x.n)}次`;
  const winRate = (x) => x.rate_pct == null ? "—" : x.rate_pct.toFixed(1) + "%";
  const price = (x) => x.mean_pct == null ? "—" :
    `<span class="${tone(x.mean_pct)}">${x.mean_pct > 0 ? "+" : ""}${x.mean_pct.toFixed(2)}%</span>`;
  const field = (title, renderer, change = "") =>
    `<div><span>${title}</span><b>${renderer(a)}</b><span>→</span><b>${renderer(b)}</b>${change}</div>`;
  const hint = [];
  if (view.loss_run >= 2) hint.push(`连跌${view.loss_run}天`);
  const incomplete = a.partial_days + b.partial_days;
  if (incomplete) hint.push(`${incomplete} 天仅部分覆盖`);
  const missing = a.excluded_n + b.excluded_n;
  if (missing) hint.push(`缺行情剔除 ${size(missing)} 次`);
  const direction = t.direction === "走强" ? "up" : t.direction === "走弱" ? "down" : "";
  const total = view.total;
  const fallback = t.direction === "样本不足" && total.n
    ? `<p class="trend-total">近${days.length}日　${size(total.wins)}/${size(total.n)} 涨（${winRate(total)}），平均 ${price(total)}</p>`
    : "";
  const title = days.length > period * 2 ? period + "日" : "历史较短";
  return `<article class="trend-card">
    <div class="trend-top">${titlebtn(r)}<strong class="${direction}">${title} · ${escape(t.direction)}</strong></div>
    <div class="trend-numbers">
      ${field("胜率", winRate, diff("rate_pct", 1))}
      ${field("平均涨跌", price, diff("mean_pct", 2))}
      ${field("有效样本", picks)}
    </div>
    ${fallback}${trendBars(r, period)}
    ${hint.length ? `<small>${hint.join(" · ")}</small>` : ""}
  </article>`;
}

function showTrends() {
  buttons("source", state.source);
  buttons("period", state.period);
  const auto = state.period === "auto";
  const n = Number(state.period);
  $("trend-dates").textContent = auto
    ? periodKeys.length
      ? "自动选取每个模型样本充足的最短周期。选择天数后，所有模型按相同日期对比。"
      : "已到期的选股日不足两个周期，暂不判断方向。"
    : `前${n}日　${dateSpan(days.slice(-2 * n - 1, -n - 1))}　／　近${n}日　${dateSpan(days.slice(-n - 1, -1))}`;
  const items = all
    .map((r, i) => {
      const view = trends[i][state.scope];
      const period = auto ? view.auto : n;
      return { r, period, view, t: view.windows[period] };
    })
    .filter(({ r }) =>
      shown(r) && (state.source === "pk3"
        ? r.cohort === "pk3"
        : r.cohort === "all" && r.origin === state.source),
    );
  const select = $("trend-filter");
  const filter = select.value || "全部";
  select.innerHTML = ["全部", ...directions]
    .map((direction) => {
      const count = direction === "全部"
        ? items.length
        : items.filter(({ t }) => t.direction === direction).length;
      return `<option value="${direction}">${direction}（${count}）</option>`;
    })
    .join("");
  select.value = filter;
  const list = items.filter(({ t }) => filter === "全部" || t.direction === filter);
  const order = (t) => directions.indexOf(t.direction);
  const movement = (t) => t.direction === "样本不足"
    ? t.recent.n + t.before.n
    : Math.abs(t.recent.mean_pct - t.before.mean_pct);
  list.sort((a, b) => order(a.t) - order(b.t) || movement(b.t) - movement(a.t));
  const visible = ({ t, view }) => t.before.n || t.recent.n || (auto && view.total.n);
  const active = list.filter(visible);
  const inactive = list.filter((x) => !visible(x));
  const cards = active.length
    ? `<div class="trend-grid">${active.map(trendCard).join("")}</div>`
    : empty("所选范围内暂无可计分的次日成绩。");
  const rest = inactive.length
    ? `<details class="pending"><summary>两段都无成绩的记录（${inactive.length}）</summary>${inactive.map(({ r }) => titlebtn(r)).join("")}</details>`
    : "";
  $("trend-list").innerHTML = cards + rest;
}

function standings() {
  const one = state.step === "1";
  const headers = [
    header("策略与时槽", "title"),
    header("当日信号", "today"),
    header("今日到期", "recent"),
    header("天数 / 人次", "days"),
    header("胜率", "rate"),
    header("日均", "mean_daily"),
    header("个股均值", "mean"),
    header("日均超额", "excess"),
  ];
  if (one)
    headers.push(
      header("最大回撤", "drawdown"),
      header("连负 / 最长", "loss_run"),
      "近 5 / 10 / 20 日均",
      "复利走势",
    );
  else headers.push("整日剔除", "待到期");
  const rows = all.filter(shown);
  const filtered = sorted(rows.filter((r) => state.empty || summary(r).n));
  const cells = filtered.map((r) => {
    const s = summary(r),
      fields = [
        titlebtn(r) +
          `<small>${dataBadge(r)} · ${s.partial_days ? `含 ${s.partial_days} 个部分日` : s.days ? "完整日" : "无到期样本"}</small>`,
        today(r.daily.at(-1)),
        recent(r),
        `${s.days} / ${size(s.n)}`,
        rate(s.rate),
        paint(s.mean_daily),
        paint(s.mean),
        paint(s.excess) + `<small>${s.index_days} 日配对</small>`,
      ];
    if (one)
      fields.push(
        paint(s.drawdown),
        `${s.loss_run ?? "—"} / ${s.max_loss_run ?? "—"}`,
        [5, 10, 20]
          .map((w) => paint(scope(r).windows[w].mean_daily))
          .join(" / "),
        linechart(dailyValues(r)),
      );
    else fields.push(size(s.excluded_n), size(s.pending_n));
    return tr(fields);
  });
  $("score-tip").textContent =
    `${days.at(-1 - Number(state.step)) ? `今日到期对应 ${datestr(days.at(-1 - Number(state.step)))} 的信号。` : "窗口内尚未到期。"}选策略看逐日成绩与个股。${one ? "连负按日均小于零计算，虚线为初始净值。" : "持有窗口重叠，仅比较各期涨跌。"}`;
  $("standings").innerHTML = cells.length
    ? table(headers, cells)
    : empty("这个范围内还没有可计分的信号。可查看下方名单或调整筛选。");
  $("rows-note").textContent =
    `显示 ${filtered.length} / ${rows.length} 行。涨为红，跌为绿。榜单按版本和时槽分列，原榜前三与全候选有重叠，不能相加。`;
  const absent = rows.filter((r) => !summary(r).n);
  $("pending").innerHTML = absent.length
    ? `<details open><summary>${absent.length} 行暂无到期成绩 · 点开核对缺口</summary>${absent.map((r) => `<button data-open="${all.indexOf(r)}">${escape(displayTitle(r))} · ${r.daily.at(-1).state === "partial" && !r.daily.at(-1).n ? "部分未见" : labels[r.daily.at(-1).state]}</button>`).join("")}</details>`
    : "";
}

function matrix() {
  const a = state.axis;
  const groups = [...axisLabels[a], null];
  const rlist = all
    .filter((r) => shown(r) && stat(r).n > 0)
    .sort((l, r) => stat(r).days - stat(l).days);
  $("env-tip").textContent =
    `${dim[a]}有 ${doc.visible_days[a]} / ${days.length} 日可确认。` +
    {
      volume: "按前一开放日沪深成交额相对前两日的变化分组。",
      emotion: "按上一开放日的上涨占比和日间变化分组。",
      lead: "跟踪前两日涨停题材榜榜首，观察它在前一日的名次和涨跌。",
    }[a];
  const grid = rlist.map((r) => {
    const cells = scope(r).groups[a].map((x, i) => {
      if (!x.days) return "—";
      const bg = x.mean_daily > 0 ? "189 63 53" : "0 115 88";
      return `<button data-cell="${all.indexOf(r)},${i}" class="heat" style="background:rgb(${bg} / ${Math.min(0.18, 0.028 + Math.abs(x.mean_daily) * 3)})"><span class="${tone(x.mean_daily)}">${pct(x.mean_daily)}${x.enough || !x.bucket ? "" : " †"}</span><small>${x.days} 日 · ${size(x.n)} 次</small></button>`;
    });
    return tr([
      titlebtn(r) + `<small>${dataBadge(r)} · ${stat(r).days} 日</small>`,
      ...cells,
    ]);
  });
  $("comparison").innerHTML = "";
  $("matrix").innerHTML = grid.length
    ? table(["策略与时槽", ...groups.map((g) => g || "环境未知")], grid)
    : empty("暂无可对照的已计分日。");
}
function checkComparison(target, reference, enough) {
  if (!target.length || !reference.length) return "";
  const gains = (rows) => rows.map((d) => d.horizons["1"].avg);
  const mean = (values) =>
    values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
  const month = (d) => d.day.slice(0, 7);
  const periods = [...new Set([...target, ...reference].map(month))].sort();
  const rows = periods.map((p) => {
    const pick = (list) => list.filter((d) => month(d) === p);
    const a = pick(target),
      b = pick(reference);
    const cell = (list) =>
      list.length
        ? paint(mean(gains(list))) +
          "<small>" +
          list.length +
          " 日 · " +
          size(list.reduce((n, d) => n + d.n, 0)) +
          " 次</small>"
        : "—";
    return tr([
      escape(p),
      cell(a),
      cell(b),
      a.length && b.length
        ? pct(mean(gains(a)) - mean(gains(b))).slice(0, -1) +
          '<span class="points"> 个百分点</span>'
        : "—",
    ]);
  });
  const paired = (list) => {
    const active = list
      .map((d) => d.horizons["1"])
      .filter((x) => x.index != null);
    return active.length
      ? active.length + " 日 " + paint(mean(active.map((x) => x.avg - x.index)))
      : "缺指数";
  };
  let sensitivity = "";
  if (enough && target.length > 1 && reference.length > 1) {
    const a = gains(target),
      b = gains(reference);
    // 每次只去掉一个完整的信号日，组内证券数量不改变该日的权重。
    const omit = (values) => {
      const sum = values.reduce((x, y) => x + y, 0);
      return values.map((v) => (sum - v) / (values.length - 1));
    };
    const fullA = mean(a),
      fullB = mean(b);
    const changes = [
      ...omit(a).map((v) => v - fullB),
      ...omit(b).map((v) => fullA - v),
    ];
    const low = Math.min(...changes),
      high = Math.max(...changes);
    sensitivity = `<p>逐次剔除一个信号日，日均差范围为 <b>${pct(low).slice(0, -1)} 至 ${delta(high)}</b>。${low <= 0 && high >= 0 ? "去掉一天，差值就可能归零或变号。" : ""}</p>`;
  }
  return `<div class="checks"><b>分月与单日影响</b>${sensitivity}
    <p>相对同期上证指数的日均超额，本组 ${paired(target)}，其他已知环境 ${paired(reference)}。</p>
    ${table(["信号月", "本组日均", "其他日均", "日均差"], rows, "months")}
    <small>按信号日所在月分组，首尾月份可能不完整。缺一组不算差值。超额仅用指数可配对日。分月与剔除结果用于检查样本影响。</small></div>`;
}
function showComparison(row, index) {
  const r = all[row],
    c = scope(r).groups[state.axis][index];
  const target = r.daily.filter(
    (d) => due(d, "1") && doc.context[d.day][state.axis] === c.bucket,
  );
  const reference =
    c.bucket == null
      ? []
      : r.daily.filter(
          (d) =>
            due(d, "1") &&
            doc.context[d.day][state.axis] != null &&
            doc.context[d.day][state.axis] !== c.bucket,
        );
  const dayButtons = (entries) =>
    `<div class="switch">${entries.map((d) => `<button class="small" data-open="${row}" data-date="${d.day}">${datestr(d.day)} ${paint(d.horizons["1"].avg)}</button>`).join("")}</div>`;
  const range = c.interval
    ? `日期重抽区间为 ${delta(c.interval[0])} 至 ${delta(c.interval[1])}。`
    : "样本不足或环境不明，不计算区间。";
  const compare =
    c.delta == null
      ? "无有效对照。"
      : `其他已知环境 ${c.other_days} 日、${c.other_n} 人次，日均 ${paint(c.other_mean)}，差 ${delta(c.delta)}。`;
  $("comparison").innerHTML =
    `<b>${escape(displayTitle(r))}　·　${c.bucket || "环境未知"}</b>
      <p>共 ${c.days} 日、${size(c.n)} 人次，其中 ${c.partial_days} 日部分覆盖。胜率 ${rate(c.rate)}，日均 ${paint(c.mean_daily)}，最弱日 ${paint(c.worst_day)}。</p><p>${compare}${range}</p>
      ${checkComparison(target, reference, c.enough)}
      ${dayButtons(target)}
      ${reference.length ? `<details><summary>其他已知环境的日期 · ${reference.length} 日</summary>${dayButtons(reference)}</details>` : ""}`;
  $("comparison").scrollIntoView({ block: "nearest" });
}
function facts() {
  const calendar = days.toReversed().map((date) => {
    const r = doc.context[date],
      t = r.theme;
    const n = primary
      .filter(shown)
      .map((s) => s.daily.find((d) => d.day === date))
      .filter((d) => allowed(d));
    return tr([
      `${date}<small>基于 ${datestr(r.previous)}</small>`,
      n.length
        ? `${size(n.reduce((a, d) => a + d.n, 0))} 次<small>${n.length} 份名单</small>`
        : "—",
      `${escape(r.volume)} ${paint(r.change)}<small>${r.amount_yi ? size(r.amount_yi) + " 亿" : "—"}</small>`,
      `${escape(r.emotion)}<small>上涨 ${rate(r.advance_share)}</small>`,
      escape(r.lead),
      t
        ? `${escape(t.name)} · ${t.rank ? "第 " + t.rank : "跌出前 20"}<small>涨停 ${t.before} → ${t.limit_ups ?? "未知"}　${t.pct == null ? "—" : pct(t.pct / 100)}</small>`
        : "—",
      `<small>${escape(r.gaps.join("、") || "已核三项")}</small>`,
    ]);
  });
  $("calendar").innerHTML = table(
    [
      "信号日",
      "已核信号",
      "成交额变化",
      "情绪",
      "主线",
      "固定前两日题材",
      "证据",
    ],
    calendar,
  );
  const rows = primary.filter(shown).map((r) => {
    const count = (k) => r.states[k] || 0;
    const t1 = stat(r);
    return tr([
      titlebtn(r),
      count("complete"),
      count("partial"),
      count("unarchived"),
      count("unverified") + count("ambiguous") + count("source_failed") + count("missing_data"),
      count("skipped") + count("other_version"),
      t1.pending_n,
      t1.excluded_n,
      t1.missing_n,
    ]);
  });
  $("coverage").innerHTML = table(
    [
      "策略与时槽",
      "完整日",
      "部分日",
      "无档日",
      "失败或待核日",
      "跳过或其他版本",
      "待到期人次",
      "整日剔除人次",
      "其中缺行情",
    ],
    rows,
  );
  $("outside").innerHTML = doc.outside.length
    ? `<details><summary>不在原交易时段的 ${doc.outside.length} 份记录</summary>${doc.outside.map((x) => `<p>${x.day} · ${escape(x.strategy)} · ${escape(x.reason)}</p>`).join("")}</details>`
    : "";
}
const aggregatePanel = (key, v) =>
  `<div><small>${key}</small><b>${v}</b></div>`;
let onRow, onStep;
function detail(index, start, step) {
  const r = all[index];
  onRow = r;
  onStep = step;
  const s = stat(r, step);
  const dialog = $("detail");
  $("detail-title").textContent = displayTitle(r);
  const newest =
    r.daily.findLast((d) => due(d, step)) ||
    r.daily.findLast((d) => d.n > 0 && allowed(d)) ||
    r.daily.at(-1);
  $("detail-body").innerHTML =
    `<p>${dataBadge(r)} · ${escape($("scope").selectedOptions[0].textContent)} · T+${step} 已计分 ${s.days} 日，其中部分 ${s.partial_days} 日。未到期 ${s.pending_n} 人次，缺证整日剔除 ${s.excluded_n} 人次，实际缺行情 ${s.missing_n} 人次。</p>
     <div class="statsline">${[
       ["胜率", rate(s.rate)],
       ["日均", paint(s.mean_daily)],
       ...(step === "1"
         ? [
             ["有效日复利", paint(s.compounded)],
             ["最大回撤", paint(s.drawdown)],
             ["当前连负", s.loss_run ?? "—"],
             ["最长连负", s.max_loss_run ?? "—"],
           ]
         : [
             ["人次", size(s.n)],
             ["个股均值", paint(s.mean)],
             ["日均超额", paint(s.excess)],
             ["指数配对日", s.index_days],
           ]),
     ]
       .map((x) => aggregatePanel(...x))
       .join("")}</div>
     ${step === "1" && s.days ? `<div id="chart">${linechart(dailyValues(r), 830, 130)}<div class="line"><small>${days[0]}</small><small>仅有效日期 · 虚线为初始值 1 · 缺口断线</small><small>${days.at(-2) || "—"}</small></div></div>` : ""}
     <h3>逐日核对</h3>
     <div id="daily-logs">${table(
       [
         "信号日",
         "来源",
         "当日人次",
         "T+1 日均",
         "T+3 日均",
         "T+5 日均",
         "量能",
         "情绪",
         "主线",
         "备注",
       ],
       r.daily.toReversed().map((d) => {
         const ctx = doc.context[d.day];
         const values = [1, 3, 5].map((h) =>
           !allowed(d)
             ? "—"
             : due(d, h)
               ? paint(d.horizons[h].avg) + promotion(d.horizons[h])
               : d.n
                 ? feedbackLabels[d.horizons[h].state] + promotion(d.horizons[h])
                 : "—",
         );
         return tr([
           `<button data-ledger="${d.day}">${d.day}</button>`,
           labels[d.state],
           today(d),
           ...values,
           ctx.volume || "—",
           ctx.emotion || "—",
           ctx.lead || "—",
           `<div class="stock-reason">${escape(d.reason || "")}</div>`,
         ]);
       }),
     )}</div>
     <div id="stock-list"></div>
     <details class="foot"><summary>来源规则</summary><p>${escape(r.strategy)} · ${escape(r.stage)} · ${escape(r.rule || "没有可核验的版本")}${r.rank_version ? " · " + escape(r.policy) + " · " + escape(r.rank_version) : ""}</p></details>`;
  ledger(start || newest.day);
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  if (start) $("stock-list").scrollIntoView({ block: "nearest" });
}
function ledger(day) {
  const r = onRow,
    d = r.daily.find((x) => x.day === day);
  document
    .querySelectorAll("[data-ledger]")
    .forEach((el) =>
      el.closest("tr").classList.toggle("selected", el.dataset.ledger === day),
    );
  let entries = (stocks[r.sample_key]?.[day] || []).filter(
    (s) => r.cohort !== "pk3" || (s[2] != null && s[2] <= 3),
  );
  if (!allowed(d) || d.n == null) entries = [];
  const when = (s) => (s ? s.slice(11, 19) : "—");
  const insight = `<div class="line"><h3>${day} · ${labels[d.state]} · 个股证据</h3><label>信号日 <select id="pick-date">${r.daily
    .toReversed()
    .map((x) => `<option ${x.day === day ? "selected" : ""}>${x.day}</option>`)
    .join("")}</select></label></div>`;
  const reason =
    !allowed(d) && d.n != null
      ? "当前批次筛选已排除该日。"
      : d.reason ||
        (d.state === "complete" && d.n === 0
          ? "当日确认无命中。"
          : "当日没有可核对的明细。");
  const info = `<p>原始时点 ${when(d.source_at)}　可用 ${when(d.available_at)}　${d.evaluated == null ? "" : "评估 " + size(d.evaluated) + (d.universe ? " / " + size(d.universe) : "") + " 只"}　${escape(d.reason || "")}</p>`;
  const missing = entries.filter(
    (s) => s[6] && s[5][onStep] == null && d.horizons[onStep].end,
  );
  const notice = missing.length
    ? `<p class="tag-alt">T+${onStep} 整日不计分，${size(entries.length)} 人次中缺 ${missing.length} 次。${missing
        .slice(0, 6)
        .map((s) => escape(s[1] || s[0]) + " · " + escape(s[7]))
        .join("，")}${missing.length > 6 ? "等" : ""}。</p>`
    : "";
  const vals = entries.map(
    ([code, name, rank, note, base, ret, gap, gapReason]) =>
      tr([
        `<b>${escape(name)}</b><small>${escape(code)}</small>`,
        rank ?? "—",
        base ? base[0].toFixed(2) : "—",
        ...[1, 3, 5].map((h) =>
          ret[h] == null
            ? d.horizons[h].end
              ? "缺证"
              : "待到期"
            : paint(ret[h]),
        ),
        `<div class="stock-reason">${escape(note)}${gap ? ` · ${gap} ${escape(gapReason)}` : ""}</div>`,
      ]),
  );
  const below = entries.length
    ? info +
      notice +
      table(["证券", "原排名", "收盘", "T+1", "T+3", "T+5", "依据"], vals)
    : empty(escape(reason));
  $("stock-list").innerHTML = insight + below;
  $("pick-date").onchange = (e) => ledger(e.target.value);
}

function update() {
  for (const name of ["scores", "trends", "fit", "facts"])
    $(name).hidden = name !== state.tab;
  buttons("tab", state.tab);
  buttons("step", state.step);
  buttons("axis", state.axis);
  cards();
  ({ scores: standings, trends: showTrends, fit: matrix, facts })[state.tab]();
}
document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const d = button.dataset;
  if (d.open != null)
    return detail(
      Number(d.open),
      d.date,
      button.closest("#scores") ? state.step : "1",
    );
  if (d.cell) return showComparison(...d.cell.split(",").map(Number));
  if (d.ledger) {
    ledger(d.ledger);
    $("stock-list").scrollIntoView({ block: "nearest" });
    return;
  }
  if (d.period) {
    state.period = d.period;
    $("trend-filter").value = "全部";
    return showTrends();
  }
  if (d.source) {
    state.source = d.source;
    $("trend-filter").value = "全部";
    return update();
  }
  if (d.tab) state.tab = d.tab;
  if (d.step) {
    state.step = d.step;
    state.order = "days";
    state.direction = -1;
  }
  if (d.axis) state.axis = d.axis;
  if (d.order) {
    state.direction =
      state.order === d.order ? -state.direction : d.order === "title" ? 1 : -1;
    state.order = d.order;
  }
  if (d.tab || d.step || d.axis || d.order) update();
});
$("close").onclick = () => $("detail").close();
$("trend-filter").onchange = showTrends;
$("scope").onchange = (e) => {
  state.scope = e.target.value;
  update();
};
$("search").oninput = (e) => {
  state.query = normalize(e.target.value);
  update();
};
$("showEmpty").onchange = (e) => {
  state.empty = e.target.checked;
  update();
};
update();
