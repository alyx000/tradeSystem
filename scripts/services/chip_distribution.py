"""
本地筹码分布（CYQ）业务编排、ASCII 可视化与归档服务。

数据与口径规范：
- 行情复用 `TushareProvider` 日线 + 复权因子 + `daily_basic`（默认自由流通换手率 `turnover_rate_f`，可切换总流通 `turnover_rate`）；
- 强制经 `utils.qfq.apply_qfq` 前复权，因子缺失或对不齐直接 fail-closed，绝不退回未复权价硬算；
- 纯 `[事实]` 推演，不写 SQLite 业务表/关注池/计划层，不新增调度或推送。
"""
from __future__ import annotations

from datetime import date as dt_date, datetime, timedelta
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pandas as pd

from providers.eastmoney_provider import _norm_a_code
from providers.tencent_provider import normalize_trade_date
from utils.cyq import compute_cyq
from utils.qfq import DEFAULT_PRICE_KEYS, apply_qfq

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_ROOT = REPO_ROOT / "data" / "reports" / "chip-distribution"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def normalize_cyq_ts_code(raw_code: str) -> str:
    """规范 A 股代码为 `XXXXXX.SH/SZ/BJ`，拦截跨所错配与非 A 股号段。"""
    _digits, ts_code = _norm_a_code(raw_code)
    return ts_code


def _norm_yyyymmdd(d: str) -> str:
    return d.replace("-", "")


def _fmt_iso_date(d: str) -> str:
    s = str(d or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def fetch_stock_cyq_bars(
    tushare_provider: Any,
    ts_code: str,
    *,
    end_date: str,
    lookback_calendar_days: int = 240,
    turnover_mode: str = "free",
    conflict_verifier: Callable | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """从 Tushare 拉取区间日线 + 复权因子 + 换手率并做严格前复权。"""
    if turnover_mode not in ("free", "total"):
        raise ValueError("turnover_mode 仅支持 'free'（自由流通换手率）或 'total'（总流通换手率）")
    if lookback_calendar_days < 30 or lookback_calendar_days > 1500:
        raise ValueError("lookback_calendar_days 必须在 30..1500 之间")

    end_iso = normalize_trade_date(end_date)
    if not end_iso:
        raise ValueError("end_date 不能为空")
    start_iso = (dt_date.fromisoformat(end_iso) - timedelta(days=lookback_calendar_days)).isoformat()
    start_ymd = _norm_yyyymmdd(start_iso)
    end_ymd = _norm_yyyymmdd(end_iso)

    # 1) 区间日线
    daily_res = tushare_provider.get_stock_daily_range(ts_code, start_ymd, end_ymd)
    if not daily_res.success or not daily_res.data:
        raise RuntimeError(f"获取 {ts_code} 区间日线失败: {daily_res.error or '空结果'}")
    raw_bars = [
        {
            "trade_date": _fmt_iso_date(r.get("trade_date")),
            "high": r.get("high"),
            "low": r.get("low"),
            "close": r.get("close"),
        }
        for r in daily_res.data
        if r.get("trade_date")
    ]
    raw_bars.sort(key=lambda r: r["trade_date"])
    if not raw_bars:
        raise RuntimeError(f"{ts_code} 区间日线为空")

    # 2) 区间复权因子（严格前复权，缺因子直接 fail-closed）
    adj_res = tushare_provider.get_stock_adj_factor_range(ts_code, start_ymd, end_ymd)
    verification = None
    factor_rows = adj_res.data
    if not adj_res.success or not factor_rows:
        message = f"获取 {ts_code} 复权因子失败（拒绝退回未复权）: {adj_res.error or '空结果'}"
        if not conflict_verifier or adj_res.success or not (adj_res.error or "").startswith("adj_factor 同日记录冲突:"):
            raise RuntimeError(message)
        try:
            factor_rows, verification = conflict_verifier(
                tushare_provider, ts_code, start_iso, end_iso, daily_res.data, adj_res.error,
            )
        except Exception as exc:
            reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            raise RuntimeError(f"{message}；历史价格复核未通过（{reason}）") from exc
    factors = [
        {"trade_date": _fmt_iso_date(f.get("trade_date")), "adj_factor": f.get("adj_factor")}
        for f in factor_rows if f.get("trade_date")
    ]
    qfq_bars = apply_qfq(raw_bars, factors, keys=DEFAULT_PRICE_KEYS)
    if qfq_bars is None:
        raise RuntimeError(f"{ts_code} 复权因子缺失或与日线对不齐，拒绝退回未复权价硬算")

    # 3) 区间换手率（Tushare pro.daily_basic 按单票区间拉取）
    pro = getattr(tushare_provider, "pro", None)
    if pro is None:
        raise RuntimeError("TushareProvider 未初始化 pro 客户端，无法拉取区间换手率")
    try:
        df_basic = pro.daily_basic(
            ts_code=ts_code,
            start_date=start_ymd,
            end_date=end_ymd,
            fields="ts_code,trade_date,turnover_rate,turnover_rate_f",
        )
    except Exception as exc:
        raise RuntimeError(f"获取 {ts_code} daily_basic 换手率失败: {type(exc).__name__}: {exc}") from exc
    if df_basic is None or df_basic.empty:
        raise RuntimeError(f"获取 {ts_code} daily_basic 换手率为空")

    def _safe_turn(val: Any) -> float | None:
        if val is None or pd.isna(val):
            return None
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        return f if (math.isfinite(f) and f >= 0) else None

    turn_field = "turnover_rate_f" if turnover_mode == "free" else "turnover_rate"
    turn_map: dict[str, float | None] = {}
    fallback_total_days = 0
    for row in df_basic.to_dict(orient="records"):
        td = _fmt_iso_date(row.get("trade_date"))
        if verification and (row.get("ts_code") != ts_code or td in turn_map):
            raise RuntimeError(f"{ts_code} 历史复核换手率证券不符或重复")
        val = _safe_turn(row.get(turn_field))
        if val is None and turnover_mode == "free":
            alt = _safe_turn(row.get("turnover_rate"))
            if alt is not None:
                val = alt
                fallback_total_days += 1
        turn_map[td] = val

    if verification and (turn_map.keys() != {bar["trade_date"] for bar in qfq_bars}
                         or None in turn_map.values()):
        raise RuntimeError(f"{ts_code} 历史复核换手率与开放日不符")
    latest_trade_date = qfq_bars[-1]["trade_date"]
    if turn_map.get(latest_trade_date) is None:
        raise RuntimeError(
            f"{ts_code} 最新交易日 {latest_trade_date} 缺失换手率，拒绝静默回退到旧交易日"
        )

    merged: list[dict[str, Any]] = []
    missing_turn_days = 0
    for bar in qfq_bars:
        td = bar["trade_date"]
        turn = turn_map.get(td)
        if turn is None:
            missing_turn_days += 1
            continue
        merged.append({**bar, "turnover_rate": turn})

    meta = {
        "ts_code": ts_code,
        "requested_start": start_iso,
        "requested_end": end_iso,
        "turnover_mode": turnover_mode,
        "turnover_field": turn_field,
        "fallback_total_days": fallback_total_days,
        "missing_turnover_days": missing_turn_days,
    }
    if verification:
        meta["factor_verification"] = verification
    return merged, meta


def calculate_stock_cyq(
    tushare_provider: Any,
    stock_code: str,
    *,
    end_date: str,
    lookback_calendar_days: int = 240,
    turnover_mode: str = "free",
    decay: float = 1.0,
    grid_size: int = 300,
) -> dict[str, Any]:
    """端到端计算单只股票前复权本地筹码分布。"""
    ts_code = normalize_cyq_ts_code(stock_code)
    bars, meta = fetch_stock_cyq_bars(
        tushare_provider,
        ts_code,
        end_date=end_date,
        lookback_calendar_days=lookback_calendar_days,
        turnover_mode=turnover_mode,
    )
    cyq = compute_cyq(bars, grid_size=grid_size, decay=decay)
    return {
        "ts_code": ts_code,
        "meta": meta,
        "cyq": cyq,
    }


def render_cyq_ascii_histogram(cyq: dict[str, Any], *, bar_width: int = 28) -> str:
    """将筹码分布渲染为直观的终端横向字符峰图（高价在上，低价在下）。"""
    bins = list(cyq.get("histogram") or [])
    if not bins:
        return "（无直方图数据）"
    max_w = max((float(b["weight_pct"]) for b in bins), default=0.0)
    price = float(cyq["price"])
    peak = float(cyq["peak_price"])

    # 裁剪首尾权重为 0 且不含现价/筹码峰的冗余空档，让峰图更紧凑
    first_idx = 0
    while first_idx < len(bins) - 1:
        b = bins[first_idx]
        if float(b["weight_pct"]) > 0 or (b["low"] <= price <= b["high"]) or (b["low"] <= peak <= b["high"]):
            break
        first_idx += 1
    last_idx = len(bins) - 1
    while last_idx > first_idx:
        b = bins[last_idx]
        if float(b["weight_pct"]) > 0 or (b["low"] <= price <= b["high"]) or (b["low"] <= peak <= b["high"]):
            break
        last_idx -= 1
    visible_bins = bins[first_idx : last_idx + 1]

    lines: list[str] = []
    for b in reversed(visible_bins):
        w = float(b["weight_pct"])
        length = int(round((w / max_w) * bar_width)) if max_w > 0 else 0
        glyph = "█" if b["is_profit"] else "░"
        bar = glyph * length
        marker = ""
        if b["low"] <= price <= b["high"]:
            marker += " ◀现价"
        if b["low"] <= peak <= b["high"]:
            marker += " ★筹码峰"
        lines.append(f"{b['mid']:8.2f} | {bar:<{bar_width}} {w:5.1f}%{marker}")
    return "\n".join(lines)


def render_cyq_markdown(items: list[dict[str, Any]], *, show_histogram: bool = True) -> str:
    """渲染单只或多只股票的筹码分布对比 Markdown（全 [事实]）。"""
    if not items:
        return "# 本地筹码分布（CYQ）\n\n无有效结果。\n"

    as_of_dates = sorted({str(it["cyq"]["as_of_date"]) for it in items})
    title_date = as_of_dates[0] if len(as_of_dates) == 1 else f"{as_of_dates[0]}~{as_of_dates[-1]}"
    lines = [
        f"# 本地筹码分布（CYQ · 截至 {title_date}）",
        "",
        "> [事实] 口径：前复权日线（`utils.qfq`）+ Tushare 换手率本地三角分布推演（`utils.cyq`）；`█`=获利盘，`░`=套牢盘。不构成买卖建议。",
        "",
        "## 1. 核心指标对比",
        "",
        "| 代码 | 截止日 | 现价 | 获利比例 | 平均成本(偏离) | 主筹码峰(偏离) | 90%成本区间(集中度) | 70%集中度 | 窗口累计换手 | 换手口径 |",
        "|---|---|---:|---:|---:|---:|---|---:|---:|---|",
    ]
    for it in items:
        c = it["cyq"]
        m = it["meta"]
        turn_lbl = "自由流通" if m["turnover_mode"] == "free" else "总流通"
        if m.get("fallback_total_days", 0) > 0:
            turn_lbl += f"(含{m['fallback_total_days']}日回退总流通)"
        warn = " ⚠️<100%" if c["window_turnover_warning"] else ""
        c90_pct = f"{c['concentration_90_pct']:.1f}%" if c.get("concentration_90_pct") is not None else "—"
        c90 = f"{c['cost_90_low']:.2f}~{c['cost_90_high']:.2f} ({c90_pct})"
        c70 = f"{c['concentration_70_pct']:.1f}%" if c.get("concentration_70_pct") is not None else "—"
        avg_s = f"{c['avg_cost']:.2f} ({c['cost_diff_pct']:+.1f}%)" if c.get("cost_diff_pct") is not None else f"{c['avg_cost']:.2f}"
        pk_s = f"{c['peak_price']:.2f} ({c['peak_diff_pct']:+.1f}%)" if c.get("peak_diff_pct") is not None else f"{c['peak_price']:.2f}"
        lines.append(
            f"| `{it['ts_code']}` | {c['as_of_date']} | {c['price']:.2f} | **{c['profit_ratio_pct']:.1f}%** | "
            f"{avg_s} | {pk_s} | {c90} | {c70} | {c['cumulative_turnover_pct']:.0f}%{warn} | {turn_lbl} |"
        )

    if show_histogram:
        for it in items:
            c = it["cyq"]
            m = it["meta"]
            lines.extend([
                "",
                f"## 筹码峰分布：`{it['ts_code']}`（{c['start_date']} ~ {c['as_of_date']} · {c['valid_days']} 交易日）",
                "",
                "```text",
                render_cyq_ascii_histogram(c),
                "```",
            ])
            if c["window_turnover_warning"]:
                lines.append(
                    f"> ⚠️ 窗口累计换手仅 {c['cumulative_turnover_pct']:.1f}%（<100%），结果受期初筹码假设影响较大，建议调大 `--days`。"
                )
            if m.get("missing_turnover_days", 0) > 0:
                lines.append(f"> ⚠️ 历史窗口中有 {m['missing_turnover_days']} 个交易日缺失换手率，已跳过。")
            if m.get("fallback_total_days", 0) > 0:
                lines.append(f"> ℹ️ 其中 {m['fallback_total_days']} 个交易日缺少自由流通换手率，已回退总流通换手率。")

    return "\n".join(lines) + "\n"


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


def _resolve_cyq_paths(archive_root: Path, as_of_date: str, stock_code: str) -> tuple[str, str, Path, Path]:
    norm_date = normalize_trade_date(as_of_date)
    if not norm_date:
        raise ValueError("as_of_date 不能为空")
    ts_code = normalize_cyq_ts_code(stock_code)
    root = Path(archive_root).resolve()
    json_path = (root / norm_date / f"{ts_code}.json").resolve()
    md_path = (root / norm_date / f"{ts_code}.md").resolve()
    json_path.relative_to(root)
    md_path.relative_to(root)
    return norm_date, ts_code, json_path, md_path


def archive_stock_cyq(
    item: dict[str, Any],
    *,
    input_by: str,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("归档写入必须提供非空 --input-by")
    norm_date, ts_code, json_path, md_path = _resolve_cyq_paths(
        Path(archive_root), str(item["cyq"]["as_of_date"]), str(item["ts_code"])
    )
    content_sha256 = hashlib.sha256(
        json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    envelope = {
        "schema_version": "chip-distribution-v1",
        "archived_at": datetime.now(_SHANGHAI).isoformat(),
        "input_by": actor,
        "content_sha256": content_sha256,
        "item": item,
    }
    _atomic_write_text(md_path, render_cyq_markdown([item]))
    _atomic_write_text(json_path, json.dumps(envelope, ensure_ascii=False, indent=2))
    return {
        "ts_code": ts_code,
        "as_of_date": norm_date,
        "input_by": actor,
        "content_sha256": content_sha256,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }


def load_archived_stock_cyq(
    stock_code: str,
    as_of_date: str,
    *,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    _norm_date, _ts_code, json_path, _md_path = _resolve_cyq_paths(
        Path(archive_root), as_of_date, stock_code
    )
    if not json_path.exists():
        raise FileNotFoundError(f"未找到筹码分布本地归档: {json_path}")
    envelope = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(envelope, dict) or not isinstance(envelope.get("item"), dict):
        raise RuntimeError(f"筹码分布归档结构损坏: {json_path}")
    expected = envelope.get("content_sha256")
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        raise RuntimeError(f"筹码分布归档缺少有效 content_sha256: {json_path}")
    actual = hashlib.sha256(
        json.dumps(envelope["item"], ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if not hmac.compare_digest(expected, actual):
        raise RuntimeError(f"筹码分布归档 SHA256 校验失败: {json_path}")
    return envelope
