"""每日多 Agent 复盘 HTML 组装器的结构、预算与 CLI 契约测试。"""

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import subprocess
import sys
from datetime import date as date_type
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
ASSEMBLER = (
    ROOT
    / ".agents"
    / "skills"
    / "daily-review"
    / "references"
    / "html-report-template"
    / "assemble_report.py"
)
CAPACITY_MANIFEST_BUILDER = ASSEMBLER.with_name("build_capacity_manifest.py")
NEW_HIGH_MANIFEST_BUILDER = ASSEMBLER.with_name(
    "build_new_high_structure_manifest.py"
)
INDEX_INTRADAY_MANIFEST_BUILDER = ASSEMBLER.with_name(
    "build_index_intraday_manifest.py"
)
DATE = "2026-07-16"
CAPACITY_TRADE_DATES = (
    "2026-07-10",
    "2026-07-13",
    "2026-07-14",
    "2026-07-15",
    DATE,
)
CHUNK_ORDER = ("head", "s0", "s1", "s2", "s456", "s7t", "proj", "s8ops")
ANCHORS = (
    "tldr",
    "factor",
    "s0",
    "s1",
    "s2",
    "s3",
    "s4",
    "s5",
    "s6",
    "s7",
    "teachers",
    "industry",
    "cognition",
    "exposure",
    "proj",
    "s8",
    "ops",
)
FALLBACK_OPS_MARKER = (
    "仓位建议置信度较低：市场事实主导，候选认知只作约束。"
)


def _exposure_context(
    *,
    date: str = DATE,
    turnover: str = "21953.01",
    calendar_overrides: dict[str, bool] | None = None,
    active_holdings: int = 3,
    unlinked_holdings: int = 3,
    open_theses: int = 3,
    linked_executions: int = 0,
    latest_broker_biz_date: str | None = None,
):
    report_day = date_type.fromisoformat(date)
    calendar = {
        report_day.isoformat(): True,
        (report_day + timedelta(days=1)).isoformat(): True,
        (report_day + timedelta(days=2)).isoformat(): False,
        (report_day + timedelta(days=3)).isoformat(): False,
        (report_day + timedelta(days=4)).isoformat(): True,
    }
    calendar.update(calendar_overrides or {})
    return SimpleNamespace(
        report_date=date,
        market_turnover_yiyuan=turnover,
        trade_calendar=calendar,
        active_holdings=active_holdings,
        unlinked_holdings=unlinked_holdings,
        open_theses=open_theses,
        linked_executions=linked_executions,
        latest_broker_biz_date=latest_broker_biz_date or date,
    )


def _capacity_no_data(
    *,
    date: str = DATE,
    source_status: str = "complete",
    text: str = "[事实] 本日无可确认容量中军",
) -> str:
    return (
        f'<p data-capacity-health="none" data-as-of="{date}" '
        f'data-source-status="{source_status}">{text}</p>'
    )


def _capacity_missing_data(
    *,
    date: str = DATE,
    source_status: str = "partial",
    text: str = "[事实] 容量排名数据不完整，本日无法判定",
) -> str:
    return (
        f'<p data-capacity-health="missing-data" data-as-of="{date}" '
        f'data-source-status="{source_status}">{text}</p>'
    )


def _new_high_structure_verdict(
    *,
    date: str = DATE,
    text: str = "[判断] 60/120/250 日滚动新高为 0/0/0，本日无符合项。",
) -> str:
    return (
        f'<p data-new-high-structure="verdict" data-as-of="{date}">'
        f"{text}</p>"
    )


def _new_high_structure_state(
    *,
    state: str = "none",
    date: str = DATE,
    source_status: str = "complete",
    text: str | None = None,
) -> str:
    texts = {
        "none": "[事实] 本日无符合 60/120/250 日滚动新高口径的个股",
        "missing-data": "[事实] 滚动新高结构数据不完整，本日无法判定",
    }
    value = text if text is not None else texts[state]
    return (
        f'<p data-new-high-structure="{state}" data-as-of="{date}" '
        f'data-source-status="{source_status}">{value}</p>'
    )


def _sector_state(
    contract: str,
    *,
    state: str = "none",
    date: str = DATE,
    source_status: str = "complete",
    text: str | None = None,
) -> str:
    texts = {
        ("sector-concentration", "none"): "[事实] 本日无可用板块集中度数据",
        (
            "sector-concentration",
            "missing-data",
        ): "[事实] 板块集中度数据不完整，本日无法判定",
        (
            "rising-recognition",
            "none",
        ): "[事实] 本日无符合规则的主升辨识度个股",
        (
            "rising-recognition",
            "missing-data",
        ): "[事实] 主升辨识度矩阵数据不完整，本日无法判定",
        (
            "falling-recognition",
            "none",
        ): "[事实] 本日无符合规则的主跌辨识度个股",
        (
            "falling-recognition",
            "missing-data",
        ): "[事实] 主跌辨识度矩阵数据不完整，本日无法判定",
    }
    value = text if text is not None else texts[(contract, state)]
    return (
        f'<p data-{contract}="{state}" data-as-of="{date}" '
        f'data-source-status="{source_status}">{value}</p>'
    )


def _sector_concentration_verdict(
    *,
    date: str = DATE,
    text: str = "[判断] 板块成交仍集中于少数方向。",
) -> str:
    return (
        f'<p data-sector-concentration="verdict" data-as-of="{date}">'
        f"{text}</p>"
    )


def _sector_labels_verdict(
    *,
    date: str = DATE,
    text: str = (
        "[事实] 半年线上 0、年线上 0；"
        "[判断] 近期价量共振 0，年线+共振 0。"
    ),
) -> str:
    return f'<p data-sector-labels="verdict" data-as-of="{date}">{text}</p>'


def _sector_labels_state(
    *,
    state: str = "none",
    date: str = DATE,
    source_status: str = "complete",
    text: str | None = None,
) -> str:
    texts = {
        "none": "[事实] 本日半年线、年线与近期价量共振标签均无命中板块",
        "missing-data": "[事实] 板块趋势标签数据不完整，本日无法判定",
    }
    value = text if text is not None else texts[state]
    attrs = (
        ' data-half-year-window="144" data-year-window="233"'
        ' data-resonance-lookback="10" data-resonance-breakout-window="20"'
    )
    if state == "none":
        attrs += (
            ' data-total-l2="124" data-missing-l2-count="0"'
            ' data-half-year-count="0" data-year-count="0"'
            ' data-resonance-count="0" data-year-resonance-count="0"'
            ' data-half-year-insufficient-count="0"'
            ' data-year-insufficient-count="0"'
            ' data-resonance-insufficient-count="0"'
        )
    return (
        f'<p data-sector-labels="{state}" data-as-of="{date}" '
        f'data-source-status="{source_status}"{attrs}>{value}</p>'
    )


def _event_window_state(
    *,
    state: str = "none",
    date: str = DATE,
    source_status: str = "complete",
    text: str | None = None,
) -> str:
    texts = {
        "none": "[事实] 未来7个自然日无影响次日验证的新增事件",
        "missing-data": "[事实] 未来7个自然日事件窗数据不完整，本日无法判定",
    }
    value = text if text is not None else texts[state]
    report_day = date_type.fromisoformat(date)
    window_start = (report_day + timedelta(days=1)).isoformat()
    window_end = (report_day + timedelta(days=7)).isoformat()
    return (
        f'<p data-event-window="{state}" data-as-of="{date}" '
        f'data-source-status="{source_status}" data-window-start="{window_start}" '
        f'data-window-end="{window_end}">{value}</p>'
    )


def _event_window_verdict(
    *,
    date: str = DATE,
    text: str = "[判断] 当前节点未出现会改变次日验证的未来一周事件窗口。",
) -> str:
    return f'<p data-event-window="verdict" data-as-of="{date}">{text}</p>'


def _shock_feedback_state(
    *,
    state: str = "v1",
    date: str = DATE,
    source_status: str = "ok",
    text: str | None = None,
) -> str:
    if state == "none":
        value = text or "[事实] 异动监管反馈回看窗口内无事件"
        return (
            f'<p data-shock-feedback="none" data-as-of="{date}" '
            f'data-source-status="{source_status}">{value}</p>'
        )
    if state == "missing-data":
        value = text or "[事实] 异动监管反馈数据不完整，本日无法判定"
        return (
            f'<p data-shock-feedback="missing-data" data-as-of="{date}" '
            f'data-source-status="{source_status}">{value}</p>'
        )
    report_day = date_type.fromisoformat(date)
    lookback_start = (report_day - timedelta(days=60)).isoformat()
    trigger_date = (report_day - timedelta(days=2)).isoformat()
    return f"""
<table data-shock-feedback="v1" data-as-of="{date}"
       data-source-status="{source_status}" data-lookback-start="{lookback_start}"
       data-lookback-end="{date}" data-event-count="1" data-displayed-count="1">
  <caption>[事实] 回看窗口事件 1 例，可判 1 例。</caption>
  <thead><tr><th>触发日</th><th>代码</th><th>名称</th><th>T+1</th><th>T+3</th><th>T+5</th><th>T+10</th></tr></thead>
  <tbody><tr data-code="300313.SZ" data-trigger-date="{trigger_date}">
    <td>{trigger_date}</td><td>300313.SZ</td><td>样本股</td><td>-6.5%</td><td>—</td><td>—</td><td>—</td>
  </tr></tbody>
</table>"""


def _board_break_feedback_state(
    *,
    state: str = "v1",
    date: str = DATE,
    source_status: str = "ok",
    text: str | None = None,
) -> str:
    report_day = date_type.fromisoformat(date)
    connected_date = (report_day - timedelta(days=2)).isoformat()
    break_date = (report_day - timedelta(days=1)).isoformat()
    timeline = (
        f'data-connected-date="{connected_date}" data-break-date="{break_date}" '
        f'data-outcome-date="{date}"'
    )
    if state == "none":
        value = text or "[事实] 本日无断板股次日反馈样本"
        return (
            f'<p data-board-break-feedback="none" data-as-of="{date}" '
            f'data-source-status="{source_status}" {timeline} '
            'data-empty-reason="no_board_breaks" data-sample-count="0">'
            f"{value}</p>"
        )
    if state == "missing-data":
        value = text or "[事实] 断板股次日反馈数据不完整，本日无法判定"
        return (
            f'<p data-board-break-feedback="missing-data" data-as-of="{date}" '
            f'data-source-status="{source_status}">{value}</p>'
        )
    return f"""
<table data-board-break-feedback="v1" data-as-of="{date}"
       data-source-status="{source_status}" {timeline}
       data-connected-count="2" data-break-candidate-count="1"
       data-break-count="1" data-sample-count="1" data-feedback-coverage-pct="100.0">
  <caption>[事实] 断板 1 只，反馈样本 1 只，覆盖 100.0%。</caption>
  <thead><tr><th>代码</th><th>名称</th><th>前一日连板</th><th>断板日涨幅</th><th>反馈开盘</th><th>反馈收盘</th><th>结果</th></tr></thead>
  <tbody><tr data-code="002412" data-previous-height="5"
             data-break-change-pct="6.16" data-feedback-open-pct="1.07"
             data-feedback-close-pct="7.10" data-outcome="上涨">
    <td>002412</td><td>样本股</td><td>5板</td><td>+6.16%</td><td>+1.07%</td><td>+7.10%</td><td>上涨</td>
  </tr></tbody>
</table>"""


def _style_board_break_feedback_state(
    *,
    state: str = "v1",
    date: str = DATE,
    source_status: str = "ok",
    text: str | None = None,
) -> str:
    if state == "none":
        value = text or "[事实] 本日无断板股次日赚钱效应样本"
        return (
            f'<p data-style-board-break-feedback="none" data-as-of="{date}" '
            f'data-source-status="{source_status}" data-sample-count="0">'
            f"{value}</p>"
        )
    if state == "missing-data":
        value = text or "[事实] 断板股次日赚钱效应数据不完整，本日无法判定"
        return (
            f'<p data-style-board-break-feedback="missing-data" data-as-of="{date}" '
            f'data-source-status="{source_status}">{value}</p>'
        )
    value = text or (
        "[事实] 断板股次日赚钱效应：反馈样本 1/1只（覆盖 100.0%）；"
        "开盘均值 +1.07%、中位 +1.07%、高开率 100.0%；"
        "收盘均值 +7.10%、中位 +7.10%、收涨率 100.0%；"
        "再涨停 0只，跌停 0只。"
    )
    return (
        f'<p data-style-board-break-feedback="v1" data-as-of="{date}" '
        f'data-source-status="{source_status}" data-sample-count="1" '
        'data-feedback-coverage-pct="100.0" '
        'data-open-mean-pct="1.07" data-open-median-pct="1.07" '
        'data-open-up-rate="1.0" data-close-mean-pct="7.10" '
        'data-close-median-pct="7.10" data-close-up-rate="1.0" '
        'data-relimit-count="0" data-limit-down-count="0">'
        f"{value}</p>"
    )


def _style_low_price_snapshot(
    date: str = DATE,
    *,
    status: str = "complete",
) -> dict:
    def bucket(
        *,
        sample_count: int,
        advance_count: int,
        flat_count: int,
        decline_count: int,
        median_pct: float,
        mean_pct: float,
        strong_gain_count: int,
        strong_loss_count: int,
        limit_up_count: int | None,
        limit_down_count: int | None,
    ) -> dict:
        return {
            "sample_count": sample_count,
            "advance_count": advance_count,
            "flat_count": flat_count,
            "decline_count": decline_count,
            "advance_rate": round(advance_count / sample_count, 4),
            "pct_chg_median": median_pct,
            "pct_chg_mean": mean_pct,
            "strong_gain_count": strong_gain_count,
            "strong_gain_rate": round(strong_gain_count / sample_count, 4),
            "strong_loss_count": strong_loss_count,
            "strong_loss_rate": round(strong_loss_count / sample_count, 4),
            "limit_up_count": limit_up_count,
            "limit_up_rate": (
                None
                if limit_up_count is None
                else round(limit_up_count / sample_count, 4)
            ),
            "limit_down_count": limit_down_count,
            "limit_down_rate": (
                None
                if limit_down_count is None
                else round(limit_down_count / sample_count, 4)
            ),
        }

    unavailable = status == "partial"
    market = bucket(
        sample_count=10,
        advance_count=6,
        flat_count=1,
        decline_count=3,
        median_pct=0.5,
        mean_pct=0.4,
        strong_gain_count=1,
        strong_loss_count=1,
        limit_up_count=None if unavailable else 1,
        limit_down_count=1,
    )
    low_price = bucket(
        sample_count=4,
        advance_count=2,
        flat_count=1,
        decline_count=1,
        median_pct=1.0,
        mean_pct=2.0,
        strong_gain_count=1,
        strong_loss_count=0,
        limit_up_count=None if unavailable else 1,
        limit_down_count=0,
    )
    low_price.update(
        {
            "median_excess_vs_market_pp": 0.5,
            "amount_share_pct": None if unavailable else 20.0,
        }
    )
    band_le5 = bucket(
        sample_count=2,
        advance_count=1,
        flat_count=0,
        decline_count=1,
        median_pct=0.5,
        mean_pct=2.5,
        strong_gain_count=1,
        strong_loss_count=0,
        limit_up_count=None if unavailable else 1,
        limit_down_count=0,
    )
    band_5to10 = bucket(
        sample_count=2,
        advance_count=1,
        flat_count=1,
        decline_count=0,
        median_pct=1.5,
        mean_pct=1.5,
        strong_gain_count=0,
        strong_loss_count=0,
        limit_up_count=None if unavailable else 0,
        limit_down_count=0,
    )
    return {
        "date": date,
        "status": status,
        "definition": {
            "version": "v1",
            "low_price_max_yuan": 10.0,
            "very_low_price_max_yuan": 5.0,
            "classification_basis": "当日未复权收盘价",
        },
        "market": market,
        "low_price": low_price,
        "bands": {
            "price_le_5": band_le5,
            "price_5_to_10": band_5to10,
        },
        "errors": ["涨停事实缺失；成交额字段覆盖不足"] if unavailable else [],
    }


def _style_low_price_effect_block(
    date: str = DATE,
    *,
    status: str = "complete",
) -> dict:
    snapshot = _style_low_price_snapshot(date, status=status)
    bands = []
    for key, label in (("price_le_5", "≤5元"), ("price_5_to_10", "5～10元")):
        bands.append({"key": key, "label": label, **snapshot["bands"][key]})
    return {
        "trade_date": date,
        "status": status,
        "definition": snapshot["definition"],
        "market_benchmark": snapshot["market"],
        "low_price": snapshot["low_price"],
        "bands": bands,
        "coverage": {"eligible_market_count": 10},
        "gaps": snapshot["errors"],
    }


def _style_market_effect_payload(date: str = DATE) -> dict:
    board = {
        "10": {"count": 2, "first": 1, "continuation": 1, "max_height": 2},
        "20": {"count": 1, "first": 1, "continuation": 0, "max_height": 1},
        "30": {"count": 1, "first": 0, "continuation": 1, "max_height": 3},
    }
    horizons = {
        "1": {
            "sample_count": 1,
            "median_pct": -6.5,
            "mean_pct": -6.5,
            "positive_count": 0,
            "positive_rate": 0.0,
            "shown_rate_pct": 0,
        },
        "3": {
            "sample_count": 1,
            "median_pct": -3.0,
            "mean_pct": -3.0,
            "positive_count": 0,
            "positive_rate": 0.0,
            "shown_rate_pct": 0,
        },
        "5": {
            "sample_count": 1,
            "median_pct": -2.0,
            "mean_pct": -2.0,
            "positive_count": 0,
            "positive_rate": 0.0,
            "shown_rate_pct": 0,
        },
        "10": {
            "sample_count": 1,
            "median_pct": 1.0,
            "mean_pct": 1.0,
            "positive_count": 1,
            "positive_rate": 1.0,
            "shown_rate_pct": 100,
        },
    }
    return {
        "schema": "style-market-effect-v1",
        "report_date": date,
        "market": {
            "schema": "style-market-effect-v1",
            "report_date": date,
            "as_of": date,
            "status": "complete",
            "current": {
                "date": date,
                "source": "fixture.limit-up",
                "count": 4,
                "first": 2,
                "continuation": 2,
                "max_height": 3,
                "board": board,
                "bse": [
                    {"code": "920001.BJ", "name": "北证样本", "height": 3}
                ],
            },
            "history": [
                {
                    "date": date,
                    "limit_up_count": 4,
                    "first_board_count": 2,
                    "consecutive_board_count": 2,
                    "board_10_count": 2,
                    "board_20_count": 1,
                    "board_30_count": 1,
                    "bse_count": 1,
                }
            ],
            "errors": [],
        },
        "shock": {
            "date": date,
            "status": "ok",
            "event_count": 1,
            "horizons": horizons,
            "errors": [],
        },
        "low_price": _style_low_price_snapshot(date),
    }


def _capacity_manifest_row(
    *,
    code: str = "000001.SZ",
    name: str = "容量标的",
    direction: str = "电子",
    tier: str = "core",
    market_rank: int = 20,
    direction_rank: int = 1,
    top50_days: int = 0,
) -> dict:
    return {
        "ts_code": code,
        "name": name,
        "direction": direction,
        "tier": tier,
        "market_rank": market_rank,
        "direction_rank": direction_rank,
        "top50_days": top50_days,
        "amount_yi": 100.0,
    }


def _capacity_manifest(
    *,
    report_date: str = DATE,
    as_of: str | None = None,
    universe_count: int = 5_000,
    rows: list[dict] | None = None,
    rank_trade_dates: list[str] | None = None,
) -> dict:
    as_of = as_of or report_date
    as_of_day = date_type.fromisoformat(as_of)
    if rank_trade_dates is None:
        weekdays: list[str] = []
        cursor = as_of_day
        while len(weekdays) < 5:
            if cursor.weekday() < 5:
                weekdays.append(cursor.isoformat())
            cursor -= timedelta(days=1)
        rank_trade_dates = list(reversed(weekdays))
    manifest_rows = list(rows or [])
    direction_ids = sorted(
        {str(row["direction"]) for row in manifest_rows}
    ) or ["电子"]
    return {
        "schema": "capacity-health-v1",
        "report_date": report_date,
        "as_of": as_of,
        "status": "complete",
        "complete": True,
        "rank_metric": "daily.amount",
        "market_source": "fixture.daily",
        "market_reference_source": "fixture.stock_basic",
        "market_reference_count": universe_count,
        "market_coverage": 1.0,
        "direction_source": "fixture.sw_l2",
        "industry_coverage": 1.0,
        "calendar_source": "fixture.calendar",
        "generator": "build_capacity_manifest.py",
        "market_universe_count": universe_count,
        "directions": [
            {"id": direction, "member_count": 100}
            for direction in direction_ids
        ],
        "rank_trade_dates": rank_trade_dates,
        "rows": manifest_rows,
        "errors": [],
    }


def _new_high_manifest(
    *,
    report_date: str = DATE,
    as_of: str | None = None,
    with_data: bool = False,
    complete: bool = True,
) -> dict:
    as_of = as_of or report_date
    trade_days: list[str] = []
    cursor = date_type.fromisoformat(as_of)
    while len(trade_days) < 251:
        if cursor.weekday() < 5:
            trade_days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    trade_days.reverse()
    prev_as_of = trade_days[-2]
    if not complete:
        return {
            "schema": "rolling-new-high-structure-v1",
            "generator": "build_new_high_structure_manifest.py",
            "report_date": report_date,
            "as_of": as_of,
            "prev_as_of": None,
            "status": "failed",
            "complete": False,
            "basis": "rolling-adjusted-high",
            "windows": [60, 120, 250],
            "trade_dates": [],
            "daily_market_counts": {},
            "daily_market_coverage_min": 0.0,
            "market_count": 0,
            "market_reference_count": 0,
            "market_coverage": 0.0,
            "industry_coverage": 0.0,
            "counts": {},
            "sectors": [],
            "representatives": [],
            "current_codes": {},
            "previous_codes": {},
            "sources": {},
            "errors": ["行情或复权因子不完整"],
        }

    if not with_data:
        current_codes = {str(window): [] for window in (60, 120, 250)}
        previous_codes = {str(window): [] for window in (60, 120, 250)}
        counts = {
            str(window): {"current": 0, "previous": 0, "delta": 0}
            for window in (60, 120, 250)
        }
        sectors: list[dict] = []
        representatives: list[dict] = []
        overlap = 0
        retention = None
        turnover = None
        cr3 = 0.0
    else:
        current_codes = {
            "60": [f"00000{index}.SZ" for index in range(1, 6)],
            "120": [f"00000{index}.SZ" for index in range(1, 4)],
            "250": [f"00000{index}.SZ" for index in range(1, 3)],
        }
        previous_codes = {
            "60": ["000001.SZ", "000002.SZ", "000006.SZ", "000007.SZ"],
            "120": ["000001.SZ", "000006.SZ"],
            "250": ["000001.SZ"],
        }
        counts = {
            "60": {"current": 5, "previous": 4, "delta": 1},
            "120": {"current": 3, "previous": 2, "delta": 1},
            "250": {"current": 2, "previous": 1, "delta": 1},
        }
        sectors = [
            {"industry": "通信设备", "count": 2, "share_pct": 40.0},
            {"industry": "医疗服务", "count": 1, "share_pct": 20.0},
            {"industry": "半导体", "count": 1, "share_pct": 20.0},
            {"industry": "电力", "count": 1, "share_pct": 20.0},
        ]
        representative_meta = (
            ("000001.SZ", "代表一", "通信设备", [60, 120, 250]),
            ("000002.SZ", "代表二", "通信设备", [60, 120, 250]),
            ("000003.SZ", "代表三", "半导体", [60, 120]),
            ("000004.SZ", "代表四", "医疗服务", [60]),
            ("000005.SZ", "代表五", "电力", [60]),
        )
        representatives = [
            {
                "ts_code": code,
                "name": name,
                "industry": industry,
                "amount_yi": float(100 - index),
                "pct_chg": float(index),
                "windows": windows,
            }
            for index, (code, name, industry, windows) in enumerate(
                representative_meta,
                start=1,
            )
        ]
        overlap = 2
        retention = 50.0
        turnover = 60.0
        cr3 = 80.0

    return {
        "schema": "rolling-new-high-structure-v1",
        "generator": "build_new_high_structure_manifest.py",
        "report_date": report_date,
        "as_of": as_of,
        "prev_as_of": prev_as_of,
        "status": "complete",
        "complete": True,
        "basis": "rolling-adjusted-high",
        "windows": [60, 120, 250],
        "trade_dates": trade_days,
        "daily_market_counts": {day: 5_000 for day in trade_days},
        "daily_market_coverage_min": 1.0,
        "market_count": 5_000,
        "market_reference_count": 5_000,
        "market_coverage": 1.0,
        "industry_coverage": 1.0,
        "counts": counts,
        "sixty_day_overlap": overlap,
        "sixty_day_retention_pct": retention,
        "sixty_day_turnover_pct": turnover,
        "sector_cr3_pct": cr3,
        "sectors": sectors,
        "representatives": representatives,
        "current_codes": current_codes,
        "previous_codes": previous_codes,
        "sources": {
            "quote": "fixture.daily",
            "adj_factor": "fixture.adj_factor",
            "calendar": "fixture.calendar",
            "industry": "fixture.sw_l2+fixture.stock_basic",
        },
        "errors": [],
    }


def _index_intraday_manifest(
    *,
    report_date: str = DATE,
    status: str = "complete",
    keep_rows: int = 18,
) -> dict:
    indexes = (
        ("shanghai", "上证", 1, "000001", ""),
        ("shenzhen", "深成", 0, "399001", ""),
        ("chinext", "创业板", 0, "399006", ""),
        ("star50", "科创50", 1, "000688", ""),
        ("cni2000-proxy", "国证2000代理", 0, "399303", "中证2000近似代理"),
        ("average-price", "平均股价", 1, "880003", "通达信平均股价"),
    )
    periods = (("15m", 1, 400), ("30m", 2, 300), ("60m", 3, 240))
    rows: list[dict] = []
    for index_position, (index_id, name, market, code, note) in enumerate(indexes):
        for period_position, (period, category, count) in enumerate(periods):
            base = 1000.0 + index_position * 100 + period_position * 10
            rows.append(
                {
                    "index_id": index_id,
                    "index_name": name,
                    "tdx_market": market,
                    "tdx_code": code,
                    "proxy_note": note,
                    "period": period,
                    "category": category,
                    "requested_count": count,
                    "sample_count": count,
                    "last_bar_at": f"{report_date} 15:00",
                    "close": base + 5,
                    "ma5": base + 4,
                    "ma10": base + 6,
                    "ma20": base + 8,
                    "close_vs_ma5": "above",
                    "close_vs_ma10": "below",
                    "close_vs_ma20": "below",
                    "dif": -2.0,
                    "dea": -1.5,
                    "hist": -0.5,
                    "macd_axis": "below",
                    "bars_since_golden_cross": 12,
                    "bars_since_dead_cross": 4,
                    "hist_momentum": "contracting",
                    "swing_high": base + 20,
                    "swing_high_at": f"{report_date} 10:30",
                    "swing_low": base - 20,
                    "swing_low_at": f"{report_date} 14:00",
                    "bottom_divergence": False,
                    "bottom_divergence_points": [],
                    "source_node": "fixture:7709",
                }
            )
    if status == "failed":
        rows = []
    else:
        rows = rows[:keep_rows]
    complete = status == "complete"
    return {
        "schema": "index-intraday-structure-v1",
        "generator": "build_index_intraday_manifest.py",
        "report_date": report_date,
        "as_of": report_date,
        "generated_at": f"{report_date}T16:00:00+08:00",
        "status": status,
        "complete": complete,
        "source": "pytdx:get_index_bars",
        "index_count": 6,
        "periods": ["15m", "30m", "60m"],
        "expected_rows": 18,
        "row_count": len(rows),
        "rows": rows,
        "errors": [] if complete else ["fixture source gap"],
    }


def _fake_market_rows(count: int = 4_000) -> list[dict]:
    rows = [
        {
            "ts_code": f"{index:06d}.SZ",
            "amount": float(100_000 - index),
        }
        for index in range(1, count + 1)
    ]
    if count >= 2:
        rows[0]["amount"] = 100_000.0
        rows[1]["amount"] = 100_000.0
    return rows


def _fake_industry_map(count: int = 4_000) -> dict[str, dict]:
    mapping = {
        f"{index:06d}.SZ": {
            "name": f"股票{index}",
            "sw_l2": "其他",
        }
        for index in range(1, count + 1)
    }
    for index, direction in (
        (1, "通信设备"),
        (2, "通信设备"),
        (31, "半导体"),
        (32, "半导体"),
        (40, "电力"),
        (41, "电力"),
    ):
        code = f"{index:06d}.SZ"
        if code in mapping:
            mapping[code]["sw_l2"] = direction
    return mapping


class _FakeCapacityProvider:
    def __init__(
        self,
        *,
        quotes_by_date: dict[str, list[dict]],
        industry_map: dict[str, dict],
        trade_dates: tuple[str, ...] = CAPACITY_TRADE_DATES,
    ) -> None:
        self.quotes_by_date = quotes_by_date
        self.industry_map = industry_map
        self.trade_dates = trade_dates
        self.calls: list[tuple[str, str | None]] = []

    @staticmethod
    def _result(data, source: str):
        return SimpleNamespace(success=True, data=data, source=source, error="")

    def get_market_daily_quotes(self, trade_date: str):
        self.calls.append(("market", trade_date))
        return self._result(
            self.quotes_by_date.get(trade_date, []),
            f"fake.daily:{trade_date}",
        )

    def get_stock_sw_industry_map(self):
        self.calls.append(("industry", None))
        return self._result(self.industry_map, "fake.sw_l2")

    def get_trade_calendar(self, as_of: str):
        self.calls.append(("calendar", as_of))
        return self._result(
            [
                {
                    "cal_date": trade_date.replace("-", ""),
                    "is_open": "1",
                }
                for trade_date in self.trade_dates
            ],
            "fake.calendar",
        )


class _YearScopedCapacityProvider(_FakeCapacityProvider):
    """模拟生产 provider：每次只返回查询日期所在自然年的交易日历。"""

    def get_trade_calendar(self, as_of: str):
        self.calls.append(("calendar", as_of))
        year = as_of[:4]
        return self._result(
            [
                {
                    "cal_date": trade_date.replace("-", ""),
                    "is_open": "1",
                }
                for trade_date in self.trade_dates
                if trade_date.startswith(year)
            ],
            "fake.calendar",
        )


def _fake_capacity_provider(
    *,
    market_count: int = 4_000,
    industry_count: int = 4_000,
    incomplete_history_date: str | None = None,
) -> _FakeCapacityProvider:
    quotes_by_date: dict[str, list[dict]] = {}
    for trade_date in CAPACITY_TRADE_DATES:
        count = 3_999 if trade_date == incomplete_history_date else market_count
        rows = _fake_market_rows(count)
        if trade_date in CAPACITY_TRADE_DATES[:2] and count >= 31:
            rows[30]["amount"] = 1.0
        quotes_by_date[trade_date] = rows
    return _FakeCapacityProvider(
        quotes_by_date=quotes_by_date,
        industry_map=_fake_industry_map(industry_count),
    )


def _new_high_trade_dates(count: int = 251) -> tuple[str, ...]:
    end = date_type.fromisoformat(DATE)
    return tuple(
        (end - timedelta(days=offset)).isoformat()
        for offset in range(count - 1, -1, -1)
    )


def _synthetic_new_high_inputs(builder):
    trade_dates = _new_high_trade_dates()
    codes = tuple(f"00000{index}.SZ" for index in range(1, 8))
    amounts = {
        "000001.SZ": 700_000,
        "000002.SZ": 600_000,
        "000003.SZ": 800_000,
        "000004.SZ": 400_000,
        "000005.SZ": 900_000,
        "000006.SZ": 300_000,
        "000007.SZ": 500_000,
    }
    normalized_by_date: dict[str, dict[str, dict]] = {}
    for trade_date in trade_dates:
        quotes: list[dict] = []
        factors: list[dict] = []
        for code in codes:
            high = 10.0
            factor = 1.0
            if code in {"000001.SZ", "000007.SZ"} and trade_date == trade_dates[-80]:
                high = 12.0
            if code == "000002.SZ" and trade_date == trade_dates[-180]:
                high = 12.0
            if code == "000004.SZ" and trade_date in trade_dates[-2:]:
                high = 11.0
            if trade_date == DATE:
                if code in {
                    "000001.SZ",
                    "000002.SZ",
                    "000003.SZ",
                    "000007.SZ",
                }:
                    high = 11.0
                elif code == "000005.SZ":
                    # 未复权价格低于历史值，乘复权因子后才构成严格突破。
                    high = 6.0
                    factor = 2.0
                elif code == "000006.SZ":
                    high = 20.0
            quotes.append(
                {
                    "ts_code": code,
                    "high": high,
                    "amount": amounts[code] if trade_date == DATE else 10_000,
                    "pct_chg": float(int(code[5]) - 3),
                }
            )
            factors.append({"ts_code": code, "adj_factor": factor})
        normalized_by_date[trade_date] = builder._normalize_day(quotes, factors)

    industry_map = {
        "000001.SZ": {"name": "通信甲", "sw_l2": "通信设备"},
        "000002.SZ": {"name": "通信乙", "sw_l2": "通信设备"},
        "000003.SZ": {"name": "半导体甲", "sw_l2": "半导体"},
        "000004.SZ": {"name": "等高未突破", "sw_l2": "电子"},
        "000005.SZ": {"name": "复权突破", "sw_l2": "医疗服务"},
        "000006.SZ": {"name": "上市不足", "sw_l2": "次新股"},
        "000007.SZ": {"name": "电力甲", "sw_l2": "电力"},
    }
    listing_dates = {code: trade_dates[0] for code in codes}
    listing_dates["000006.SZ"] = trade_dates[-30]
    return trade_dates, normalized_by_date, industry_map, listing_dates


def _calculate_synthetic_new_high_manifest(builder) -> dict:
    trade_dates, normalized_by_date, industry_map, listing_dates = (
        _synthetic_new_high_inputs(builder)
    )
    return builder.calculate_structure(
        DATE,
        DATE,
        trade_dates,
        normalized_by_date,
        industry_map,
        listing_dates,
        quote_source="fake.daily",
        factor_source="fake.adj_factor",
        calendar_source="fake.calendar",
        industry_source="fake.sw_l2+fake.stock_basic",
    )


class _FakeNewHighBoundaryProvider:
    def __init__(
        self,
        *,
        calendar_count: int = 251,
        industry_count: int = 4_000,
        basic_count: int = 4_000,
    ) -> None:
        self.trade_dates = _new_high_trade_dates(calendar_count)
        self.industry_count = industry_count
        self.basic_count = basic_count
        self.calls: list[str] = []

    @staticmethod
    def _result(data, source: str):
        return SimpleNamespace(success=True, data=data, source=source, error="")

    def get_trade_calendar(self, as_of: str):
        self.calls.append("calendar")
        return self._result(
            [
                {"cal_date": day.replace("-", ""), "is_open": "1"}
                for day in self.trade_dates
                if day <= as_of
            ],
            "fake.calendar",
        )

    def get_stock_sw_industry_map(self):
        self.calls.append("industry")
        return self._result(
            _fake_industry_map(self.industry_count),
            "fake.sw_l2",
        )

    def get_stock_basic_list(self, as_of: str):
        self.calls.append("basic")
        return self._result(
            [
                {
                    "ts_code": f"{index:06d}.SZ",
                    "list_date": "20000101",
                }
                for index in range(1, self.basic_count + 1)
            ],
            "fake.stock_basic",
        )


def _load_assembler():
    spec = importlib.util.spec_from_file_location("daily_review_assembler_under_test", ASSEMBLER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclasses and postponed annotations resolve the defining module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_capacity_manifest_builder():
    spec = importlib.util.spec_from_file_location(
        "capacity_manifest_builder_under_test",
        CAPACITY_MANIFEST_BUILDER,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_new_high_manifest_builder():
    spec = importlib.util.spec_from_file_location(
        "new_high_manifest_builder_under_test",
        NEW_HIGH_MANIFEST_BUILDER,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def assembler():
    return _load_assembler()


@pytest.fixture(scope="module")
def capacity_manifest_builder():
    return _load_capacity_manifest_builder()


@pytest.fixture(scope="module")
def new_high_manifest_builder():
    return _load_new_high_manifest_builder()


def _exposure_section(
    *,
    date: str = DATE,
    mode: str = "shadow",
    tier: str = "neutral",
    market_status: str = "complete",
    market_as_of: str | None = None,
    market_breadth_state: str = "improving",
    market_volume_state: str = "weak",
    market_structure_state: str = "unconfirmed",
    cognition_source_status: str = "complete",
    cognition_availability: str = "active",
    cognition_status: str = "active",
    cognition_category: str = "sizing",
    cognition_as_of: str | None = None,
    teacher_status: str = "complete",
    teacher_as_of: str | None = None,
    teacher_date_field: str = "date",
    include_conditions: bool | None = None,
    include_decision_card: bool | None = None,
    portfolio_status: str | None = None,
    review_date: str | None = None,
    retry_review_date: str | None = None,
) -> str:
    tier_labels = {
        "defensive": "防守档",
        "cautious": "谨慎档",
        "neutral": "中性档",
        "constructive": "偏积极档",
        "undetermined": "不可判",
    }
    market_as_of = market_as_of or date
    teacher_as_of = teacher_as_of or date
    cognition_as_of = cognition_as_of or date
    portfolio_status = portfolio_status or (
        "unreconciled"
        if mode == "fallback" and tier == "cautious"
        else "not-read"
    )
    market_state_attrs = (
        f' data-market-breadth-state="{market_breadth_state}"'
        f' data-market-volume-state="{market_volume_state}"'
        f' data-market-structure-state="{market_structure_state}"'
        if mode == "fallback"
        else ""
    )
    market_metric_attrs = (
        ' data-market-turnover-yiyuan="21953.01"'
        if mode == "fallback" and tier == "cautious"
        else ""
    )
    if include_conditions is None:
        include_conditions = mode in {"shadow", "fallback"}
    if include_decision_card is None:
        include_decision_card = mode == "fallback" and tier == "cautious"
    report_day = date_type.fromisoformat(date)
    review_date = review_date or (report_day + timedelta(days=1)).isoformat()
    retry_review_date = retry_review_date or (
        report_day + timedelta(days=4)
    ).isoformat()
    market_label = "[事实]"
    cognition_label = (
        "[历史认知]"
        if cognition_source_status in {"complete", "conflicted"}
        else "[事实]"
    )
    teacher_label = (
        "[老师观点]"
        if teacher_status in {"complete", "conflicted"}
        else "[事实]"
    )
    market_evidence_id = (
        f"lookup:market:{market_as_of}"
        if market_status == "missing"
        else f"market_facts:{market_as_of}"
    )
    cognition_evidence_id = (
        f"lookup:trading_cognitions:{cognition_as_of}"
        if cognition_availability == "none"
        else "trading_cognitions:cog_a1b2c3d4"
    )
    teacher_evidence_id = (
        f"lookup:teacher_notes:{teacher_as_of}"
        if teacher_status == "missing"
        else "teacher_notes:301,302"
    )
    if mode == "fallback" and tier == "cautious":
        conditions = (
            """
  <p data-exposure-role="confirm-if" data-exposure-condition="full-close-upside-gate" data-turnover-floor-yiyuan="21953.01" data-index-universe-size="5" data-ma20-recovery-min="1" data-ma5-hold-min="3" data-limit-down-max="2" data-require-portfolio-reconciled="true">[判断] 上行门（六项全满足）：成交额 ≥ 21953.01 亿元、上涨家数占优、至少 1 个核心宽基收回 MA20、5 个观察指数中至少 3 个站上 MA5、跌停 ≤ 2、组合完成对账。</p>
  <p data-exposure-role="invalidate-if" data-exposure-condition="full-close-downside-gate" data-index-universe-size="5" data-ma5-break-min="3" data-limit-down-min="3">[判断] 下行门（任一成立）：上涨家数不多于下跌家数且跌停 ≥ 3，或 5 个观察指数中至少 3 个收盘低于 MA5。</p>"""
            if include_conditions
            else ""
        )
    else:
        conditions = (
            """
  <p data-exposure-role="confirm-if" data-exposure-condition="market-structure-holds">[判断] 上行门：次日指数结构与市场节点维持。</p>
  <p data-exposure-role="invalidate-if" data-exposure-condition="market-structure-weakens">[判断] 下行门：次日指数结构或市场节点转弱。</p>"""
            if include_conditions
            else ""
        )
    review_day = date_type.fromisoformat(review_date)
    retry_review_day = date_type.fromisoformat(retry_review_date)

    def _calendar_span(start: date_type, end: date_type) -> str:
        if end < start:
            return f"{end.isoformat()}:open"
        rows = []
        cursor = start
        while cursor <= end:
            status = "open" if cursor == end else "closed"
            rows.append(f"{cursor.isoformat()}:{status}")
            cursor += timedelta(days=1)
        return ",".join(rows)

    review_calendar_span = _calendar_span(
        report_day + timedelta(days=1),
        review_day,
    )
    retry_calendar_span = _calendar_span(
        review_day + timedelta(days=1),
        retry_review_day,
    )
    portfolio_evidence_id = (
        f"portfolio_reconciliation:{date}"
        if portfolio_status == "unreconciled"
        else f"lookup:portfolio:{date}"
    )
    portfolio_evidence = (
        f'<p data-exposure-evidence="portfolio" '
        f'data-evidence-id="{portfolio_evidence_id}" data-as-of="{date}" '
        f'data-evidence-boundary="仅作组合事实完整性校验，不映射仓位" '
        f'data-portfolio-evidence-status="unreconciled" '
        f'data-active-holdings="3" data-unlinked-holdings="3" '
        f'data-open-theses="3" data-linked-executions="0" '
        f'data-latest-broker-biz-date="{date}">'
        f"[事实] 对账留痕：3 条 active holdings 中 3 条未关联 thesis；"
        f"3 条 open thesis 截至 {date} 关联 0 条非作废券商成交；"
        f"券商事实层最新业务日为 {date}。</p>"
        if portfolio_status == "unreconciled"
        else (
            f'<p data-exposure-evidence="portfolio" '
            f'data-evidence-id="{portfolio_evidence_id}" data-as-of="{date}" '
            'data-evidence-boundary="仅作组合事实完整性校验，不映射仓位" '
            'data-portfolio-evidence-status="not-read">'
            "[事实] 对账留痕：本次未读取组合事实层。</p>"
        )
    )
    review_gap = (
        "3 条 active holdings 中 3 条未关联 thesis，"
        "3 条 open thesis 关联 0 条非作废券商成交；"
        f"券商事实至 {date}"
        if portfolio_status == "unreconciled"
        else "组合事实未读取"
    )
    decision_card = (
        f"""
  <p data-exposure-role="review-rule" data-review-date="{review_date}" data-retry-review-date="{retry_review_date}" data-calendar-status="complete" data-calendar-source="trade_calendar" data-calendar-as-of="{date}" data-calendar-span="{review_calendar_span}" data-retry-calendar-span="{retry_calendar_span}">[事实] 缺口/复核：{review_gap}；{review_date} 收盘复核，数据或对账未齐则顺延至 {retry_review_date}；盘中不判。</p>"""
        if include_decision_card
        else ""
    )
    detail = f"""
  <details class="evidence" data-as-of="{date}" data-items="4" data-evidence-kind="exposure-detail">
    <summary>仓位证据与对账留痕 · {date} · 4 项</summary>
    <div class="evidence-body">
      <p data-exposure-source="market" data-source-status="{market_status}" data-exposure-evidence="market" data-evidence-id="{market_evidence_id}" data-as-of="{market_as_of}" data-evidence-boundary="只用于报告日市场环境"{market_state_attrs}{market_metric_attrs}>{market_label} 当日量能与 market_node 状态。</p>
      <p data-exposure-source="cognition" data-source-status="{cognition_source_status}" data-cognition-availability="{cognition_availability}" data-cognition-status="{cognition_status}" data-cognition-category="{cognition_category}" data-exposure-evidence="cognition" data-evidence-id="{cognition_evidence_id}" data-as-of="{cognition_as_of}" data-evidence-boundary="适用条件成立且失效条件未触发">{cognition_label} 仓位纪律认知及其适用、失效边界。</p>
      <p data-exposure-source="teacher" data-source-status="{teacher_status}" data-teacher-date-field="{teacher_date_field}" data-exposure-evidence="teacher" data-evidence-id="{teacher_evidence_id}" data-as-of="{teacher_as_of}" data-evidence-boundary="仅作严格当日观点背景，不直接映射仓位">{teacher_label} 严格 teacher_notes.date 当日观点，不直接映射老师仓位话术。</p>
      {portfolio_evidence}
    </div>
  </details>"""
    if mode == "fallback" and tier == "cautious":
        claim_text = "结论：谨慎档（低置信）；单日修复不足，上行门全过前不升级。"
    elif mode == "fallback":
        claim_text = f"结论：{tier_labels[tier]}（低置信）；按收盘验证门复核。"
    elif mode == "shadow":
        claim_text = f"结论：{tier_labels[tier]}；按收盘验证门复核。"
    elif mode == "conflicted":
        claim_text = "结论：不可判；证据存在冲突。"
    else:
        claim_text = "结论：不可判；证据不足。"
    return f"""
<section class="blk" id="exposure" data-exposure-mode="{mode}" data-exposure-tier="{tier}" data-exposure-boundary="read-only-environment-rating">
  <h2>仓位环境与纪律参考（影子）</h2>
  <p id="claim-exposure" data-claim-kind="judgment" data-source="market+cognition+teacher" data-as-of="{date}">[判断] {claim_text}</p>
  {conditions}{decision_card}{detail}
</section>
"""


def _valid_chunks(date: str = DATE) -> dict[str, str]:
    return {
        "head": f"""
<header class="top">
  <h1>每日多 Agent 复盘</h1>
  <p>只读产物 · 北向禁用 · 指数口径 000001.SH + 399106.SZ</p>
</header>
<div class="tldr" id="tldr">
  <h2>速览</h2>
  <div class="kpis">
    <span>上涨 1</span><span>下跌 2</span><span>涨停 3</span>
    <span>跌停 4</span><span>成交 5</span><span>连板 6</span>
  </div>
  <p>今天变了什么：<a data-claim-ref="claim-market" href="#claim-market">市场裁决</a>。</p>
  <p>核心矛盾：<a data-claim-ref="claim-sector" href="#claim-sector">板块事实</a>。</p>
  <p>明天验证什么：观察确认与证伪条件。</p>
  <span data-test-slot="tldr"></span>
</div>
<section class="blk" id="factor" data-factor-mode="shadow">
  <h2>三位一体重点因子</h2>
  <p data-as-of="{date}" data-claim-kind="judgment" data-source="shadow_factor_review" id="claim-primary-factor">[判断] 主因子维持 market_node。</p>
  <ul>
    <li>[事实] 指数结构仍是第一变量。</li>
    <li>[判断] sector_rhythm 仅作辅助。</li>
    <li>[判断] style_regime 与 leader_signal 未升格。</li>
  </ul>
  <p class="note" data-factor-role="status">[事实] 状态：正式 factor-score 停在 0713；本日仅影子口径，不写库。</p>
  <details class="evidence" data-as-of="{date}" data-items="4" data-evidence-kind="factor-detail">
    <summary>四因子完整对账（4 项）</summary>
    <div class="evidence-body"><p>market_node、sector_rhythm、style_regime、leader_signal 完整证据卡。</p></div>
  </details>
</section>
""",
        "s0": f"""
<section class="blk" id="s0">
  <h2>⓪ 前日判分</h2>
  <p>[事实] 本日无新增判分。</p>
  <details class="evidence" data-evidence-kind="generic-test" data-as-of="{date}" data-items="2">
    <summary>判分原始证据（2 项）</summary>
    <div class="evidence-body">
      <p>判分原始序列。</p>
      <span data-test-slot="evidence-body"></span>
    </div>
  </details>
</section>
""",
        "s1": f"""
<section class="blk" id="s1">
  <h2>① 大盘</h2>
  <p id="claim-market" data-claim-kind="judgment" data-source="market_snapshot" data-as-of="{date}">[判断] 市场仍在等待确认。</p>
  <ul><li>[事实] 成交较前日缩量。</li><li>[事实] 指数分化。</li></ul>
  <p data-big-picture="verdict" data-as-of="{date}" data-reviewed-through="{date}">[判断] 大势仍需结合大类资产、外汇与掉期共同确认。</p>
  <p>[判断] confirm_if：放量修复；invalidate_if：继续缩量下跌。</p>
  <details class="evidence" data-as-of="{date}" data-evidence-kind="sector-labels"
           data-items="1">
    <summary>大盘原始证据（1 项）</summary>
    <div class="evidence-body">
      <p>六指数完整原始序列。</p>
      <table data-cross-asset-context="v1" data-as-of="{date}" data-reviewed-through="{date}" data-source-status="partial">
        <thead><tr><th>资产</th><th>事实</th></tr></thead>
        <tbody>
          <tr data-asset-class="global-equity" data-instrument="标普500"
              data-source="test:global-equity"
              data-date-kind="source-date" data-source-date="{date}"
              data-observed-at="{date} 07:00:00" data-status="ok"
              data-primary-value="-0.14%">
            <td>标普500</td><td>[事实] {date} -0.14%。</td>
          </tr>
          <tr data-asset-class="volatility" data-instrument="VIX"
              data-source="test:volatility"
              data-date-kind="source-date" data-source-date="{date}"
              data-observed-at="{date} 07:00:00" data-status="ok"
              data-primary-value="18.70">
            <td>VIX</td><td>[事实] {date} 18.70。</td>
          </tr>
          <tr data-asset-class="commodity" data-instrument="COMEX铜"
              data-source="test:commodity"
              data-date-kind="fetch-only" data-source-date=""
              data-observed-at="{date} 07:00:00" data-status="latest_available"
              data-primary-value="-0.15%">
            <td>COMEX铜</td><td>[事实] -0.15%，仅有抓取快照，源交易日缺失。</td>
          </tr>
          <tr data-asset-class="china-risk" data-instrument="A50期指"
              data-source="test:china-risk"
              data-date-kind="fetch-only" data-source-date=""
              data-observed-at="{date} 07:00:00" data-status="latest_available"
              data-primary-value="-0.60%">
            <td>A50期指</td><td>[事实] -0.60%，仅有抓取快照，源交易日缺失。</td>
          </tr>
          <tr data-asset-class="rates" data-instrument="美债10Y"
              data-source="test:rates"
              data-date-kind="source-date" data-source-date="{date}"
              data-observed-at="{date} 07:00:00" data-status="ok"
              data-primary-value="4.71%">
            <td>美债10Y</td><td>[事实] {date} 4.71%。</td>
          </tr>
        </tbody>
      </table>
      <table data-rmb-fx-observation="v1" data-as-of="{date}" data-reviewed-through="{date}" data-source-status="complete">
        <thead><tr><th>观察项</th><th>报价事实</th></tr></thead>
        <tbody>
          <tr data-fx-instrument="spot" data-pair="USD/CNY" data-status="ok"
              data-source-date="{date}" data-source="chinamoney:rfx-sp-quot"
              data-source-url="https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/rfx-sp-quot.json"
              data-observed-at="{date} 20:03:59"
              data-fetched-at="{date}T20:04:03.309010"
              data-price-kind="computed_bid_ask_mid"
              data-bid="6.7720" data-ask="6.7725" data-mid="6.77225">
            <td>USD/CNY 在岸即期</td><td>[事实] {date} 中国货币网：买 6.7720 / 卖 6.7725 / 算术中值 6.77225。</td>
          </tr>
          <tr data-fx-instrument="c-swap-1y" data-pair="USD/CNY" data-status="ok"
              data-source-date="{date}" data-source="chinamoney:fx-c-swap-fixing"
              data-source-url="https://www.chinamoney.org.cn/r/cms/www/chinamoney/data/fx/fx-c-sw-curv-USD.CNY.json"
              data-observed-at="{date} 16:30:00"
              data-fetched-at="{date}T20:04:05.489285"
              data-price-kind="c_swap_fixing" data-tenor="1Y"
              data-swap-point-pips="-1859.59" data-forward-rate="6.5881"
              data-quote-source="报价数据">
            <td>USD/CNY 1Y C-Swap</td><td>[事实] {date} 中国货币网报价数据定盘：-1859.59 Pips / 全价 6.5881。</td>
          </tr>
        </tbody>
      </table>
      <span data-test-slot="appendix"></span>
    </div>
  </details>
</section>
""",
        "s2": f"""
<section class="blk" id="s2">
  <h2>② 板块</h2>
  <p id="claim-sector" data-claim-kind="fact" data-source="sector_flow" data-as-of="{date}">[事实] 主线资金与价格出现分歧。</p>
  <p>[判断] 本节只保留一条归属结论。</p>
  {_sector_concentration_verdict(date=date)}
  {_sector_labels_verdict(date=date)}
  {_sector_state("sector-concentration", date=date)}
  <details class="evidence" data-as-of="{date}" data-items="1">
    <summary>板块趋势标签（1 项）</summary>
    <div class="evidence-body">{_sector_labels_state(date=date)}</div>
  </details>
  {_sector_state("rising-recognition", date=date)}
  {_sector_state("falling-recognition", date=date)}
</section>
""",
        "s456": f"""
<section class="blk" id="s3">
  <h2>③ 情绪</h2>
  <p>[事实] 梯队变化有限。</p>
  <details class="evidence" data-as-of="{date}" data-items="2">
    <summary>异动监管与断板股反馈（2 项）</summary>
    <div class="evidence-body">
      {_shock_feedback_state(date=date)}
      {_board_break_feedback_state(date=date)}
    </div>
  </details>
</section>
<section class="blk" id="s4">
  <h2>④ 风格</h2>
  <p>[判断] 风格暂未切换。</p>
  {_style_board_break_feedback_state(date=date)}
</section>
<section class="blk" id="s5">
  <h2>⑤ 龙头</h2>
  <p>[事实] 本日无新增龙头。</p>
  {_capacity_no_data(date=date)}
  {_new_high_structure_verdict(date=date)}
  {_new_high_structure_state(date=date)}
</section>
<section class="blk" id="s6">
  <h2>⑥ 节点</h2>
  {_event_window_verdict(date=date)}
  {_event_window_state(date=date)}
</section>
""",
        "s7t": f"""
<section class="blk" id="s7">
  <h2>⑦ 持仓</h2>
  <p>[事实] active 持仓无变化；失效条件待补。</p>
</section>
<section class="blk" id="teachers">
  <h2>老师观点</h2>
  <p>[事实] 本日无新增。</p>
</section>
<section class="blk" id="industry">
  <h2>行业信息</h2>
  <p>[事实] 本日无改变判断的事项。</p>
</section>
<section class="blk" id="cognition">
  <h2>认知对照</h2>
  <p>[事实] 本日无新增或证伪认知。</p>
</section>
{_exposure_section(date=date)}
""",
        "proj": """
<section class="blk" id="proj">
  <h2>次日推演</h2>
  <p>[判断] 场景一：确认、证伪、优先级。</p>
</section>
""",
        "s8ops": """
<section class="blk" id="s8">
  <h2>⑧ 次日计划</h2>
  <ol><li>[判断] 验证点一</li><li>[判断] 验证点二</li><li>[判断] 验证点三</li></ol>
</section>
<section class="blk" id="ops">
  <h2>数据缺口</h2>
  <p>[事实] 仅列会改变结论可信度的缺口。</p>
  <p>[事实] 大类资产数据不完整：部分线索只有抓取时间，源交易日缺失。</p>
  <span data-test-slot="visible"></span>
</section>
<footer><p>只读边界；[事实]/[判断] 分层；北向禁用；000001.SH + 399106.SZ。</p></footer>
""",
    }


def _write_chunks(directory: Path, date: str = DATE) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for chunk, body in _valid_chunks(date).items():
        path = directory / f"b{date}_{chunk}.html"
        path.write_text(body, encoding="utf-8")
        paths[chunk] = path
    _write_capacity_manifest(directory, date=date)
    _write_new_high_manifest(directory, date=date)
    _write_index_intraday_manifest(directory, date=date)
    return paths


def _write_capacity_manifest(
    directory: Path,
    *,
    date: str = DATE,
    payload: dict | None = None,
    name: str | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or f"capacity_{date}.json")
    path.write_text(
        json.dumps(
            payload if payload is not None else _capacity_manifest(report_date=date),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_new_high_manifest(
    directory: Path,
    *,
    date: str = DATE,
    payload: dict | None = None,
    name: str | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or f"new_high_{date}.json")
    path.write_text(
        json.dumps(
            payload if payload is not None else _new_high_manifest(report_date=date),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_index_intraday_manifest(
    directory: Path,
    *,
    date: str = DATE,
    payload: dict | None = None,
    name: str | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or f"index_intraday_{date}.json")
    path.write_text(
        json.dumps(
            payload if payload is not None else _index_intraday_manifest(report_date=date),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _render_valid(assembler, tmp_path: Path, date: str = DATE) -> tuple[str, dict[str, Path]]:
    paths = _write_chunks(tmp_path, date)
    return assembler.render_report(
        tmp_path,
        date,
        include_legacy_sections=True,
    ), paths


def test_user_templates_are_injected_without_new_sections(assembler, tmp_path):
    _write_chunks(tmp_path)
    html = assembler.render_report(tmp_path, DATE)
    assert html.count('data-review-template="sector"') == 1
    assert html.count('data-review-template="relay"') == 1
    assert html.index('data-review-template="sector"') < html.index('id="s3"')
    assert html.index('data-review-template="relay"') < html.index('id="s6"')
    assembler.validate_report(html)


def test_user_templates_reject_chunk_injection(assembler, tmp_path):
    paths = _write_chunks(tmp_path)
    paths["s2"].write_text(paths["s2"].read_text().replace(
        '</section>', '<div data-review-template="sector">伪造内容</div></section>'))
    with pytest.raises(assembler.ReportValidationError, match="教学模板"):
        assembler.render_report(tmp_path, DATE)


def test_delivery_reminder_injected_once_in_s6_and_tldr(assembler, tmp_path):
    _write_chunks(tmp_path)
    window = dict(report_date=DATE, status="complete", nominal_date="2026-07-17",
                  delivery_date="2026-07-17", remaining_open_days=1, near=True,
                  contract_month="2607")
    html = assembler.render_report(tmp_path, DATE, delivery_window=window)
    assert html.count('data-index-futures-delivery="v1"') == 1
    assert html.count('data-index-futures-delivery-brief="v1"') == 1
    assert 'data-index-futures-delivery="v1"' in re.search(r'<section\b[^>]*id="s6".*?</section>', html, re.S).group()
    assert html.index('data-index-futures-delivery-brief') < html.index('id="factor"')
    assembler.validate_report(html)


def test_delivery_module_cannot_be_handwritten_by_chunk(assembler, tmp_path):
    paths = _write_chunks(tmp_path)
    with paths["s456"].open("a") as stream:
        stream.write('<p data-index-futures-delivery="v1">假交割日</p>')
    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.render_report(tmp_path, DATE)
    assert caught.value.code == "duplicate_index_futures_delivery"


def _emotion_leader_report(date: str = DATE, *, status: str = "partial") -> dict:
    active = [
        {
            "code": "600664.SH",
            "name": "哈药股份",
            "board_type": "10cm",
            "wave_label": "多波",
            "metric_status": "ok",
            "industry": "化学制药",
            "max_gain_pct": 170.26,
            "interval_gain_pct": 170.26,
            "distance_from_peak_pct": 0.0,
            "launch_date": "2026-07-10",
            "max_height": 5,
            "current_state": "涨停",
            "today_pct_chg": 7.2,
        }
    ]
    return {
        "date": date,
        "status": status,
        "active": active,
        "archived": [],
        "summary": {
            "active_count": 1,
            "archived_count": 0,
            "today_limit_up_count": 1,
            "new_peak_count": 1,
        },
        "coverage": {"expected_open_days": 64, "loaded_limit_days": 63},
        "refresh": {"mode": "incremental", "metric_refresh_count": 1},
        "source_errors": ["历史涨停事实缺 1 个开放日"] if status == "partial" else [],
        "promoted_today": [{"name": "哈药股份"}],
        "new_candidates": [{"name": "北京文化"}],
        "height_breakthrough": {
            "status": "triggered",
            "source_status": "complete",
            "as_of": date,
            "lookback_open_days": 20,
            "previous_window_start": "2026-06-18",
            "previous_window_end": "2026-07-15",
            "current_max_height": 5,
            "previous_max_height": 4,
            "leaders": [{
                "code": "600664.SH",
                "name": "哈药股份",
                "launch_date": "2026-07-10",
                "launch_method": "limit_chain",
                "current_height": 5,
            }],
        },
    }


def _write_emotion_height_history(
    directory: Path,
    *,
    report_date: str = DATE,
    missing_index: int | None = None,
) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    dates: list[str] = []
    cursor = date_type.fromisoformat(report_date)
    while len(dates) < 20:
        if cursor.weekday() < 5:
            dates.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    dates.reverse()
    for index, source_date in enumerate(dates[:-1]):
        if index == missing_index:
            continue
        height = 0 if index == 4 else 2 + index % 7
        payload = {
            "date": source_date,
            "height_breakthrough": {
                "status": "none",
                "source_status": "complete",
                "as_of": source_date,
                "lookback_open_days": 20,
                "current_max_height": height,
                "previous_max_height": 10,
            },
        }
        (directory / f"{source_date}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return dates


def _replace_once(html: str, old: str, new: str) -> str:
    assert html.count(old) == 1, old
    return html.replace(old, new, 1)


def _extract_section(html: str, anchor: str) -> tuple[str, str]:
    anchor_id = html.index(f'id="{anchor}"')
    start = html.rfind("<section", 0, anchor_id)
    end = html.index("</section>", anchor_id) + len("</section>")
    assert start >= 0 and end > start
    return html[start:end], html[:start] + html[end:]


def _visible(html: str, fragment: str) -> str:
    marker = '<span data-test-slot="visible"></span>'
    return _replace_once(html, marker, f"{fragment}{marker}")


def _tldr(html: str, fragment: str) -> str:
    marker = '<span data-test-slot="tldr"></span>'
    return _replace_once(html, marker, f"{fragment}{marker}")


def _appendix(html: str, fragment: str) -> str:
    marker = '<span data-test-slot="appendix"></span>'
    return _replace_once(html, marker, f"{fragment}{marker}")


def _unscoped(html: str, fragment: str) -> str:
    return _replace_once(html, "    </article>", f"{fragment}    </article>")


def _table(rows: int, prefix: str = "行") -> str:
    assert rows >= 1
    body = [f"<tr><th>{prefix}0</th></tr>"]
    body.extend(f"<tr><td>{prefix}{i}</td></tr>" for i in range(1, rows))
    return f"<table>{''.join(body)}</table>"


def _capacity_health(html: str, fragment: str) -> str:
    marker = _capacity_no_data()
    return _replace_once(html, marker, fragment)


def _new_high_structure(html: str, fragment: str) -> str:
    return _replace_once(html, _new_high_structure_state(), fragment)


def _sector_contract(html: str, contract: str, fragment: str) -> str:
    marker = _sector_state(contract)
    return _replace_once(html, marker, fragment)


def _sector_labels_contract(html: str, fragment: str) -> str:
    return _replace_once(html, _sector_labels_state(), fragment)


def _event_window(html: str, fragment: str) -> str:
    return _replace_once(html, _event_window_state(), fragment)


def _capacity_ops_notice(html: str) -> str:
    return _visible(html, "<p>[事实] 容量排名数据不完整。</p>")


def _new_high_ops_notice(
    html: str,
    *,
    hidden: bool = False,
    css_hidden: bool = False,
) -> str:
    hidden_attr = " hidden" if hidden else ""
    class_attr = ' class="toc"' if css_hidden else ""
    return _visible(
        html,
        f"<p{hidden_attr}{class_attr}>[事实] 滚动新高结构数据不完整。</p>",
    )


def _sector_ops_notice(
    html: str,
    contract: str,
    *,
    hidden: bool = False,
    css_hidden: bool = False,
) -> str:
    markers = {
        "sector-concentration": "板块集中度数据不完整",
        "sector-labels": "板块趋势标签数据不完整",
        "rising-recognition": "主升辨识度矩阵数据不完整",
        "falling-recognition": "主跌辨识度矩阵数据不完整",
    }
    hidden_attr = " hidden" if hidden else ""
    class_attr = ' class="toc"' if css_hidden else ""
    return _visible(
        html,
        f"<p{hidden_attr}{class_attr}>[事实] {markers[contract]}。</p>",
    )


def _event_ops_notice(
    html: str,
    *,
    hidden: bool = False,
    css_hidden: bool = False,
) -> str:
    hidden_attr = " hidden" if hidden else ""
    class_attr = ' class="toc"' if css_hidden else ""
    return _visible(
        html,
        f"<p{hidden_attr}{class_attr}>[事实] 未来7个自然日事件窗数据不完整。</p>",
    )


def _capacity_row(
    *,
    name: str = "容量标的",
    code: str = "000001.SZ",
    direction: str = "电子",
    tier: str = "core",
    market_rank: int = 20,
    direction_rank: int = 1,
    top50_days: int = 0,
) -> str:
    return (
        f'<tr data-code="{code}" data-direction="{direction}" '
        f'data-tier="{tier}" '
        f'data-market-rank="{market_rank}" '
        f'data-direction-rank="{direction_rank}" '
        f'data-top50-days="{top50_days}">'
        f"<td>{code}</td><td>{name}</td><td>{direction}</td><td>{tier}</td>"
        f"<td>{market_rank}</td><td>{direction_rank}</td><td>{top50_days}</td></tr>"
    )


def _capacity_table(
    *rows: str,
    date: str = DATE,
    source_status: str = "complete",
    universe_count: int | str = 5_000,
    rank_source: str = "daily.amount",
) -> str:
    return (
        '<h3>中军健康度</h3><table data-capacity-health="v1" '
        f'data-as-of="{date}" data-source-status="{source_status}" '
        f'data-universe-count="{universe_count}" data-rank-source="{rank_source}">'
        "<thead><tr><th>代码</th><th>股票</th><th>方向</th><th>容量层级</th>"
        "<th>市场排名</th><th>方向排名</th><th>近5日Top50次数</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _new_high_structure_row(
    *,
    label: str = "全市场滚动新高结构",
    current_counts: str = "44 / 25 / 19",
    prev_counts: str = "71 / 38 / 27",
) -> str:
    return (
        f"<tr><td>{label}</td><td>{current_counts}</td>"
        f"<td>{prev_counts}</td></tr>"
    )


def _new_high_structure_table(
    *rows: str,
    date: str = DATE,
    prev_date: str = "2026-07-15",
    source_status: str = "complete",
    market_count: int | str = 5_000,
    current_60: int | str = 44,
    current_120: int | str = 25,
    current_250: int | str = 19,
    prev_60: int | str = 71,
    prev_120: int | str = 38,
    prev_250: int | str = 27,
    basis: str = "rolling-adjusted-high",
    include_header: bool = True,
) -> str:
    header = (
        "<thead><tr><th>口径</th><th>当日 60 / 120 / 250 日</th>"
        "<th>前一交易日 60 / 120 / 250 日</th></tr></thead>"
        if include_header
        else ""
    )
    return (
        f'<table data-new-high-structure="v1" data-as-of="{date}" '
        f'data-prev-as-of="{prev_date}" '
        f'data-source-status="{source_status}" '
        f'data-market-count="{market_count}" '
        f'data-current-60-count="{current_60}" '
        f'data-current-120-count="{current_120}" '
        f'data-current-250-count="{current_250}" '
        f'data-prev-60-count="{prev_60}" '
        f'data-prev-120-count="{prev_120}" '
        f'data-prev-250-count="{prev_250}" '
        f'data-basis="{basis}">'
        f"{header}<tbody>{''.join(rows)}</tbody></table>"
    )


def _new_high_manifest_table(**overrides) -> str:
    options = {
        "market_count": 5_000,
        "current_60": 5,
        "current_120": 3,
        "current_250": 2,
        "prev_60": 4,
        "prev_120": 2,
        "prev_250": 1,
    }
    options.update(overrides)
    return _new_high_structure_table(
        _new_high_structure_row(
            label=(
                "行业 Top3：通信设备 / 医疗服务 / 半导体；CR3 80.0%；"
                "重合 2；延续率 50.00%；换手率 60.00%；"
                "代表票：代表一、代表二、代表三、代表四、代表五"
            ),
            current_counts="5 / 3 / 2",
            prev_counts="4 / 2 / 1",
        ),
        **options,
    )


def _with_complete_new_high_manifest_contract(html: str, table: str) -> str:
    html = _replace_once(
        html,
        _new_high_structure_verdict(),
        _new_high_structure_verdict(
            text="[判断] 60/120/250 日滚动新高为 5/3/2，广度待确认。"
        ),
    )
    return _new_high_structure(html, table)


def _sector_concentration_table(
    *rows: str,
    date: str = DATE,
    source_status: str = "complete",
) -> str:
    return (
        f'<table data-sector-concentration="v1" data-as-of="{date}" '
        f'data-source-status="{source_status}">'
        "<thead><tr><th>方向</th><th>成交占比</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _concentration_row(direction: str = "电子", share: str = "12.30") -> str:
    return (
        f'<tr data-direction="{direction}" data-market-share="{share}">'
        f"<td>{direction}</td><td>{share}%</td></tr>"
    )


def _sector_labels_table(
    *rows: str,
    date: str = DATE,
    source_status: str = "complete",
    total_l2: int = 124,
    missing_l2: int = 0,
    half_year_count: int = 0,
    year_count: int = 0,
    resonance_count: int = 0,
    year_resonance_count: int = 0,
    half_year_insufficient: int = 0,
    year_insufficient: int = 0,
    resonance_insufficient: int = 0,
    half_year_window: int = 144,
    year_window: int = 233,
    resonance_lookback: int = 10,
    resonance_breakout_window: int = 20,
) -> str:
    return (
        f'<table data-sector-labels="v1" data-as-of="{date}" '
        f'data-source-status="{source_status}" data-total-l2="{total_l2}" '
        f'data-missing-l2-count="{missing_l2}" '
        f'data-half-year-count="{half_year_count}" '
        f'data-year-count="{year_count}" '
        f'data-resonance-count="{resonance_count}" '
        f'data-year-resonance-count="{year_resonance_count}" '
        f'data-half-year-insufficient-count="{half_year_insufficient}" '
        f'data-year-insufficient-count="{year_insufficient}" '
        f'data-resonance-insufficient-count="{resonance_insufficient}" '
        f'data-half-year-window="{half_year_window}" '
        f'data-year-window="{year_window}" '
        f'data-resonance-lookback="{resonance_lookback}" '
        f'data-resonance-breakout-window="{resonance_breakout_window}">'
        "<thead><tr><th>板块</th><th>每日标签</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _sector_labels_row(
    *,
    code: str = "801156.SI",
    name: str = "医疗服务",
    above_half_year: bool = True,
    above_year: bool = True,
    recent_resonance: bool = True,
    last_resonance_date: str | None = "2026-07-15",
) -> str:
    tags: list[str] = []
    if above_half_year:
        tags.append("半年线上 [事实]")
    if above_year:
        tags.append("年线上 [事实]")
    if recent_resonance:
        tags.append(f"最近共振 {last_resonance_date} [判断]")
    date_attr = (
        f' data-last-resonance-date="{last_resonance_date}"'
        if last_resonance_date is not None
        else ""
    )
    return (
        f'<tr data-code="{code}" '
        f'data-above-half-year-ma="{str(above_half_year).lower()}" '
        f'data-above-year-ma="{str(above_year).lower()}" '
        f'data-recent-resonance="{str(recent_resonance).lower()}"'
        f"{date_attr}><td>{code} {name}</td><td>{' / '.join(tags)}</td></tr>"
    )


def _rising_recognition_table(
    *rows: str,
    date: str = DATE,
    source_status: str = "complete",
) -> str:
    return (
        f'<table data-rising-recognition="v1" data-as-of="{date}" '
        f'data-source-status="{source_status}">'
        "<thead><tr><th>主升方向</th><th>辨识度个股</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _recognition_row(
    *,
    direction: str = "电子",
    code: str = "000001.SZ",
    name: str = "辨识度标的",
) -> str:
    return (
        f'<tr data-direction="{direction}" data-code="{code}">'
        f"<td>{direction}</td><td>{code} {name}</td></tr>"
    )


def _falling_recognition_table(*rows: str, date: str = DATE) -> str:
    return (
        f'<table data-falling-recognition="v1" data-as-of="{date}" '
        'data-source-status="complete">'
        "<thead><tr><th>主跌方向</th><th>辨识度个股</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _event_window_table(
    *rows: str,
    date: str = DATE,
    source_status: str = "complete",
) -> str:
    report_day = date_type.fromisoformat(date)
    window_start = (report_day + timedelta(days=1)).isoformat()
    window_end = (report_day + timedelta(days=7)).isoformat()
    return (
        f'<table data-event-window="v1" data-as-of="{date}" '
        f'data-source-status="{source_status}" data-window-start="{window_start}" '
        f'data-window-end="{window_end}">'
        "<thead><tr><th>日期</th><th>事件</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _event_row(
    event_date: str,
    event: str = "窗口事件",
    market_status: str = "open",
) -> str:
    return (
        f'<tr data-event-date="{event_date}" data-market-status="{market_status}">'
        f"<td>{event_date}</td>"
        f"<td>{event}</td></tr>"
    )


def _event_rows(*, date: str = DATE) -> tuple[str, ...]:
    report_day = date_type.fromisoformat(date)
    return tuple(
        _event_row(
            (report_day + timedelta(days=offset)).isoformat(),
            event="交易日观察" if offset <= 1 or offset >= 4 else "周末事件观察",
            market_status="open" if offset <= 1 or offset >= 4 else "closed",
        )
        for offset in range(1, 8)
    )


def _assert_report_error(
    assembler,
    html: str,
    expected_code: str | None = None,
    *,
    capacity_manifest: dict | None = None,
    new_high_manifest: dict | None = None,
    index_intraday_manifest: dict | None = None,
    exposure_context=None,
):
    exposure_context = exposure_context or _exposure_context()
    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.validate_report(
            html,
            capacity_manifest=capacity_manifest,
            new_high_manifest=new_high_manifest,
            index_intraday_manifest=index_intraday_manifest,
            exposure_context=exposure_context,
        )
    error = caught.value
    assert getattr(error, "code", None)
    if expected_code:
        assert error.code == expected_code
    assert hasattr(error, "section")
    assert hasattr(error, "metrics")
    return error


def test_render_validate_and_write_valid_compact_report(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    assert assembler.REQUIRED_ANCHORS == ANCHORS
    assert tuple(anchor for anchor, _ in assembler.NAV) == ANCHORS
    assert 'data-report-schema="compact-v2"' in html
    assert f'data-report-date="{DATE}"' in html
    assert "只读" in html
    assert "北向禁用" in html
    assert "000001.SH + 399106.SZ" in html
    assert "[事实]" in html and "[判断]" in html
    for anchor in ANCHORS:
        assert html.count(f'id="{anchor}"') == 1

    positions = [html.index(f'id="{anchor}"') for anchor in ANCHORS]
    assert positions == sorted(positions)
    assert html.index('id="tldr"') < html.index('id="factor"') < html.index('id="s0"')
    assert (
        html.index('id="cognition"')
        < html.index('id="exposure"')
        < html.index('id="proj"')
        < html.index('id="s8"')
    )
    for aria_label in ("章节导航", "移动章节导航"):
        match = re.search(
            rf'<nav aria-label="{aria_label}"[^>]*>(.*?)</nav>',
            html,
            re.DOTALL,
        )
        assert match
        assert tuple(re.findall(r'href="#([^"]+)"', match.group(1))) == ANCHORS

    metrics = assembler.validate_report(html)
    assert type(metrics).__name__ == "ReportMetrics"
    assert metrics.tldr_chars <= 500
    assert metrics.visible_chars <= assembler.VISIBLE_CHAR_LIMIT
    assert metrics.visible_tables <= 12
    assert metrics.visible_rows <= 80
    assert metrics.appendix_chars <= 40_000
    assert metrics.appendix_tables <= 60
    assert metrics.appendix_rows <= 400

    output = tmp_path / "nested" / "compact.html"
    written = assembler.write_report(
        html,
        output,
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=_new_high_manifest(),
        index_intraday_manifest=_index_intraday_manifest(),
    )
    assert isinstance(written, Path)
    assert written == output
    assert output.read_text(encoding="utf-8") == html
    assert output.stat().st_mode & 0o777 == 0o644


def test_current_report_omits_exposure_and_projection_everywhere(
    assembler, tmp_path
):
    chunk_dir = tmp_path / "chunks"
    paths = _write_chunks(chunk_dir)
    paths["proj"].unlink()

    html = assembler.render_report(chunk_dir, DATE)
    metrics = assembler.validate_report(html)

    assert f'data-report-layout="{assembler.CURRENT_REPORT_LAYOUT}"' in html
    assert 'data-report-chunk="proj"' not in html
    assert 'id="exposure"' not in html
    assert 'href="#exposure"' not in html
    assert 'id="proj"' not in html
    assert 'href="#proj"' not in html
    assert "仓位环境与纪律参考" not in html
    assert "🔭 次日推演" not in html
    assert 'id="s8"' in html
    for anchor in assembler.CURRENT_REQUIRED_ANCHORS:
        assert html.count(f'id="{anchor}"') == 1
        assert anchor in metrics.sections


def test_index_intraday_structure_is_auto_injected_and_matches_sidecar(
    assembler, tmp_path
):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = _index_intraday_manifest()

    html = assembler.render_report(chunk_dir, DATE)
    metrics = assembler.validate_report(
        html,
        index_intraday_manifest=manifest,
    )

    assert html.count('data-index-intraday-structure="v1"') == 1
    assert html.count('data-index-id="') == 18
    assert "15/30/60 分钟站上各自 MA5" in html
    assert metrics.evidence_rows <= assembler.EVIDENCE_ROW_LIMIT


def test_index_intraday_partial_keeps_valid_rows_and_registers_ops(
    assembler, tmp_path
):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = _index_intraday_manifest(status="partial", keep_rows=17)
    _write_index_intraday_manifest(chunk_dir, payload=manifest)

    html = assembler.render_report(chunk_dir, DATE)
    assembler.validate_report(html, index_intraday_manifest=manifest)

    assert 'data-source-status="partial"' in html
    assert html.count('data-index-id="') == 17
    assert assembler.INDEX_INTRADAY_OPS_MARKER in _extract_section(html, "ops")[0]


def test_index_intraday_failed_uses_missing_data_and_registers_ops(
    assembler, tmp_path
):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = _index_intraday_manifest(status="failed", keep_rows=0)
    _write_index_intraday_manifest(chunk_dir, payload=manifest)

    html = assembler.render_report(chunk_dir, DATE)
    assembler.validate_report(html, index_intraday_manifest=manifest)

    assert 'data-index-intraday-structure="missing-data"' in html
    assert assembler.INDEX_INTRADAY_MISSING_TEXT in html
    assert assembler.INDEX_INTRADAY_OPS_MARKER in _extract_section(html, "ops")[0]


def test_index_intraday_manifest_rejects_html_tampering(assembler, tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = _index_intraday_manifest()
    html = assembler.render_report(chunk_dir, DATE)
    invalid = _replace_once(html, 'data-close="1005"', 'data-close="9999"')

    _assert_report_error(
        assembler,
        invalid,
        "index_intraday_manifest_mismatch",
        index_intraday_manifest=manifest,
    )


@pytest.mark.parametrize(
    ("old", "new"),
    (
        ("<strong>1005.00</strong>", "<strong>9999.00</strong>"),
        ("金12 / 死4", "金999 / 死4"),
    ),
)
def test_index_intraday_manifest_rejects_visible_cell_tampering(
    assembler, tmp_path, old, new
):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = _index_intraday_manifest()
    html = assembler.render_report(chunk_dir, DATE)
    assert old in html
    invalid = html.replace(old, new, 1)

    _assert_report_error(
        assembler,
        invalid,
        "index_intraday_manifest_mismatch",
        index_intraday_manifest=manifest,
    )


@pytest.mark.parametrize("mode", ("deleted", "duplicated"))
def test_index_intraday_verdict_must_be_one_visible_sentence(
    assembler, tmp_path, mode
):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = _index_intraday_manifest()
    html = assembler.render_report(chunk_dir, DATE)
    pattern = re.compile(
        r'<p class="sub" data-index-intraday-verdict="v1">.*?</p>',
        re.DOTALL,
    )
    match = pattern.search(html)
    assert match is not None
    replacement = "" if mode == "deleted" else match.group(0) * 2
    invalid = html[: match.start()] + replacement + html[match.end() :]

    _assert_report_error(
        assembler,
        invalid,
        "invalid_index_intraday_structure",
        index_intraday_manifest=manifest,
    )


@pytest.mark.parametrize(
    "mutate",
    (
        lambda row: row.update(close=900.0, close_vs_ma5="above"),
        lambda row: row.update(swing_high_at="2099-01-01 15:00"),
    ),
)
def test_index_intraday_manifest_rejects_semantic_contradictions(
    assembler, tmp_path, mutate
):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = _index_intraday_manifest()
    mutate(manifest["rows"][0])

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.render_report(
            chunk_dir,
            DATE,
            index_intraday_manifest=manifest,
        )

    assert caught.value.code == "invalid_index_intraday_manifest"
    assert caught.value.section == "s1"


def test_render_requires_index_intraday_sidecar(assembler, tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    (chunk_dir / f"index_intraday_{DATE}.json").unlink()

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.render_report(chunk_dir, DATE)

    assert caught.value.code == "missing_index_intraday_manifest"
    assert caught.value.section == "s1"


def test_write_report_requires_capacity_manifest_before_writing(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    output = tmp_path / "must-not-exist.html"

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.write_report(html, output)

    assert caught.value.code
    assert caught.value.section == "s5"
    assert not output.exists()


def test_write_report_requires_new_high_manifest_before_writing(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    output = tmp_path / "missing-new-high-manifest.html"

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.write_report(
            html,
            output,
            capacity_manifest=_capacity_manifest(),
        )

    assert caught.value.code == "missing_new_high_manifest"
    assert caught.value.section == "s5"
    assert not output.exists()


def test_write_report_requires_index_intraday_manifest_before_writing(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    output = tmp_path / "missing-index-intraday-manifest.html"

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.write_report(
            html,
            output,
            capacity_manifest=_capacity_manifest(),
            new_high_manifest=_new_high_manifest(),
        )

    assert caught.value.code == "missing_index_intraday_manifest"
    assert caught.value.section == "s1"
    assert not output.exists()


def test_collect_metrics_decodes_entities_and_ignores_unicode_whitespace(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    before = assembler.collect_metrics(html)

    changed = _visible(html, " \n\t\u3000&amp;")
    after = assembler.collect_metrics(changed)

    assert after.visible_chars == before.visible_chars + 1
    assert after.tldr_chars == before.tldr_chars


def test_search_opens_nested_details_and_only_global_toggles_evidence(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    assert "document.querySelectorAll('details')" in html
    assert "d.classList.contains('evidence')" in html
    assert "node.closest('details')" in html
    assert "d.parentElement.closest('details')" in html
    assert '<html class="no-js" lang="zh-CN">' in html
    assert "document.documentElement.classList.remove('no-js')" in html
    assert "if('IntersectionObserver' in window)" in html


def test_missing_chunk_is_rejected(assembler, tmp_path):
    chunk_dir = tmp_path / "chunks"
    paths = _write_chunks(chunk_dir)
    paths["s2"].unlink()

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.render_report(chunk_dir, DATE)
    assert getattr(caught.value, "code", None)
    assert hasattr(caught.value, "section")
    assert hasattr(caught.value, "metrics")


def test_chunk_repeating_another_chunks_anchor_is_rejected(assembler, tmp_path):
    html, paths = _render_valid(assembler, tmp_path / "chunks")
    assert html.count('id="s1"') == 1
    paths["s2"].write_text(
        paths["s2"].read_text(encoding="utf-8")
        + '<section class="blk" id="s1"><h2>重复大盘</h2></section>',
        encoding="utf-8",
    )

    invalid = assembler.render_report(paths["s2"].parent, DATE)
    _assert_report_error(assembler, invalid, "invalid_anchor")


def test_missing_anchor_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, 'id="industry"', 'id="industry-missing"')
    _assert_report_error(assembler, invalid)


def test_missing_factor_anchor_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, 'id="factor"', 'id="factor-missing"')
    error = _assert_report_error(assembler, invalid, "invalid_anchor")
    assert error.section == "factor"


def test_legacy_factor_location_in_proj_is_rejected(assembler, tmp_path):
    paths = _write_chunks(tmp_path / "chunks")
    head = paths["head"].read_text(encoding="utf-8")
    factor, head_without_factor = _extract_section(head, "factor")
    paths["head"].write_text(head_without_factor, encoding="utf-8")
    paths["proj"].write_text(
        factor + paths["proj"].read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    invalid = assembler.render_report(
        paths["head"].parent,
        DATE,
        include_legacy_sections=True,
    )
    error = _assert_report_error(
        assembler,
        invalid,
        "anchor_chunk_mismatch",
    )
    assert error.section == "factor"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (' data-factor-mode="shadow"', ""),
        ('data-factor-mode="shadow"', 'data-factor-mode="unknown"'),
        (' data-factor-role="status"', ""),
        (' data-evidence-kind="factor-detail"', ""),
    ],
)
def test_factor_analysis_requires_mode_status_and_detail_evidence(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    error = _assert_report_error(assembler, invalid, "invalid_factor_contract")
    assert error.section == "factor"


def test_factor_must_be_a_blk_section(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    factor, _ = _extract_section(html, "factor")

    wrong_tag = factor.replace("<section", "<div", 1)
    wrong_tag = wrong_tag[: -len("</section>")] + "</div>"
    _assert_report_error(
        assembler,
        _replace_once(html, factor, wrong_tag),
        "invalid_factor_contract",
    )

    missing_class = factor.replace('class="blk" ', "", 1)
    _assert_report_error(
        assembler,
        _replace_once(html, factor, missing_class),
        "invalid_factor_contract",
    )


def test_factor_analysis_rejects_empty_shell_and_more_than_three_evidence_items(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    factor, _ = _extract_section(html, "factor")
    shell = """<section class="blk" id="factor" data-factor-mode="shadow">
      <h2>三位一体重点因子</h2><p>[事实] 本日无可判数据。</p>
    </section>\n"""
    _assert_report_error(
        assembler,
        _replace_once(html, factor, shell),
        "invalid_factor_contract",
    )

    too_many = factor.replace(
        "</ul>",
        "<li>[事实] 第四条可见证据。</li></ul>",
        1,
    )
    _assert_report_error(
        assembler,
        _replace_once(html, factor, too_many),
        "invalid_factor_contract",
    )


def test_factor_no_data_mode_requires_explicit_no_data_statement(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    factor, _ = _extract_section(html, "factor")
    no_data = """<section class="blk" id="factor" data-factor-mode="no_data">
      <h2>三位一体重点因子</h2><p data-factor-role="no-data">[事实] 本日无可判数据。</p>
    </section>\n"""
    assembler.validate_report(_replace_once(html, factor, no_data))

    invalid = no_data.replace("本日无可判数据", "暂无说明")
    _assert_report_error(
        assembler,
        _replace_once(html, factor, invalid),
        "invalid_factor_contract",
    )

    missing_role = no_data.replace(' data-factor-role="no-data"', "")
    _assert_report_error(
        assembler,
        _replace_once(html, factor, missing_role),
        "invalid_factor_contract",
    )


def test_factor_no_data_mode_rejects_additional_analysis(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    factor, _ = _extract_section(html, "factor")
    no_data_with_analysis = """<section class="blk" id="factor" data-factor-mode="no_data">
      <h2>三位一体重点因子</h2>
      <p data-factor-role="no-data">[事实] 本日无可判数据。</p>
      <table><tr><td>[判断] 主因子已切换，完整分析在此。</td></tr></table>
    </section>\n"""
    _assert_report_error(
        assembler,
        _replace_once(html, factor, no_data_with_analysis),
        "invalid_factor_contract",
    )


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("formal", "[事实] 状态：正式 factor-score 已完成。"),
        ("rule_only", "[事实] 状态：rule_only 结果，仅作只读引用。"),
    ],
)
def test_factor_analysis_accepts_formal_and_rule_only_modes(
    assembler, tmp_path, mode, status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    changed = _replace_once(
        html,
        'data-factor-mode="shadow"',
        f'data-factor-mode="{mode}"',
    )
    changed = _replace_once(
        changed,
        "[事实] 状态：正式 factor-score 停在 0713；本日仅影子口径，不写库。",
        status,
    )
    assembler.validate_report(
        changed,
        exposure_context=_exposure_context(),
    )


def test_factor_mode_cannot_relabel_shadow_analysis_as_formal(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-factor-mode="shadow"',
        'data-factor-mode="formal"',
    )
    _assert_report_error(assembler, invalid, "invalid_factor_contract")


@pytest.mark.parametrize(
    "completed_status",
    [
        "正式 factor-score 已完成",
        "正式 factor-score：已完成",
        "正式 factor-score（已完成）",
        "正式 factor-score 评分已完成",
    ],
)
def test_shadow_factor_rejects_completed_formal_score_status(
    assembler, tmp_path, completed_status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        "[事实] 状态：正式 factor-score 停在 0713；本日仅影子口径，不写库。",
        f"[事实] 状态：{completed_status}；本日仅影子口径，不写库。",
    )
    _assert_report_error(assembler, invalid, "invalid_factor_contract")


def test_shadow_factor_allows_unmet_formal_completion_condition(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    valid = _replace_once(
        html,
        "[事实] 状态：正式 factor-score 停在 0713；本日仅影子口径，不写库。",
        "[事实] 状态：正式 factor-score 完成条件未满足；本日仅影子口径，不写库。",
    )
    assembler.validate_report(valid)


@pytest.mark.parametrize("wrapper", ["details", "hidden"])
def test_factor_analysis_must_be_visible_by_default(assembler, tmp_path, wrapper):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    factor, _ = _extract_section(html, "factor")
    visible_start = factor.index('<p data-as-of="')
    evidence_start = factor.index('<details class="evidence"')
    visible_analysis = factor[visible_start:evidence_start]
    if wrapper == "details":
        hidden_analysis = (
            "<details><summary>重点因子</summary>"
            + visible_analysis
            + "</details>"
        )
        invalid_factor = factor.replace(visible_analysis, hidden_analysis, 1)
    else:
        invalid_factor = factor.replace(
            '<section class="blk" id="factor" data-factor-mode="shadow">',
            '<section class="blk" id="factor" data-factor-mode="shadow" hidden>',
            1,
        )
    _assert_report_error(
        assembler,
        _replace_once(html, factor, invalid_factor),
        "invalid_factor_contract",
    )


def test_factor_claim_and_items_reject_text_hidden_in_descendants(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    hidden = html
    for text in (
        "[判断] 主因子维持 market_node。",
        "[事实] 指数结构仍是第一变量。",
        "[判断] sector_rhythm 仅作辅助。",
        "[判断] style_regime 与 leader_signal 未升格。",
    ):
        hidden = _replace_once(hidden, text, f"<span hidden>{text}</span>")
    _assert_report_error(assembler, hidden, "invalid_factor_contract")


def test_factor_detail_evidence_requires_all_four_factor_keys(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        "market_node、sector_rhythm、style_regime、leader_signal 完整证据卡。",
        "占位证据。",
    )
    _assert_report_error(assembler, invalid, "invalid_factor_contract")


@pytest.mark.parametrize(
    "tier",
    ["defensive", "cautious", "neutral", "constructive"],
)
def test_exposure_shadow_accepts_all_qualitative_tiers(
    assembler, tmp_path, tier
):
    html, _ = _render_valid(assembler, tmp_path / tier)
    exposure, _ = _extract_section(html, "exposure")
    valid = _replace_once(
        html,
        exposure,
        _exposure_section(tier=tier),
    )

    assembler.validate_report(valid)


@pytest.mark.parametrize(
    ("mode", "replacement", "ops_marker"),
    [
        (
            "no_data",
            _exposure_section(
                mode="no_data",
                tier="undetermined",
                cognition_source_status="missing",
                cognition_availability="none",
                cognition_status="none",
            ),
            "仓位参考证据不足：未检索到 sizing 认知。",
        ),
        (
            "conflicted",
            _exposure_section(
                mode="conflicted",
                tier="undetermined",
                teacher_status="conflicted",
            ),
            "仓位参考存在冲突：老师观点与其他证据未收敛。",
        ),
    ],
)
def test_exposure_degraded_modes_are_explicit_and_non_actionable(
    assembler, tmp_path, mode, replacement, ops_marker
):
    html, _ = _render_valid(assembler, tmp_path / mode)
    exposure, _ = _extract_section(html, "exposure")
    changed = _replace_once(html, exposure, replacement)
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{ops_marker}",
    )

    assembler.validate_report(
        changed,
        exposure_context=_exposure_context(),
    )


@pytest.mark.parametrize("teacher_status", ["complete", "conflicted"])
def test_exposure_fallback_gives_low_confidence_tier_for_candidate_only(
    assembler, tmp_path, teacher_status
):
    html, _ = _render_valid(assembler, tmp_path / f"fallback-{teacher_status}")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status=teacher_status,
    )
    teacher_note = (
        "老师观点存在分歧"
        if teacher_status == "conflicted"
        else "老师观点只作当日背景"
    )
    changed = _replace_once(html, exposure, replacement)
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。"
        f"{FALLBACK_OPS_MARKER}{teacher_note}。",
    )

    assembler.validate_report(
        changed,
        exposure_context=_exposure_context(),
    )


def test_exposure_fallback_requires_external_validation_context(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-no-context")
    exposure, _ = _extract_section(html, "exposure")
    changed = _replace_once(
        html,
        exposure,
        _exposure_section(
            mode="fallback",
            tier="cautious",
            cognition_source_status="missing",
            cognition_availability="candidate_only",
            cognition_status="candidate",
            teacher_status="conflicted",
        ),
    )
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.validate_report(changed)
    assert caught.value.code == "invalid_exposure_context"
    assert caught.value.section == "exposure"


def test_exposure_cautious_context_cannot_downgrade_portfolio_to_not_read(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-not-read")
    exposure, _ = _extract_section(html, "exposure")
    changed = _replace_once(
        html,
        exposure,
        _exposure_section(
            mode="fallback",
            tier="cautious",
            cognition_source_status="missing",
            cognition_availability="candidate_only",
            cognition_status="candidate",
            teacher_status="conflicted",
            portfolio_status="not-read",
        ),
    )
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler,
        changed,
        "invalid_exposure_context",
    )
    assert error.section == "exposure"


def test_exposure_unreconciled_portfolio_requires_context_in_other_modes(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-neutral-context")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="neutral",
        market_breadth_state="stable",
        market_volume_state="stable",
        market_structure_state="stable",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
        portfolio_status="unreconciled",
    )
    for old, new in (
        ('data-active-holdings="3"', 'data-active-holdings="99"'),
        ('data-unlinked-holdings="3"', 'data-unlinked-holdings="99"'),
        ('data-open-theses="3"', 'data-open-theses="99"'),
        (
            "3 条 active holdings 中 3 条未关联 thesis",
            "99 条 active holdings 中 99 条未关联 thesis",
        ),
        ("3 条 open thesis", "99 条 open thesis"),
    ):
        replacement = replacement.replace(old, new)
    changed = _replace_once(html, exposure, replacement)
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.validate_report(changed)
    assert caught.value.code == "invalid_exposure_context"
    assert caught.value.section == "exposure"


def test_exposure_fallback_rejects_self_reported_fake_open_day(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-fake-calendar")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
        review_date="2026-07-18",
        retry_review_date="2026-07-20",
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_context",
    )
    assert error.section == "exposure"


def test_exposure_fallback_rejects_fully_synchronized_fake_turnover(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-fake-turnover")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    ).replace("21953.01", "1000.00")
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_context",
    )
    assert error.section == "exposure"


def test_exposure_fallback_rejects_fully_synchronized_fake_portfolio(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-fake-portfolio")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    for old, new in (
        ('data-active-holdings="3"', 'data-active-holdings="99"'),
        ('data-unlinked-holdings="3"', 'data-unlinked-holdings="99"'),
        ('data-open-theses="3"', 'data-open-theses="99"'),
        ('data-linked-executions="0"', 'data-linked-executions="99"'),
        (
            "3 条 active holdings 中 3 条未关联 thesis",
            "99 条 active holdings 中 99 条未关联 thesis",
        ),
        (
            "3 条 open thesis",
            "99 条 open thesis",
        ),
        (
            "关联 0 条非作废券商成交",
            "关联 99 条非作废券商成交",
        ),
    ):
        replacement = replacement.replace(old, new)
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_context",
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("active_holdings", 4),
        ("unlinked_holdings", 2),
        ("open_theses", 2),
        ("linked_executions", 1),
        ("latest_broker_biz_date", "2026-07-15"),
    ],
)
def test_exposure_fallback_checks_each_external_portfolio_field(
    assembler, tmp_path, field, value
):
    html, _ = _render_valid(
        assembler,
        tmp_path / f"fallback-portfolio-context-{field}",
    )
    exposure, _ = _extract_section(html, "exposure")
    invalid = _replace_once(
        html,
        exposure,
        _exposure_section(
            mode="fallback",
            tier="cautious",
            cognition_source_status="missing",
            cognition_availability="candidate_only",
            cognition_status="candidate",
            teacher_status="conflicted",
        ),
    )
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_context",
        exposure_context=_exposure_context(**{field: value}),
    )
    assert error.section == "exposure"


def test_load_exposure_validation_context_reads_portfolio_snapshot(
    assembler, tmp_path
):
    db_path = tmp_path / "trade.db"
    connection = sqlite3.connect(db_path)
    try:
        connection.executescript(
            """
            CREATE TABLE daily_market (date TEXT, total_amount REAL);
            CREATE TABLE trade_calendar (date TEXT, is_open INTEGER);
            CREATE TABLE holdings (
                status TEXT,
                thesis_id INTEGER,
                entry_date TEXT
            );
            CREATE TABLE trade_thesis (
                id INTEGER,
                status TEXT,
                opened_at TEXT,
                closed_at TEXT
            );
            CREATE TABLE broker_executions (
                biz_date TEXT,
                thesis_id INTEGER,
                is_void INTEGER
            );
            """
        )
        connection.execute(
            "INSERT INTO daily_market VALUES (?, ?)",
            (DATE, 21953.01),
        )
        report_day = date_type.fromisoformat(DATE)
        connection.executemany(
            "INSERT INTO trade_calendar VALUES (?, ?)",
            [
                (
                    (report_day + timedelta(days=offset)).isoformat(),
                    int(offset in {0, 1, 4}),
                )
                for offset in range(5)
            ],
        )
        connection.executemany(
            "INSERT INTO holdings VALUES (?, ?, ?)",
            [
                ("active", None, "2026-07-01"),
                ("active", None, "2026-07-02"),
                ("active", 10, "2026-07-03"),
                ("closed", None, "2026-06-01"),
            ],
        )
        connection.executemany(
            "INSERT INTO trade_thesis VALUES (?, ?, ?, ?)",
            [
                (10, "open", "2026-07-15", None),
                (11, "open", DATE, None),
                (12, "closed", "2026-07-10", "2026-07-15"),
                (13, "open", "2026-07-17", None),
            ],
        )
        connection.executemany(
            "INSERT INTO broker_executions VALUES (?, ?, ?)",
            [
                ("2026-07-15", 10, 0),
                (DATE, 10, 1),
                (DATE, 12, 0),
                (DATE, None, 0),
                ("2026-07-17", 11, 0),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    context = assembler.load_exposure_validation_context(db_path, DATE)

    assert context.market_turnover_yiyuan == "21953.01"
    assert context.active_holdings == 3
    assert context.unlinked_holdings == 2
    assert context.open_theses == 2
    assert context.linked_executions == 1
    assert context.latest_broker_biz_date == DATE


@pytest.mark.parametrize(
    "attribute",
    [
        ' data-claim-kind="judgment"',
        ' data-exposure-role="confirm-if"',
        ' data-exposure-role="invalidate-if"',
        ' data-exposure-role="review-rule"',
    ],
)
def test_exposure_fallback_requires_exact_four_visible_decision_blocks(
    assembler, tmp_path, attribute
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-card")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    ).replace(attribute, "", 1)
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


def test_exposure_cautious_fallback_keeps_only_four_visible_decision_blocks(
    assembler,
):
    exposure = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    visible, folded = exposure.split('<details class="evidence"', 1)

    assert visible.count("<p ") == 4
    assert visible.count('data-claim-kind="judgment"') == 1
    for role in ("confirm-if", "invalidate-if", "review-rule"):
        assert visible.count(f'data-exposure-role="{role}"') == 1
    for legacy_role in (
        "status",
        "recommendation",
        "portfolio-status",
        "portfolio-evidence",
    ):
        assert f'data-exposure-role="{legacy_role}"' not in visible
    for source in ("market", "cognition", "teacher"):
        assert f'data-exposure-source="{source}"' not in visible
        assert folded.count(f'data-exposure-source="{source}"') == 1
        assert folded.count(f'data-exposure-evidence="{source}"') == 1
    assert 'data-exposure-evidence="portfolio"' in folded


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('data-unlinked-holdings="3"', 'data-unlinked-holdings="2"'),
        (
            "3 条 active holdings 中 3 条未关联 thesis",
            "3 条 active holdings 中 2 条未关联 thesis",
        ),
        (
            'data-latest-broker-biz-date="2026-07-16"',
            'data-latest-broker-biz-date="2026-07-17"',
        ),
    ],
)
def test_exposure_portfolio_evidence_uses_controlled_fact_template(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "portfolio-evidence")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    ).replace(old, new, 1)
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    ("mode", "tier"),
    [
        ("shadow", "neutral"),
        ("fallback", "defensive"),
        ("fallback", "neutral"),
        ("conflicted", "undetermined"),
        ("no_data", "undetermined"),
    ],
)
def test_exposure_concrete_card_is_limited_to_cautious_fallback(
    assembler, tmp_path, mode, tier
):
    html, _ = _render_valid(assembler, tmp_path / f"{mode}-{tier}-card")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode=mode,
        tier=tier,
        cognition_source_status=(
            "missing" if mode in {"fallback", "no_data"} else "complete"
        ),
        cognition_availability=(
            "candidate_only"
            if mode == "fallback"
            else "none" if mode == "no_data" else "active"
        ),
        cognition_status=(
            "candidate"
            if mode == "fallback"
            else "none" if mode == "no_data" else "active"
        ),
        teacher_status="conflicted" if mode == "conflicted" else "complete",
        include_decision_card=True,
        include_conditions=mode in {"shadow", "fallback"},
    )
    invalid = _replace_once(html, exposure, replacement)

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('data-turnover-floor-yiyuan="21953.01"', 'data-turnover-floor-yiyuan="1"'),
        ("成交额 ≥ 21953.01 亿元", "成交额 ≥ 1 亿元"),
        ('data-ma5-hold-min="3"', 'data-ma5-hold-min="2"'),
        ("至少 3 个站上 MA5", "至少 2 个站上 MA5"),
        ('data-limit-down-min="3"', 'data-limit-down-min="2"'),
        ("跌停 ≥ 3", "跌停 ≥ 2"),
    ],
)
def test_exposure_fallback_gate_text_must_match_structured_thresholds(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-gates")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    ).replace(old, new, 1)
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    "anchor",
    [
        'data-turnover-floor-yiyuan="21953.01"',
        'data-market-turnover-yiyuan="21953.01"',
    ],
)
def test_exposure_fallback_turnover_floor_must_match_report_day_market_fact(
    assembler, tmp_path, anchor
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-turnover-anchor")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    assert replacement.count(anchor) == 1
    replacement = replacement.replace(
        anchor,
        anchor.replace("21953.01", "21953.02"),
        1,
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    ("review_date", "retry_review_date"),
    [
        (DATE, "2026-07-20"),
        ("2026-07-17", "2026-07-17"),
        ("2026-07-20", "2026-07-17"),
    ],
)
def test_exposure_fallback_review_dates_must_move_forward(
    assembler, tmp_path, review_date, retry_review_date
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-review-date")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
        review_date=review_date,
        retry_review_date=retry_review_date,
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('data-calendar-status="complete"', 'data-calendar-status="partial"'),
        ('data-calendar-source="trade_calendar"', 'data-calendar-source="guess"'),
        (
            f'data-calendar-as-of="{DATE}"',
            'data-calendar-as-of="2026-07-15"',
        ),
        (
            'data-calendar-span="2026-07-17:open"',
            'data-calendar-span="2026-07-18:open"',
        ),
        (
            'data-calendar-span="2026-07-17:open"',
            'data-calendar-span="2026-13-17:open"',
        ),
        (
            'data-retry-calendar-span="2026-07-18:closed,2026-07-19:closed,2026-07-20:open"',
            'data-retry-calendar-span="2026-07-18:closed,2026-07-20:open"',
        ),
    ],
)
def test_exposure_fallback_review_rule_requires_continuous_trade_calendar(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-calendar")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    ).replace(old, new, 1)
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    (
        "tier",
        "market_breadth_state",
        "market_volume_state",
        "market_structure_state",
    ),
    [
        ("defensive", "weak", "weak", "weak"),
        ("cautious", "improving", "weak", "unconfirmed"),
        ("neutral", "stable", "stable", "stable"),
    ],
)
def test_exposure_fallback_market_states_determine_tier(
    assembler,
    tmp_path,
    tier,
    market_breadth_state,
    market_volume_state,
    market_structure_state,
):
    html, _ = _render_valid(assembler, tmp_path / f"fallback-map-{tier}")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier=tier,
        market_breadth_state=market_breadth_state,
        market_volume_state=market_volume_state,
        market_structure_state=market_structure_state,
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    changed = _replace_once(html, exposure, replacement)
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    assembler.validate_report(
        changed,
        exposure_context=_exposure_context(),
    )


def test_exposure_fallback_rejects_tier_that_disagrees_with_market_states(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-map-mismatch")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="neutral",
        market_breadth_state="improving",
        market_volume_state="weak",
        market_structure_state="unconfirmed",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


def test_exposure_fallback_market_state_change_must_recompute_tier(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-state-mismatch")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    replacement = replacement.replace(
        'data-market-volume-state="weak"',
        'data-market-volume-state="stable"',
        1,
    ).replace(
        'data-market-structure-state="unconfirmed"',
        'data-market-structure-state="stable"',
        1,
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    "tier",
    ["constructive", "undetermined"],
)
def test_exposure_fallback_rejects_aggressive_or_undetermined_tier(
    assembler, tmp_path, tier
):
    html, _ = _render_valid(assembler, tmp_path / tier)
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier=tier,
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    ("market_status", "market_as_of", "teacher_status", "teacher_as_of"),
    [
        ("missing", DATE, "conflicted", DATE),
        ("stale", "2026-07-15", "conflicted", DATE),
        ("complete", DATE, "missing", DATE),
        ("complete", DATE, "stale", "2026-07-15"),
    ],
)
def test_exposure_fallback_requires_current_market_and_teacher_evidence(
    assembler,
    tmp_path,
    market_status,
    market_as_of,
    teacher_status,
    teacher_as_of,
):
    html, _ = _render_valid(assembler, tmp_path / f"{market_status}-{teacher_status}")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        market_status=market_status,
        market_as_of=market_as_of,
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status=teacher_status,
        teacher_as_of=teacher_as_of,
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


def test_exposure_fallback_requires_both_controlled_conditions(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-no-conditions")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
        include_conditions=False,
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    ("old_key", "new_key"),
    [
        ("full-close-upside-gate", "sources-remain-aligned"),
        ("full-close-downside-gate", "source-conflict-emerges"),
    ],
)
def test_exposure_fallback_conditions_must_be_market_only(
    assembler, tmp_path, old_key, new_key
):
    html, _ = _render_valid(assembler, tmp_path / f"fallback-{new_key}")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    ).replace(old_key, new_key, 1)
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


def test_exposure_fallback_claim_must_say_low_confidence(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-claim")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    ).replace("谨慎档（低置信）", "谨慎档", 1)
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


def test_exposure_fallback_requires_candidate_sizing_cognition(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-none")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="none",
        cognition_status="none",
        teacher_status="conflicted",
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        f"[事实] 仅列会改变结论可信度的缺口。{FALLBACK_OPS_MARKER}",
    )

    error = _assert_report_error(
        assembler, invalid, "invalid_exposure_contract"
    )
    assert error.section == "exposure"


def test_exposure_fallback_requires_visible_low_confidence_receipt(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "fallback-receipt")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="fallback",
        tier="cautious",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    invalid = _replace_once(html, exposure, replacement)

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )
    assert error.section == "ops"


def test_exposure_no_data_cannot_hide_fallback_eligible_candidate_evidence(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "no-data-candidate")
    exposure, _ = _extract_section(html, "exposure")
    replacement = _exposure_section(
        mode="no_data",
        tier="undetermined",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        teacher_status="conflicted",
    )
    invalid = _replace_once(html, exposure, replacement)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )

    _assert_report_error(assembler, invalid, "invalid_exposure_contract")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (' data-exposure-mode="shadow"', ""),
        ('data-exposure-mode="shadow"', 'data-exposure-mode="unknown"'),
        (' data-exposure-tier="neutral"', ' data-exposure-tier="unknown"'),
        (' data-exposure-boundary="read-only-environment-rating"', ""),
        (' data-exposure-role="confirm-if"', ""),
        (' data-exposure-role="invalidate-if"', ""),
        (' data-evidence-kind="exposure-detail"', ""),
    ],
)
def test_exposure_shadow_requires_mode_tier_status_conditions_and_detail(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )
    assert error.section == "exposure"


@pytest.mark.parametrize(
    "old,new",
    [
        (
            "结论：中性档；按收盘验证门复核。",
            "推荐仓位：中性档。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，建议仓位 50%。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，建议加仓。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，维持五成仓。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，维持半仓。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，维持 1/2 仓位。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，维持 0.5 仓位。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，应买入标的。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，应卖出标的。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，继续持有。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，按四分之一仓位执行。",
        ),
        (
            "结论：中性档；按收盘验证门复核。",
            "当前参考环境档位：中性档，实际按防守档执行。",
        ),
    ],
)
def test_exposure_rejects_recommendation_ratios_and_position_actions(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


# 2026-07-25 用户裁定：「不给仓位建议」红线全系统删除 → 仓位族一律放行（见下方正向锁）；
# 「不做具体买卖建议」用户未要求删除 → 买卖动作族继续拒绝。
# Unicode 变体（零宽空格 / 变体选择符 / 组合字符）**必须留在被拒绝的一侧**，
# 否则 `_normalize_guardrail_text` 的防绕过覆盖会随仓位门一起消失。
@pytest.mark.parametrize(
    "instruction",
    [
        "增配",
        "买进",
        "介入标的",
        "退出标的",
        "回避所有标的",
        "建议减持",
        "立即清仓",
        "买​入",
        "建议买️入",
        "建议买͏入",
    ],
)
def test_exposure_guardrail_normalizes_and_rejects_trade_actions(
    assembler, tmp_path, instruction
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        "[事实] 当日量能与 market_node 状态。",
        f"[事实] {instruction}。",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    "instruction",
    [
        "建议仓位 50%",
        "维持半仓",
        "仓位为 1/2",
        "仓位 0.5",
        "仓位四分之一",
        "上调仓位",
        "提高风险敞口",
        "仓位一半",
        "仓位 50％",
        "加\u200b仓",
        "建议配置三成",
        "风险敞口为 1/2",
        "仓位⅓",
        "建议加️仓",
        "建议加͏仓",
        "提升仓位",
        "减少头寸",
        "扩大敞口",
        "仓位对半",
        "仓位五五开",
        "½ 仓位",
        "风险预算目标回落至谨慎档",
        "确认后风险预算升一档",
        "触发后风险预算降一档",
        "风险预算保持不变",
        "自动调整组合",
        "条件成立后增仓",
        "条件成立后降仓",
        "条件成立后扩仓",
        "条件成立后缩仓",
        "条件成立后提仓",
        "条件成立后控仓",
        "维持七成仓位",
        "动态满仓",
    ],
)
def test_exposure_allows_position_sizing_after_redline_removal(
    assembler, tmp_path, instruction
):
    """仓位红线删除后的**正向锁**：这些短语必须能进入 exposure 且校验通过。

    只删门不加正向锁，下次有人顺手把仓位族加回正则时不会有任何测试变红。
    """
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    updated = _replace_once(
        html,
        "[事实] 当日量能与 market_node 状态。",
        f"[事实] {instruction}。",
    )
    assembler.validate_report(updated, exposure_context=_exposure_context())


@pytest.mark.parametrize(
    "untyped_text",
    [
        "[判断] 具体建议：本日单日修复不足以证明风险环境可升级；"
        "先完成组合事实核对，下一开放日收盘后按验证条件重算。",
        "[判断] 本日修复不足以证明风险环境升级，"
        "先核对组合事实，下一开放日收盘复算。",
        "[判断] 条件成立后提高资金使用率。",
        "[判断] 条件成立后股票多买一些。",
        "[判断] 条件成立后抛售一部分股票。",
    ],
)
def test_exposure_rejects_untyped_visible_paragraphs(
    assembler, tmp_path, untyped_text
):
    html, _ = _render_valid(assembler, tmp_path / "untyped-fallback-card")
    invalid = _replace_once(
        html,
        f'<details class="evidence" data-as-of="{DATE}" data-items="4" '
        'data-evidence-kind="exposure-detail">',
        f"<p>{untyped_text}</p>"
        f'<details class="evidence" data-as-of="{DATE}" data-items="4" '
        'data-evidence-kind="exposure-detail">',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            "<h2>仓位环境与纪律参考（影子）</h2>",
            "<h2>条件成立后提高资金使用率</h2>",
        ),
        (
            f"<summary>仓位证据与对账留痕 · {DATE} · 4 项</summary>",
            "<summary>条件成立后股票多买一些</summary>",
        ),
    ],
)
def test_exposure_heading_and_summary_are_controlled(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "controlled-display-meta")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_guardrail_rejects_trade_actions_in_folded_evidence(
    assembler, tmp_path
):
    """折叠证据层同样被扫（仓位红线已删，故改用买卖动作短语验证该路径仍在）。"""
    html, _ = _render_valid(assembler, tmp_path / "evidence-guardrail")
    invalid = _replace_once(
        html,
        "严格 teacher_notes.date 当日观点，不直接映射老师仓位话术。",
        "老师原文建议买进并增持。",
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_guardrail_rejects_actions_in_folded_evidence_attributes(
    assembler, tmp_path
):
    """属性同样被扫（仓位红线已删，故改用买卖动作短语验证该路径仍在）。"""
    html, _ = _render_valid(assembler, tmp_path / "evidence-attribute-guardrail")
    invalid = _replace_once(
        html,
        'data-evidence-boundary="仅作严格当日观点背景，不直接映射仓位">',
        'data-evidence-boundary="仅作严格当日观点背景，不直接映射仓位" '
        'title="建议买进">',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    "fragment",
    [
        '<input value="建议仓位50%">',
        '<input type="submit" value="立即买入">',
        '<button type="button">维持半仓</button>',
        '<span style="background-image:url(data:image/svg+xml;base64,PHN2Zz4=)">文字</span>',
        '<details><summary>其他折叠</summary><p>建议加仓。</p></details>',
    ],
)
def test_exposure_default_visible_content_uses_tag_allowlist(
    assembler, tmp_path, fragment
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        "<h2>仓位环境与纪律参考（影子）</h2>",
        f"<h2>仓位环境与纪律参考（影子）</h2>{fragment}",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            'data-exposure-condition="market-structure-holds"',
            'data-exposure-condition="free-text"',
        ),
        (
            "[判断] 上行门：次日指数结构与市场节点维持。",
            "[判断] 上行门：提升仓位。",
        ),
        (
            'data-exposure-condition="market-structure-weakens"',
            'data-exposure-condition="free-text"',
        ),
    ],
)
def test_exposure_conditions_use_controlled_market_fact_templates(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            ' data-cognition-availability="active"',
            ' data-cognition-availability="candidate_only"',
        ),
        (' data-cognition-status="active"', ' data-cognition-status="candidate"'),
        (' data-cognition-category="sizing"', ' data-cognition-category="position"'),
        (' data-teacher-date-field="date"', ' data-teacher-date-field="created_at"'),
        (
            f'data-evidence-id="teacher_notes:301,302" data-as-of="{DATE}"',
            'data-evidence-id="teacher_notes:301,302" data-as-of="2026-07-15"',
        ),
    ],
)
def test_exposure_rejects_unconfirmed_cognition_and_teacher_date_drift(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            f'id="claim-exposure" data-claim-kind="judgment" '
            f'data-source="market+cognition+teacher" data-as-of="{DATE}"',
            'id="claim-exposure" data-claim-kind="judgment" '
            'data-source="market+cognition+teacher" data-as-of="2026-07-15"',
        ),
        (
            f'<details class="evidence" data-as-of="{DATE}" data-items="4" '
            'data-evidence-kind="exposure-detail">',
            '<details class="evidence" data-as-of="2026-07-15" data-items="4" '
            'data-evidence-kind="exposure-detail">',
        ),
    ],
)
def test_exposure_claim_and_detail_must_belong_to_report_date(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            f' data-evidence-id="market_facts:{DATE}"',
            "",
        ),
        (
            ' data-evidence-boundary="适用条件成立且失效条件未触发"',
            ' data-evidence-boundary="占位"',
        ),
        (
            f'data-evidence-id="market_facts:{DATE}" data-as-of="{DATE}"',
            f'data-evidence-id="market_facts:{DATE}" data-as-of="2026-07-15"',
        ),
    ],
)
def test_exposure_detail_requires_source_id_date_and_boundary(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            f'data-evidence-id="market_facts:{DATE}"',
            'data-evidence-id="x"',
        ),
        (
            f'data-evidence-id="market_facts:{DATE}"',
            'data-evidence-id="market_facts:fake"',
        ),
        (
            'data-evidence-id="trading_cognitions:cog_a1b2c3d4"',
            'data-evidence-id="trading_cognitions:201"',
        ),
        (
            'data-evidence-id="trading_cognitions:cog_a1b2c3d4"',
            'data-evidence-id="trading_cognitions:cog_a1b2c3d4,cog_a1b2c3d4"',
        ),
        (
            'data-evidence-id="teacher_notes:301,302"',
            'data-evidence-id="teacher_notes:0,0"',
        ),
        (
            'data-evidence-id="teacher_notes:301,302"',
            'data-evidence-id="teacher_notes:301,301"',
        ),
        (
            'data-evidence-id="teacher_notes:301,302"',
            f'data-evidence-id="lookup:teacher_notes:{DATE}"',
        ),
        (
            ">[事实] 当日量能与 market_node 状态。</p>",
            "></p>",
        ),
    ],
)
def test_exposure_complete_evidence_requires_typed_ids_and_own_text(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_teacher_lookup_always_uses_note_date(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        teacher_status="missing",
        teacher_date_field="created_at",
    )
    invalid = _replace_once(html, exposure, no_data)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_missing_cognition_lookup_belongs_to_report_date(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        cognition_source_status="missing",
        cognition_availability="none",
        cognition_status="none",
        cognition_as_of="2026-07-15",
    )
    invalid = _replace_once(html, exposure, no_data)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_missing_teacher_requires_lookup_id(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        teacher_status="missing",
    ).replace(
        f'data-evidence-id="lookup:teacher_notes:{DATE}"',
        'data-evidence-id="teacher_notes:301"',
        1,
    )
    invalid = _replace_once(html, exposure, no_data)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("teacher_status", "teacher_as_of"),
    [
        ("missing", "2026-07-15"),
        ("stale", DATE),
    ],
)
def test_exposure_teacher_missing_and_stale_dates_are_not_interchangeable(
    assembler, tmp_path, teacher_status, teacher_as_of
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        teacher_status=teacher_status,
        teacher_as_of=teacher_as_of,
    )
    invalid = _replace_once(html, exposure, no_data)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_candidate_only_must_still_be_sizing(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        cognition_source_status="missing",
        cognition_availability="candidate_only",
        cognition_status="candidate",
        cognition_category="position",
    )
    invalid = _replace_once(html, exposure, no_data)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_stale_teacher_requires_older_typed_evidence(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        teacher_status="stale",
        teacher_as_of="2026-07-15",
    )
    changed = _replace_once(html, exposure, no_data)
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )

    assembler.validate_report(changed)


def test_exposure_stale_active_cognition_keeps_lifecycle_truth(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        cognition_source_status="stale",
        cognition_availability="active",
        cognition_status="active",
    )
    changed = _replace_once(html, exposure, no_data)
    changed = _replace_once(
        changed,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )

    assembler.validate_report(changed)


def test_exposure_stale_cognition_cannot_claim_none_lookup(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        cognition_source_status="stale",
        cognition_availability="none",
        cognition_status="none",
    )
    invalid = _replace_once(html, exposure, no_data)
    invalid = _replace_once(
        invalid,
        "[事实] 仅列会改变结论可信度的缺口。",
        "[事实] 仅列会改变结论可信度的缺口。仓位参考证据不足。",
    )
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (' data-exposure-source="market"', ""),
        ('data-exposure-source="teacher"', 'data-exposure-source="market"'),
        (' data-exposure-evidence="teacher"', ""),
        (
            f'<section class="blk" id="exposure"',
            f'<section class="blk" id="exposure" hidden',
        ),
        (
            'data-exposure-source="cognition"',
            'hidden data-exposure-source="cognition"',
        ),
        (
            f'<details class="evidence" data-as-of="{DATE}" data-items="4" '
            'data-evidence-kind="exposure-detail">',
            f'<details hidden class="evidence" data-as-of="{DATE}" '
            'data-items="4" data-evidence-kind="exposure-detail">',
        ),
        (
            f"<summary>仓位证据与对账留痕 · {DATE} · 4 项</summary>\n"
            '    <div class="evidence-body">',
            f"<summary>仓位证据与对账留痕 · {DATE} · 4 项</summary>\n"
            '    <div class="evidence-body" hidden>',
        ),
        (
            'data-exposure-evidence="portfolio"',
            'hidden data-exposure-evidence="portfolio"',
        ),
        (
            f"<summary>仓位证据与对账留痕 · {DATE} · 4 项</summary>",
            f"<summary hidden>仓位证据与对账留痕 · {DATE} · 4 项</summary>",
        ),
        (
            "[事实] 当日量能与 market_node 状态。",
            "<span hidden>[事实] 当日量能与 market_node 状态。</span>",
        ),
    ],
)
def test_exposure_requires_folded_unique_sources_and_provenance(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(html, old, new)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_no_data_requires_ops_gap_and_cannot_emit_tier(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    no_data = _exposure_section(
        mode="no_data",
        tier="undetermined",
        cognition_source_status="missing",
        cognition_availability="none",
        cognition_status="none",
    )
    missing_ops = _replace_once(html, exposure, no_data)
    error = _assert_report_error(
        assembler,
        missing_ops,
        "invalid_exposure_contract",
    )
    assert error.section == "ops"

    no_data_with_tier = no_data.replace(
        'data-exposure-tier="undetermined"',
        'data-exposure-tier="neutral"',
        1,
    ).replace(
        "结论：不可判",
        "结论：中性档",
        1,
    )
    invalid = _replace_once(html, exposure, no_data_with_tier)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_exposure_conflict_cannot_be_averaged_into_a_tier(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, _ = _extract_section(html, "exposure")
    conflicted = _exposure_section(
        mode="conflicted",
        tier="neutral",
        teacher_status="conflicted",
        include_conditions=False,
    )
    invalid = _replace_once(html, exposure, conflicted)
    _assert_report_error(
        assembler,
        invalid,
        "invalid_exposure_contract",
    )


def test_missing_exposure_anchor_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    exposure, invalid = _extract_section(html, "exposure")
    assert exposure
    error = _assert_report_error(assembler, invalid, "invalid_anchor")
    assert error.section == "exposure"


def test_duplicate_anchor_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _visible(html, '<section id="s4"><h2>重复风格</h2></section>')
    _assert_report_error(assembler, invalid)


def test_anchors_must_follow_the_fixed_document_order(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    s4_start = html.index('<section class="blk" id="s4">')
    s5_start = html.index('<section class="blk" id="s5">')
    s6_start = html.index('<section class="blk" id="s6">')
    invalid = (
        html[:s4_start]
        + html[s5_start:s6_start]
        + html[s4_start:s5_start]
        + html[s6_start:]
    )
    _assert_report_error(assembler, invalid, "invalid_anchor_order")


@pytest.mark.parametrize(
    "old,new",
    [
        (
            "<summary>大盘原始证据（1 项）</summary>",
            "<summary> \n\t </summary>",
        ),
        (
            f' data-as-of="{DATE}" data-items="1"',
            ' data-items="1"',
        ),
        (
            f' data-as-of="{DATE}" data-items="1"',
            ' data-as-of="not-a-date" data-items="1"',
        ),
        (
            f' data-as-of="{DATE}" data-items="1"',
            ' data-as-of="2026-07-17" data-items="1"',
        ),
        (
            f' data-as-of="{DATE}" data-items="1"',
            f' data-as-of="{DATE}"',
        ),
        (
            f' data-as-of="{DATE}" data-items="1"',
            f' data-as-of="{DATE}" data-items="many"',
        ),
        (
            "<summary>大盘原始证据（1 项）</summary>",
            "<summary>大盘原始证据（10 项）</summary>",
        ),
    ],
)
def test_evidence_requires_nonempty_summary_and_valid_metadata(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    # 多个固定模块都可有 1 项证据；限定原有目标章节，不依赖全页唯一数量。
    section_id = "s1" if "<summary>" in old else "s2"
    section = re.search(
        rf'<section\b[^>]*id="{section_id}"[^>]*>.*?</section>', html, re.S
    ).group(0)
    # 自动注入模块也可有1项证据；只变更该节首个原始证据，后续模块保持完整。
    changed = html.replace(section, section.replace(old, new, 1), 1)
    _assert_report_error(assembler, changed)


def test_evidence_must_be_closed_by_default(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        f'<details class="evidence" data-evidence-kind="generic-test" '
        f'data-as-of="{DATE}" data-items="2">',
        f'<details class="evidence" open data-evidence-kind="generic-test" '
        f'data-as-of="{DATE}" data-items="2">',
    )
    _assert_report_error(assembler, invalid)


def test_unclosed_evidence_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    closing = """      <span data-test-slot="appendix"></span>
    </div>
  </details>"""
    invalid = _replace_once(html, closing, closing.replace("</details>", ""))
    _assert_report_error(assembler, invalid)


def test_evidence_requires_a_nonempty_body(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    body = """    <div class="evidence-body">
      <p>判分原始序列。</p>
      <span data-test-slot="evidence-body"></span>
    </div>
"""
    invalid = _replace_once(html, body, "")
    _assert_report_error(assembler, invalid, "empty_evidence_body")


def test_evidence_body_may_be_a_table_artifact(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    body = """    <div class="evidence-body">
      <p>判分原始序列。</p>
      <span data-test-slot="evidence-body"></span>
    </div>
"""
    changed = _replace_once(html, body, "    <table><tr></tr></table>\n")
    assembler.validate_report(changed)


def test_capacity_health_heading_requires_v1_table_metadata(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    valid_table = _capacity_table(_capacity_row())
    invalid_table = valid_table.replace(' data-capacity-health="v1"', "", 1)

    error = _assert_report_error(
        assembler,
        _capacity_health(html, invalid_table),
        "invalid_capacity_health",
    )
    assert error.section == "s5"


def test_capacity_health_contract_cannot_be_omitted(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    marker = _capacity_no_data()

    error = _assert_report_error(
        assembler,
        _replace_once(html, marker, ""),
        "invalid_capacity_health",
    )
    assert error.section == "s5"


@pytest.mark.parametrize(
    "attribute",
    [
        ' data-code="000001.SZ"',
        ' data-direction="电子"',
        ' data-tier="core"',
        ' data-market-rank="20"',
        ' data-direction-rank="1"',
        ' data-top50-days="0"',
    ],
)
def test_capacity_health_rows_require_complete_capacity_metadata(
    assembler, tmp_path, attribute
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _capacity_table(_capacity_row())
    invalid = table.replace(attribute, "", 1)

    error = _assert_report_error(
        assembler,
        _capacity_health(html, invalid),
        "invalid_capacity_health",
    )
    assert error.section == "s5"


@pytest.mark.parametrize(
    "attribute",
    [
        f' data-as-of="{DATE}"',
        ' data-source-status="complete"',
        ' data-universe-count="5000"',
        ' data-rank-source="daily.amount"',
    ],
)
def test_capacity_health_table_requires_complete_ranking_provenance(
    assembler, tmp_path, attribute
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _capacity_table(_capacity_row()).replace(attribute, "", 1)

    _assert_report_error(
        assembler,
        _capacity_health(html, table),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize(
    "table",
    [
        _capacity_table(_capacity_row(), date="not-a-date"),
        _capacity_table(_capacity_row(), date="2026-07-17"),
        _capacity_table(_capacity_row(), source_status="partial"),
        _capacity_table(_capacity_row(), universe_count=0),
        _capacity_table(_capacity_row(), universe_count="many"),
        _capacity_table(_capacity_row(), rank_source="trend_leader_pool"),
    ],
)
def test_capacity_health_table_rejects_invalid_ranking_provenance(
    assembler, tmp_path, table
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _capacity_health(html, table),
        "invalid_capacity_health",
    )


def test_capacity_health_core_over_capacity_threshold_is_rejected(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(tier="core", market_rank=31, direction_rank=1, top50_days=5)

    error = _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(row)),
        "invalid_capacity_health",
    )
    assert error.section == "s5"


def test_capacity_health_candidate_over_capacity_threshold_is_rejected(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(
        tier="candidate", market_rank=51, direction_rank=1, top50_days=3
    )

    error = _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(row)),
        "invalid_capacity_health",
    )
    assert error.section == "s5"


@pytest.mark.parametrize("market_rank", [20, 30])
def test_capacity_health_candidate_cannot_overlap_core_market_rank(
    assembler, tmp_path, market_rank
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(
        tier="candidate",
        market_rank=market_rank,
        direction_rank=1,
        top50_days=0,
    )

    _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(row)),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize(
    ("tier", "market_rank"),
    [("core", 20), ("candidate", 40)],
)
def test_capacity_health_direction_rank_over_two_is_rejected(
    assembler, tmp_path, tier, market_rank
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(
        tier=tier,
        market_rank=market_rank,
        direction_rank=3,
        top50_days=3,
    )

    error = _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(row)),
        "invalid_capacity_health",
    )
    assert error.section == "s5"


def test_capacity_health_rejects_unknown_tier(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(tier="trend", market_rank=10, direction_rank=1)

    _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(row)),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize("top50_days", [-1, 6])
def test_capacity_health_top50_days_must_be_between_zero_and_five(
    assembler, tmp_path, top50_days
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(
        tier="core",
        market_rank=20,
        direction_rank=1,
        top50_days=top50_days,
    )

    _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(row)),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize(
    ("market_rank", "direction_rank"),
    [(0, 1), (-1, 1), (20, 0), (20, -1)],
)
def test_capacity_health_ranks_must_be_positive_and_within_universe(
    assembler, tmp_path, market_rank, direction_rank
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(
        market_rank=market_rank,
        direction_rank=direction_rank,
    )

    _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(row)),
        "invalid_capacity_health",
    )


def test_capacity_health_market_rank_cannot_exceed_declared_universe(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _capacity_table(_capacity_row(market_rank=20), universe_count=19)

    _assert_report_error(
        assembler,
        _capacity_health(html, table),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize("code", ["000001", "000001.XSHE", "ABC001.SZ"])
def test_capacity_health_requires_normalized_ts_code(assembler, tmp_path, code):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_table(_capacity_row(code=code))),
        "invalid_capacity_health",
    )


def test_capacity_health_rejects_duplicate_stock_code(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    duplicate = _capacity_table(
        _capacity_row(code="000001.SZ", name="标的一"),
        _capacity_row(code="000001.SZ", name="标的二", market_rank=21),
    )

    _assert_report_error(
        assembler,
        _capacity_health(html, duplicate),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize(
    "marker",
    [
        _capacity_no_data(),
        "<p>[判断] 本节只保留一条归属结论。</p>",
    ],
)
def test_old_pool_cannot_be_labeled_as_capacity_health(
    assembler, tmp_path, marker
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        marker,
        f"{marker}<p>[判断] 旧池中军仍保持健康。</p>",
    )

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_capacity_health",
    )
    assert error.section in {"s2", "s5"}


def test_trend_pool_identity_cannot_replace_capacity_metadata(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = (
        '<h3>中军健康度</h3><table data-capacity-health="v1">'
        "<tbody><tr data-tier=\"core\" data-source=\"trend_leader_pool\">"
        "<td>趋势池成员</td></tr></tbody></table>"
    )

    _assert_report_error(
        assembler,
        _capacity_health(html, table),
        "invalid_capacity_health",
    )


def test_capacity_health_requires_table_immediately_after_heading(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _capacity_table(_capacity_row()).replace(
        "</h3><table", "</h3><p>趋势池说明。</p><table", 1
    )

    _assert_report_error(
        assembler,
        _capacity_health(html, table),
        "invalid_capacity_health",
    )


def test_capacity_health_empty_table_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    empty = _capacity_table()

    _assert_report_error(
        assembler,
        _capacity_health(html, empty),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f' data-as-of="{DATE}"', ""),
        (' data-source-status="complete"', ""),
        (f'data-as-of="{DATE}"', 'data-as-of="not-a-date"'),
        (f'data-as-of="{DATE}"', 'data-as-of="2026-07-17"'),
        ('data-source-status="complete"', 'data-source-status="unknown"'),
    ],
)
def test_capacity_health_no_data_requires_valid_provenance(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid_state = _capacity_no_data().replace(old, new, 1)

    error = _assert_report_error(
        assembler,
        _capacity_health(html, invalid_state),
        "invalid_capacity_health",
    )
    assert error.section == "s5"


def test_capacity_health_no_data_accepts_complete_source_status(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    assembler.validate_report(_capacity_health(html, _capacity_no_data()))


@pytest.mark.parametrize("source_status", ["partial", "failed"])
def test_capacity_health_no_data_rejects_incomplete_source_status(
    assembler, tmp_path, source_status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _capacity_health(html, _capacity_no_data(source_status=source_status)),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize("source_status", ["partial", "failed"])
def test_capacity_health_missing_data_requires_visible_ops_notice(
    assembler, tmp_path, source_status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    missing = _capacity_health(
        html,
        _capacity_missing_data(source_status=source_status),
    )

    _assert_report_error(assembler, missing, "invalid_capacity_health")
    _assert_report_error(
        assembler,
        _visible(missing, "<p hidden>[事实] 容量排名数据不完整。</p>"),
        "invalid_capacity_health",
    )
    _assert_report_error(
        assembler,
        _visible(missing, '<p class="toc">[事实] 容量排名数据不完整。</p>'),
        "invalid_capacity_health",
    )
    assembler.validate_report(_capacity_ops_notice(missing))


@pytest.mark.parametrize(
    "state",
    [
        _capacity_missing_data(source_status="complete"),
        _capacity_missing_data(text="[事实] 本日无可确认容量中军"),
        _capacity_missing_data(date="not-a-date"),
        _capacity_missing_data(date="2026-07-17"),
    ],
)
def test_capacity_health_missing_data_requires_exact_state(
    assembler, tmp_path, state
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _capacity_ops_notice(_capacity_health(html, state))

    _assert_report_error(assembler, report, "invalid_capacity_health")


def test_capacity_health_requires_exact_unique_no_data_state(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    wrong_text = _capacity_no_data(text="[事实] 本日无新增中军")
    _assert_report_error(
        assembler,
        _capacity_health(html, wrong_text),
        "invalid_capacity_health",
    )

    duplicate = _capacity_no_data() * 2
    _assert_report_error(
        assembler,
        _capacity_health(html, duplicate),
        "invalid_capacity_health",
    )


def test_capacity_health_requires_exactly_one_structured_table(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    duplicate = _capacity_table(_capacity_row()) * 2

    _assert_report_error(
        assembler,
        _capacity_health(html, duplicate),
        "invalid_capacity_health",
    )


@pytest.mark.parametrize(
    ("tier", "market_rank", "direction_rank", "top50_days"),
    [
        ("core", 30, 2, 0),
        ("candidate", 50, 2, 0),
    ],
)
def test_capacity_health_accepts_qualified_core_and_candidate_rows(
    assembler,
    tmp_path,
    tier,
    market_rank,
    direction_rank,
    top50_days,
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    row = _capacity_row(
        tier=tier,
        market_rank=market_rank,
        direction_rank=direction_rank,
        top50_days=top50_days,
    )

    assembler.validate_report(_capacity_health(html, _capacity_table(row)))


def test_capacity_health_no_qualified_items_uses_explicit_text_without_table(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = html

    assembler.validate_report(report)
    s5, _ = _extract_section(report, "s5")
    assert "本日无可确认容量中军" in s5
    assert f'data-as-of="{DATE}"' in s5
    assert 'data-source-status="complete"' in s5
    assert 'data-capacity-health="v1"' not in s5


def test_structural_validation_may_omit_capacity_manifest(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    assembler.validate_report(html)
    assembler.validate_report(html, capacity_manifest=_capacity_manifest())


def test_capacity_manifest_accepts_exact_html_row_match(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _capacity_health(
        html,
        _capacity_table(_capacity_row()),
    )
    manifest = _capacity_manifest(rows=[_capacity_manifest_row()])

    assembler.validate_report(report, capacity_manifest=manifest)


@pytest.mark.parametrize(
    ("visible_old", "visible_new"),
    [
        ("<td>容量标的</td>", "<td>伪造名称</td>"),
        ("<td>电子</td>", "<td>传媒</td>"),
        ("<td>core</td>", "<td>candidate</td>"),
        ("<td>20</td>", "<td>999</td>"),
        ("<td>1</td>", "<td>9</td>"),
        ("<td>0</td>", "<td>5</td>"),
    ],
)
def test_capacity_manifest_rejects_visible_cells_that_disagree_with_metadata(
    assembler,
    tmp_path,
    visible_old,
    visible_new,
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _capacity_health(html, _capacity_table(_capacity_row()))
    report = _replace_once(report, visible_old, visible_new)
    manifest = _capacity_manifest(rows=[_capacity_manifest_row()])

    error = _assert_report_error(
        assembler,
        report,
        capacity_manifest=manifest,
    )
    assert error.section == "s5"


@pytest.mark.parametrize(
    "mismatch",
    ["row_set", "rank", "tier", "as_of", "universe"],
)
def test_capacity_manifest_rejects_html_sidecar_mismatch(
    assembler, tmp_path, mismatch
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _capacity_health(html, _capacity_table(_capacity_row()))
    row = _capacity_manifest_row()
    manifest_kwargs: dict = {"rows": [row]}
    if mismatch == "row_set":
        manifest_kwargs["rows"] = [
            _capacity_manifest_row(code="000002.SZ", name="另一标的")
        ]
    elif mismatch == "rank":
        row["market_rank"] = 21
    elif mismatch == "tier":
        row["tier"] = "candidate"
        row["market_rank"] = 40
    elif mismatch == "as_of":
        manifest_kwargs["as_of"] = "2026-07-15"
    elif mismatch == "universe":
        manifest_kwargs["universe_count"] = 4_999
    manifest = _capacity_manifest(**manifest_kwargs)

    _assert_report_error(
        assembler,
        report,
        "capacity_manifest_mismatch",
        capacity_manifest=manifest,
    )


@pytest.mark.parametrize(
    "invalid_case",
    ["schema", "future_as_of", "status", "universe", "duplicate_code"],
)
def test_capacity_manifest_rejects_invalid_payload(
    assembler, tmp_path, invalid_case
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    manifest = _capacity_manifest()
    if invalid_case == "schema":
        manifest["schema"] = "capacity-health-v0"
    elif invalid_case == "future_as_of":
        manifest = _capacity_manifest(as_of="2026-07-17")
    elif invalid_case == "status":
        manifest["status"] = "partial"
    elif invalid_case == "universe":
        manifest["market_universe_count"] = 3_999
    elif invalid_case == "duplicate_code":
        manifest = _capacity_manifest(
            rows=[
                _capacity_manifest_row(),
                _capacity_manifest_row(market_rank=21),
            ]
        )

    _assert_report_error(
        assembler,
        html,
        "invalid_capacity_manifest",
        capacity_manifest=manifest,
    )


def test_capacity_manifest_rejects_cross_month_stale_as_of(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    stale_as_of = "2026-06-30"
    report = _capacity_health(html, _capacity_no_data(date=stale_as_of))
    manifest = _capacity_manifest(
        as_of=stale_as_of,
        rank_trade_dates=[
            "2026-06-24",
            "2026-06-25",
            "2026-06-26",
            "2026-06-29",
            stale_as_of,
        ],
    )

    error = _assert_report_error(
        assembler,
        report,
        capacity_manifest=manifest,
    )
    assert error.section == "s5"


def test_capacity_manifest_rejects_weekend_rank_dates(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    manifest = _capacity_manifest(
        rank_trade_dates=[
            "2026-07-12",  # Sunday
            "2026-07-13",
            "2026-07-14",
            "2026-07-15",
            DATE,
        ]
    )

    error = _assert_report_error(
        assembler,
        html,
        capacity_manifest=manifest,
    )
    assert error.section == "s5"


def test_build_capacity_manifest_uses_market_rank_tiers_and_five_day_counts(
    capacity_manifest_builder, monkeypatch
):
    monkeypatch.setattr(
        capacity_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    provider = _fake_capacity_provider()

    manifest = capacity_manifest_builder.build_manifest(
        DATE,
        DATE,
        ["通信设备", "半导体", "电力"],
        provider=provider,
    )

    assert manifest["complete"] is True
    assert manifest["market_universe_count"] == 4_000
    assert [item["id"] for item in manifest["directions"]] == [
        "通信设备",
        "半导体",
        "电力",
    ]
    assert manifest["rank_trade_dates"] == list(CAPACITY_TRADE_DATES)
    rows_by_code = {row["ts_code"]: row for row in manifest["rows"]}
    assert set(rows_by_code) == {
        "000001.SZ",
        "000002.SZ",
        "000031.SZ",
        "000032.SZ",
        "000040.SZ",
        "000041.SZ",
    }

    # 全市场同成交额时按 ts_code 稳定破同分，不能由 provider 返回顺序决定。
    assert rows_by_code["000001.SZ"]["market_rank"] == 1
    assert rows_by_code["000002.SZ"]["market_rank"] == 2
    assert rows_by_code["000001.SZ"]["tier"] == "core"
    assert rows_by_code["000031.SZ"]["market_rank"] == 31
    assert rows_by_code["000031.SZ"]["direction_rank"] == 1
    assert rows_by_code["000031.SZ"]["tier"] == "candidate"
    assert rows_by_code["000031.SZ"]["top50_days"] == 3
    assert rows_by_code["000032.SZ"]["top50_days"] == 5
    assert provider.calls.count(("market", DATE)) == 2
    assert len([call for call in provider.calls if call[0] == "market"]) == 6
    assert ("industry", None) in provider.calls
    assert ("calendar", DATE) in provider.calls


def test_build_capacity_manifest_rejects_more_than_three_directions(
    capacity_manifest_builder, monkeypatch
):
    monkeypatch.setattr(
        capacity_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    provider = _fake_capacity_provider()

    with pytest.raises(ValueError, match="1-3"):
        capacity_manifest_builder.build_manifest(
            DATE,
            DATE,
            ["通信设备", "半导体", "电力", "银行"],
            provider=provider,
        )

    assert provider.calls == []


@pytest.mark.parametrize(
    ("provider_kwargs", "message"),
    [
        ({"market_count": 3_999}, "全市场行情仅 3999 行"),
        ({"industry_count": 3_999}, "申万二级成员映射不完整"),
        (
            {"incomplete_history_date": CAPACITY_TRADE_DATES[0]},
            rf"{CAPACITY_TRADE_DATES[0]} 全市场行情不完整",
        ),
    ],
)
def test_build_capacity_manifest_fails_closed_on_incomplete_sources(
    capacity_manifest_builder, monkeypatch, provider_kwargs, message
):
    monkeypatch.setattr(
        capacity_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    provider = _fake_capacity_provider(**provider_kwargs)

    with pytest.raises(capacity_manifest_builder.ManifestBuildError, match=message):
        capacity_manifest_builder.build_manifest(
            DATE,
            DATE,
            ["通信设备"],
            provider=provider,
        )


def test_build_capacity_manifest_rejects_market_truncation_against_reliable_baseline(
    capacity_manifest_builder, monkeypatch
):
    monkeypatch.setattr(
        capacity_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    provider = _fake_capacity_provider(
        market_count=4_000,
        industry_count=5_522,
    )

    with pytest.raises(
        capacity_manifest_builder.ManifestBuildError,
        match="全市场|覆盖|基线|不完整",
    ):
        capacity_manifest_builder.build_manifest(
            DATE,
            DATE,
            ["通信设备"],
            provider=provider,
        )


def test_build_capacity_manifest_rejects_insufficient_industry_mapping_coverage(
    capacity_manifest_builder, monkeypatch
):
    monkeypatch.setattr(
        capacity_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    provider = _fake_capacity_provider(
        market_count=5_522,
        industry_count=4_000,
    )

    with pytest.raises(
        capacity_manifest_builder.ManifestBuildError,
        match="申万|映射|覆盖|不完整",
    ):
        capacity_manifest_builder.build_manifest(
            DATE,
            DATE,
            ["通信设备"],
            provider=provider,
        )


def test_build_capacity_manifest_requires_five_open_trade_dates(
    capacity_manifest_builder, monkeypatch
):
    monkeypatch.setattr(
        capacity_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    provider = _fake_capacity_provider()
    provider.trade_dates = CAPACITY_TRADE_DATES[1:]

    with pytest.raises(
        capacity_manifest_builder.ManifestBuildError,
        match="最近 5 个开放日",
    ):
        capacity_manifest_builder.build_manifest(
            DATE,
            DATE,
            ["通信设备"],
            provider=provider,
        )


def test_build_capacity_manifest_loads_previous_year_for_last_five_trade_dates(
    capacity_manifest_builder, monkeypatch
):
    monkeypatch.setattr(
        capacity_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    cross_year_dates = (
        "2026-12-29",
        "2026-12-30",
        "2026-12-31",
        "2027-01-04",
        "2027-01-05",
    )
    provider = _YearScopedCapacityProvider(
        quotes_by_date={
            trade_date: _fake_market_rows()
            for trade_date in cross_year_dates
        },
        industry_map=_fake_industry_map(),
        trade_dates=cross_year_dates,
    )

    manifest = capacity_manifest_builder.build_manifest(
        "2027-01-05",
        "2027-01-05",
        ["通信设备"],
        provider=provider,
    )

    assert manifest["rank_trade_dates"] == list(cross_year_dates)
    assert any(
        call[0] == "calendar" and str(call[1]).startswith("2026-")
        for call in provider.calls
    )


def test_calculate_new_high_structure_uses_adjusted_strict_breakouts_and_listing_age(
    new_high_manifest_builder,
):
    trade_dates, normalized_by_date, _, _ = _synthetic_new_high_inputs(
        new_high_manifest_builder
    )
    manifest = _calculate_synthetic_new_high_manifest(new_high_manifest_builder)

    assert normalized_by_date[DATE]["000005.SZ"]["adj_high"] == 12.0
    assert manifest["basis"] == "rolling-adjusted-high"
    assert manifest["prev_as_of"] == trade_dates[-2]
    assert "000005.SZ" in manifest["current_codes"]["250"]
    assert "000004.SZ" not in manifest["current_codes"]["60"]
    assert all(
        "000006.SZ" not in manifest["current_codes"][str(window)]
        for window in (60, 120, 250)
    )


def test_calculate_new_high_structure_preserves_window_nesting(
    new_high_manifest_builder,
):
    manifest = _calculate_synthetic_new_high_manifest(new_high_manifest_builder)
    current = manifest["current_codes"]

    assert current["60"] == [
        "000001.SZ",
        "000002.SZ",
        "000003.SZ",
        "000005.SZ",
        "000007.SZ",
    ]
    assert current["120"] == ["000002.SZ", "000003.SZ", "000005.SZ"]
    assert current["250"] == ["000003.SZ", "000005.SZ"]
    assert manifest["counts"]["60"]["current"] == 5
    assert manifest["counts"]["120"]["current"] == 3
    assert manifest["counts"]["250"]["current"] == 2
    assert (
        manifest["counts"]["60"]["current"]
        >= manifest["counts"]["120"]["current"]
        >= manifest["counts"]["250"]["current"]
    )


def test_calculate_new_high_structure_builds_sector_cr3_and_representatives(
    new_high_manifest_builder,
):
    manifest = _calculate_synthetic_new_high_manifest(new_high_manifest_builder)

    assert manifest["sectors"][0] == {
        "industry": "通信设备",
        "count": 2,
        "share_pct": 40.0,
    }
    assert manifest["sector_cr3_pct"] == 80.0
    assert len(manifest["sectors"]) == 4
    assert [item["ts_code"] for item in manifest["representatives"]] == [
        "000005.SZ",
        "000003.SZ",
        "000001.SZ",
        "000002.SZ",
        "000007.SZ",
    ]
    assert manifest["representatives"][0] == {
        "ts_code": "000005.SZ",
        "name": "复权突破",
        "industry": "医疗服务",
        "amount_yi": 9.0,
        "pct_chg": 2.0,
        "windows": [60, 120, 250],
    }


def test_normalize_new_high_day_fails_closed_on_missing_adjustment_factors(
    new_high_manifest_builder,
):
    quotes = [
        {"ts_code": "000001.SZ", "high": 10.0},
        {"ts_code": "000002.SZ", "high": 10.0},
    ]
    factors = [{"ts_code": "000001.SZ", "adj_factor": 1.0}]

    with pytest.raises(
        new_high_manifest_builder.ManifestBuildError,
        match="复权因子覆盖率",
    ):
        new_high_manifest_builder._normalize_day(quotes, factors)


@pytest.mark.parametrize(
    ("provider_kwargs", "message", "last_call"),
    [
        ({"calendar_count": 250}, "251 个开放日", "calendar"),
        ({"industry_count": 3_999}, "申万二级成员映射不完整", "industry"),
        ({"basic_count": 3_999}, "上市日期基线不完整", "basic"),
    ],
)
def test_build_new_high_manifest_fails_closed_before_market_fetch(
    new_high_manifest_builder,
    monkeypatch,
    provider_kwargs,
    message,
    last_call,
):
    monkeypatch.setattr(
        new_high_manifest_builder,
        "_provider",
        lambda: pytest.fail("不得调用真实行情 provider"),
    )
    provider = _FakeNewHighBoundaryProvider(**provider_kwargs)

    with pytest.raises(
        new_high_manifest_builder.ManifestBuildError,
        match=message,
    ):
        new_high_manifest_builder.build_manifest(
            DATE,
            DATE,
            provider=provider,
            workers=1,
        )

    assert provider.calls[-1] == last_call


def test_new_high_failure_manifest_is_explicit_and_non_complete(
    new_high_manifest_builder,
):
    manifest = new_high_manifest_builder._failure_manifest(
        DATE,
        DATE,
        "行情缺失",
    )

    assert manifest["status"] == "failed"
    assert manifest["complete"] is False
    assert manifest["basis"] == "rolling-adjusted-high"
    assert manifest["market_count"] == 0
    assert manifest["counts"] == {}
    assert manifest["sectors"] == []
    assert manifest["representatives"] == []
    assert manifest["errors"] == ["行情缺失"]


def test_load_new_high_manifest_accepts_complete_sidecar(assembler, tmp_path):
    payload = _new_high_manifest(with_data=True)
    path = _write_new_high_manifest(tmp_path, payload=payload)

    assert assembler.load_new_high_structure_manifest(path, DATE) == payload


@pytest.mark.parametrize(
    "invalid_case",
    [
        "schema",
        "report_date",
        "as_of",
        "prev_as_of",
        "status",
        "basis",
        "count",
        "market",
        "daily_coverage",
        "sector",
        "representative",
    ],
)
def test_load_new_high_manifest_rejects_invalid_payload(
    assembler, tmp_path, invalid_case
):
    payload = _new_high_manifest(with_data=True)
    if invalid_case == "schema":
        payload["schema"] = "rolling-new-high-structure-v0"
    elif invalid_case == "report_date":
        payload["report_date"] = "2026-07-15"
    elif invalid_case == "as_of":
        payload["as_of"] = "2026-07-17"
    elif invalid_case == "prev_as_of":
        payload["prev_as_of"] = payload["as_of"]
    elif invalid_case == "status":
        payload["status"] = "partial"
    elif invalid_case == "basis":
        payload["basis"] = "rolling-high"
    elif invalid_case == "count":
        payload["counts"]["120"]["current"] = 6
    elif invalid_case == "market":
        payload["market_count"] = 3_999
    elif invalid_case == "daily_coverage":
        first_day = payload["trade_dates"][0]
        payload["daily_market_counts"][first_day] = 4_000
        payload["daily_market_coverage_min"] = 0.8
    elif invalid_case == "sector":
        payload["sectors"][0]["count"] = 3
    elif invalid_case == "representative":
        payload["representatives"][0]["ts_code"] = "999999.SZ"
    path = _write_new_high_manifest(
        tmp_path,
        payload=payload,
        name=f"invalid-{invalid_case}.json",
    )

    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.load_new_high_structure_manifest(path, DATE)

    assert caught.value.code == "invalid_new_high_manifest"
    assert caught.value.section == "s5"


def test_new_high_manifest_matches_complete_html_table(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _new_high_manifest_table()

    assembler.validate_report(
        _with_complete_new_high_manifest_contract(html, table),
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=_new_high_manifest(with_data=True),
    )


def test_new_high_manifest_rejects_verdict_that_contradicts_sidecar(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _with_complete_new_high_manifest_contract(
        html, _new_high_manifest_table()
    )
    report = report.replace(
        "60/120/250 日滚动新高为 5/3/2",
        "60/120/250 日滚动新高为 999/998/997",
        1,
    )

    _assert_report_error(
        assembler,
        report,
        "new_high_manifest_mismatch",
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=_new_high_manifest(with_data=True),
    )


@pytest.mark.parametrize(
    "hidden_prefix",
    (
        "hidden ",
        'aria-hidden="true" ',
        'style="display:none" ',
        'class="back-to-top" ',
    ),
)
def test_new_high_manifest_rejects_explicitly_hidden_table(
    assembler, tmp_path, hidden_prefix
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    hidden_table = _new_high_manifest_table().replace(
        '<table data-new-high-structure="v1"',
        f'<table {hidden_prefix}data-new-high-structure="v1"',
        1,
    )

    _assert_report_error(
        assembler,
        _with_complete_new_high_manifest_contract(html, hidden_table),
        "invalid_new_high_structure",
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=_new_high_manifest(with_data=True),
    )


def test_new_high_manifest_ignores_hidden_correct_values(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _new_high_manifest_table()
    table = table.replace("5 / 3 / 2", "999 / 998 / 997", 1)
    table = table.replace("4 / 2 / 1", "996 / 995 / 994", 1)
    hidden_truth = (
        '<span hidden>5/3/2 4/2/1 CR3 80.0% '
        '重合 2 延续率 50.00% 换手率 60.00% '
        '通信设备 医疗服务 半导体 代表一 代表二 代表三 代表四 代表五</span>'
    )
    table = table.replace("</tbody>", f"{hidden_truth}</tbody>", 1)

    _assert_report_error(
        assembler,
        _with_complete_new_high_manifest_contract(html, table),
        "new_high_manifest_mismatch",
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=_new_high_manifest(with_data=True),
    )


@pytest.mark.parametrize(
    "table_kwargs",
    [
        {"date": "2026-07-15", "prev_date": "2026-07-14"},
        {"market_count": 5_001},
        {"current_60": 4},
        {"current_120": 2},
        {"current_250": 1},
        {"prev_60": 3},
        {"prev_120": 1},
        {"prev_250": 0},
    ],
)
def test_new_high_manifest_rejects_html_metadata_mismatch(
    assembler, tmp_path, table_kwargs
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _new_high_manifest_table(**table_kwargs)

    _assert_report_error(
        assembler,
        _new_high_structure(html, table),
        "new_high_manifest_mismatch",
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=_new_high_manifest(with_data=True),
    )


def test_incomplete_new_high_manifest_requires_missing_data_html(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    failed_manifest = _new_high_manifest(complete=False)

    _assert_report_error(
        assembler,
        html,
        "new_high_manifest_mismatch",
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=failed_manifest,
    )

    missing = _new_high_structure(
        html,
        _new_high_structure_state(
            state="missing-data",
            source_status="failed",
        ),
    )
    missing = _replace_once(
        missing,
        _new_high_structure_verdict(),
        _new_high_structure_verdict(
            text="[判断] 滚动新高结构数据不完整，本日无法判定。"
        ),
    )
    assembler.validate_report(
        _new_high_ops_notice(missing),
        capacity_manifest=_capacity_manifest(),
        new_high_manifest=failed_manifest,
    )


def test_new_high_structure_accepts_complete_rolling_high_table(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _new_high_structure_table(_new_high_structure_row())

    assembler.validate_report(_new_high_structure(html, table))


def test_new_high_structure_accepts_exact_complete_none_state(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    assembler.validate_report(html)


@pytest.mark.parametrize("source_status", ["partial", "failed"])
def test_new_high_structure_missing_data_requires_visible_ops_notice(
    assembler, tmp_path, source_status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    missing = _new_high_structure(
        html,
        _new_high_structure_state(
            state="missing-data",
            source_status=source_status,
        ),
    )

    _assert_report_error(assembler, missing, "invalid_new_high_structure")
    _assert_report_error(
        assembler,
        _new_high_ops_notice(missing, hidden=True),
        "invalid_new_high_structure",
    )
    _assert_report_error(
        assembler,
        _new_high_ops_notice(missing, css_hidden=True),
        "invalid_new_high_structure",
    )
    assembler.validate_report(_new_high_ops_notice(missing))


@pytest.mark.parametrize(
    "invalid_verdict",
    [
        "",
        _new_high_structure_verdict() * 2,
        _new_high_structure_verdict().replace("<p ", "<p hidden ", 1),
        _new_high_structure_verdict().replace(
            "<p ", '<p class="toc" ', 1
        ),
    ],
)
def test_new_high_structure_verdict_must_be_unique_and_default_visible(
    assembler, tmp_path, invalid_verdict
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        _new_high_structure_verdict(),
        invalid_verdict,
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_new_high_structure",
    )


def test_new_high_structure_contract_must_stay_in_s5(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    verdict = _new_high_structure_verdict()
    state = _new_high_structure_state()
    without_contract = _replace_once(_replace_once(html, verdict, ""), state, "")
    moved = _replace_once(
        without_contract,
        "<h2>② 板块</h2>",
        f"<h2>② 板块</h2>{verdict}{state}",
    )

    _assert_report_error(
        assembler,
        moved,
        "invalid_new_high_structure",
    )


@pytest.mark.parametrize(
    "invalid_structure",
    [
        "",
        _new_high_structure_state() * 2,
        (
            _new_high_structure_state()
            + _new_high_structure_table(_new_high_structure_row())
        ),
    ],
)
def test_new_high_structure_requires_exactly_one_table_none_or_missing(
    assembler, tmp_path, invalid_structure
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _new_high_structure(html, invalid_structure),
        "invalid_new_high_structure",
    )


@pytest.mark.parametrize(
    "table_kwargs",
    [
        {"source_status": "partial"},
        {"date": "not-a-date"},
        {"date": "2026-07-17"},
        {"prev_date": "not-a-date"},
        {"prev_date": DATE},
        {"market_count": 3_999},
        {"market_count": "not-an-int"},
        {"current_60": -1},
        {"current_120": -1},
        {"current_250": -1},
        {"prev_60": -1},
        {"prev_120": -1},
        {"prev_250": -1},
        {"current_60": "not-an-int"},
        {"basis": "forward-adjusted-high"},
    ],
)
def test_new_high_structure_table_rejects_fake_complete_or_invalid_metadata(
    assembler, tmp_path, table_kwargs
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _new_high_structure_table(
        _new_high_structure_row(),
        **table_kwargs,
    )

    _assert_report_error(
        assembler,
        _new_high_structure(html, table),
        "invalid_new_high_structure",
    )


@pytest.mark.parametrize(
    "attribute",
    [
        f'data-as-of="{DATE}"',
        'data-prev-as-of="2026-07-15"',
        'data-source-status="complete"',
        'data-market-count="5000"',
        'data-current-60-count="44"',
        'data-current-120-count="25"',
        'data-current-250-count="19"',
        'data-prev-60-count="71"',
        'data-prev-120-count="38"',
        'data-prev-250-count="27"',
        'data-basis="rolling-adjusted-high"',
    ],
)
def test_new_high_structure_table_requires_all_rolling_high_metadata(
    assembler, tmp_path, attribute
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _new_high_structure_table(_new_high_structure_row())
    invalid_table = _replace_once(table, f" {attribute}", "")

    _assert_report_error(
        assembler,
        _new_high_structure(html, invalid_table),
        "invalid_new_high_structure",
    )


@pytest.mark.parametrize(
    "table",
    [
        _new_high_structure_table(),
        _new_high_structure_table(
            _new_high_structure_row(),
            include_header=False,
        ),
        _new_high_structure_table("<tr></tr>"),
    ],
)
def test_new_high_structure_table_requires_header_and_nonempty_data_row(
    assembler, tmp_path, table
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _new_high_structure(html, table),
        "invalid_new_high_structure",
    )


@pytest.mark.parametrize(
    "state",
    [
        _new_high_structure_state(source_status="partial"),
        _new_high_structure_state(source_status="failed"),
        _new_high_structure_state(date="2026-07-17"),
        _new_high_structure_state(text="[事实] 本日无新增"),
        _new_high_structure_state(
            state="missing-data",
            source_status="complete",
        ),
    ],
)
def test_new_high_structure_none_and_missing_states_cannot_fake_complete(
    assembler, tmp_path, state
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _new_high_structure(html, state)
    if state.find('="missing-data"') >= 0:
        report = _new_high_ops_notice(report)

    _assert_report_error(
        assembler,
        report,
        "invalid_new_high_structure",
    )


def test_s1_big_picture_contract_cannot_be_silently_omitted(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        ' data-big-picture="verdict"',
        "",
    )

    error = _assert_report_error(
        assembler,
        invalid,
        "invalid_big_picture",
    )
    assert error.section == "s1"


def test_s1_big_picture_verdict_must_name_all_required_dimensions(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        "[判断] 大势仍需结合大类资产、外汇与掉期共同确认。",
        "[判断] 大势仍需结合境内指数共同确认。",
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_big_picture",
    )


@pytest.mark.parametrize(("xau_symbol", "xau_time"), [
    ("fx_sxauusd", f"{DATE}T19:59:00+08:00"),
    ("hf_GC", f"{DATE}T19:59:00+08:00"),
    ("fx_sxauusd", "2026-07-17T19:59:00+08:00"),
])
def test_post_asset_quotes_are_read_from_fact_day_inside_cross_asset_evidence(assembler, tmp_path, xau_symbol, xau_time):
    import yaml

    paths = _write_chunks(tmp_path / "chunks")
    daily = tmp_path / "daily"
    path = daily / DATE / "post-market.yaml"
    path.parent.mkdir(parents=True)
    brent = {
        "status": "ok", "as_of": DATE, "quote_time": f"{DATE}T19:59:00+08:00",
        "symbol": "hf_OIL", "price": 83.4567, "change_pct": 1.24,
    }
    path.write_text(yaml.safe_dump({"date": DATE, "raw_data": {"cross_asset_quotes": {
        "_source": "sina:hq:post_asset_quotes",
        "_fetched_at": f"{DATE}T20:00:00+08:00",
        "brent": brent,
        "usd_index": dict(brent, symbol="DINIW", price=103.42, change_pct=-0.11),
        "xau_usd": dict(brent, symbol=xau_symbol, quote_time=xau_time, price=3700.11),
    }}}), encoding="utf-8")

    html = assembler.render_report(paths["head"].parent, DATE, fx_daily_dir=daily)
    assembler.validate_report(html)
    section, _ = _extract_section(html, "s1")
    assert section.count('data-post-asset-quotes="v1"') == 1
    assert re.search(r'data-cross-asset-context="v1".*?</table>\s*<table data-post-asset-quotes=', section, re.S)
    assert "83.4567 美元/桶" in section
    assert "103.42 点" in section
    assert "COMEX铜" in section
    ops, _ = _extract_section(html, "ops")
    if xau_symbol == "fx_sxauusd" and xau_time.startswith(DATE):
        assert "现货黄金（XAU/USD）</th><td>3,700.11 美元/盎司</td>" in section
        assert "大类资产盘后报价缺口" not in ops
    else:
        assert "现货黄金（XAU/USD）</th><td>缺失</td>" in section
        assert "3,700.11" not in section
        assert "大类资产盘后报价缺口" in ops
        assert "现货黄金（XAU/USD）" in ops


def test_etf_share_dates_are_rendered_from_the_fact_day_archive(assembler, tmp_path):
    import yaml

    paths = _write_chunks(tmp_path / "chunks")
    daily = tmp_path / "daily"
    path = daily / DATE / "post-market.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump({
        "date": DATE,
        "raw_data": {"etf_flow": [{
            "code": "510300", "as_of_date": "2026-07-15", "prev_date": "2026-07-14",
            "is_lagged": True, "shares_change_billion": 2.5,
        }]},
    }), encoding="utf-8")
    html = assembler.render_report(paths["head"].parent, DATE, fx_daily_dir=daily)
    assembler.validate_report(html)
    section, _ = _extract_section(html, "s1")
    assert section.count('data-etf-flow="v1"') == 1
    assert "截至 2026-07-15（T-1滞后）" in section
    assert "2026-07-14" in section


def test_s1_cross_asset_fetch_only_rows_cannot_forge_source_dates(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-source="test:commodity"\n              '
        'data-date-kind="fetch-only" data-source-date=""',
        'data-source="test:commodity"\n              '
        f'data-date-kind="fetch-only" data-source-date="{DATE}"',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_cross_asset_context",
    )


def test_s1_cross_asset_complete_requires_real_source_dates(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        f'data-reviewed-through="{DATE}" data-source-status="partial">',
        f'data-reviewed-through="{DATE}" data-source-status="complete">',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_cross_asset_context",
    )


def test_s1_cross_asset_primary_value_must_be_visible(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-primary-value="-0.15%"',
        'data-primary-value="+9.99%"',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_cross_asset_context",
    )


def test_s1_cross_asset_source_date_cannot_follow_observation_time(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-source="test:global-equity"\n              '
        f'data-date-kind="source-date" data-source-date="{DATE}"\n              '
        f'data-observed-at="{DATE} 07:00:00" data-status="ok"',
        'data-source="test:global-equity"\n              '
        f'data-date-kind="source-date" data-source-date="{DATE}"\n              '
        'data-observed-at="2026-07-15 07:00:00" data-status="ok"',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_cross_asset_context",
    )


def test_s1_big_picture_reviewed_through_must_match_report_date(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        f'data-big-picture="verdict" data-as-of="{DATE}" '
        f'data-reviewed-through="{DATE}"',
        f'data-big-picture="verdict" data-as-of="{DATE}" '
        'data-reviewed-through="2026-07-15"',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_big_picture",
    )


def test_s1_rmb_spot_mid_must_match_bid_ask_arithmetic_mean(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-mid="6.77225"',
        'data-mid="6.8000"',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_rmb_fx_observation",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            "https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/"
            "rfx-sp-quot.json",
            "https://example.com/rfx-sp-quot.json",
        ),
        (
            "中国货币网报价数据定盘：-1859.59",
            "中国货币网报价数据：-1859.59",
        ),
    ],
)
def test_s1_rmb_fx_requires_canonical_source_and_visible_fixing_semantics(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _replace_once(html, old, new),
        "invalid_rmb_fx_observation",
    )


def test_s1_rmb_fx_partial_preserves_one_valid_leg(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    partial = _replace_once(
        html,
        f'data-rmb-fx-observation="v1" data-as-of="{DATE}" '
        f'data-reviewed-through="{DATE}" data-source-status="complete"',
        f'data-rmb-fx-observation="v1" data-as-of="{DATE}" '
        f'data-reviewed-through="{DATE}" data-source-status="partial"',
    )
    missing_swap = f"""<tr data-fx-instrument="c-swap-1y"
              data-pair="USD/CNY" data-status="missing"
              data-price-kind="missing" data-tenor="1Y">
            <td>USD/CNY 1Y C-Swap</td><td>[事实] 数据缺失。</td>
          </tr>"""
    partial, replacements = re.subn(
        r'<tr data-fx-instrument="c-swap-1y".*?</tr>',
        missing_swap,
        partial,
        count=1,
        flags=re.S,
    )
    assert replacements == 1
    partial = _replace_once(
        partial,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        "<p>[事实] 人民币即期与1Y C-Swap数据不完整：掉期腿缺失。</p>",
    )

    assembler.validate_report(partial)


def test_s1_rmb_fx_partial_cannot_hide_two_complete_legs(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        f'data-rmb-fx-observation="v1" data-as-of="{DATE}" '
        f'data-reviewed-through="{DATE}" data-source-status="complete"',
        f'data-rmb-fx-observation="v1" data-as-of="{DATE}" '
        f'data-reviewed-through="{DATE}" data-source-status="partial"',
    )
    invalid = _replace_once(
        invalid,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        "<p>[事实] 人民币即期与1Y C-Swap数据不完整。</p>",
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_rmb_fx_observation",
    )


def test_s1_rmb_fx_chart_uses_eight_same_day_history_points(
    assembler, tmp_path
):
    chunks = tmp_path / "chunks"
    archive = tmp_path / "archive"
    _write_chunks(chunks)
    archive.mkdir()
    prior_dates = (
        "2026-07-07",
        "2026-07-08",
        "2026-07-09",
        "2026-07-10",
        "2026-07-13",
        "2026-07-14",
        "2026-07-15",
    )
    for prior_date in prior_dates:
        (archive / f"复盘_{prior_date}.html").write_text(
            _valid_chunks(prior_date)["s1"], encoding="utf-8"
        )

    html = assembler.render_report(chunks, DATE, fx_history_dir=archive)
    metrics = assembler.validate_report(html)

    assert 'data-rmb-fx-chart="v1"' in html
    assert 'data-point-count="8"' in html
    assert "在岸即期中值" in html
    assert "1Y C-Swap 全价" in html
    assert "掉期点（Pips）" in html
    assert metrics.sections["s1"].visible_chars > 0


def test_s1_rmb_fx_chart_rejects_hidden_or_unlabeled_series(
    assembler, tmp_path
):
    chunks = tmp_path / "chunks"
    archive = tmp_path / "archive"
    _write_chunks(chunks)
    archive.mkdir()
    for day in range(7, 16):
        prior_date = f"2026-07-{day:02d}"
        (archive / f"复盘_{prior_date}.html").write_text(
            _valid_chunks(prior_date)["s1"], encoding="utf-8"
        )
    html = assembler.render_report(chunks, DATE, fx_history_dir=archive)
    invalid = _replace_once(html, "即期买卖算术中值", "即期数值")

    _assert_report_error(assembler, invalid, "invalid_rmb_fx_chart")


def test_s3_emotion_leader_report_is_injected_with_fact_judgment_boundary(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=_emotion_leader_report(),
    )
    assembler.validate_report(html, wave_evidence_report=_emotion_leader_report())

    assert 'data-emotion-leader="v2"' in html
    assert "状态 partial" in html
    assert "今日晋级核心：哈药股份" in html
    assert "7.20% / <strong>强正反馈</strong>" in html
    assert "当期核心（含正/负反馈）：前 1 只 / 共 1 只" in html
    assert "新增二连板候选：北京文化" in html
    assert "[判断] 多波" in html
    assert "source_errors 共 1 条" in html
    assert 'data-emotion-node="v1"' in html
    s6, _ = _extract_section(html, "s6")
    assert 'data-emotion-node="v1"' in s6
    assert "[事实] 打开非ST连板高度" in s6
    assert "此前20个开放日最高4板" in s6
    assert "[判断] 哈药股份启动日2026-07-10列为情绪节点日候选" in s6
    assert "该线索不替代事件日历或市场/板块结构确认" in s6


def test_s3_emotion_change_five_part_card_is_assembler_owned(
    assembler, tmp_path, monkeypatch
):
    from services.emotion_leader import review_change

    _write_chunks(tmp_path)
    change = {
        "date": DATE,
        "previous_date": "2026-07-15",
        "status": "complete",
        "stage": "冰点后首次修复",
        "stop_signal": "增强",
        "new_cycle_signal": "中性",
        "facts": [
            "涨停30→45，跌停20→5，炸板率35.0%→20.0%",
            "首板24→36，二板及以上6→9，最高板4→5",
        ],
        "transitions": {
            "status": "complete",
            "missing": [],
            "rows": [
                {
                    "code": "600664.SH",
                    "name": "哈药股份",
                    "previous_pct": -4.0,
                    "previous_label": "负反馈",
                    "current_pct": 7.2,
                    "current_label": "强正反馈",
                    "transition": "repaired",
                }
            ],
        },
        "board": {
            "status": "ok",
            "sample_count": 2,
            "rows": [
                {
                    "code": "000001",
                    "name": "弱转强代表",
                    "open_pct": -3.0,
                    "close_pct": 5.0,
                    "outcome": "上涨",
                }
            ],
        },
        "errors": [],
        "current_report_status": "ok",
        "previous_report_status": "ok",
        "source_error_count": 0,
    }
    monkeypatch.setattr(review_change, "build", lambda *args, **kwargs: change)

    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=_emotion_leader_report(status="ok"),
    )
    assembler.validate_report(html, wave_evidence_report=_emotion_leader_report(status="ok"))

    s3, _ = _extract_section(html, "s3")
    assert 'data-emotion-change="v1"' in s3
    assert "阶段结论" in s3 and "止跌信号" in s3 and "新周期确认" in s3
    assert "代表个股" in s3 and "数据状态" in s3
    assert "[判断] 冰点后首次修复" in s3
    assert "哈药股份" in s3 and "弱转强代表" in s3


def test_s3_emotion_change_chunk_cannot_self_inject(assembler, tmp_path):
    paths = _write_chunks(tmp_path)
    paths["s456"].write_text(
        _replace_once(
            paths["s456"].read_text(encoding="utf-8"),
            '<section class="blk" id="s3">',
            '<section class="blk" id="s3"><p data-emotion-change="v1">重复</p>',
        ),
        encoding="utf-8",
    )

    with pytest.raises(assembler.ReportValidationError) as exc_info:
        assembler.render_report(tmp_path, DATE)
    assert exc_info.value.code == "duplicate_emotion_change"


def test_s3_emotion_height_chart_renders_twenty_report_days_and_keeps_true_zero(
    assembler, tmp_path
):
    chunks = tmp_path / "chunks"
    history = tmp_path / "emotion-history"
    _write_chunks(chunks)
    dates = _write_emotion_height_history(history)
    html = assembler.render_report(
        chunks,
        DATE,
        emotion_leader_report=_emotion_leader_report(status="ok"),
        emotion_history_dir=history,
        emotion_open_dates=dates,
    )
    assembler.validate_report(html, wave_evidence_report=_emotion_leader_report(status="ok"))

    s3, _ = _extract_section(html, "s3")
    assert 'data-emotion-height-chart="v1"' in s3
    assert 'data-source-status="complete"' in s3
    assert 'data-point-count="20"' in s3
    assert 'data-sample-count="20"' in s3
    assert 'data-height="0"' in s3
    assert ">0板<" in s3
    assert "缺失数据不按 0 补齐" in s3
    assert "最近非 ST 最高连板高度趋势" in s3


def test_s3_emotion_height_chart_breaks_line_for_missing_day_instead_of_zero(
    assembler, tmp_path
):
    chunks = tmp_path / "chunks"
    history = tmp_path / "emotion-history"
    _write_chunks(chunks)
    dates = _write_emotion_height_history(history, missing_index=7)
    html = assembler.render_report(
        chunks,
        DATE,
        emotion_leader_report=_emotion_leader_report(status="ok"),
        emotion_history_dir=history,
        emotion_open_dates=dates,
    )
    assembler.validate_report(html, wave_evidence_report=_emotion_leader_report(status="ok"))

    assert 'data-source-status="partial"' in _extract_section(html, "s3")[0]
    assert 'data-point-count="19"' in html
    assert 'data-sample-count="20"' in html
    assert (
        f'data-source-date="{dates[7]}" data-point-status="missing" data-height=""'
        in html
    )
    assert "—（缺失）" in html
    assert html.count('class="emotion-height-line"') == 2

    invalid = _replace_once(html, 'data-height=""', 'data-height="0"')
    _assert_report_error(
        assembler,
        invalid,
        "invalid_emotion_height_chart",
    )


def test_height_uses_today_fact_even_when_breakthrough_window_is_missing(assembler, tmp_path):
    import json
    day = "2026-10-23"
    payload = {"date": day, "height_breakthrough": {"status": "missing-data"},
               "current_height": {"as_of": day, "source_status": "complete", "current_max_height": 6}}
    assert assembler._emotion_height_point(payload, day).height == 6
    payload["current_height"]["as_of"] = "2026-10-22"
    assert assembler._emotion_height_point(payload, day).height is None
    # Legacy daily JSON lacks the new field; same-day raw facts recover the chart.
    folder = tmp_path / day
    folder.mkdir()
    (folder / "post-market.yaml").write_text(json.dumps({"date": day, "raw_data": {
        "limit_up": {"count": 1, "stocks": [{"code": "000001.SZ", "name": "甲", "limit_times": 6}]}}}))
    points, status = assembler._load_emotion_height_points(
        None, "2026-10-25", tmp_path / "emotion-leader", [day], daily_dir=tmp_path)
    assert points[0].height == 6 and status == "complete"
    assert points[0].source == "post-market.yaml:limit_up"


def test_height_calendar_requires_report_day_and_contiguous_closed_tail(assembler, tmp_path):
    import sqlite3
    db = tmp_path / "calendar.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE trade_calendar(date TEXT, is_open INTEGER)")
        conn.executemany("INSERT INTO trade_calendar VALUES (?,?)", [
            ("2026-10-22", 1), ("2026-10-23", 1)])
    assert assembler.load_emotion_open_dates(db, "2026-10-25") is None
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO trade_calendar VALUES ('2026-10-25',0)")
    assert assembler.load_emotion_open_dates(db, "2026-10-25") is None
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO trade_calendar VALUES ('2026-10-24',0)")
    assert assembler.load_emotion_open_dates(db, "2026-10-25") == ("2026-10-22", "2026-10-23")


def test_s3_emotion_height_chart_insufficient_history_is_explicit(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=_emotion_leader_report(status="ok"),
    )
    assembler.validate_report(html, wave_evidence_report=_emotion_leader_report(status="ok"))

    s3, _ = _extract_section(html, "s3")
    assert 'data-emotion-height-chart="missing-data"' in s3
    assert assembler.EMOTION_HEIGHT_CHART_MISSING_TEXT in s3


def test_s3_emotion_height_chart_chunk_cannot_self_inject(
    assembler, tmp_path
):
    paths = _write_chunks(tmp_path)
    paths["s456"].write_text(
        _replace_once(
            paths["s456"].read_text(encoding="utf-8"),
            '<section class="blk" id="s3">',
            '<section class="blk" id="s3"><p data-emotion-height-chart="missing-data">重复</p>',
        ),
        encoding="utf-8",
    )

    with pytest.raises(assembler.ReportValidationError) as exc_info:
        assembler.render_report(tmp_path, DATE)
    assert exc_info.value.code == "duplicate_emotion_height_chart"


def test_s3_emotion_leader_keeps_negative_feedback_core_ahead_of_five_pct_gate(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    payload = _emotion_leader_report(status="ok")
    negative_core = {
        **payload["active"][0],
        "code": "001258.SZ",
        "name": "立新能源",
        "max_height": 6,
        "launch_date": "2026-07-16",
        "today_pct_chg": -2.95,
        "current_state": "震荡",
        "new_peak_today": False,
    }
    positive_lower_core = {
        **payload["active"][0],
        "code": "000001.SZ",
        "name": "低辨识度涨停票",
        "max_height": 3,
        "launch_date": "2026-08-10",
        "today_pct_chg": 10.0,
        "current_state": "涨停",
        "new_peak_today": True,
    }
    negative_core["last_limit_up_date"] = DATE
    payload["tracking_calendar"] = [{"date": DATE, "is_open": 1}]
    payload["active"] = [positive_lower_core, negative_core]
    payload["summary"]["active_count"] = 2
    payload["summary"]["today_limit_up_count"] = 1
    payload["summary"]["new_peak_count"] = 1
    payload["refresh"]["metric_refresh_count"] = 2

    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=payload,
    )
    assembler.validate_report(html, wave_evidence_report=payload)

    assert html.index("立新能源") < html.index("低辨识度涨停票")
    assert 'data-feedback="负反馈"' in html
    assert "-2.95% / <strong>负反馈</strong>" in html


def test_s6_emotion_node_none_is_rendered_as_objective_non_trigger(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    payload = _emotion_leader_report(status="ok")
    payload["height_breakthrough"] = {
        "status": "none",
        "source_status": "complete",
        "as_of": DATE,
        "lookback_open_days": 20,
        "previous_window_start": "2026-06-18",
        "previous_window_end": "2026-07-15",
        "current_max_height": 4,
        "previous_max_height": 5,
        "leaders": [],
    }
    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=payload,
    )
    assembler.validate_report(html, wave_evidence_report=payload)

    s6, _ = _extract_section(html, "s6")
    assert 'data-emotion-node="none"' in s6
    assert assembler.EMOTION_NODE_NONE_TEXT in s6
    assert "情绪节点日候选" not in s6


def test_s6_emotion_node_missing_evidence_fails_closed(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    payload = _emotion_leader_report(status="ok")
    payload.pop("height_breakthrough")
    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=payload,
    )
    assembler.validate_report(html, wave_evidence_report=payload)

    s6, _ = _extract_section(html, "s6")
    assert 'data-emotion-node="missing-data"' in s6
    assert assembler.EMOTION_NODE_MISSING_TEXT in s6
    assert "情绪节点日候选" not in s6


def test_s6_emotion_node_judgment_label_cannot_be_removed(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=_emotion_leader_report(status="ok"),
    )
    invalid = _replace_once(
        html,
        "[判断] 哈药股份启动日2026-07-10",
        "哈药股份启动日2026-07-10",
    )

    _assert_report_error(assembler, invalid, "invalid_emotion_node")


def test_s3_emotion_leader_partial_cannot_be_rendered_as_empty_pool(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    payload = _emotion_leader_report()
    payload["active"] = []
    payload["summary"]["active_count"] = 0
    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=payload,
    )
    assembler.validate_report(html, wave_evidence_report=payload)

    assert 'data-emotion-leader="missing-data"' in html
    assert assembler.EMOTION_LEADER_NONE_TEXT not in html


def test_s3_emotion_leader_wave_label_must_remain_judgment(
    assembler, tmp_path
):
    _write_chunks(tmp_path)
    html = assembler.render_report(
        tmp_path,
        DATE,
        emotion_leader_report=_emotion_leader_report(status="ok"),
    )
    invalid = _replace_once(html, "[判断] 多波", "多波")

    _assert_report_error(assembler, invalid, "invalid_emotion_leader")


@pytest.mark.parametrize(
    ("fragment", "error_code"),
    [
        (_shock_feedback_state(), "invalid_shock_feedback"),
        (_board_break_feedback_state(), "invalid_board_break_feedback"),
    ],
)
def test_s3_post_event_feedback_contracts_are_required(
    assembler, tmp_path, fragment, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _replace_once(html, fragment, ""),
        error_code,
    )


def test_s3_post_event_feedback_none_states_preserve_upstream_semantics(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _replace_once(
        html,
        _shock_feedback_state(),
        _shock_feedback_state(state="none", source_status="empty"),
    )
    html = _replace_once(
        html,
        _board_break_feedback_state(),
        _board_break_feedback_state(state="none", source_status="ok"),
    )
    html = _replace_once(
        html,
        _style_board_break_feedback_state(),
        _style_board_break_feedback_state(state="none", source_status="ok"),
    )

    assembler.validate_report(html)


@pytest.mark.parametrize(
    ("old", "new", "ops_marker"),
    [
        (
            _shock_feedback_state(),
            _shock_feedback_state(source_status="partial"),
            "异动监管反馈数据不完整：1 例样本尚未走满 T+10。",
        ),
        (
            _board_break_feedback_state(),
            _board_break_feedback_state(source_status="partial"),
            "断板股次日反馈数据不完整：1 只反馈日行情缺失。",
        ),
    ],
)
def test_s3_post_event_feedback_partial_requires_visible_ops_gap(
    assembler, tmp_path, old, new, ops_marker
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    partial = _replace_once(html, old, new)
    if "shock" in new:
        error_code = "invalid_shock_feedback"
    else:
        error_code = "invalid_board_break_feedback"
        partial = _replace_once(
            partial,
            _style_board_break_feedback_state(),
            _style_board_break_feedback_state(source_status="partial"),
        )
    _assert_report_error(assembler, partial, error_code)

    partial = _replace_once(
        partial,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        f"<p>[事实] {ops_marker}</p>",
    )
    assembler.validate_report(partial)


@pytest.mark.parametrize(
    ("old", "new", "ops_marker"),
    [
        (
            _shock_feedback_state(),
            _shock_feedback_state(
                state="missing-data", source_status="source_failed"
            ),
            "异动监管反馈数据不完整：目标日来源失败。",
        ),
        (
            _board_break_feedback_state(),
            _board_break_feedback_state(
                state="missing-data", source_status="source_failed"
            ),
            "断板股次日反馈数据不完整：盘后归档缺失。",
        ),
        (
            _shock_feedback_state(),
            _shock_feedback_state(state="missing-data", source_status="partial"),
            "异动监管反馈数据不完整：部分覆盖但无有效明细。",
        ),
        (
            _board_break_feedback_state(),
            _board_break_feedback_state(
                state="missing-data", source_status="partial"
            ),
            "断板股次日反馈数据不完整：部分覆盖但无有效明细。",
        ),
    ],
)
def test_s3_post_event_feedback_incomplete_is_not_rendered_as_empty(
    assembler, tmp_path, old, new, ops_marker
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    missing = _replace_once(html, old, new)
    if "board-break" in new:
        missing = _replace_once(
            missing,
            _style_board_break_feedback_state(),
            _style_board_break_feedback_state(
                state="missing-data", source_status=new.split(
                    'data-source-status="', 1
                )[1].split('"', 1)[0]
            ),
        )
    missing = _replace_once(
        missing,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        f"<p>[事实] {ops_marker}</p>",
    )

    assembler.validate_report(missing)


def test_s3_shock_feedback_rejects_event_count_mismatch(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-lookback-end="2026-07-16" data-event-count="1" '
        'data-displayed-count="1"',
        'data-lookback-end="2026-07-16" data-event-count="2" '
        'data-displayed-count="1"',
    )

    _assert_report_error(assembler, invalid, "invalid_shock_feedback")


def test_s3_shock_feedback_partial_can_keep_only_valid_rows(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    partial_state = _shock_feedback_state(source_status="partial")
    partial_state = partial_state.replace(
        'data-event-count="1" data-displayed-count="1"',
        'data-event-count="2" data-displayed-count="1"',
    ).replace(
        "回看窗口事件 1 例，可判 1 例",
        "回看窗口事件 2 例，可判 1 例",
    )
    partial = _replace_once(
        html,
        _shock_feedback_state(),
        partial_state,
    )
    partial = _replace_once(
        partial,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        "<p>[事实] 异动监管反馈数据不完整：1 例行情不可判。</p>",
    )

    assembler.validate_report(partial)


def test_s3_board_break_feedback_rejects_wrong_timeline(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-connected-date="2026-07-14" data-break-date="2026-07-15" '
        'data-outcome-date="2026-07-16"',
        'data-connected-date="2026-07-15" data-break-date="2026-07-14" '
        'data-outcome-date="2026-07-16"',
    )

    _assert_report_error(assembler, invalid, "invalid_board_break_feedback")


def test_s3_board_break_feedback_coverage_must_reconcile(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-break-count="1" data-sample-count="1" '
        'data-feedback-coverage-pct="100.0"',
        'data-break-count="1" data-sample-count="1" '
        'data-feedback-coverage-pct="50.0"',
    )

    _assert_report_error(assembler, invalid, "invalid_board_break_feedback")


def test_s4_style_board_break_feedback_is_required_visible_and_fact_labeled(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    summary = _style_board_break_feedback_state()

    for replacement in (
        "",
        summary * 2,
        summary.replace("<p ", "<p hidden ", 1),
        summary.replace("[事实]", "", 1),
        _style_board_break_feedback_state(
            text="[事实] 断板股次日赚钱效应已纳入。"
        ),
    ):
        _assert_report_error(
            assembler,
            _replace_once(html, summary, replacement),
            "invalid_style_board_break_feedback",
        )


def test_s4_style_board_break_feedback_must_reconcile_with_s3(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-open-mean-pct="1.07" data-open-median-pct="1.07"',
        'data-open-mean-pct="9.99" data-open-median-pct="1.07"',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_style_board_break_feedback",
    )


def test_s4_style_board_break_feedback_partial_can_mark_limit_state_unavailable(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    s3_partial = _board_break_feedback_state(source_status="partial").replace(
        'data-outcome="上涨">',
        'data-outcome="上涨（涨停状态未核验）">',
    ).replace(
        "<td>上涨</td>",
        "<td>上涨（涨停状态未核验）</td>",
    )
    s4_partial = _style_board_break_feedback_state(
        source_status="partial"
    ).replace(
        'data-relimit-count="0"',
        'data-relimit-count="unavailable"',
    ).replace(
        "再涨停 0只",
        "再涨停 未计算",
    )
    partial = _replace_once(html, _board_break_feedback_state(), s3_partial)
    partial = _replace_once(
        partial,
        _style_board_break_feedback_state(),
        s4_partial,
    )
    partial = _replace_once(
        partial,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        "<p>[事实] 断板股次日反馈数据不完整：涨停状态未核验。</p>",
    )

    assembler.validate_report(partial)


def test_s4_style_market_effect_is_auto_injected_with_board_bse_and_shock(
    assembler, tmp_path
):
    chunks = tmp_path / "chunks"
    _write_chunks(chunks)
    html = assembler.render_report(
        chunks,
        DATE,
        style_market_effect=_style_market_effect_payload(),
        include_legacy_sections=True,
    )

    assembler.validate_report(html)
    assert html.count('data-style-market-effect="v1"') == 1
    assert html.count('data-style-low-price-effect="v1"') == 1
    assert html.count('data-style-shock-feedback="v1"') == 1
    assert "非ST涨停4只，首板2只、连板2只，最高3板" in html
    assert "10cm 2只（首板1 / 连板1，最高2板）" in html
    assert "20cm 1只（首板1 / 连板0，最高1板）" in html
    assert "30cm 1只（首板0 / 连板1，最高3板）" in html
    assert "北证样本（920001.BJ）" in html
    assert "总涨停/首板/连板/10cm/20cm/30cm" in html
    assert "07-16 4/2/2/2/1/1" in html
    assert "T+10 中位+1.0%、正收益1/1（100%）" in html
    assert "样本4只，中位+1.00%、均值+2.00%、上涨率50.0%" in html
    assert "全市场中位+0.50%，中位超额+0.50个百分点" in html
    assert "≤5元2只（中位+0.50%、上涨率50.0%" in html
    assert "5～10元2只（中位+1.50%、上涨率50.0%" in html


def test_s4_style_market_effect_rejects_board_sum_or_shock_mismatch(
    assembler, tmp_path
):
    chunks = tmp_path / "chunks"
    _write_chunks(chunks)
    html = assembler.render_report(
        chunks,
        DATE,
        style_market_effect=_style_market_effect_payload(),
        include_legacy_sections=True,
    )

    invalid_board = _replace_once(
        html,
        'data-board-20-count="1"',
        'data-board-20-count="2"',
    )
    _assert_report_error(
        assembler,
        invalid_board,
        "invalid_style_market_effect",
    )

    invalid_shock = _replace_once(
        html,
        'data-source-status="ok" data-event-count="1" data-t1-sample-count="1"',
        'data-source-status="ok" data-event-count="2" data-t1-sample-count="1"',
    )
    _assert_report_error(
        assembler,
        invalid_shock,
        "invalid_style_shock_feedback",
    )

    invalid_low_price = _replace_once(
        html,
        'data-band-le5-sample-count="2"',
        'data-band-le5-sample-count="3"',
    )
    _assert_report_error(
        assembler,
        invalid_low_price,
        "invalid_style_low_price_effect",
    )

    invalid_low_price_amount = _replace_once(
        html,
        'data-amount-share-pct="20.00"',
        'data-amount-share-pct=""',
    )
    _assert_report_error(
        assembler,
        invalid_low_price_amount,
        "invalid_style_low_price_effect",
    )


def test_s4_style_low_price_effect_partial_keeps_core_metrics_and_visible_gap(
    assembler, tmp_path
):
    chunks = tmp_path / "chunks"
    _write_chunks(chunks)
    payload = _style_market_effect_payload()
    payload["low_price"] = _style_low_price_snapshot(status="partial")

    html = assembler.render_report(
        chunks,
        DATE,
        style_market_effect=payload,
        include_legacy_sections=True,
    )

    assembler.validate_report(html)
    assert 'data-style-low-price-effect="v1"' in html
    assert 'data-source-status="partial"' in _extract_section(html, "s4")[0]
    assert "样本4只，中位+1.00%" in html
    assert "成交额占比未计算" in html
    assert "涨停率未计算" in html
    assert "本模块为部分覆盖，缺口见数据缺口" in html
    assert "低价股赚钱效应数据不完整" in _extract_section(html, "ops")[0]


def test_s4_style_low_price_effect_missing_is_visible_and_never_zero_filled(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    assembler.validate_report(html)
    style = _extract_section(html, "s4")[0]
    assert html.count('data-style-low-price-effect="missing-data"') == 1
    assert "低价股赚钱效应数据不完整，本日无法判定" in style
    assert "低价股样本0只" not in style
    assert "成交额占比0.00%" not in style
    assert "低价股赚钱效应数据不完整" in _extract_section(html, "ops")[0]


def test_style_market_effect_loader_recomputes_non_st_widths_and_shock_horizons(
    assembler, tmp_path
):
    daily_root = tmp_path / "daily"
    report_dir = daily_root / DATE
    report_dir.mkdir(parents=True)
    post_market = {
        "date": DATE,
        "raw_data": {
            "limit_up": {
                "_source": "fixture.limit-up",
                "count_ex_st": 3,
                "consecutive_board_count_ex_st": 2,
                "highest_board_ex_st": 3,
                "stocks": [
                    {"code": "000001.SZ", "name": "主板首板", "limit_times": 1},
                    {"code": "300001.SZ", "name": "双创连板", "limit_times": 2},
                    {"code": "920001.BJ", "name": "北证连板", "limit_times": 3},
                    {"code": "600001.SH", "name": "ST样本", "limit_times": 1},
                ],
            },
            "low_price_effect": _style_low_price_effect_block(),
        },
    }
    (report_dir / "post-market.yaml").write_text(
        json.dumps(post_market, ensure_ascii=False),
        encoding="utf-8",
    )
    shock_report = tmp_path / "shock.md"
    shock_report.write_text(
        f"""# 严重异动反馈观察 · {DATE}

- 窗口内事件：2 例（同股二次触发算两例）
- 状态：**partial**（1 只不可判，见下方缺口）

### 汇总统计 [判断]

| 地平线 | 样本 | 中位数 | 均值 | 正收益 | 最好 | 最差 |
|---|---|---|---|---|---|---|
| T+1 | 2 | +1.0% | +2.0% | 1/2（50%） | +3.0% | -1.0% |
| T+3 | 2 | -2.0% | -1.0% | 0/2（0%） | +0.0% | -2.0% |
| T+5 | 1 | +4.0% | +4.0% | 1/1（100%） | +4.0% | +4.0% |
| T+10 | 1 | -5.0% | -5.0% | 0/1（0%） | -5.0% | -5.0% |
""",
        encoding="utf-8",
    )

    payload = assembler.load_style_market_effect(
        daily_root,
        shock_report,
        DATE,
    )

    assert payload["market"]["status"] == "complete"
    assert payload["market"]["current"]["count"] == 3
    assert payload["market"]["current"]["board"] == {
        "10": {"count": 1, "first": 1, "continuation": 0, "max_height": 1},
        "20": {"count": 1, "first": 0, "continuation": 1, "max_height": 2},
        "30": {"count": 1, "first": 0, "continuation": 1, "max_height": 3},
    }
    assert payload["market"]["history"] == [
        {
            "date": DATE,
            "limit_up_count": 3,
            "first_board_count": 1,
            "consecutive_board_count": 2,
            "board_10_count": 1,
            "board_20_count": 1,
            "board_30_count": 1,
            "bse_count": 1,
        }
    ]
    assert payload["shock"]["status"] == "partial"
    assert payload["shock"]["horizons"]["10"] == {
        "sample_count": 1,
        "median_pct": -5.0,
        "mean_pct": -5.0,
        "positive_count": 0,
        "positive_rate": 0.0,
        "shown_rate_pct": 0,
    }
    assert payload["low_price"]["status"] == "complete"
    assert payload["low_price"]["low_price"]["sample_count"] == 4
    assert payload["low_price"]["low_price"]["median_excess_vs_market_pp"] == 0.5
    assert payload["low_price"]["bands"]["price_le_5"]["sample_count"] == 2

    next_date = (date_type.fromisoformat(DATE) + timedelta(days=1)).isoformat()
    unknown_calendar = assembler.load_style_market_effect(
        daily_root,
        None,
        next_date,
    )
    confirmed_closed = assembler.load_style_market_effect(
        daily_root,
        None,
        next_date,
        report_is_open=False,
    )
    assert unknown_calendar["market"]["status"] == "partial"
    assert confirmed_closed["market"]["status"] == "latest_available"


def test_s4_style_market_effect_missing_state_is_visible_and_never_zero_filled(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    assembler.validate_report(html)
    assert "涨停宽度、连板延续与北交所数据不完整，本日无法判定" in html
    assert "严重异动反馈数据不完整，本日无法判定" in html
    style = _extract_section(html, "s4")[0]
    assert "非ST涨停0只" not in style
    assert "北交所涨停0只" not in style


def test_sector_concentration_verdict_must_be_unique_visible_and_labeled(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    verdict = _sector_concentration_verdict()
    variants = (
        "",
        verdict * 2,
        verdict.replace("<p ", "<p hidden ", 1),
        verdict.replace("<p ", '<p class="toc" ', 1),
        _sector_concentration_verdict(text="板块成交集中于少数方向。"),
    )

    for invalid_verdict in variants:
        _assert_report_error(
            assembler,
            _replace_once(html, verdict, invalid_verdict),
            "invalid_sector_concentration",
        )


@pytest.mark.parametrize(
    ("contract", "error_code"),
    [
        ("sector-concentration", "invalid_sector_concentration"),
        ("rising-recognition", "invalid_recognition_matrix"),
        ("falling-recognition", "invalid_recognition_matrix"),
    ],
)
def test_sector_evidence_contract_cannot_be_silently_omitted(
    assembler, tmp_path, contract, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    error = _assert_report_error(
        assembler,
        _replace_once(html, _sector_state(contract), ""),
        error_code,
    )
    assert error.section == "s2"


@pytest.mark.parametrize(
    ("contract", "table", "error_code"),
    [
        (
            "sector-concentration",
            _sector_concentration_table(_concentration_row()),
            "invalid_sector_concentration",
        ),
        (
            "rising-recognition",
            _rising_recognition_table(_recognition_row()),
            "invalid_recognition_matrix",
        ),
        (
            "falling-recognition",
            _falling_recognition_table(
                _recognition_row(
                    direction="传媒",
                    code="000002.SZ",
                    name="领跌标的",
                )
            ),
            "invalid_recognition_matrix",
        ),
    ],
)
def test_sector_evidence_accepts_one_nonempty_structured_table(
    assembler, tmp_path, contract, table, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _sector_contract(html, contract, table)

    assembler.validate_report(report)

    duplicate = _sector_contract(html, contract, table * 2)
    _assert_report_error(assembler, duplicate, error_code)

    both = _sector_contract(html, contract, f"{_sector_state(contract)}{table}")
    _assert_report_error(assembler, both, error_code)


@pytest.mark.parametrize(
    ("contract", "empty_table", "error_code"),
    [
        (
            "sector-concentration",
            _sector_concentration_table(),
            "invalid_sector_concentration",
        ),
        (
            "rising-recognition",
            _rising_recognition_table(),
            "invalid_recognition_matrix",
        ),
        (
            "falling-recognition",
            _falling_recognition_table(),
            "invalid_recognition_matrix",
        ),
    ],
)
def test_sector_evidence_rejects_empty_structured_table(
    assembler, tmp_path, contract, empty_table, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _sector_contract(html, contract, empty_table),
        error_code,
    )


@pytest.mark.parametrize(
    ("contract", "table", "error_code"),
    [
        (
            "sector-concentration",
            _sector_concentration_table("<tr></tr>", "<tr></tr>"),
            "invalid_sector_concentration",
        ),
        (
            "rising-recognition",
            _rising_recognition_table("<tr></tr>", "<tr></tr>"),
            "invalid_recognition_matrix",
        ),
        (
            "falling-recognition",
            _falling_recognition_table("<tr></tr>", "<tr></tr>"),
            "invalid_recognition_matrix",
        ),
    ],
)
def test_sector_evidence_rejects_two_empty_data_rows(
    assembler, tmp_path, contract, table, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _sector_contract(html, contract, table),
        error_code,
    )


@pytest.mark.parametrize(
    ("contract", "table", "error_code"),
    [
        (
            "sector-concentration",
            _sector_concentration_table(
                "<tr><td>电子</td><td>12.30%</td></tr>"
            ),
            "invalid_sector_concentration",
        ),
        (
            "rising-recognition",
            _rising_recognition_table(
                "<tr><td>电子</td><td>000001.SZ 辨识度标的</td></tr>"
            ),
            "invalid_recognition_matrix",
        ),
        (
            "falling-recognition",
            _falling_recognition_table(
                "<tr><td>传媒</td><td>000002.SZ 领跌标的</td></tr>"
            ),
            "invalid_recognition_matrix",
        ),
    ],
)
def test_sector_evidence_rows_require_structured_metadata(
    assembler, tmp_path, contract, table, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _sector_contract(html, contract, table),
        error_code,
    )


@pytest.mark.parametrize(
    ("contract", "table", "error_code"),
    [
        (
            "sector-concentration",
            _sector_concentration_table(_concentration_row()),
            "invalid_sector_concentration",
        ),
        (
            "rising-recognition",
            _rising_recognition_table(_recognition_row()),
            "invalid_recognition_matrix",
        ),
    ],
)
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f' data-as-of="{DATE}"', ""),
        (' data-source-status="complete"', ""),
        (f'data-as-of="{DATE}"', 'data-as-of="2026-07-17"'),
        ('data-source-status="complete"', 'data-source-status="partial"'),
    ],
)
def test_sector_evidence_table_requires_complete_current_provenance(
    assembler,
    tmp_path,
    contract,
    table,
    error_code,
    old,
    new,
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = table.replace(old, new, 1)

    _assert_report_error(
        assembler,
        _sector_contract(html, contract, invalid),
        error_code,
    )


@pytest.mark.parametrize(
    ("contract", "error_code"),
    [
        ("sector-concentration", "invalid_sector_concentration"),
        ("rising-recognition", "invalid_recognition_matrix"),
        ("falling-recognition", "invalid_recognition_matrix"),
    ],
)
def test_sector_evidence_supports_explicit_none_and_missing_data_states(
    assembler, tmp_path, contract, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    assembler.validate_report(html)

    for source_status in ("partial", "failed"):
        state = _sector_state(
            contract,
            state="missing-data",
            source_status=source_status,
        )
        missing = _sector_contract(html, contract, state)
        _assert_report_error(assembler, missing, error_code)
        _assert_report_error(
            assembler,
            _sector_ops_notice(missing, contract, hidden=True),
            error_code,
        )
        _assert_report_error(
            assembler,
            _sector_ops_notice(missing, contract, css_hidden=True),
            error_code,
        )
        assembler.validate_report(_sector_ops_notice(missing, contract))

    invalid_states = (
        _sector_state(contract, state="none", source_status="partial"),
        _sector_state(contract, state="missing-data", source_status="complete"),
        _sector_state(contract, date="2026-07-17"),
        _sector_state(contract, text="[事实] 本日无新增"),
    )
    for state in invalid_states:
        report = _sector_contract(html, contract, state)
        if state.find('="missing-data"') >= 0:
            report = _sector_ops_notice(report, contract)
        _assert_report_error(
            assembler,
            report,
            error_code,
        )


@pytest.mark.parametrize(
    ("contract", "table", "error_code"),
    [
        (
            "sector-concentration",
            _sector_concentration_table(_concentration_row()),
            "invalid_sector_concentration",
        ),
        (
            "rising-recognition",
            _rising_recognition_table(_recognition_row()),
            "invalid_recognition_matrix",
        ),
    ],
)
def test_sector_evidence_contract_cannot_be_moved_outside_s2(
    assembler, tmp_path, contract, table, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(assembler, _appendix(html, table), error_code)


def test_main_fall_matrix_cannot_satisfy_main_rise_contract(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    without_falling = _replace_once(
        html,
        _sector_state("falling-recognition"),
        "",
    )
    falling = _falling_recognition_table(
        _recognition_row(direction="传媒", code="000002.SZ", name="领跌标的")
    )

    _assert_report_error(
        assembler,
        _sector_contract(without_falling, "rising-recognition", falling),
        "invalid_recognition_matrix",
    )

    rising = _rising_recognition_table(_recognition_row())
    mixed = rising.replace(
        'data-rising-recognition="v1"',
        'data-rising-recognition="v1" data-falling-recognition="v1"',
        1,
    )
    _assert_report_error(
        assembler,
        _sector_contract(html, "rising-recognition", mixed),
        "invalid_structured_contract",
    )


def test_main_fall_matrix_may_coexist_as_a_separate_artifact(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    falling = _falling_recognition_table(
        _recognition_row(direction="传媒", code="000002.SZ", name="领跌标的")
    )
    report = _sector_contract(html, "falling-recognition", falling)

    assembler.validate_report(report)


def _complete_sector_labels_table(**overrides) -> str:
    options = {
        "half_year_count": 1,
        "year_count": 1,
        "resonance_count": 2,
        "year_resonance_count": 1,
    }
    options.update(overrides)
    return _sector_labels_table(
        _sector_labels_row(),
        _sector_labels_row(
            code="801012.SI",
            name="食品加工",
            above_half_year=False,
            above_year=False,
            recent_resonance=True,
            last_resonance_date="2026-07-14",
        ),
        **options,
    )


def _with_sector_label_counts(
    html: str,
    *,
    half_year: int = 1,
    year: int = 1,
    resonance: int = 2,
    year_resonance: int = 1,
    suffix: str = "",
) -> str:
    return _replace_once(
        html,
        _sector_labels_verdict(),
        _sector_labels_verdict(
            text=(
                f"[事实] 半年线上 {half_year}、年线上 {year}；"
                f"[判断] 近期价量共振 {resonance}，"
                f"年线+共振 {year_resonance}{suffix}。"
            )
        ),
    )


def test_sector_labels_contract_and_visible_verdict_cannot_be_omitted(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    for marker in (_sector_labels_state(), _sector_labels_verdict()):
        error = _assert_report_error(
            assembler,
            _replace_once(html, marker, ""),
            "invalid_sector_labels",
        )
        assert error.section == "s2"


def test_sector_labels_verdict_must_be_unique_visible_and_labeled(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    verdict = _sector_labels_verdict()
    variants = (
        verdict * 2,
        verdict.replace("<p ", "<p hidden ", 1),
        verdict.replace("<p ", '<p class="toc" ', 1),
        _sector_labels_verdict(text="半年线和年线标签已更新。"),
    )

    for invalid_verdict in variants:
        _assert_report_error(
            assembler,
            _replace_once(html, verdict, invalid_verdict),
            "invalid_sector_labels",
        )


def test_sector_labels_verdict_binds_exact_counts_to_fact_and_judgment(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _with_sector_label_counts(html)
    table = _complete_sector_labels_table()
    correct = _sector_labels_verdict(
        text=(
            "[事实] 半年线上 1、年线上 1；"
            "[判断] 近期价量共振 2，年线+共振 1。"
        )
    )
    variants = (
        _sector_labels_verdict(
            text=(
                "[事实] 半年线上 10、年线上 10；"
                "[判断] 近期价量共振 20，年线+共振 10。"
            )
        ),
        _sector_labels_verdict(
            text=(
                "[判断] 半年线上 1、年线上 1；"
                "[事实] 近期价量共振 2，年线+共振 1。"
            )
        ),
        _sector_labels_verdict(
            text=(
                "[事实] 半年线上 1、年线上 1；"
                "[判断] 近期价量共振 2，年线+共振 1；"
                "当前为部分覆盖。"
            )
        ),
    )

    report = _sector_labels_contract(html, table)
    for verdict in variants:
        _assert_report_error(
            assembler,
            _replace_once(report, correct, verdict),
            "invalid_sector_labels",
        )


def test_sector_labels_accepts_complete_hit_table_and_rejects_duplicates(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _with_sector_label_counts(html)
    table = _complete_sector_labels_table()

    assembler.validate_report(_sector_labels_contract(html, table))
    _assert_report_error(
        assembler,
        _sector_labels_contract(html, table * 2),
        "invalid_sector_labels",
    )
    _assert_report_error(
        assembler,
        _sector_labels_contract(html, f"{_sector_labels_state()}{table}"),
        "invalid_sector_labels",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('data-half-year-window="144"', 'data-half-year-window="145"'),
        ('data-year-window="233"', 'data-year-window="250"'),
        ('data-resonance-lookback="10"', 'data-resonance-lookback="9"'),
        (
            'data-resonance-breakout-window="20"',
            'data-resonance-breakout-window="21"',
        ),
        ('data-half-year-count="1"', 'data-half-year-count="2"'),
        ('data-year-count="1"', 'data-year-count="2"'),
        ('data-resonance-count="2"', 'data-resonance-count="1"'),
        ('data-year-resonance-count="1"', 'data-year-resonance-count="2"'),
        ('data-total-l2="124"', 'data-total-l2="1"'),
        ('data-missing-l2-count="0"', 'data-missing-l2-count="-1"'),
        ('data-source-status="complete"', 'data-source-status="unknown"'),
        (f'data-as-of="{DATE}"', 'data-as-of="2026-07-17"'),
    ],
)
def test_sector_labels_table_requires_exact_windows_counts_and_provenance(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _with_sector_label_counts(html)
    table = _complete_sector_labels_table().replace(old, new, 1)

    _assert_report_error(
        assembler,
        _sector_labels_contract(html, table),
        "invalid_sector_labels",
    )


def test_sector_labels_rows_require_unique_codes_boolean_tags_and_event_dates(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _with_sector_label_counts(html)
    valid = _complete_sector_labels_table()
    invalid_tables = (
        valid.replace("801156.SI", "000001.SZ"),
        valid.replace("801012.SI", "801156.SI"),
        valid.replace('data-above-half-year-ma="true"', 'data-above-half-year-ma="yes"', 1),
        valid.replace(
            'data-above-half-year-ma="true" data-above-year-ma="true" '
            'data-recent-resonance="true"',
            'data-above-half-year-ma="false" data-above-year-ma="false" '
            'data-recent-resonance="false"',
            1,
        ),
        valid.replace(' data-last-resonance-date="2026-07-15"', "", 1),
        valid.replace(
            'data-last-resonance-date="2026-07-15"',
            'data-last-resonance-date="2026-07-17"',
            1,
        ),
        valid.replace("年线上 [事实]", "长期线上 [事实]", 1),
    )

    for table in invalid_tables:
        _assert_report_error(
            assembler,
            _sector_labels_contract(html, table),
            "invalid_sector_labels",
        )


@pytest.mark.parametrize(
    "hidden_tag",
    [
        '<span hidden>{labels}</span>',
        '<span class="toc">{labels}</span>',
    ],
)
def test_sector_labels_rows_cannot_hide_visible_labels(
    assembler, tmp_path, hidden_tag
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _with_sector_label_counts(html)
    labels = (
        "半年线上 [事实] / 年线上 [事实] / "
        "最近共振 2026-07-15 [判断]"
    )
    table = _complete_sector_labels_table().replace(
        f"<td>{labels}</td>",
        f"<td>{hidden_tag.format(labels=labels)}</td>",
        1,
    )

    _assert_report_error(
        assembler,
        _sector_labels_contract(html, table),
        "invalid_sector_labels",
    )


def test_sector_labels_partial_table_requires_visible_ops_disclosure(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _replace_once(
        html,
        _sector_labels_verdict(),
        _sector_labels_verdict(
            text=(
                "[事实] 半年线上 1、年线上 1；"
                "[判断] 近期价量共振 2，年线+共振 1；当前为部分覆盖。"
            )
        ),
    )
    table = _complete_sector_labels_table(
        source_status="partial",
        missing_l2=2,
        half_year_insufficient=2,
        year_insufficient=2,
        resonance_insufficient=2,
    )
    report = _sector_labels_contract(html, table)

    _assert_report_error(assembler, report, "invalid_sector_labels")
    _assert_report_error(
        assembler,
        _sector_ops_notice(report, "sector-labels", hidden=True),
        "invalid_sector_labels",
    )
    _assert_report_error(
        assembler,
        _sector_ops_notice(report, "sector-labels", css_hidden=True),
        "invalid_sector_labels",
    )
    assembler.validate_report(_sector_ops_notice(report, "sector-labels"))

    complete_with_gap = _complete_sector_labels_table(
        missing_l2=2,
        half_year_insufficient=2,
        year_insufficient=2,
        resonance_insufficient=2,
    )
    _assert_report_error(
        assembler,
        _sector_labels_contract(html, complete_with_gap),
        "invalid_sector_labels",
    )
    partial_without_gap = _complete_sector_labels_table(source_status="partial")
    _assert_report_error(
        assembler,
        _sector_ops_notice(
            _sector_labels_contract(html, partial_without_gap),
            "sector-labels",
        ),
        "invalid_sector_labels",
    )


@pytest.mark.parametrize("source_status", ["partial", "failed"])
def test_sector_labels_supports_explicit_missing_data(
    assembler, tmp_path, source_status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _replace_once(
        html,
        _sector_labels_verdict(),
        _sector_labels_verdict(
            text=(
                "[事实] 半年线与年线标签数据不完整；"
                "[判断] 近期价量共振本日无法判定。"
            )
        ),
    )
    state = _sector_labels_state(
        state="missing-data",
        source_status=source_status,
    )
    report = _sector_labels_contract(html, state)

    _assert_report_error(assembler, report, "invalid_sector_labels")
    assembler.validate_report(_sector_ops_notice(report, "sector-labels"))


def test_sector_labels_complete_none_state_is_strict(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    assembler.validate_report(html)

    variants = (
        _sector_labels_state(source_status="partial"),
        _sector_labels_state(date="2026-07-17"),
        _sector_labels_state(text="[事实] 本日无新增"),
        _sector_labels_state().replace(
            'data-half-year-count="0"',
            'data-half-year-count="1"',
            1,
        ),
    )
    for state in variants:
        _assert_report_error(
            assembler,
            _sector_labels_contract(html, state),
            "invalid_sector_labels",
        )


def test_sector_labels_contract_cannot_be_moved_outside_s2(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _appendix(html, _complete_sector_labels_table()),
        "invalid_sector_labels",
    )


def test_sector_labels_data_block_must_remain_in_folded_evidence(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _with_sector_label_counts(html)
    table = _complete_sector_labels_table()
    without_folded_state = _replace_once(html, _sector_labels_state(), "")
    visible_table = _replace_once(
        without_folded_state,
        _sector_labels_verdict(
            text=(
                "[事实] 半年线上 1、年线上 1；"
                "[判断] 近期价量共振 2，年线+共振 1。"
            )
        ),
        (
            _sector_labels_verdict(
                text=(
                    "[事实] 半年线上 1、年线上 1；"
                    "[判断] 近期价量共振 2，年线+共振 1。"
                )
            )
            + table
        ),
    )

    _assert_report_error(
        assembler,
        visible_table,
        "invalid_sector_labels",
    )


def test_sector_labels_accepts_previous_trade_date_for_weekend_report(
    assembler, tmp_path
):
    report_date = "2026-07-19"
    as_of = "2026-07-17"
    html, _ = _render_valid(
        assembler,
        tmp_path / "chunks",
        date=report_date,
    )
    html = _replace_once(
        html,
        _sector_labels_verdict(date=report_date),
        _sector_labels_verdict(
            date=as_of,
            text=(
                "[事实] 半年线上 1、年线上 1；"
                "[判断] 近期价量共振 2，年线+共振 1。"
            ),
        ),
    )
    table = _complete_sector_labels_table(date=as_of)
    html = _replace_once(
        html,
        _sector_labels_state(date=report_date),
        table,
    )

    assembler.validate_report(html)


def test_event_window_contract_and_visible_verdict_cannot_be_omitted(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    for marker in (_event_window_state(), _event_window_verdict()):
        error = _assert_report_error(
            assembler,
            _replace_once(html, marker, ""),
            "invalid_event_window",
        )
        assert error.section == "s6"


def test_event_window_verdict_must_be_unique_visible_and_labeled(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    verdict = _event_window_verdict()
    variants = (
        verdict.replace("<p ", "<p hidden ", 1),
        verdict.replace("<p ", '<p class="toc" ', 1),
        verdict * 2,
        _event_window_verdict(text="当前节点暂无事件窗口。"),
    )

    for invalid_verdict in variants:
        _assert_report_error(
            assembler,
            _replace_once(html, verdict, invalid_verdict),
            "invalid_event_window",
        )


def test_event_window_accepts_unique_table_for_next_seven_calendar_days(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _event_window_table(*_event_rows())

    assembler.validate_report(_event_window(html, table))


@pytest.mark.parametrize(
    "table",
    [
        _event_window_table(),
        _event_window_table(_event_row(DATE)),
        _event_window_table(_event_row("2026-07-24")),
        _event_window_table(_event_row("not-a-date")),
        _event_window_table("<tr><td>缺日期</td><td>事件</td></tr>"),
        _event_window_table(
            *_event_rows()[:-1],
            _event_row("2026-07-22", event="重复日期"),
        ),
    ],
)
def test_event_window_rejects_empty_or_out_of_range_rows(
    assembler, tmp_path, table
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _event_window(html, table),
        "invalid_event_window",
    )


@pytest.mark.parametrize("market_status", ["", "unknown"])
def test_event_window_rows_require_open_or_closed_market_status(
    assembler, tmp_path, market_status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    rows = list(_event_rows())
    rows[0] = _event_row(
        "2026-07-17",
        event="次日事件",
        market_status=market_status,
    )

    _assert_report_error(
        assembler,
        _event_window(html, _event_window_table(*rows)),
        "invalid_event_window",
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f' data-as-of="{DATE}"', ""),
        (' data-source-status="complete"', ""),
        (' data-window-start="2026-07-17"', ""),
        (' data-window-end="2026-07-23"', ""),
        (f'data-as-of="{DATE}"', 'data-as-of="2026-07-17"'),
        (
            'data-window-start="2026-07-17"',
            'data-window-start="2026-07-16"',
        ),
        ('data-window-end="2026-07-23"', 'data-window-end="2026-07-24"'),
        ('data-source-status="complete"', 'data-source-status="partial"'),
    ],
)
def test_event_window_table_requires_exact_window_and_complete_provenance(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _event_window_table(*_event_rows()).replace(old, new, 1)

    _assert_report_error(
        assembler,
        _event_window(html, table),
        "invalid_event_window",
    )


def test_event_window_table_or_state_must_be_unique(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _event_window_table(*_event_rows())

    _assert_report_error(
        assembler,
        _event_window(html, table * 2),
        "invalid_event_window",
    )
    _assert_report_error(
        assembler,
        _event_window(html, f"{_event_window_state()}{table}"),
        "invalid_event_window",
    )


@pytest.mark.parametrize("source_status", ["partial", "failed"])
def test_event_window_supports_structured_missing_data(
    assembler, tmp_path, source_status
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    state = _event_window_state(
        state="missing-data",
        source_status=source_status,
    )
    missing = _event_window(html, state)

    _assert_report_error(assembler, missing, "invalid_event_window")
    _assert_report_error(
        assembler,
        _event_ops_notice(missing, hidden=True),
        "invalid_event_window",
    )
    _assert_report_error(
        assembler,
        _event_ops_notice(missing, css_hidden=True),
        "invalid_event_window",
    )
    assembler.validate_report(_event_ops_notice(missing))


@pytest.mark.parametrize(
    "state",
    [
        _event_window_state(source_status="partial"),
        _event_window_state(state="missing-data", source_status="complete"),
        _event_window_state(date="2026-07-17"),
        _event_window_state(text="[事实] 本日无新增"),
    ],
)
def test_event_window_none_and_missing_data_states_cannot_be_confused(
    assembler, tmp_path, state
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    report = _event_window(html, state)
    if state.find('="missing-data"') >= 0:
        report = _event_ops_notice(report)

    _assert_report_error(
        assembler,
        report,
        "invalid_event_window",
    )


def test_event_window_contract_cannot_be_moved_outside_s6(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    table = _event_window_table(*_event_rows())

    _assert_report_error(
        assembler,
        _appendix(html, table),
        "invalid_event_window",
    )


@pytest.mark.parametrize(
    "old,new",
    [
        (
            'id="claim-market" data-claim-kind="judgment"',
            'id="claim-market"',
        ),
        (
            'id="claim-market" data-claim-kind="judgment"',
            'id="claim-market" data-claim-kind="opinion"',
        ),
        ('data-source="market_snapshot"', 'data-source=""'),
        (
            f'data-source="market_snapshot" data-as-of="{DATE}"',
            'data-source="market_snapshot" data-as-of="2026/07/16"',
        ),
        (
            f'data-source="market_snapshot" data-as-of="{DATE}"',
            'data-source="market_snapshot" data-as-of="2026-07-17"',
        ),
        ("[判断] 市场仍在等待确认。", "市场仍在等待确认。"),
        ("[事实] 主线资金与价格出现分歧。", "主线资金与价格出现分歧。"),
    ],
)
def test_claim_requires_kind_source_date_and_matching_fact_judgment_label(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    _assert_report_error(assembler, _replace_once(html, old, new))


def test_duplicate_claim_owner_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    duplicate = (
        f'<p id="claim-market" data-claim-kind="judgment" '
        f'data-source="duplicate" data-as-of="{DATE}">[判断] 重复裁决。</p>'
    )
    _assert_report_error(assembler, _visible(html, duplicate))


def test_dangling_claim_reference_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    dangling = '<a data-claim-ref="claim-missing" href="#claim-missing">悬空引用</a>'
    _assert_report_error(assembler, _visible(html, dangling))


def test_claim_allows_at_most_one_short_reference(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    duplicate_ref = (
        '<a data-claim-ref="claim-market" href="#claim-market">再次引用</a>'
    )
    _assert_report_error(
        assembler,
        _visible(html, duplicate_ref),
        "duplicate_claim_ref",
    )


def test_claim_link_requires_matching_reference_metadata(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _visible(html, '<a href="#claim-market">无引用元数据</a>')
    _assert_report_error(assembler, invalid, "invalid_claim_ref")


def test_tldr_character_budget_accepts_boundary_and_rejects_one_over(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    assert base.tldr_chars < 500

    at_limit = _tldr(html, "甲" * (500 - base.tldr_chars))
    assert assembler.validate_report(at_limit).tldr_chars == 500
    _assert_report_error(assembler, _tldr(at_limit, "乙"))


def test_visible_character_budget_accepts_boundary_and_rejects_one_over(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    limit = assembler.VISIBLE_CHAR_LIMIT
    assert base.visible_chars < limit

    at_limit = _visible(html, "甲" * (limit - base.visible_chars))
    assert assembler.validate_report(at_limit).visible_chars == limit
    _assert_report_error(assembler, _visible(at_limit, "乙"))


def test_unscoped_report_text_is_included_in_visible_budget(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    limit = assembler.VISIBLE_CHAR_LIMIT

    at_limit = _unscoped(html, "甲" * (limit - base.visible_chars))
    metrics = assembler.validate_report(at_limit)
    assert metrics.visible_chars == limit
    assert metrics.sections["document"].visible_chars > 0
    _assert_report_error(
        assembler,
        _unscoped(at_limit, "乙"),
        "visible_chars_exceeded",
    )


def test_unscoped_report_tables_and_rows_are_counted(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    metrics = assembler.validate_report(_unscoped(html, _table(2, "外")))

    assert metrics.visible_tables == base.visible_tables + 1
    assert metrics.visible_rows == base.visible_rows + 2
    assert metrics.sections["document"].visible_tables == 1
    assert metrics.sections["document"].visible_rows == 2


def test_evidence_outside_a_fixed_anchor_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    evidence = (
        f'<details class="evidence" data-as-of="{DATE}" data-items="1">'
        "<summary>游离证据（1 项）</summary><p>原始事实</p></details>"
    )
    _assert_report_error(
        assembler,
        _unscoped(html, evidence),
        "evidence_without_home",
    )


def test_hidden_evidence_does_not_consume_visible_character_budget(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    changed = _appendix(html, "证" * 5_000)
    metrics = assembler.validate_report(changed)

    assert metrics.visible_chars == base.visible_chars
    assert metrics.appendix_chars == base.appendix_chars + 5_000


def test_appendix_character_budget_accepts_boundary_and_rejects_one_over(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    assert base.appendix_chars < 40_000

    at_limit = _appendix(html, "证" * (40_000 - base.appendix_chars))
    assert assembler.validate_report(at_limit).appendix_chars == 40_000
    _assert_report_error(assembler, _appendix(at_limit, "据"))


def test_visible_table_budget_accepts_boundary_and_rejects_one_over(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.validate_report(html)
    remaining_tables = 12 - base.visible_tables
    at_limit = _visible(html, "".join(_table(1, str(i)) for i in range(remaining_tables)))
    metrics = assembler.validate_report(at_limit)
    assert metrics.visible_tables == 12
    assert metrics.visible_rows == base.visible_rows + remaining_tables

    _assert_report_error(assembler, _visible(at_limit, _table(1, "extra")))


def test_visible_row_budget_accepts_boundary_and_rejects_one_over(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.validate_report(html)
    remaining_rows = 80 - base.visible_rows
    at_limit = _visible(html, _table(remaining_rows))
    metrics = assembler.validate_report(at_limit)
    assert metrics.visible_tables == base.visible_tables + 1
    assert metrics.visible_rows == 80

    _assert_report_error(assembler, _visible(html, _table(remaining_rows + 1)))


def test_appendix_table_budget_accepts_boundary_and_rejects_one_over(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    remaining_tables = 60 - base.appendix_tables
    assert remaining_tables > 0
    at_limit = _appendix(
        html,
        "".join(_table(1, str(i)) for i in range(remaining_tables)),
    )
    metrics = assembler.validate_report(at_limit)
    assert metrics.visible_tables == base.visible_tables
    assert metrics.visible_rows == base.visible_rows
    assert metrics.appendix_tables == 60
    assert metrics.appendix_rows == base.appendix_rows + remaining_tables

    _assert_report_error(assembler, _appendix(at_limit, _table(1, "extra")))


def test_appendix_row_budget_accepts_boundary_and_rejects_one_over(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    base = assembler.collect_metrics(html)
    remaining_rows = 400 - base.appendix_rows
    assert remaining_rows > 0
    at_limit = _appendix(html, _table(remaining_rows))
    metrics = assembler.validate_report(at_limit)
    assert metrics.visible_tables == base.visible_tables
    assert metrics.visible_rows == base.visible_rows
    assert metrics.appendix_tables == base.appendix_tables + 1
    assert metrics.appendix_rows == 400

    _assert_report_error(assembler, _appendix(html, _table(remaining_rows + 1)))


@pytest.mark.parametrize(
    "fragment",
    [
        '<script src="http://example.com/app.js"></script>',
        '<script src="app.js"></script>',
        '<script src="//cdn.example.com/app.js"></script>',
        '<script src="data:text/javascript,fetch(\'/api\')"></script>',
        '<script>window["fe"+"tch"]("/api/review")</script>',
        '<img src="https://example.com/chart.png" alt="图">',
        '<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" onerror="this.src=\'https://example.com/x\'">',
        '<img srcset="data:image/gif;base64,R0lGODlhAQABAAAAACw= 1x">',
        '<link rel="stylesheet" href="style.css">',
        '<link rel="stylesheet" href="data:text/css,@import url(https://example.com/a.css)">',
        '<iframe src="report.html"></iframe>',
        '<iframe srcdoc="&lt;script>fetch(\'/api\')&lt;/script>"></iframe>',
        '<p style="background:url(https://example.com/a.png)">样式</p>',
        '<style>@import "https://example.com/a.css";</style>',
        '<style>.x{color:red}</style>',
        '<button onclick="fetch(\'/api/review\')">触发</button>',
        '<a href="javascript:fetch(\'/api/review\')">触发</a>',
        '<meta http-equiv="refresh" content="0;url=https://example.com">',
        '<script>fetch("/api/review")</script>',
        '<script>new XMLHttpRequest()</script>',
        '<script>new WebSocket("wss://example.com")</script>',
    ],
)
def test_external_or_runtime_dependencies_are_rejected(assembler, tmp_path, fragment):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    _assert_report_error(
        assembler,
        _visible(html, fragment),
        "external_dependency",
    )


def test_source_links_and_literal_runtime_examples_are_not_dependencies(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    allowed = (
        '<a href="https://example.com/source">来源链接</a>'
        '<pre>fetch("/api/review")</pre>'
        '<p style="color:red">安全内联样式</p>'
        '<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">'
    )
    assembler.validate_report(_visible(html, allowed))


def test_outer_shell_network_script_and_css_are_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    script = _replace_once(
        html,
        "</body>",
        '<script>fetch("/api/review")</script></body>',
    )
    _assert_report_error(assembler, script, "external_dependency")

    style = _replace_once(
        html,
        "</head>",
        '<style>@import "https://example.com/a.css";</style></head>',
    )
    _assert_report_error(assembler, style, "external_dependency")


def test_duplicate_html_attribute_is_rejected(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'id="report-document"',
        'id="report-document" id="duplicate"',
    )
    _assert_report_error(assembler, invalid, "duplicate_attribute")


def test_guardrail_requires_exact_index_expression(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = html.replace("000001.SH + 399106.SZ", "000001.SH - 399106.SZ")
    _assert_report_error(assembler, invalid, "missing_guardrail")


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    # CLI 回归仅验证临时素材；不得扫描用户真实历史归档或依赖生产数据库。
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        isolated = ["--trade-db", str(root / "missing.db"),
                    "--emotion-history-dir", str(root), "--fx-history-dir", str(root),
                    "--daily-dir", str(root), "--emotion-leader-report", str(root / "emotion.json"),
                    "--shock-feedback-report", str(root / "shock.md"),
                    "--board-break-report", str(root / "board.md"),
                    "--calendar-source", str(root / "calendar.yaml")]
        return subprocess.run(
            [sys.executable, str(ASSEMBLER), *isolated, *args],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )


def test_cli_default_output_path_remains_compatible(
    assembler, tmp_path, monkeypatch, capsys
):
    date = DATE
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir, date)
    fake_root = tmp_path / "repo"
    expected = fake_root / "data" / "reports" / f"复盘_{date}.html"
    monkeypatch.setattr(assembler, "_repo_root", lambda: fake_root)

    calls = 0
    original_validate = assembler.validate_report

    def counted_validate(
        html,
        *,
        followup_db_path=None,
        capacity_manifest=None,
        new_high_manifest=None,
        index_intraday_manifest=None,
        exposure_context=None,
        board_break_report=None,
        sector_adjustment_risk=None,
        sector_increment=None,
        trend_review_evidence=None,
        strong_stock_feedback=None,
        strong_stock_history=None,
        sector_core_linkage=None,
        index_repair=None,
        theme_launch=None,
        theme_feedback=None,
        wave_evidence_report=None,
        market_strength_report=None,
        zhong_prefix_effect=None,
        style_market_effect=None,
        visual_identity_sources=None,
        visual_context=None,
        market_snapshot=None,
        teacher_anchors=None,
    ):
        nonlocal calls
        calls += 1
        return original_validate(
            html,
            followup_db_path=followup_db_path,
            capacity_manifest=capacity_manifest,
            new_high_manifest=new_high_manifest,
            index_intraday_manifest=index_intraday_manifest,
            exposure_context=exposure_context,
            board_break_report=board_break_report,
            sector_adjustment_risk=sector_adjustment_risk,
            sector_increment=sector_increment,
            trend_review_evidence=trend_review_evidence,
            strong_stock_feedback=strong_stock_feedback,
            strong_stock_history=strong_stock_history,
            sector_core_linkage=sector_core_linkage,
            index_repair=index_repair,
            theme_launch=theme_launch,
            theme_feedback=theme_feedback,
            wave_evidence_report=wave_evidence_report,
            market_strength_report=market_strength_report,
            zhong_prefix_effect=zhong_prefix_effect,
            style_market_effect=style_market_effect,
            visual_identity_sources=visual_identity_sources,
            visual_context=visual_context,
            market_snapshot=market_snapshot,
            teacher_anchors=teacher_anchors,
        )

    monkeypatch.setattr(assembler, "validate_report", counted_validate)
    from analyzers import sector_core_linkage
    def fail_retired_linkage(*args, **kwargs):
        raise AssertionError("已停用模块不应读取核心名单或生成缺口")
    monkeypatch.setattr(sector_core_linkage, "build", fail_retired_linkage)
    assert assembler.main([str(chunk_dir), date]) == 0

    assert calls == 1
    assert expected.exists()
    assert "data-sector-core-linkage" not in expected.read_text(encoding="utf-8")
    assert "板块核心联动" not in expected.read_text(encoding="utf-8")
    assert 'data-report-schema="compact-v2"' in expected.read_text(encoding="utf-8")
    assert str(expected) in capsys.readouterr().out


def test_visual_identity_payload_requires_source_recalculation(assembler, tmp_path):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    manifest = _new_high_manifest()
    html = assembler.attach_identity_flows(html, DATE, new_high_manifest=manifest)
    assembler.validate_report(html, new_high_manifest=manifest)
    match = re.search(r'(<script type="application/json" id="review-identity-data">)(.*?)(</script>)', html)
    assert match
    payload = json.loads(match.group(2))
    payload['new_high']['windows']['60']['added'] = ['600000.SH']
    tampered = html[:match.start(2)] + json.dumps(payload) + html[match.end(2):]
    with pytest.raises(assembler.ReportValidationError) as caught:
        assembler.validate_report(tampered, new_high_manifest=manifest)
    assert caught.value.code == 'invalid_visual_identity'


def test_cli_accepts_explicit_noncanonical_output(tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    output = tmp_path / "reports" / "复盘_2026-07-16_compact.html"

    result = _run_cli([str(chunk_dir), DATE, "--output", str(output)])

    assert result.returncode == 0, result.stderr or result.stdout
    assert output.exists()
    assert 'data-report-schema="compact-v2"' in output.read_text(encoding="utf-8")
    assert str(output) in result.stdout


def test_cli_requires_default_capacity_manifest(tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    (chunk_dir / f"capacity_{DATE}.json").unlink()
    output = tmp_path / "missing-manifest.html"

    result = _run_cli([str(chunk_dir), DATE, "--output", str(output)])

    assert result.returncode == 1
    assert "[missing_capacity_manifest]" in result.stderr
    assert not output.exists()


def test_cli_requires_default_new_high_manifest(tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    (chunk_dir / f"new_high_{DATE}.json").unlink()
    output = tmp_path / "missing-new-high-manifest.html"

    result = _run_cli([str(chunk_dir), DATE, "--output", str(output)])

    assert result.returncode == 1
    assert "[missing_new_high_manifest]" in result.stderr
    assert not output.exists()


def test_cli_requires_default_index_intraday_manifest(tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    (chunk_dir / f"index_intraday_{DATE}.json").unlink()
    output = tmp_path / "missing-index-intraday-manifest.html"

    result = _run_cli([str(chunk_dir), DATE, "--output", str(output)])

    assert result.returncode == 1
    assert "[missing_index_intraday_manifest]" in result.stderr
    assert not output.exists()


def test_cli_rejects_invalid_capacity_manifest_file(tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    manifest = chunk_dir / f"capacity_{DATE}.json"
    manifest.write_text("{invalid", encoding="utf-8")
    output = tmp_path / "invalid-manifest.html"

    result = _run_cli([str(chunk_dir), DATE, "--output", str(output)])

    assert result.returncode == 1
    assert "[invalid_capacity_manifest]" in result.stderr
    assert not output.exists()


def test_cli_accepts_explicit_capacity_manifest_path(tmp_path):
    chunk_dir = tmp_path / "chunks"
    _write_chunks(chunk_dir)
    (chunk_dir / f"capacity_{DATE}.json").unlink()
    manifest = _write_capacity_manifest(
        tmp_path,
        name="explicit-capacity.json",
    )
    output = tmp_path / "explicit-manifest.html"

    result = _run_cli(
        [
            str(chunk_dir),
            DATE,
            "--capacity-manifest",
            str(manifest),
            "--output",
            str(output),
        ]
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert output.exists()


def test_cli_returns_nonzero_without_all_seven_current_chunks(tmp_path):
    chunk_dir = tmp_path / "chunks"
    paths = _write_chunks(chunk_dir)
    paths[CHUNK_ORDER[-1]].unlink()

    result = _run_cli(
        [str(chunk_dir), DATE, "--output", str(tmp_path / "should-not-exist.html")]
    )

    assert result.returncode == 1
    assert not (tmp_path / "should-not-exist.html").exists()


# Independent FX histories: spot, quoted swaps and transaction swaps may have
# different latest dates. Missing observations must never become zero values.
def _fx_revision_history_dates():
    return (
        "2026-09-09", "2026-09-10", "2026-09-11", "2026-09-14",
        "2026-09-15", "2026-09-16", "2026-09-17", "2026-09-18",
    )


def _fx_revision_svg_elements(html):
    from html.parser import HTMLParser

    class Elements(HTMLParser):
        def __init__(self):
            super().__init__()
            self.items = []

        def handle_starttag(self, tag, attrs):
            self.items.append((tag, dict(attrs)))

    parser = Elements()
    parser.feed(html)
    return parser.items


def _fx_revision_write_daily(root, day, *, spot=True, swap=True,
                             quote_source="交易数据", spot_overrides=None,
                             swap_overrides=None):
    import yaml

    raw = {}
    if spot:
        spot_value = {
            "status": "ok", "pair": "USD/CNY",
            "_source": "chinamoney:rfx-sp-quot",
            "_source_url": "https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/rfx-sp-quot.json",
            "source_date": day,
            "snapshot_time": f"{day} 20:02:00",
            "_fetched_at": f"{day}T20:03:00",
            "price_kind": "computed_bid_ask_mid",
            "bid": 6.6952, "ask": 6.6953, "mid": 6.69525,
        }
        spot_value.update(spot_overrides or {})
        raw["forex"] = {"usd_cny": spot_value}
    if swap:
        swap_value = {
            "status": "ok", "pair": "USD/CNY", "tenor": "1Y",
            "_source": "chinamoney:fx-c-swap-fixing",
            "_source_url": "https://www.chinamoney.org.cn/r/cms/www/chinamoney/data/fx/fx-c-sw-curv-USD.CNY.json",
            "source_date": day,
            "fixing_at": f"{day} 16:30:00.0",
            "curve_time": f"{day} 16:30:00.0",
            "_fetched_at": f"{day}T20:03:00",
            "price_kind": "c_swap_fixing",
            "quote_source": quote_source, "fixing_source": quote_source,
            "swap_point_pips": -2061.0,
            "forward_rate": 6.4894, "outright_rate": 6.4894,
        }
        swap_value.update(swap_overrides or {})
        raw["fx_swaps"] = {"usd_cny_1y": swap_value}
    path = root / day / "post-market.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"raw_data": raw}, allow_unicode=True),
                    encoding="utf-8")
    return path


def test_fx_revision_spot_only_latest_date_is_retained(assembler, tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    for day in _fx_revision_history_dates():
        (archive / f"复盘_{day}.html").write_text(
            _valid_chunks(day)["s1"], encoding="utf-8"
        )
    current = _valid_chunks("2026-09-21")["s1"]
    current = current.replace('data-source-status="complete"',
                              'data-source-status="partial"')
    current, count = re.subn(
        r'<tr data-fx-instrument="c-swap-1y".*?</tr>',
        '<tr data-fx-instrument="c-swap-1y" data-status="missing" '
        'data-price-kind="missing"><td>未计算</td></tr>',
        current, count=1, flags=re.S,
    )
    assert count == 1

    points, status = assembler._load_fx_chart_points(
        current, "2026-09-21", archive
    )

    assert len(points) == 9
    assert points[-1].source_date == "2026-09-21"
    assert points[-1].spot_mid is not None
    assert points[-1].forward_rate is None
    assert points[-1].swap_point_pips is None
    assert status == "partial"
    chart = assembler._render_fx_chart(points, "2026-09-21", status)
    assert 'data-end-date="2026-09-21"' in chart
    assert f"即期 2026-09-21 {points[-1].spot_mid:.5f}" in chart
    assert f"1Y全价 2026-09-18 {points[-2].forward_rate:.4f}" in chart
    assert f"掉期点 2026-09-18 {points[-2].swap_point_pips:.2f}" in chart
    rows = [attrs for tag, attrs in _fx_revision_svg_elements(chart)
            if tag == "tr" and attrs.get("data-source-date") == "2026-09-21"]
    assert len(rows) == 1
    assert rows[0].get("data-forward-rate") not in ("0", "0.0", "0.0000")
    assert rows[0].get("data-swap-point-pips") not in ("0", "0.0", "0.00")


def test_fx_revision_html_transaction_fixing_retains_source(assembler):
    html = _valid_chunks("2026-09-21")["s1"].replace(
        'data-quote-source="报价数据"', 'data-quote-source="交易数据"'
    )

    legs, _, _ = assembler._extract_fx_legs(html, "2026-09-21")

    assert legs["2026-09-21"]["quote_source"] == "交易数据"
    assert legs["2026-09-21"]["forward_rate"] > 0
    assert legs["2026-09-21"]["swap_point_pips"] < 0


def test_fx_revision_daily_archive_has_independent_legs(assembler, tmp_path):
    daily = tmp_path / "daily"
    _fx_revision_write_daily(daily, "2026-09-18", spot=False)
    _fx_revision_write_daily(daily, "2026-09-21", swap=False)

    points, status = assembler._load_fx_chart_points(
        "", "2026-09-21", tmp_path / "empty-archive", daily_dir=daily
    )

    assert [point.source_date for point in points] == ["2026-09-18", "2026-09-21"]
    assert points[0].spot_mid is None
    assert points[0].forward_rate == pytest.approx(6.4894)
    assert points[0].swap_point_pips == pytest.approx(-2061.0)
    assert points[0].quote_source == "交易数据"
    assert points[1].spot_mid == pytest.approx(6.69525)
    assert points[1].forward_rate is None
    assert points[1].swap_point_pips is None
    assert status == "partial"


@pytest.mark.parametrize("before,after", [("报价数据", "交易数据"), ("交易数据", "报价数据")])
def test_fx_revision_source_switch_has_distinct_markers_and_dashed_bridge(assembler, before, after):
    from bs4 import BeautifulSoup
    dates = _fx_revision_history_dates()
    points = [
        assembler._FxChartPoint(
            source_date=day, spot_mid=6.7 + index / 10000,
            forward_rate=6.49 + index / 10000,
            swap_point_pips=-2000.0 - index,
            quote_source=before if index < 4 else after,
        )
        for index, day in enumerate(dates)
    ]
    chart = assembler._render_fx_chart(points, "2026-09-21", "complete")
    soup = BeautifulSoup(chart, 'html.parser')
    for series in ("fx-forward", "fx-swap", "fx-change-forward"):
        assert len(soup.select('circle.' + series)) == 4
        assert len(soup.select('rect.' + series)) == 4
        lines = soup.select('polyline.' + series)
        assert len(lines) == len(dates) - 1
        bridges = [line for line in lines if line.get('data-source-transition') == 'true']
        assert len(bridges) == 1
        bridge = bridges[0]
        assert bridge['stroke-dasharray'] == '6 4'
        assert bridge['data-source-from'] == before
        assert bridge['data-source-to'] == after
        assert bridge['data-source-start'] == dates[3]
        assert bridge['data-source-end'] == dates[4]
        assert bridge.title.get_text() == before.removesuffix('数据') + '→' + after.removesuffix('数据') + '切换'
        assert [float(token.split(',')[0]) for token in bridge['points'].split()] == pytest.approx([78 + 810 * 3 / 7, 78 + 810 * 4 / 7], abs=0.1)
        for line in lines:
            if line is bridge:
                continue
            assert bool(line.get('stroke-dasharray')) == (line['data-quote-source'] == '交易数据')
    assert not soup.select('polyline.fx-spot[data-source-transition]')
    assert not soup.select('polyline.fx-change-spot[data-source-transition]')
    assert '来源切换用虚线，缺值断线' in chart
    assert len(soup.select('line.fx-legend[stroke-dasharray]')) == 2


def test_fx_revision_missing_swap_breaks_lines_without_zero_fill(assembler):
    points = [
        assembler._FxChartPoint(
            source_date=day, spot_mid=6.7 + index / 10000,
            forward_rate=None if index == 4 else 6.49 + index / 10000,
            swap_point_pips=None if index == 4 else -2000.0 - index,
            quote_source="报价数据" if index < 4 else "交易数据",
        )
        for index, day in enumerate(_fx_revision_history_dates())
    ]

    chart = assembler._render_fx_chart(points, "2026-09-21", "partial")
    elements = _fx_revision_svg_elements(chart)

    for series in ("fx-forward", "fx-swap", "fx-change-forward"):
        lines = [attrs for tag, attrs in elements
                 if tag == "polyline" and series in attrs.get("class", "").split()]
        assert len(lines) >= 2
        spot_dots = [attrs for tag, attrs in elements
                     if tag == "circle" and "fx-spot" in attrs.get("class", "").split()]
        gap_x = float(spot_dots[4]["cx"])
        for line in lines:
            xs = [float(token.split(",")[0]) for token in line["points"].split()]
            assert not min(xs) < gap_x < max(xs)
        dots = [attrs for tag, attrs in elements
                if tag in ("circle", "rect") and
                series in attrs.get("class", "").split()]
        assert len(dots) == 7
    assert 'data-source-transition="true"' not in chart
    gap_rows = [attrs for tag, attrs in elements
                if tag == "tr" and attrs.get("data-source-date") == "2026-09-15"]
    assert len(gap_rows) == 1
    assert gap_rows[0].get("data-forward-rate") not in ("0", "0.0000")
    assert gap_rows[0].get("data-swap-point-pips") not in ("0", "0.00")
    assert "未计算" in chart or "缺失" in chart
    assert "nan" not in chart.lower()


def test_fx_revision_future_daily_archive_is_not_consumed(assembler, tmp_path):
    daily = tmp_path / "daily"
    _fx_revision_write_daily(daily, "2026-09-21", swap=False)
    _fx_revision_write_daily(daily, "2026-09-22", spot=False)

    points, _ = assembler._load_fx_chart_points(
        "", "2026-09-21", tmp_path / "empty-archive", daily_dir=daily
    )

    assert [point.source_date for point in points] == ["2026-09-21"]
    assert points[0].forward_rate is None
    assert points[0].swap_point_pips is None


@pytest.mark.parametrize("source_date", ["2026-02-30", "2026-09-22", "2026-09-18"])
def test_fx_revision_invalid_or_mismatched_source_date_is_rejected(
    assembler, tmp_path, source_date
):
    daily = tmp_path / "daily"
    _fx_revision_write_daily(
        daily, "2026-09-21",
        spot_overrides={"source_date": source_date},
        swap_overrides={"source_date": source_date},
    )

    points, _ = assembler._load_fx_chart_points(
        "", "2026-09-21", tmp_path / "empty-archive", daily_dir=daily
    )

    assert not any(point.spot_mid is not None or point.forward_rate is not None
                   or point.swap_point_pips is not None for point in points)


def test_fx_revision_history_keeps_latest_fifteen_independent_dates(assembler, tmp_path):
    daily = tmp_path / "daily"
    days = []
    candidate = date_type(2026, 8, 24)
    while candidate <= date_type(2026, 9, 21):
        if candidate.weekday() < 5:
            days.append(candidate.isoformat())
            _fx_revision_write_daily(
                daily, candidate.isoformat(), swap=candidate.day % 2 == 0
            )
        candidate += timedelta(days=1)

    points, _ = assembler._load_fx_chart_points(
        "", "2026-09-21", tmp_path / "empty-archive", daily_dir=daily
    )

    assert [point.source_date for point in points] == days[-15:]
    assert points[-1].spot_mid == pytest.approx(6.69525)
    assert points[-1].forward_rate is None
    assert points[-1].swap_point_pips is None


def test_fx_revision_spot_series_renders_when_entire_swap_history_missing(assembler):
    points = [
        assembler._FxChartPoint(
            source_date=day, spot_mid=6.7 + index / 10000,
            forward_rate=None, swap_point_pips=None, quote_source="missing",
        )
        for index, day in enumerate(_fx_revision_history_dates())
    ]

    chart = assembler._render_fx_chart(points, "2026-09-21", "partial")
    elements = _fx_revision_svg_elements(chart)

    assert 'data-rmb-fx-chart="v1"' in chart
    spot_markers = [attrs for tag, attrs in elements
                    if tag == "circle" and "fx-spot" in attrs.get("class", "").split()]
    assert len(spot_markers) == 8
    assert not [attrs for tag, attrs in elements
                if tag in ("circle", "rect", "polyline") and
                ({"fx-forward", "fx-swap"} & set(attrs.get("class", "").split()))]
    assert "未计算" in chart
    assert 'data-forward-rate="0.0000"' not in chart
    assert 'data-swap-point-pips="0.00"' not in chart


@pytest.mark.parametrize("fraction", ["0", "12345"])
def test_fx_revision_raw_fixing_short_fraction_is_accepted(
    assembler, tmp_path, fraction
):
    daily = tmp_path / "daily"
    _fx_revision_write_daily(
        daily, "2026-09-21", spot=False,
        swap_overrides={
            "fixing_at": f"2026-09-21 16:30:00.{fraction}",
            "curve_time": f"2026-09-21 16:30:00.{fraction}",
        },
    )

    points, _ = assembler._load_fx_chart_points(
        "", "2026-09-21", tmp_path / "empty-archive", daily_dir=daily
    )

    assert len(points) == 1
    assert points[0].source_date == "2026-09-21"
    assert points[0].quote_source == "交易数据"
    assert points[0].forward_rate == pytest.approx(6.4894)
    assert points[0].swap_point_pips == pytest.approx(-2061.0)


@pytest.mark.parametrize("has_valid_html", [False, True])
def test_fx_revision_absent_daily_archive_keeps_gap_or_valid_html(
    assembler, tmp_path, has_valid_html
):
    daily = tmp_path / "daily"
    archive = tmp_path / "archive"
    archive.mkdir()
    for day in (*_fx_revision_history_dates(), "2026-09-21"):
        if day != "2026-09-15":
            _fx_revision_write_daily(daily, day)
    if has_valid_html:
        (archive / "复盘_2026-09-15.html").write_text(
            _valid_chunks("2026-09-15")["s1"], encoding="utf-8"
        )

    points, status = assembler._load_fx_chart_points(
        "", "2026-09-21", archive, daily_dir=daily
    )

    assert [point.source_date for point in points] == [
        *_fx_revision_history_dates(), "2026-09-21"
    ]
    gap = next(point for point in points if point.source_date == "2026-09-15")
    if has_valid_html:
        assert gap.spot_mid is not None
        assert gap.forward_rate is not None
        assert gap.swap_point_pips is not None
        assert status == "complete"
        return
    assert gap.spot_mid is None
    assert gap.forward_rate is None
    assert gap.swap_point_pips is None
    assert status == "partial"
    chart = assembler._render_fx_chart(points, "2026-09-21", status)
    elements = _fx_revision_svg_elements(chart)
    spot_markers = [attrs for tag, attrs in elements
                    if tag == "circle" and "fx-spot" in attrs.get("class", "").split()]
    assert len(spot_markers) == 8
    gap_x = (float(spot_markers[3]["cx"]) + float(spot_markers[4]["cx"])) / 2
    for series in ("fx-spot", "fx-forward", "fx-swap"):
        lines = [attrs for tag, attrs in elements
                 if tag == "polyline" and series in attrs.get("class", "").split()]
        assert lines
        for line in lines:
            xs = [float(token.split(",")[0]) for token in line["points"].split()]
            assert not min(xs) < gap_x < max(xs)


@pytest.mark.parametrize(
    ("valid_count", "source_status"), [(0, "complete"), (7, "partial")]
)
def test_fx_revision_validator_rejects_missing_or_insufficient_observations(
    assembler, tmp_path, valid_count, source_status
):
    days = (
        "2026-07-07", "2026-07-08", "2026-07-09", "2026-07-10",
        "2026-07-13", "2026-07-14", "2026-07-15", DATE,
    )
    points = [
        assembler._FxChartPoint(day, 6.7 + index / 10000,
                                6.49 + index / 10000, -2000.0 - index)
        for index, day in enumerate(days)
    ]
    chart = assembler._render_fx_chart(points, DATE, "complete")
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    chart_pattern = (
        r'<p\b[^>]*data-rmb-fx-chart="missing-data"[^>]*>.*?</p>'
        r'|<figure\b[^>]*data-rmb-fx-chart="v1".*?</figure>'
    )
    good_html, count = re.subn(chart_pattern, lambda _: chart, html, count=1, flags=re.S)
    assert count == 1
    assembler.validate_report(good_html)

    row_count = 0

    def clear_observation(match):
        nonlocal row_count
        row_count += 1
        if row_count <= valid_count:
            return match.group()
        day = re.search(r'data-source-date="([^"]+)"', match.group()).group(1)
        return (
            f'<tr data-source-date="{day}" data-spot-mid="" '
            'data-forward-rate="" data-swap-point-pips="" data-quote-source="missing">'
            f'<td>{day}</td><td>未计算</td><td>未计算</td><td>未计算</td>'
            '<td>缺失</td></tr>'
        )

    invalid_chart = chart.replace('data-source-status="complete"',
                                  f'data-source-status="{source_status}"')
    invalid_chart = re.sub(r'<tr data-source-date=".*?</tr>',
                           clear_observation, invalid_chart, flags=re.S)
    assert row_count == 8
    invalid_html = good_html.replace(chart, invalid_chart, 1)

    _assert_report_error(assembler, invalid_html, "invalid_rmb_fx_chart")


def test_fx_chart_gap_label_and_common_baseline_change_view(assembler):
    dates = [*_fx_revision_history_dates(), '2026-09-21', '2026-09-22']
    points = [assembler._FxChartPoint(day, 6.0, 6.5, -100.0)
              for day in dates]
    points[0] = assembler._FxChartPoint(dates[0], 5.9, None, None, 'missing')
    points[2] = assembler._FxChartPoint(dates[2], 6.06, 6.435, -110.0)
    points[3] = assembler._FxChartPoint(dates[3], None, None, None, 'missing')
    points[4] = assembler._FxChartPoint(dates[4], 6.0, 6.5, -100.0, '交易数据')
    points[-1] = assembler._FxChartPoint(dates[-1], None, None, None, 'missing')
    chart = assembler._render_fx_chart(points, '2026-09-21', 'partial')
    assert f'变化幅度基准日：{dates[1]}' in chart
    assert f'{dates[2]} 1.00% 即期' in chart
    assert f'{dates[2]} -1.00% 报价数据' in chart
    assert f'{dates[0]} -1.67%' not in chart
    assert f'无有效数据日期：{dates[3]}、{dates[-1]}' in chart
    assert chart.count('>无数据</text>') == 6
    elements = _fx_revision_svg_elements(chart)
    for name in ('fx-change-spot', 'fx-change-forward'):
        lines = [attrs for tag,attrs in elements if tag=='polyline'
                 and name in attrs.get('class','').split()]
        gap_x = 78 + 810 * 3 / (len(points)-1)
        for line in lines:
            xs=[float(token.split(',')[0]) for token in line['points'].split()]
            assert not min(xs)<gap_x<max(xs)
    forward_lines=[attrs for tag,attrs in elements if tag=='polyline'
                   and 'fx-change-forward' in attrs.get('class','').split()]
    trade_x=78+810*4/(len(points)-1)
    trade_lines = [line for line in forward_lines if any(
        abs(float(t.split(',')[0])-trade_x) <= 0.1 for t in line['points'].split())]
    # The gap before the trade observation remains broken; the adjacent valid
    # quote after it is linked by the explicitly labelled source-transition dash.
    assert len(trade_lines) == 1
    assert trade_lines[0]['data-source-transition'] == 'true'
    assert trade_lines[0]['stroke-dasharray'] == '6 4'


@pytest.mark.parametrize("holiday_archive", [False, True])
def test_fx_cny_holiday_is_not_a_missing_observation(assembler, tmp_path, holiday_archive):
    daily = tmp_path / "daily"
    days = (*_fx_revision_history_dates(), "2026-09-21", "2026-09-22",
            "2026-09-23", "2026-09-24", "2026-09-28")
    for day in days:
        _fx_revision_write_daily(daily, day)
    if holiday_archive:
        _fx_revision_write_daily(daily, "2026-09-25", spot=False, swap=False)
    points, status = assembler._load_fx_chart_points(
        "", "2026-09-28", None, daily_dir=daily
    )
    assert [point.source_date for point in points] == list(days)
    assert status == "complete"
    chart = assembler._render_fx_chart(points, "2026-09-28", status)
    assert "人民币节假日：2026-09-25" in chart
    assert "无有效数据日期" not in chart
    elements = _fx_revision_svg_elements(chart)
    for series in ("fx-spot", "fx-forward", "fx-swap"):
        lines = [attrs for tag, attrs in elements
                 if tag == "polyline" and series in attrs.get("class", "").split()]
        assert len(lines) == len(days) - 1


def test_fx_cny_holiday_keeps_valid_single_leg(assembler, tmp_path):
    daily = tmp_path / "daily"
    _fx_revision_write_daily(daily, "2026-09-24")
    _fx_revision_write_daily(daily, "2026-09-25", swap=False)
    _fx_revision_write_daily(daily, "2026-09-28")
    points, status = assembler._load_fx_chart_points(
        "", "2026-09-28", None, daily_dir=daily
    )
    holiday = next(p for p in points if p.source_date == "2026-09-25")
    assert holiday.spot_mid is not None
    assert holiday.forward_rate is None
    assert status == "partial"


@pytest.mark.parametrize("before,gap,after", [
    ("2026-09-04", "2026-09-07", "2026-09-08"),  # USD holiday, not CNY
    ("2027-09-23", "2027-09-24", "2027-09-27"),  # unverified year
])
def test_fx_unverified_weekday_keeps_real_gap(assembler, tmp_path, before, gap, after):
    daily = tmp_path / "daily"
    _fx_revision_write_daily(daily, before)
    _fx_revision_write_daily(daily, after)
    points, status = assembler._load_fx_chart_points("", after, None, daily_dir=daily)
    missing = next(p for p in points if p.source_date == gap)
    assert missing.spot_mid is None and missing.forward_rate is None
    assert status == "partial"


def test_fx_chart_no_common_baseline_keeps_change_uncomputed(assembler):
    points=[assembler._FxChartPoint(day, 6.7 if i<4 else None,
                                   None if i<4 else 6.5,
                                   None if i<4 else -2000.0)
            for i,day in enumerate(_fx_revision_history_dates())]
    chart=assembler._render_fx_chart(points,'2026-09-21','partial')
    assert '缺少共同有效基准日，汇率变化幅度未计算' in chart
    assert 'class="fx-change-chart"' not in chart


@pytest.mark.parametrize('mode', ['closed', 'open', 'calendar_gap', 'source_missing'])
def test_low_price_review_holiday_uses_verified_fact_date(assembler, tmp_path, mode):
    import sqlite3
    import yaml
    fact, report = '2026-07-17', '2026-07-19'
    daily=tmp_path/'daily'; source=daily/fact;source.mkdir(parents=True)
    if mode!='source_missing':
        (source/'post-market.yaml').write_text(yaml.safe_dump({
            'date':fact,'raw_data':{'low_price_effect':_style_low_price_effect_block(fact)}}))
    db=tmp_path/'calendar.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE trade_calendar(date TEXT PRIMARY KEY,is_open INTEGER)')
        conn.executemany('INSERT INTO trade_calendar VALUES (?,?)',[(fact,1),('2026-07-18',0),(report,int(mode=='open'))])
        if mode=='calendar_gap':conn.execute("DELETE FROM trade_calendar WHERE date='2026-07-18'")
    payload=assembler.load_style_market_effect(daily,None,report,trade_db_path=db)
    if mode!='closed':
        assert payload['low_price']['status']=='source_failed'
        assert 'data-style-low-price-effect="missing-data"' in assembler._render_style_low_price_effect(payload,report)
        return
    assert payload['low_price']['date']==fact and payload['low_price']['status']=='complete'
    chunks=tmp_path/'chunks';_write_chunks(chunks,report)
    html=assembler.render_report(chunks,report,style_market_effect=payload)
    assembler.validate_report(html,style_market_effect=payload)
    assert f'data-as-of="{fact}" data-reviewed-through="{report}"' in html
    assert '07-19休市，展示历史' in html and '完整统计与口径（4组）' in html
    with pytest.raises(assembler.ReportValidationError):assembler.validate_report(html)
    bad=html.replace(f'data-as-of="{fact}" data-reviewed-through="{report}"',f'data-as-of="2026-07-18" data-reviewed-through="{report}"')
    with pytest.raises(assembler.ReportValidationError):assembler.validate_report(bad,style_market_effect=payload)
    for replacement in (f'data-as-of="2026-07-18" data-items="4"', f'data-as-of="{fact}" data-items="3"'):
        bad=html.replace(f'data-as-of="{fact}" data-items="4"',replacement)
        with pytest.raises(assembler.ReportValidationError):assembler.validate_report(bad,style_market_effect=payload)


def test_low_price_review_rejects_forged_calendar_context(assembler):
    payload=_style_market_effect_payload('2026-07-17')
    payload['low_price']['review_context']={'report_date':'2026-07-19','calendar':[
        ['2026-07-17',1],['2026-07-18',1],['2026-07-19',0]]}
    assert 'data-style-low-price-effect="missing-data"' in assembler._render_style_low_price_effect(payload,'2026-07-19')


def test_fx_history_recovery_fills_only_missing_swap_and_labels_spot(assembler, tmp_path):
    import hashlib
    from tools.fx_history import URL, parameters
    archive=tmp_path/'reports';daily=tmp_path/'daily';day='2026-09-29'
    root=archive/'fx-history'/'one';root.mkdir(parents=True)
    payload={'head':{'rep_code':'200'},'data':{'startDate':day,'endDate':day,'message':'',
      'curveType':'USD.CNY','page':1,'count':1,'total':1},'records':[{
      'curveType':'USD.CNY','time':'16:30','curveTime':day+' 16:30:00','tenor':'1Y',
      'swapPnt':-2139.79,'swapPntStr':'-2139.79','swapAllPrc':6.4898,
      'swapAllPrcStr':'6.4898','dataSource':'报价数据'}]}
    raw=json.dumps(payload).encode();(root/'response.json').write_bytes(raw)
    (root/'receipt.json').write_text(json.dumps({'schema_version':1,'source_url':URL,
      'source_date':day,'params':parameters(day),'http_status':200,'input_by':'TEST',
      'sha256':hashlib.sha256(raw).hexdigest(),'fetched_at':'2026-10-26T01:30:00+08:00'}))
    for d in [*_fx_revision_history_dates(),'2026-09-28']:_fx_revision_write_daily(daily,d)
    _fx_revision_write_daily(daily,day,spot=False,swap=False)
    points,status=assembler._load_fx_chart_points('',day,archive,daily)
    recovered=next(p for p in points if p.source_date==day)
    assert recovered.spot_mid is None and recovered.forward_rate==6.4898
    assert recovered.swap_point_pips==-2139.79 and recovered.recovered_at
    chart=assembler._render_fx_chart(points,day,status)
    assert '仅即期报价中值缺失：2026-09-29' in chart
    assert '官方历史补采' in chart
    assert '历史补采 2026-10-26' in chart
    assert '无有效数据日期：2026-09-29' not in chart
    # Valid daily facts remain authoritative even when recovery differs.
    _fx_revision_write_daily(daily,day)
    points,_=assembler._load_fx_chart_points('',day,archive,daily)
    current=next(p for p in points if p.source_date==day)
    assert not current.recovered_at and current.forward_rate!=6.4898


def test_emotion_split_has_independent_caps_and_rejects_overlap(assembler, tmp_path):
    day = "2026-10-29"
    def row(code, **kw):
        return {**_emotion_leader_report(date=day)["active"][0], "code": code, "name": code,
                "metric_as_of": day, "last_limit_up_date": day, "current_state": "震荡", **kw}
    def calendar():
        start = date_type(2026, 9, 1)
        return [{"date": (start + timedelta(days=i)).isoformat(), "is_open": int((start + timedelta(days=i)).weekday() < 5)} for i in range(59)]
    p = _emotion_leader_report(date=day, status="ok")
    p["tracking_calendar"] = calendar()
    p["active"] = [row(f"600{i:03d}.SH", manual_confirmed=True, manual_last_seen_date="2026-09-23", last_limit_up_date=None) for i in range(20)]
    p["active"] += [row("603278.SH", name="大业股份"), row("002242.SZ", name="九阳股份")]
    p["summary"]["active_count"] = 22
    fragment = assembler._render_emotion_leader(p, day)
    assert 'data-current-count="2"' in fragment and 'data-history-count="20"' in fragment
    assert 'data-displayed-count="14"' in fragment
    assert fragment.index("大业股份") < fragment.index("历史核心退潮反馈（含修复）：")
    assert fragment.count('data-code="600019.SH"') == 1
    parser = assembler._ReportParser()
    parser.feed(f'<section id="s3">{fragment}</section>')
    parser._validate_emotion_leader_contract(date_type.fromisoformat(day))
    invalid = fragment.replace('data-code="600019.SH"', 'data-code="603278.SH"')
    parser = assembler._ReportParser(); parser.feed(f'<section id="s3">{invalid}</section>')
    with pytest.raises(assembler.ReportValidationError):
        parser._validate_emotion_leader_contract(date_type.fromisoformat(day))


def test_emotion_legacy_missing_calendar_is_unverified_not_retreat(assembler):
    p = _emotion_leader_report(status="ok")
    p["active"][0].update(current_state="震荡", new_peak_today=False, manual_confirmed=True)
    fragment=assembler._render_emotion_leader(p, DATE)
    assert 'data-unverified-count="1"' in fragment
    assert 'data-history-count="0"' in fragment
    assert "missing_data" in fragment


@pytest.mark.parametrize("has_calendar", [True, False])
def test_cli_legacy_emotion_uses_selected_calendar_without_rewriting_archive(tmp_path, has_calendar):
    import sqlite3
    chunks = tmp_path / "chunks"
    _write_chunks(chunks)
    payload = _emotion_leader_report()
    payload["active"][0].update(current_state="震荡", manual_confirmed=True,
                                manual_last_seen_date=DATE, new_peak_today=False)
    archive = tmp_path / "emotion.json"
    archive.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    before = archive.read_bytes()
    db = tmp_path / "calendar.db"
    if has_calendar:
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE trade_calendar(date TEXT, is_open INTEGER)")
            conn.execute("INSERT INTO trade_calendar VALUES (?, 1)", (DATE,))
    output = tmp_path / "result.html"
    result = _run_cli([str(chunks), DATE, "--trade-db", str(db),
                       "--emotion-leader-report", str(archive), "--output", str(output)])
    assert result.returncode == 0, result.stderr or result.stdout
    html = output.read_text(encoding="utf-8")
    assert ('data-current-count="1"' if has_calendar else 'data-unverified-count="1"') in html
    assert archive.read_bytes() == before


def test_emotion_height_chart_uses_trade_calendar_date_as_open_day_spine(
    assembler, tmp_path
):
    db_path = tmp_path / "trade.db"
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "CREATE TABLE trade_calendar (date TEXT PRIMARY KEY, is_open INTEGER NOT NULL)"
        )
        open_dates: list[str] = []
        cursor = date_type.fromisoformat(DATE)
        while len(open_dates) < 22:
            if cursor.weekday() < 5:
                open_dates.append(cursor.isoformat())
            cursor -= timedelta(days=1)
        open_dates.reverse()
        connection.executemany(
            "INSERT INTO trade_calendar(date, is_open) VALUES (?, 1)",
            [(value,) for value in open_dates],
        )
        connection.execute(
            "INSERT INTO trade_calendar(date, is_open) VALUES (?, 0)",
            ("2026-07-12",),
        )
        connection.commit()
    finally:
        connection.close()

    assert assembler.load_emotion_open_dates(db_path, DATE) == tuple(
        open_dates[-20:]
    )


@pytest.mark.parametrize(
    ("fragment", "error_code"),
    [
        (_board_break_feedback_state(), "invalid_board_break_feedback"),
        (
            _style_board_break_feedback_state(),
            "invalid_style_board_break_feedback",
        ),
    ],
)
def test_board_break_profitability_contracts_are_required(
    assembler, tmp_path, fragment, error_code
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _replace_once(html, fragment, ""),
        error_code,
    )


def test_board_break_profitability_none_states_preserve_upstream_semantics(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    html = _replace_once(
        html,
        _board_break_feedback_state(),
        _board_break_feedback_state(state="none", source_status="ok"),
    )
    html = _replace_once(
        html,
        _style_board_break_feedback_state(),
        _style_board_break_feedback_state(state="none", source_status="ok"),
    )

    assembler.validate_report(html)


def test_board_break_profitability_partial_requires_visible_ops_gap(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    partial = _replace_once(
        html,
        _board_break_feedback_state(),
        _board_break_feedback_state(source_status="partial"),
    )
    partial = _replace_once(
        partial,
        _style_board_break_feedback_state(),
        _style_board_break_feedback_state(source_status="partial"),
    )

    _assert_report_error(assembler, partial, "invalid_board_break_feedback")

    partial = _replace_once(
        partial,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        "<p>[事实] 断板股次日反馈数据不完整：1 只反馈日行情缺失。</p>",
    )
    assembler.validate_report(partial)


def test_board_break_profitability_source_failure_is_not_rendered_as_zero(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    missing = _replace_once(
        html,
        _board_break_feedback_state(),
        _board_break_feedback_state(
            state="missing-data", source_status="source_failed"
        ),
    )
    missing = _replace_once(
        missing,
        _style_board_break_feedback_state(),
        _style_board_break_feedback_state(
            state="missing-data", source_status="source_failed"
        ),
    )
    missing = _replace_once(
        missing,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        "<p>[事实] 断板股次日反馈数据不完整：目标日来源失败。</p>",
    )

    assembler.validate_report(missing)
    assert "本日无断板股" not in missing


@pytest.mark.parametrize(
    "old,new",
    [
        (
            'data-connected-date="2026-07-14" data-break-date="2026-07-15" '
            'data-outcome-date="2026-07-16"',
            'data-connected-date="2026-07-15" data-break-date="2026-07-14" '
            'data-outcome-date="2026-07-16"',
        ),
        (
            'data-break-count="1" data-sample-count="1" '
            'data-feedback-coverage-pct="100.0"',
            'data-break-count="1" data-sample-count="1" '
            'data-feedback-coverage-pct="50.0"',
        ),
    ],
)
def test_board_break_feedback_rejects_timeline_or_coverage_mismatch(
    assembler, tmp_path, old, new
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")

    _assert_report_error(
        assembler,
        _replace_once(html, old, new),
        "invalid_board_break_feedback",
    )


def test_style_board_break_profitability_is_visible_fact_and_fully_stated(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    summary = _style_board_break_feedback_state()

    for replacement in (
        "",
        summary * 2,
        summary.replace("<p ", "<p hidden ", 1),
        summary.replace("[事实]", "", 1),
        _style_board_break_feedback_state(
            text="[事实] 断板股次日赚钱效应已纳入。"
        ),
    ):
        _assert_report_error(
            assembler,
            _replace_once(html, summary, replacement),
            "invalid_style_board_break_feedback",
        )


def test_style_board_break_profitability_reconciles_with_s3(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    invalid = _replace_once(
        html,
        'data-open-mean-pct="1.07" data-open-median-pct="1.07"',
        'data-open-mean-pct="9.99" data-open-median-pct="1.07"',
    )

    _assert_report_error(
        assembler,
        invalid,
        "invalid_style_board_break_feedback",
    )


def test_style_board_break_partial_can_mark_limit_state_unavailable(
    assembler, tmp_path
):
    html, _ = _render_valid(assembler, tmp_path / "chunks")
    s3_partial = _board_break_feedback_state(source_status="partial").replace(
        'data-outcome="上涨">',
        'data-outcome="上涨（涨停状态未核验）">',
    ).replace(
        "<td>上涨</td>",
        "<td>上涨（涨停状态未核验）</td>",
    )
    s4_partial = _style_board_break_feedback_state(
        source_status="partial"
    ).replace(
        'data-relimit-count="0"',
        'data-relimit-count="unavailable"',
    ).replace(
        "再涨停 0只",
        "再涨停 未计算",
    )
    partial = _replace_once(html, _board_break_feedback_state(), s3_partial)
    partial = _replace_once(
        partial,
        _style_board_break_feedback_state(),
        s4_partial,
    )
    partial = _replace_once(
        partial,
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>",
        "<p>[事实] 仅列会改变结论可信度的缺口。</p>"
        "<p>[事实] 断板股次日反馈数据不完整：涨停状态未核验。</p>",
    )

    assembler.validate_report(partial)


@pytest.mark.parametrize("target", ["gap", "module"])
def test_user_templates_cannot_borrow_budget_from_outer_evidence(assembler, tmp_path, target):
    from services.review_templates import render_templates

    _write_chunks(tmp_path)
    html = assembler.render_report(tmp_path, DATE)
    fragments, gap = render_templates(tmp_path, DATE)
    fragment = (f'<p data-review-template-gap="v1">{gap}</p>'
                if target == "gap" else fragments["sector"])
    evidence_class = ' class="evidence"' if target == "gap" else ""
    folded = (f'<details{evidence_class} data-as-of="{DATE}" data-items="1">'
              f'<summary>模板（1项）</summary><div class="evidence-body">{fragment}</div></details>')
    with pytest.raises(assembler.ReportValidationError, match="默认可见直接子节点"):
        assembler.validate_report(html.replace(fragment, folded))


def test_user_template_budget_preserves_original_character_limit(assembler, tmp_path):
    from services.review_templates import validated_fragments

    _write_chunks(tmp_path)
    html = assembler.render_report(tmp_path, DATE)
    metrics = assembler.validate_report(html)
    template_parser = assembler._ReportParser()
    template_parser.feed('<article id="report-document"><section id="s2">'
                         + validated_fragments(html, DATE) + '</section></article>')
    allowance = template_parser.metrics().visible_chars
    limit = assembler.VISIBLE_CHAR_LIMIT + allowance
    at_limit = _visible(html, "甲" * (limit - metrics.visible_chars))
    assert assembler.validate_report(at_limit).visible_chars == limit
    _assert_report_error(assembler, _visible(at_limit, "乙"), "visible_chars_exceeded")
