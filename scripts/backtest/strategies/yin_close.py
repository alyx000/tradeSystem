"""涨停后大阴线收盘复算。只复原证据连续的观察段，不能替代正式盘中或盘后名单。"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

from services.board_break_intraday.data import digest, limit_rows
from services.course_model_scanner import _matches_close, _streak, _valid_list
from utils.course_models import (
    DEFAULT_YIN_MAX_LIMIT_TIMES,
    DEFAULT_YIN_WATCH_DAYS,
    evaluate_yin_bar_entry,
    evaluate_yin_breakout,
    evaluate_yin_pullback_doji,
    evaluate_yin_variant_next_day,
    is_20cm_code,
    is_st_or_delisting,
)

from ..config import parse_json
from ..data.calendar import local, sql_stamp
from ..data.point_in_time import completed_source
from ..data.sources import cached
from .post_sources import Archive, Item
from .scanners import require
from .selection import gate_at

PULLBACK = 5
CLOSE = ("yin-first", "yin-variant", "yin-doji")
VERSION = "yin-post-40-5-v1"
ROOT = "volume-buildup/runs"


def _positive(x):
    return x if type(x) in (float, int) and math.isfinite(x) and x > 0 else None


@cached
def _basics(m, d):
    records = m.db.execute(
        """SELECT payload_json,payload_hash,inserted_at,row_count,biz_date
        FROM raw_interface_payloads WHERE interface_name='daily_basic' AND provider='tushare:daily_basic'
        AND status='success' AND target_date=?""",
        (d,),
    ).fetchmany(2)
    require(len(records) == 1, "缺唯一同日换手率和市值")
    raw, sha, at, n, biz = records[0]
    at = sql_stamp(at)
    require(
        biz == d
        and at.date().isoformat() == d
        and at >= local(d, "15:00")
        and hashlib.sha256(raw.encode()).hexdigest() == sha,
        "市值与换手率摘要或时点错误",
    )
    env = parse_json(raw)
    rows = env["rows"]
    date_id = d.replace("-", "")
    require(
        completed_source(env)
        and env["interface_name"] == "daily_basic"
        and env["provider"] == "tushare:daily_basic"
        and env["biz_date"] == d
        and env["params"]["trade_date"] == date_id
        and isinstance(rows, list)
        and type(n) is int
        and env["summary"]["row_count"] == n == len(rows) > 0,
        "换手率来源、日期或总数不符",
    )
    out = {}
    for r in rows:
        code = r["ts_code"]
        require(
            r["trade_date"] == date_id
            and code not in out
            and code == r.get("code", code)
            and re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code),
            "换手率身份异常",
        )
        out[code] = tuple(
            _positive(r.get(k))
            for k in ("close", "total_mv", "turnover_rate_f", "turnover_rate")
        )
    m.track("sqlite:daily_basic:" + d, sha, at, len(out))
    return at, out


@cached
def _limit_up(m, d):
    summary = m.summary(d)
    require(summary and summary[0].date().isoformat() == d, "前日涨停池非同日归档")
    raw = m.db.execute(
        "select raw_data from daily_market where date=?", (d,)
    ).fetchone()[0]
    data = parse_json(raw)["raw_data"]
    block = data["limit_up"]
    require(
        completed_source(block)
        and block.get("_source") == "tushare:limit_list_d"
        and _valid_list(SimpleNamespace(success=True, data=block), d),
        "缺有效原始涨停榜",
    )
    rows = limit_rows(data, d)
    m.track("sqlite:limit_up:" + d, digest(rows), summary[0], len(rows))
    return rows


@dataclass(frozen=True, slots=True)
class Close:
    day: str
    at: datetime
    market: dict
    basics: dict
    suspended: dict
    limits: dict

    def quote(self, m, code):
        if code not in self.market:
            return None
        if code in self.suspended and not self.suspended[code]["suspend_timing"]:
            return None
        up, down = self.limits.get(code, (None, None))
        raw = self.market[code]
        bar = m.daily(self.day, code)
        if not (
            bar
            and _positive(up)
            and _positive(down)
            and down < up
            and bar.high <= up + 1e-6
            and bar.low >= down - 1e-6
            and bar.factor
            and bar.pre_close
            and bar.available <= self.at
            and bar.close == _positive(raw.get("price", bar.close))
            and all(
                _positive(raw.get(k))
                for k in ("open", "high", "low", "close", "vol", "pre_close")
            )
        ):
            return None
        values = self.basics.get(code)
        if (
            not values
            or values[0] is None
            or not math.isclose(bar.close, values[0], abs_tol=1e-6)
        ):
            return None
        return raw, bar.factor, values[1], values[2], values[3]

    def halted(self, code):
        return (
            code not in self.market
            and code in self.suspended
            and not self.suspended[code]["suspend_timing"]
        )


@cached
def _close(m, d):
    # 快速拒绝不存在的逐日实拍，不为旧日或新股补值。
    daily = m._packet(d, "daily")
    if not daily:
        return None
    factors = m._packet(d, "adj_factor")
    susp = m._packet(d, "suspend_d")
    limits = m._packet(d, "stk_limit")
    basics = _basics(m, d)
    require(
        limits and factors and susp and basics and daily[0] >= local(d, "15:00"),
        "日线、复权、停牌或换手率不完整",
    )
    at = max(v[0] for v in (daily, factors, susp, basics, limits))
    return Close(d, at, daily[1], basics[1], susp[1], limits[1])


@dataclass(frozen=True, slots=True)
class Seed:
    code: str
    name: str
    day: str
    factor: float
    values: dict


@dataclass(frozen=True, slots=True)
class Event:
    seed: Seed
    day: str
    factor: float
    price: float
    vol: float
    free: float | None
    total: float | None


@dataclass(frozen=True, slots=True)
class Frame:
    prices: Close
    seeds: dict
    uncertain: set
    count: int


@cached
def _yin_frame(m, d):
    prev = m.shift(d, -1)
    current = _close(m, d)
    prior = _close(m, prev) if prev and current else None
    require(prior and current, "缺连续两个开放日的收盘事实")
    pool = _limit_up(m, prev)
    require(pool, "前一日涨停榜缺失")
    seeds = {}
    bad = set()
    n = 0
    for stock in pool:
        code = stock["code"]
        name = stock["name"]
        if code.endswith(".BJ") or is_st_or_delisting(name) or current.halted(code):
            continue
        streak = _streak(stock)
        if (
            type(stock.get("limit_times")) is bool
            or stock.get("limit_times_verified", True) is not True
        ):
            streak = None
        if streak and streak > DEFAULT_YIN_MAX_LIMIT_TIMES:
            continue
        n += 1
        a = prior.quote(m, code)
        b = current.quote(m, code)
        ceiling = _positive(prior.limits.get(code, (None, None))[0])
        if not (
            streak
            and a
            and b
            and b[2]
            and ceiling
            and _matches_close(stock, a[0])
            and math.isclose(a[0]["close"], ceiling, abs_tol=1e-6)
        ):
            bad.add(code)
            continue
        info = evaluate_yin_bar_entry(
            a[0],
            b[0],
            prev_limit_times=streak,
            total_mv_billion=b[2] / 10000,
            prev_turnover_f=a[3],
            prev_turnover_t=a[4],
            yin_turnover_f=b[3],
            yin_turnover_t=b[4],
            cross_ex_date=abs(a[1] - b[1]) > 1e-9,
        )
        if info["state"] != "ok":
            bad.add(code)
        elif info["passed"]:
            seeds[code] = Seed(code, name, d, b[1], info)
    return Frame(current, seeds, bad, n)


def _entry(seed, stage, note):
    return Item(
        seed.code,
        seed.name,
        f"{seed.day} 放量阴线 · {note}",
        f"{stage}/{seed.day}/{seed.code}",
    )


def _breaks(m, current, watch, broken, hits, idx, stage):
    lost = 0
    for code, (t, seed) in list(watch.items()):
        age = idx - t
        if stage == "yin-variant" and not seed.values["prev_was_one_word"]:
            continue
        if age > DEFAULT_YIN_WATCH_DAYS:
            del watch[code]
            continue
        if current.halted(code):
            continue
        q = current.quote(m, code)
        if not q:
            lost += 1
            del watch[code]
            continue
        bar, af, _, free, total = q
        r = seed.values
        adj = seed.factor / af
        if stage == "yin-variant":
            v = evaluate_yin_variant_next_day(
                bar, r["yin_high"], prev_was_one_word=True, adj_ratio=adj, mode="post"
            )
            if v["passed"]:
                hits["yin-variant"].append(
                    _entry(
                        seed,
                        "yin-variant",
                        "一字板变体，次日收盘在前高上"
                        if v["closed_above"]
                        else "一字板变体，仅盘中越过前高",
                    )
                )
            if v["state"] != "ok":
                lost += 1
            continue
        result = evaluate_yin_breakout(
            bar,
            r["yin_high"],
            r["yin_vol"],
            adj_ratio=adj,
            board="20cm" if is_20cm_code(code) else "10cm",
            yin_turnover_f=r["yin_turnover_f"],
            yin_turnover_t=r["yin_turnover_t"],
            cur_turnover_f=free,
            cur_turnover_t=total,
        )
        if result["state"] != "ok":
            lost += 1
            del watch[code]
            continue
        # 任何首次收过都消耗本轮观察，即使收阴或涨幅未超过 5%。
        if result["above_yin_high"]:
            del watch[code]
        if result["passed"]:
            hits["yin-first"].append(
                _entry(
                    seed,
                    "yin-first",
                    f"第 {age} 日首次收过前高，阳线涨 {result['pct_chg']:.2f}%",
                )
            )
            broken[code] = (
                idx,
                Event(seed, current.day, af, result["close"], bar["vol"], free, total),
            )
    return lost


def _pullbacks(m, current, broken, hits, idx):
    lost = 0
    for code, (t, ev) in list(broken.items()):
        age = idx - t
        if age > PULLBACK:
            del broken[code]
            continue
        if not age or current.halted(code):
            continue
        q = current.quote(m, code)
        if not q:
            lost += 1
            del broken[code]
            continue
        bar, af, _, free, total = q
        seed = ev.seed
        r = seed.values
        x = evaluate_yin_pullback_doji(
            bar,
            r["yin_high"],
            r["yin_close"],
            ev.vol,
            adj_ratio=seed.factor / af,
            breakout_adj_ratio=ev.factor / af,
            breakout_close=ev.price,
            breakout_turnover_f=ev.free,
            breakout_turnover_t=ev.total,
            cur_turnover_f=free,
            cur_turnover_t=total,
        )
        if x["state"] != "ok":
            lost += 1
            del broken[code]
        elif x["passed"]:
            hits["yin-doji"].append(
                _entry(seed, "yin-doji", f"{ev.day} 突破后第 {age} 日缩量回踩十字星")
            )
            del broken[code]
    return lost


def _archive(stage, today, rows, start, gaps, **kw):
    return Archive(
        "recomputed",
        VERSION + "/" + stage,
        "partial" if gaps else "complete",
        today.at,
        rows,
        {
            "source_at": today.at.isoformat(),
            "lookback_start": start,
            "source_gaps": gaps,
            **kw,
        },
    )


def _new_pool(m, day):
    frame = _yin_frame(m, day)
    require(frame, "缺相邻日行情、涨停榜、复权或换手率")
    missing = len(frame.uncertain)
    require(not missing or frame.count > missing, "待突破名单中的股票均未核实")
    rows = [
        _entry(
            s,
            "yin-pool",
            f"涨停次日出现放量大阴线，待突破，实体跌幅 {s.values['body_pct']:.2f}%，量比 {s.values['vol_ratio']:.2f} 倍",
        )
        for s in frame.seeds.values()
    ]
    gaps = [f"{missing} 处个股证据不全"] if missing else []
    return _archive(
        "yin-pool",
        frame.prices,
        rows,
        day,
        gaps,
        evaluated=frame.count - missing,
        universe=frame.count,
    )


def _track(m, day, stage):
    # 只用昨日及更早的已建池记录。今天的新池不影响今天的观测。
    prices = _close(m, day)
    require(prices, "缺当日行情、复权或换手率")
    needed = {
        "yin-first": DEFAULT_YIN_WATCH_DAYS,
        "yin-variant": 1,
        "yin-doji": DEFAULT_YIN_WATCH_DAYS + PULLBACK,
    }[stage]
    history = []
    for i in range(1, needed + 1):
        d = m.shift(day, -i)
        frame = _yin_frame(m, d) if d else None
        if not frame:
            break
        history.append(frame)
    require(
        len(history) >= (2 if stage == "yin-doji" else 1),
        "连续证据不足，无法核对之前的待突破名单",
    )
    require(
        any(f.count == 0 or f.count > len(f.uncertain) for f in history),
        "此前待突破名单中的股票均未核实",
    )
    watch = {}
    broken = {}
    lost = 0
    prior_risk = {}
    for idx, frame in enumerate([*reversed(history), None]):
        hits = {s: [] for s in CLOSE}
        current = frame.prices if frame else prices
        lost += _breaks(m, current, watch, broken, hits, idx, stage)
        if stage == "yin-doji":
            lost += _pullbacks(m, current, broken, hits, idx)
        if frame is not None:
            # 无法确认新阴线是否覆盖先前同股的突破与回踩锚，后续两个观察序列均停用。
            for code in frame.uncertain:
                watch.pop(code, None)
                broken.pop(code, None)
            lost += len(frame.uncertain)
            watch.update({k: (idx, v) for k, v in frame.seeds.items()})
            # 不能在风险解除后用曾经被剔除的阴线或突破作锚。新出现的合格阴线仍可独立建池。
            if (watch or broken) and (day, "course-yin-close", stage) not in m.legacy_selection:
                gate, _ = gate_at(m, current.day, current.at)
                for code in watch.keys() | broken.keys():
                    if gate.excludes(code):
                        watch.pop(code, None)
                        broken.pop(code, None)
                        prior_risk.setdefault(current.day, {})[code] = gate.audit["excluded"][code[:6]]
    gaps = []
    if len(history) < needed:
        gaps.append(f"仅复原连续 {len(history)} / {needed} 个前置观察日，断点前不计")
    if lost:
        gaps.append(f"{lost} 处个股证据不全")
    return _archive(stage, prices, hits[stage], history[-1].prices.day, gaps, prior_risk=prior_risk)


def replay(m, day, stage):
    result = _new_pool(m, day) if stage == "yin-pool" else _track(m, day, stage)
    return f"{ROOT}/{day}/report.json", result


def entries():
    yield (
        "course-yin-pool",
        "涨停次日放量大阴线突破 · 当日新增待突破名单复算",
        ROOT,
        ("yin-pool",),
        replay,
    )
    yield "course-yin-close", "涨停次日放量大阴线突破 · 突破、反包与回踩复算", ROOT, CLOSE, replay
