"""六类收盘数据共振与同窗背离。统一方向只作研究标记。"""
from __future__ import annotations

import math

FETCH_INDEX_GLOBAL = "index_global"   # get_index_global_range
FETCH_FX = "fx"                       # get_fx_daily_range
FETCH_CN_BOND = "cn_bond"             # get_cn_bond_yield_range

# 变动量纲。收益率必须用 bp（绝对差×100）而非百分比变化率——
# 两者不可比：收益率 1.73→1.75 是 +1.16% 的相对变化，但只有 +2bp 的绝对变化，
# 而指数涨 1.16% 是完全不同的市场含义。混用会让中债的相对变化率（近20日仅 -0.18%）
# 在与上证（-5.29%）做差时被完全淹没，「中债背离」退化成「上证跌超阈值」的同义词。
CHANGE_PCT = "pct"
CHANGE_BPS = "bps"

SYNC_ASSETS: tuple[dict, ...] = (
    {
        "key": "xin9",
        "name": "富时A50",
        "fetch": FETCH_INDEX_GLOBAL,
        "code": "XIN9",
        "change_kind": CHANGE_PCT,
        "bullish_dir": 1,

    },
    {
        "key": "hsi",
        "name": "恒生指数",
        "fetch": FETCH_INDEX_GLOBAL,
        "code": "HSI",
        "change_kind": CHANGE_PCT,
        "bullish_dir": 1,

    },
    {
        "key": "hktech",
        "name": "恒生科技",
        "fetch": FETCH_INDEX_GLOBAL,
        "code": "HKTECH",
        "change_kind": CHANGE_PCT,
        "bullish_dir": 1,

    },
    {
        "key": "usdcnh",
        "name": "离岸人民币",
        "fetch": FETCH_FX,
        "code": "USDCNH.FXCM",
        "change_kind": CHANGE_PCT,
        # 数字上行 = 人民币贬值 = 利空。课件「贬值无牛市」。
        "bullish_dir": -1,

    },
    {
        "key": "cn10y",
        "name": "中债10年",
        "fetch": FETCH_CN_BOND,
        "code": "10年",
        "change_kind": CHANGE_BPS,
        # 收益率下行 → 资金从债市流向股市 = 利多。股债跷跷板，故翻向。
        "bullish_dir": -1,

    },
    {
        "key": "cn30y",
        "name": "中债30年",
        "fetch": FETCH_CN_BOND,
        "code": "30年",
        "change_kind": CHANGE_BPS,
        "bullish_dir": -1,

    },
)

# 背离检测窗口（交易日），复用 margin-index-correlation 的多窗口口径
DIVERGENCE_WINDOWS = (5, 20)

# 背离触发的最小幅度，**按量纲分开**：两个量纲的数不能相减去比同一个阈值。
# 判定改为「两侧各自超过自己的门槛且方向相反」，不再用 |base - asset| 这个
# 混合量纲的差值——那个差值由数值大的一侧主导，小的一侧等于没参与判断。
# 按窗口分档：同一绝对阈值在 5 日窗是显著位移，在 20 日窗基本是噪声，
# 共用会让长窗背离检出率结构性偏高。
MIN_MOVE_PCT_BY_WINDOW = {5: 2.0, 20: 4.0}
MIN_MOVE_BPS_BY_WINDOW = {5: 5.0, 20: 10.0}
# 未在表中的窗口的兜底（按 sqrt(n/5) 缩放基准档）
MIN_MOVE_PCT = 2.0
MIN_MOVE_BPS = 5.0

# 取数窗口：最长背离窗口 + 缓冲（覆盖节假日与各源发布滞后）
ASSET_BY_KEY = {a["key"]: a for a in SYNC_ASSETS}


def _floor_for(window: int, *, kind: str) -> float:
    """取该窗口该量纲的最小位移门槛。

    表中没有的窗口按 sqrt(n/5) 缩放基准档——位移的量级大致随时间平方根增长，
    线性缩放会让长窗门槛过高。
    """
    table = MIN_MOVE_BPS_BY_WINDOW if kind == CHANGE_BPS else MIN_MOVE_PCT_BY_WINDOW
    if window in table:
        return table[window]
    base = MIN_MOVE_BPS if kind == CHANGE_BPS else MIN_MOVE_PCT
    return base * math.sqrt(max(window, 1) / 5.0)

# 未评估类型：这些不是「无背离」，而是「没法判断」，报告与计分都必须区分开
UNEVALUATED = {"日期缺口", "样本不足", "无法评估"}


def _round(v, ndigits: int = 4):
    return None if v is None else round(float(v), ndigits)


def daily_change(
    series: list[dict], *, spine: list[str], kind: str = "pct"
) -> dict[str, float | None]:
    """按脊柱逐日算变动，缺日不补值。

    series: [{trade_date, close}, ...] 升序
    spine:  基准（上证）交易日列表，升序
    kind:   "pct" 相对变化率(%) / "bps" 绝对变动(基点，收益率专用)

    收益率必须用 bp：相对变化率会把 1.73→1.75 说成 +1.16%，与指数涨 1.16% 混为一谈，
    而后者是完全不同量级的市场事件。

    只有当 d 与其脊柱前一日在该资产序列里**都存在**时才给变动值，否则 None。
    直接用序列内前一有效值会把跨缺口的多日累计伪装成日变动——中债/汇率
    实测就存在比上证少 1 天的情况。
    """
    by_date = {row["trade_date"]: float(row["close"]) for row in series if row.get("close") is not None}
    out: dict[str, float | None] = {}
    for i, d in enumerate(spine):
        if i == 0 or d not in by_date:
            out[d] = None
            continue
        prev = by_date.get(spine[i - 1])
        if prev is None:
            out[d] = None
            continue
        if kind == CHANGE_BPS:
            out[d] = (by_date[d] - prev) * 100
        elif prev == 0:
            out[d] = None
        else:
            out[d] = (by_date[d] - prev) / prev * 100
    return out


def resonance(
    asset_changes: dict[str, float | None], *, target_date: str
) -> dict:
    """当日共振计分：每个资产按 sign(变动 × bullish_dir) 归为利多/利空/持平。

    缺失资产**不进分母**且必须显式列出——否则报告里 5/5 和 5/7 长得一样。
    不输出方向结论（那是买卖建议），只给计数与明细。
    """
    bullish, bearish, flat, missing = [], [], [], []
    details = {}
    for key, asset in ASSET_BY_KEY.items():
        chg = asset_changes.get(key)
        if chg is None:
            missing.append(key)
            details[key] = {
                "name": asset["name"],
                "change_value": None,
                "change_kind": asset.get("change_kind", "pct"),
                "stance": "无数据",
            }
            continue
        oriented = chg * asset["bullish_dir"]
        if oriented > 0:
            stance = "利多"
            bullish.append(key)
        elif oriented < 0:
            stance = "利空"
            bearish.append(key)
        else:
            stance = "持平"
            flat.append(key)
        details[key] = {
            "name": asset["name"],
            # 字段名不能叫 change_pct：cn10y/cn30y 存的是 bp。
            # resonance_json 会被 web/复盘消费，percent-named key 装 bp 值
            # 是给下游埋的量纲陷阱。
            "change_value": _round(chg, 4),
            "change_kind": asset.get("change_kind", "pct"),
            "bullish_dir": asset["bullish_dir"],
            "stance": stance,
        }
    evaluated = len(bullish) + len(bearish) + len(flat)
    return {
        "date": target_date,
        "bullish_count": len(bullish),
        "bearish_count": len(bearish),
        "flat_count": len(flat),
        "evaluated": evaluated,
        "total": len(ASSET_BY_KEY),
        "missing": sorted(missing),
        "details": details,
    }


def _cumulative(
    changes: dict[str, float | None], window: list[str], *, kind: str = "pct"
) -> float | None:
    """窗口内累计。任一日缺失即返回 None（不跳过、不补 0）。

    pct 走复利（与 margin-index-correlation 的 index_cum 同口径，非线性求和）；
    bps 是绝对差，直接相加即可——对 bp 做复利没有意义。
    """
    if kind == CHANGE_BPS:
        total = 0.0
        for d in window:
            c = changes.get(d)
            if c is None:
                return None
            total += c
        return total
    acc = 1.0
    for d in window:
        c = changes.get(d)
        if c is None:
            return None
        acc *= 1 + c / 100.0
    return (acc - 1) * 100


def detect_divergence(
    base_changes: dict[str, float | None],
    asset_changes_by_key: dict[str, dict[str, float | None]],
    *,
    spine: list[str],
    windows: tuple[int, ...],
    min_move_pct: float | None = None,
    min_move_bps: float | None = None,
) -> dict:
    """背离预警：近 N 个**基准交易日**内，基准与该资产（按方向归一后）反向而行。

    判定 = 两侧**各自**超过自己量纲的门槛 且 方向相反。刻意不用 |base - asset|：
    收益率的 bp 与指数的 % 不可相减，那个差值会被数值大的一侧主导，
    小的一侧等于没参与判断（实测中债近20日仅 -0.18%，与上证 -5.29% 相减后
    「中债背离」退化成「上证跌超阈值」的同义词，没有增量信息）。

    窗口以上证交易日脊柱定义。资产在窗内缺任一日 → 标「日期缺口」不评估，
    绝不补值——实测 USDCNH 比其他源滞后 1 天，这条路径一定会被走到。

    """
    out: dict[str, dict] = {}
    for key, asset in ASSET_BY_KEY.items():
        changes = asset_changes_by_key.get(key, {})
        kind = asset.get("change_kind", "pct")
        per_window = {}
        for n in windows:
            if len(spine) < n + 1:
                per_window[n] = {
                    "base_cum": None, "asset_cum": None,
                    "diverged": False, "type": "样本不足",
                    "base_move": None, "asset_move": None,
                }
                continue
            # 门槛按窗口取；显式传入时覆盖（供测试与调参）
            base_floor = min_move_pct if min_move_pct is not None else _floor_for(n, kind="pct")
            asset_floor = (
                (min_move_bps if kind == CHANGE_BPS else min_move_pct)
                if (min_move_bps is not None and min_move_pct is not None)
                else _floor_for(n, kind=kind)
            )
            win = spine[-n:]
            base_cum = _cumulative(base_changes, win)
            asset_cum = _cumulative(changes, win, kind=kind)
            if base_cum is None:
                per_window[n] = {
                    "base_cum": None, "asset_cum": None,
                    "diverged": False, "type": "无法评估",
                    "base_move": None, "asset_move": None,
                }
                continue
            if asset_cum is None:
                per_window[n] = {
                    "base_cum": _round(base_cum, 2), "asset_cum": None,
                    "diverged": False, "type": "日期缺口",
                    "base_move": None, "asset_move": None,
                }
                continue
            # 按利多方向归一后比方向：归一后两者同向 = 一致，反向 = 背离
            oriented = asset_cum * asset["bullish_dir"]
            opposite = (base_cum > 0 and oriented < 0) or (base_cum < 0 and oriented > 0)
            base_move = abs(base_cum) >= base_floor
            asset_move = abs(asset_cum) >= asset_floor
            diverged = opposite and base_move and asset_move
            if diverged:
                # 不用「涨指X背离」：读起来像「涨指数」还是「涨、指X」有歧义
                direction = "基准上涨" if base_cum > 0 else "基准下跌"
                typ = f"{direction}·{asset['name']}反向"
            else:
                typ = "无背离"
            per_window[n] = {
                "base_cum": _round(base_cum, 2),
                "asset_cum": _round(asset_cum, 2),
                "oriented_cum": _round(oriented, 2),
                "change_kind": kind,
                "diverged": diverged,
                "type": typ,
                # 分开记两侧是否达到门槛：只有一侧动而另一侧几乎不动，不算分歧
                "base_move": base_move,
                "asset_move": asset_move,
            }
        out[key] = {"name": asset["name"], "change_kind": kind, "windows": per_window}
    return out


def summarize(resonance_result: dict, divergence_result: dict) -> dict:
    """汇总为报告用的派生 [判断]。不新增事实，不给方向结论。"""
    diverged_items = []
    unevaluated_items = []
    for key, item in divergence_result.items():
        for n, w in (item.get("windows") or {}).items():
            name = item.get("name", key)
            if w.get("diverged"):
                diverged_items.append({"asset": key, "name": name, "window": n, "type": w.get("type")})
            elif w.get("type") in UNEVALUATED:
                unevaluated_items.append({"asset": key, "name": name, "window": n, "reason": w.get("type")})
    # 全用 .get：损坏/半空快照走到这里时应给出降级文案，而不是 KeyError
    # 把整个只读命令炸掉（run_signals 是查历史用的，不该被一行坏数据阻断）。
    return {
        "resonance_line": (
            f"{resonance_result.get('bullish_count', '—')}利多 / "
            f"{resonance_result.get('bearish_count', '—')}利空 / "
            f"{resonance_result.get('flat_count', '—')}持平"
            f"（已评估 {resonance_result.get('evaluated', '—')}"
            f"/{resonance_result.get('total', '—')}）"
        ),
        "diverged": diverged_items,
        "unevaluated": unevaluated_items,
    }


def prices(raw, day):
    """快照日期不能代替行情日。拒绝恒科 ETF、A50 期货和在岸汇率替代。"""
    from utils.hk_indices import hk_indices_view
    from .sources import positive, usable

    def section(key):
        data = raw.get(key)
        return data if usable(data, day) else {}

    raw_hk = section("hk_indices")
    hk = hk_indices_view(raw_hk)
    global_rows = section("global_indices")
    risk = section("risk_indicators")
    candidates = {
        "xin9": global_rows.get("a50"),
        "hsi": hk.get("hsi"),
        "hktech": hk.get("hstech"),
        "usdcnh": section("forex").get("usd_cnh"),
        "cn10y": risk.get("cn10y"),
        "cn30y": risk.get("cn30y"),
    }
    values = dict.fromkeys(ASSET_BY_KEY)
    for key, row in candidates.items():
        if not usable(row, day) or not (row.get("trade_date") or row.get("as_of") or row.get("source_date")):
            continue
        source = row.get("_source")
        if key == "xin9":
            if (source != "tushare:index_global" or row.get("instrument_kind") != "index_proxy"
                    or "XIN9" not in str(row.get("name", ""))):
                continue
        elif key in ("hsi", "hktech"):
            ticker = "^HSI" if key == "hsi" else "HSTECH.HK"
            original = raw_hk["hsi" if key == "hsi" else "hstech"]
            if (source not in ("akshare:stock_hk_index_daily_em", "yfinance:" + ticker)
                    or original.get("instrument_type", "index") != "index"
                    or original.get("unit", "points") != "points"):
                continue
        elif key == "usdcnh":
            if source not in ("yfinance:CNH=X", "tushare:fx_daily") or row.get("code", "USDCNH.FXCM") != "USDCNH.FXCM":
                continue
        else:
            name = "中国" + ASSET_BY_KEY[key]["code"] + "期国债收益率"
            if (source != "akshare:bond_zh_us_rate" or row.get("name", name) != name
                    or row.get("unit", "%") not in ("%", "percent", "pct")):
                continue
        values[key] = positive(row.get("close"))
    return values


def observe(days, series, values):
    """以同一组 SSE 开放日计算。缺任一端点时，对应比较未计算。"""
    def changes(rows, kind="pct"):
        return daily_change([dict(trade_date=d, close=rows[d]) for d in days], spine=days, kind=kind)

    base = changes({d: series[d].get("close") for d in days})
    moves = {k: changes({d: values.get(d, {}).get(k) for d in days}, asset["change_kind"])
             for k, asset in ASSET_BY_KEY.items()}
    current = resonance({k: seq[days[-1]] for k, seq in moves.items()}, target_date=days[-1])
    results = detect_divergence(base, moves, spine=days, windows=DIVERGENCE_WINDOWS)
    summary = summarize(current, results)
    for row in results.values():
        for window in row["windows"].values():
            if window["type"] in UNEVALUATED:
                window["diverged"] = None
    status = "missing_data" if not current["evaluated"] else (
        "partial" if current["missing"] or summary["unevaluated"] else "complete"
    )
    return dict(status=status, resonance=current, divergence=results, summary=summary)
