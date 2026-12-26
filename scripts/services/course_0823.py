"""鞠磊 0823（teacher_notes #1502）板块叠加平台首破。只写本地研究报告。"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean
from time import monotonic

from analyzers.theme_launch import HITHINK_SOURCE, MEMBER_SOURCES, _integer, _members, _number
from analyzers.tracked_theme_members import _stored
from db.connection import get_readonly_connection
from services import course_0823_astra as astra
from services import course_model_scanner as scanner
from services.board_break_intraday.data import archive, normalize_minutes, number
from services.board_break_intraday.store import lock
from services.course_daily_history import history_rows
from services.selection_risk import SelectionRisk
from utils.qfq import OHLC_PRICE_KEYS, apply_qfq
from utils.realtime_quote import SHANGHAI_TZ, quote_is_fresh, shanghai_now

SCHEMA = "course-0823-v2"
LIVE_SCHEMA = "course-0823-v3-astra"
WINDOWS = (120, 250, 500)
SLOTS = ("2015", "0935", "1400")
ROOT = scanner.DEFAULT_ARCHIVE_ROOT / "0823"
# 榜单条数下限只做明显截断保护。排名范围始终是两份实际披露榜。
BOARDS = (
    ("行业", "sector_moneyflow_ths", "tushare:moneyflow_ind_ths", 80),
    ("概念", "concept_moneyflow_ths", "tushare:moneyflow_cnt_ths", 300),
)
RULES = (
    "前120/250/500日窗口，前高至少60个交易日前，窗口须包含前高形成日前连续10个交易日，"
    "这10日最低收盘至前高涨幅至少5%，"
    "随后5日未创新高，回撤5%～30%，相隔至少20日再接近前高5%以内，今日首次收盘站上平台且超过窗口内全部影线"
)


def top_three(rows, day, minimum):
    if not isinstance(rows, list) or len(rows) < minimum:
        raise ValueError("榜单缺失或疑似截断")
    ranked = {}
    for row in rows:
        code = row["ts_code"]
        if (
            not re.fullmatch(r"\d{6}\.TI", code)
            or code in ranked
            or row["trade_date"] != day.replace("-", "")
            or not row["name"].strip()
        ):
            raise ValueError("板块身份或日期错误")
        ranked[code] = {
            "code": code,
            "name": row["name"].strip(),
            "pct": _number(row["pct_change"]),
            "expected": _integer(row["company_num"]),
        }
    ordered = sorted(ranked.values(), key=lambda r: (-r["pct"], r["code"]))
    return ordered[:3], [r for r in ordered[3:] if r["pct"] == ordered[2]["pct"]]


def _backup_members(day, codes):
    """仅取当日同花顺官方成分。开关与主项目一致。"""
    import yaml
    from providers.hithink_provider import HithinkProvider

    config = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text())
    options = config.get("providers", {}).get("hithink", {})
    if not options.get("enabled", True):
        return None
    provider = HithinkProvider(options)
    if provider.initialize():
        return provider.get_theme_member_snapshot(day, codes)
    return None


def collect_boards(tp, day, raw, live):
    """两个榜独立校验，第三名并列时按代码升序截取，保留边界证据。"""
    groups, gaps, universe = [], [], {}
    for kind, key, source, floor in BOARDS:
        try:
            block = raw.get(key, {})
            if (
                block.get("_source") == source
                and not block.get("error")
                and block.get("status", "complete") == "complete"
            ):
                rows = block["data"]
            elif live:
                result = getattr(tp, "get_" + key)(day)
                if not result.success or result.source != source:
                    raise ValueError
                rows = result.data
            else:
                raise ValueError
            top, tied = top_three(rows, day, floor)
            for rank, board in enumerate(top, 1):
                groups.append(
                    dict(
                        board,
                        kind=kind,
                        rank=rank,
                        source=source,
                        total=len(rows),
                        tied=tied if rank == 3 else [],
                    )
                )
        except (ValueError, TypeError, KeyError, AttributeError, OSError, RuntimeError):
            gaps.append(kind + "涨幅榜缺失、疑似截断或身份异常")
    pending = {}
    for group in groups:
        code = group["code"]
        snap, members = _stored(raw, code, day, True)
        if members:
            group.update(members=members, captured=snap["fetched_at"], origin="同日归档",
                         membership_source=snap.get("source"))
        elif live:
            pending[code] = group
    for backup in (False, True):
        if not pending:
            break
        if backup and day != shanghai_now().date().isoformat():
            break
        try:
            fetch = _backup_members if backup else tp.get_theme_member_snapshot
            res = fetch(day, list(pending))
            if res and res.success and res.source in MEMBER_SOURCES:
                for code, group in list(pending.items()):
                    try:
                        group.update(
                            members=_members(res.data, code, day),
                            captured=res.data["fetched_at"],
                            origin=res.source, membership_source=res.source,
                        )
                        del pending[code]
                    except (KeyError, TypeError, ValueError, AttributeError):
                        continue
        except Exception:
            # 未核实的板块逐项列入缺口，不能用旧名单替代。
            continue
    for group in groups:
        members = group.get("members")
        if not members:
            gaps.append(group["name"] + "缺同日成分")
            continue
        if len(members) != group["expected"]:
            gaps.append(f"{group['name']}成分 {len(members)} 与榜单 {group['expected']} 不符")
        for code, name in members.items():
            stock = universe.setdefault(code, {"code": code, "name": name, "boards": []})
            stock["boards"].append(group["name"])
            if name != stock["name"]:
                gaps.append(code + "跨板块简称冲突")
    return groups, universe, gaps


def platform(bars):
    """输入连续、截至当日的前复权 K 线，末根不参与平台形成。"""
    past, today = bars[:-1], bars[-1]
    highest = max(b["high"] for b in past)
    if round(today["close"] - highest, 8) <= 0:
        return None
    # 近期上影线试探后收回，不改变老平台起点。既往收盘站上过则已消耗资格。
    peak = max(b["high"] for b in past[:-59])
    start = next(i for i, b in enumerate(past) if b["high"] == peak)
    age = len(past) - start
    middle = past[start + 1 :]
    # 固定原锚点，不能将窗口截断的下跌行情改用后续较低的高点凑成平台。
    if start < 10:
        return None
    base = min(b["close"] for b in past[start - 10 : start])
    rise = round((peak / base - 1) * 100, 6)
    if rise < 5 or any(round(b["high"] - peak, 8) > 0 for b in middle[:5]):
        return None
    if any(round(b["close"] - peak, 8) > 0 for b in middle):
        return None
    declines = [round((1 - b["close"] / peak) * 100, 6) for b in middle]
    drawdown = max(declines)
    if not 5 <= drawdown <= 30:
        return None
    dip = next(i for i, decline in enumerate(declines) if decline >= 5)
    retest = next(
        (
            b
            for i, b in enumerate(middle)
            if i > dip and i + 1 >= 20 and round(b["high"] / peak, 10) >= 0.95
        ),
        None,
    )
    if not retest:
        return None
    return {
        "window": len(past),
        "level": peak,
        "window_high": highest,
        "peak_date": past[start]["trade_date"],
        "age": age,
        "rise_pct": rise,
        "drawdown_pct": drawdown,
        "retest_date": retest["trade_date"],
        "above_pct": round((today["close"] / peak - 1) * 100, 2),
        "above_window_pct": round((today["close"] / highest - 1) * 100, 2),
    }


def evaluate(rows, code, days, listed, *, context=False):
    """仅比较所需列。逐窗排除停牌、缺因子及同码同日冲突，不拼接缺口。"""
    valid, invalid = {}, set()
    allowed = set(days)
    for row in rows:
        day = date.fromisoformat(row["trade_date"]).isoformat()
        if row["ts_code"] != code or day not in allowed or day < listed:
            raise ValueError("日线身份错位")
        try:
            bar = dict(
                trade_date=day,
                **{
                    key: number(row[key], positive=True)
                    for key in (*OHLC_PRICE_KEYS, "vol", "adj_factor")
                },
            )
            if not (
                bar["low"]
                <= min(bar["open"], bar["close"])
                <= max(bar["open"], bar["close"])
                <= bar["high"]
            ):
                raise ValueError
            if valid.setdefault(day, bar) != bar:
                invalid.add(day)
        except (ValueError, KeyError, TypeError):
            invalid.add(day)
    missing, signals, checked = [], [], []
    for window in WINDOWS:
        dates = days[-window - 1 :]
        if listed > dates[0]:
            continue
        if len(dates) != window + 1 or any(d not in valid or d in invalid for d in dates):
            missing.append(window)
            continue
        series = [valid[d] for d in dates]
        adjusted = apply_qfq(series, series, keys=OHLC_PRICE_KEYS)
        if not adjusted:
            missing.append(window)
            continue
        checked.append(window)
        match = platform(adjusted)
        if match:
            signals.append(match)
            ma5 = mean(b["close"] for b in adjusted[-5:])
    evidence = {"checked": checked, "missing": missing, "listed": listed}
    if missing:
        evidence["invalid_dates"] = sorted(invalid)
        evidence["missing_dates"] = [d for d in days if d >= listed and d not in valid and d not in invalid]
    if signals:
        last = valid[days[-1]]
        if context:
            # 短窗也看至少一年，上市未满一年看上市以来。区间有缺口不得缩短。
            length = max(250, signals[-1]["window"])
            dates = [d for d in days[-length - 1 :] if d >= listed]
            if all(d in valid and d not in invalid for d in dates):
                series = [valid[d] for d in dates]
                evidence["_context"] = apply_qfq(series, series, keys=OHLC_PRICE_KEYS)
        evidence.update(
            close=last["close"],
            high=last["high"],
            signals=signals,
            volume_ratio=round(last["vol"] / mean(valid[d]["vol"] for d in days[-6:-1]), 2),
            ma5_bias_pct=round((last["close"] / ma5 - 1) * 100, 2),
        )
    return evidence


def daily(tp, code, days, listed, *, context=False, snapshots=None, universe=None, deadline=None, gaps=None):
    if listed > days[-121]:
        return {"checked": [], "missing": [], "listed": listed, "excluded": "上市不足120个前序交易日"}
    rows, supplemented = history_rows(
        tp, code, days, timeout=12, snapshots=snapshots, universe=universe, deadline=deadline, gaps=gaps
    )
    result = evaluate(rows, code, days, listed, context=context)
    if supplemented:
        result["close_source"] = "tushare:daily+adj_factor"
    return result


def scan_close(tp, day, cal, *, live, astra_network=None, before_review=None, expires=None):
    days, _ = scanner.resolve_open_dates_ending_at(tp, day, 501, cal_map=cal)
    if days[-1] != day:
        raise ValueError("开放日错位")
    try:
        with closing(get_readonly_connection()) as conn:
            raw, origin = archive(conn, day)
    except (ValueError, OSError, KeyError, sqlite3.Error):
        raw, origin = {}, None
    groups, pool, gaps = collect_boards(tp, day, raw, live)
    risk = SelectionRisk(day, "2015")
    pool = {c: r for c, r in pool.items() if not risk.excludes(c, r.get("name"))}
    listings = {}
    if pool:
        res = tp.get_stock_universe_as_of(day)
        if res.success:
            listings = {
                r["ts_code"]: date.fromisoformat(r["list_date"]).isoformat()
                for r in res.data
                if r["ts_code"] in pool
            }
    end = monotonic() + 600
    if expires is not None:
        end = min(end, expires)
    hits, records = [], []
    snapshots = {}
    for code, stock in sorted(pool.items()):
        if code not in listings:
            result = {"gap": "缺同日上市身份"}
        elif monotonic() >= end:
            result = {"gap": "超过采集时限"}
        else:
            try:
                result = daily(tp, code, days, listings[code], context=live, snapshots=snapshots, universe=pool,
                               deadline=end, gaps=gaps)
            except Exception as exc:  # noqa: BLE001 - 逐股隔离上游异常，不透出凭据。
                result = {"gap": "区间行情异常 " + type(exc).__name__}
        record = dict(stock, **result)
        records.append(record)
        if result.get("signals"):
            hits.append(record)
        if result.get("gap") or result.get("missing"):
            gaps.append(code + " " + (result.get("gap") or f"未核全窗口 {result['missing']}"))
    if live:
        if hits and before_review is not None:
            before_review()
        hits = astra.review_candidates(hits, gaps, astra_network, expires=expires)
    excluded = sum(bool(r.get("excluded")) for r in records)
    evaluated = sum(bool(r.get("checked")) and not r.get("missing") for r in records)
    partial = sum(bool(r.get("checked") and r.get("missing")) for r in records)
    supplemented = sum(bool(r.get("close_source")) for r in records)
    return {
        "supplemented_count": supplemented,
        "selection_risk": risk.audit,
        "boards": groups,
        "origin": origin,
        "gaps": gaps,
        "records": records,
        "hits": hits,
        "source": "Tushare 同花顺资金流榜、同日成分快照、stock_basic、stk_factor_pro 前复权"
        + ("，含同花顺开放平台成分" if any(g.get("membership_source") == HITHINK_SOURCE for g in groups) else "")
        + (f"，{supplemented} 只末日由同日 daily 与 adj_factor 核实" if supplemented else ""),
        "rules": RULES,
        "expected": len(pool),
        "evaluated": evaluated,
        "excluded": excluded,
        "partial": partial,
        "unknown": len(pool) - excluded - evaluated - partial,
    }


def minute_flags(bars, opening, pre_close, stock):
    """按已闭合的分钟柱分解条件。开盘及昨收来自同日行情，除权用昨收折算。"""
    opening = number(opening, positive=True)
    pre_close = number(pre_close, positive=True)
    if not all(b["vol"] > 0 and b["amount"] > 0 for b in bars):
        raise ValueError("分钟无成交，量价方向待核")
    low = min(opening, min(b["low"] for b in bars))
    early = bars[:5]
    first = next((i for i, b in enumerate(early) if b["low"] < opening), None)
    recovered = first is not None and any(b["close"] >= opening for b in early[first:])
    reds, greens, peaks, streak = [], [], [], []
    ladder = rising = False
    last = opening
    for bar in bars:
        price, vol = bar["close"], bar["vol"]
        if price > last:
            reds.append(vol)
            if not rising:
                peaks.append(price)
            rising = True
            peaks[-1] = price
            streak.append(vol)
            ladder |= len(streak) >= 3 and streak[-3] < streak[-2] < streak[-1]
        elif price < last:
            rising = False
            greens.append(vol)
            streak.clear()
        else:
            streak.clear()
        last = price
    scale = pre_close / stock["close"]
    level = stock["signals"][-1]["level"] * scale
    return {
        "minutes": len(bars),
        "opening": opening,
        "pre_close": pre_close,
        "low": low,
        "price": last,
        "adjusted_level": level,
        "above": last > level + 1e-8,
        "open_low": opening == low,
        "recovered": recovered,
        "gap_open": opening > stock["high"] * scale + 1e-8,
        "red_mean": mean(reds) if reds else None,
        "green_mean": mean(greens) if greens else None,
        "red_larger": mean(reds) > mean(greens) if reds and greens else None,
        "ladder": ladder,
        "peaks": peaks,
        "higher": peaks[-1] > peaks[-2] if len(peaks) >= 2 else None,
    }


def load_close(root, day, live):
    envelope = json.loads((root / day / "2015.json").read_text())
    parent = envelope["report"]
    if (
        scanner._canonical_json_sha256(parent) != envelope["sha256"]
        or parent["schema"] != (LIVE_SCHEMA if live else SCHEMA)
        or parent["date"] != day
        or parent["slot"] != "2015"
        or parent["live"] is not live
        or (live and parent["input_by"] not in ("codex_automation", "launchd"))
        or parent["status"] not in ("complete", "partial")
        or parent["hits"]
        != [r for r in parent["records"] if r.get("signals") and (not live or astra.approved(r))]
        or (live and any(r["review"]["end"] != day for r in parent["hits"]))
    ):
        raise ValueError("前日基准身份或内容不符")
    return parent, envelope["sha256"]


def monitor(tp, sp, day, slot, cal, root, live):
    prev, _ = scanner.resolve_prev_trade_date(tp, day, cal_map=cal)
    cutoff = slot[:2] + ":" + slot[2:]
    target = datetime.fromisoformat(day + "T" + cutoff).replace(tzinfo=SHANGHAI_TZ)
    if live and not target <= shanghai_now() < target + timedelta(minutes=5):
        return {"status": "source_failed", "previous": prev, "gaps": ["不在分钟复核采集窗口内"]}
    try:
        parent, checksum = load_close(root, prev, live)
    except (ValueError, OSError, KeyError, TypeError):
        return {"status": "source_failed", "previous": prev, "gaps": [prev + " 缺可验签的盘后基准"]}
    risk = SelectionRisk(day, slot)
    pool = risk.keep(parent["hits"])
    gaps = [] if parent["status"] == "complete" else ["前一开放日候选池仅部分覆盖"]
    references = {}
    if pool:
        result = (
            sp.get_realtime_quotes([r["code"] for r in pool])
            if live
            else tp.get_market_daily_quotes(day)
        )
        if result.success:
            references = scanner._quotes_by_code(result.data, day, kind="live" if live else "reference")
    items = []
    for stock in pool:
        code = stock["code"]
        try:
            if live and shanghai_now() >= target + timedelta(minutes=5):
                raise ValueError("超出采集窗口")
            quote = references[code]
            if live and (
                quote.get("quote_date") != day or not quote_is_fresh(quote, shanghai_now())[0]
            ):
                raise ValueError("开盘价未核验")
            response = sp.get_stock_minutes(code, day)
            fetched = shanghai_now()
            if live and fetched >= target + timedelta(minutes=5):
                raise ValueError("分钟回包超时")
            if not response.success:
                raise ValueError("分钟源失败")
            bars = normalize_minutes(response.data, code, day, cutoff)["rows"]
            flags = minute_flags(bars, quote["open"], quote["pre_close"], stock)
            items.append(
                dict(
                    code=code,
                    name=stock["name"],
                    boards=stock["boards"],
                    fetched_at=fetched.isoformat(),
                    reference_time=quote.get("quote_time"),
                    source=response.source,
                    bars=bars,
                    **flags,
                )
            )
        except (ValueError, TypeError, KeyError, AttributeError, OSError, RuntimeError) as exc:
            gaps.append(f"{stock['name']} {code} 开盘参考或分钟线未核全（{type(exc).__name__}）")
    return {
        "previous": prev,
        "selection_risk": risk.audit,
        "parent_sha256": checksum,
        "gaps": gaps,
        "items": items,
        "expected": len(pool),
        "no_eligible": parent["expected"] == parent["excluded"],
        "evaluated": len(items),
        "source": "新浪1分钟线，开盘和昨收取" + ("新浪行情" if live else "Tushare 日线"),
    }


def render(report):
    slot = report["slot"]
    lines = [
        f"# 鞠磊 0823 · {report['date']} {slot[:2]}:{slot[2:]} · "
        + ("定时观察" if report["live"] else "历史回放")
    ]
    status = report["status"]
    label = {"source_failed": "未核实", "partial": "部分覆盖", "complete": "核验完成"}[status]
    lines.append(f"[事实] {label}。{report.get('source', '')}")
    if report["live"]:
        lines.append("实际采集结束 " + report["collected_at"][11:19] + "，行情截止于标题时点。")
    if report.get("expected"):
        lines.append(f"已核全 {report['evaluated']}/{report['expected']} 只（已取得名单去重）。")
    if slot == "2015":
        if "excluded" in report:
            lines.append(
                f"上市不足 120 个前序交易日 {report['excluded']} 只，部分窗口可判 "
                f"{report['partial']} 只，未判定 {report['unknown']} 只。"
            )
        hits = report.get("hits", [])
        candidates = [r for r in report["records"] if r.get("signals")]
        if report["live"] and status == "source_failed":
            lines.append("## 初筛未能完成，未运行模型")
        elif report["live"]:
            scope = "已核样本中，" if status == "partial" else ""
            lines.append(
                f"## [判断] GPT-6.3 Astra 形态复核 · {scope}初筛 {len(candidates)} 只，次日监控 {len(hits)} 只"
            )
        else:
            lines.append("## [判断] 历史规则初筛（未调用模型）")
        if not report["expected"] and report.get("selection_risk", {}).get("excluded"):
            lines.append("选股风险过滤后无候选。")
        elif status == "complete" and report["expected"] == report["excluded"]:
            lines.append("无符合上市时长的样本。")
        elif not candidates:
            lines.append("无命中。" if status == "complete" else "未核全，不能确认无命中。")
        for r in candidates:
            p = r["signals"][-1]
            decision = ""
            if report["live"]:
                review = r["review"]
                label = review.get("verdict", "未完成")
                decision = f"【{label}】{review['reason']}。"
                if label == "成立":
                    decision += f"独立回试 {review['touch_date']}，纳入次日监控。"
                else:
                    decision += "未纳入次日监控。"
            lines.append(
                f"- **{r['name']} {r['code']}** · {'、'.join(r['boards'])} · {decision}"
                f"收盘 {r['close']:.2f}，高于候选前高 {p['level']:.3f} 约 {p['above_pct']:.2f}%，"
                f"高于前 {p['window']} 日最高 {p['window_high']:.3f} 约 {p['above_window_pct']:.2f}%。"
                f"前高 {p['peak_date']}，距今 {p['age']} 日，从此前十日最低收盘上涨 {p['rise_pct']:.1f}%，"
                f"回撤 {p['drawdown_pct']:.1f}%，{p['retest_date']} 再接近，"
                f"量比前五日均量 {r['volume_ratio']:.2f} 倍，MA5 乖离 {r['ma5_bias_pct']:+.2f}%。"
            )
        lines.append("## [事实] 同花顺行业与概念")
        for b in report.get("boards", []):
            count = str(len(b["members"])) if b.get("members") else "待核"
            tie = "，同涨幅未选 " + "、".join(t["name"] for t in b["tied"]) if b["tied"] else ""
            lines.append(
                f"- {b['kind']} {b['rank']} · {b['name']} {b['pct']:+.2f}% · "
                f"成分 {count}/{b['expected']}，榜单 {b['total']} 项{tie}"
            )
        lines.append("工程口径（非老师原定阈值） · " + RULES + "。")
    else:
        lines.append(f"## [事实] 复核 {report.get('previous', '待核')} 收盘首破名单")
        if status == "complete" and not report["expected"]:
            if report.get("selection_risk", {}).get("excluded"):
                lines.append("当日选股风险过滤后无候选。")
            else:
                lines.append("前日无符合上市时长的样本。" if report["no_eligible"] else "前日无命中。")
        for row in report.get("items", []):
            checks = [
                ("开盘最低", "open_low"),
                ("五分钟收复", "recovered"),
                ("跳空", "gap_open"),
                ("红量较大", "red_larger"),
                ("梯量", "ladder"),
                ("波峰抬高", "higher"),
            ]
            flags = "，".join(
                name + {True: "✓", False: "×", None: "待核"}[row[k]] for name, k in checks
            )
            lines.append(
                f"- **{row['name']} {row['code']}** · {row['minutes']} 分钟 · "
                f"现价 {row['price']:.2f}，折算前高 {row['adjusted_level']:.3f}，"
                + ("仍在平台上方" if row["above"] else "未站上平台")
                + "。\n  [判断] "
                + flags
            )
    if report["gaps"]:
        lines.append("## 待核")
        lines.extend("- " + g for g in report["gaps"])
    return "\n\n".join(lines) + "\n"


def run(tp, sp, day, slot, cal, *, live, root=ROOT, actor=None, astra_network=None, before_review=None):
    if slot not in SLOTS or not cal.get(day) or day > shanghai_now().date().isoformat():
        raise ValueError("日期或时点不符")
    if live != (day == shanghai_now().date().isoformat()):
        raise ValueError("回放限历史开放日，定时限上海当日")
    root = root / ("scheduled" if live else "replay-v2")
    if actor is not None and actor not in ("USER", "codex_automation", "launchd"):
        raise ValueError("缺少归档身份")
    if actor == "launchd" and not live:
        raise ValueError("定时入口不能回放")
    expires = None
    if live and slot == "2015":
        cutoff = datetime.fromisoformat(day + "T20:15").replace(tzinfo=SHANGHAI_TZ)
        expires = monotonic() + (cutoff + timedelta(minutes=30) - shanghai_now()).total_seconds()
        if actor is None:
            astra_network = None
            before_review = None
        elif actor not in ("codex_automation", "launchd") or not cutoff <= shanghai_now() < cutoff + timedelta(
            minutes=30
        ):
            raise ValueError("正式盘后归档限当日定时任务")
        elif astra_network is None:
            astra_network = astra.network_settings()
    folder = root / day
    path = folder / (slot + ".json")
    if actor and path.exists():
        raise FileExistsError("已有批次，禁止覆盖")
    data = (
        scan_close(
            tp,
            day,
            cal,
            live=live,
            astra_network=astra_network,
            before_review=before_review,
            expires=expires,
        )
        if slot == "2015"
        else monitor(tp, sp, day, slot, cal, root, live)
    )
    if "status" not in data:
        if slot == "2015":
            unknown = (data["unknown"] == data["expected"] if data["expected"]
                       else not data.get("selection_risk", {}).get("excluded"))
        else:
            unknown = data["expected"] and not data["evaluated"]
        data["status"] = "source_failed" if unknown else "partial" if data["gaps"] else "complete"
    report = dict(
        schema=LIVE_SCHEMA if live else SCHEMA,
        date=day,
        live=live,
        slot=slot,
        input_by=actor,
        collected_at=shanghai_now().isoformat(),
        **data,
    )
    markdown = render(report)
    summary = {
        "status": report["status"],
        "evaluated": report.get("evaluated"),
        "expected": report.get("expected"),
        "gaps": len(report["gaps"]),
    }
    observed = report.get("hits" if slot == "2015" else "items", [])
    if live and slot == "2015" and report["status"] == "source_failed":
        summary["astra"] = {"model": astra.MODEL, "status": "not_run", "reason": "初筛未能完成"}
    elif live and slot == "2015":
        reviews = [r["review"] for r in report["records"] if r.get("signals")]
        summary["astra"] = {
            "model": astra.MODEL,
            "candidates": len(reviews),
            "approved": len(observed),
            "rejected": sum(r.get("verdict") == "不成立" for r in reviews),
            "uncertain": sum(r.get("verdict") == "存疑" for r in reviews),
            "incomplete": sum(r["status"] != "complete" for r in reviews),
        }
    if observed or report["status"] == "complete":
        summary["stocks"] = [r["name"] + " " + r["code"] for r in observed]
    if not actor:
        return dict(summary, markdown=markdown)
    with lock(root, day + slot):
        if path.exists():
            raise FileExistsError("已有批次，禁止覆盖")
        envelope = {"report": report, "sha256": scanner._canonical_json_sha256(report)}
        scanner._atomic_write_text(folder / (slot + ".md"), markdown)
        scanner._atomic_write_text(
            path, json.dumps(envelope, ensure_ascii=False, allow_nan=False, indent=2)
        )
    return dict(summary, path=str(path.with_suffix(".md")))
