"""开盘过实体、课程过整根、DIF 双突破的匿名复核。只追加意见，不改候选或行情状态。"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from time import monotonic

from utils.astra_client import MODEL, network_settings, request

VERSION = "shape-check-v2"
VOLUME_BASIS = {"turnover_rate_f": 1, "turnover_rate": 2, "vol": 3}
VOLUME_NAMES = {"turnover_rate_f": "自由流通换手率", "turnover_rate": "总换手率", "vol": "成交量"}
REASONS = {
    "opening": {
        "成立": ("越线后有连续成交收在上沿上方", "末分钟首次收过实体", "越线回落后再收回"),
        "存疑": ("上沿附近反复穿越", "越线后观察时间短", "余量有限"),
        "不成立": ("收复缺少持续性", "分钟走势与突破不符"),
    },
    "yin-break": {
        "成立": ("阳线首次越过整根阴线", "前期试高回落后首次越过"),
        "存疑": ("越过高点的余量有限", "冲高后回吐明显", "整理过程较短"),
        "不成立": ("走势更接近短暂冲高",),
    },
    "macd-cyq": {
        "成立": ("价格与零上DIF同步首破", "整理后价格与动能同步突破"),
        "存疑": ("DIF仅略过前高", "价格仅略过前高", "突破前已有连续拉升"),
        "不成立": ("走势更接近延续段",),
    },
}
FIELDS = {"opening": "items", "yin-break": "breakouts", "macd-cyq": "hits"}


def _numbers(values):
    if any(type(n) not in (int, float) or not math.isfinite(n) for n in values):
        raise ValueError
    return values


def _path(rows, width):
    if not isinstance(rows, list) or not rows:
        raise ValueError
    for point in rows:
        if not isinstance(point, list) or len(point) != width or type(point[0]) is not int:
            raise ValueError
        _numbers(point)
    return rows


def _evidence(kind, row, live, params=None):
    """只组装白名单数值，预先保留一项不提示答案的本地交叉核对值。"""
    if kind == "opening":
        path = _path(row["minute_path"], 3)
        if (
            row["window_status"] != "complete"
            or [p[0] for p in path] != list(range(1, 11))
            or path[-1][1] <= 100
            or any(p[1] <= 0 or p[2] <= 0 for p in path)
        ):
            raise ValueError
        level = row["upper"]
        stats = _numbers(
            [
                round(row["body"] * 100, 6),
                round(row["volume_ratio"], 6),
                row["limit_lag"],
                round(row["high"] / level * 100, 8),
                round(row["subsequent_highest_close"] / level * 100, 8),
            ]
        )
        if (
            row["body"] < 0.05
            or row["volume_ratio"] <= 1
            or row["limit_lag"] not in (1, 2, 3)
            or row["high"] < level
            or not 0 < row["subsequent_highest_close"] <= level
        ):
            raise ValueError
        task = (
            "开盘过大阴只看实体上沿100。阴线实体跌幅至少5%，量大于前五日均量，前1至3日有收盘涨停，"
            "之后至昨日无日收盘严格超过100。第10分钟有成交且收盘严格大于100即过实体，无需过整根。"
            "连续指最后至少两根收在上方。区分末分钟初过和回落后收回，不自行增加门槛。"
            "参数依次为阴线实体跌幅%、相对五日均量倍数、涨停距阴线日数、阴线最高、其后最高日收盘。"
            "序列每行是分钟序号、分钟收盘、该分钟占窗口成交量%。witness填第一次收盘严格大于100的分钟序号。"
        )
        witness = next(p[0] for p in path if p[1] > 100)
    elif kind == "yin-break":
        path = _path(row["breakout_path"], 5)
        offsets = [p[0] for p in path]
        params = params or {}
        stats = _numbers(
            [
                row["prev_limit_times"],
                params["min_limit_times"],
                params["max_limit_times"],
                params["watch_days"],
                params["min_body_pct"],
                row["yin_vol_ratio"],
                params["min_vol_ratio"],
                VOLUME_BASIS[row["yin_volume_metric"]],
                row["pct_chg_raw"],
                params["min_break_pct"],
            ]
        )
        if (
            len(path) < 2
            or offsets != sorted(set(offsets))
            or offsets[-1] != 0
            or offsets[0] != -row["days_since_yin"]
            or path[0][2] != 100
            or not 1 <= row["days_since_yin"] <= params["watch_days"]
            or not params["min_limit_times"] <= row["prev_limit_times"] <= params["max_limit_times"]
            or any(not (0 < l <= min(o, c) <= max(o, c) <= h) for _, o, h, l, c in path)
            or path[0][1] <= path[0][4]
            or path[-1][4] <= path[-1][1]
            or (1 - path[0][4] / path[0][1]) * 100 < params["min_body_pct"] - 1e-7
            or row["yin_vol_ratio"] < params["min_vol_ratio"] - 1e-9
            or row["pct_chg_raw"] <= params["min_break_pct"] + 1e-9
            or any(p[4] > 100 for p in path[:-1])
            or path[-1][4] <= 100
            or row["first_close_confirmed"] is not (None if live else True)
        ):
            raise ValueError
        if not live and row.get("vol_vs_yin") is not None:
            stats += _numbers([row["vol_vs_yin"], VOLUME_BASIS[row["volume_metric"]]])
        task = (
            "课程过整根大阴线。锚点为首行的整根最高价100，之后至昨日不得已有收盘严格越过100。"
            "首行须收阴，实体跌幅按开盘算，跌幅和量能均须达到下限。过往只有上影越过不消耗机会。"
            "末行须高于开盘且严格越过100，涨幅须严格大于门槛。"
            + ("末行为盘中快照，仅复核候选，禁止推断收盘或全天量能。" if live else "末行为当日收盘。")
            + "参数依次为前日涨停板数、板数下限、上限、观察天数上限、阴线实体跌幅下限%、"
            "阴线相对前涨停日量能倍数、倍数下限、其量能口径、末日涨幅%、涨幅门槛%。"
            "可选末两项为末日相对阴线量能倍数及其口径，仅供参考。"
            "每段量能口径独立，1为自由流通换手率、2为总换手率、3为成交量。"
            "序列每行是相对日序、折算开高低收，0为末日，跳号为全天停牌。"
            "witness填末行之前收盘最高的相对日序，包含阴线当天，并列取最近。"
        )
        witness = max(path[:-1], key=lambda p: (p[4], p[0]))[0]
    else:
        m = row["macd"]
        path = _path(m["breakout_path"], 6)
        if (
            [p[0] for p in path] != list(range(-20, 1))
            or m["first_wave"] is not True
            or any(p[1] > p[2] or p[3] > max(0, p[4]) for p in path[:-1])
            or path[-1][1] <= path[-1][2]
            or path[-1][3] <= max(0, path[-1][4])
        ):
            raise ValueError
        stats = _numbers([m["lookback"], row["cyq"]["profit_ratio_pct"]])
        task = (
            "MACD新高看DIF，不看红柱。0日收盘严格越过此前60日最高价，且DIF为正并严格创新高。"
            "前20日逐日对照各自滚动门槛，任一天价格或零上DIF单独突破即失去首破资格。"
            "附加判断形态是第一波还是延续段，区分微弱新高。参数为DIF回看日数、筹码获利%。"
            "序列每行是相对日序、收盘、滚动前高、DIF、滚动DIF前高、DEA。价格按0日门槛归一为100，"
            "指标按0日收盘换算为基点。witness填前20行中DIF最大值所在相对日序，排除0日，并列取最近。"
        )
        witness = max(path[:-1], key=lambda p: (p[3], p[0]))[0]
    prompt = (
        "独立复核匿名量价形态。仅依据所给数据，不预测，不提供交易建议。"
        + task
        + "仅返回JSON对象，恰含verdict、reason、witness。witness必须是整数，"
        "verdict和reason分别从以下字典选一个键及其对应的一条原文理由，证据模糊可存疑。"
        + json.dumps(REASONS[kind], ensure_ascii=False)
        + "\n"
        + json.dumps(
            {"参数": stats, "序列": path}, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
    )
    return prompt, witness


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _consistent(kind, row, reason):
    """不允许模型用已被本地序列证伪的理由解释结果。"""
    if kind == "opening":
        above = [p[1] > 100 for p in row["minute_path"]]
        if reason == "越线后有连续成交收在上沿上方":
            return above[-2]
        if reason == "末分钟首次收过实体":
            return not any(above[:-1])
        if reason in ("越线回落后再收回", "上沿附近反复穿越"):
            return any(a and not b for a, b in pairwise(above))
    if kind == "yin-break" and reason == "前期试高回落后首次越过":
        return any(p[2] > 100 for p in row["breakout_path"][1:-1])
    if kind == "macd-cyq" and reason == "突破前已有连续拉升":
        closes = [p[1] for p in row["macd"]["breakout_path"][:-1]]
        return any(a < b < c for a, b, c in zip(closes, closes[1:], closes[2:]))
    return True


def _one(kind, row, live, deadline, network, params):
    result = {"model": MODEL, "version": VERSION, "kind": kind, "live": live}
    try:
        prompt, witness = _evidence(kind, row, live, params)
    except (KeyError, TypeError, ValueError, ArithmeticError, StopIteration):
        return dict(result, status="missing_data", reason="形态序列不完整或冲突")
    result["input_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    timeout = min(60, int(deadline - monotonic()))
    if timeout < 1:
        return dict(result, status="not_run", reason="复核时间已用完")
    try:
        text = request(prompt, timeout, network)
    except subprocess.TimeoutExpired:
        return dict(result, status="source_failed", reason="模型超时")
    except Exception as exc:  # noqa: BLE001 - 上游异常可能包含私密参数，只保留固定诊断。
        reason = "未配置密钥" if type(exc) is ValueError and str(exc) == "未配置密钥" else "模型请求失败"
        return dict(result, status="source_failed", reason=reason)
    try:
        answer = json.loads(text, object_pairs_hook=_unique)
        if (
            not isinstance(answer, dict)
            or set(answer) != {"verdict", "reason", "witness"}
            or answer["reason"] not in REASONS[kind][answer["verdict"]]
            or type(answer["witness"]) is not int
            or answer["witness"] != witness
            or not _consistent(kind, row, answer["reason"])
        ):
            raise ValueError
    except (TypeError, KeyError, ValueError, RecursionError):
        return dict(result, status="source_failed", reason="回包或证据校验失败")
    return dict(result, status="complete", **answer)


def review_batch(reports, *, network=None, budget=120):
    """一批共用硬时限。只复核数据命中，逐股隔离，绝不将模型回包原文转发。"""
    deadline = monotonic() + budget
    network = network_settings() if network is None else network
    groups = {}
    for kind, report in reports.items():
        if kind not in FIELDS or report.get("status") == "source_failed" or "error" in report:
            continue
        rows = report.get(FIELDS[kind], [])
        if kind == "opening":
            rows = [r for r in rows if r["status"] == "hit"]
        groups[kind] = rows
    jobs = [
        (k, r, k == "yin-break" and reports[k].get("mode") == "live")
        for k, rows in groups.items()
        for r in rows
    ]
    if jobs:
        # 线程池不可用或单个任务异常时，仍然渲染和归档原始数据命中。
        for k, row, live in jobs:
            row["review"] = {
                "model": MODEL,
                "version": VERSION,
                "kind": k,
                "live": live,
                "status": "source_failed",
                "reason": "复核进程异常",
            }
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = [
                    (r, pool.submit(_one, k, r, live, deadline, network, reports[k].get("params")))
                    for k, r, live in jobs
                ]
                for row, future in futures:
                    if future.exception() is None:
                        row["review"] = future.result()
        except (RuntimeError, OSError):
            pass
    for kind, rows in groups.items():
        reviews = [row["review"] for row in rows]
        completed = sum(r["status"] == "complete" for r in reviews)
        uncertain = sum(r.get("verdict") == "存疑" for r in reviews)
        incomplete = completed != len(rows) or uncertain
        empty_status = "not_run" if reports[kind].get("status") in ("partial", "missing_data") else "empty"
        reports[kind]["astra"] = {
            "model": MODEL,
            "version": VERSION,
            "candidates": len(rows),
            "completed": completed,
            "confirmed": sum(r.get("verdict") == "成立" for r in reviews),
            "rejected": sum(r.get("verdict") == "不成立" for r in reviews),
            "uncertain": uncertain,
            "unchecked": len(rows) - completed,
            "status": "partial" if incomplete else "complete" if rows else empty_status,
        }


def label(row):
    check = row.get("review")
    if not check:
        return ""
    scope = "候选" if check["live"] else ""
    suffix = "，待收盘" if check["live"] else ""
    return f"[判断] Astra {scope}{check.get('verdict', '待核')}（{check['reason']}{suffix}）"


def summary(report):
    s = report.get("astra")
    if not s:
        return ""
    if not s["candidates"]:
        if s["status"] == "not_run":
            return "[判断] 行情未核全，暂无可复核样本，未调用 Astra"
        return "[判断] 已核样本无候选，未调用 Astra"
    scope = "盘中候选，待收盘" if report.get("mode") == "live" and "breakouts" in report else "核对"
    return (
        f"[判断] GPT-6.3 Astra {scope} {s['completed']}/{s['candidates']} 只｜"
        f"成立 {s['confirmed']}，存疑 {s['uncertain']}，不成立 {s['rejected']}，未核 {s['unchecked']}"
    )


def yin_gain(row, params, *, signed=False):
    """严格越过涨幅门槛但两位小数看似刚好相等时，保留足够的小数位。"""
    value = row.get("pct_chg")
    if value is None:
        return "—"
    raw, threshold = row.get("pct_chg_raw"), params.get("min_break_pct")
    sign = "+" if signed and value >= 0 else ""
    if raw is not None and threshold is not None and value <= threshold < raw:
        return sign + f"{raw:.9f}".rstrip("0").rstrip(".") + "%"
    return f"{sign}{value:.2f}%"


def detail(row, *, compact=False):
    """历史旧档缺扩展字段时，沿用原卡片。"""
    m = row.get("macd", {})
    facts = ""
    if "dif_margin_bp" in m:
        facts = f"收盘超前高 {m['price_break_pct']:.2f}%｜DIF 超前高 {m['dif_margin_bp']:.2f} 基点"
        if not compact:
            facts += (
                f"（按当日收盘价折算）｜价格前高 {m['previous_high_date']}，"
                f"DIF 前高 {m['previous_dif_high_date']}｜红柱{'同步' if m['hist_new_high'] else '未'}创新高"
            )
    elif "prior_high_cross_count" in row:
        facts = (
            f"超阴线最高 {row['breakout_margin_pct']:.2f}%｜"
            f"此前盘中越过但未收过 {row['prior_high_cross_count']} 日"
        )
        if not compact:
            base = VOLUME_NAMES.get(row.get("yin_volume_metric"))
            current = VOLUME_NAMES.get(row.get("volume_metric"))
            if base and row.get("yin_vol_ratio") is not None:
                facts += f"｜阴线{base}为前涨停日的 {row['yin_vol_ratio']:.2f} 倍"
            if current and row.get("vol_vs_yin") is not None and row.get("first_close_confirmed") is True:
                facts += f"｜突破日{current}为阴线日的 {row['vol_vs_yin']:.2f} 倍"
    return "｜".join(part for part in (facts, label(row)) if part)


def report_lines(report, rows):
    lines = [summary(report)] if report.get("astra") else []
    for row in rows:
        if evidence := detail(row):
            lines.append(f"- {row['name']} {row['ts_code']}｜{evidence}")
    return ["", *lines] if lines else []
