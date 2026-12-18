"""低位换手再突破的全市场粗筛与短名单验证。"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
import time
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta

from db import queries as Q
from services.selection_risk import SelectionRisk
from services.bottom_rebreak import constants as C
from services.bottom_rebreak import detectors
from utils import is_st_stock
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq

logger = logging.getLogger(__name__)
_FETCH_WORKERS = 2


def _bare_code(value) -> str:
    return str(value or "").split(".")[0].strip()


def _number(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _recent_trade_dates(conn: sqlite3.Connection, date: str, count: int) -> list[str]:
    rows = conn.execute(
        "SELECT date FROM trade_calendar WHERE is_open=1 AND date<=? ORDER BY date DESC LIMIT ?",
        (date, count),
    ).fetchall()
    dates = [str(row[0]) for row in rows]
    if len(dates) != count or dates[0] != date:
        return []
    return list(reversed(dates))


def _normalize_trade_date(value) -> str:
    raw = str(value or "").replace("-", "")[:8]
    return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}" if len(raw) == 8 else ""


def _raw_snapshot_maps(
    conn: sqlite3.Connection,
    *,
    interface_name: str,
    expected_dates: list[str],
    min_market_rows: int,
) -> tuple[dict[str, dict[str, dict]] | None, str | None]:
    """读取日期锁定的本地事实快照；任一日缺失/脏行即不可安全粗筛。"""
    payloads = Q.get_raw_interface_daily_payloads_for_dates(
        conn, interface_name=interface_name, biz_dates=expected_dates,
    )
    expected = set(expected_dates)
    selected = {row["biz_date"]: row for row in payloads if row["biz_date"] in expected}

    out: dict[str, dict[str, dict]] = {}
    for date in expected_dates:
        if date not in selected:
            continue
        payload = selected[date]
        if (interface_name == "daily_basic" and payload.get("status") == "empty"
                and payload.get("row_count") == 0 and not payload.get("rows")):
            # 旧日空回包按缺日处理，只有非最近四日允许用同日收盘价补足。
            continue
        rows = payload.get("rows") if payload.get("status") == "success" else None
        if not isinstance(rows, list) or len(rows) < min_market_rows:
            return None, f"{interface_name}_rows:{date}"
        if payload.get("row_count") != len(rows):
            return None, f"{interface_name}_row_count_mismatch:{date}"
        by_code: dict[str, dict] = {}
        for row in rows:
            code = _bare_code(row.get("ts_code") or row.get("code"))
            row_date = _normalize_trade_date(row.get("trade_date"))
            if not re.fullmatch(r"\d{6}", code or "") or row_date != date:
                return None, f"{interface_name}_duplicate_or_invalid:{date}"
            if code in by_code:
                value = _number(row.get("adj_factor"))
                if (interface_name == "adj_factor" and row == by_code[code]
                        and re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", str(row.get("ts_code")))
                        and not isinstance(by_code[code].get("adj_factor"), bool)
                        and not isinstance(row.get("adj_factor"), bool)
                        and value is not None and math.isfinite(value) and value > 0):
                    continue
                return None, f"{interface_name}_duplicate_or_invalid:{date}"
            by_code[code] = row
        if len(by_code) < min_market_rows:
            return None, f"{interface_name}_rows:{date}"
        if len(rows) != len(by_code):
            logger.info("[bottom-rebreak] %s 同值因子合并 %d 行，保留 %d 只", date, len(rows)-len(by_code), len(by_code))
        out[date] = by_code
    return out, None


def _load_coarse_facts(
    conn: sqlite3.Connection,
    registry,
    dates: list[str],
    min_market_rows: int,
    reference_codes: set[str],
) -> tuple[dict | None, list[str]]:
    basic, basic_error = _raw_snapshot_maps(
        conn, interface_name="daily_basic", expected_dates=dates,
        min_market_rows=min_market_rows,
    )
    factors, factor_error = _raw_snapshot_maps(
        conn, interface_name="adj_factor", expected_dates=dates,
        min_market_rows=min_market_rows,
    )
    errors = [error for error in (basic_error, factor_error) if error]
    if basic is None or factors is None:
        return None, errors

    # 旧 raw 事实层偶有历史日缺口。只在内存补齐 close / adj_factor，不回写数据库；
    # 最近四日 daily_basic 必须本地完整，因为粗筛还依赖其 volume_ratio。
    recent_dates = set(dates[-C.PREFILTER_DAYS:])
    missing_basic = [date for date in dates if date not in basic]
    if recent_dates & set(missing_basic):
        return None, [f"daily_basic_recent_date_coverage:{','.join(sorted(recent_dates & set(missing_basic)))}"]
    filled_basic: list[str] = []
    for date in missing_basic:
        result = registry.call("get_market_daily_quotes", date)
        rows = result.data if getattr(result, "success", False) and isinstance(result.data, list) else None
        if rows is None or len(rows) < min_market_rows:
            return None, [f"daily_basic_close_fill:{date}"]
        by_code: dict[str, dict] = {}
        for row in rows:
            code = _bare_code(row.get("ts_code") or row.get("code"))
            row_date = _normalize_trade_date(row.get("trade_date"))
            if row_date != date:
                return None, [f"daily_basic_close_fill_stale:{date}"]
            if not re.fullmatch(r"\d{6}", code or "") or code in by_code:
                return None, [f"daily_basic_close_fill_invalid:{date}"]
            by_code[code] = {
                "ts_code": row.get("ts_code") or row.get("code"),
                "trade_date": date,
                "close": row.get("close"),
                "volume_ratio": None,
            }
        basic[date] = by_code
        filled_basic.append(date)

    missing_factors = [date for date in dates if date not in factors]
    filled_factors: list[str] = []
    for date in missing_factors:
        result = registry.call("get_adj_factor", date)
        rows = result.data if getattr(result, "success", False) and isinstance(result.data, list) else None
        if rows is None or len(rows) < min_market_rows:
            return None, [f"adj_factor_fill:{date}"]
        by_code: dict[str, dict] = {}
        for row in rows:
            code = _bare_code(row.get("ts_code") or row.get("code"))
            row_date = _normalize_trade_date(row.get("trade_date"))
            if row_date != date:
                return None, [f"adj_factor_fill_stale:{date}"]
            if not re.fullmatch(r"\d{6}", code or "") or code in by_code:
                return None, [f"adj_factor_fill_invalid:{date}"]
            by_code[code] = row
        factors[date] = by_code
        filled_factors.append(date)

    coverages: dict[str, dict[str, float]] = {}
    for date in dates:
        basic_codes = set(basic[date])
        factor_codes = set(factors[date])
        internal_coverage = len(basic_codes & factor_codes) / max(len(basic_codes), len(factor_codes), 1)
        reference_coverage = len(basic_codes & factor_codes & reference_codes) / max(len(reference_codes), 1)
        coverages[date] = {
            "internal": internal_coverage,
            "target_universe_reference": reference_coverage,
        }
        if internal_coverage < C.MIN_COARSE_JOIN_COVERAGE:
            return None, [f"daily_basic_adj_factor_coverage:{date}:{internal_coverage:.4f}"]
        if reference_coverage < C.MIN_CROSS_SOURCE_COVERAGE:
            return None, [f"coarse_target_universe_coverage:{date}:{reference_coverage:.4f}"]
    return {
        "basic": basic, "factors": factors, "dates": dates, "coverage": coverages,
        "filled_basic_dates": filled_basic, "filled_factor_dates": filled_factors,
    }, []


def _fetch_market_snapshots(
    registry, dates: list[str], min_market_rows: int, *, deadline: float,
) -> tuple[dict[str, list[dict]] | None, list[str], dict]:
    snapshots: dict[str, list[dict]] = {}
    sources: dict[str, str] = {}
    retries: dict[str, int] = {}
    for date in dates:
        last_error = f"market_daily_quotes:{date}"
        for attempt in range(C.GLOBAL_SOURCE_ATTEMPTS):
            retries[date] = attempt
            if time.monotonic() >= deadline:
                last_error = f"run_budget_exhausted_before_market_snapshot:{date}"
                break
            result = registry.call("get_market_daily_quotes", date)
            rows = result.data if getattr(result, "success", False) and isinstance(result.data, list) else None
            if rows is None or len(rows) < min_market_rows:
                continue
            codes = [_bare_code(row.get("ts_code") or row.get("code")) for row in rows]
            row_dates = [_normalize_trade_date(row.get("trade_date")) for row in rows]
            if (not all(re.fullmatch(r"\d{6}", code or "") for code in codes)
                    or len(set(codes)) != len(codes)
                    or any(row_date != date for row_date in row_dates)):
                last_error = f"market_daily_quotes_duplicate_or_invalid:{date}"
                continue
            snapshots[date] = rows
            sources[date] = str(getattr(result, "source", "") or "unknown")
            break
        if date not in snapshots:
            return None, [last_error], {"market_sources": sources, "market_retries": retries}
    return snapshots, [], {"market_sources": sources, "market_retries": retries}


def _stock_identity_map(
    registry, date: str, *, deadline: float,
) -> tuple[dict[str, dict] | None, str, int]:
    last_error = "stock_universe_as_of"
    for attempt in range(C.GLOBAL_SOURCE_ATTEMPTS):
        if time.monotonic() >= deadline:
            return None, "run_budget_exhausted_before_stock_universe", attempt
        result = registry.call("get_stock_universe_as_of", date)
        if not (getattr(result, "success", False) and isinstance(result.data, list) and result.data):
            continue
        mapped: dict[str, dict] = {}
        valid = True
        for row in result.data:
            if not isinstance(row, dict):
                valid = False
                break
            code = _bare_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
            name = str(row.get("name") or "").strip()
            if not re.fullmatch(r"\d{6}", code or "") or not name or code in mapped:
                valid = False
                break
            mapped[code] = row
        if valid and mapped:
            return mapped, str(getattr(result, "source", "") or "unknown"), attempt
        last_error = "stock_universe_invalid_or_duplicate"
    return None, last_error, C.GLOBAL_SOURCE_ATTEMPTS - 1


def _sw_maps(registry) -> tuple[dict[str, dict], str, str | None]:
    result = registry.call("get_stock_sw_industry_map")
    if not (getattr(result, "success", False) and isinstance(result.data, dict) and result.data):
        return {}, str(getattr(result, "source", "") or "unknown"), "sw_map_unavailable"
    mapped: dict[str, dict] = {}
    for raw_code, info in result.data.items():
        if not isinstance(info, dict):
            continue
        mapped[_bare_code(raw_code)] = info
    return mapped, str(getattr(result, "source", "") or "unknown"), None


def _cross_source_coverage(
    coarse: dict,
    market_snapshots: dict[str, list[dict]],
    identity_map: dict[str, dict],
) -> tuple[dict, list[str]]:
    """以独立行情、basic、factor、股票宇宙交叉验签，防截断快照冒充正常空池。"""
    receipt: dict[str, dict] = {}
    errors: list[str] = []
    for date, rows in market_snapshots.items():
        market_codes = {_bare_code(row.get("ts_code") or row.get("code")) for row in rows}
        basic_codes = set(coarse["basic"].get(date) or {})
        factor_codes = set(coarse["factors"].get(date) or {})
        denominator = max(len(market_codes), len(basic_codes), len(factor_codes), 1)
        joint = market_codes & basic_codes & factor_codes
        ratio = len(joint) / denominator
        receipt[date] = {
            "market": len(market_codes), "daily_basic": len(basic_codes),
            "adj_factor": len(factor_codes), "joint": len(joint), "ratio": ratio,
        }
        if ratio < C.MIN_CROSS_SOURCE_COVERAGE:
            errors.append(f"recent_cross_source_coverage:{date}:{ratio:.4f}")

    target_date = max(market_snapshots)
    target_codes = {
        _bare_code(row.get("ts_code") or row.get("code"))
        for row in market_snapshots[target_date]
    }
    identity_ratio = len(target_codes & set(identity_map)) / max(len(target_codes), len(identity_map), 1)
    receipt["identity"] = {
        "market": len(target_codes), "stock_universe": len(identity_map), "ratio": identity_ratio,
    }
    if identity_ratio < C.MIN_IDENTITY_COVERAGE:
        errors.append(f"stock_identity_coverage:{target_date}:{identity_ratio:.4f}")
    return receipt, errors


def _sector_context(target_rows: list[dict], sw_map: dict[str, dict]) -> dict[str, dict]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for row in target_rows:
        code = _bare_code(row.get("ts_code") or row.get("code"))
        sector = (sw_map.get(code) or {}).get("sw_l2")
        pct = _number(row.get("pct_chg"))
        if sector and pct is not None:
            grouped[str(sector)].append(pct)
    return {
        sector: {
            "breadth": sum(value > 0 for value in values) / len(values),
            "avg_pct": sum(values) / len(values),
            "count": len(values),
        }
        for sector, values in grouped.items() if values
    }


def _coarse_ma(values: list[float], window: int, index: int) -> float | None:
    start = index - window + 1
    if start < 0:
        return None
    chunk = values[start:index + 1]
    return sum(chunk) / window


def _prefilter(
    coarse: dict,
    market_snapshots: dict[str, list[dict]],
    identity_map: dict[str, dict],
    sw_map: dict[str, dict],
    *,
    min_pct: float,
    min_amount_yi: float,
) -> tuple[list[dict], dict[str, dict]]:
    """用本地 40 日复权 close + volume_ratio 做宽松技术粗筛。

    最终判断仍由完整 430 自然日日线完成；这里所有门都比最终规则宽，只为避免对全市场
    逐票发两次区间请求。板块、财务不参与粗筛。
    """
    target_date = max(market_snapshots)
    market_by_date = {
        date: {
            _bare_code(row.get("ts_code") or row.get("code")): row
            for row in rows
        }
        for date, rows in market_snapshots.items()
    }
    target_by_code = market_by_date[target_date]
    coarse_dates: list[str] = coarse["dates"]
    basic: dict[str, dict[str, dict]] = coarse["basic"]
    factors: dict[str, dict[str, dict]] = coarse["factors"]
    amount_floor = min_amount_yi * 1e5  # Tushare daily.amount 为千元；1 亿 = 1e5。

    universe: list[dict] = []
    for code in sorted(target_by_code):
        target = target_by_code.get(code)
        identity = identity_map.get(code) or {}
        info = sw_map.get(code) or {}
        name = str(identity.get("name") or "").strip()
        target_vol = _number(target.get("vol")) if target else None
        if target is None or not name or target_vol is None or target_vol <= 0 or is_st_stock(name):
            continue
        setup_hits: list[str] = []
        coarse_incomplete = False
        for setup_date in market_snapshots:
            market_row = market_by_date[setup_date].get(code)
            basic_row = basic[setup_date].get(code)
            factor_t_row = factors[setup_date].get(code)
            factor_t = _number((factor_t_row or {}).get("adj_factor"))
            if market_row is None or basic_row is None or factor_t is None or factor_t <= 0:
                coarse_incomplete = True
                continue

            history_dates = coarse_dates[:coarse_dates.index(setup_date) + 1]
            closes: list[float] = []
            usable = True
            for history_date in history_dates:
                close = _number((basic[history_date].get(code) or {}).get("close"))
                factor = _number((factors[history_date].get(code) or {}).get("adj_factor"))
                if close is None and factor is None:
                    # 个股停牌会让两个逐日源同日无行；跳过该市场日，以股票自身有效交易日算 MA。
                    coarse_incomplete = True
                    continue
                if close is None or factor is None or factor <= 0:
                    usable = False
                    coarse_incomplete = True
                    break
                closes.append(close * factor / factor_t)
            setup_idx = len(closes) - 1
            if not usable or setup_idx < max(C.CONVERGENCE_MA_WINDOWS):
                coarse_incomplete = True
                continue

            prior_mas = [_coarse_ma(closes, window, setup_idx - 1)
                         for window in C.CONVERGENCE_MA_WINDOWS]
            current_mas = [_coarse_ma(closes, window, setup_idx)
                           for window in C.CONVERGENCE_MA_WINDOWS]
            if any(value is None for value in prior_mas + current_mas):
                continue
            prior_close = closes[setup_idx - 1]
            spread = (max(prior_mas) - min(prior_mas)) / prior_close
            open_px = _number(market_row.get("open"))
            close_px = _number(market_row.get("close"))
            pct = _number(market_row.get("pct_chg"))
            amount = _number(market_row.get("amount"))
            volume_ratio = _number(basic_row.get("volume_ratio"))
            if None in (open_px, close_px, pct, amount, volume_ratio):
                continue
            crossed = sum(open_px <= ma < close_px for ma in current_mas)
            if (close_px > open_px
                    and (min_pct <= 0 or pct >= min_pct)
                    and (min_amount_yi <= 0 or amount >= amount_floor)
                    and volume_ratio >= C.COARSE_VOLUME_RATIO_MIN
                    and spread <= C.COARSE_MA_SPREAD_MAX
                    and crossed >= C.COARSE_MIN_CROSSED_MAS):
                setup_hits.append(setup_date)
        # 任一必要粗筛事实不可判时直接送完整验证，宁可增加请求，也不把截断/停牌误作不命中。
        if not setup_hits and not coarse_incomplete:
            continue
        universe.append({
            "code": code,
            "name": name,
            "sw_l2": info.get("sw_l2") or "未分类",
            "is_st": is_st_stock(name),
            "target_quote": target,
            "coarse_setup_dates": setup_hits,
            "coarse_fallback_reason": "history_incomplete" if not setup_hits else None,
        })
    universe.sort(key=lambda item: (-(_number(item["target_quote"].get("amount")) or 0.0), item["code"]))
    return universe, target_by_code


def _lookback_start(date: str) -> str:
    return (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=C.RANGE_LOOKBACK_DAYS)).strftime("%Y-%m-%d")


def _fetch_one(registry, item: dict, start: str, date: str):
    code = item["code"]
    bars_result = registry.call("get_stock_daily_range", code, start, date)
    bars = bars_result.data if getattr(bars_result, "success", False) and isinstance(bars_result.data, list) else []
    if not bars:
        return item, [], None
    factor_result = registry.call("get_stock_adj_factor_range", code, start, date)
    factors = factor_result.data if getattr(factor_result, "success", False) and isinstance(factor_result.data, list) else None
    return item, bars, factors


def _iter_fetched_with_budget(
    registry, universe: list[dict], start: str, date: str, *, deadline: float,
):
    """最多保持两个在途请求；超过总预算后取消未启动项并返回剩余数量。"""
    if time.monotonic() >= deadline:
        return [item["code"] for item in universe]

    executor = ThreadPoolExecutor(max_workers=_FETCH_WORKERS, thread_name_prefix="bottom-rebreak-fetch")
    iterator = iter(universe)
    pending: dict[Future, dict] = {}
    completed_codes: set[str] = set()
    next_request = time.monotonic()

    def submit_one() -> bool:
        nonlocal next_request
        try:
            item = next(iterator)
        except StopIteration:
            return False
        # 每票至少一次日线、一次因子。长名单给共享的每分钟 600 次限制留余量。
        if len(universe) > 200:
            pause = min(next_request, deadline) - time.monotonic()
            if pause > 0:
                time.sleep(pause)
            if time.monotonic() >= deadline:
                return False
            next_request = time.monotonic() + 0.25
        pending[executor.submit(_fetch_one, registry, item, start, date)] = item
        return True

    for _ in range(_FETCH_WORKERS):
        if not submit_one():
            break
    timed_out = False
    try:
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            done, _ = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            if not done:
                timed_out = True
                break
            for future in done:
                pending.pop(future)
                result = future.result()
                completed_codes.add(result[0]["code"])
                yield result
                submit_one()
    finally:
        if timed_out:
            for future in pending:
                future.cancel()
        executor.shutdown(wait=not timed_out, cancel_futures=timed_out)
    return [item["code"] for item in universe if item["code"] not in completed_codes]


def _dedupe_identical(rows: list[dict], *, value_keys: tuple[str, ...]) -> tuple[list[dict] | None, int]:
    """合并镜像偶发的完全相同重复日；同日内容冲突则 fail-closed。"""
    by_date: dict[str, dict] = {}
    duplicate_count = 0
    for row in rows:
        trade_date = str(row.get("trade_date") or "")
        if not trade_date:
            return None, duplicate_count
        previous = by_date.get(trade_date)
        if previous is None:
            by_date[trade_date] = row
            continue
        duplicate_count += 1
        if any(previous.get(key) != row.get(key) for key in value_keys):
            return None, duplicate_count
    return [by_date[key] for key in sorted(by_date)], duplicate_count


def _candidate(item: dict, detail: dict, sector_ctx: dict[str, dict]) -> dict:
    quote = item["target_quote"]
    sector = sector_ctx.get(str(item.get("sw_l2") or ""), {})
    macd = detail.get("confirmation_macd") or detail.get("setup_macd") or {}
    return {
        "code": item["code"], "name": item["name"], "sw_l2": item["sw_l2"],
        "pct_chg": _number(quote.get("pct_chg")), "today_amount": _number(quote.get("amount")),
        "sector_breadth": sector.get("breadth"), "sector_avg_pct": sector.get("avg_pct"),
        "sector_sample_count": sector.get("count"),
        "macd_dif": macd.get("dif"), "macd_dea": macd.get("dea"),
        "macd_golden_cross": macd.get("golden_cross"),
        **detail,
    }


_STAGE_PRIORITY = {"confirmed": 5, "breakout_unconfirmed": 4, "touched": 3, "ready": 2, "waiting": 1}


def run_daily(
    conn: sqlite3.Connection,
    registry,
    date: str,
    *,
    min_pct: float = C.DEFAULT_MIN_PCT,
    min_amount_yi: float = C.DEFAULT_MIN_AMOUNT_YI,
    min_market_rows: int = C.MIN_MARKET_ROWS,
) -> dict:
    deadline = time.monotonic() + C.MAX_RUN_SECONDS
    dates = _recent_trade_dates(conn, date, C.PREFILTER_DAYS)
    coarse_dates = _recent_trade_dates(conn, date, C.COARSE_HISTORY_DAYS)
    base = {"date": date, "market_dates": dates, "coarse_dates": coarse_dates,
            "candidates": [], "source_errors": [],
            "data_errors": [], "rejects": {}, "market_count": 0, "prefilter_count": 0,
            "scanned_count": 0, "min_pct": min_pct, "min_amount_yi": min_amount_yi}
    if not dates or not coarse_dates:
        return {**base, "status": "source_failed", "source_errors": ["trade_calendar_recent_dates"]}

    snapshots, errors, source = _fetch_market_snapshots(
        registry, dates, min_market_rows, deadline=deadline,
    )
    if snapshots is None:
        return {**base, "status": "source_failed", "source_errors": errors, "source": source}
    target_reference_codes = {
        _bare_code(row.get("ts_code") or row.get("code"))
        for row in snapshots[date]
    }
    coarse, coarse_errors = _load_coarse_facts(
        conn, registry, coarse_dates, min_market_rows, target_reference_codes,
    )
    if coarse is None:
        return {**base, "status": "source_failed", "source_errors": coarse_errors, "source": source}
    identity_map, identity_source, identity_retries = _stock_identity_map(
        registry, date, deadline=deadline,
    )
    if identity_map is None:
        return {**base, "status": "source_failed", "source_errors": [identity_source],
                "source": {**source, "identity_retry_count": identity_retries}}
    coverage, coverage_errors = _cross_source_coverage(coarse, snapshots, identity_map)
    if coverage_errors:
        return {**base, "status": "source_failed", "source_errors": coverage_errors,
                "source": {**source, "coverage": coverage, "identity_source": identity_source}}
    sw_map, sw_source, sw_warning = _sw_maps(registry)

    target_rows = snapshots[date]
    sector_ctx = _sector_context(target_rows, sw_map)
    universe, _ = _prefilter(
        coarse, snapshots, identity_map, sw_map, min_pct=min_pct, min_amount_yi=min_amount_yi,
    )
    base.update(market_count=len(target_rows), prefilter_count=len(universe),
                prefilter_fallback_count=sum(bool(item.get("coarse_fallback_reason")) for item in universe),
                source={**source, "sw_source": sw_source, "identity_source": identity_source,
                        "identity_retry_count": identity_retries,
                        "coverage": coverage,
                        "sw_coverage": len(set(sw_map) & set(identity_map)) / max(len(identity_map), 1),
                        "coarse_join_coverage": coarse.get("coverage"),
                        "coarse_filled_basic_dates": coarse.get("filled_basic_dates"),
                        "coarse_filled_factor_dates": coarse.get("filled_factor_dates")},
                context_warnings=[sw_warning] if sw_warning else [])
    if not universe:
        return {**base, "status": "ok", "rejects": {"prefilter_not_matched": len(target_rows)}}

    start = _lookback_start(date)
    candidates: list[dict] = []
    rejects: Counter[str] = Counter()
    data_errors: list[str] = []
    invalid = 0
    identical_duplicates = 0
    logger.info("[bottom-rebreak] 粗筛 %s 只，使用 %s 个 worker 验证完整时序", len(universe), _FETCH_WORKERS)
    fetched = _iter_fetched_with_budget(registry, universe, start, date, deadline=deadline)
    while True:
        try:
            item, bars, factors = next(fetched)
        except StopIteration as stop:
            timed_out_codes = list(stop.value or [])
            break
        else:
            code = item["code"]
            if not bars:
                rejects["bar_missing"] += 1
                data_errors.append(code)
                invalid += 1
                continue
            clean_bars, bar_duplicates = _dedupe_identical(
                bars, value_keys=("open", "high", "low", "close", "vol", "amount", "pct_chg"),
            )
            clean_factors, factor_duplicates = _dedupe_identical(
                factors or [], value_keys=("adj_factor",),
            )
            if clean_bars is None or clean_factors is None:
                rejects["conflicting_duplicate"] += 1
                data_errors.append(code)
                invalid += 1
                continue
            identical_duplicates += bar_duplicates + factor_duplicates
            adjusted = apply_qfq(clean_bars, clean_factors, keys=OHLC_PRICE_KEYS)
            if adjusted is None:
                rejects["qfq_failed"] += 1
                data_errors.append(code)
                invalid += 1
                continue
            matched, detail = detectors.detect(adjusted, code, target_date=date, is_st=item.get("is_st"))
            if matched:
                candidates.append(_candidate(item, detail, sector_ctx))
            else:
                reason = str(detail.get("reason") or "setup_not_found")
                rejects[reason] += 1
                if reason in {"stale_last_bar", "duplicate_bar", "unordered_bar", "suspended_or_invalid"}:
                    invalid += 1
                    data_errors.append(code)

    timed_out_count = len(timed_out_codes)
    base["scanned_count"] = len(universe) - timed_out_count
    if timed_out_count:
        invalid += timed_out_count
        rejects["history_scan_timeout"] += timed_out_count
        data_errors.extend(timed_out_codes)

    risk = SelectionRisk(date)
    candidates = risk.keep(candidates)
    candidates.sort(key=lambda item: (
        -_STAGE_PRIORITY.get(str(item.get("stage")), 0),
        -(_number(item.get("today_amount")) or 0.0),
        item["code"],
    ))
    if invalid == len(universe):
        status = "source_failed"
        source_errors = ["stock_daily_range_or_adj_factor_or_stale"]
        if timed_out_count:
            source_errors.append(f"history_scan_timeout:{timed_out_count}/{len(universe)}")
    elif invalid:
        status = "partial"
        source_errors = [f"stock_history_unavailable:{invalid}/{len(universe)}"]
        if timed_out_count:
            source_errors.append(f"history_scan_timeout:{timed_out_count}/{len(universe)}")
    else:
        status = "ok"
        source_errors = []
    return {**base, "status": status, "candidates": candidates, "selection_risk": risk.audit, "rejects": dict(rejects),
            "data_errors": data_errors, "source_errors": source_errors,
            "identical_duplicates_merged": identical_duplicates}
