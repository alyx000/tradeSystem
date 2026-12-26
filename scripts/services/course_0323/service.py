"""0323 本地采集和回放。回放无网络，今日盘中冻结名单，盘后只对照同日快照。"""

import hashlib
import json
import math
import tempfile
from contextlib import closing
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from db.connection import get_readonly_connection
from services.selection_risk import SelectionRisk
from providers.sina_provider import _normalize_code
from services.course_0811 import open_days
from services.course_model_scanner import DEFAULT_ARCHIVE_ROOT, _canonical_json_sha256
from services.ma_breakout.detectors import is_ma_turning_up
from services.ma_breakout.scanner import load_former_leader_universe
from services.volume_record.service import run_lock
from utils.network_env import without_standard_http_proxy
from utils.realtime_quote import shanghai_now

from . import rules, sources

SCHEMA = "course-0323-v1"
TAIL = ("1430", "1450", "1455")
SLOTS = ("1030", *TAIL, "close")
REPORTS = DEFAULT_ARCHIVE_ROOT.parent


def _failed(message):
    return {"status": "source_failed", "gaps": [message]}


def _combined(parts):
    states = {x["status"] for x in parts}
    return states.pop() if len(states) == 1 else "partial"


def _rank(market, sw):
    if not market:
        return None
    try:
        return rules.leaderboard(market, sw)
    except sources.BAD_SOURCE:
        return rules.leaderboard(market, {})


def _pool(conn, day):
    stats = {}
    leaders = load_former_leader_universe(conn, day, stats=stats)
    if not leaders or stats["unresolved_leader_tracking"]:
        raise ValueError("历史龙头池为空或有无法核实的证券代码")
    return {_normalize_code(c): v.get("name") or "" for c, v in leaders.items()}


def _matches_original(hit, bars):
    # 验证原快照确实对应这 13 个历史开放日，防止换源、漏日后错把基准变动算成信号变化。
    if not max(hit["lines"].values()) < hit["amount"] <= bars[-1]["amount"] * 1.00001:
        return False
    # 原档保留当时涨跌幅和两根 MA4。用同日昨收还原盘中价，核实此前两步下降及当时转升。
    price = round(bars[-1]["pre_close"] * (1 + hit["pct_chg"] / 100), 2)
    turning, detail = is_ma_turning_up(bars[:-1] + [{"close": price}])
    if (
        not turning
        or not math.isclose(detail["ma_today"], hit["ma4_today"])
        or not math.isclose(detail["ma_prev"], hit["ma4_prev"])
    ):
        return False
    return all(
        math.isclose(
            (sum(b["amount"] for b in bars[-n:-1]) + hit["amount"]) / n,
            hit["lines"][str(n)],
            rel_tol=1e-8,
            abs_tol=1e-6,
        )
        for n in rules.WINDOWS
    )


def _evaluate(days, pool, bars_by_day, current, parents, original=None):
    items, missing = {}, {}
    for code, name in pool.items():
        bars = [bars_by_day[d].get(code) for d in days[:-1]] + [current.get(code)]
        absent = [d for d, b in zip(days, bars) if not b]
        if absent:
            missing[code] = "缺行情或报价无效 " + "、".join(absent)
        elif original and not _matches_original(original["hits"][code], bars):
            missing[code] = "原快照与日线 MA4、累计额或均额不符"
        else:
            items[code] = rules.wave_signal(code, name, bars, days)
    scope = "legacy" if original else "frozen"
    gaps = [f"{len(missing)} 只缺行情、历史或基准不一致"] if missing else []
    earlier = [p["wave"]["items"] for p in parents]
    movement = rules.changes(items, earlier, pool=pool) if items or not pool else None
    if original and movement:
        for key, record in movement.items():
            record["first_seen"] = None
            if key == "amount_above":
                record.update(
                    kept=record["hits"],
                    lost=sorted(items.keys() - set(record["hits"])),
                    unknown=sorted(missing),
                )
    return {
        "status": "source_failed" if missing and not items else "partial" if missing else "complete",
        "scope": scope,
        "gaps": gaps,
        "pool": pool,
        "original": original,
        "evaluated": len(items),
        "parents": [{"slot": p["slot"], "sha256": p["sha256"]} for p in parents],
        "missing": missing,
        "items": items,
        "changes": movement,
    }


def _read(folder, day, slot, live, *, actor=None):
    envelope = json.loads((folder / "report.json").read_bytes())
    report = envelope["report"]
    if (
        report["schema"] != SCHEMA
        or report["date"] != day
        or report["slot"] != slot
        or report["live"] is not live
        or (actor is not None and report["input_by"] != actor)
        or envelope["sha256"] != _canonical_json_sha256(report)
        or envelope["html_sha256"] != hashlib.sha256((folder / "index.html").read_bytes()).hexdigest()
    ):
        raise ValueError("本地报告身份或摘要不符")
    return report, envelope["sha256"]


def _parents(folder, day, slot):
    prior = []
    for label in TAIL:
        if label == slot:
            break
        path = folder / label
        if not path.exists():
            continue
        expected = "launchd" if folder.parent.name == "scheduled" else "USER"
        report, sha = _read(path, day, label, True, actor=expected)
        tape = report["days"][0]
        wave = tape["wave"]
        if (
            tape["date"] != day
            or wave["scope"] != "frozen"
            or wave["status"] not in ("complete", "partial")
            or wave["parents"] != [{"slot": p["slot"], "sha256": p["sha256"]} for p in prior]
            or (prior and wave["pool"] != prior[0]["wave"]["pool"])
        ):
            raise ValueError("同日批次交接或冻结名单不一致")
        prior.append({"slot": label, "wave": wave, "sha256": sha, "daily_sha": tape["history_sha256"]})
    return prior


def _run_wave(root, folder, conn, days, markets, history_sha, slot, live, quote_fetch):
    day = days[-1]
    try:
        parents = _parents(folder, day, slot)
        if any(p["daily_sha"] != history_sha for p in parents):
            return _failed("盘中历史日线摘要变化，暂停同池比较")
    except sources.BAD_SOURCE:
        return _failed("盘中批次校验失败，暂停对照")
    if parents:
        pool = parents[0]["wave"]["pool"]
    elif not live:
        return _original_check(root, days, markets)
    else:
        try:
            pool = _pool(conn, day)
        except ValueError:
            return _failed("近 60 日人工龙头名单不完整，暂停盘中扫描")
    if slot in TAIL:
        try:
            resp = quote_fetch(sorted(pool))
            current = sources.live_quotes(resp, pool, sources.stamp(day, slot), shanghai_now())
        except Exception as exc:  # noqa: BLE001 - 上游异常正文可能含凭据。
            return _failed(f"实时行情失败或超过时窗（{type(exc).__name__}）")
    else:
        current = markets[day]
        if not current:
            return _failed("缺同日正式日线，无法确认收盘")
    risk = SelectionRisk(day, slot if slot != "close" else None)
    eligible = {c: n for c, n in pool.items() if not risk.excludes(c, n)}
    result = _evaluate(days, eligible, markets, current, parents)
    # 保留冻结的原始分母，下一时槽按原池验签，再按当时已知风险重筛。
    return dict(result, pool=pool, selection_risk=risk.audit)


def _original_check(root, days, markets):
    """独立对照原 14:50 扫描，不与同日另一次取价混作同一批。"""
    day = days[-1]
    if not markets[day]:
        return _failed("缺同日正式日线，无法确认收盘")
    try:
        original = sources.legacy_snapshot(root, day)
    except sources.BAD_SOURCE:
        return _failed("缺可核验的 14:50 原始名单，拒绝用当前龙头池倒推")
    pool = {code: h["name"] for code, h in original["hits"].items()}
    risk = SelectionRisk(day, "1450")
    eligible = {c: n for c, n in pool.items() if not risk.excludes(c, n)}
    result = _evaluate(days, eligible, markets, markets[day], [], original)
    return dict(result, pool=pool, selection_risk=risk.audit)


def _fresh_close(day, previous, provider_factory):
    """当日尚无夜间归档时，单独读取正式日线和当日行业。"""
    try:
        tp = provider_factory()
        result = tp.get_market_daily_quotes(day)
        if not result.success or result.source != "tushare:daily" or not previous:
            raise ValueError("日线或对照来源缺失")
        current = rules.market_rows(result.data, day)
        if not rules.exchange_coverage(current, previous):
            raise ValueError("交易所覆盖异常")
        source = {
            "source": result.source,
            "sha256": _canonical_json_sha256(current),
            "captured_at": shanghai_now().isoformat(),
        }
    except Exception:  # noqa: BLE001 - 隔离日线来源，首小时仍可独立验收。
        return ({}, None), ({}, None)
    try:
        sw = tp.get_stock_sw_industry_map()
        if not sw.success or sw.source != "tushare:index_member_all" or not isinstance(sw.data, dict):
            raise ValueError("行业来源异常")
        mapping = (
            sw.data,
            {
                "source": sw.source,
                "sha256": _canonical_json_sha256(sw.data),
                "captured_at": shanghai_now().isoformat(),
            },
        )
    except Exception:  # noqa: BLE001 - 行业查询失败，保留日线和前十换位。
        mapping = {}, None
    if shanghai_now().date().isoformat() != day:
        return ({}, None), ({}, None)
    return (current, source), mapping


def live_folder(root, day):
    """回看时优先核实正式采样。没有正式任务的旧日才读取原手工实采。"""
    base = root / "course-models" / "0323"
    official = base / "scheduled" / day
    return official if official.is_dir() else base / "live" / day


def _collect(root, conn, opened, count, slot, live, quote_fetch, provider_factory, *, scheduled=False):
    receipts = {}

    @lru_cache(maxsize=15)
    def read_market(d):
        try:
            rows, receipt = sources.daily(root, d)
            receipts[d] = receipt
            return rows
        except sources.BAD_SOURCE:
            return {}

    @lru_cache(maxsize=2)
    def read_sw(d):
        try:
            return sources.industries(root, d)
        except sources.BAD_SOURCE:
            return {}, None

    output = []
    for i in range(len(opened) - count, len(opened)):
        day, previous = opened[i], opened[i - 1]
        parts = {}
        tape = {"date": day, "previous": previous}
        if slot in ("1030", "close"):
            parts["hour"] = sources.first_hour(root, previous, day)
        if slot != "1030":
            days = opened[i - 13 : i + 1]
            markets = {d: read_market(d) for d in days[:-1]}
            sha = {d: receipts[d]["sha256"] if d in receipts else None for d in days[:-1]}
            tape["history_sha256"] = sha
            if slot == "close":
                if (
                    live
                    and not scheduled
                    and not (root / "volume-buildup" / "runs" / day / "report.json").exists()
                ):
                    with without_standard_http_proxy():
                        (current, receipt), (sw, sw_receipt) = _fresh_close(
                            day, markets[previous], provider_factory
                        )
                    if receipt:
                        receipts[day] = receipt
                else:
                    current = read_market(day)
                    sw, sw_receipt = read_sw(day)
                prior = markets[previous]
                if not rules.exchange_coverage(prior, markets[days[-3]]):
                    prior = {}
                if not rules.exchange_coverage(current, prior):
                    current = {}
                # 不修改日线缓存。收盘用同日名称判定 ST，名单名称仅兜底。
                markets[day] = {}
                for code, bar in current.items():
                    info = sw.get(code)
                    name = info.get("name") if isinstance(info, dict) else None
                    markets[day][code] = {**bar, "name": name.strip() if isinstance(name, str) else ""}
                old_sw, old_receipt = read_sw(previous)
                tape["industry_receipts"] = {day: sw_receipt, previous: old_receipt}
                if current:
                    parts["ranking"] = rules.concentration(_rank(current, sw), _rank(prior, old_sw))
                    parts["ranking"]["market_count"] = len(current)
                else:
                    parts["ranking"] = _failed("当日日线未取得或日期、摘要、覆盖不符")
            folder = root / "course-models" / "0323" / ("scheduled" if scheduled else "live") / day
            if not live:
                folder = live_folder(root, day)
            parts["wave"] = _run_wave(root, folder, conn, days, markets, sha, slot, live, quote_fetch)
            if slot == "close" and parts["wave"].get("scope") == "frozen":
                tape["original_check"] = _original_check(root, days, markets)
        output.append(dict(**tape, **parts, status=_combined(parts.values())))
    return output, receipts


def _valid_time(day, slot, live, now):
    if live:
        if day != now.date().isoformat():
            raise ValueError("仅上海当日可做实时观察")
        if slot == "close":
            return now >= sources.stamp(day, "1505")
        start = sources.stamp(day, slot)
        return start <= now < start + timedelta(minutes=6 if slot == "1030" else 2)
    if day >= now.date().isoformat() or slot in TAIL:
        raise ValueError("回放只支持历史日首小时或盘后")
    return True


def _persist(folder, report, html):
    """先写临时目录再整体发布。完整盘中样本不可覆盖，失败及回放保留分批证据。"""
    day, slot, live = report["date"], report["slot"], report["live"]
    sha = _canonical_json_sha256(report)
    if slot == "weekly":
        # 周线仅读封存数据，允许补齐周内归档后再次核对，保留所有版本。
        folder = folder / f"weekly-{len(report['days'])}" / sha
    elif live and (
        slot == "all"
        or slot == "1030"
        and report["input_by"] == "launchd"
        and report["days"][0]["hour"].get("today")
    ):
        # 上一日档案缺失不应触发今日有效首小时的多次归档。
        folder = folder / slot
    elif live and (
        report["status"] == "source_failed" or (report["status"] == "partial" and slot not in TAIL)
    ):
        folder = folder / "attempts" / slot / sha
    elif live:
        folder = folder / slot
    else:
        folder = folder / f"{slot}-{len(report['days'])}" / sha
    data = html.encode()
    if not folder.exists():
        envelope = {"report": report, "sha256": sha, "html_sha256": hashlib.sha256(data).hexdigest()}
        folder.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
            staging = Path(temp) / "report"
            staging.mkdir()
            (staging / "report.json").write_text(
                json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False)
            )
            (staging / "index.html").write_bytes(data)
            staging.rename(folder)
    _, verified = _read(folder, day, slot, live)
    if verified != sha:
        raise ValueError("同批已有其他报告，保留原件")
    return str(folder / "index.html")


def run(
    day,
    slot="close",
    *,
    live=False,
    count=1,
    actor=None,
    root=REPORTS,
    db_path=None,
    quote_fetch=None,
    provider_factory=None,
):
    scheduled = actor == "launchd"
    if (
        slot not in SLOTS
        or actor not in (None, "USER", "launchd")
        or scheduled
        and (not live or slot == "close")
        or date.fromisoformat(day).isoformat() != day
        or not 1 <= count <= 60
        or (live or slot != "close")
        and count != 1
    ):
        raise ValueError("时点、身份、范围或日期无效")
    now = shanghai_now()
    if not _valid_time(day, slot, live, now):
        return {"status": "outside_window"}
    folder = (
        root / "course-models" / "0323" / ("scheduled" if scheduled else "live" if live else "replay") / day
    )
    with closing(get_readonly_connection(db_path)) as conn:
        opened = open_days(conn, day, count + (13 if slot != "1030" else 1))
        if not opened:
            return {"status": "market_closed"}
        with run_lock(folder, dry_run=not actor):
            if live and actor and (folder / slot).exists():
                report, _ = _read(folder / slot, day, slot, True, actor=actor)
                return dict(**report, path=str(folder / slot / "index.html"), reused=True)
            items, receipts = _collect(
                root, conn, opened, count, slot, live, quote_fetch, provider_factory, scheduled=scheduled
            )
            report = {
                "schema": SCHEMA,
                "date": day,
                "slot": slot,
                "live": live,
                "input_by": actor,
                "days": items,
                "daily_receipts": receipts,
                "status": _combined(items),
            }
            if live:
                report.update(started_at=now.isoformat(), collected_at=shanghai_now().isoformat())
            if actor:
                from .html_report import render

                report["path"] = _persist(folder, report, render(report))
            return report
