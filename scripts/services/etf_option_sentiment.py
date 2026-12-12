"""
ETF 期权情绪监控服务（ATM 隐含波动率 IV / 期限结构 / 25-Delta 偏度 / PCR / 最大痛点）。

边界约束：
- 仅消费 `SinaProvider.get_etf_option_chain` 的标准实时/盘后合约链，全部指标标 `[事实]`；
- 不写 SQLite 业务表、不改定时调度、不推送、不输出买卖建议；
- 原子归档至 `data/reports/etf-options/<YYYY-MM-DD>/snapshot.json` 与 `.md`，强制校验 SHA256 与路径安全。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from providers.tencent_provider import normalize_trade_date

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_ROOT = REPO_ROOT / "data" / "reports" / "etf-options"
DEFAULT_UNDERLYINGS = ("510050.SH", "510300.SH", "510500.SH", "588000.SH")
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _round4(v: float | None) -> float | None:
    return None if v is None else round(float(v), 4)


def _round2(v: float | None) -> float | None:
    return None if v is None else round(float(v), 2)


def _select_standard_first(contracts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    std = [c for c in contracts if not c.get("is_adjusted")]
    return std if std else contracts


def _pick_atm_iv(contracts: list[dict[str, Any]], spot_price: float) -> dict[str, Any]:
    """选取行权价最接近现货价的标准认购/认沽合约计算平值 IV。"""
    pool = _select_standard_first(
        [c for c in contracts if c.get("strike") is not None and (c.get("iv") or 0) > 0]
    )
    calls = [c for c in pool if c.get("option_type") == "call"]
    puts = [c for c in pool if c.get("option_type") == "put"]

    best_call = min(calls, key=lambda c: (abs(c["strike"] - spot_price), -c.get("open_interest", 0.0))) if calls else None
    best_put = min(puts, key=lambda c: (abs(c["strike"] - spot_price), -c.get("open_interest", 0.0))) if puts else None

    call_iv = best_call["iv"] if best_call else None
    put_iv = best_put["iv"] if best_put else None
    valid_ivs = [v for v in (call_iv, put_iv) if v is not None and v > 0]
    atm_iv = sum(valid_ivs) / len(valid_ivs) if valid_ivs else None

    return {
        "atm_strike_call": best_call["strike"] if best_call else None,
        "atm_strike_put": best_put["strike"] if best_put else None,
        "atm_call_iv_pct": _round2(call_iv * 100.0) if call_iv is not None else None,
        "atm_put_iv_pct": _round2(put_iv * 100.0) if put_iv is not None else None,
        "atm_iv_pct": _round2(atm_iv * 100.0) if atm_iv is not None else None,
    }


def _pick_25d_skew(contracts: list[dict[str, Any]]) -> dict[str, Any]:
    """计算 25-Delta 偏度 = IV(25d Put) - IV(25d Call)（百分点）。"""
    pool = _select_standard_first(
        [c for c in contracts if c.get("delta") is not None and (c.get("iv") or 0) > 0]
    )
    otm_calls = [c for c in pool if c.get("option_type") == "call" and 0.05 <= c["delta"] <= 0.45]
    otm_puts = [c for c in pool if c.get("option_type") == "put" and -0.45 <= c["delta"] <= -0.05]

    c25 = min(otm_calls, key=lambda c: abs(c["delta"] - 0.25)) if otm_calls else None
    p25 = min(otm_puts, key=lambda c: abs(c["delta"] - (-0.25))) if otm_puts else None

    c_iv = c25["iv"] * 100.0 if c25 else None
    p_iv = p25["iv"] * 100.0 if p25 else None
    skew = (p_iv - c_iv) if (p_iv is not None and c_iv is not None) else None
    return {
        "call_25d_strike": c25["strike"] if c25 else None,
        "call_25d_delta": _round4(c25["delta"]) if c25 else None,
        "call_25d_iv_pct": _round2(c_iv),
        "put_25d_strike": p25["strike"] if p25 else None,
        "put_25d_delta": _round4(p25["delta"]) if p25 else None,
        "put_25d_iv_pct": _round2(p_iv),
        "skew_25d_pp": _round2(skew),
    }


def _compute_max_pain(contracts: list[dict[str, Any]]) -> float | None:
    """计算近月标准合约的最大痛点（到期时卖方理论最小赔付行权价）。零持仓返回 None。"""
    pool = _select_standard_first([c for c in contracts if c.get("strike") is not None])
    if not any(float(c.get("open_interest") or 0.0) > 0 for c in pool):
        return None
    strikes = sorted({float(c["strike"]) for c in pool})
    if not strikes:
        return None
    best_strike = None
    best_payout = None
    for s in strikes:
        payout = 0.0
        for c in pool:
            oi = float(c.get("open_interest") or 0.0)
            k = float(c["strike"])
            if oi <= 0:
                continue
            if c.get("option_type") == "call" and s > k:
                payout += (s - k) * oi
            elif c.get("option_type") == "put" and s < k:
                payout += (k - s) * oi
        if best_payout is None or payout < best_payout:
            best_payout = payout
            best_strike = s
    return best_strike


def _compute_pcr(contracts: list[dict[str, Any]]) -> dict[str, Any]:
    call_vol = sum(float(c.get("volume") or 0.0) for c in contracts if c.get("option_type") == "call")
    put_vol = sum(float(c.get("volume") or 0.0) for c in contracts if c.get("option_type") == "put")
    call_oi = sum(float(c.get("open_interest") or 0.0) for c in contracts if c.get("option_type") == "call")
    put_oi = sum(float(c.get("open_interest") or 0.0) for c in contracts if c.get("option_type") == "put")
    return {
        "call_volume": int(round(call_vol)),
        "put_volume": int(round(put_vol)),
        "volume_pcr": _round4(put_vol / call_vol) if call_vol > 0 else None,
        "call_oi": int(round(call_oi)),
        "put_oi": int(round(put_oi)),
        "oi_pcr": _round4(put_oi / call_oi) if call_oi > 0 else None,
    }


def analyze_option_chain(chain: dict[str, Any]) -> dict[str, Any]:
    """计算单只宽基 ETF 的期权情绪全套事实指标。"""
    spot = float(chain["spot_price"])
    months = list(chain.get("months") or [])
    if not months:
        raise ValueError(f"{chain.get('underlying')} 期权链缺少月份数据")

    near = months[0]
    near_contracts = list(near.get("contracts") or [])
    near_atm = _pick_atm_iv(near_contracts, spot)
    near_skew = _pick_25d_skew(near_contracts)
    near_pcr = _compute_pcr(near_contracts)
    max_pain = _compute_max_pain(near_contracts)

    next_month_code = None
    next_atm_iv_pct = None
    term_spread_pp = None
    if len(months) >= 2:
        nxt = months[1]
        next_month_code = nxt.get("month")
        nxt_atm = _pick_atm_iv(list(nxt.get("contracts") or []), spot)
        next_atm_iv_pct = nxt_atm["atm_iv_pct"]
        if near_atm["atm_iv_pct"] is not None and next_atm_iv_pct is not None:
            term_spread_pp = _round2(near_atm["atm_iv_pct"] - next_atm_iv_pct)

    all_contracts = [c for m in months for c in (m.get("contracts") or [])]
    all_pcr = _compute_pcr(all_contracts)

    return {
        "underlying": chain["underlying"],
        "underlying_name": chain["underlying_name"],
        "spot_date": chain.get("spot_date"),
        "spot_time": chain.get("spot_time"),
        "latest_option_time": chain.get("latest_option_time"),
        "spot_price": spot,
        "spot_pct": chain.get("spot_pct"),
        "near_month": near.get("month"),
        "next_month": next_month_code,
        "near_contract_count": len(near_contracts),
        "near_atm": near_atm,
        "next_atm_iv_pct": next_atm_iv_pct,
        "term_spread_pp": term_spread_pp,
        "skew": near_skew,
        "near_pcr": near_pcr,
        "all_months_pcr": all_pcr,
        "max_pain": max_pain,
        "max_pain_diff_pct": _round2((max_pain - spot) / spot * 100.0) if max_pain and spot > 0 else None,
    }


def _fmt(v: Any, suffix: str = "", signed: bool = False) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:+.2f}{suffix}" if signed else f"{v:.2f}{suffix}"
    return f"{v}{suffix}"


def render_option_snapshot_markdown(report: dict[str, Any]) -> str:
    """渲染多品种 ETF 期权情绪快照 Markdown（全 [事实]）。"""
    as_of = report.get("as_of_date") or "未知"
    items = report.get("items") or []
    errors = report.get("errors") or []

    lines = [
        f"# ETF 期权情绪快照（{as_of}）",
        "",
        "> [事实] 来源：`sina:etf_option_chain`（上交所宽基 ETF 期权 T 型报价 + 交易所预算希腊字母/IV）。仅作衍生品情绪与波动率观测，不构成买卖建议。",
        "",
        "## 1. 核心指标总览（近月标准合约）",
        "",
        "| 品种 | 现货价(涨跌) | 近月 | 平值IV | 次月IV | 期限差(近-次) | 25D偏度(Put-Call) | 成交PCR | 持仓PCR | 最大痛点(距现价) |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for it in items:
        spot_str = f"{it['spot_price']:.3f} ({_fmt(it.get('spot_pct'), '%', signed=True)})"
        atm_iv = _fmt(it["near_atm"]["atm_iv_pct"], "%")
        next_iv = _fmt(it.get("next_atm_iv_pct"), "%")
        spread = _fmt(it.get("term_spread_pp"), "pp", signed=True)
        skew = _fmt(it["skew"]["skew_25d_pp"], "pp", signed=True)
        vpcr = "—" if it["near_pcr"]["volume_pcr"] is None else f"{it['near_pcr']['volume_pcr']:.2f}"
        opcr = "—" if it["near_pcr"]["oi_pcr"] is None else f"{it['near_pcr']['oi_pcr']:.2f}"
        mp = "—" if it.get("max_pain") is None else f"{it['max_pain']:.3f} ({_fmt(it.get('max_pain_diff_pct'), '%', signed=True)})"
        lines.append(
            f"| {it['underlying_name']} `{it['underlying']}` | {spot_str} | {it['near_month']} | "
            f"{atm_iv} | {next_iv} | {spread} | {skew} | {vpcr} | {opcr} | {mp} |"
        )

    lines.extend([
        "",
        "## 2. 成交与持仓明细（近月）",
        "",
        "| 品种 | 认购成交量(张) | 认沽成交量(张) | 认购持仓(张) | 认沽持仓(张) | 平值Call IV / Put IV | 最新期权时间 |",
        "|---|---:|---:|---:|---:|---|---|",
    ])
    for it in items:
        p = it["near_pcr"]
        a = it["near_atm"]
        iv_pair = f"{_fmt(a['atm_call_iv_pct'], '%')} / {_fmt(a['atm_put_iv_pct'], '%')}"
        lines.append(
            f"| {it['underlying_name']} | {p['call_volume']:,} | {p['put_volume']:,} | "
            f"{p['call_oi']:,} | {p['put_oi']:,} | {iv_pair} | {it.get('latest_option_time') or '—'} |"
        )

    if errors:
        lines.extend(["", "## 3. 采集缺口", ""])
        for err in errors:
            lines.append(f"- `{err['underlying']}`: {err['error']}")

    lines.extend([
        "",
        "## 口径说明",
        "- **平值 IV**：取近月非调整标准合约中最贴近现货价的 Call/Put IV 均值（反映市场对短期波动的隐含定价）。",
        "- **期限差（近月 - 次月）**：正值代表近月波动率溢价高于次月（常见于急跌恐慌或临近重大事件）。",
        "- **25D 偏度（Put IV - Call IV）**：正值越大代表虚值认沽更贵（防暴跌对冲需求强）；负值代表虚值认购更贵（追涨情绪强）。",
        "- **PCR（Put/Call Ratio）**：认沽与认购之比；成交 PCR 偏短线当日情绪，持仓 PCR 偏存量仓位结构。",
    ])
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


def _resolve_snapshot_paths(archive_root: Path, as_of_date: str) -> tuple[str, Path, Path]:
    norm_date = normalize_trade_date(as_of_date)
    if not norm_date:
        raise ValueError("as_of_date 不能为空")
    root = Path(archive_root).resolve()
    json_path = (root / norm_date / "snapshot.json").resolve()
    md_path = (root / norm_date / "snapshot.md").resolve()
    json_path.relative_to(root)
    md_path.relative_to(root)
    return norm_date, json_path, md_path


def archive_option_snapshot(
    report: dict[str, Any],
    *,
    input_by: str,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    actor = str(input_by or "").strip()
    if not actor:
        raise ValueError("归档写入必须提供非空 --input-by")
    as_of_date = str(report.get("as_of_date") or "").strip()
    norm_date, json_path, md_path = _resolve_snapshot_paths(Path(archive_root), as_of_date)

    content_sha256 = hashlib.sha256(
        json.dumps(report, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    envelope = {
        "schema_version": "etf-options-v1",
        "archived_at": datetime.now(_SHANGHAI).isoformat(),
        "input_by": actor,
        "content_sha256": content_sha256,
        "report": report,
    }
    _atomic_write_text(md_path, render_option_snapshot_markdown(report))
    _atomic_write_text(json_path, json.dumps(envelope, ensure_ascii=False, indent=2))
    return {
        "as_of_date": norm_date,
        "input_by": actor,
        "content_sha256": content_sha256,
        "json_path": str(json_path),
        "markdown_path": str(md_path),
    }


def load_archived_option_snapshot(
    as_of_date: str,
    *,
    archive_root: Path = DEFAULT_ARCHIVE_ROOT,
) -> dict[str, Any]:
    _norm_date, json_path, _md_path = _resolve_snapshot_paths(Path(archive_root), as_of_date)
    if not json_path.exists():
        raise FileNotFoundError(f"未找到 ETF 期权本地归档: {json_path}")
    envelope = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(envelope, dict) or not isinstance(envelope.get("report"), dict):
        raise RuntimeError(f"ETF 期权归档结构损坏: {json_path}")
    expected = envelope.get("content_sha256")
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        raise RuntimeError(f"ETF 期权归档缺少有效 content_sha256: {json_path}")
    actual = hashlib.sha256(
        json.dumps(envelope["report"], ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if not hmac.compare_digest(expected, actual):
        raise RuntimeError(f"ETF 期权归档 SHA256 校验失败: {json_path}")
    return envelope
