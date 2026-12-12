"""本地阅读页。高密度、去废话，重点直接展示，全量与口径按需展开。"""

import re
from collections import Counter
from html import escape
from statistics import median

from .reading import ROLES, move, performance, summary

GROUPS = [
    ("开盘与收盘", ("竞价与全天反馈", "竞价相对历史基准", "此前同类竞价之后的表现")),
    (
        "题材与领涨股",
        (
            "题材阶段",
            "首封先后关系",
            "题材日内变化",
            "跨日持续性",
            "题材内前排变化",
            "首封前后，其他成员有没有跟上",
        ),
    ),
    ("盘中量价与人气", ("五分钟量价形态", "人气变化", "人气和价格", "分歧与回封")),
    (
        "筹码与机构",
        (
            "堆量样本近三日筹码对照",
            "机构调研",
            "堆量与筹码估算",
            "调研与研报、业绩、资金",
        ),
    ),
    (
        "指数与期权",
        (
            "跨市场背离",
            "指数涨跌与市场广度分位",
            "期现对照",
            "期权风险定价",
            "期权波动率分位",
        ),
    ),
    ("历史表现", ("历史回看", "按当日市场环境拆分")),
]

# 简短直白的卡片标题（不再使用冗余问句）
TITLES = {
    "竞价与全天反馈": "核心股开盘 → 收盘",
    "竞价相对历史基准": "竞价偏离历史基准",
    "此前同类竞价之后的表现": "同类竞价历史延续率",
    "题材阶段": "热门概念阶段",
    "题材内前排变化": "题材前排更替",
    "题材日内变化": "题材日内扩散/收缩",
    "跨日持续性": "跨日持续性对照",
    "首封先后关系": "首封带动性判断",
    "首封前后，其他成员有没有跟上": "首封前后板块跟随明细",
    "五分钟量价形态": "5分钟承接 / 滞涨 / 回踩",
    "分歧与回封": "分笔开板与尾盘占比",
    "人气变化": "同花顺热榜变化",
    "人气和价格": "人气与股价背离",
    "堆量样本近三日筹码对照": "堆量股近3日筹码变化",
    "堆量与筹码估算": "堆量股筹码分布",
    "机构调研": "机构调研行业升温",
    "调研与研报、业绩、资金": "调研前10多维交叉",
    "跨市场背离": "跨市场强弱对照",
    "指数涨跌与市场广度分位": "指数与广度近月分位",
    "期现对照": "股指期货基差",
    "期权风险定价": "ETF期权隐含波动率与PCR",
    "期权波动率分位": "ETF期权波动率历史分位",
    "历史回看": "近月模式历史回看",
    "按当日市场环境拆分": "按市场环境拆分回看",
    "持仓理由与变化": "持仓逻辑核对",
    "持仓与前夜题材": "持仓与前夜题材对应",
    "交易模式回看": "近20日已结束交易",
    "交易模式、入场环境和位置": "环境与位置归因",
    "卖出后回看": "卖出后 1/3/5 日回看",
}

# 适合桌面双栏并排的窄表模块
COMPACT_PAIR = {
    "跨市场背离",
    "指数涨跌与市场广度分位",
    "堆量样本近三日筹码对照",
    "机构调研",
    "题材日内变化",
    "跨日持续性",
}

# 行数较少、直接平铺展示表格的模块（无需多点一次展开）
INLINE_TABLES = {
    "竞价与全天反馈",
    "题材阶段",
    "题材日内变化",
    "跨日持续性",
    "堆量样本近三日筹码对照",
    "堆量与筹码估算",
    "机构调研",
    "调研与研报、业绩、资金",
    "跨市场背离",
    "指数涨跌与市场广度分位",
    "期现对照",
    "期权风险定价",
    "持仓理由与变化",
    "持仓与前夜题材",
    "交易模式回看",
}

STATUS = {
    "partial": "部分数据缺失",
    "complete": "数据完整",
    "source_failed": "取数或校验失败",
    "unavailable": "暂无数据",
    "ok": "已核验",
    "pending": "待核验",
    "missing-data": "数据缺失",
}
SOURCES = {
    "course-opening-auction": "集合竞价",
    "course-core-minutes": "核心股分钟行情",
    "course-board-events": "封板与开板记录",
    "theme-intraday-breadth": "题材盘中行情",
}
TERMS = {
    "相对样本 pp": "相对均值(点)",
    "之前 Δ家": "封前Δ",
    "之后 Δ家": "封后Δ",
    "半小时 Δ家": "30分Δ",
    "对照数": "对照",
    "判断": "判定",
    "[判断]": "判定",
    "偏差 pp": "偏离(点)",
    "[判断]项": "判定",
    "分位 %": "历史分位",
    "只次": "次数",
    "有效/名单": "样本",
    "事实日": "日期",
    "闭合数": "笔数",
    "行业中位 %": "行业中位",
    "相对行业 pp": "相对行业",
    "上日": "上日",
    "只数": "只数",
    "升温榜": "升温",
    "均价": "均价",
    "筹码峰": "筹码峰",
    "收益率中位数%": "收益中位",
    "近月IV %": "近月IV",
    "次月IV %": "次月IV",
    "近减次 pp": "近-次",
    "25D偏度 pp": "25D偏度",
    "同月日差 pp": "日差",
    "本期机构家次": "家次",
    "环比增减": "环比",
    "尾盘额占比 %": "尾盘占比",
    "相对封板最低 %": "封后最低",
    "上日70%集中度": "上日集中度",
    "当日70%集中度": "当日集中度",
    "70%集中度 %": "70%集中度",
    "亏损额占全部亏损 %": "占总亏损",
    "盈利占比 %": "胜率",
    "收益中位 %": "收益中位",
    "当日判断": "当日",
    "上日判断": "上日",
    "容量可判定/成分（昨→今）": "容量覆盖",
    "时点、上涨家数及中位涨幅": "分时节点",
    "成交额日差 亿": "额变(亿)",
    "融资净买入 日期及万元": "融资净买(万)",
    "最近机构榜 日期及净额 万": "龙虎机构(万)",
    "归母同比 %": "归母同比",
    "昨日高度→当日": "前排变化",
}
MODES = {
    "sentiment_relay": "情绪接力",
    "swing": "波段趋势",
    "dip": "低吸承接",
    "break": "突破加速",
    "breakout": "突破加速",
    "relay": "接力",
    "other": "其他",
}

SIGNED_PCT_COLS = {
    "竞价 %",
    "09:35",
    "09:45",
    "10:00",
    "收盘",
    "10点 %",
    "收盘 %",
    "前两日 %",
    "上日 %",
    "当日 %",
    "窗内涨跌 %",
    "当日涨跌 %",
    "现货 %",
    "归母同比 %",
    "涨跌 %",
    "行业中位 %",
    "收益率中位数%",
    "收益中位 %",
    "后1日 %",
    "后3日 %",
    "后5日 %",
    "中位 %",
    "相对封板最低 %",
}
NEUTRAL_SIGNED_PCT_COLS = {"基准 %"}
SIGNED_PP_COLS = {
    "相对样本 pp",
    "偏差 pp",
    "相对行业 pp",
    "近减次 pp",
    "25D偏度 pp",
    "同月日差 pp",
}
NEUTRAL_PP_COLS = {"近减次 pp", "25D偏度 pp", "同月日差 pp"}
SIGNED_FLOAT_COLS = {"净额 亿", "成交额日差 亿", "基差（点）"}
SIGNED_INT_COLS = {"环比增减", "上升名次", "之前 Δ家", "之后 Δ家", "半小时 Δ家"}
PLAIN_PCT_2_COLS = {
    "尾盘额占比 %",
    "近月IV %",
    "次月IV %",
    "上日70%集中度",
    "当日70%集中度",
    "获利 %",
}
PLAIN_PCT_1_COLS = {
    "10点走高 %",
    "收盘走高 %",
    "盈利占比 %",
    "亏损额占全部亏损 %",
    "分位 %",
}
PLAIN_FLOAT_2_COLS = {"均价", "筹码峰", "卖出均价", "成交PCR", "持仓PCR", "区间万元"}
TAG_COLS = {
    "身份",
    "判断",
    "[判断]",
    "上日判断",
    "当日判断",
    "分笔",
    "监管来源",
    "行业变化",
    "提示",
    "模式",
}
WIDE_TEXT_COLS = {"原始理由", "失效条件", "时点、上涨家数及中位涨幅", "依据"}
NOWRAP_COLS = {
    "入场日",
    "卖出日",
    "堆量起日",
    "报告期",
    "公告日",
    "事实日",
    "起点",
    "首封",
    "首次封板",
    "首次开板",
    "下一次回封",
}
NUMERIC_ALIGN_COLS = (
    SIGNED_PCT_COLS
    | NEUTRAL_SIGNED_PCT_COLS
    | SIGNED_PP_COLS
    | SIGNED_FLOAT_COLS
    | SIGNED_INT_COLS
    | PLAIN_PCT_2_COLS
    | PLAIN_PCT_1_COLS
    | PLAIN_FLOAT_2_COLS
    | {
        "对照数",
        "共同样本",
        "上日",
        "当日",
        "本期机构家次",
        "只次",
        "分钟齐全",
        "有效天数",
        "连续样本",
        "家次",
        "前5日券商",
        "近5日券商",
        "历史天数",
        "总只次",
        "近期人气",
        "近三日公告",
        "闭合数",
        "盈利数",
        "笔数",
        "盈利笔数",
    }
)
STOCK_RE = re.compile(r"^(.+?)\s+(\d{6}\.(?:SH|SZ|BJ|TI|CFX))$")
PCT_STR_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)%$")


def explain_gap(text):
    for key, label in (SOURCES | STATUS).items():
        text = text.replace(key, label)
    return (
        text.replace("槽位", "采样时点")
        .replace("可读档", "可用记录")
        .replace("可判定", "可判")
        .replace("交集", "均完整")
    )


def translate_mode(text):
    if not isinstance(text, str):
        return text
    if text in MODES:
        return MODES[text]
    if " · " in text:
        left, right = text.split(" · ", 1)
        if left in MODES:
            return MODES[left] + " · " + right
    return text


def short_name(text):
    """去掉尾部代码用于紧凑摘要芯片。"""
    m = STOCK_RE.match(str(text))
    return m.group(1) if m else str(text)


def gaps(items):
    if not items:
        return ""
    return (
        f'<details id="gaps" class="gaps-card"><summary><span class="sum-label">数据缺口说明</span>'
        f'<span class="sum-count">{len(items)} 项</span></summary>'
        + '<ul class="gap-list">'
        + "".join("<li>" + escape(explain_gap(v)) + "</li>" for v in items)
        + "</ul></details>"
    )


def heading(title, column):
    if title in ("竞价与全天反馈", "竞价相对历史基准") and column in (
        "09:35",
        "09:45",
        "10:00",
        "收盘",
        "10点 %",
        "收盘 %",
    ):
        return column.removesuffix(" %") + "比竞价"
    if column == "竞价 %":
        return "竞价比昨收"
    return TERMS.get(column, column).replace(" pp", "")


def _fmt_signed(v, decimals=2, suffix=""):
    if v == 0:
        return f"{0:.{decimals}f}{suffix}" if decimals else f"0{suffix}"
    return f"{v:+.{decimals}f}{suffix}" if decimals else f"{int(v):+d}{suffix}"


def _tone(v):
    if v > 0:
        return "pos"
    if v < 0:
        return "neg"
    return "flat"


def _tag_tone(text):
    if any(
        k in text
        for k in (
            "高于预期",
            "扩散",
            "启动",
            "加速",
            "修复",
            "主动带动",
            "急跌后承接",
            "核心",
            "升温",
            "峰上移",
            "研报扩围、盈利增长、放量",
        )
    ):
        return "tag-up"
    if any(
        k in text
        for k in (
            "低于预期",
            "收缩",
            "退潮",
            "被动跟随",
            "放量滞涨",
            "人气升、价格跌",
            "连续发散",
        )
    ):
        return "tag-down"
    if any(
        k in text
        for k in (
            "需复核",
            "分歧",
            "换手不足",
            "背离",
            "取数或校验失败",
            "缺失",
        )
    ):
        return "tag-warn"
    if any(k in text for k in ("数据完整", "已核验", "人气降、价格涨", "延续")):
        return "tag-ok"
    return "tag-neutral"


def _parse_history_compact(raw):
    """把 '132/141 · 22日 · 中位 -0.30% · 上涨 48%' 转为极简双行结构。"""
    if not isinstance(raw, str) or " · " not in raw:
        return "muted", escape(str(raw))
    counts, days, *parts = raw.split(" · ")
    if "/" not in counts:
        return "", escape(raw)
    valid, due = counts.split("/", 1)
    if due == "0":
        return "muted", "未到期"
    if valid == "0":
        return "muted", f"缺行情 ({due})"
    joined = " · ".join(parts)
    if "未计算" in joined:
        return "muted", f"样本不足 ({counts})"
    mid_m = re.search(r"中位\s*([+-]?\d+(?:\.\d+)?)%", joined)
    up_m = re.search(r"上涨\s*(\d+(?:\.\d+)?)%", joined)
    if mid_m and up_m:
        mv = float(mid_m.group(1))
        return (
            "hist",
            f'<b class="hist-main"><span class="{_tone(mv)}">{mv:+.2f}%</span>'
            f'<span class="hist-win">胜 {escape(up_m.group(1))}%</span></b>'
            f'<em class="hist-meta">{escape(counts)} · {escape(days)}</em>',
        )
    return "hist", escape(joined)


def display(title, column, v):
    if v is None:
        return "未计算"
    if isinstance(v, (list, tuple)):
        return f"{v[0][:5]} · {v[1]}涨 · {v[2]:+.2f}%"
    if title == "持仓与前夜题材" and column in ("监管来源", "分笔"):
        return STATUS.get(v, v)
    if title == "题材内前排变化" and column == "口径":
        return ROLES.get(v, v)
    if title == "跨市场背离" and column == "[判断]":
        return v.replace(" pp", "点")
    if title == "五分钟量价形态" and column == "依据":
        return (
            str(v)
            .replace("下一窗回升 ", "后5分 ")
            .replace("下一窗", "后5分")
            .replace("前窗", "前5分")
            .replace("前三窗中位", "前3窗中位")
        )
    if title == "持仓理由与变化":
        if v == "无已核验前排对照":
            return "—"
        if v == "原始条件待人工核对":
            return "待核对"
    if column in ("模式", "类别"):
        return translate_mode(v)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if column in SIGNED_PCT_COLS or column in NEUTRAL_SIGNED_PCT_COLS:
            return _fmt_signed(v, 2, "%")
        if column in SIGNED_PP_COLS:
            return _fmt_signed(v, 2)
        if column in SIGNED_FLOAT_COLS:
            return _fmt_signed(v, 2)
        if column in SIGNED_INT_COLS:
            return _fmt_signed(v, 0)
        if column in PLAIN_PCT_2_COLS:
            return f"{v:.2f}%"
        if column in PLAIN_PCT_1_COLS:
            return f"{v:.1f}%"
        if column in PLAIN_FLOAT_2_COLS:
            return f"{v:.2f}"
        if column.endswith("%"):
            return f"{v:.2f}%"
    return str(v)


def _cell_html(title, column, v, is_first=False, row_head=None):
    if title in ("历史回看", "按当日市场环境拆分") and column.startswith("后"):
        return _parse_history_compact(v)

    if title == "指数涨跌与市场广度分位" and row_head == "上涨占比" and column == "当日 %":
        return ("num", f"{v:.2f}%") if isinstance(v, (int, float)) else ("num muted", "未计算")

    text = display(title, column, v)
    num_prefix = "num " if column in NUMERIC_ALIGN_COLS else ""
    if v is None or text in ("未计算", "未到期", "暂无数据", "—", "未匹配", "未记录"):
        return f"{num_prefix}muted", escape(text)

    if isinstance(v, (list, tuple)) and len(v) >= 3:
        t = escape(str(v[0])[:5])
        up = escape(str(v[1]))
        mid = float(v[2])
        return (
            "snapshot",
            f'<b class="snap-top">{up}涨 <span class="{_tone(mid)}">{mid:+.2f}%</span></b>'
            f'<em class="snap-time">{t}</em>',
        )

    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if (
            column in SIGNED_PCT_COLS
            or column in SIGNED_FLOAT_COLS
            or column in SIGNED_INT_COLS
        ):
            return f"num {_tone(v)}", escape(text)
        if column in SIGNED_PP_COLS:
            cls = "num" if column in NEUTRAL_PP_COLS else f"num {_tone(v)}"
            return cls, escape(text)
        if column in NUMERIC_ALIGN_COLS:
            return "num", escape(text)

    if isinstance(v, str):
        if title == "跨市场背离" and column in ("指数或IF", "对照"):
            m_pct = PCT_STR_RE.match(v.strip())
            if m_pct:
                return f"num {_tone(float(m_pct.group(1)))}", escape(text)
        if is_first or column in ("标的", "首封股", "持仓", "同花顺热榜", "ETF", "概念"):
            m = STOCK_RE.match(text)
            if m:
                return (
                    "stk",
                    f'<b class="stk-name">{escape(m.group(1))}</b>'
                    f'<code class="stk-code">{escape(m.group(2))}</code>',
                )
        if column in TAG_COLS:
            return "tag-cell", f'<i class="tag {_tag_tone(text)}">{escape(text)}</i>'

    if column in WIDE_TEXT_COLS:
        return "wide", escape(text)
    if column in NOWRAP_COLS:
        return "nowrap", escape(text)
    return "", escape(text)


def _is_empty_section(sec):
    """判断是否全部未计算（样本积累中，放到页面底部收拢区，不占主阅读区）。"""
    title, rows = sec["title"], sec["rows"]
    if not rows:
        return True
    if title == "此前同类竞价之后的表现":
        return not any(r[6] is not None for r in rows)
    if title == "期权波动率分位":
        return not any(r[5] is not None for r in rows)
    if title == "按当日市场环境拆分":
        return not any(any("中位" in str(x) for x in r[3:]) for r in rows)
    return False


def _render_table_html(title, cols, rows):
    if not rows:
        return '<p class="empty">未计算</p>'
    labels = [escape(heading(title, col)) for col in cols]
    head = "".join(
        f"<th scope='col'{(' class=\"num\"' if col in NUMERIC_ALIGN_COLS else '')}>{s}</th>"
        for col, s in zip(cols, labels, strict=True)
    )
    body = []
    for row in rows:
        fields = []
        for i, v in enumerate(row):
            col = cols[i] if i < len(cols) else ""
            label = labels[i] if i < len(labels) else ""
            cls, inner = _cell_html(
                title, col, v, is_first=(i == 0), row_head=(row[0] if row else None)
            )
            td_cls = f' class="{cls}"' if cls else ""
            fields.append(
                f'<td data-field="{label}"{td_cls}><span class="cell">{inner}</span></td>'
            )
        body.append("<tr>" + "".join(fields) + "</tr>")
    return (
        '<div class="scroll" tabindex="0"><table><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


def _quick_digest(title, rows):
    """直接展现在卡片正文里的极简干货，不废话。"""
    if not rows:
        return ""
    if title == "竞价相对历史基准":
        high = sorted(
            [r for r in rows if r[6] == "高于预期" and r[5] is not None],
            key=lambda r: r[5],
            reverse=True,
        )[:6]
        low = sorted(
            [r for r in rows if r[6] == "低于预期" and r[5] is not None],
            key=lambda r: r[5],
        )[:6]
        lines = []
        if high:
            chips = "".join(
                f'<span class="mchip mchip-up"><b>{escape(short_name(r[0]))}</b> '
                f'{r[3]:+.2f}% <em>({r[5]:+.2f})</em>'
                + (
                    f' → 收<span class="{_tone(r[8])}">{r[8]:+.2f}%</span>'
                    if r[8] is not None
                    else ""
                )
                + "</span>"
                for r in high
            )
            lines.append(f'<div class="digest-row"><span class="dlabel up">偏高前排</span><div class="dchips">{chips}</div></div>')
        if low:
            chips = "".join(
                f'<span class="mchip mchip-down"><b>{escape(short_name(r[0]))}</b> '
                f'{r[3]:+.2f}% <em>({r[5]:+.2f})</em>'
                + (
                    f' → 收<span class="{_tone(r[8])}">{r[8]:+.2f}%</span>'
                    if r[8] is not None
                    else ""
                )
                + "</span>"
                for r in low
            )
            lines.append(f'<div class="digest-row"><span class="dlabel down">偏低前排</span><div class="dchips">{chips}</div></div>')
        return '<div class="digest">' + "".join(lines) + "</div>" if lines else ""

    if title == "首封先后关系":
        valid = [r for r in rows if r[-1]]
        if not valid:
            return '<p class="mini-note">暂无同时具备四个可比时点的首封配对。</p>'
        items = []
        for r in valid:
            stock, group, t, _, before, after, later, _, label = r
            b_s = f"{before:+d}" if before else "0"
            a_s = f"{after:+d}" if after else "0"
            l_s = f"{later:+d}" if later else "0"
            items.append(
                f'<li><b class="stk-name">{escape(short_name(stock))}</b>'
                f'<span class="t-time">{escape(str(t)[:5])}</span>'
                f'<i class="tag {_tag_tone(label)}">{escape(label)}</i>'
                f'<span class="t-meta">{escape(group)} · 封前 {b_s} → 封后 {a_s} → 30分 {l_s} 家</span></li>'
            )
        return '<ul class="compact-list">' + "".join(items) + "</ul>"

    if title == "五分钟量价形态":
        valid = [r for r in rows if isinstance(r[3], (float, int))]
        if not valid:
            return '<p class="mini-note">当前样本未检出三类形态。</p>'
        grouped = {}
        for r in valid:
            grouped.setdefault(r[1], []).append(r)
        lines = []
        for kind in ("急跌后承接", "缩量回踩", "放量滞涨"):
            items = grouped.get(kind)
            if not items:
                continue
            chips = "".join(
                f'<span class="mchip"><b>{escape(short_name(r[0]))}</b> '
                f'{escape(str(r[2]))} <span class="{_tone(r[3])}">{r[3]:+.2f}%</span> '
                f'<em>{escape(display(title, "依据", r[4]))}</em></span>'
                for r in items[:6]
            )
            lines.append(
                f'<div class="digest-row"><i class="tag {_tag_tone(kind)}">{escape(kind)}</i>'
                f'<div class="dchips">{chips}</div></div>'
            )
        return '<div class="digest">' + "".join(lines) + "</div>"

    if title == "人气变化":
        entrants = [r for r in rows if r[1] == "榜外"][:8]
        risers = sorted(
            [r for r in rows if isinstance(r[3], (int, float)) and r[3] > 0],
            key=lambda r: r[3],
            reverse=True,
        )[:6]
        lines = []
        if entrants:
            chips = "".join(
                f'<span class="mchip mchip-up"><b>{escape(short_name(r[0]))}</b> <em>#{r[2]}</em></span>'
                for r in entrants
            )
            lines.append(f'<div class="digest-row"><span class="dlabel up">新进热榜</span><div class="dchips">{chips}</div></div>')
        if risers:
            chips = "".join(
                f'<span class="mchip"><b>{escape(short_name(r[0]))}</b> #{r[2]} <em class="pos">+{int(r[3])}</em></span>'
                for r in risers
            )
            lines.append(f'<div class="digest-row"><span class="dlabel">名次跃升</span><div class="dchips">{chips}</div></div>')
        return '<div class="digest">' + "".join(lines) + "</div>" if lines else ""

    if title == "人气和价格":
        up_down = [r for r in rows if r[-1] == "人气升、价格跌"]
        down_up = [r for r in rows if r[-1] == "人气降、价格涨"]
        lines = []
        if up_down:
            chips = "".join(
                f'<span class="mchip mchip-down"><b>{escape(short_name(r[0]))}</b> <span class="neg">{r[2]:+.2f}%</span></span>'
                for r in up_down[:8]
            )
            lines.append(f'<div class="digest-row"><span class="dlabel down">人气升·价跌</span><div class="dchips">{chips}</div></div>')
        if down_up:
            chips = "".join(
                f'<span class="mchip mchip-up"><b>{escape(short_name(r[0]))}</b> <span class="pos">{r[2]:+.2f}%</span></span>'
                for r in down_up[:8]
            )
            lines.append(f'<div class="digest-row"><span class="dlabel up">人气降·价涨</span><div class="dchips">{chips}</div></div>')
        return '<div class="digest">' + "".join(lines) + "</div>" if lines else ""

    if title == "题材内前排变化":
        changed = [r for r in rows if r[-1] in ("全部更替", "部分更替")][:8]
        if not changed:
            return ""
        items = [
            f'<li><b>{escape(r[0])}</b><span class="t-role">{escape(r[1])}</span>'
            f'<span class="t-meta">{escape(short_name(r[2]))} → <b>{escape(short_name(r[3]))}</b></span>'
            f'<i class="tag {_tag_tone(r[-1])}">{escape(r[-1])}</i></li>'
            for r in changed
        ]
        return '<ul class="compact-list">' + "".join(items) + "</ul>"

    if title == "分歧与回封":
        breaks = [r for r in rows if r[2]]
        top_tail = sorted(rows, key=lambda r: r[1] or 0, reverse=True)[:5]
        chips = "".join(
            f'<span class="mchip"><b>{escape(short_name(r[0]))}</b> 尾盘 {r[1]:.1f}%'
            + (f' · 开{r[2][:5]}' if r[2] else "")
            + (f'→封{r[3][:5]}' if r[3] else "")
            + "</span>"
            for r in (breaks[:6] or top_tail)
        )
        label = "开板/回封" if breaks else "尾盘占比前5"
        return f'<div class="digest"><div class="digest-row"><span class="dlabel">{label}</span><div class="dchips">{chips}</div></div></div>'

    if title == "历史回看":
        usable = [r for r in rows if any("中位" in str(x) for x in r[3:])]
        if not usable:
            return ""
        return _render_table_html(
            title,
            ["观察模式", "环境", "总只次", "后1日", "后3日", "后5日"],
            usable[:8],
        )

    if title == "卖出后回看":
        return _render_table_html(
            title,
            ["卖出日", "标的", "卖出均价", "后1日 %", "后3日 %", "后5日 %"],
            rows[:10],
        )

    return ""


def _one_line_stat(title, rows):
    """极短的一行核心数字，无多余废话。"""
    if not rows:
        return "未计算"
    if title == "竞价与全天反馈":
        core = [r for r in rows if r[1] == "核心"]
        if not core:
            return "核心股未计算，仅有对照样本"
        subset = core
        low = min(subset, key=lambda r: r[7])
        return (
            f"收盘比竞价：{performance([r[7] for r in subset])}；"
            f"最弱 {short_name(low[0])}（竞价比昨收{move(low[2])}，收盘比竞价{move(low[7])}）"
        )
    if title == "竞价相对历史基准":
        c = Counter(r[6] for r in rows if r[6])
        return f"可比 {sum(c.values())}/{len(rows)}：偏高 {c['高于预期']} · 偏低 {c['低于预期']} · 预期内 {c['预期内']}"
    if title == "题材阶段":
        c = Counter(r[-1] for r in rows if r[-1])
        dist = " · ".join(f"{k} {v}" for k, v in c.most_common())
        return f"[判断] {len(rows)} 个热门概念：{dist}"
    if title == "首封先后关系":
        valid = [r for r in rows if r[-1]]
        lead = sum(r[-1] == "主动带动候选" for r in valid)
        return f"可判先后 {len(valid)}/{len(rows)} 组 · 主动带动 {lead} 组"
    if title == "首封前后，其他成员有没有跟上":
        valid = [r for r in rows if r[3] is not None and r[6] is not None]
        more = [r for r in valid if r[5][1] > r[4][1] and r[5][2] > r[4][2]]
        held = sum(r[6][1] > r[4][1] and r[6][2] > r[4][2] for r in more)
        return f"可比 {len(valid)}/{len(rows)} 组 · 封后走强 {len(more)} 组 · 半小时维持 {held} 组"
    if title == "题材日内变化":
        c = Counter(r[5] for r in rows if r[5])
        return " · ".join(f"{k} {v}" for k, v in c.most_common())
    if title == "跨日持续性":
        r = rows[0]
        return f"{r[0]}（{r[1]}只共同样本）：上涨 {r[2][1]} → {r[3][1]} 家，中位 {r[2][2]:+.2f}% → {r[3][2]:+.2f}%"
    if title == "题材内前排变化":
        valid = [r for r in rows if r[-1]]
        changed = sum(r[-1] in ("全部更替", "部分更替") for r in valid)
        return f"可比 {len(valid)} 项 · 前排更替 {changed} 项"
    if title == "五分钟量价形态":
        c = Counter(r[1] for r in rows if isinstance(r[3], (float, int)))
        return " · ".join(f"{k} {v} 次" for k, v in c.most_common()) or "未检出形态"
    if title == "分歧与回封":
        breaks = [r for r in rows if r[2]]
        reseal = sum(bool(r[3]) for r in breaks)
        return f"{len(rows)} 只分笔 · 开板 {len(breaks)} · 回封 {reseal}" if breaks else f"{len(rows)} 只分笔无核验开板，按尾盘占比列出"
    if title == "人气变化":
        new_cnt = sum(r[1] == "榜外" for r in rows)
        return f"前 {len(rows)} 名中，新进榜 {new_cnt} 只"
    if title == "人气和价格":
        ud = sum(r[-1] == "人气升、价格跌" for r in rows)
        du = sum(r[-1] == "人气降、价格涨" for r in rows)
        return f"人气升价跌 {ud} 只 · 人气降价涨 {du} 只"
    if title == "堆量样本近三日筹码对照":
        c = Counter(r[-1].split("·")[0] for r in rows if r[-1])
        return " · ".join(f"{k} {v}" for k, v in c.most_common())
    if title == "机构调研":
        r = rows[0]
        delta = f" ({r[2]:+d})" if r[2] is not None else ""
        return f"首位 {r[0]} {r[1]} 家次{delta}"
    if title == "调研与研报、业绩、资金":
        hit = sum(r[-1] == "研报扩围、盈利增长、放量" for r in rows if r[-1])
        return f"三项共振 {hit}/{len(rows)} 家"
    if title == "历史回看":
        usable = sum(any("中位" in str(x) for x in r[3:]) for r in rows)
        return f"{usable}/{len(rows)} 种模式达标（先展示前 8，其余折叠）"
    if title == "按当日市场环境拆分":
        usable = sum(any("中位" in str(x) for x in r[3:]) for r in rows)
        return f"{usable}/{len(rows)} 组达标"
    if title == "跨市场背离":
        flags = [f"{r[0]}：{r[4]}" for r in rows if r[4] and ("背离" in r[4] or r[4] == "分化")]
        return " · ".join(flags) or "未见显著背离"
    if title == "指数涨跌与市场广度分位":
        items = [f"{r[0]} {r[3]:.1f}%" for r in rows if r[0] in ("上证指数", "科创50", "上涨占比") and r[3] is not None]
        return "近月分位：" + " · ".join(items) if items else "暂无可比分位"
    if title == "期现对照":
        near = [f"{r[0].removesuffix('.CFX')} {r[1]:+.2f}" for r in rows if r[1] is not None][:4]
        return "近月基差：" + " · ".join(near) if near else "未计算"
    if title == "期权风险定价":
        ivs = [f"{short_name(r[0])} {r[2]:.2f}%" for r in rows if r[2] is not None]
        return "近月IV：" + " · ".join(ivs) if ivs else "未计算"
    if title == "堆量与筹码估算":
        return f"{len(rows)} 只堆量样本（180日自由流通换手估算）"
    if title == "持仓理由与变化":
        flagged = [r for r in rows if r[-1].startswith("需复核")]
        return (
            " ".join(f"{r[0]}需要核对原判断（{r[-1].removeprefix('需复核 · ')}）" for r in flagged)
            if flagged
            else f"{len(rows)} 只持仓未触发自动提醒，请人工核对入场理由与失效条件"
        )
    if title == "卖出后回看":
        vals = [r[3] for r in rows if isinstance(r[3], (float, int))]
        if not vals:
            return "暂无已到期完整记录"
        return f"次日可回看 {len(vals)} 笔：{sum(v > 0 for v in vals)} 涨 / {sum(v < 0 for v in vals)} 跌 · 中位 {median(vals):+.2f}%"
    if title == "交易模式回看":
        return f"已闭合 {sum(r[1] for r in rows)} 笔 · 盈利 {sum(r[2] for r in rows)} 笔"
    if title == "持仓与前夜题材":
        if any(r[2] == "未计算" for r in rows):
            return f"{len(rows)} 只持仓 · 前夜题材未计算"
        return f"{len(rows)} 只持仓 · {sum(r[2] != '未匹配' for r in rows)} 只命中前夜题材"
    return summary(title, rows)


def _method_fold(note):
    clean = note.replace("pp", "个百分点")
    return (
        '<details class="method-fold"><summary>口径</summary>'
        f'<p class="method">{escape(clean)}</p></details>'
    )


def table(sec, expanded=False):
    title, cols, rows = sec["title"], sec["columns"], sec["rows"]
    display_title = TITLES.get(title, title)
    stat_line = _one_line_stat(title, rows)
    full_table = _render_table_html(title, cols, rows)

    note = sec["note"]
    if title == "期权风险定价":
        note += " 隐含波动率反映波动预期；PCR 为认沽/认购比。"
    if title == "竞价相对历史基准":
        note += " 偏差 ≥±1 个百分点才标偏高/偏低。"

    is_judge = "[判断]" in stat_line or title in ("题材阶段", "首封先后关系", "五分钟量价形态")
    judge_badge = '<span class="pill-judge">判断</span>' if is_judge else ""
    lead_cls = "stat-line stat-warn" if title == "持仓理由与变化" and any(r[-1].startswith("需复核") for r in rows) else "stat-line"

    if (title in INLINE_TABLES or expanded) and rows:
        body_html = full_table
    else:
        digest = _quick_digest(title, rows)
        fold_label = f"展开全部 {len(rows)} 条明细" if rows else "查看说明"
        body_html = (
            digest
            + f'<details class="more-fold"><summary><span class="sum-label">{fold_label}</span></summary>'
            + full_table
            + "</details>"
        )

    return (
        "<article>"
        '<div class="card-head">'
        f"<h3>{escape(display_title)}{judge_badge}</h3>"
        f'<span class="card-cnt">{len(rows)} 条</span>'
        "</div>"
        f'<p class="{lead_cls}">{escape(stat_line)}</p>'
        + body_html
        + _method_fold(note)
        + "</article>"
    )


def _kpi_card(label, value, sub, tone=""):
    cls = f"kpi-val {tone}".strip()
    return (
        '<div class="kpi">'
        f'<div class="kpi-label">{escape(label)}</div>'
        f'<div class="{cls}">{escape(value)}</div>'
        f'<div class="kpi-sub">{escape(sub)}</div>'
        "</div>"
    )


def _market_kpis(sections):
    cards = []
    market = next(
        (
            r
            for r in sections.get("跨市场背离", {}).get("rows", [])
            if r[0] == "上证 / 全市场"
        ),
        None,
    )
    if market:
        pct_val = float(market[2].removesuffix("%"))
        cards.append(
            _kpi_card("上证 / 全市场", f"{pct_val:+.2f}%", market[3], _tone(pct_val))
        )
    else:
        cards.append(_kpi_card("上证 / 全市场", "未计算", "缺当日指数"))

    auction_rows = sections.get("竞价与全天反馈", {}).get("rows", [])
    subset = [r for r in auction_rows if r[1] == "核心"]
    if subset:
        up = sum(r[7] > 0 for r in subset)
        down = sum(r[7] < 0 for r in subset)
        flat = len(subset) - up - down
        cards.append(
            _kpi_card(
                "核心收盘相对竞价",
                f"{up}涨 / {down}跌 / {flat}平",
                f"{len(subset)} 只完整分钟",
                "pos" if up > down else "neg" if down > up else "",
            )
        )
    else:
        cards.append(_kpi_card("核心收盘相对竞价", "未计算", "缺核心股完整分钟"))

    stage_rows = sections.get("题材阶段", {}).get("rows", [])
    valid_stages = [r[-1] for r in stage_rows if r[-1]]
    if valid_stages:
        top_stage, top_count = Counter(valid_stages).most_common(1)[0]
        cards.append(
            _kpi_card(
                "热门概念 [判断]",
                f"{top_count}/{len(stage_rows)} {top_stage}",
                "前两日涨跌+净流向",
                "warn" if top_stage in ("分歧", "退潮") else "",
            )
        )
    else:
        cards.append(_kpi_card("热门概念 [判断]", "未计算", "缺连续样本"))

    seal_rows = sections.get("首封先后关系", {}).get("rows", [])
    valid_seals = [r for r in seal_rows if r[-1]]
    if seal_rows:
        lead_cnt = sum(r[-1] == "主动带动候选" for r in valid_seals)
        cards.append(
            _kpi_card(
                "首封带动性",
                f"{len(valid_seals)}/{len(seal_rows)} 可判",
                f"主动带动 {lead_cnt} 组",
                "pos" if lead_cnt else "",
            )
        )
    else:
        cards.append(_kpi_card("首封带动性", "未计算", "无首封配对"))

    return '<div class="kpis">' + "".join(cards) + "</div>"


def _render_group_cards(items):
    """相邻的窄卡片自动 2 列并排，宽卡片独占整行。"""
    out = []
    pair_buf = []

    def flush():
        if not pair_buf:
            return
        if len(pair_buf) >= 2:
            out.append('<div class="grid-2">' + "".join(pair_buf) + "</div>")
        else:
            out.append(pair_buf[0])
        pair_buf.clear()

    for sec in items:
        card = table(sec)
        if sec["title"] in COMPACT_PAIR:
            pair_buf.append(card)
            if len(pair_buf) == 2:
                flush()
        else:
            flush()
            out.append(card)
    flush()
    return "".join(out)


def _render_pending_box(pending_secs):
    if not pending_secs:
        return ""
    rows_html = []
    for sec in pending_secs:
        title = TITLES.get(sec["title"], sec["title"])
        reason = summary(sec["title"], sec["rows"])
        rows_html.append(
            f'<details class="pending-item"><summary><span class="sum-label">{escape(title)}</span>'
            f'<span class="pending-reason">{escape(reason)}</span></summary>'
            + _render_table_html(sec["title"], sec["columns"], sec["rows"])
            + _method_fold(sec["note"])
            + "</details>"
        )
    return (
        '<section id="pending" class="pending-sec">'
        '<div class="sec-head"><h2><span class="sec-num muted-num">待</span>样本积累中</h2>'
        f'<span class="sec-cnt">{len(pending_secs)} 项未达计算门槛</span></div>'
        + "".join(rows_html)
        + "</section>"
    )


def render(report):
    sections = {s["title"]: s for s in report["sections"]}
    day = escape(report["trade_date"])
    pending_secs = []
    nav = []
    blocks = []
    seen = set()
    seq = 0
    for i, (name, keys) in enumerate(GROUPS):
        active = []
        for k in keys:
            if k not in sections:
                continue
            seen.add(k)
            if _is_empty_section(sections[k]):
                pending_secs.append(sections[k])
            else:
                active.append(sections[k])
        if active:
            seq += 1
            num = f"{seq:02d}"
            nav.append(
                f'<a href="#part{i}"><span class="nav-num">{num}</span>{escape(name)}'
                f'<span class="nav-cnt">{len(active)}</span></a>'
            )
            blocks.append(
                f'<section id="part{i}">'
                f'<div class="sec-head"><h2><span class="sec-num">{num}</span>{escape(name)}</h2>'
                f'<span class="sec-cnt">{len(active)} 项</span></div>'
                + _render_group_cards(active)
                + "</section>"
            )
    rest = [s for name, s in sections.items() if name not in seen]
    if rest:
        nav.append(f'<a href="#part-rest">其他<span class="nav-cnt">{len(rest)}</span></a>')
        blocks.append(
            '<section id="part-rest"><div class="sec-head"><h2>其他观察</h2></div>'
            + _render_group_cards(rest)
            + "</section>"
        )
    if pending_secs:
        nav.append(
            f'<a href="#pending" class="nav-muted">样本积累中<span class="nav-cnt">{len(pending_secs)}</span></a>'
        )
    if report["gaps"]:
        nav.append(
            f'<a href="#gaps" class="nav-gap">缺口<span class="nav-cnt">{len(report["gaps"])}</span></a>'
        )

    market = next(
        (
            r
            for r in sections.get("跨市场背离", {}).get("rows", [])
            if r[0] == "上证 / 全市场"
        ),
        None,
    )
    headline = (
        f"上证 {market[2]} · 全市场{market[3]}"
        if market
        else f"{report['trade_date']} 盘面跟踪"
    )
    status_text = escape(STATUS.get(report["status"], report["status"]))
    status_chip = (
        f'<a class="chip chip-warn" href="#gaps">{status_text} · {len(report["gaps"])}</a>'
        if report["gaps"]
        else f'<span class="chip chip-ok">{status_text}</span>'
    )
    return (
        f'<main data-market-followup="{day}">'
        "<header>"
        '<div class="meta">'
        '<span class="chip chip-brand">盘面跟踪</span>'
        f'<span class="chip">{day}</span>'
        + status_chip
        + "</div>"
        + f"<h1>{escape(headline)}</h1>"
        + _market_kpis(sections)
        + "</header>"
        + '<nav aria-label="阅读目录">'
        + "".join(nav)
        + "</nav>"
        + "".join(blocks)
        + _render_pending_box(pending_secs)
        + gaps(report["gaps"])
        + "</main>"
    )


def render_private(day, actor, focus, sections_list, gap_items):
    heading_text = (
        ("需优先复核：" + "、".join(short_name(x) for x in focus))
        if focus
        else f"{day} 个人持仓与交易复盘"
    )
    sec_map = {s["title"]: s for s in sections_list}
    positions = sec_map.get("持仓与前夜题材", {}).get("rows", [])
    def available(title, source):
        return title in sec_map and not any(g.startswith(source) for g in gap_items)

    positions_ok = available("持仓与前夜题材", "持仓体检")
    review_ok = positions_ok and available("持仓理由与变化", "持仓依据")
    themes_ok = positions_ok and not any(g.startswith("题材归档") for g in gap_items)
    matched = sum(r[2] not in ("未匹配", "未计算", None) for r in positions)
    results = sec_map.get("交易模式回看", {}).get("rows", [])
    closed_cnt = sum(r[1] for r in results)
    total = sec_map.get("交易模式回看", {}).get("total", closed_cnt)
    results_ok = available("交易模式回看", "交易思路") and total is not None
    win_cnt = sum(r[2] for r in results)
    sales = sec_map.get("卖出后回看", {}).get("rows", [])
    next_vals = [r[3] for r in sales if isinstance(r[3], (float, int))]
    sales_gap = not available("卖出后回看", "卖出") or any(r[3] is None for r in sales)

    kpis = [
        _kpi_card(
            "当前持仓", f"{len(positions)} 只" if positions_ok else "未计算",
            f"{matched} 只命中前夜题材" if themes_ok else "持仓或题材资料不完整",
        ),
        _kpi_card(
            "规则复核",
            f"{len(focus)} 只触发" if review_ok else "未计算",
            "仍须核对入场/失效条件" if review_ok else "持仓或复核依据不完整",
            "warn" if focus else "",
        ),
        _kpi_card(
            "近20日闭合", f"{total} 笔" if results_ok else "未计算",
            f"可核算 {closed_cnt} 笔，盈利 {win_cnt} 笔" if results_ok and closed_cnt
            else "无可核算记录" if results_ok else "交易思路缺失",
        ),
        _kpi_card(
            "卖出后次日",
            f"{median(next_vals):+.2f}%" if next_vals else "未计算",
            (
                f"{sum(v > 0 for v in next_vals)}涨 / {sum(v < 0 for v in next_vals)}跌（{len(next_vals)}笔）"
                if next_vals
                else "卖出或行情资料不完整" if sales_gap else "无到期样本"
            ),
            _tone(median(next_vals)) if next_vals else "",
        ),
    ]

    nav = []
    blocks = []
    for i, sec in enumerate(sections_list):
        num = f"{i + 1:02d}"
        short_t = TITLES.get(sec["title"], sec["title"])
        nav.append(
            f'<a href="#priv{i}"><span class="nav-num">{num}</span>{escape(short_t)}</a>'
        )
        blocks.append(
            f'<section id="priv{i}">'
            + table(sec, expanded=(sec["title"] in INLINE_TABLES))
            + "</section>"
        )
    if gap_items:
        nav.append(
            f'<a href="#gaps" class="nav-gap">缺口<span class="nav-cnt">{len(gap_items)}</span></a>'
        )
    return (
        '<main class="private-view">'
        '<header class="hero-private">'
        '<div class="meta">'
        '<span class="chip chip-private">个人交易复盘</span>'
        f'<span class="chip">{escape(day)}</span>'
        f'<span class="chip">仅限本机 · {escape(actor)}</span>'
        "</div>"
        f"<h1>{escape(heading_text)}</h1>"
        '<div class="kpis">' + "".join(kpis) + "</div>"
        "</header>"
        '<nav aria-label="阅读目录">' + "".join(nav) + "</nav>"
        + "".join(blocks)
        + gaps(gap_items)
        + "</main>"
    )


def page(title, body):
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>"
        + escape(title)
        + "</title><style>"
        + CSS
        + "</style></head><body>"
        + body
        + "</body></html>"
    )


CSS = """
:root{
  --bg:#f2f5f7;--surface:#ffffff;--surface-soft:#f7fafb;--line:#dde5e9;--line-strong:#c9d6dc;
  --ink:#132a36;--ink-2:#3c5463;--ink-3:#6b808e;
  --brand:#0c6b61;--brand-soft:#e8f5f2;--brand-line:#baded7;
  --up:#c63527;--up-bg:#fdf1ef;--up-line:#f2c6c0;
  --down:#147a52;--down-bg:#ecf7f2;--down-line:#bce2d0;
  --warn:#9a5b13;--warn-bg:#fef6e8;--warn-line:#efd29d;
  --radius:12px;--shadow:0 1px 2px rgba(15,35,48,.04),0 4px 14px rgba(15,35,48,.03);
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{
  max-width:1160px;margin:0 auto;padding:20px 20px 64px;
  background:var(--bg);color:var(--ink);
  font:14.5px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",system-ui,sans-serif;
  font-variant-numeric:tabular-nums;overflow-wrap:anywhere;
  -webkit-font-smoothing:antialiased;
}
header{
  background:linear-gradient(135deg,#0d2e35 0%,#14434c 60%,#1a555e 100%);
  padding:20px 24px 18px;color:#fff;border-radius:16px;
  box-shadow:0 8px 24px rgba(13,46,53,.14);
}
header.hero-private{
  background:linear-gradient(135deg,#182842 0%,#22395c 60%,#2b4973 100%);
  box-shadow:0 8px 24px rgba(24,40,66,.16);
}
.meta{display:flex;flex-wrap:wrap;align-items:center;gap:7px;font-size:12.5px}
.chip{
  display:inline-flex;align-items:center;padding:2px 9px;border-radius:999px;
  background:rgba(255,255,255,.12);color:#d7efe9;font-weight:500;text-decoration:none;
  border:1px solid rgba(255,255,255,.14);
}
.chip-brand{background:#188578;color:#fff;border-color:transparent;font-weight:600}
.chip-private{background:#3a64a3;color:#fff;border-color:transparent;font-weight:600}
.chip-ok{background:rgba(52,199,142,.18);color:#b9f5dc;border-color:rgba(123,228,185,.32)}
.chip-warn{background:rgba(245,180,65,.2);color:#ffe4a8;border-color:rgba(245,180,65,.42)}
h1{font-size:clamp(20px,2.4vw,25px);line-height:1.35;margin:10px 0 12px;font-weight:700}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.kpi{
  background:rgba(255,255,255,.09);border:1px solid rgba(255,255,255,.13);
  border-radius:10px;padding:10px 12px;
}
.kpi-label{font-size:11.5px;color:rgba(216,238,236,.78)}
.kpi-val{font-size:18px;font-weight:700;line-height:1.3;color:#fff;margin-top:2px}
.kpi-val.pos{color:#ffb3aa}.kpi-val.neg{color:#8be4bf}.kpi-val.warn{color:#ffd885}
.kpi-sub{font-size:11.5px;color:rgba(216,238,236,.72);margin-top:2px}

nav{
  position:sticky;top:0;z-index:20;
  display:flex;flex-wrap:wrap;gap:6px;align-items:center;
  margin:12px 0 4px;padding:8px 10px;
  background:rgba(242,245,247,.94);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);
  border:1px solid var(--line);border-radius:11px;
}
nav a{
  display:inline-flex;align-items:center;gap:5px;
  padding:4px 10px;border-radius:999px;text-decoration:none;
  background:var(--surface);border:1px solid var(--line);
  color:var(--ink-2);font-size:13px;font-weight:600;
}
nav a:hover{background:var(--brand-soft);border-color:var(--brand-line);color:var(--brand)}
.nav-num{font-size:11px;color:var(--brand);font-weight:700}
.nav-cnt{font-size:11px;padding:0 5px;border-radius:999px;background:var(--surface-soft);color:var(--ink-3)}
nav a.nav-gap{border-color:var(--warn-line);color:var(--warn);background:var(--warn-bg)}
nav a.nav-muted{color:var(--ink-3);background:var(--surface-soft)}

section{scroll-margin-top:60px;margin-top:20px}
.sec-head{
  display:flex;align-items:baseline;justify-content:space-between;gap:10px;
  margin:0 2px 10px;padding-bottom:6px;border-bottom:2px solid var(--line);
}
h2{font-size:17px;margin:0;display:flex;align-items:center;gap:8px;font-weight:700}
.sec-num{
  display:inline-flex;align-items:center;justify-content:center;
  min-width:24px;height:21px;padding:0 6px;border-radius:6px;
  background:var(--brand);color:#fff;font-size:11.5px;font-weight:700;
}
.sec-num.muted-num{background:var(--ink-3)}
.sec-cnt{font-size:12px;color:var(--ink-3)}

.grid-2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;align-items:start}
.grid-2>article{margin:0}

article,.gaps-card{
  background:var(--surface);border:1px solid var(--line);
  padding:15px 18px 13px;margin:10px 0;border-radius:var(--radius);
  box-shadow:var(--shadow);
}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px}
h3{font-size:15.5px;margin:0;color:var(--ink);font-weight:700;display:flex;align-items:center;gap:7px}
.card-cnt{font-size:12px;color:var(--ink-3);white-space:nowrap}
.pill-judge{
  padding:1px 6px;border-radius:5px;background:var(--warn-bg);
  border:1px solid var(--warn-line);color:var(--warn);font-weight:600;font-size:11px;
}
p.stat-line{margin:0 0 10px;font-size:13.5px;color:var(--ink-2)}
p.stat-warn{
  padding:7px 11px;border-radius:8px;background:var(--warn-bg);
  border-left:3px solid #d4831a;color:var(--warn);font-weight:600;
}
.mini-note,.empty{font-size:13px;color:var(--ink-3);margin:4px 0 8px}

.digest{display:flex;flex-direction:column;gap:7px;margin-bottom:10px}
.digest-row{display:flex;align-items:flex-start;gap:8px}
.dlabel{
  flex:none;font-size:11.5px;font-weight:700;padding:2px 7px;border-radius:5px;
  background:var(--surface-soft);color:var(--ink-2);border:1px solid var(--line);margin-top:2px;
}
.dlabel.up{background:var(--up-bg);color:var(--up);border-color:var(--up-line)}
.dlabel.down{background:var(--down-bg);color:var(--down);border-color:var(--down-line)}
.dchips{display:flex;flex-wrap:wrap;gap:6px}
.mchip{
  display:inline-flex;align-items:center;gap:4px;
  padding:3px 9px;border-radius:7px;font-size:12.5px;
  background:var(--surface-soft);border:1px solid var(--line);color:var(--ink);
}
.mchip b{font-weight:600}
.mchip em{font-style:normal;color:var(--ink-3);font-size:12px}
.mchip-up{background:var(--up-bg);border-color:var(--up-line)}
.mchip-down{background:var(--down-bg);border-color:var(--down-line)}

.compact-list{margin:0 0 10px;padding:0;list-style:none;display:flex;flex-direction:column;gap:5px}
.compact-list li{
  display:flex;flex-wrap:wrap;align-items:center;gap:7px;
  padding:6px 10px;border-radius:8px;background:var(--surface-soft);
  border:1px solid #e7eef1;font-size:13px;
}
.t-time,.t-role{font-size:12px;color:var(--ink-3);font-family:ui-monospace,Menlo,monospace}
.t-meta{color:var(--ink-2)}

details.more-fold{margin-top:8px}
details.more-fold>summary{
  list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:6px;
  padding:4px 10px;border-radius:7px;background:var(--surface-soft);border:1px solid var(--line);
  color:var(--brand);font-size:12.5px;font-weight:600;user-select:none;
}
details.more-fold>summary::-webkit-details-marker{display:none}
details.more-fold>summary::before{
  content:"";width:0;height:0;border-style:solid;border-width:4px 0 4px 6px;
  border-color:transparent transparent transparent currentColor;transition:transform .14s;
}
details.more-fold[open]>summary::before{transform:rotate(90deg)}
details.more-fold[open]>summary{margin-bottom:8px}
details.more-fold>summary:hover{background:var(--brand-soft);border-color:var(--brand-line)}

details.method-fold{margin-top:8px}
details.method-fold>summary{
  list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:4px;
  font-size:12px;color:var(--ink-3);user-select:none;
}
details.method-fold>summary::-webkit-details-marker{display:none}
details.method-fold>summary::before{content:"ⓘ";font-size:11.5px;opacity:.75}
details.method-fold>summary:hover{color:var(--brand)}
.method{
  font-size:12.5px;line-height:1.6;color:var(--ink-3);
  margin:6px 0 0;padding:8px 11px;border-radius:7px;
  background:#f7fafb;border:1px dashed var(--line-strong);
}

.scroll{
  overflow:auto;max-height:58vh;
  border:1px solid var(--line);border-radius:9px;background:#fff;
}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13px}
th,td{
  padding:7px 10px;text-align:left;vertical-align:top;
  min-width:4.8em;max-width:24em;
  border-bottom:1px solid #edf2f5;word-break:normal;overflow-wrap:normal;
}
th{
  position:sticky;top:0;z-index:2;
  background:#edf4f4;color:var(--ink-2);font-weight:700;font-size:12px;
  white-space:nowrap;border-bottom:1px solid var(--line-strong);
}
td:first-child{
  min-width:9.5em;position:sticky;left:0;z-index:1;
  background:#fff;font-weight:600;border-right:1px solid #eff4f6;
}
th:first-child{left:0;z-index:3;border-right:1px solid var(--line-strong)}
tbody tr:nth-child(even) td,tbody tr:nth-child(even) td:first-child{background:#fafcfd}
tbody tr:hover td,tbody tr:hover td:first-child{background:#eff7f6}
tbody tr:last-child td{border-bottom:none}

th.num,td.num{text-align:right;white-space:nowrap}
td.nowrap{white-space:nowrap}
td.wide{min-width:19em;max-width:30em}
td span.cell{display:block;min-width:4em;line-height:1.48}
td span.cell:only-child{overflow-wrap:anywhere}

td.pos .cell,.pos{color:var(--up);font-weight:600}
td.neg .cell,.neg{color:var(--down);font-weight:600}
td.flat .cell{color:var(--ink-3)}
td.muted .cell{color:#94a5af;font-weight:400}

.stk-name{font-weight:600;color:var(--ink);margin-right:4px}
.stk-code{
  font-family:ui-monospace,"SFMono-Regular",Menlo,monospace;
  font-size:11.5px;color:#879aa6;font-weight:500;white-space:nowrap;
}
.snap-top{display:block;font-weight:600;color:var(--ink);white-space:nowrap}
.snap-time{display:block;font-style:normal;font-size:11.5px;color:var(--ink-3)}
.hist-main{display:flex;align-items:baseline;gap:6px;white-space:nowrap;font-weight:700}
.hist-win{font-size:12px;font-weight:500;color:var(--ink-2)}
.hist-meta{display:block;font-style:normal;font-size:11.5px;color:var(--ink-3);margin-top:1px}

.tag{
  display:inline-block;font-style:normal;font-size:12px;font-weight:600;
  line-height:1.3;padding:1px 7px;border-radius:5px;white-space:nowrap;
  border:1px solid transparent;
}
.tag-up{background:var(--up-bg);color:var(--up);border-color:var(--up-line)}
.tag-down{background:var(--down-bg);color:var(--down);border-color:var(--down-line)}
.tag-warn{background:var(--warn-bg);color:var(--warn);border-color:var(--warn-line)}
.tag-ok{background:var(--brand-soft);color:var(--brand);border-color:var(--brand-line)}
.tag-neutral{background:#f1f4f6;color:var(--ink-2);border-color:var(--line)}

.pending-item{
  background:var(--surface);border:1px solid var(--line);border-radius:10px;
  padding:9px 14px;margin:7px 0;
}
.pending-item>summary{
  list-style:none;cursor:pointer;display:flex;flex-wrap:wrap;align-items:center;gap:8px;
  font-size:13px;font-weight:600;color:var(--ink-2);
}
.pending-item>summary::-webkit-details-marker{display:none}
.pending-reason{font-weight:400;color:var(--ink-3);font-size:12.5px}
.pending-item[open]>summary{margin-bottom:8px}

.gaps-card{border-color:var(--warn-line);background:#fffcf6;margin-top:18px;padding:12px 16px}
.gaps-card>summary{
  list-style:none;cursor:pointer;display:flex;align-items:center;gap:8px;
  color:var(--warn);font-size:13.5px;font-weight:700;
}
.gaps-card>summary::-webkit-details-marker{display:none}
.sum-count{margin-left:auto;font-size:12px;font-weight:500;color:var(--ink-3)}
.gap-list{margin:10px 0 2px;padding-left:1.3em;font-size:13px;color:var(--ink-2)}
.gap-list li+li{margin-top:4px}

@media(max-width:960px){
  .grid-2{grid-template-columns:1fr}
  .kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:700px){
  body{padding:10px 10px 44px;font-size:14.5px}
  header{padding:16px 14px;border-radius:13px}
  article,.gaps-card{padding:13px 12px}
  nav{position:static;gap:5px;padding:7px}
  nav a{font-size:12px;padding:4px 8px}
  .scroll{max-height:none;overflow:visible;border:none;border-radius:0;background:transparent}
  thead{position:absolute;clip-path:inset(100%);height:1px;width:1px;overflow:hidden}
  table,tbody,tr,td{display:block}
  tr{border:1px solid var(--line);border-radius:9px;background:#fff;margin-top:8px;overflow:hidden}
  tbody tr:nth-child(even) td,tbody tr:nth-child(even) td:first-child{background:#fff}
  td,td:first-child,td.wide,td.nowrap{
    position:static;width:100%;max-width:none;min-width:0;
    display:grid;grid-template-columns:36% 1fr;gap:8px;align-items:start;
    padding:7px 10px;border-right:none;border-bottom:1px solid #eef3f5;
    text-align:left;white-space:normal;
  }
  td:first-child{background:#eff7f5;font-weight:700}
  td:last-child{border-bottom:none}
  td:before{content:attr(data-field);color:var(--ink-3);font-size:12px}
  td span.cell{min-width:0}
  .tag{white-space:normal}
}
@media print{
  body{padding:0;background:#fff;max-width:none}
  header,article,.gaps-card{box-shadow:none}
  article{break-inside:avoid}
  nav{display:none}
  .scroll{max-height:none;overflow:visible}
}
"""
