"""固定展示单位与安全输出。"""

from __future__ import annotations

from html import escape

DASH = "—"
STATUS = {
    "complete": "已核验",
    "partial": "部分覆盖",
    "skipped": "已跳过",
    "invalid": "估值中断",
    "missing_data": "缺数据",
    "source_failed": "来源失败",
    "empty": "入选为空",
    "unarchived": "无归档",
    "unverified": "未核实",
    "ambiguous": "同槽冲突",
    "filled": "成交",
    "rejected": "未成交",
    "pending": "待处理",
    "signal_gap": "信号批次缺口",
    "window_too_short": "窗口过短",
    "no_signal": "无入选",
    "no_fill": "无成交",
    "open_position": "未平仓",
    "evidence_gap": "缺口",
    "invalid_nav": "估值异常",
}
SLOT = {
    "close": "盘后",
    "ladder": "梯量缩量观察",
    "wave": "二波",
    "weekly": "周线双突破",
    "monthly": "完成月再启动",
    "earnings": "低位业绩拐点",
    "prepared": "事前观察名单",
    "2015": "20:15 初筛",
    "macd-cyq-2015": "课程一 · MACD 与筹码涨停 20:15",
    "macd-next-0935": "课程一 · 次日状态 09:35",
    "macd-next-1400": "课程一 · 次日状态 14:00",
    "amp-20cm-1450": "课程二 · 20cm 高振幅 14:50",
    "yin-break-2015": "涨停次日放量大阴线突破 · 收盘首次突破最高价",
    "yin-live-0935": "涨停次日放量大阴线突破 · 盘中突破最高价 09:35",
    "yin-live-1400": "涨停次日放量大阴线突破 · 盘中突破最高价 14:00",
    "yin-variant-0935": "涨停次日放量大阴线突破 · 次日反包 09:35",
    "yin-variant-1400": "涨停次日放量大阴线突破 · 次日反包 14:00",
    "yin-variant-2015": "涨停次日放量大阴线突破 · 次日反包收盘",
    "yin-doji-2015": "涨停次日放量大阴线突破 · 突破后缩量十字星",
    "weekly-closed": "周线回撤 · 金叉周已收",
    "weekly-forming": "周线回撤 · 金叉周未收",
    "course-amp-close": "课程二 · 20cm 收盘复算",
    "yin-pool": "涨停次日放量大阴线突破 · 当日新增待突破名单复算",
    "yin-first": "涨停次日放量大阴线突破 · 收盘首次突破最高价复算",
    "yin-variant": "涨停次日放量大阴线突破 · 次日反包复算",
    "yin-doji": "涨停次日放量大阴线突破 · 缩量十字星复算",
    "record-volume": "历史天量 · 成交量",
    "record-amount": "历史天量 · 成交额",
    "monthly-focus": "月线模式 · 专池重点层",
    "volume-buildup": "持续堆量 · 最终 A",
    "limit-contraction": "板后高量再缩量 · 最终 C",
    "limit-contraction-close": "板后高量再缩量 · C 复算",
    "limit-shrink": "涨停后缩量 · 最终 B",
    "tgb-wide-range": "宽幅震荡 · MA30",
    "ma-breakout": "均线突破 · 历史龙头",
    "string-yang": "串阳首阴",
    "pattern-scan": "形态篇四条件共振",
    "julei-fractal-first": "低位分型 · 首阴",
    "julei-fractal-second": "低位分型 · 二阴",
    "tail-scan": "尾盘强势股",
    "no-new-low": "七天横盘 · 全候选",
    "opening-large-bearish": "开盘过大阴",
    "tail": "14:50",
    "open-review-5m": "09:35",
    "open-review": "09:40",
    "post-leaders": "盘后候选稿",
    "post-launch": "启动观察",
    "post-emotion": "新增二板",
}
AXES = {
    "hold": "持有日",
    "top_k": "前 K 名",
    "stop_loss": "止损",
    "max_exposure": "预算上限",
    "weight": "固定比例",
    "allocation": "分配",
    "min_amount_yi": "最低总额（亿）",
    "index_ma": "上证均线",
    "min_sector_pct": "板块涨幅下限（%）",
    "slippage_bps": "滑点（基点）",
    "commission_bps": "佣金（基点）",
    "participation": "参与率",
}
COHORT = {
    "pk": "原榜 Top",
    "mechanical": "纯量价 Top",
    "all": "全部候选",
    "ranked": "同榜全体",
    "observed": "正式观察",
    "not-observed": "名单外",
    "rejected": "明确不纳入",
}


def e(value):
    return escape(DASH if value is None else str(value), quote=True)


def pct(x, digits=2):
    return DASH if x is None else f"{x:.{digits}%}"


def num(value):
    if value is None:
        return DASH
    if type(value) is int:
        return f"{value:,}"
    if isinstance(value, (float, int)):
        return f"{value:,.2f}"
    return str(value)


def signed(x):
    return "" if not x else "up" if x > 0 else "down"


def level(key, value):
    if value is None:
        return "关闭"
    if key in ("weight", "max_exposure", "stop_loss", "participation"):
        return pct(value, 1)
    return {"equal": "等权", "fixed": "固定"}.get(value, str(value))


def cohort(p):
    return COHORT[p["cohort"]] + (
        str(p["top_k"]) if p["cohort"] in ("pk", "mechanical") else ""
    )


def interval(record, formatter=pct):
    return " 至 ".join(formatter(v) for v in record["ci"]) if record["ci"] else DASH


def cell(x, *, kind="", title=""):
    return f'<td class="{e(kind)}" title="{e(title)}">{e(x)}</td>'


def ret(x):
    return cell(pct(x), kind=signed(x))


def table(headers, rows, caption="", cls=""):
    cols = "".join(f'<th scope="col">{e(h)}</th>' for h in headers)
    caption = f"<caption>{e(caption)}</caption>" if caption else ""
    body = "".join("<tr>" + "".join(r) + "</tr>" for r in rows)
    if not body:
        return '<p class="note">没有符合本项口径的记录。</p>'
    return f'<div class="scroll {cls}" tabindex="0"><table>{caption}<thead><tr>{cols}</tr></thead><tbody>{body}</tbody></table></div>'


def details(title, html):
    return f"<details><summary>{e(title)}</summary>{html}</details>"


def notes(items):
    return '<ul class="notes">' + "".join(f"<li>{e(x)}</li>" for x in items) + "</ul>"


def card(title, value, note="", color=""):
    return f'<div class="card"><small>{e(title)}</small><strong class="{color}">{e(value)}</strong><span>{e(note)}</span></div>'


def heat(value, label=None, help_text=""):
    text = pct(value) if label is None else label
    alpha = 0 if value is None else min(0.27, 0.04 + abs(value) * 3)
    color = "186,59,38" if value is not None and value > 0 else "0,128,100"
    return f'<td class="heat {signed(value)}" title="{e(help_text)}" style="background:rgba({color},{alpha:.3f})">{e(text)}</td>'


def region(code, title, subtitle, html):
    return f'<section id="{e(code)}"><h2>{e(title)}</h2><p class="lead">{e(subtitle)}</p>{html}</section>'
