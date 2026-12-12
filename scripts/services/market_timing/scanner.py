"""market-timing 盘后扫描编排（EOD 只读派生信号）。

run_daily：逐指数拉日线 → 时间周期(swing+斐波那契变盘点) + 日线底分型生命周期推进
→ 叠加市场级客观上下文(共振数/成交额地量分位/跌停家数/涨跌家数) → upsert 落库。
全标 [判断] 由渲染层负责；本层只算事实与状态，不出方向/价位。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from . import constants as C
from . import detectors as D
from . import ma_state as MS
from . import repo
from .fetch import fetch_index_daily
from . import index_repair, limit_down


def _date_minus_days(date: str, days: int) -> str:
    return (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")


def _bars_through(registry, code: str, date: str, lookback: int = C.RANGE_LOOKBACK_DAYS):
    """拉该指数 [date-lookback, date] 升序日线（≤date）。返回 (bars, source)。"""
    start = _date_minus_days(date, lookback)
    res = fetch_index_daily(registry, code, start, date)
    if not res.success or not res.data:
        return [], (res.source if res else None)
    bars = [b for b in res.data if b.get("trade_date") and b["trade_date"] <= date]
    bars.sort(key=lambda b: b["trade_date"])
    return bars, res.source


def _today_quote(bars: list[dict]) -> tuple[float | None, float | None]:
    """当日收盘 + 涨跌幅(%)：末根 bar 收盘，对上一根收盘求百分比。

    供 daily_market 未采集的指数（通达信微盘股 / 平均股价）在复盘网站卡片显示当日点位。
    上一根缺失/为 0 → 涨跌幅 None（不臆造 0%，与 fallback 脏值防线一致）。
    """
    close = bars[-1].get("close") if bars else None
    prev = bars[-2].get("close") if len(bars) >= 2 else None
    change_pct = round((close - prev) / prev * 100, 4) if close is not None and prev else None
    return close, change_pct


def _resolve_pivot(bars: list[dict], code: str, pivot_overrides: dict | None) -> dict | None:
    """起算 swing 拐点：有手工覆盖(--pivot-date)用之，否则自动检测(D3 hybrid)。

    手工覆盖的 type 仅供显示（其后整体走低记 high、走高记 low）；指定日不在区间 → 无 pivot。
    """
    if pivot_overrides and code in pivot_overrides:
        pdate = pivot_overrides[code]
        for i, b in enumerate(bars):
            if b["trade_date"] == pdate:
                ptype = "high" if bars[-1]["close"] < b["close"] else "low"
                price = b["high"] if ptype == "high" else b["low"]
                return {"index": i, "date": pdate, "price": price, "type": ptype, "manual": True}
        # 手工覆盖日不在该指数区间日线内：硬失败，不退回自动口径静默落库
        raise ValueError(f"--pivot-date {pdate} 不在 {code} 区间日线内（非交易日/超出回看窗口）")
    return D.find_swing_pivot(bars)


def _time_cycle(bars: list[dict], code: str, pivot_overrides: dict | None) -> tuple[dict | None, dict]:
    """swing 拐点(自动/手工) + 斐波那契变盘点判定。返回 (pivot, turning_point)。"""
    pivot = _resolve_pivot(bars, code, pivot_overrides)
    if not pivot:
        return None, {"day_count": None, "hit": None, "near": None}
    dc = D.fib_day_count(bars, pivot["date"])
    return pivot, D.fib_turning_point(dc)


def _market_amount(bars_by_code: dict, date: str) -> tuple[float | None, float | None]:
    """两市成交额(亿) + 近 N 交易日分位（地量识别）。amount 单位千元→亿。

    仅统计「完整两市日」：某日须 MARKET_AMOUNT_INDICES 全部有 amount 才计入，
    避免单侧指数缺当日数据时把半截成交额当两市总额静默落库。目标日不完整 → 返回 None。
    """
    required = set(C.MARKET_AMOUNT_INDICES)
    per_date: dict[str, dict[str, float]] = {}
    for code in required:
        for b in bars_by_code.get(code, []):
            amt = b.get("amount")
            if amt is None:
                continue
            per_date.setdefault(b["trade_date"], {})[code] = amt
    complete = {d: sum(m.values()) for d, m in per_date.items() if required <= set(m)}
    if date not in complete:
        return None, None
    today_total = complete[date]
    window_dates = sorted(d for d in complete if d <= date)[-C.AMOUNT_PCTILE_WINDOW:]
    totals = [complete[d] for d in window_dates]
    pctile = sum(1 for t in totals if t <= today_total) / len(totals) if totals else None
    return round(today_total / C.QIANYUAN_PER_YI, 1), (round(pctile, 3) if pctile is not None else None)


def _advance_decline(registry, date: str) -> tuple[int | None, int | None]:
    """涨跌家数。provider 契约是逐股 list[{pct_chg,...}]（tushare get_market_daily_changes），
    在此聚合；平盘(pct_chg==0)与 pct_chg 缺失/非数值的行不计入任何一侧。
    兼容聚合 dict{advance,decline}（防未来 provider 直接返聚合值）。
    历史教训：旧实现只认 dict，与 provider 的 list 契约反向错配 → 两列恒 None 全周空置。

    勿"优化"成现成的 get_market_breadth（它返回聚合 dict、看似可省这段聚合）：
    akshare 版走 stock_zh_a_spot_em 实时快照、无视 date 参数，历史日期(--date 回补/
    校准)会静默返回"今天的涨跌家数"陈旧值；get_market_daily_changes 仅 tushare 声明、
    date 键控、历史安全，这是本 helper 自己聚合 list 而非复用 breadth 的唯一原因。
    """
    res = registry.call("get_market_daily_changes", date)
    # 空数据返 (None, None)=「未知」而非 (0, 0)——涨跌家数需要成对语义，
    # 伪造 0/0 会谎称「全场平盘」。
    if not res.success or not res.data:
        return None, None
    data = res.data
    if isinstance(data, dict):
        return data.get("advance"), data.get("decline")
    if isinstance(data, list):
        advance = decline = 0
        for row in data:
            try:
                pct = float(row.get("pct_chg"))
            except (TypeError, ValueError, AttributeError):
                continue
            if pct > 0:
                advance += 1
            elif pct < 0:
                decline += 1
        return advance, decline
    return None, None


def run_daily(conn: sqlite3.Connection, registry, date: str, *, dry_run: bool = False,
              indices=None, pivot_overrides: dict | None = None) -> dict:
    """盘后扫描一日。dry_run=True 时不落库（内存副本，历史校准用）。

    pivot_overrides: {index_code: pivot_date} 手工指定 swing 起算点（D3 hybrid）。
    返回结构化结果。
    """
    index_list = indices if indices is not None else C.INDEX_LIST
    if pivot_overrides:
        valid_codes = {idx["code"] for idx in index_list}
        unknown = set(pivot_overrides) - valid_codes
        if unknown:
            raise ValueError(f"--pivot-index {sorted(unknown)} 不在本次扫描指数清单内")
    bars_by_code: dict[str, list] = {}
    per_index: list[dict] = []
    turning_points: list[dict] = []

    # 检测器（swing/斐波那契/底分型/量能）的短窗起点——名字跟着它的用途，
    # 别读成「均线用的 cutoff」：均线状态吃的是未切片的 bars_full。
    detector_cutoff = _date_minus_days(date, C.RANGE_LOOKBACK_DAYS)
    for idx in index_list:
        code, name = idx["code"], idx.get("name", idx["code"])
        # 均线状态需要月线级历史（20月均线方向≈21个月）→ 一次拉长窗口；
        # 旧检测器(swing/斐波那契/底分型/量能)仍只吃 RANGE_LOOKBACK_DAYS 切片，行为不变。
        #
        # 长窗是 **opportunistic**：失败/为空/末根不是目标日必须退回短窗，否则一个只服务于「周/月均线展示」
        # 的新依赖会把原本算得出的 swing/斐波那契/底分型/收盘涨跌幅整行打掉（门2 codex high）。
        # bars_by_code 同理不能留空——000001.SH/399106.SZ 是两市成交额脊柱指数，
        # 留空会让后续量能补拉误判为「已取过」，两市成交额跟着变 None。
        bars_full, source = _bars_through(registry, code, date, lookback=C.MA_STATE_LOOKBACK_DAYS)
        # 非空但陈旧的部分响应也不算可用：它既不能代表目标日均线状态，也不能阻断
        # 短窗对核心信号（含日线底分型）的补采。
        long_window_ok = bool(bars_full and bars_full[-1].get("trade_date") == date)
        if not long_window_ok:
            bars_full, source = _bars_through(registry, code, date)  # 短窗重试：核心信号优先
        bars = [b for b in bars_full if b["trade_date"] >= detector_cutoff]
        bars_by_code[code] = bars
        # 当日无数据（数据未就绪/指数无该日）→ 跳过，不写空行
        if not bars or bars[-1].get("trade_date") != date:
            # 但若该指数被手工 pivot 覆盖，静默跳过会让用户以为校准生效→硬失败
            if pivot_overrides and code in pivot_overrides:
                raise ValueError(f"--pivot-index {code} 当日({date})无数据，手工 pivot 覆盖无法验证")
            per_index.append({"code": code, "name": name, "skipped": True, "reason": "no_data_for_date", "source": source})
            turning_points.append({"hit": None, "near": None})
            continue
        pivot, tp = _time_cycle(bars, code, pivot_overrides)
        turning_points.append(tp)
        fractal = D.evaluate_fractal_status(bars)  # 无状态：从 bars 直接推导，不依赖历史行
        close, change_pct = _today_quote(bars)
        ma_state = MS.evaluate_ma_state(bars_full) if long_window_ok else MS.evaluate_ma_state([])
        per_index.append({"code": code, "name": name, "skipped": False, "source": source,
                          "pivot": pivot, "tp": tp, "fractal": fractal,
                          "close": close, "change_pct": change_pct,
                          # 周/月均线状态与事件（无状态从长窗口 bars 推导，历史不足落 None）。
                          # 长窗降级时不拿短窗硬算：180 天算不出 20 月均线，且会让「方向」
                          # 基于残缺历史给出确定结论——宁可整块标未知。
                          index_repair.KEY: index_repair.capture(conn, bars_full, date, code, source),
                          "ma_state": ma_state,
                          "ma_events": MS.evaluate_ma_events(bars_full) if long_window_ok else []})

    resonance = D.count_resonance(turning_points)
    # 量能脊柱指数不必在扫描清单内（399106 深证综指只供两市成交额口径、不产信号行），
    # 缺则单独补拉；否则 _market_amount 的「完整两市日」要求恒不满足 → 量能恒 None。
    for code in C.MARKET_AMOUNT_INDICES:
        if code not in bars_by_code:
            bars_by_code[code], _ = _bars_through(registry, code, date)
    amount_yi, amount_pctile = _market_amount(bars_by_code, date)
    advance, decline = _advance_decline(registry, date)
    down_fact = limit_down.archive_fact(conn, date)

    written: list[dict] = []
    for item in per_index:
        if item.get("skipped"):
            continue
        pivot, tp, fr = item["pivot"], item["tp"], item["fractal"]
        # fractal_json 维持既有契约：scanner 自己序列化、repo 不参与往返
        # （避免改动既有 CLI `--json` 的字段类型，见 repo._JSON_COLUMNS 注释）。
        # 新增的 ma_state_json / ma_events_json 才走 repo 结构化往返。
        fractal_evidence = ({k: fr[k] for k in ("low_date", "low_price", "left_high", "right_high", "right_date")}
                            if fr["status"] != "none" else {})
        # Keep the legacy JSON-string type and fractal fields; presence is not a fractal signal.
        fractal_evidence[index_repair.KEY] = item[index_repair.KEY]
        fractal_evidence[limit_down.SNAPSHOT_KEY] = down_fact
        fractal_json = json.dumps(fractal_evidence, ensure_ascii=False)
        row = {
            "trade_date": date, "index_code": item["code"], "index_name": item["name"],
            "close": item.get("close"), "change_pct": item.get("change_pct"),
            "swing_pivot_date": pivot["date"] if pivot else None,
            "swing_pivot_type": pivot["type"] if pivot else None,
            "swing_pivot_price": pivot["price"] if pivot else None,
            "fib_day_count": tp.get("day_count"), "fib_hit": tp.get("hit"), "fib_near": tp.get("near"),
            "fractal_status": fr["status"], "fractal_low_date": fr["low_date"],
            "fractal_low_price": fr["low_price"], "fractal_confirm_date": fr["confirm_date"],
            "fractal_json": fractal_json,
            "resonance_count": resonance, "market_amount_yi": amount_yi, "amount_pctile_20d": amount_pctile,
            "limit_down_count": down_fact["count"], "advance": advance, "decline": decline,
            # 两列的空态策略**故意不对称**（曾被 review 提为「不一致」，此处说明为何不改）：
            # state 是「每日快照」语义——即使字段全 None（历史不足的指数）也该有行，
            # 它记录的是「当日算过、结论是未知」；events 是「稀疏事件」语义——无事件即无行，
            # 落 NULL 让 `WHERE ma_events_json IS NOT NULL` 直接就是事件日查询。
            "ma_state_json": item["ma_state"],
            "ma_events_json": item["ma_events"] or None,
            "data_source": item["source"],
        }
        written.append(row)
    if written and not dry_run:
        # 与同日重跑串行读取最早可追溯的市场快照；网络采集和计算均已结束。
        with conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            existing = repo.list_signals(conn, date=date)
            original = limit_down.recorded_fact(existing, date) if existing else None
            for row in written:
                if original is not None and original != down_fact:
                    evidence = json.loads(row["fractal_json"])
                    evidence[limit_down.ORIGINAL_KEY] = original
                    row["fractal_json"] = json.dumps(evidence, ensure_ascii=False)
                repo.upsert_signal(conn, row)

    return {
        "date": date,
        "signals": written,
        "skipped": [i for i in per_index if i.get("skipped")],
        "resonance_count": resonance,
        "context": {"market_amount_yi": amount_yi, "amount_pctile_20d": amount_pctile,
                    "advance": advance, "decline": decline, "limit_down_count": down_fact["count"],
                    "limit_down_fact": down_fact},
    }
