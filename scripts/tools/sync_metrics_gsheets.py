#!/usr/bin/env python3
"""将本地 trade.db 中的纯客观市场统计与方法论台账单向只读同步至本人私有 Google Sheets。

设计原则：
1. 只读访问本地 SQLite（`mode=ro`），绝不写业务库、不触及 TZZB 实盘流水与持仓明细。
2. 所有输出单元格严格通过隐私敏感词门禁；写入前强制核验云端表格 `shared=false` 且未在回收站。
3. 缺失值保持空字符串 `""`，绝不补零；批量写入采用 `--value-input RAW`，保留股票代码前导零并防公式注入。
4. 行业拥挤度历史分位严格截至当行日期计算，杜绝未来函数。
5. 专为 Google Sheets + Looker Studio 跨端可视化设计，支持 `--dry-run` 本地演练与 CSV 导出预览。

运行示例（仓库根目录）：
  # 本地演练（零云端写入）
  scripts/project-python -B scripts/tools/sync_metrics_gsheets.py --dry-run --input-by USER

  # 首次创建私有表格并同步（写入 manifest.json 记录 spreadsheet_id）
  scripts/project-python -B scripts/tools/sync_metrics_gsheets.py --create-if-missing --input-by USER

  # 日常原地刷新（自动复用 manifest.json 中记录的 spreadsheet_id）
  scripts/project-python -B scripts/tools/sync_metrics_gsheets.py --input-by USER
"""
from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = REPO_ROOT / "data" / "trade.db"
DEFAULT_REVIEW_ROOT = REPO_ROOT / "data" / "handwritten-review"
DEFAULT_MANIFEST_PATH = REPO_ROOT / "data" / "reports" / "gsheets-dashboard" / "manifest.json"
DEFAULT_TITLE = "A股短线统计驾驶舱"

TZ_SHANGHAI = timezone(timedelta(hours=8))

TAB_DASHBOARD = "06_可视化总览"
TAB_MARKET = "01_大盘情绪日度"
TAB_CROWDING = "02_行业拥挤度_L1"
TAB_NEW_HIGH = "03_新高行业分布"
TAB_CHART_DATA = "07_图表源数据"

CHART_HISTORY_DAYS = 40
CHART_BREADTH_DAYS = 80
CHART_TOP_NEW_HIGH = 12
DASHBOARD_CHART_COUNT = 7

# 极简晴雨表模式：仅同步首页可视化总览 + 隐藏的后台图表源数据页
MANAGED_TABS: tuple[str, ...] = (
    TAB_DASHBOARD,
    TAB_CHART_DATA,
)

SENSITIVE_PATTERNS: list[tuple[str, str]] = [
    (r"\bfundKey\b|\brzrqFundKey\b|\bmanualId\b|\bcustId\b", "不得暴露 TZZB 原始账户参数字段"),
    (r"资金账号\s*[:：]?\s*\d{6,}", "不得暴露原始证券账户标识"),
    (r"同花顺投资账本", "统计看板不得包含实盘账本明细"),
    (r"账户总资产|可用现金\s*\d|期末在持", "统计看板不得包含账户资产或持仓明细"),
    (r"持\s*\d+\s*股|成本\s*\d+(?:\.\d+)?|占总资产|累盈|市值\s*[\d,]+", "统计看板不得包含持仓股数、成本或仓位金额"),
]


@dataclass(frozen=True)
class TabPayload:
    name: str
    headers: list[str]
    rows: list[list[Any]]

    @property
    def matrix(self) -> list[list[Any]]:
        return [self.headers, *self.rows]

    @property
    def sha256(self) -> str:
        raw = json.dumps(self.matrix, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


def _num_or_blank(value: Any, *, digits: int = 2) -> Any:
    if value is None or value == "":
        return ""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    if num != num:  # NaN
        return ""
    if digits == 0:
        return int(round(num))
    return round(num, digits)


def _int_or_blank(value: Any) -> Any:
    if value is None or value == "":
        return ""
    try:
        return int(value)
    except (TypeError, ValueError):
        return ""


def _str_or_blank(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _parse_json_safe(raw: Any) -> Any:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None


def _open_readonly_db(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"数据库不存在: {resolved}")
    conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})")}


def _build_market_tab(conn: sqlite3.Connection, *, limit_days: int) -> TabPayload:
    headers = [
        "日期",
        "上证收盘",
        "上证涨跌幅(%)",
        "深成涨跌幅(%)",
        "两市成交额(亿)",
        "上涨家数",
        "下跌家数",
        "上涨占比(%)",
        "涨停家数",
        "跌停家数",
        "封板率(%)",
        "炸板率(%)",
        "最高连板",
        "10cm溢价(%)",
        "20cm溢价(%)",
        "30cm溢价(%)",
        "二板溢价(%)",
        "容量票溢价(%)",
        "首板开盘溢价(%)",
        "创新高家数",
        "Top20成交集中度(%)",
        "两融余额(亿)",
        "较前日放缩量(%)",
        "涨跌停比",
        "1进2晋级率(%)",
        "断板次日开盘溢价(%)",
        "断板次日收盘溢价(%)",
        "断板反包涨停率(%)",
        "断板有效样本数",
        "最活跃板块",
        "最活跃板块涨停数",
        "次活跃板块",
        "次活跃板块涨停数",
        "USD/CNY",
        "美债10年(%)",
        "COMEX黄金涨跌(%)",
    ]
    if not _table_exists(conn, "daily_market"):
        return TabPayload(name=TAB_MARKET, headers=headers, rows=[])

    new_high_map: dict[str, int] = {}
    if _table_exists(conn, "daily_new_high_stats"):
        for r in conn.execute("SELECT date, new_high_count FROM daily_new_high_stats"):
            if r["date"] and r["new_high_count"] is not None:
                new_high_map[str(r["date"])] = int(r["new_high_count"])

    vol_conc_map: dict[str, float] = {}
    if _table_exists(conn, "daily_volume_concentration"):
        for r in conn.execute(
            "SELECT date, total_amount_billion, market_total_billion FROM daily_volume_concentration"
        ):
            top_amt = r["total_amount_billion"]
            mkt_amt = r["market_total_billion"]
            if r["date"] and top_amt is not None and mkt_amt is not None and float(mkt_amt) > 0:
                vol_conc_map[str(r["date"])] = round(float(top_amt) / float(mkt_amt) * 100.0, 2)

    cols = _table_columns(conn, "daily_market")
    has_cb = "continuous_board_counts" in cols
    has_raw = "raw_data" in cols
    extra_select = []
    extra_select.append("continuous_board_counts" if has_cb else "NULL AS continuous_board_counts")
    extra_select.append("raw_data" if has_raw else "NULL AS raw_data")

    # 按日期升序全量遍历，严格基于相邻交易日计算放缩量与 1进2 晋级率，避免未来数据干扰
    sql = f"""
        SELECT
            date,
            sh_index_close,
            sh_index_change_pct,
            sz_index_change_pct,
            total_amount,
            advance_count,
            decline_count,
            limit_up_count,
            limit_down_count,
            seal_rate,
            broken_rate,
            highest_board,
            premium_10cm,
            premium_20cm,
            premium_30cm,
            premium_second_board,
            premium_capacity,
            premium_first_open,
            margin_balance,
            {', '.join(extra_select)}
        FROM daily_market
        ORDER BY date ASC
    """
    db_rows = conn.execute(sql).fetchall()

    # 先从全库 raw_data 收集 promotion_backfill（其存于 prev_date 行，按 pb['trade_date'] 映射到目标日）
    promo_backfill_map: dict[str, float] = {}
    parsed_raws: list[dict[str, Any]] = []
    for r in db_rows:
        rd = _parse_json_safe(r["raw_data"])
        rd_dict = rd if isinstance(rd, dict) else {}
        parsed_raws.append(rd_dict)
        pb = rd_dict.get("promotion_backfill")
        if isinstance(pb, dict):
            tdate = _str_or_blank(pb.get("trade_date"))
            f2s = pb.get("first_to_second")
            if tdate and isinstance(f2s, dict) and f2s.get("rate") is not None:
                try:
                    promo_backfill_map[tdate] = round(float(f2s["rate"]) * 100.0, 2)
                except (TypeError, ValueError):
                    pass

    asc_rows: list[list[Any]] = []
    prev_amount: float | None = None
    prev_first_board_count: int | None = None

    for r, rd_dict in zip(db_rows, parsed_raws):
        d = _str_or_blank(r["date"])
        adv = r["advance_count"]
        dec = r["decline_count"]
        adv_ratio: Any = ""
        if adv is not None and dec is not None and (int(adv) + int(dec)) > 0:
            adv_ratio = round(int(adv) / (int(adv) + int(dec)) * 100.0, 2)

        # 较前日放缩量(%)
        amt_val = r["total_amount"]
        vol_chg_pct: Any = ""
        if amt_val is not None:
            amt_f = float(amt_val)
            if prev_amount is not None and prev_amount > 0:
                vol_chg_pct = round((amt_f / prev_amount - 1.0) * 100.0, 2)
            prev_amount = amt_f
        else:
            prev_amount = None

        # 涨跌停比（跌停为 0 或缺失时不造假数，保持空值）
        lu = r["limit_up_count"]
        ld = r["limit_down_count"]
        lu_ld_ratio: Any = ""
        if lu is not None and ld is not None and int(ld) > 0:
            lu_ld_ratio = round(int(lu) / int(ld), 2)

        # 1进2 晋级率(%)：优先取精准回填 promotion_backfill，早期按相邻交易日 continuous_board_counts 计算
        cb_obj = _parse_json_safe(r["continuous_board_counts"])
        cb_dict = cb_obj if isinstance(cb_obj, dict) else {}
        cur_first = len(cb_dict.get("1") or []) if isinstance(cb_dict.get("1"), list) else None
        cur_second = len(cb_dict.get("2") or []) if isinstance(cb_dict.get("2"), list) else None

        promo_1to2: Any = promo_backfill_map.get(d, "")
        if promo_1to2 == "" and prev_first_board_count and prev_first_board_count > 0 and cur_second is not None:
            promo_1to2 = round(cur_second / prev_first_board_count * 100.0, 2)
        prev_first_board_count = cur_first

        inner = rd_dict.get("raw_data") if isinstance(rd_dict.get("raw_data"), dict) else {}

        # 断板反包次日反馈（仅在有有效样本时填入，缺失不补零）
        bbf = inner.get("board_break_feedback") if isinstance(inner.get("board_break_feedback"), dict) else {}
        bbf_sample = _int_or_blank(bbf.get("sample_count"))
        if bbf_sample != "" and bbf_sample > 0:
            bbf_open = _num_or_blank(bbf.get("open_mean_pct"), digits=2)
            bbf_close = _num_or_blank(bbf.get("close_mean_pct"), digits=2)
            bbf_relimit = (
                round(float(bbf["relimit_rate"]) * 100.0, 2)
                if bbf.get("relimit_rate") is not None
                else ""
            )
        else:
            bbf_open = bbf_close = bbf_relimit = ""
            bbf_sample = ""

        # 最活跃板块 & 次活跃板块（来自 limit_cpt_list.data）
        cpt_wrap = inner.get("limit_cpt_list") if isinstance(inner.get("limit_cpt_list"), dict) else {}
        cpt_list = cpt_wrap.get("data") if isinstance(cpt_wrap.get("data"), list) else []
        top1_name = _str_or_blank(cpt_list[0].get("name")) if len(cpt_list) >= 1 and isinstance(cpt_list[0], dict) else ""
        top1_cnt = _int_or_blank(cpt_list[0].get("up_nums")) if len(cpt_list) >= 1 and isinstance(cpt_list[0], dict) else ""
        top2_name = _str_or_blank(cpt_list[1].get("name")) if len(cpt_list) >= 2 and isinstance(cpt_list[1], dict) else ""
        top2_cnt = _int_or_blank(cpt_list[1].get("up_nums")) if len(cpt_list) >= 2 and isinstance(cpt_list[1], dict) else ""

        # 跨资产宏观三锚（汇率、美债10年、黄金涨跌）
        forex = inner.get("forex") if isinstance(inner.get("forex"), dict) else {}
        usd_cny_obj = forex.get("usd_cny") if isinstance(forex.get("usd_cny"), dict) else {}
        usd_cny = _num_or_blank(usd_cny_obj.get("close") or usd_cny_obj.get("mid"), digits=4)

        risk_ind = inner.get("risk_indicators") if isinstance(inner.get("risk_indicators"), dict) else {}
        us10y_obj = risk_ind.get("us10y") if isinstance(risk_ind.get("us10y"), dict) else {}
        us10y = _num_or_blank(us10y_obj.get("close"), digits=2)

        comms = inner.get("commodities") if isinstance(inner.get("commodities"), dict) else {}
        gold_obj = comms.get("gold") if isinstance(comms.get("gold"), dict) else {}
        gold_chg = _num_or_blank(gold_obj.get("change_pct"), digits=2)

        asc_rows.append(
            [
                d,
                _num_or_blank(r["sh_index_close"], digits=2),
                _num_or_blank(r["sh_index_change_pct"], digits=2),
                _num_or_blank(r["sz_index_change_pct"], digits=2),
                _num_or_blank(amt_val, digits=2),
                _int_or_blank(adv),
                _int_or_blank(dec),
                adv_ratio,
                _int_or_blank(lu),
                _int_or_blank(ld),
                _num_or_blank(r["seal_rate"], digits=2),
                _num_or_blank(r["broken_rate"], digits=2),
                _int_or_blank(r["highest_board"]),
                _num_or_blank(r["premium_10cm"], digits=2),
                _num_or_blank(r["premium_20cm"], digits=2),
                _num_or_blank(r["premium_30cm"], digits=2),
                _num_or_blank(r["premium_second_board"], digits=2),
                _num_or_blank(r["premium_capacity"], digits=2),
                _num_or_blank(r["premium_first_open"], digits=2),
                new_high_map.get(d, ""),
                vol_conc_map.get(d, ""),
                _num_or_blank(r["margin_balance"], digits=2),
                vol_chg_pct,
                lu_ld_ratio,
                promo_1to2,
                bbf_open,
                bbf_close,
                bbf_relimit,
                bbf_sample,
                top1_name,
                top1_cnt,
                top2_name,
                top2_cnt,
                usd_cny,
                us10y,
                gold_chg,
            ]
        )

    rows = list(reversed(asc_rows))
    if limit_days > 0:
        rows = rows[:limit_days]

    return TabPayload(name=TAB_MARKET, headers=headers, rows=rows)


def _extract_share_pct(item: dict[str, Any], market_total_billion: Any) -> float | None:
    raw_share = item.get("share_pct")
    if raw_share is not None and raw_share != "":
        try:
            val = float(raw_share)
            if val == val:
                return val
        except (TypeError, ValueError):
            pass
    amt = item.get("amount_billion")
    if amt is not None and market_total_billion is not None:
        try:
            amt_f = float(amt)
            mkt_f = float(market_total_billion)
            if mkt_f > 0 and amt_f >= 0:
                return amt_f / mkt_f * 100.0
        except (TypeError, ValueError):
            pass
    return None


def _crowding_regime(pct_rank: float | None) -> str:
    if pct_rank is None:
        return ""
    if pct_rank >= 90.0:
        return "过热(≥90%)"
    if pct_rank >= 75.0:
        return "偏高(75-90%)"
    if pct_rank <= 25.0:
        return "低拥挤(≤25%)"
    return "正常区间"


def _build_crowding_tab(conn: sqlite3.Connection, *, sector_days: int) -> TabPayload:
    headers = [
        "日期",
        "行业代码",
        "行业名称",
        "成交额(亿)",
        "全市场占比(%)",
        "历史拥挤度分位(%)",
        "5日占比变化(pp)",
        "拥挤状态",
        "历史样本天数",
    ]
    if not _table_exists(conn, "sector_crowding_daily"):
        return TabPayload(name=TAB_CROWDING, headers=headers, rows=[])

    # 按日期升序全量扫描，确保每行历史分位严格截至当行日期（零未来函数）。
    all_rows = conn.execute(
        "SELECT date, market_total_billion, sectors_json FROM sector_crowding_daily ORDER BY date ASC"
    ).fetchall()
    if not all_rows:
        return TabPayload(name=TAB_CROWDING, headers=headers, rows=[])

    all_dates = [str(r["date"]) for r in all_rows if r["date"]]
    if sector_days > 0 and len(all_dates) > sector_days:
        target_dates = set(all_dates[-sector_days:])
    else:
        target_dates = set(all_dates)

    sorted_shares: dict[str, list[float]] = defaultdict(list)
    recent_shares: dict[str, list[float]] = defaultdict(list)
    output_rows: list[list[Any]] = []

    for r in all_rows:
        d = _str_or_blank(r["date"])
        if not d:
            continue
        mkt_total = r["market_total_billion"]
        sectors = _parse_json_safe(r["sectors_json"])
        if not isinstance(sectors, list):
            continue

        day_records: list[list[Any]] = []
        for item in sectors:
            if not isinstance(item, dict) or item.get("level") != "L1":
                continue
            code = _str_or_blank(item.get("code"))
            name = _str_or_blank(item.get("name"))
            if not code or not name:
                continue

            share = _extract_share_pct(item, mkt_total)
            hist_sorted = sorted_shares[code]
            hist_recent = recent_shares[code]

            pct_rank: float | None = None
            delta_5d: Any = ""
            sample_count = len(hist_sorted)

            if share is not None:
                bisect.insort(hist_sorted, share)
                sample_count = len(hist_sorted)
                # 百分位 = 截至当日（含当日）<= 当日占比的样本比例
                le_count = bisect.bisect_right(hist_sorted, share)
                pct_rank = round(le_count / sample_count * 100.0, 2)

                if len(hist_recent) >= 5:
                    delta_5d = round(share - hist_recent[-5], 2)
                hist_recent.append(share)
                if len(hist_recent) > 10:
                    del hist_recent[:-10]

            if d in target_dates:
                day_records.append(
                    [
                        d,
                        code,
                        name,
                        _num_or_blank(item.get("amount_billion"), digits=2),
                        round(share, 2) if share is not None else "",
                        pct_rank if pct_rank is not None else "",
                        delta_5d,
                        _crowding_regime(pct_rank),
                        sample_count if sample_count > 0 else "",
                    ]
                )

        if day_records:
            # 当日按全市场占比降序排列
            day_records.sort(
                key=lambda row: float(row[4]) if row[4] != "" else -1.0,
                reverse=True,
            )
            output_rows.extend(day_records)

    # 最终按日期降序，同日保持占比降序
    output_rows.sort(
        key=lambda row: (row[0], float(row[4]) if row[4] != "" else -1.0),
        reverse=True,
    )
    return TabPayload(name=TAB_CROWDING, headers=headers, rows=output_rows)


def _build_new_high_tab(conn: sqlite3.Connection, *, sector_days: int) -> TabPayload:
    headers = [
        "日期",
        "行业名称",
        "行业新高家数",
        "当日全市场新高数",
        "占当日新高比例(%)",
        "代表标的(前3)",
    ]
    if not _table_exists(conn, "daily_new_high_stats"):
        return TabPayload(name=TAB_NEW_HIGH, headers=headers, rows=[])

    sql = """
        SELECT date, new_high_count, sector_summary_json
        FROM daily_new_high_stats
        ORDER BY date DESC
    """
    params: tuple[Any, ...] = ()
    if sector_days > 0:
        sql += " LIMIT ?"
        params = (sector_days,)

    rows: list[list[Any]] = []
    for r in conn.execute(sql, params):
        d = _str_or_blank(r["date"])
        total_nh = r["new_high_count"]
        summary = _parse_json_safe(r["sector_summary_json"])
        if not d or not isinstance(summary, list):
            continue

        day_items: list[list[Any]] = []
        for item in summary:
            if not isinstance(item, dict):
                continue
            ind = _str_or_blank(item.get("industry"))
            cnt = _int_or_blank(item.get("count"))
            if not ind or cnt == "" or cnt <= 0:
                continue
            ratio: Any = ""
            if total_nh is not None and int(total_nh) > 0:
                ratio = round(int(cnt) / int(total_nh) * 100.0, 2)
            stocks = item.get("stocks") or []
            names: list[str] = []
            if isinstance(stocks, list):
                for s in stocks[:3]:
                    if isinstance(s, dict) and s.get("name"):
                        names.append(str(s["name"]).strip())
                    elif isinstance(s, str) and s.strip():
                        names.append(s.strip())
            day_items.append(
                [
                    d,
                    ind,
                    cnt,
                    _int_or_blank(total_nh),
                    ratio,
                    "、".join(names),
                ]
            )
        day_items.sort(key=lambda row: int(row[2]), reverse=True)
        rows.extend(day_items)

    return TabPayload(name=TAB_NEW_HIGH, headers=headers, rows=rows)


def _compute_breadth_ma_block(market_tab: TabPayload, *, days: int = CHART_BREADTH_DAYS) -> list[list[Any]]:
    """仿通达信 880005 涨跌家数日线：按全量升序序列计算上涨家数及 MA5/MA10/MA20/MA60，取近 N 日。"""
    asc_mkt = list(reversed(market_tab.rows))
    valid_window: list[int] = []
    out_all: list[list[Any]] = []
    mmdd = lambda v: str(v)[5:] if len(str(v)) >= 10 else v

    for r in asc_mkt:
        d = mmdd(r[0])
        adv = r[5]
        if adv != "" and adv is not None:
            adv_int = int(adv)
            valid_window.append(adv_int)
            ma5: Any = round(sum(valid_window[-5:]) / 5.0, 2) if len(valid_window) >= 5 else ""
            ma10: Any = round(sum(valid_window[-10:]) / 10.0, 2) if len(valid_window) >= 10 else ""
            ma20: Any = round(sum(valid_window[-20:]) / 20.0, 2) if len(valid_window) >= 20 else ""
            ma60: Any = round(sum(valid_window[-60:]) / 60.0, 2) if len(valid_window) >= 60 else ""
            out_all.append([d, adv_int, ma5, ma10, ma20, ma60])
        else:
            out_all.append([d, "", "", "", "", ""])

    if days > 0 and len(out_all) > days:
        return out_all[-days:]
    return out_all


def _build_chart_data_tab(
    market_tab: TabPayload,
    new_high_tab: TabPayload,
) -> TabPayload:
    """构建专供 Google Sheets 7 张内置图表绑定的固定列区块（共 23 列 A..W，时间升序：左旧→右新）。"""
    headers = [
        # 区块 A (col 0..6): 近40日量能、涨跌停、连板高度与接力生态
        "日期",
        "两市成交额(亿)",
        "涨停家数",
        "跌停家数",
        "最高连板",
        "1进2晋级率(%)",
        "炸板率(%)",
        # 区块 B (col 7..13): 近40日全套溢价（风格4线 + 断板开/收）
        "日期_溢价",
        "10cm溢价(%)",
        "20cm溢价(%)",
        "二板溢价(%)",
        "容量票溢价(%)",
        "断板次日开盘溢价(%)",
        "断板次日收盘溢价(%)",
        # 区块 C (col 14..16): 近30日新高最活跃行业 Top12
        "行业名称_新高",
        "近30日新高累计家数",
        "上榜天数",
        # 区块 D (col 17..22): 近80日上涨家数 + MA5/MA10/MA20/MA60（仿880005）
        "日期_涨跌",
        "上涨家数",
        "MA5",
        "MA10",
        "MA20",
        "MA60",
    ]

    mmdd = lambda v: str(v)[5:] if len(str(v)) >= 10 else v
    recent_40 = list(reversed(market_tab.rows[:CHART_HISTORY_DAYS]))
    block_a = [[mmdd(r[0]), r[4], r[8], r[9], r[12], r[24], r[11]] for r in recent_40]
    block_b = [[mmdd(r[0]), r[13], r[14], r[16], r[17], r[25], r[26]] for r in recent_40]

    # 区块 C：近 30 个有新高记录的交易日，按行业累加新高家数取 Top12
    block_c: list[list[Any]] = []
    if new_high_tab.rows:
        nh_dates: list[str] = []
        seen_d: set[str] = set()
        for r in new_high_tab.rows:
            d = str(r[0])
            if d not in seen_d:
                seen_d.add(d)
                nh_dates.append(d)
                if len(nh_dates) >= 30:
                    break
        target_nh_dates = set(nh_dates)
        nh_sum: dict[str, int] = defaultdict(int)
        nh_days: dict[str, int] = defaultdict(int)
        for r in new_high_tab.rows:
            if str(r[0]) in target_nh_dates:
                ind = str(r[1])
                nh_sum[ind] += int(r[2]) if r[2] != "" else 0
                nh_days[ind] += 1
        top_nh = sorted(nh_sum.items(), key=lambda kv: (-kv[1], -nh_days[kv[0]], kv[0]))[:CHART_TOP_NEW_HIGH]
        block_c = [[ind, cnt, nh_days[ind]] for ind, cnt in top_nh]

    block_d = _compute_breadth_ma_block(market_tab, days=CHART_BREADTH_DAYS)

    max_rows = max(len(block_a), len(block_b), len(block_c), len(block_d), 1)
    rows: list[list[Any]] = []
    for i in range(max_rows):
        a = block_a[i] if i < len(block_a) else [""] * 7
        b = block_b[i] if i < len(block_b) else [""] * 7
        c = block_c[i] if i < len(block_c) else [""] * 3
        d_row = block_d[i] if i < len(block_d) else [""] * 6
        rows.append([*a, *b, *c, *d_row])

    return TabPayload(name=TAB_CHART_DATA, headers=headers, rows=rows)


def _build_dashboard_tab(
    market_tab: TabPayload,
    *,
    synced_at: str,
) -> TabPayload:
    """构建 06_可视化总览 顶部 KPI 摘要区（第 4 行以下放置 8 张原生嵌入式图表）。"""
    del synced_at
    headers = [
        "最新交易日",
        "上证收盘 / 涨跌",
        "成交额(亿) / 较前日",
        "涨停 / 1进2晋级率",
        "最高连板 / 封板率",
        "10cm / 20cm / 二板溢价",
        "断板次日开/收溢价",
        "最活跃板块 / 两融(亿)",
    ]

    if market_tab.rows:
        m = market_tab.rows[0]
        latest_date = m[0]
        sh_str = f"{m[1]} ({m[2]}%)" if m[1] != "" and m[2] != "" else str(m[1])
        amt_str = f"{m[4]} ({m[22]}%)" if m[4] != "" and m[22] != "" else str(m[4])
        promo_str = f"{m[24]}%" if m[24] != "" else "缺"
        lu_str = f"{m[8]}家 / {promo_str}" if m[8] != "" else ""
        hb_str = f"{m[12]}板 / {m[10]}%" if m[12] != "" and m[10] != "" else str(m[12])
        prem_str = f"{m[13]}% / {m[14]}% / {m[16]}%"
        bbf_str = f"{m[25]}% / {m[26]}%" if m[25] != "" and m[26] != "" else "无样本"
        top_sec = f"{m[29]}({m[30]})" if m[29] and m[30] != "" else str(m[29])
        margin_s = f"{m[21]}" if m[21] != "" else ""
        tail_str = " / ".join(x for x in (top_sec, margin_s) if x)
    else:
        latest_date = sh_str = amt_str = lu_str = hb_str = prem_str = bbf_str = tail_str = ""

    rows = [
        [latest_date, sh_str, amt_str, lu_str, hb_str, prem_str, bbf_str, tail_str],
    ]
    return TabPayload(name=TAB_DASHBOARD, headers=headers, rows=rows)


def build_all_tabs(
    db_path: Path,
    *,
    review_root: Path = DEFAULT_REVIEW_ROOT,
    market_days: int = 0,
    sector_days: int = 60,
    input_by: str = "USER",
    synced_at: str | None = None,
) -> list[TabPayload]:
    del review_root, input_by  # 保留参数签名兼容
    ts = synced_at or datetime.now(TZ_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S+08:00")
    conn = _open_readonly_db(db_path)
    try:
        market_tab = _build_market_tab(conn, limit_days=market_days)
        new_high_tab = _build_new_high_tab(conn, sector_days=sector_days)
    finally:
        conn.close()

    chart_data_tab = _build_chart_data_tab(market_tab, new_high_tab)
    dashboard_tab = _build_dashboard_tab(market_tab, synced_at=ts)
    tabs = [dashboard_tab, chart_data_tab]
    for tab in tabs:
        check_privacy_rows(tab)
    return tabs


def check_privacy_rows(tab: TabPayload) -> None:
    for r_idx, row in enumerate(tab.matrix, 1):
        for c_idx, cell in enumerate(row, 1):
            if cell is None or cell == "":
                continue
            text = str(cell)
            for pat, desc in SENSITIVE_PATTERNS:
                if re.search(pat, text):
                    raise RuntimeError(
                        f"隐私红线硬拦截：分页 {tab.name} R{r_idx}C{c_idx} {desc}（命中片段={text[:60]}）"
                    )


def _run_cli(binary: str, args: list[str], *, max_retries: int = 3) -> str:
    cmd = [binary, *args]
    delay = 4.0
    last_err = ""
    for attempt in range(max_retries + 1):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
        combined = f"{proc.stdout}\n{proc.stderr}"
        last_err = combined.strip()
        is_rate_limit = any(
            k in combined
            for k in ("RATE_LIMIT_EXCEEDED", "rateLimitExceeded", "Error 429", "Quota exceeded", "RESOURCE_EXHAUSTED")
        )
        if is_rate_limit and attempt < max_retries:
            print(
                f"[{binary}] 触发速率限制，{delay:.0f}s 后第 {attempt + 1}/{max_retries} 次重试...",
                file=sys.stderr,
            )
            time.sleep(delay)
            delay *= 2
            continue
        break
    raise RuntimeError(f"{binary} 命令失败 ({' '.join(cmd)}): {last_err}")


def _parse_json_cli(raw: str, context: str) -> Any:
    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"解析 {context} JSON 失败: {exc}; 原始输出={text[:300]}") from exc


def verify_private_spreadsheet(spreadsheet_id: str, *, max_retries: int = 3) -> dict[str, Any]:
    raw = _run_cli("gdrive", ["readonly", "info", spreadsheet_id, "--json"], max_retries=max_retries)
    info = _parse_json_cli(raw, "gdrive info")
    if not isinstance(info, dict):
        raise RuntimeError(f"无法核验表格隐私状态: {spreadsheet_id}")
    if info.get("trashed") is True:
        raise RuntimeError(f"目标表格位于回收站，禁止同步: {spreadsheet_id}")
    if info.get("shared") is True:
        raise RuntimeError(
            f"隐私红线硬拦截：目标表格 {info.get('name', spreadsheet_id)} 处于共享状态 (shared=true)，拒绝写入！"
        )
    return info


def _load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_manifest(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _dump_tabs_csv(tabs: list[TabPayload], out_dir: Path) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for tab in tabs:
        csv_path = out_dir / f"{tab.name}.csv"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerows(tab.matrix)
        written.append(str(csv_path))
    return written


def _extract_spreadsheet_id(raw: Any) -> str:
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{"):
            try:
                raw = json.loads(text)
            except json.JSONDecodeError:
                pass
    if isinstance(raw, dict):
        for key in ("spreadsheetId", "spreadsheet_id", "id"):
            val = raw.get(key)
            if isinstance(val, str) and len(val) >= 10:
                return val
    if isinstance(raw, str):
        m_id = re.search(r"\(ID:\s*([A-Za-z0-9_-]{10,})\)", raw)
        if m_id:
            return m_id.group(1)
        m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{10,})", raw)
        if m:
            return m.group(1)
        m2 = re.search(r"\b([A-Za-z0-9_-]{25,})\b", raw)
        if m2:
            return m2.group(1)
    raise RuntimeError(f"无法从创建回执中解析 spreadsheetId: {raw!r}")


def _extract_sheet_map(raw_sheets: Any) -> dict[str, int]:
    """解析 gsheets readonly list-sheets --json 返回结果，映射 title -> sheetId。"""
    result: dict[str, int] = {}
    items: list[Any] = []
    if isinstance(raw_sheets, list):
        items = raw_sheets
    elif isinstance(raw_sheets, dict):
        for key in ("sheets", "items", "data"):
            if isinstance(raw_sheets.get(key), list):
                items = raw_sheets[key]
                break
    for item in items:
        if not isinstance(item, dict):
            continue
        props = item.get("properties") if isinstance(item.get("properties"), dict) else item
        title = props.get("title") or props.get("name")
        sid = props.get("sheetId") if "sheetId" in props else props.get("sheet_id", props.get("id"))
        if isinstance(title, str) and sid is not None:
            result[title] = int(sid)
    return result


def _ensure_sheets_structure(
    spreadsheet_id: str,
    tabs: list[TabPayload],
    *,
    max_retries: int = 3,
) -> dict[str, int]:
    raw = _run_cli("gsheets", ["readonly", "list-sheets", spreadsheet_id, "--json"], max_retries=max_retries)
    sheet_map = _extract_sheet_map(_parse_json_cli(raw, "list-sheets"))

    # 如果是新建表格，复用默认首个 Sheet（通常是 Sheet1 / 工作表1）重命名为 00_同步说明
    if tabs[0].name not in sheet_map and len(sheet_map) == 1:
        sole_title, sole_id = next(iter(sheet_map.items()))
        if sole_title in ("Sheet1", "Sheet 1", "工作表1"):
            _run_cli(
                "gsheets",
                ["mutate", "rename-sheet", spreadsheet_id, "--sheet-id", str(sole_id), "--title", tabs[0].name],
                max_retries=max_retries,
            )
            del sheet_map[sole_title]
            sheet_map[tabs[0].name] = sole_id

    for tab in tabs:
        if tab.name not in sheet_map:
            _run_cli(
                "gsheets",
                ["mutate", "add-sheet", spreadsheet_id, "--title", tab.name],
                max_retries=max_retries,
            )

    raw_after = _run_cli("gsheets", ["readonly", "list-sheets", spreadsheet_id, "--json"], max_retries=max_retries)
    return _extract_sheet_map(_parse_json_cli(raw_after, "list-sheets after ensure"))


def _format_tabs(
    spreadsheet_id: str,
    tabs: list[TabPayload],
    sheet_map: dict[str, int],
    *,
    max_retries: int = 3,
) -> None:
    _run_cli(
        "gsheets",
        ["mutate", "change-settings", spreadsheet_id, "--locale", "zh_CN", "--timezone", "Asia/Shanghai"],
        max_retries=max_retries,
    )
    for tab in tabs:
        sid = sheet_map.get(tab.name)
        if sid is None:
            continue
        col_count = max(1, len(tab.headers))
        _run_cli(
            "gsheets",
            [
                "mutate",
                "format",
                spreadsheet_id,
                "--sheet-id",
                str(sid),
                "--start-row",
                "0",
                "--end-row",
                "1",
                "--start-col",
                "0",
                "--end-col",
                str(col_count),
                "--bold",
                "--align",
                "CENTER",
                "--bg-color",
                "#1F2937",
                "--fg-color",
                "#FFFFFF",
            ],
            max_retries=max_retries,
        )
        if tab.name != TAB_DASHBOARD:
            _run_cli(
                "gsheets",
                ["mutate", "freeze", spreadsheet_id, "--sheet-id", str(sid), "--rows", "1", "--cols", "1"],
                max_retries=max_retries,
            )
            _run_cli(
                "gsheets",
                [
                    "mutate",
                    "autosize",
                    spreadsheet_id,
                    "--sheet-id",
                    str(sid),
                    "--start-col",
                    "0",
                    "--end-col",
                    str(col_count),
                ],
                max_retries=max_retries,
            )


def _col_letter(n: int) -> str:
    """1-based column index to A1 column letters."""
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _grid_range(sheet_id: int, start_row: int, end_row: int, start_col: int, end_col: int) -> dict[str, Any]:
    return {
        "sheetId": sheet_id,
        "startRowIndex": start_row,
        "endRowIndex": end_row,
        "startColumnIndex": start_col,
        "endColumnIndex": end_col,
    }


def _rgb(hex_color: str) -> dict[str, float]:
    h = hex_color.lstrip("#")
    return {
        "red": round(int(h[0:2], 16) / 255.0, 4),
        "green": round(int(h[2:4], 16) / 255.0, 4),
        "blue": round(int(h[4:6], 16) / 255.0, 4),
    }


def build_dashboard_chart_requests(
    *,
    dashboard_sheet_id: int,
    chart_data_sheet_id: int,
    existing_chart_ids: list[int],
    margin_axis_bounds: dict[str, float] | None = None,
    sh_axis_bounds: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """生成 Google Sheets 原生 BatchUpdateSpreadsheetRequest 请求，布局 2x2 嵌入式专业图表。"""
    del margin_axis_bounds, sh_axis_bounds  # 保留可选关键字参数签名兼容
    reqs: list[dict[str, Any]] = []

    # 将 06_可视化总览 放到首个标签页，取消行列冻结与网格线，固定 8 列等宽（170px × 8 = 1360px）；同时隐藏后台 07_图表源数据页
    reqs.append(
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": dashboard_sheet_id,
                    "index": 0,
                    "hidden": False,
                    "gridProperties": {
                        "hideGridlines": True,
                        "frozenRowCount": 0,
                        "frozenColumnCount": 0,
                    },
                },
                "fields": "index,hidden,gridProperties.hideGridlines,gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
            }
        }
    )
    reqs.append(
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": chart_data_sheet_id,
                    "hidden": True,
                },
                "fields": "hidden",
            }
        }
    )
    reqs.append(
        {
            "updateDimensionProperties": {
                "range": {
                    "sheetId": dashboard_sheet_id,
                    "dimension": "COLUMNS",
                    "startIndex": 0,
                    "endIndex": 8,
                },
                "properties": {"pixelSize": 170},
                "fields": "pixelSize",
            }
        }
    )
    reqs.append(
        {
            "updateDimensionProperties": {
                "range": {
                    "sheetId": dashboard_sheet_id,
                    "dimension": "ROWS",
                    "startIndex": 0,
                    "endIndex": 2,
                },
                "properties": {"pixelSize": 32},
                "fields": "pixelSize",
            }
        }
    )

    # 先清理已有旧图表（仅在重建时传入）
    for cid in existing_chart_ids:
        reqs.append({"deleteEmbeddedObject": {"objectId": cid}})

    row_end_40 = 1 + CHART_HISTORY_DAYS
    row_end_80 = 1 + CHART_BREADTH_DAYS
    row_end_nh = 1 + CHART_TOP_NEW_HIGH

    # 图 1（左上）：近40日 两市成交额(亿) 与 涨停家数 走势（COMBO 双轴）
    reqs.append(
        {
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "近40日 两市成交额(亿) 与 涨停家数 走势",
                        "basicChart": {
                            "chartType": "COMBO",
                            "legendPosition": "TOP_LEGEND",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "交易日"},
                                {"position": "LEFT_AXIS", "title": "成交额(亿)"},
                                {"position": "RIGHT_AXIS", "title": "涨停家数"},
                            ],
                            "domains": [
                                {
                                    "domain": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 0, 1)]
                                        }
                                    }
                                }
                            ],
                            "series": [
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 1, 2)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "type": "COLUMN",
                                    "color": _rgb("#93C5FD"),
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 2, 3)]
                                        }
                                    },
                                    "targetAxis": "RIGHT_AXIS",
                                    "type": "LINE",
                                    "color": _rgb("#EF4444"),
                                    "lineStyle": {"width": 2, "type": "SOLID"},
                                },
                            ],
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dashboard_sheet_id, "rowIndex": 3, "columnIndex": 0},
                            "offsetXPixels": 4,
                            "offsetYPixels": 8,
                            "widthPixels": 660,
                            "heightPixels": 370,
                        }
                    },
                }
            }
        }
    )

    # 图 2（第1排右）：近40日 最高连板高度 与 跌停家数（COMBO 双轴：跌停绿柱左轴 + 最高板红线右轴，绑定区块 A col 0, 3, 4）
    reqs.append(
        {
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "近40日 最高连板高度 与 跌停家数 走势",
                        "basicChart": {
                            "chartType": "COMBO",
                            "legendPosition": "TOP_LEGEND",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "交易日"},
                                {"position": "LEFT_AXIS", "title": "跌停家数"},
                                {"position": "RIGHT_AXIS", "title": "最高连板(板)"},
                            ],
                            "domains": [
                                {
                                    "domain": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 0, 1)]
                                        }
                                    }
                                }
                            ],
                            "series": [
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 3, 4)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "type": "COLUMN",
                                    "color": _rgb("#86EFAC"),
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 4, 5)]
                                        }
                                    },
                                    "targetAxis": "RIGHT_AXIS",
                                    "type": "LINE",
                                    "color": _rgb("#DC2626"),
                                    "lineStyle": {"width": 2, "type": "SOLID"},
                                    "pointStyle": {"size": 4, "shape": "CIRCLE"},
                                },
                            ],
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dashboard_sheet_id, "rowIndex": 3, "columnIndex": 4},
                            "offsetXPixels": 16,
                            "offsetYPixels": 8,
                            "widthPixels": 660,
                            "heightPixels": 370,
                        }
                    },
                }
            }
        }
    )

    # 图 3（第2排左）：近40日 风格赚钱效应溢价对比 (%)（多线折线图，绑定区块 B col 7..11）
    reqs.append(
        {
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "近40日 风格赚钱效应溢价对比 (%)",
                        "basicChart": {
                            "chartType": "LINE",
                            "legendPosition": "TOP_LEGEND",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "交易日"},
                                {"position": "LEFT_AXIS", "title": "次日溢价(%)"},
                            ],
                            "domains": [
                                {
                                    "domain": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 7, 8)]
                                        }
                                    }
                                }
                            ],
                            "series": [
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 8, 9)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#2563EB"),
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 9, 10)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#DC2626"),
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 10, 11)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#D97706"),
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 11, 12)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#059669"),
                                },
                            ],
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dashboard_sheet_id, "rowIndex": 22, "columnIndex": 0},
                            "offsetXPixels": 4,
                            "offsetYPixels": 8,
                            "widthPixels": 660,
                            "heightPixels": 370,
                        }
                    },
                }
            }
        }
    )

    # 图 4（第2排右）：近40日 断板反包次日开盘/收盘溢价 (%)（绑定区块 B col 7, 12, 13）
    reqs.append(
        {
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "近40日 断板反包次日开盘/收盘溢价 (%)",
                        "basicChart": {
                            "chartType": "LINE",
                            "legendPosition": "TOP_LEGEND",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "反馈交易日"},
                                {"position": "LEFT_AXIS", "title": "断板次日溢价(%)"},
                            ],
                            "domains": [
                                {
                                    "domain": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 7, 8)]
                                        }
                                    }
                                }
                            ],
                            "series": [
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 12, 13)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#7C3AED"),
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 13, 14)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#E11D48"),
                                    "lineStyle": {"width": 2, "type": "SOLID"},
                                },
                            ],
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dashboard_sheet_id, "rowIndex": 22, "columnIndex": 4},
                            "offsetXPixels": 16,
                            "offsetYPixels": 8,
                            "widthPixels": 660,
                            "heightPixels": 370,
                        }
                    },
                }
            }
        }
    )

    # 图 5（第3排左）：近40日 1进2晋级率(%) 与 炸板率(%) 走势（绑定区块 A col 0, 5, 6）
    reqs.append(
        {
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "近40日 1进2晋级率(%) 与 炸板率(%) 走势",
                        "basicChart": {
                            "chartType": "LINE",
                            "legendPosition": "TOP_LEGEND",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "交易日"},
                                {"position": "LEFT_AXIS", "title": "比率(%)"},
                            ],
                            "domains": [
                                {
                                    "domain": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 0, 1)]
                                        }
                                    }
                                }
                            ],
                            "series": [
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 5, 6)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#059669"),
                                    "lineStyle": {"width": 2, "type": "SOLID"},
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_40, 6, 7)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#64748B"),
                                },
                            ],
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dashboard_sheet_id, "rowIndex": 41, "columnIndex": 0},
                            "offsetXPixels": 4,
                            "offsetYPixels": 8,
                            "widthPixels": 660,
                            "heightPixels": 400,
                        }
                    },
                }
            }
        }
    )

    # 图 6（第3排右）：近30日 创新高最活跃行业 Top12（绑定区块 C col 14..15）
    reqs.append(
        {
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "近30日 创新高最活跃行业 Top12（累计家数）",
                        "basicChart": {
                            "chartType": "BAR",
                            "legendPosition": "NO_LEGEND",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "累计创新高家数"},
                                {"position": "LEFT_AXIS", "title": "申万二级行业"},
                            ],
                            "domains": [
                                {
                                    "domain": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_nh, 14, 15)]
                                        }
                                    }
                                }
                            ],
                            "series": [
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_nh, 15, 16)]
                                        }
                                    },
                                    "targetAxis": "BOTTOM_AXIS",
                                    "color": _rgb("#0D9488"),
                                    "dataLabel": {"type": "DATA"},
                                }
                            ],
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dashboard_sheet_id, "rowIndex": 41, "columnIndex": 4},
                            "offsetXPixels": 16,
                            "offsetYPixels": 8,
                            "widthPixels": 660,
                            "heightPixels": 400,
                        }
                    },
                }
            }
        }
    )

    # 图 7（第4排通栏宽屏）：仿通达信 880005 涨跌家数日线（近80日 上涨家数带红点 + MA5/MA10/MA20/MA60，绑定区块 D col 17..22）
    reqs.append(
        {
            "addChart": {
                "chart": {
                    "spec": {
                        "title": "近80日 涨跌家数（上涨家数红线 + MA5 / MA10 / MA20 / MA60）",
                        "basicChart": {
                            "chartType": "LINE",
                            "legendPosition": "TOP_LEGEND",
                            "headerCount": 1,
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "交易日"},
                                {"position": "LEFT_AXIS", "title": "上涨家数"},
                            ],
                            "domains": [
                                {
                                    "domain": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_80, 17, 18)]
                                        }
                                    }
                                }
                            ],
                            "series": [
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_80, 18, 19)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#EF4444"),
                                    "lineStyle": {"width": 2, "type": "SOLID"},
                                    "pointStyle": {"size": 4, "shape": "CIRCLE"},
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_80, 19, 20)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#475569"),
                                    "lineStyle": {"width": 1, "type": "SOLID"},
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_80, 20, 21)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#D97706"),
                                    "lineStyle": {"width": 1, "type": "SOLID"},
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_80, 21, 22)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#D946EF"),
                                    "lineStyle": {"width": 1, "type": "SOLID"},
                                },
                                {
                                    "series": {
                                        "sourceRange": {
                                            "sources": [_grid_range(chart_data_sheet_id, 0, row_end_80, 22, 23)]
                                        }
                                    },
                                    "targetAxis": "LEFT_AXIS",
                                    "color": _rgb("#16A34A"),
                                    "lineStyle": {"width": 1, "type": "SOLID"},
                                },
                            ],
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": dashboard_sheet_id, "rowIndex": 61, "columnIndex": 0},
                            "offsetXPixels": 4,
                            "offsetYPixels": 8,
                            "widthPixels": 1352,
                            "heightPixels": 380,
                        }
                    },
                }
            }
        }
    )

    return reqs


def _get_existing_dashboard_chart_ids(
    spreadsheet_id: str,
    dashboard_sheet_id: int,
    *,
    max_retries: int = 3,
) -> list[int]:
    raw = _run_cli("gsheets", ["readonly", "info", spreadsheet_id, "--json"], max_retries=max_retries)
    info = _parse_json_cli(raw, "gsheets info")
    if not isinstance(info, dict):
        return []
    for sh in info.get("sheets") or []:
        props = sh.get("properties") or {}
        if props.get("sheetId") == dashboard_sheet_id:
            return [int(c["chartId"]) for c in (sh.get("charts") or []) if "chartId" in c]
    return []


def _ensure_chart_data_hidden(
    spreadsheet_id: str,
    chart_data_sheet_id: int,
    *,
    max_retries: int = 3,
) -> None:
    payload = {
        "requests": [
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": chart_data_sheet_id, "hidden": True},
                    "fields": "hidden",
                }
            }
        ]
    }
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as tf:
        json.dump(payload, tf, ensure_ascii=False)
        tmp_path = Path(tf.name)
    try:
        _run_cli("gsheets", ["mutate", "raw-batch", spreadsheet_id, "-f", str(tmp_path)], max_retries=max_retries)
    finally:
        tmp_path.unlink(missing_ok=True)


def _ensure_dashboard_charts(
    spreadsheet_id: str,
    sheet_map: dict[str, int],
    *,
    chart_data_tab: TabPayload | None = None,
    rebuild_charts: bool = False,
    max_retries: int = 3,
) -> int:
    dash_sid = sheet_map.get(TAB_DASHBOARD)
    data_sid = sheet_map.get(TAB_CHART_DATA)
    if dash_sid is None or data_sid is None:
        return 0

    existing_ids = _get_existing_dashboard_chart_ids(spreadsheet_id, dash_sid, max_retries=max_retries)
    need_rebuild = rebuild_charts or len(existing_ids) != DASHBOARD_CHART_COUNT
    if existing_ids and not need_rebuild:
        _ensure_chart_data_hidden(spreadsheet_id, data_sid, max_retries=max_retries)
        return len(existing_ids)

    reqs = build_dashboard_chart_requests(
        dashboard_sheet_id=dash_sid,
        chart_data_sheet_id=data_sid,
        existing_chart_ids=existing_ids,
    )
    payload = {"requests": reqs}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as tf:
        json.dump(payload, tf, ensure_ascii=False)
        tmp_path = Path(tf.name)
    try:
        _run_cli(
            "gsheets",
            ["mutate", "raw-batch", spreadsheet_id, "-f", str(tmp_path)],
            max_retries=max_retries,
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    return DASHBOARD_CHART_COUNT


def _write_tabs_batch(
    spreadsheet_id: str,
    tabs: list[TabPayload],
    *,
    max_retries: int = 3,
) -> None:
    ops: list[dict[str, Any]] = []
    for tab in tabs:
        last_col = _col_letter(max(1, len(tab.headers)))
        if tab.name == TAB_DASHBOARD:
            # 06_可视化总览只清顶部 KPI 摘要区，绝不触碰下方图表区域
            ops.append({"op": "clear", "range": f"'{tab.name}'!A1:{last_col}2"})
        else:
            # 整表清除当前网格（支持自动扩展超过 26 列如 01_大盘情绪日度），再用 RAW 整表覆写
            ops.append({"op": "clear", "range": f"'{tab.name}'"})
        ops.append(
            {
                "op": "write",
                "range": f"'{tab.name}'!A1",
                "data": tab.matrix,
                "value_input": "RAW",
            }
        )

    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as tf:
        json.dump(ops, tf, ensure_ascii=False)
        tmp_path = Path(tf.name)
    try:
        _run_cli(
            "gsheets",
            ["mutate", "batch", spreadsheet_id, "-f", str(tmp_path), "--value-input", "RAW"],
            max_retries=max_retries,
        )
    finally:
        tmp_path.unlink(missing_ok=True)


def sync_to_gsheets(
    *,
    db_path: Path,
    manifest_path: Path,
    spreadsheet_id: str | None,
    title: str,
    create_if_missing: bool,
    market_days: int,
    sector_days: int,
    input_by: str,
    dry_run: bool,
    skip_format: bool,
    dump_csv_dir: Path | None,
    review_root: Path = DEFAULT_REVIEW_ROOT,
    rebuild_charts: bool = False,
    max_retries: int = 3,
) -> dict[str, Any]:
    synced_at = datetime.now(TZ_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S+08:00")
    tabs = build_all_tabs(
        db_path,
        review_root=review_root,
        market_days=market_days,
        sector_days=sector_days,
        input_by=input_by,
        synced_at=synced_at,
    )

    csv_files: list[str] = []
    if dump_csv_dir is not None:
        csv_files = _dump_tabs_csv(tabs, dump_csv_dir)

    manifest = _load_manifest(manifest_path)
    target_id = spreadsheet_id or manifest.get("spreadsheet_id")

    tab_summary = [
        {
            "name": t.name,
            "rows": len(t.rows),
            "cols": len(t.headers),
            "sha256": t.sha256,
            "latest_sample": t.rows[0][:4] if t.rows else [],
        }
        for t in tabs
    ]

    if dry_run:
        return {
            "status": "dry_run_ok",
            "synced_at": synced_at,
            "input_by": input_by,
            "spreadsheet_id": target_id or "",
            "privacy_gate": "passed",
            "tabs": tab_summary,
            "csv_files": csv_files,
        }

    created = False
    if not target_id:
        if not create_if_missing:
            raise RuntimeError(
                "未指定 --spreadsheet-id 且本地 manifest 无记录；首次创建请显式传 --create-if-missing。"
            )
        raw_create = _run_cli("gsheets", ["mutate", "create", "--title", title, "--json"], max_retries=max_retries)
        target_id = _extract_spreadsheet_id(raw_create)
        created = True

    drive_info = verify_private_spreadsheet(target_id, max_retries=max_retries)
    sheet_map = _ensure_sheets_structure(target_id, tabs, max_retries=max_retries)
    _write_tabs_batch(target_id, tabs, max_retries=max_retries)

    if created or not skip_format:
        _format_tabs(target_id, tabs, sheet_map, max_retries=max_retries)
        # 为 06_可视化总览 第 2 行 KPI 数值区加浅灰蓝底色与加粗居中，更像总控条
        dash_sid = sheet_map.get(TAB_DASHBOARD)
        if dash_sid is not None:
            _run_cli(
                "gsheets",
                [
                    "mutate",
                    "format",
                    target_id,
                    "--sheet-id",
                    str(dash_sid),
                    "--start-row",
                    "1",
                    "--end-row",
                    "2",
                    "--start-col",
                    "0",
                    "--end-col",
                    "8",
                    "--bold",
                    "--align",
                    "CENTER",
                    "--bg-color",
                    "#EEF2FF",
                    "--fg-color",
                    "#111827",
                ],
                max_retries=max_retries,
            )

    chart_data_tab = next((t for t in tabs if t.name == TAB_CHART_DATA), None)
    chart_count = _ensure_dashboard_charts(
        target_id,
        sheet_map,
        chart_data_tab=chart_data_tab,
        rebuild_charts=rebuild_charts,
        max_retries=max_retries,
    )

    url = f"https://docs.google.com/spreadsheets/d/{target_id}/edit"
    receipt = {
        "status": "synced",
        "created": created,
        "synced_at": synced_at,
        "input_by": input_by,
        "spreadsheet_id": target_id,
        "title": drive_info.get("name") or title,
        "url": url,
        "shared": bool(drive_info.get("shared", False)),
        "privacy_gate": "passed",
        "dashboard_charts": chart_count,
        "tabs": tab_summary,
        "csv_files": csv_files,
    }
    _save_manifest(manifest_path, receipt)
    return receipt


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="将本地 trade.db 客观市场统计与方法论台账只读同步至私有 Google Sheets（含内置可视化图表，并支持 Looker Studio）。"
    )
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH, help="本地 SQLite 路径（只读打开）")
    parser.add_argument("--manifest-path", type=Path, default=DEFAULT_MANIFEST_PATH, help="同步回执 JSON 路径")
    parser.add_argument("--spreadsheet-id", default=None, help="目标 Google Sheets ID（默认读取 manifest）")
    parser.add_argument("--title", default=DEFAULT_TITLE, help="首次创建时的表格标题")
    parser.add_argument("--create-if-missing", action="store_true", help="无现有表格记录时自动创建私有表格")
    parser.add_argument("--market-days", type=int, default=0, help="大盘情绪日度导出天数（0=全量）")
    parser.add_argument("--sector-days", type=int, default=60, help="行业拥挤度与新高导出天数（默认 60）")
    parser.add_argument("--input-by", required=True, help="触发操作者标识（如 USER / codex_automation）")
    parser.add_argument("--dry-run", action="store_true", help="仅本地提取与脱敏校验，不写入云端")
    parser.add_argument("--skip-format", action="store_true", help="日常增量刷新时跳过表头格式与自动列宽")
    parser.add_argument("--rebuild-charts", action="store_true", help="强制重建 06_可视化总览 上的 4 张内置图表")
    parser.add_argument("--dump-csv-dir", type=Path, default=None, help="可选：同时导出各分页 CSV 到指定目录便于核对")
    parser.add_argument("--max-retries", type=int, default=3, help="遇云端限流最大重试次数")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    receipt = sync_to_gsheets(
        db_path=args.db_path,
        manifest_path=args.manifest_path,
        spreadsheet_id=args.spreadsheet_id,
        title=args.title,
        create_if_missing=args.create_if_missing,
        market_days=args.market_days,
        sector_days=args.sector_days,
        input_by=args.input_by,
        dry_run=args.dry_run,
        skip_format=args.skip_format,
        dump_csv_dir=args.dump_csv_dir,
        rebuild_charts=args.rebuild_charts,
        max_retries=args.max_retries,
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
