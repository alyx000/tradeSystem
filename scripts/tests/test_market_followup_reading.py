"""本地 HTML 阅读页核验，不接触真实持仓。"""

from copy import deepcopy

from services.market_followup.presentation import render, render_private, table
from services.market_followup.reading import first_seal, history_cell, summary


def test_baselines_and_scope_preserved():
    rows = [
        ["样本 000001.SZ", "核心", 9.99, 8.15, 0, 0, 0, 0],
        ["同组", "同题材对照", 1, 0, 1, 2, 3, 4],
    ]
    sec = {
        "title": "竞价与全天反馈",
        "columns": [
            "标的",
            "身份",
            "竞价 %",
            "相对样本 pp",
            "09:35",
            "09:45",
            "10:00",
            "收盘",
        ],
        "rows": rows,
        "note": "仅供核对",
    }
    report = {
        "trade_date": "2026-12-11",
        "sections": [sec],
        "gaps": ["course-opening-auction partial"],
        "status": "partial",
    }
    original = deepcopy(report)
    html = render(report)
    assert report == original
    assert "竞价比昨收涨 9.99%，收盘比竞价持平" in html
    assert "0 只上涨，0 只下跌，1 只持平" in html
    assert "收盘比竞价" in html and "集合竞价 部分数据缺失" in html
    assert "partial" not in html and " pp" not in html


def test_seal_keeps_group_and_distinct_comparisons():
    row = [
        "甲 000001.SZ",
        "乙（点名）",
        "09:49:13",
        12,
        2,
        -1,
        0,
        "记录",
        "被动跟随候选",
    ]
    line = first_seal(row)
    assert "乙（点名）" in line and "封板前就已走强" in line
    assert "增加 2 家" in line and "减少 1 家" in line and "没有变化" in line
    assert "无法判断" in first_seal(row[:-1] + [None])


def test_no_history_is_not_zero_return():
    assert "还没有样本到期" in history_cell("0/0 · 0日 · 未计算")
    assert "行情均不完整" in history_cell("0/3 · 0日 · 未计算")
    assert "到期 7 次，有效 5 次" in history_cell("5/7 · 3日 · 中位 +0.25% · 上涨 60%")
    assert "不足" in summary("期权波动率分位", [["ETF", 1, 11, None, 0, None, None]])
    assert "无法判断" in summary("五分钟量价形态", [["样本", None, None, None, None]])


def test_personal_copy_shows_actual_coverage_and_escapes_html():
    sales = [
        ["d", "a", 10, 2, 1, 3],
        ["d", "b", 10, None, None, None],
        ["d", "c", 10, "未到期", "未到期", "未到期"],
    ]
    assert "1 条可以回看次日" in summary("卖出后回看", sales)
    row = [
        "<img src=x>",
        "d",
        "<script>原文</script>",
        "条件",
        "行业",
        2,
        3,
        -1,
        "—",
        "需复核 · 高度变化",
    ]
    output = table(
        {
            "title": "持仓理由与变化",
            "columns": [
                "持仓",
                "入场日",
                "原始理由",
                "失效条件",
                "行业",
                "涨跌 %",
                "行业中位 %",
                "相对行业 pp",
                "对照",
                "[判断]",
            ],
            "rows": [row],
            "note": "<原文>",
        }
    )
    assert (
        "&lt;script&gt;原文" in output
        and "<script>" not in output
        and "<img" not in output
    )
    assert "需要核对原判断" in output and "data-field=" in output


def test_visual_polish_formatting_badges_and_private_layout():
    sec = {
        "title": "竞价相对历史基准",
        "columns": [
            "标的",
            "分组",
            "历史覆盖",
            "竞价 %",
            "基准 %",
            "偏差 pp",
            "[判断]",
            "10点 %",
            "收盘 %",
        ],
        "rows": [
            ["<script> 000001.SZ", "主板昨涨停", "5日/105只次", 4.756, 2.91, 1.846, "高于预期", None, -2.345],
        ],
        "note": "测试 pp",
    }
    html = table(sec)
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "+4.76%" in html and "-2.35%" in html and "+1.85" in html
    assert 'class="tag tag-up"' in html
    assert "num muted" in html  # 数值列里的未计算保持右对齐
    assert " pp" not in html

    private_html = render_private(
        "2026-12-11",
        "USER",
        ["测试 000001.SZ"],
        [
            {
                "title": "持仓与前夜题材",
                "columns": ["持仓", "模式", "对应题材", "近期人气", "分笔", "近三日公告", "监管来源"],
                "rows": [["测试 000001.SZ", "sentiment_relay", "概念A", 12, "complete", 1, "complete"]],
                "note": "说明",
            },
            {
                "title": "交易模式、入场环境和位置",
                "columns": ["分组", "类别", "笔数", "盈利笔数", "盈利占比 %", "收益中位 %", "亏损额占全部亏损 %"],
                "rows": [["模式与环境", "break · 普涨", 1, 1, None, None, None]],
                "note": "说明",
            },
            {
                "title": "卖出后回看",
                "columns": ["卖出日", "标的", "卖出均价", "后1日 %", "后3日 %", "后5日 %"],
                "rows": [["2026-12-10", "测试 000001.SZ", 42.7267, -3.64, "未到期", "未到期"]],
                "note": "说明",
            },
        ],
        ["持仓体检 partial"],
    )
    assert "情绪接力" in private_html and "突破加速 · 普涨" in private_html
    assert "42.73" in private_html and "-3.64%" in private_html
    assert '<nav aria-label="阅读目录">' in private_html
    assert "partial" not in private_html and " pp" not in private_html


def test_private_missing_evidence_is_distinct_from_verified_empty():
    titles = ["持仓与前夜题材", "持仓理由与变化", "交易模式回看", "卖出后回看"]
    sections = [dict(title=t, rows=[], columns=[], note="") for t in titles]
    def cards(gaps):
        return render_private("2026-12-11", "USER", [], sections, gaps).split("</header>")[0]

    missing = cards(["持仓体检 缺失或未通过核验", "交易思路 缺失或未通过核验", "卖出回看 缺失或未通过核验"])
    assert missing.count("未计算") == 4 and "无到期样本" not in missing
    empty = cards([])
    assert "0 只触发" in empty and "0 笔" in empty and "无到期样本" in empty
    sections[2]["total"] = 3
    sections[3].update(rows=[["d", "a", 1, None, None, None]], columns=["日", "标的", "价", "1", "3", "5"])
    partial = cards(["持仓依据 缺失或未通过核验"])
    assert "3 笔" in partial and "0 只触发" not in partial
    assert "无到期样本" not in partial and "行情资料不完整" in partial
    assert "前夜题材未计算" in summary("持仓与前夜题材", [["a", "b", "未计算"]])


def test_controls_cannot_supply_core_auction_kpi():
    from services.market_followup.presentation import _market_kpis, _one_line_stat
    title = "竞价与全天反馈"
    rows = [["对照", "同题材对照", 0, 0, 1, 2, 3, 4]]
    cards = _market_kpis({title: {"rows": rows}})
    assert "缺核心股完整分钟" in cards and "1涨" not in cards
    assert "核心股未计算" in _one_line_stat(title, rows)
