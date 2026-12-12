"""
个股分笔成交分析与本地归档服务（只读统计 + 可选本地报告归档）。

职责边界：
- 仅消费标准 `get_stock_ticks` payload（约 3 秒 Level-1 分笔成交），全部输出 `[事实]` 统计，
  不做买卖建议、不写 SQLite 业务表/关注池/交易计划、不触发任何推送或定时任务。
- 原子落盘至 `data/reports/stock-ticks/<YYYY-MM-DD>/<ts_code>.json` 与 `.md`，
  JSON 中保存完整原始分笔、汇总统计、来源元信息与 SHA256 收据。
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from providers.tencent_provider import (
    TENCENT_TICK_SOURCE,
    is_etf_ts_code,
    normalize_tencent_symbol,
    normalize_trade_date,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_ROOT = REPO_ROOT / "data" / "reports" / "stock-ticks"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SESSION_END = "15:00:59"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_SESSION_BUCKETS: tuple[tuple[str, str, str, str], ...] = (
    ("open_auction", "开盘集合竞价", "00:00:00", "09:29:59"),
    ("open_30m", "早盘前30分钟", "09:30:00", "09:59:59"),
    ("morning_rest", "上午中后段", "10:00:00", "11:30:59"),
    ("afternoon_main", "午后常规段", "13:00:00", "14:29:59"),
    ("tail_30m", "尾盘30分钟", "14:30:00", "15:00:59"),
)


def _round2(value: float) -> float:
    return round(float(value), 2)


def _pct(part: float, total: float) -> float | None:
    if total <= 0:
        return None
    return round(part / total * 100.0, 2)


def _classify_bucket(clock: str) -> str:
    for key, _label, start, end in _SESSION_BUCKETS:
        if start <= clock <= end:
            return key
    return "other"


def validate_summary_params(
    *,
    large_amount: float = 1_000_000.0,
    small_amount: float = 200_000.0,
    top_prices: int = 10,
    top_ticks: int = 10,
) -> None:
    """前置校验统计阈值参数，拦截 NaN/inf/越界输入。"""
    if (
        not math.isfinite(large_amount)
        or not math.isfinite(small_amount)
        or large_amount <= 0
        or small_amount < 0
        or small_amount >= large_amount
    ):
        raise ValueError("分档阈值非法：需满足有限数值 0 <= small_amount < large_amount")
    if not isinstance(top_prices, int) or isinstance(top_prices, bool) or top_prices < 1:
        raise ValueError("top_prices 必须为正整数")
    if not isinstance(top_ticks, int) or isinstance(top_ticks, bool) or top_ticks < 1:
        raise ValueError("top_ticks 必须为正整数")


def _new_period_bucket(key: str, label: str, start: str, end: str) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "start": start,
        "end": end,
        "count": 0,
        "amount": 0.0,
        "buy": 0.0,
        "sell": 0.0,
        "neutral": 0.0,
        "first_price": None,
        "last_price": None,
        "high_price": None,
        "low_price": None,
    }


def summarize_ticks(
    payload: dict[str, Any],
    *,
    large_amount: float = 1_000_000.0,
    small_amount: float = 200_000.0,
    top_prices: int = 10,
    top_ticks: int = 10,
) -> dict[str, Any]:
    """对单只标的的分笔明细做全 [事实] 统计汇总。"""
    validate_summary_params(
        large_amount=large_amount,
        small_amount=small_amount,
        top_prices=top_prices,
        top_ticks=top_ticks,
    )

    ticks: list[dict[str, Any]] = list(payload.get("ticks") or [])
    session_ticks = [t for t in ticks if str(t.get("time", "")) <= _SESSION_END]
    after_hours_ticks = [t for t in ticks if str(t.get("time", "")) > _SESSION_END]

    side_totals = {"B": 0.0, "S": 0.0, "M": 0.0}
    side_counts = {"B": 0, "S": 0, "M": 0}

    tier_stats: dict[str, dict[str, Any]] = {
        "large": {"label": f"大单(>={large_amount / 1e4:g}万)", "count": 0, "amount": 0.0, "buy": 0.0, "sell": 0.0, "neutral": 0.0},
        "medium": {"label": f"中单({small_amount / 1e4:g}~{large_amount / 1e4:g}万)", "count": 0, "amount": 0.0, "buy": 0.0, "sell": 0.0, "neutral": 0.0},
        "small": {"label": f"小单(<{small_amount / 1e4:g}万)", "count": 0, "amount": 0.0, "buy": 0.0, "sell": 0.0, "neutral": 0.0},
    }

    bucket_map: dict[str, dict[str, Any]] = {
        key: _new_period_bucket(key, label, start, end)
        for key, label, start, end in _SESSION_BUCKETS
    }
    other_bucket = _new_period_bucket("other", "其他时段", "11:31:00", "12:59:59")

    price_buckets: dict[float, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "volume": 0.0, "amount": 0.0, "buy": 0.0, "sell": 0.0, "neutral": 0.0}
    )

    session_total = 0.0
    for row in session_ticks:
        amt = float(row["amount"])
        vol = float(row["volume"])
        price = float(row["price"])
        side = str(row["side"])
        clock = str(row["time"])

        if side not in side_totals:
            raise ValueError(f"分笔记录存在非法买卖方向 side={side!r}（仅支持 B/S/M）")

        session_total += amt
        side_totals[side] += amt
        side_counts[side] += 1

        if amt >= large_amount:
            tier_key = "large"
        elif amt < small_amount:
            tier_key = "small"
        else:
            tier_key = "medium"
        tier = tier_stats[tier_key]
        tier["count"] += 1
        tier["amount"] += amt
        if side == "B":
            tier["buy"] += amt
        elif side == "S":
            tier["sell"] += amt
        else:
            tier["neutral"] += amt

        bkey = _classify_bucket(clock)
        b = bucket_map[bkey] if bkey in bucket_map else other_bucket
        b["count"] += 1
        b["amount"] += amt
        if side == "B":
            b["buy"] += amt
        elif side == "S":
            b["sell"] += amt
        else:
            b["neutral"] += amt
        if b["first_price"] is None:
            b["first_price"] = price
        b["last_price"] = price
        b["high_price"] = price if b["high_price"] is None else max(b["high_price"], price)
        b["low_price"] = price if b["low_price"] is None else min(b["low_price"], price)

        pb = price_buckets[price]
        pb["count"] += 1
        pb["volume"] += vol
        pb["amount"] += amt
        if side == "B":
            pb["buy"] += amt
        elif side == "S":
            pb["sell"] += amt
        else:
            pb["neutral"] += amt

    after_hours_total = sum(float(r["amount"]) for r in after_hours_ticks)

    tiers_out: dict[str, dict[str, Any]] = {}
    for key, item in tier_stats.items():
        tiers_out[key] = {
            "label": item["label"],
            "count": item["count"],
            "amount": _round2(item["amount"]),
            "share_pct": _pct(item["amount"], session_total),
            "buy": _round2(item["buy"]),
            "sell": _round2(item["sell"]),
            "neutral": _round2(item["neutral"]),
            "net_active": _round2(item["buy"] - item["sell"]),
        }

    ordered_buckets = [bucket_map[key] for key, *_ in _SESSION_BUCKETS]
    if other_bucket["count"] > 0:
        ordered_buckets.append(other_bucket)

    periods_out: list[dict[str, Any]] = []
    for b in ordered_buckets:
        first_p = b["first_price"]
        last_p = b["last_price"]
        pct_move = (
            round((last_p - first_p) / first_p * 100.0, 2)
            if first_p is not None and last_p is not None and first_p > 0
            else None
        )
        periods_out.append({
            "key": b["key"],
            "label": b["label"],
            "window": f"{b['start']}-{b['end']}",
            "count": b["count"],
            "amount": _round2(b["amount"]),
            "share_pct": _pct(b["amount"], session_total),
            "buy": _round2(b["buy"]),
            "sell": _round2(b["sell"]),
            "neutral": _round2(b["neutral"]),
            "net_active": _round2(b["buy"] - b["sell"]),
            "first_price": first_p,
            "last_price": last_p,
            "high_price": b["high_price"],
            "low_price": b["low_price"],
            "window_move_pct": pct_move,
        })

    price_profile_sorted = sorted(
        price_buckets.items(),
        key=lambda kv: (-kv[1]["amount"], -kv[1]["count"], kv[0]),
    )
    price_profile = [
        {
            "price": price,
            "count": info["count"],
            "volume": _round2(info["volume"]),
            "amount": _round2(info["amount"]),
            "share_pct": _pct(info["amount"], session_total),
            "buy": _round2(info["buy"]),
            "sell": _round2(info["sell"]),
            "net_active": _round2(info["buy"] - info["sell"]),
        }
        for price, info in price_profile_sorted[:top_prices]
    ]

    largest_ticks = [
        {
            "seq": r["seq"],
            "time": r["time"],
            "price": r["price"],
            "change": r["change"],
            "volume": r["volume"],
            "amount": _round2(r["amount"]),
            "side": r["side"],
        }
        for r in sorted(
            session_ticks,
            key=lambda r: (-float(r["amount"]), int(r["seq"])),
        )[:top_ticks]
    ]

    open_auction = [r for r in session_ticks if str(r["time"]) < "09:30:00"]
    close_auction = [r for r in session_ticks if str(r["time"]) >= "14:57:00"]
    prices = [float(r["price"]) for r in session_ticks]

    ts_code = str(payload.get("ts_code") or "")
    has_subcent = any(abs(round(p, 2) - p) > 1e-6 for p in prices)
    price_decimals = 3 if (is_etf_ts_code(ts_code) or has_subcent) else 2

    return {
        "ts_code": payload.get("ts_code"),
        "symbol": payload.get("symbol"),
        "trade_date": payload.get("trade_date"),
        "snapshot_clock": payload.get("snapshot_clock"),
        "snapshot_static": payload.get("snapshot_static"),
        "complete": payload.get("complete"),
        "complete_reason": payload.get("complete_reason", ""),
        "missing_seq": list(payload.get("missing_seq") or []),
        "granularity": payload.get("granularity", "level1_3s_bucket"),
        "is_level2": False,
        "price_decimals": price_decimals,
        "volume_note": payload.get("volume_note", ""),
        "thresholds": {
            "large_amount": large_amount,
            "small_amount": small_amount,
        },
        "overview": {
            "total_ticks": len(ticks),
            "session_ticks": len(session_ticks),
            "after_hours_ticks": len(after_hours_ticks),
            "session_amount": _round2(session_total),
            "snapshot_amount": payload.get("snapshot_amount"),
            "amount_diff": payload.get("amount_diff"),
            "after_hours_amount": _round2(after_hours_total),
            "snapshot_after_hours_amount": payload.get("snapshot_after_hours_amount"),
            "first_price": prices[0] if prices else None,
            "last_price": prices[-1] if prices else None,
            "high_price": max(prices) if prices else None,
            "low_price": min(prices) if prices else None,
            "open_auction_amount": _round2(sum(float(r["amount"]) for r in open_auction)),
            "open_auction_ticks": len(open_auction),
            "close_auction_amount": _round2(sum(float(r["amount"]) for r in close_auction)),
            "close_auction_ticks": len(close_auction),
        },
        "active_flow": {
            "buy_amount": _round2(side_totals["B"]),
            "sell_amount": _round2(side_totals["S"]),
            "neutral_amount": _round2(side_totals["M"]),
            "net_active": _round2(side_totals["B"] - side_totals["S"]),
            "buy_pct": _pct(side_totals["B"], session_total),
            "sell_pct": _pct(side_totals["S"], session_total),
            "neutral_pct": _pct(side_totals["M"], session_total),
            "buy_ticks": side_counts["B"],
            "sell_ticks": side_counts["S"],
            "neutral_ticks": side_counts["M"],
        },
        "size_tiers": tiers_out,
        "periods": periods_out,
        "poc_price": price_profile[0]["price"] if price_profile else None,
        "price_profile_top": price_profile,
        "largest_ticks": largest_ticks,
    }


def _fmt_wan(yuan: float | None) -> str:
    if yuan is None:
        return "—"
    if abs(yuan) >= 1e8:
        return f"{yuan / 1e8:.2f}亿"
    return f"{yuan / 1e4:.1f}万"


def _fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}%"


def _fmt_diff(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f} 元"


def _fmt_price(value: float | None, decimals: int) -> str:
    return "—" if value is None else f"{value:.{decimals}f}"


def _fmt_change(value: float | None, decimals: int) -> str:
    return "—" if value is None else f"{value:+.{decimals}f}"


def _describe_completeness(summary: dict[str, Any]) -> str:
    complete = summary.get("complete")
    missing_seq = summary.get("missing_seq") or []
    reason = str(summary.get("complete_reason") or "")
    static_snap = summary.get("snapshot_static")

    if complete is True:
        return "完整（连续竞价与盘后均已核对）"
    if complete is False:
        if missing_seq:
            return f"盘后存在缺号（missing_seq={missing_seq}）"
        return "盘后成交额对账超容差（可能末尾缺笔）"
    if reason == "session_verified_after_hours_unverified" or static_snap is True:
        return "连续竞价已核对（未做盘后核对：15:31前或无盘后定价字段）"
    return "盘中快照（尚未收盘，未做盘后核对）"


def render_ticks_markdown(summary: dict[str, Any]) -> str:
    """将单只标的分笔汇总渲染为简洁 Markdown（全 [事实]）。"""
    ov = summary["overview"]
    af = summary["active_flow"]
    decimals = int(summary.get("price_decimals") or (3 if is_etf_ts_code(str(summary.get("ts_code") or "")) else 2))
    complete_label = _describe_completeness(summary)

    lines = [
        f"# 分笔成交汇总：{summary['ts_code']}（{summary['trade_date']}）",
        "",
        f"> [事实] 来源：`{TENCENT_TICK_SOURCE}` · 约 3 秒 Level-1 分笔（非 Level-2 逐笔委托） · 完整性：{complete_label}",
    ]
    if summary.get("volume_note"):
        lines.append(f"> 口径提示：{summary['volume_note']}")
    lines.extend([
        "",
        "## 1. 总览",
        "",
        f"- 笔数：总计 **{ov['total_ticks']}** 笔（连续竞价 {ov['session_ticks']} 笔，盘后定价 {ov['after_hours_ticks']} 笔）",
        f"- 成交额：连续竞价 **{_fmt_wan(ov['session_amount'])}**（快照偏差 {_fmt_diff(ov.get('amount_diff'))}），盘后定价 **{_fmt_wan(ov['after_hours_amount'])}**",
        (
            f"- 价格区间：首笔 `{_fmt_price(ov['first_price'], decimals)}` / 末笔 `{_fmt_price(ov['last_price'], decimals)}` / "
            f"最高 `{_fmt_price(ov['high_price'], decimals)}` / 最低 `{_fmt_price(ov['low_price'], decimals)}`"
        ),
        (
            f"- 竞价与主买：开盘竞价 {_fmt_wan(ov['open_auction_amount'])}，收盘竞价 {_fmt_wan(ov['close_auction_amount'])}；"
            f"主买 {_fmt_wan(af['buy_amount'])}（{_fmt_pct(af['buy_pct'])}） / "
            f"主卖 {_fmt_wan(af['sell_amount'])}（{_fmt_pct(af['sell_pct'])}） / 净额 **{_fmt_wan(af['net_active'])}**"
        ),
        "",
        "## 2. 成交额分档（连续竞价）",
        "",
        "| 分档 | 笔数 | 成交额 | 占比 | 主动买(B) | 主动卖(S) | 主动净额(B-S) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for key in ("large", "medium", "small"):
        t = summary["size_tiers"][key]
        lines.append(
            f"| {t['label']} | {t['count']} | {_fmt_wan(t['amount'])} | {_fmt_pct(t['share_pct'])} | "
            f"{_fmt_wan(t['buy'])} | {_fmt_wan(t['sell'])} | {_fmt_wan(t['net_active'])} |"
        )

    lines.extend([
        "",
        "## 3. 分时段买卖结构",
        "",
        "| 时段 | 笔数 | 成交额 | 占比 | 主动买(B) | 主动卖(S) | 主动净额 | 区间涨跌 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for p in summary["periods"]:
        move = "—" if p["window_move_pct"] is None else f"{p['window_move_pct']:+.2f}%"
        lines.append(
            f"| {p['label']} | {p['count']} | {_fmt_wan(p['amount'])} | {_fmt_pct(p['share_pct'])} | "
            f"{_fmt_wan(p['buy'])} | {_fmt_wan(p['sell'])} | {_fmt_wan(p['net_active'])} | {move} |"
        )

    lines.extend([
        "",
        f"## 4. 精确分价表 Top {len(summary['price_profile_top'])}（POC: `{_fmt_price(summary['poc_price'], decimals)}`）",
        "",
        "| 成交价 | 笔数 | 成交额 | 占比 | 主动买(B) | 主动卖(S) | 净额 |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for row in summary["price_profile_top"]:
        lines.append(
            f"| {_fmt_price(row['price'], decimals)} | {row['count']} | {_fmt_wan(row['amount'])} | {_fmt_pct(row['share_pct'])} | "
            f"{_fmt_wan(row['buy'])} | {_fmt_wan(row['sell'])} | {_fmt_wan(row['net_active'])} |"
        )

    lines.extend([
        "",
        f"## 5. 最大单笔 Top {len(summary['largest_ticks'])}",
        "",
        "| 时间 | 成交价 | 方向 | 成交量(手) | 成交额 | 较上笔 |",
        "|---|---:|---|---:|---:|---:|",
    ])
    for row in summary["largest_ticks"]:
        lines.append(
            f"| {row['time']} | {_fmt_price(row['price'], decimals)} | {row['side']} | {row['volume']:.0f} | "
            f"{_fmt_wan(row['amount'])} | {_fmt_change(row['change'], decimals)} |"
        )

    return "\n".join(lines) + "\n"


def _resolve_archive_paths(
    archive_root: Path,
    trade_date: str,
    stock_code: str,
) -> tuple[str, str, Path, Path]:
    """严格校验日期与代码，返回位于 archive_root 内的安全 JSON/MD 路径。"""
    norm_date = normalize_trade_date(trade_date)
    if not norm_date:
        raise ValueError("trade_date 不能为空")
    ts_code, _ = normalize_tencent_symbol(stock_code)

    root_resolved = Path(archive_root).resolve()
    day_dir = (root_resolved / norm_date).resolve()
    json_path = (day_dir / f"{ts_code}.json").resolve()
    md_path = (day_dir / f"{ts_code}.md").resolve()

    # 强制断言解析后的绝对路径仍在 archive_root 内部，防止路径穿越
    json_path.relative_to(root_resolved)
    md_path.relative_to(root_resolved)
    return norm_date, ts_code, json_path, md_path


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fp:
            tmp_path = Path(fp.name)
            fp.write(content)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def archive_stock_ticks(
    payload: dict[str, Any],
    summary: dict[str, Any],
    *,
    input_by: str,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """原子归档单只标的分笔明细（JSON + Markdown 摘要）并返回收据。"""
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("归档写入必须提供非空 --input-by")

    raw_date = str(payload.get("trade_date") or "").strip()
    raw_code = str(payload.get("ts_code") or "").strip()
    if not raw_date or not raw_code:
        raise ValueError("payload 缺少 trade_date 或 ts_code，拒绝归档")

    trade_date, ts_code, json_path, md_path = _resolve_archive_paths(
        Path(archive_root), raw_date, raw_code
    )

    ticks = payload.get("ticks")
    if not isinstance(ticks, list):
        raise ValueError("payload.ticks 必须为列表")

    ticks_bytes = json.dumps(ticks, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ticks_sha256 = hashlib.sha256(ticks_bytes).hexdigest()

    envelope = {
        "schema_version": "stock-ticks-v1",
        "source": TENCENT_TICK_SOURCE,
        "archived_at": datetime.now(_SHANGHAI).isoformat(),
        "input_by": actor,
        "ticks_sha256": ticks_sha256,
        "payload": payload,
        "summary": summary,
    }
    md_content = render_ticks_markdown(summary)
    json_content = json.dumps(envelope, ensure_ascii=False, indent=2)

    # 先写 Markdown，再原子落 JSON 完成收据（保证 JSON 存在即归档完整）
    _atomic_write_text(md_path, md_content)
    _atomic_write_text(json_path, json_content)

    return {
        "ts_code": ts_code,
        "trade_date": trade_date,
        "input_by": actor,
        "ticks_sha256": ticks_sha256,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }


def load_archived_stock_ticks(
    stock_code: str,
    trade_date: str,
    *,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    """只读读取本地已归档的分笔信封，并强制核验结构与 ticks_sha256。"""
    _norm_date, _ts_code, json_path, _md_path = _resolve_archive_paths(
        Path(archive_root), trade_date, stock_code
    )
    if not json_path.exists():
        raise FileNotFoundError(f"未找到本地分笔归档: {json_path}")

    envelope = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(envelope, dict):
        raise RuntimeError(f"本地分笔归档根节点非对象，结构损坏: {json_path}")

    payload = envelope.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("ticks"), list):
        raise RuntimeError(f"本地分笔归档结构损坏: {json_path}")

    expected_sha = envelope.get("ticks_sha256")
    if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
        raise RuntimeError(f"本地分笔归档缺少有效 ticks_sha256，拒绝读取: {json_path}")

    actual_sha = hashlib.sha256(
        json.dumps(payload["ticks"], ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if not hmac.compare_digest(expected_sha, actual_sha):
        raise RuntimeError(f"本地分笔归档 SHA256 校验失败: {json_path}")

    return envelope
