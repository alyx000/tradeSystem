"""「中美利率与美元周期」纯计算分析引擎（无网络/文件/数据库 IO）。

职责：
- 计算 DXY 多窗口涨跌、3Y/5Y/10Y 分位、均线结构与 106/108/110 参照距离；
- 计算中美国债收益率曲线与严格同日交集的中美 10Y/2Y 利差；
- 计算中国 M1-M2 剪刀差（严格按日历月对齐，断月不跨缺口计算）、CPI/PPI 与 3Y/5Y 分位；
- 计算黄金/铜/原油与本地 A 股申万 L1 五大传导分组（商品资源/内需消费/顺周期/红利防御/利率敏感科技）区间表现；
- 严格区分 `[事实]` 指标与 `[判断·规则派生]` 宏观状态观察标签，不输出买卖建议或目标价。
"""
from __future__ import annotations

from datetime import date as dt_date, timedelta
import math
from typing import Any

from .sources import MACRO_RELEASE_DAY_GUARD, shift_year_month

DXY_REFERENCE_LEVELS: tuple[float, ...] = (106.0, 108.0, 110.0)
RETURN_WINDOWS: tuple[int, ...] = (20, 60, 120, 250)
MIN_DAILY_SAMPLES_3Y = 500
MIN_DAILY_SAMPLES_5Y = 900
MIN_DAILY_SAMPLES_10Y = 1800
MIN_MONTHLY_SAMPLES_3Y = 24
MIN_MONTHLY_SAMPLES_5Y = 48

COMMODITY_LABELS: dict[str, str] = {
    "gold": "COMEX 黄金",
    "copper": "COMEX 铜",
    "brent": "布伦特原油",
}

ASHARE_TRANSMISSION_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "key": "resources",
        "name": "商品资源（美元回落首波映射）",
        "codes": (
            ("801050.SI", "有色金属"),
            ("801950.SI", "煤炭"),
            ("801960.SI", "石油石化"),
        ),
    },
    {
        "key": "consumption",
        "name": "内需消费（验证内需传导）",
        "codes": (
            ("801120.SI", "食品饮料"),
            ("801110.SI", "家用电器"),
            ("801200.SI", "商贸零售"),
            ("801210.SI", "社会服务"),
        ),
    },
    {
        "key": "pro_cyclical",
        "name": "顺周期/地产链（验证周期债务修复）",
        "codes": (
            ("801030.SI", "基础化工"),
            ("801040.SI", "钢铁"),
            ("801710.SI", "建筑材料"),
            ("801180.SI", "房地产"),
        ),
    },
    {
        "key": "dividend_defense",
        "name": "红利防御",
        "codes": (
            ("801780.SI", "银行"),
            ("801160.SI", "公用事业"),
        ),
    },
    {
        "key": "rate_sensitive_tech",
        "name": "利率敏感科技（美债与拥挤度锚）",
        "codes": (
            ("801080.SI", "电子"),
            ("801770.SI", "通信"),
            ("801750.SI", "计算机"),
        ),
    },
)


def all_ashare_sector_codes() -> set[str]:
    return {
        code
        for grp in ASHARE_TRANSMISSION_GROUPS
        for code, _name in grp["codes"]
    }


def _round(v: float | None, digits: int = 2) -> float | None:
    if v is None or not math.isfinite(v):
        return None
    return round(float(v), digits)


def _mean(values: list[float]) -> float | None:
    valid = [float(v) for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    if not valid:
        return None
    return sum(valid) / len(valid)


def _window_slice_by_years(
    points: list[tuple[str, float]],
    years: int,
) -> list[tuple[str, float]]:
    if not points:
        return []
    last_day = dt_date.fromisoformat(points[-1][0])
    cutoff = (last_day - timedelta(days=int(round(years * 365.25)))).isoformat()
    return [pt for pt in points if pt[0] >= cutoff]


def _percentile_stats(
    points: list[tuple[str, float]],
    *,
    min_samples: int,
    digits: int = 2,
) -> dict[str, Any]:
    if len(points) < min_samples:
        return {
            "available": False,
            "reason": "insufficient_samples",
            "sample_count": len(points),
            "min_required": min_samples,
            "percentile": None,
            "min": None,
            "min_date": None,
            "max": None,
            "max_date": None,
        }
    current = points[-1][1]
    below_or_eq = sum(1 for _d, v in points if v <= current)
    min_pt = min(points, key=lambda x: x[1])
    max_pt = max(points, key=lambda x: x[1])
    if min_pt[1] == max_pt[1]:
        return {
            "available": False,
            "reason": "zero_variance",
            "sample_count": len(points),
            "start_date": points[0][0],
            "end_date": points[-1][0],
            "percentile": None,
            "min": _round(min_pt[1], digits),
            "min_date": min_pt[0],
            "max": _round(max_pt[1], digits),
            "max_date": max_pt[0],
        }
    pct = round(below_or_eq / len(points) * 100.0, 1)
    return {
        "available": True,
        "reason": None,
        "sample_count": len(points),
        "start_date": points[0][0],
        "end_date": points[-1][0],
        "percentile": pct,
        "min": _round(min_pt[1], digits),
        "min_date": min_pt[0],
        "max": _round(max_pt[1], digits),
        "max_date": max_pt[0],
    }


def _pct_change_over_bars(closes: list[float], bars: int) -> float | None:
    if len(closes) <= bars:
        return None
    base = closes[-1 - bars]
    last = closes[-1]
    if base <= 0:
        return None
    return _round((last / base - 1.0) * 100.0, 2)


def _diff_over_bars(values: list[float], bars: int, *, multiplier: float = 1.0, digits: int = 1) -> float | None:
    if len(values) <= bars:
        return None
    return _round((values[-1] - values[-1 - bars]) * multiplier, digits)


def _downsample_sparkline(points: list[tuple[str, float]], max_points: int = 90) -> list[dict[str, Any]]:
    if not points:
        return []
    if len(points) <= max_points:
        chosen = points
    else:
        step = (len(points) - 1) / (max_points - 1)
        idxs = sorted({round(i * step) for i in range(max_points)})
        chosen = [points[i] for i in idxs]
    return [{"date": d, "value": _round(v, 4)} for d, v in chosen]


def _analyze_dxy(bars: list[dict[str, Any]], source: str | None) -> dict[str, Any]:
    if not bars:
        return {"status": "missing", "source": source}
    points = [(b["date"], float(b["close"])) for b in bars]
    closes = [p[1] for p in points]
    latest_date, latest_close = points[-1]
    prev_close = closes[-2] if len(closes) >= 2 else None
    daily_pct = _round((latest_close / prev_close - 1.0) * 100.0, 2) if prev_close and prev_close > 0 else None

    returns = {f"{w}d": _pct_change_over_bars(closes, w) for w in RETURN_WINDOWS}
    ma_vals = {
        f"ma{w}": _round(_mean(closes[-w:]), 3) if len(closes) >= w else None
        for w in (20, 60, 250)
    }
    percentiles = {
        "3y": _percentile_stats(
            _window_slice_by_years(points, 3), min_samples=MIN_DAILY_SAMPLES_3Y, digits=3
        ),
        "5y": _percentile_stats(
            _window_slice_by_years(points, 5), min_samples=MIN_DAILY_SAMPLES_5Y, digits=3
        ),
        "10y": _percentile_stats(
            _window_slice_by_years(points, 10), min_samples=MIN_DAILY_SAMPLES_10Y, digits=3
        ),
    }

    last_1y = _window_slice_by_years(points, 1)
    high_1y = max(last_1y, key=lambda x: x[1]) if last_1y else None
    low_1y = min(last_1y, key=lambda x: x[1]) if last_1y else None

    refs = []
    for lv in DXY_REFERENCE_LEVELS:
        diff_pt = round(latest_close - lv, 3)
        diff_pct = round((latest_close / lv - 1.0) * 100.0, 2)
        refs.append({
            "level": lv,
            "diff_points": diff_pt,
            "diff_pct": diff_pct,
            "relation": "高于" if diff_pt > 0 else ("低于" if diff_pt < 0 else "持平"),
        })

    return {
        "status": "ok",
        "source": source,
        "latest_date": latest_date,
        "latest_close": _round(latest_close, 4),
        "daily_change_pct": daily_pct,
        "sample_count": len(points),
        "history_start": points[0][0],
        "returns_pct": returns,
        "ma": ma_vals,
        "above_ma20": None if ma_vals["ma20"] is None else latest_close >= ma_vals["ma20"],
        "above_ma60": None if ma_vals["ma60"] is None else latest_close >= ma_vals["ma60"],
        "above_ma250": None if ma_vals["ma250"] is None else latest_close >= ma_vals["ma250"],
        "range_1y": {
            "high": _round(high_1y[1], 4) if high_1y else None,
            "high_date": high_1y[0] if high_1y else None,
            "drawdown_from_1y_high_pct": (
                _round((latest_close / high_1y[1] - 1.0) * 100.0, 2) if high_1y and high_1y[1] > 0 else None
            ),
            "low": _round(low_1y[1], 4) if low_1y else None,
            "low_date": low_1y[0] if low_1y else None,
            "rebound_from_1y_low_pct": (
                _round((latest_close / low_1y[1] - 1.0) * 100.0, 2) if low_1y and low_1y[1] > 0 else None
            ),
        },
        "percentiles": percentiles,
        "reference_levels": refs,
        "sparkline_3y": _downsample_sparkline(_window_slice_by_years(points, 3), max_points=96),
    }


def _analyze_single_bond_curve(
    rows: list[dict[str, Any]],
    *,
    source: str | None,
    label: str,
) -> dict[str, Any]:
    if not rows:
        return {"status": "missing", "label": label, "source": source}
    pts_10y = [(r["date"], float(r["y10"])) for r in rows if r.get("y10") is not None]
    if not pts_10y:
        return {"status": "missing", "label": label, "source": source}

    latest_row = next((r for r in reversed(rows) if r.get("y10") is not None), rows[-1])
    latest_date = latest_row["date"]
    # 2Y 变动严格对齐 <= latest_date，避免末日仅含 y2 无 y10 时口径错位
    pts_2y = [
        (r["date"], float(r["y2"]))
        for r in rows
        if r.get("y2") is not None and r["date"] <= latest_date
    ]
    y10_vals = [v for _d, v in pts_10y]
    y2_vals = [v for _d, v in pts_2y]

    term_spread_bp = None
    if latest_row.get("y10") is not None and latest_row.get("y2") is not None:
        term_spread_bp = _round((latest_row["y10"] - latest_row["y2"]) * 100.0, 1)

    return {
        "status": "ok",
        "label": label,
        "source": source,
        "latest_date": latest_date,
        "y2_pct": _round(latest_row.get("y2"), 4),
        "y5_pct": _round(latest_row.get("y5"), 4),
        "y10_pct": _round(latest_row.get("y10"), 4),
        "y30_pct": _round(latest_row.get("y30"), 4),
        "term_spread_10y_2y_bp": term_spread_bp,
        "y10_changes_bp": {
            f"{w}d": _diff_over_bars(y10_vals, w, multiplier=100.0, digits=1)
            for w in RETURN_WINDOWS
        },
        "y2_changes_bp": {
            f"{w}d": _diff_over_bars(y2_vals, w, multiplier=100.0, digits=1)
            for w in (20, 60, 120)
        },
        "y10_percentiles": {
            "3y": _percentile_stats(
                _window_slice_by_years(pts_10y, 3), min_samples=MIN_DAILY_SAMPLES_3Y, digits=4
            ),
            "5y": _percentile_stats(
                _window_slice_by_years(pts_10y, 5), min_samples=MIN_DAILY_SAMPLES_5Y, digits=4
            ),
        },
        "sparkline_3y": _downsample_sparkline(_window_slice_by_years(pts_10y, 3), max_points=96),
    }


def _analyze_rates(
    cn_rows: list[dict[str, Any]],
    us_rows: list[dict[str, Any]],
    *,
    cn_source: str | None,
    us_source: str | None,
) -> dict[str, Any]:
    cn_panel = _analyze_single_bond_curve(cn_rows, source=cn_source, label="中国国债")
    us_panel = _analyze_single_bond_curve(us_rows, source=us_source, label="美国国债")

    cn_map_10y = {r["date"]: float(r["y10"]) for r in cn_rows if r.get("y10") is not None}
    us_map_10y = {r["date"]: float(r["y10"]) for r in us_rows if r.get("y10") is not None}
    common_10y_dates = sorted(set(cn_map_10y) & set(us_map_10y))

    cn_map_2y = {r["date"]: float(r["y2"]) for r in cn_rows if r.get("y2") is not None}
    us_map_2y = {r["date"]: float(r["y2"]) for r in us_rows if r.get("y2") is not None}
    common_2y_dates = sorted(set(cn_map_2y) & set(us_map_2y))

    spread_10y: dict[str, Any] = {"status": "missing"}
    if common_10y_dates:
        spread_pts = [
            (d, round((cn_map_10y[d] - us_map_10y[d]) * 100.0, 2))
            for d in common_10y_dates
        ]
        spread_vals = [v for _d, v in spread_pts]
        latest_common_date, latest_spread_bp = spread_pts[-1]
        date_mismatch_note = None
        if (
            cn_panel.get("latest_date")
            and us_panel.get("latest_date")
            and cn_panel["latest_date"] != us_panel["latest_date"]
        ):
            date_mismatch_note = (
                f"中美休市错位：中国最新 {cn_panel['latest_date']}、美国最新 {us_panel['latest_date']}，"
                f"利差按最近共同有效日 {latest_common_date} 严格对齐"
            )
        spread_10y = {
            "status": "ok",
            "latest_common_date": latest_common_date,
            "cn_10y_on_common_date": _round(cn_map_10y[latest_common_date], 4),
            "us_10y_on_common_date": _round(us_map_10y[latest_common_date], 4),
            "spread_bp": _round(latest_spread_bp, 1),
            "spread_pp": _round(latest_spread_bp / 100.0, 3),
            "changes_bp": {
                f"{w}d": _diff_over_bars(spread_vals, w, multiplier=1.0, digits=1)
                for w in RETURN_WINDOWS
            },
            "percentiles": {
                "3y": _percentile_stats(
                    _window_slice_by_years(spread_pts, 3),
                    min_samples=MIN_DAILY_SAMPLES_3Y,
                    digits=1,
                ),
                "5y": _percentile_stats(
                    _window_slice_by_years(spread_pts, 5),
                    min_samples=MIN_DAILY_SAMPLES_5Y,
                    digits=1,
                ),
            },
            "date_mismatch_note": date_mismatch_note,
            "sparkline_3y": _downsample_sparkline(_window_slice_by_years(spread_pts, 3), max_points=96),
        }

    spread_2y_latest_bp = None
    spread_2y_date = None
    if common_2y_dates:
        spread_2y_date = common_2y_dates[-1]
        spread_2y_latest_bp = _round((cn_map_2y[spread_2y_date] - us_map_2y[spread_2y_date]) * 100.0, 1)

    if cn_panel["status"] == "ok" and us_panel["status"] == "ok" and spread_10y["status"] == "ok":
        status = "ok"
    elif cn_panel["status"] == "ok" or us_panel["status"] == "ok":
        status = "partial"
    else:
        status = "missing"
    return {
        "status": status,
        "cn": cn_panel,
        "us": us_panel,
        "spread_10y_cn_minus_us": spread_10y,
        "spread_2y_cn_minus_us": {
            "latest_common_date": spread_2y_date,
            "spread_bp": spread_2y_latest_bp,
        },
    }


def _parse_ym(ym: str) -> tuple[int, int]:
    y_s, m_s = ym.split("-")
    return int(y_s), int(m_s)


def _calendar_month_diff(val_by_month: dict[str, float], latest_month: str, months_back: int) -> float | None:
    y, m = _parse_ym(latest_month)
    target = shift_year_month(y, m, -months_back)
    if target not in val_by_month or latest_month not in val_by_month:
        return None
    return _round(val_by_month[latest_month] - val_by_month[target], 2)


def _consecutive_calendar_month_direction(
    val_by_month: dict[str, float],
    latest_month: str,
) -> dict[str, Any]:
    """严格按连续相邻日历月统计代数值末端方向（rising/falling/flat），遇断月立刻截断。"""
    y, m = _parse_ym(latest_month)
    prev_m = shift_year_month(y, m, -1)
    if latest_month not in val_by_month or prev_m not in val_by_month:
        return {"direction": "insufficient", "streak": 0}

    last_delta = val_by_month[latest_month] - val_by_month[prev_m]
    if abs(last_delta) < 1e-9:
        direction = "flat"
    elif last_delta > 0:
        direction = "rising"
    else:
        direction = "falling"

    streak = 1
    step = 1
    while True:
        cur_k = shift_year_month(y, m, -step)
        pre_k = shift_year_month(y, m, -(step + 1))
        if cur_k not in val_by_month or pre_k not in val_by_month:
            break
        delta = val_by_month[cur_k] - val_by_month[pre_k]
        if direction == "rising" and delta > 1e-9:
            streak += 1
        elif direction == "falling" and delta < -1e-9:
            streak += 1
        elif direction == "flat" and abs(delta) < 1e-9:
            streak += 1
        else:
            break
        step += 1
    return {"direction": direction, "streak": streak}


def _calendar_month_window_slice(
    points: list[tuple[str, float]],
    years: int,
) -> list[tuple[str, float]]:
    if not points:
        return []
    y, m = _parse_ym(points[-1][0])
    cutoff = shift_year_month(y, m, -(years * 12 - 1))
    return [pt for pt in points if pt[0] >= cutoff]


def _analyze_china_macro(
    money_rows: list[dict[str, Any]],
    cpi_rows: list[dict[str, Any]],
    ppi_rows: list[dict[str, Any]],
    *,
    sources: dict[str, str],
    as_of_date: str,
    today_date: str,
    macro_cutoff_month: str | None = None,
) -> dict[str, Any]:
    money_block: dict[str, Any] = {"status": "missing", "source": sources.get("money_supply")}
    valid_scissors = [
        (r["month"], round(float(r["m1_yoy"]) - float(r["m2_yoy"]), 4), r)
        for r in money_rows
        if r.get("m1_yoy") is not None and r.get("m2_yoy") is not None
    ]
    if valid_scissors:
        latest_m, latest_sc, latest_row = valid_scissors[-1]
        sc_points = [(m, sc) for m, sc, _r in valid_scissors]
        sc_by_month = {m: sc for m, sc in sc_points}
        m2_yi = latest_row.get("m2_yi_cny")
        if m2_yi is None:
            m2_yi = latest_row.get("m2_billion_cny")
        m1_yi = latest_row.get("m1_yi_cny")
        if m1_yi is None:
            m1_yi = latest_row.get("m1_billion_cny")
        m2_trillion = _round(m2_yi / 10000.0, 2) if m2_yi is not None else None
        m1_trillion = _round(m1_yi / 10000.0, 2) if m1_yi is not None else None
        money_block = {
            "status": "ok",
            "source": sources.get("money_supply"),
            "latest_month": latest_m,
            "m2_trillion_cny": m2_trillion,
            "m1_trillion_cny": m1_trillion,
            "m2_yoy_pct": _round(latest_row["m2_yoy"], 2),
            "m1_yoy_pct": _round(latest_row["m1_yoy"], 2),
            "m1_minus_m2_pp": _round(latest_sc, 2),
            "scissors_change_1m_pp": _calendar_month_diff(sc_by_month, latest_m, 1),
            "scissors_change_3m_pp": _calendar_month_diff(sc_by_month, latest_m, 3),
            "scissors_change_12m_pp": _calendar_month_diff(sc_by_month, latest_m, 12),
            "scissors_trend": _consecutive_calendar_month_direction(sc_by_month, latest_m),
            "percentiles": {
                "3y": _percentile_stats(
                    _calendar_month_window_slice(sc_points, 3),
                    min_samples=MIN_MONTHLY_SAMPLES_3Y,
                    digits=2,
                ),
                "5y": _percentile_stats(
                    _calendar_month_window_slice(sc_points, 5),
                    min_samples=MIN_MONTHLY_SAMPLES_5Y,
                    digits=2,
                ),
            },
            "recent_6m": [
                {
                    "month": m,
                    "m1_yoy": _round(r["m1_yoy"], 2),
                    "m2_yoy": _round(r["m2_yoy"], 2),
                    "m1_minus_m2_pp": _round(sc, 2),
                }
                for m, sc, r in valid_scissors[-6:]
            ],
        }

    cpi_block: dict[str, Any] = {"status": "missing", "source": sources.get("cpi")}
    if cpi_rows:
        last_cpi = cpi_rows[-1]
        cpi_by_month = {r["month"]: float(r["cpi_yoy"]) for r in cpi_rows}
        cpi_block = {
            "status": "ok",
            "source": sources.get("cpi"),
            "latest_month": last_cpi["month"],
            "cpi_yoy_pct": _round(last_cpi["cpi_yoy"], 2),
            "cpi_mom_pct": _round(last_cpi.get("cpi_mom"), 2),
            "change_3m_pp": _calendar_month_diff(cpi_by_month, last_cpi["month"], 3),
        }

    ppi_block: dict[str, Any] = {"status": "missing", "source": sources.get("ppi")}
    if ppi_rows:
        last_ppi = ppi_rows[-1]
        ppi_by_month = {r["month"]: float(r["ppi_yoy"]) for r in ppi_rows}
        ppi_block = {
            "status": "ok",
            "source": sources.get("ppi"),
            "latest_month": last_ppi["month"],
            "ppi_yoy_pct": _round(last_ppi["ppi_yoy"], 2),
            "ppi_mom_pct": _round(last_ppi.get("ppi_mom"), 2),
            "ppi_mp_yoy_pct": _round(last_ppi.get("ppi_mp_yoy"), 2),
            "ppi_cg_yoy_pct": _round(last_ppi.get("ppi_cg_yoy"), 2),
            "change_3m_pp": _calendar_month_diff(ppi_by_month, last_ppi["month"], 3),
        }

    cpi_minus_ppi = None
    cpi_ppi_month = None
    if cpi_rows and ppi_rows:
        cpi_map = {r["month"]: float(r["cpi_yoy"]) for r in cpi_rows}
        ppi_map = {r["month"]: float(r["ppi_yoy"]) for r in ppi_rows}
        common_months = sorted(set(cpi_map) & set(ppi_map))
        if common_months:
            cpi_ppi_month = common_months[-1]
            cpi_minus_ppi = _round(cpi_map[cpi_ppi_month] - ppi_map[cpi_ppi_month], 2)

    historical_note = None
    if as_of_date < today_date:
        as_of_dt = dt_date.fromisoformat(as_of_date)
        rule_txt = (
            f"因观察日位于当月 {MACRO_RELEASE_DAY_GUARD} 日及以前，保守截断至 M-2（≤{macro_cutoff_month or '—'}）防未公告泄露"
            if as_of_dt.day <= MACRO_RELEASE_DAY_GUARD
            else f"按自然月保守截断至 M-1（≤{macro_cutoff_month or '—'}），未逐月按真实公告日精确回溯"
        )
        historical_note = f"历史回看模式：{rule_txt}。"

    statuses = [money_block["status"], cpi_block["status"], ppi_block["status"]]
    overall = "ok" if all(s == "ok" for s in statuses) else (
        "partial" if any(s == "ok" for s in statuses) else "missing"
    )
    return {
        "status": overall,
        "macro_cutoff_month": macro_cutoff_month,
        "money_supply": money_block,
        "cpi": cpi_block,
        "ppi": ppi_block,
        "cpi_minus_ppi": {
            "month": cpi_ppi_month,
            "spread_pp": cpi_minus_ppi,
        },
        "historical_truncation_note": historical_note,
    }


def _analyze_commodities(commodities_raw: dict[str, dict[str, Any]]) -> dict[str, Any]:
    items = []
    for key in ("gold", "copper", "brent"):
        entry = commodities_raw.get(key)
        default_name = COMMODITY_LABELS[key]
        if not entry or not entry.get("bars"):
            items.append({
                "key": key,
                "status": "missing",
                "name": (entry or {}).get("name") or default_name,
            })
            continue
        bars = entry["bars"]
        points = [(b["date"], float(b["close"])) for b in bars]
        closes = [p[1] for p in points]
        latest_date, latest_close = points[-1]
        prev_close = closes[-2] if len(closes) >= 2 else None
        items.append({
            "key": key,
            "status": "ok",
            "name": entry.get("name") or default_name,
            "symbol": entry["symbol"],
            "unit": entry["unit"],
            "source": entry["source"],
            "latest_date": latest_date,
            "latest_close": _round(latest_close, 4),
            "daily_change_pct": (
                _round((latest_close / prev_close - 1.0) * 100.0, 2)
                if prev_close and prev_close > 0
                else None
            ),
            "returns_pct": {f"{w}d": _pct_change_over_bars(closes, w) for w in RETURN_WINDOWS},
            "percentiles": {
                "3y": _percentile_stats(
                    _window_slice_by_years(points, 3), min_samples=MIN_DAILY_SAMPLES_3Y, digits=3
                ),
                "5y": _percentile_stats(
                    _window_slice_by_years(points, 5), min_samples=MIN_DAILY_SAMPLES_5Y, digits=3
                ),
            },
        })
    ok_cnt = sum(1 for it in items if it["status"] == "ok")
    status = "ok" if ok_cnt == len(items) else ("partial" if ok_cnt > 0 else "missing")
    return {"status": status, "items": items}


def _analyze_ashare_transmission(
    history: dict[str, Any] | None,
    *,
    skipped: bool = False,
) -> dict[str, Any]:
    if skipped:
        return {
            "status": "skipped",
            "reason": "已通过 --no-local-db 跳过本地 A 股传导对照",
        }
    if not history:
        return {"status": "missing"}
    series_map = history.get("series") or {}
    names_map = history.get("names") or {}
    anchor_latest_date = history.get("latest_date")
    groups_out = []
    missing_sectors: list[str] = []
    stale_sectors: list[str] = []

    for grp in ASHARE_TRANSMISSION_GROUPS:
        members = []
        for code, default_name in grp["codes"]:
            rows = series_map.get(code) or []
            if not rows:
                missing_sectors.append(f"{default_name}({code})")
                members.append({
                    "code": code,
                    "name": default_name,
                    "status": "missing",
                })
                continue
            latest_row = rows[-1]
            # 严禁将滞后/停更板块与最新交易日板块跨日混算进同组均值或成交占比合计
            if anchor_latest_date and latest_row["date"] != anchor_latest_date:
                stale_sectors.append(f"{default_name}({code}: 截至 {latest_row['date']})")
                members.append({
                    "code": code,
                    "name": names_map.get(code) or default_name,
                    "status": "stale",
                    "latest_date": latest_row["date"],
                })
                continue
            closes = [float(r["close"]) for r in rows]
            shares = [float(r["share_pct"]) for r in rows if r.get("share_pct") is not None]
            share_latest = _round(latest_row.get("share_pct"), 2)
            # 严格要求满 60 个有效样本才计算 share_ma60_pct
            share_ma60 = _round(_mean(shares[-60:]), 2) if len(shares) >= 60 else None
            share_diff_ma60 = (
                _round(share_latest - share_ma60, 2)
                if share_latest is not None and share_ma60 is not None
                else None
            )
            members.append({
                "code": code,
                "name": names_map.get(code) or default_name,
                "status": "ok",
                "latest_date": latest_row["date"],
                "latest_close": _round(latest_row["close"], 2),
                "returns_pct": {f"{w}d": _pct_change_over_bars(closes, w) for w in RETURN_WINDOWS},
                "share_pct": share_latest,
                "share_ma60_pct": share_ma60,
                "share_vs_ma60_pp": share_diff_ma60,
            })

        ok_members = [m for m in members if m["status"] == "ok"]
        avg_returns = {}
        for w in RETURN_WINDOWS:
            key = f"{w}d"
            vals = [m["returns_pct"][key] for m in ok_members if m["returns_pct"].get(key) is not None]
            avg_returns[key] = _round(_mean(vals), 2)
        total_share = _round(
            sum(m["share_pct"] for m in ok_members if m.get("share_pct") is not None), 2
        ) if any(m.get("share_pct") is not None for m in ok_members) else None

        groups_out.append({
            "key": grp["key"],
            "name": grp["name"],
            "valid_count": len(ok_members),
            "total_count": len(members),
            "avg_returns_pct": avg_returns,
            "total_share_pct": total_share,
            "members": members,
        })

    grp_by_key = {g["key"]: g for g in groups_out}

    def _pair_spread(lhs_key: str, rhs_key: str) -> dict[str, float | None]:
        lhs = (grp_by_key.get(lhs_key) or {}).get("avg_returns_pct") or {}
        rhs = (grp_by_key.get(rhs_key) or {}).get("avg_returns_pct") or {}
        out: dict[str, float | None] = {}
        for w in RETURN_WINDOWS:
            k = f"{w}d"
            a, b = lhs.get(k), rhs.get(k)
            out[k] = _round(a - b, 2) if (a is not None and b is not None) else None
        return out

    has_gaps = bool(missing_sectors or stale_sectors)
    status = "ok" if not has_gaps else (
        "partial" if any(g["valid_count"] > 0 for g in groups_out) else "missing"
    )
    return {
        "status": status,
        "source": history.get("source"),
        "latest_date": anchor_latest_date,
        "first_date": history.get("first_date"),
        "snapshot_count": history.get("snapshot_count"),
        "missing_sectors": missing_sectors,
        "stale_sectors": stale_sectors,
        "groups": groups_out,
        "relative_spreads_pp": {
            "resources_minus_consumption": _pair_spread("resources", "consumption"),
            "resources_minus_pro_cyclical": _pair_spread("resources", "pro_cyclical"),
            "dividend_minus_tech": _pair_spread("dividend_defense", "rate_sensitive_tech"),
        },
    }


def _derive_observations(
    dxy: dict[str, Any],
    rates: dict[str, Any],
    china_macro: dict[str, Any],
    commodities: dict[str, Any],
    ashare: dict[str, Any],
) -> list[dict[str, str]]:
    """根据客观事实派生结构化 `[判断]` 观察要点；严禁输出买卖建议、目标价或仓位指令。"""
    notes: list[dict[str, str]] = []

    if dxy.get("status") == "ok":
        pct_5y = (dxy.get("percentiles") or {}).get("5y", {}).get("percentile")
        close = dxy.get("latest_close")
        ret_60 = (dxy.get("returns_pct") or {}).get("60d")
        if pct_5y is not None and close is not None:
            zone = (
                "5年高位区（≥80%分位）"
                if pct_5y >= 80.0
                else ("5年中高位区（60%–80%分位）" if pct_5y >= 60.0 else (
                    "5年低位区（≤20%分位）" if pct_5y <= 20.0 else "5年中位震荡区"
                ))
            )
            trend_txt = (
                "近60日仍偏强" if (ret_60 is not None and ret_60 >= 1.5) else (
                    "近60日出现回落" if (ret_60 is not None and ret_60 <= -1.5) else "近60日横盘拉锯"
                )
            )
            notes.append({
                "tag": "美元周期位置",
                "label": "[判断]",
                "text": f"DXY 报 {close:.2f}（5年分位 {pct_5y:.1f}%，处于{zone}），{trend_txt}；"
                        f"距 106/108/110 参照带分别为 "
                        + " / ".join(f"{r['diff_points']:+.2f}" for r in dxy.get("reference_levels") or [])
                        + " 点。",
            })

    sp10 = (rates.get("spread_10y_cn_minus_us") or {})
    if sp10.get("status") == "ok":
        sp_bp = sp10.get("spread_bp")
        sp_pct_5y = (sp10.get("percentiles") or {}).get("5y", {}).get("percentile")
        common_day = sp10.get("latest_common_date")
        # 严格使用共同有效日的双边收益率，保证与同日利差算术一致
        cn_common = sp10.get("cn_10y_on_common_date")
        us_common = sp10.get("us_10y_on_common_date")
        us_pct_5y = ((rates.get("us") or {}).get("y10_percentiles") or {}).get("5y", {}).get("percentile")
        if sp_bp is not None and us_common is not None and cn_common is not None:
            pct_str = f"，5年分位 {sp_pct_5y:.1f}%" if sp_pct_5y is not None else ""
            state = "深度倒挂" if sp_bp <= -250 else ("倒挂" if sp_bp < 0 else "正利差")
            high_us_rate = (us_common >= 4.0) or (us_pct_5y is not None and us_pct_5y >= 75.0)
            if sp_bp >= 0 and not high_us_rate:
                anchor_txt = "中美维持正利差且美债利率未处高位，外部无风险利率压制相对缓和"
            elif high_us_rate:
                anchor_txt = "高位美债利率仍构成外部无风险利率锚与成长估值折现约束"
            else:
                anchor_txt = "美债利率处于中低水位，但中美利差结构仍需结合汇率与资本流动观察"
            notes.append({
                "tag": "中美利率剪刀差",
                "label": "[判断]",
                "text": f"共同有效日 {common_day}：中债10Y {cn_common:.2f}% vs 美债10Y {us_common:.2f}%，"
                        f"同日利差 {sp_bp:+.1f}bp（{state}{pct_str}），{anchor_txt}。",
            })

    ms = (china_macro.get("money_supply") or {})
    if ms.get("status") == "ok":
        sc = ms.get("m1_minus_m2_pp")
        chg3 = ms.get("scissors_change_3m_pp")
        cpi_yoy = (china_macro.get("cpi") or {}).get("cpi_yoy_pct")
        ppi_yoy = (china_macro.get("ppi") or {}).get("ppi_yoy_pct")
        if sc is not None:
            sc_state = "仍处负剪刀差（资金活化偏弱）" if sc < 0 else "处于正剪刀差（资金活化偏强）"
            chg_txt = (
                f"近3个月变动 {chg3:+.2f}pp" if chg3 is not None else "近3个月变动样本不足"
            )
            infl_parts = []
            if cpi_yoy is not None:
                infl_parts.append(f"CPI同比 {cpi_yoy:+.1f}%")
            if ppi_yoy is not None:
                infl_parts.append(f"PPI同比 {ppi_yoy:+.1f}%")
            infl_txt = ("；" + "、".join(infl_parts)) if infl_parts else ""
            notes.append({
                "tag": "国内货币与通胀温度",
                "label": "[判断]",
                "text": f"截至 {ms.get('latest_month')}，M1-M2 剪刀差 {sc:+.2f}pp（{sc_state}，{chg_txt}）{infl_txt}。",
            })

    if ashare.get("status") in ("ok", "partial"):
        rel = ashare.get("relative_spreads_pp") or {}
        r_vs_c_60 = (rel.get("resources_minus_consumption") or {}).get("60d")
        r_vs_c_250 = (rel.get("resources_minus_consumption") or {}).get("250d")
        d_vs_t_60 = (rel.get("dividend_minus_tech") or {}).get("60d")
        parts = []
        if r_vs_c_60 is not None:
            lead = "商品资源显著跑赢内需消费" if r_vs_c_60 >= 5.0 else (
                "内需消费相对跑赢商品资源" if r_vs_c_60 <= -5.0 else "商品资源与内需消费分化有限"
            )
            parts.append(f"近60日商品资源-内需消费相对差 {r_vs_c_60:+.2f}pp（{lead}）")
        if r_vs_c_250 is not None:
            parts.append(f"近250日相对差 {r_vs_c_250:+.2f}pp")
        if d_vs_t_60 is not None:
            style = "红利防御相对抗跌/占优" if d_vs_t_60 >= 3.0 else (
                "利率敏感科技相对占优" if d_vs_t_60 <= -3.0 else "红利与科技风格接近平衡"
            )
            parts.append(f"近60日红利防御-利率敏感科技 {d_vs_t_60:+.2f}pp（{style}）")
        if parts:
            notes.append({
                "tag": "A股传导验证（商品 vs 消费 / 红利 vs 科技）",
                "label": "[判断]",
                "text": "；".join(parts) + "。",
            })

    if commodities.get("status") in ("ok", "partial") and dxy.get("status") == "ok":
        gold = next((x for x in commodities.get("items") or [] if x["key"] == "gold" and x["status"] == "ok"), None)
        copper = next((x for x in commodities.get("items") or [] if x["key"] == "copper" and x["status"] == "ok"), None)
        if gold and copper:
            g60 = (gold.get("returns_pct") or {}).get("60d")
            c60 = (copper.get("returns_pct") or {}).get("60d")
            if g60 is not None and c60 is not None:
                notes.append({
                    "tag": "非美商品对照",
                    "label": "[判断]",
                    "text": f"近60日 COMEX 黄金 {g60:+.2f}%、COMEX 铜 {c60:+.2f}%；"
                            f"可用于对照美元波动是否同步伴随全球商品定价重估。",
                })

    return notes


def analyze_macro_cycle_card(
    inputs: dict[str, Any],
    *,
    today_date: str | None = None,
) -> dict[str, Any]:
    """聚合全部面板并输出带明确状态与缺口审计的结构化宏观参照卡报告。"""
    as_of_date = str(inputs["as_of_date"])
    ref_today = today_date or as_of_date
    sources = dict(inputs.get("sources") or {})
    errors = list(inputs.get("errors") or [])

    dxy = _analyze_dxy(inputs.get("dxy_bars") or [], sources.get("dxy"))
    rates = _analyze_rates(
        inputs.get("cn_yields") or [],
        inputs.get("us_yields") or [],
        cn_source=sources.get("cn_yield"),
        us_source=sources.get("us_yield"),
    )
    china_macro = _analyze_china_macro(
        inputs.get("money_supply") or [],
        inputs.get("cpi_series") or [],
        inputs.get("ppi_series") or [],
        sources=sources,
        as_of_date=as_of_date,
        today_date=ref_today,
        macro_cutoff_month=inputs.get("macro_cutoff_month"),
    )
    commodities = _analyze_commodities(inputs.get("commodities") or {})
    ashare = _analyze_ashare_transmission(
        inputs.get("ashare_history"),
        skipped=bool(inputs.get("ashare_skipped")),
    )

    core_statuses = [dxy["status"], rates["status"], china_macro["status"]]
    active_statuses = core_statuses + [commodities["status"]]
    if ashare["status"] != "skipped":
        active_statuses.append(ashare["status"])

    if all(s == "missing" for s in core_statuses):
        overall_status = "source_failed"
    elif all(s == "ok" for s in active_statuses) and not errors:
        overall_status = "ok"
    else:
        overall_status = "partial"

    observations = _derive_observations(dxy, rates, china_macro, commodities, ashare)

    return {
        "status": overall_status,
        "as_of_date": as_of_date,
        "generated_at": inputs.get("fetched_at"),
        "lookback_years": inputs.get("lookback_years"),
        "sources": sources,
        "errors": errors,
        "dxy": dxy,
        "rates": rates,
        "china_macro": china_macro,
        "commodities": commodities,
        "ashare_transmission": ashare,
        "observations": observations,
    }
