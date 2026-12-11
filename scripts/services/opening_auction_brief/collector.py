"""09:25 集合竞价终态数据采集与统计（纯只读）。

四区块数据：
1. 短线风向标（short-term-benchmark）
2. 昨日非ST涨停梯队竞价反馈（当日实盘终态 auction/snapshot）
3. 我的持仓 / 关注池 / 手写锚点定向竞价体检（snapshot + thscodes 精准机会交集）
4. 全市场稀缺高信号竞价异动精选（涨停撤单 / 买一剩余大 / 卖一剩余大 / 大幅高开 / 大单试盘）
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time as dtime
import json
import math
from pathlib import Path
import re
from statistics import median
import time
from typing import Any
from zoneinfo import ZoneInfo

from db import queries as Q
from db.connection import get_readonly_connection
from services.board_break_intraday.data import calendar
from services.handwritten_review import DEFAULT_ARCHIVE, load_entry_before
from utils import is_st_stock

SCHEMA = "opening-auction-brief-v1"
TZ = ZoneInfo("Asia/Shanghai")
_FULL_CODE_RE = re.compile(r"\b(\d{6}\.(?:SH|SZ|BJ))\b", re.I)
_BARE_CODE_RE = re.compile(r"^\d{6}$")

# 全市场稀缺信号配置：(warn_type, 展示名, 最小竞价额[元], 精简上限, 全量上限)
RARE_SIGNAL_SPECS: tuple[tuple[str, str, float, int, int], ...] = (
    ("68712", "涨停撤单", 2_000_000.0, 5, 10),
    ("68721", "买一剩余大", 10_000_000.0, 5, 10),
    ("68722", "卖一剩余大", 10_000_000.0, 5, 10),
    ("68715", "大幅高开", 10_000_000.0, 5, 10),
    ("68726", "大买单试盘", 30_000_000.0, 3, 8),
    ("68727", "大卖单试盘", 30_000_000.0, 3, 8),
)


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def to_thscode(raw: Any) -> str | None:
    """规范化 A 股代码为 XXXXXX.(SH|SZ|BJ)；港美股或非法代码返回 None。"""
    text = str(raw or "").strip().upper()
    if not text:
        return None
    if re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", text):
        return text
    if _BARE_CODE_RE.fullmatch(text):
        if text.startswith(("4", "8", "92")):
            return f"{text}.BJ"
        if text.startswith(("6",)):
            return f"{text}.SH"
        if text.startswith(("0", "2", "3")):
            return f"{text}.SZ"
    return None


def _snapshot_ready_for_day(snap: dict[str, Any] | None, day: str) -> tuple[bool, str | None]:
    if not isinstance(snap, dict) or not isinstance(snap.get("items"), list):
        return False, "竞价快照响应结构异常"
    if snap.get("data_status") == "not_ready":
        return False, "竞价快照尚未就绪(not_ready)"
    ts = snap.get("timestamp")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts <= 0:
        return False, "竞价快照缺少有效时间戳"
    dt = datetime.fromtimestamp(float(ts) / 1000.0, TZ)
    if dt.date().isoformat() != day or dt.time() < dtime(9, 25):
        return False, f"竞价快照时刻 {dt.isoformat()} 不在目标日 {day} 09:25 后"
    return True, None


def _extract_handwritten_anchors(section_text: str) -> list[tuple[str, str, str]]:
    """仅从手写复盘的 L1 情绪核心表与 L2 最票表（及兼容固定对象表）提取 (code, name, role)。

    严禁扫描连续跌停、龙虎榜、监管说明等正文叙述段落，避免把顺带提及的个股误当作锚点。
    """
    results: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    active_role: str | None = None
    stock_col: int | None = None

    lines = section_text.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            stock_col = None
            if "情绪核心" in heading or "L1" in heading:
                active_role = "L1核心"
            elif re.search(r"(?:^|[）)\s])最[（(]|L2\s*[·・]|定稿.*最|固定对象表", heading):
                active_role = "L2最票"
            else:
                active_role = None
            continue

        if not active_role or not stripped.startswith("|"):
            if not stripped.startswith("|"):
                stock_col = None
            continue

        cells = [c.replace("**", "").replace("`", "").strip() for c in stripped.strip("|").split("|")]
        if i + 1 < len(lines) and re.fullmatch(r"\s*\|[-: |]+\|\s*", lines[i + 1]):
            stock_col = None
            for idx, col in enumerate(cells):
                if col in ("股票", "固定对象", "固定对象／原称", "标的", "对象（名称＋已核验代码）"):
                    stock_col = idx
                    break
            continue

        if stock_col is None or len(cells) <= stock_col or re.fullmatch(r"[-: ]+", cells[0]):
            continue

        cell = cells[stock_col]
        match = _FULL_CODE_RE.search(cell)
        if not match:
            continue
        code = match.group(1).upper()
        name = cell[: match.start()].strip()
        key = (code, active_role)
        if key not in seen:
            seen.add(key)
            results.append((code, name, active_role))

    return results


def _load_my_pool(conn, day: str, prev_day: str, archive_root: Path = DEFAULT_ARCHIVE) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """读取 active holdings + watching watchlist + 前夜手写复盘 L1情绪核心/L2最票表。"""
    pool: dict[str, dict[str, Any]] = {}
    gaps: list[str] = []

    def add(code: str, name: str, role: str) -> None:
        slot = pool.setdefault(code, {"code": code, "name": name or code, "roles": []})
        if name and (not slot["name"] or slot["name"] == code):
            slot["name"] = name
        if role not in slot["roles"]:
            slot["roles"].append(role)

    try:
        for row in Q.get_holdings(conn, status="active"):
            c = to_thscode(row.get("stock_code"))
            if c:
                add(c, str(row.get("stock_name") or "").strip(), "持仓")
    except Exception as exc:
        gaps.append(f"持仓读取失败({type(exc).__name__})")

    try:
        for row in Q.get_watchlist(conn, status="watching"):
            c = to_thscode(row.get("stock_code"))
            if c:
                tier = str(row.get("tier") or "").strip().lower()
                role = "核心关注" if tier in ("tier1", "core", "核心") else "关注池"
                add(c, str(row.get("stock_name") or "").strip(), role)
    except Exception as exc:
        gaps.append(f"关注池读取失败({type(exc).__name__})")

    try:
        cutoff = datetime.combine(date.fromisoformat(day), dtime(9, 25), TZ)
        entry, _, _ = load_entry_before(Path(archive_root) / prev_day, cutoff)
        sections = entry.get("sections") or {}
        fixed_text = str(sections.get("固定对象跨日反馈") or "")
        for code, name, role in _extract_handwritten_anchors(fixed_text):
            add(code, name, role)
    except Exception:
        # 前夜无手写复盘属于正常状态，不计硬缺口
        pass

    return pool, gaps


def _load_prior_limit_up(conn, prev_day: str) -> tuple[list[dict[str, Any]], list[str]]:
    """从上一开放日 daily_market.raw_data 读取非 ST 涨停池。"""
    gaps: list[str] = []
    try:
        row = Q.get_daily_market(conn, prev_day)
        if not row or not row.get("raw_data"):
            return [], [f"上一开放日({prev_day})盘后归档缺失，昨日涨停竞价反馈跳过"]
        outer = json.loads(row["raw_data"]) if isinstance(row["raw_data"], str) else row["raw_data"]
        inner = outer.get("raw_data") if isinstance(outer, dict) and isinstance(outer.get("raw_data"), dict) else outer
        lu = (inner or {}).get("limit_up") or {}
        stocks = lu.get("stocks") or []
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in stocks:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or is_st_stock(name):
                continue
            code = to_thscode(item.get("ts_code") or item.get("code"))
            if not code or code in seen:
                continue
            seen.add(code)
            try:
                lt = int(item.get("limit_times") or 1)
            except (TypeError, ValueError):
                lt = 1
            out.append({
                "code": code,
                "name": name,
                "limit_times": max(1, lt),
                "industry": str(item.get("industry") or "").strip() or None,
            })
        out.sort(key=lambda x: (-x["limit_times"], x["code"]))
        return out, gaps
    except Exception as exc:
        return [], [f"昨日涨停池读取失败({type(exc).__name__})"]


def _board_limit_threshold(code: str) -> float:
    if code.endswith(".BJ"):
        return 29.5
    if code.startswith(("300", "301", "688", "689")):
        return 19.5
    return 9.8


def _summarize_cohort(items: list[dict[str, Any]]) -> dict[str, Any]:
    observed = [x for x in items if x.get("auction_pct") is not None]
    pcts = [float(x["auction_pct"]) for x in observed]
    red = sum(p > 0 for p in pcts)
    limit_up = sum(float(x["auction_pct"]) >= _board_limit_threshold(x["code"]) for x in observed)
    deep_drop = sum(p <= -5.0 for p in pcts)
    return {
        "expected": len(items),
        "observed": len(observed),
        "red_count": red,
        "red_ratio_pct": round(red * 100.0 / len(observed), 1) if observed else None,
        "median_pct": round(median(pcts), 2) if pcts else None,
        "limit_up_count": limit_up,
        "deep_drop_count": deep_drop,
    }


def _fetch_snapshot_with_retry(
    registry: Any,
    codes: list[str],
    day: str,
    *,
    wait_ready: bool,
    clock_fn,
    sleep_fn,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """当日终态快照采集；wait_ready=True 时在 09:27:30 前每 10 秒重试 not_ready。"""
    if not codes:
        return {}, {"status": "empty", "attempts": 0, "reason": "无目标标的"}
    deadline = datetime.combine(date.fromisoformat(day), dtime(9, 27, 30), TZ)
    attempts = 0
    last_reason = None
    last_meta: dict[str, Any] = {}
    while True:
        attempts += 1
        res = registry.call("get_auction_snapshot", codes, stage="final")
        if res.success and isinstance(res.data, dict):
            ready, reason = _snapshot_ready_for_day(res.data, day)
            last_meta = {
                "data_status": res.data.get("data_status"),
                "auction_phase": res.data.get("auction_phase"),
                "timestamp": res.data.get("timestamp"),
                "returned": len(res.data.get("items") or []),
            }
            if ready:
                by_code = {
                    str(it.get("thscode") or "").strip().upper(): it
                    for it in (res.data.get("items") or [])
                    if isinstance(it, dict) and it.get("thscode")
                }
                return by_code, {"status": "complete", "attempts": attempts, **last_meta}
            last_reason = reason
        else:
            last_reason = getattr(res, "error", None) or "竞价快照请求失败"

        if not wait_ready or clock_fn().astimezone(TZ) >= deadline or attempts >= 15:
            return {}, {"status": "not_ready", "attempts": attempts, "reason": last_reason, **last_meta}
        sleep_fn(10)


def _format_opp_row(item: dict[str, Any]) -> dict[str, Any]:
    ratio = _finite(item.get("bid_change_ratio"))
    bid_amt = _finite(item.get("bid_amount"))
    prev_amt = _finite(item.get("previous_amount"))
    return {
        "code": str(item.get("thscode") or "").strip().upper(),
        "name": str(item.get("name") or "").strip(),
        "warn_type": str(item.get("warn_type") or "").strip(),
        "warn_name": str(item.get("warn_name") or "").strip() or str(item.get("warn_type") or ""),
        "bid_price": _finite(item.get("bid_price")),
        "bid_pct": round(ratio * 100.0, 2) if ratio is not None else None,
        "bid_amount_yuan": bid_amt,
        "bid_amount_wan": round(bid_amt / 1e4, 1) if bid_amt is not None else None,
        "prev_amount_yi": round(prev_amt / 1e8, 2) if prev_amt is not None else None,
        "grade": item.get("grade"),
    }


def collect(
    registry: Any,
    day: str,
    *,
    db_path: str | Path | None = None,
    archive_root: Path = DEFAULT_ARCHIVE,
    now: datetime | None = None,
    clock_fn=None,
    sleep_fn=time.sleep,
    wait_ready: bool = False,
) -> dict[str, Any]:
    """采集单日 09:25 集合竞价终态速览数据（纯只读）。"""
    get_now = clock_fn or (lambda: now if now is not None else datetime.now(TZ))
    clock = get_now().astimezone(TZ)
    target = date.fromisoformat(day)

    if target > clock.date():
        return {"schema": SCHEMA, "trade_date": day, "status": "skipped", "reason": "未来日期", "gaps": []}

    with closing(get_readonly_connection(db_path)) as conn:
        cal = calendar(conn, day)
        if not cal["is_open"]:
            return {"schema": SCHEMA, "trade_date": day, "status": "skipped", "reason": "休市日", "gaps": []}
        prev_day = cal["previous"]
        same_day = day == clock.date().isoformat()
        if same_day and clock.time() < dtime(9, 25):
            return {"schema": SCHEMA, "trade_date": day, "status": "skipped", "reason": "尚未到 09:25 集合竞价终态", "gaps": []}
        my_pool_map, pool_gaps = _load_my_pool(conn, day, prev_day, archive_root=archive_root)
        prior_lu_list, lu_gaps = _load_prior_limit_up(conn, prev_day)

    gaps: list[str] = [*pool_gaps, *lu_gaps]
    mode = "same_day" if same_day else "historical_replay"

    # 1. 短线风向标
    bench_res = registry.call("get_auction_short_term_benchmark", day)
    if bench_res.success and isinstance(bench_res.data, dict):
        bench_items = []
        for it in bench_res.data.get("items") or []:
            if not isinstance(it, dict):
                continue
            bench_items.append({
                "code": str(it.get("thscode") or "").strip().upper(),
                "name": str(it.get("name") or "").strip(),
                "auction_pct": _finite(it.get("auction_pct")),
                "tags": [str(t).strip() for t in (it.get("tags") or []) if str(t).strip()],
            })
        bench_items.sort(key=lambda x: -(x["auction_pct"] if x["auction_pct"] is not None else -999.0))
        benchmark = {"status": "complete", "source": bench_res.source, "count": len(bench_items), "items": bench_items}
    else:
        err = getattr(bench_res, "error", None) or "短线风向标获取失败"
        benchmark = {"status": "source_failed", "count": None, "items": [], "error": err}
        gaps.append(f"短线风向标不可用：{err}")

    # 2 & 3 共享一次合并的当日终态快照调用（历史日跳过实时终态快照，不污染历史）
    snap_by_code: dict[str, dict[str, Any]] = {}
    snap_meta: dict[str, Any] = {"status": "skipped", "reason": "历史回放跳过无日期参数的实时终态快照"}
    if same_day:
        union_codes = sorted({*my_pool_map.keys(), *(x["code"] for x in prior_lu_list)})
        snap_by_code, snap_meta = _fetch_snapshot_with_retry(
            registry, union_codes, day, wait_ready=wait_ready, clock_fn=get_now, sleep_fn=sleep_fn
        )
        if snap_meta["status"] not in ("complete", "empty"):
            gaps.append(f"当日终态竞价快照未就绪：{snap_meta.get('reason')}")

    # 2. 昨日涨停梯队竞价反馈
    if not same_day:
        prior_lu_block = {
            "status": "skipped",
            "previous_date": prev_day,
            "reason": "历史回放无历史 auction/snapshot 终态接口，已跳过",
            "all": None,
            "consecutive": None,
            "first_board": None,
            "consecutive_rows": [],
        }
    elif not prior_lu_list:
        prior_lu_block = {
            "status": "source_failed",
            "previous_date": prev_day,
            "reason": "昨日涨停名单缺失",
            "all": None,
            "consecutive": None,
            "first_board": None,
            "consecutive_rows": [],
        }
    elif snap_meta["status"] != "complete":
        prior_lu_block = {
            "status": "source_failed",
            "previous_date": prev_day,
            "reason": snap_meta.get("reason") or "竞价快照不可用",
            "all": None,
            "consecutive": None,
            "first_board": None,
            "consecutive_rows": [],
        }
    else:
        enriched_lu = []
        for item in prior_lu_list:
            sn = snap_by_code.get(item["code"]) or {}
            amt = _finite(sn.get("auction_amount"))
            enriched_lu.append({
                **item,
                "auction_price": _finite(sn.get("auction_price")),
                "auction_pct": _finite(sn.get("auction_pct")),
                "auction_amount_wan": round(amt / 1e4, 1) if amt is not None else None,
                "auction_yesterday_ratio_pct": _finite(sn.get("auction_yesterday_ratio_pct")),
                "auction_unmatched": _finite(sn.get("auction_unmatched")),
            })
        consec = [x for x in enriched_lu if x["limit_times"] >= 2]
        first = [x for x in enriched_lu if x["limit_times"] == 1]
        all_stats = _summarize_cohort(enriched_lu)
        consec_stats = _summarize_cohort(consec)
        first_stats = _summarize_cohort(first)
        lu_status = "complete" if all_stats["observed"] == all_stats["expected"] else ("partial" if all_stats["observed"] > 0 else "source_failed")
        prior_lu_block = {
            "status": lu_status,
            "previous_date": prev_day,
            "all": all_stats,
            "consecutive": consec_stats,
            "first_board": first_stats,
            "consecutive_rows": consec,
        }

    # 3. 我的自选池（持仓 + 关注池 + 手写锚点）定向体检 + 竞价机会精准交集
    pool_opps_by_code: dict[str, list[dict[str, Any]]] = {}
    pool_opp_status = "empty"
    if my_pool_map:
        opp_res = registry.call(
            "get_auction_opportunities",
            day,
            thscodes=sorted(my_pool_map.keys()),
            exclude_st=False,
            max_pages=5,
        )
        if opp_res.success and isinstance(opp_res.data, dict):
            pool_opp_status = "complete"
            for raw_it in opp_res.data.get("items") or []:
                row = _format_opp_row(raw_it)
                if row["code"]:
                    pool_opps_by_code.setdefault(row["code"], []).append(row)
        else:
            pool_opp_status = "source_failed"
            gaps.append(f"自选池竞价机会查询失败：{getattr(opp_res, 'error', 'unknown')}")

    pool_rows: list[dict[str, Any]] = []
    for code, meta in sorted(my_pool_map.items()):
        sn = snap_by_code.get(code) or {}
        opps = pool_opps_by_code.get(code) or []
        pct = _finite(sn.get("auction_pct"))
        if pct is None and opps:
            pct = opps[0].get("bid_pct")
        amt = _finite(sn.get("auction_amount"))
        amt_wan = round(amt / 1e4, 1) if amt is not None else (opps[0].get("bid_amount_wan") if opps else None)
        yest_ratio = _finite(sn.get("auction_yesterday_ratio_pct"))
        unmatched = _finite(sn.get("auction_unmatched"))
        name = meta["name"]
        if (not name or name == code) and sn.get("name"):
            name = str(sn["name"]).strip()
        if (not name or name == code) and opps and opps[0].get("name"):
            name = opps[0]["name"]
        signals = list(dict.fromkeys(o["warn_name"] for o in opps if o.get("warn_name")))
        highlighted = bool(signals) or (pct is not None and abs(pct) >= 3.0) or (yest_ratio is not None and yest_ratio >= 10.0)
        pool_rows.append({
            "code": code,
            "name": name,
            "roles": list(meta["roles"]),
            "is_holding": "持仓" in meta["roles"],
            "auction_price": _finite(sn.get("auction_price")),
            "auction_pct": pct,
            "auction_amount_wan": amt_wan,
            "auction_yesterday_ratio_pct": yest_ratio,
            "auction_unmatched": unmatched,
            "signals": signals,
            "highlighted": highlighted,
        })
    pool_rows.sort(
        key=lambda r: (
            not r["highlighted"],
            not r["is_holding"],
            -(abs(r["auction_pct"]) if r["auction_pct"] is not None else -1.0),
            r["code"],
        )
    )
    my_pool_block = {
        "status": "empty" if not my_pool_map else (
            "complete" if (pool_opp_status == "complete" and (not same_day or snap_meta["status"] == "complete"))
            else ("partial" if pool_opp_status == "complete" or snap_meta["status"] == "complete" else "source_failed")
        ),
        "total": len(pool_rows),
        "highlighted_count": sum(r["highlighted"] for r in pool_rows),
        "opportunity_status": pool_opp_status,
        "rows": pool_rows,
    }

    # 4. 全市场稀缺高信号异动精选
    rare_buckets: list[dict[str, Any]] = []
    rare_ok = 0
    for w_code, w_label, min_amt, compact_cap, full_cap in RARE_SIGNAL_SPECS:
        res = registry.call(
            "get_auction_opportunities",
            day,
            warn_types=[w_code],
            exclude_st=True,
            max_pages=3,
        )
        if not res.success or not isinstance(res.data, dict):
            rare_buckets.append({
                "warn_type": w_code,
                "label": w_label,
                "status": "source_failed",
                "raw_total": None,
                "min_amount_wan": round(min_amt / 1e4, 0),
                "items": [],
                "error": getattr(res, "error", None),
            })
            gaps.append(f"全市场稀缺信号[{w_label}]不可用")
            continue
        rare_ok += 1
        formatted = [_format_opp_row(it) for it in (res.data.get("items") or [])]
        qualified = [r for r in formatted if (r["bid_amount_yuan"] or 0.0) >= min_amt]
        qualified.sort(key=lambda r: -(r["bid_amount_yuan"] or 0.0))
        rare_buckets.append({
            "warn_type": w_code,
            "label": w_label,
            "status": "complete",
            "raw_total": res.data.get("total"),
            "min_amount_wan": round(min_amt / 1e4, 0),
            "compact_cap": compact_cap,
            "items": qualified[:full_cap],
        })
    rare_block = {
        "status": "complete" if rare_ok == len(RARE_SIGNAL_SPECS) else ("partial" if rare_ok > 0 else "source_failed"),
        "buckets": rare_buckets,
    }

    block_statuses = [benchmark["status"], my_pool_block["status"], rare_block["status"]]
    if same_day:
        block_statuses.append(prior_lu_block["status"])
    if all(s in ("complete", "empty") for s in block_statuses):
        overall = "complete"
    elif any(s in ("complete", "partial") for s in block_statuses):
        overall = "partial"
    else:
        overall = "source_failed"

    return {
        "schema": SCHEMA,
        "trade_date": day,
        "previous_date": prev_day,
        "mode": mode,
        "captured_at": get_now().astimezone(TZ).isoformat(),
        "status": overall,
        "snapshot_meta": snap_meta,
        "benchmark": benchmark,
        "prior_limit_up": prior_lu_block,
        "my_pool": my_pool_block,
        "rare_signals": rare_block,
        "gaps": gaps,
    }
