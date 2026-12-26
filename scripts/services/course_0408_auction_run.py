"""0408 一份事前名单，实时与事后回放始终分开。仅通过专用工具写入独立目录。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time
from pathlib import Path

from services import course_0408_auction as seeds
from services import course_0408_auction_metrics as metrics
from services import course_0408_auction_quotes as quotes
from services import course_0408_observe as obs
from services import course_opening_auction as existing
from services.board_break_intraday import store
from services.course_0408 import ERRORS, require, scan_day
from services.course_auction_ticks import capture_one
from services.intraday_events.evidence import calendar, digest, number
from services.intraday_events.limit_down_book import _read
from utils.realtime_quote import SHANGHAI_TZ

SCHEMA = "course-0408-auction-v2"


def in_morning(day, stamp):
    local = stamp.astimezone(SHANGHAI_TZ)
    return local.date().isoformat() == day and time(9, 42) <= local.time() < time(9, 45)


def _valid(value):
    try:
        return number(value, positive=True)
    except ERRORS:
        return None


def _reference(live, bar, snapshot):
    opens = [_valid(p) for p in (live.get("open"), bar.get("open"), snapshot.get("open"))]
    refs = [_valid(p) for p in (bar.get("pre_close"), snapshot.get("pre_close"))]

    def consistent(items):
        good = [v for v in items if v is not None]
        return good[0] if good and max(good) - min(good) < 0.005 else None

    return consistent(opens), consistent(refs)


def analyze(seed, live, bar, minute, history, cores, market, process, official, provenance):
    code = seed["code"]
    opening, ref = _reference(live, bar, market.get(code, {}))
    closes = _valid(bar.get("close"))
    intraday = metrics.minute_prices(live, minute)
    gaps = []
    if not opening or not ref:
        gaps.append("开盘价或参考昨收缺失、冲突")
    if intraday["conflicts"]:
        gaps.append("闭合分钟价格冲突")
    if any(intraday[k] is None for k in ("price_0935", "price_0940")):
        gaps.append("分钟价格未核全")
    if len(live["slots"]) != 4:
        gaps.append("未入原竞价名单" if live["listed"] is False else "原四槽未核全")
    if not process or process["minute_count"] != 10:
        gaps.append("竞价十分钟序列未齐")
    early = (provenance.get("early_print") or {}).get("trade")
    trade = (process or {}).get("trade") or early
    blocked = provenance.get("terminal_block")
    if not opening and any(_valid(src.get("open")) for src in (live, bar, market.get(code, {}))):
        blocked = blocked or "独立开盘价来源冲突"
    if (process or {}).get("trade_conflict"):
        blocked = blocked or "竞价成交与独立证据冲突"
    if (
        early
        and trade
        and (
            abs(early["price"] - trade["price"]) >= 0.005
            or early["lots"] != trade["lots"]
            or (opening and abs(early["price"] - opening) >= 0.005)
            or (
                trade.get("cross_checked")
                and (
                    early["volume_shares"] != trade["volume_shares"]
                    or abs(early["amount_cny"] - trade["amount_cny"]) > 1
                )
            )
        )
    ):
        blocked = "09:42 分笔与盘后成交冲突"
    elif early and trade and not trade.get("cross_checked"):
        trade = early
    if official and trade:
        shares = trade.get("volume_shares")
        if (
            abs(official["price"] - trade["price"]) >= 0.005
            or abs(official["volume_shares"] - trade["lots"] * 100)
            > (50 if code.startswith(("688", "689")) else 0)
            or (
                shares is not None
                and (
                    shares != official["volume_shares"]
                    or abs(official["amount_cny"] - trade["amount_cny"]) > 1
                )
            )
        ):
            blocked = "最终成交来源冲突"
    if blocked:
        gaps.append(blocked)
        provenance = dict(
            provenance,
            terminal_block=blocked,
            raw_final_am=live.get("final_am"),
            raw_final_pm=live.get("final_pm"),
        )
        live = dict(live, final_am=None, final_pm=None)
        trade = None
    elif not opening:
        provenance = dict(provenance, pending_open=True)
        live = dict(live, final_am=None, final_pm=None)
        trade = None
    elif official and not trade:
        trade = {
            "price": official["price"],
            "lots": official["volume_shares"] / 100,
            "volume_shares": official["volume_shares"],
            "amount_cny": official["amount_cny"],
            "cross_checked": False,
        }
    if not trade:
        gaps.append("缺有效 09:25 成交")
    elif not trade.get("cross_checked") and not official:
        gaps.append("09:25 仅核价与原始手数")
    elif not trade.get("cross_checked") and official["source"] == existing.HITHINK_SOURCE:
        gaps.append("09:25 同花顺终值已核价，缺独立量额互证")
    if len(history) != 5:
        gaps.append("前五日竞价手数不足")
    peer = metrics.resonance(code, seed, cores, market, live.get("price_0932"), ref)
    if peer["synchronous"] is None:
        gaps.append("同题材核心联动待核")
    return {
        "code": code,
        "name": seed["name"],
        "preferred": seed["preferred"],
        "opening": opening,
        "reference": ref,
        "close": closes,
        "live": live,
        "minute": minute,
        "intraday": intraday,
        "history": history,
        "auction": process,
        "official": official,
        "trade": trade,
        "recorded": metrics.direction(live["slots"]),
        "reconstructed": metrics.direction((process or {}).get("checkpoints", {})),
        "ratios": metrics.ratios(seed, trade, history),
        "peer": peer,
        "prices": metrics.prices(seed, opening, ref, intraday["price_0935"], intraday["price_0940"], closes),
        "evidence": provenance,
        "gaps": gaps,
    }


def read_core(root, day, packet, stage, gaps):
    """只采信当日四槽携带的事前名单。回放可以没有原名单，绝不倒签。"""
    try:
        doc = _read(root / "course-opening-auction/live" / day / "selection.json", day)
        sha, _codes = obs._selection(doc, day, packet["previous"])
        sel = doc["selection"]
        if stage != "replay":
            require(
                sel["weak_0408"]["sha256"] == digest(packet)
                and {x["code"] for x in sel["members"] if x.get("weak_0408")}
                == {x["code"] for x in packet["candidates"]},
                "0408 事前名单与联合名单不符",
            )
        cores = {r["code"] for r in sel["members"] if r.get("core") is True}
        return sha, cores
    except ERRORS:
        gaps.append("原竞价名单缺失、摘要或分组未核验")
        return None, set()


def _official(root, day, prior, sha, cutoff):
    if not sha:
        return {}
    try:
        doc = existing._read(root / "course-opening-auction" / (day + ".json"), day)
        require(
            doc
            and obs._selection(doc, day, prior)[0] == sha
            and doc["status"] in ("complete", "partial", "source_failed")
            and obs._clock(day, doc["captured_at"]) <= cutoff,
            "日档未到达",
        )
        finished = doc["latest_attempt"].get("finished_at")
        require(not finished or obs._clock(day, finished) <= cutoff, "日档回执迟到")
        return doc
    except ERRORS:
        return {}


def _match(doc, code, day, opening, cutoff):
    """没有日档时允许独立核验。已有相反证据时保留原值，但不得用补查覆盖。"""
    row = (doc.get("observations") or {}).get(code)
    evidence = {}
    if isinstance(row, dict):
        evidence["original"] = {
            k: row.get(k)
            for k in ("status", "trade_date", "source", "price", "volume_shares", "amount_cny", "acquired_at")
        }
    if code in (doc.get("auction_source_conflicts") or {}) or code in (doc.get("reference_conflicts") or {}):
        return None, dict(evidence, terminal_block="竞价日档成交来源或参考价冲突")
    if code in (doc.get("stock_gaps") or {}) and any(
        tag in str(doc["stock_gaps"][code]) for tag in ("冲突", "重复", "不一致")
    ):
        return None, dict(evidence, terminal_block="竞价日档校验冲突")
    if row is None:
        return None, evidence
    if isinstance(row, dict) and row.get("status") == "no_match":
        return None, dict(evidence, terminal_block="竞价日档明确未成交，停算量比")
    try:
        stamp = obs._clock(day, row["acquired_at"])
        price = number(row["price"], positive=True)
        shares = number(row["volume_shares"], positive=True)
        amount = number(row["amount_cny"], positive=True)
        require(
            row["status"] == "matched"
            and row["trade_date"] == day
            and (row.get("raw") or {}).get("ts_code", code) == code
            and doc.get("status") != "source_failed"
            and stamp <= cutoff
            and stamp.time() >= time(9, 25)
            and (not opening or abs(price - opening) < 0.005)
            and abs(price * shares - amount) <= max(1, shares * 0.005)
            and shares.is_integer(),
            "终值日期、价格或来源冲突",
        )
        if not opening:
            return None, dict(evidence, pending_open=True)
        return {
            "price": price,
            "volume_shares": int(shares),
            "amount_cny": amount,
            "acquired_at": row["acquired_at"],
            "source": row["source"],
        }, evidence
    except ERRORS:
        return None, dict(evidence, terminal_block="竞价日档成交未核准")


def _morning_rows(root, day, packet, sha, gaps):
    """晚间复用同一名单、同日实收的 09:42 凭证，不用晚间重查替换早盘记录。"""
    try:
        path = _cache_path(root, day, "morning", packet, {})
        saved = _cached(path, day, "morning")
        if not saved:
            gaps.append("缺当日 09:42 复核批次")
            return {}
        require(
            digest(saved["packet"]) == digest(packet)
            and saved["actual_selection_sha256"] == sha
            and in_morning(day, datetime.fromisoformat(saved["review_cutoff"])),
            "早盘批次与事前名单不符",
        )
        rows = {r["code"]: r for r in saved["rows"]}
        require(
            len(rows) == len(saved["rows"]) and set(rows) == {r["code"] for r in packet["candidates"]},
            "早盘逐股身份不符",
        )
        for code, row in rows.items():
            for source in [
                row.get("minute"),
                row["evidence"].get("early_print"),
                row["evidence"].get("early_conflict"),
            ]:
                if source:
                    require(
                        source["trade_date"] == day
                        and source["code"] == code
                        and in_morning(day, obs._clock(day, source["received_at"])),
                        "早盘回执错日、错股或迟到",
                    )
            if row.get("minute"):
                require(row["minute"]["sha256"] == digest(row["minute"]["rows"]), "分钟摘要错误")
        return rows
    except ERRORS:
        gaps.append("09:42 复核批次无法验证")
        return {}


def day_observations(root, day, stage, packet, today, age, actor, fetch, now, *, prior_replay=None):
    morning = stage == "morning"
    replay_mode = stage == "replay"
    prior = packet["previous"]
    candidates = packet["candidates"]
    deadline = datetime.fromisoformat(day + "T09:45:00+08:00") if morning else None
    cutoff = min(now(), datetime.fromisoformat(day + "T23:59:59+08:00"))
    if morning:
        require(in_morning(day, cutoff) and not today, "早盘时窗或输入不合规")
    gaps = []
    archived = {}
    if prior_replay:
        require(replay_mode and digest(prior_replay["packet"]) == digest(packet), "补取与原样本不符")
        archived = {r["code"]: r for r in prior_replay["rows"]}
        require(
            len(archived) == len(prior_replay["rows"]) and set(archived) == {c["code"] for c in candidates},
            "旧回放样本身份不符",
        )
    sha, cores = read_core(root, day, packet, stage, gaps)
    morning_rows = _morning_rows(root, day, packet, sha, gaps) if stage == "close" else {}
    doc = _official(root, day, prior, sha, cutoff)
    try:
        stamp, market = obs._opening(root, day, cutoff)
        opening_at = stamp.isoformat()
    except ERRORS:
        market = {}
        opening_at = None
        gaps.append("缺同日 09:32 实采快照")
    weak = obs.review_weak(root, day, prior, candidates, cutoff)
    gaps.extend(weak["gaps"])
    live_by_code = {r["code"]: r for r in weak["rows"]}

    def observe(seed):
        code = seed["code"]
        bar = {} if morning else today.get(code, {})
        saved = live_by_code[code]
        if not sha:
            saved = dict(saved, listed=None, slots={}, rising=None, final_am=None, final_pm=None)
        opening, _ = _reference(saved, bar, market.get(code, {}))
        official, terminal = _match(doc, code, day, opening, cutoff)
        raw = doc.get("auction_process", {}).get(code)
        diagnostics = []
        process = None
        history = seed.get("benchmark", {})
        earlier = morning_rows.get(code, {})
        minute = earlier.get("minute")
        if code in archived:
            previous = archived[code]
            minute = previous.get("minute")
            history = previous["history"]
            diagnostics.extend(previous["evidence"]["diagnostics"])
            saved_process = previous.get("auction")
            if saved_process:
                block = dict(
                    saved_process,
                    trade=saved_process["raw_trade"],
                    acquired_at=saved_process["requested_at"],
                    amount_conflict=saved_process.get("trade_conflict", False),
                )
                process = quotes.process(block, day, code, opening)
        if raw and not replay_mode:
            try:
                require(obs._clock(day, raw["received_at"]) <= cutoff, "来源晚于分析时点")
                process = quotes.process(raw, day, code, opening)
            except ERRORS:
                diagnostics.append("原竞价序列未通过校验")
        if (
            fetch
            and not morning
            and (not process or (not replay_mode and (process["minute_count"] != 10 or not process["trade"])))
        ):
            try:
                recovered = quotes.process(capture_one(day, code), day, code, opening)
                if process is None:
                    process = recovered
                elif not process.get("trade_conflict"):
                    check = {p["time"]: p for p in recovered["points"]}
                    if all(check.get(p["time"]) == p for p in process["points"]) and (
                        not process["trade"]
                        or (
                            recovered["trade"]
                            and process["trade"]["price"] == recovered["trade"]["price"]
                            and process["trade"]["lots"] == recovered["trade"]["lots"]
                        )
                    ):
                        process = recovered
                    else:
                        diagnostics.append("竞价重取与原件不一致，保留原件")
            except quotes.TRANSPORT_ERRORS as exc:
                diagnostics.append("历史竞价请求失败 " + type(exc).__name__)
        need_minute = not minute and (not saved.get("price_0935") or not saved.get("price_0940"))
        needed = (
            {d: p for d, p in seed["prior_opens"].items() if d not in history}
            if not morning and code not in archived
            else {}
        )
        early = earlier.get("evidence", {}).get("early_print")
        early_conflict = earlier.get("evidence", {}).get("early_conflict")
        if earlier.get("evidence", {}).get("terminal_block"):
            terminal.setdefault("terminal_block", "早盘成交冲突或未核准，保留原证据")
        # 同花顺终值是单一快照。沿用同一早盘连接核对分笔与腾讯量额，冲突交给 analyze 留证。
        dated_trade = (process or {}).get("trade")
        check_snapshot = (
            official
            and official["source"] == existing.HITHINK_SOURCE
            and not (dated_trade or {}).get("cross_checked")
        )
        need_print = (
            morning
            and opening
            and not terminal.get("terminal_block")
            and (check_snapshot or (not official and not dated_trade))
            and not (process or {}).get("trade_conflict")
        )
        if fetch and (need_minute or needed or need_print):
            try:
                extra = quotes.extras(
                    code,
                    needed,
                    day=day if need_minute or need_print else None,
                    age=age,
                    deadline=deadline,
                    verify_open=opening if need_print else None,
                )
                history = {**history, **extra["history"]}
                minute = minute or extra["minute"]
                early = early or extra.get("early_print")
                early_conflict = early_conflict or extra.get("early_conflict")
                diagnostics.extend(extra["errors"])
            except quotes.TRANSPORT_ERRORS as exc:
                diagnostics.append("分钟或基准失败 " + type(exc).__name__)
        if early_conflict:
            terminal["early_conflict"] = early_conflict
            terminal.setdefault("terminal_block", "09:42 分笔与开盘或腾讯量额冲突")
        row = analyze(
            seed,
            saved,
            bar,
            minute,
            history,
            cores,
            market,
            process,
            official,
            {"opening_at": opening_at, "diagnostics": diagnostics, "early_print": early, **terminal},
        )
        if not morning and row["close"] is None:
            row["gaps"].append("观察日收盘未核")
        return row

    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(observe, candidates))
    incomplete = packet["status"] != "complete" or gaps or any(r["gaps"] for r in rows)
    return {
        "schema": SCHEMA,
        "stage": stage,
        "trade_date": day,
        "input_by": actor,
        "packet": packet,
        "actual_selection_sha256": sha,
        "auction_receipt_sha256": doc.get("sha256"),
        "review_cutoff": cutoff.isoformat(),
        "recorded_at": now().isoformat(),
        "rows": rows,
        "gaps": gaps,
        "status": "partial" if incomplete else "complete",
    }


def _cached(path, d, stage):
    existing_doc = _read(path, d)
    if existing_doc:
        require(
            existing_doc.get("schema") == SCHEMA and existing_doc["stage"] == stage, "历史与实时批次身份不符"
        )
    return existing_doc


def _cache_path(root, d, stage, packet, today, *, include_minutes=True):
    base = Path(root) / seeds.DIRECTORY
    if stage == "replay":
        folder = Path(root) / "course-opening-auction"
        paths = [
            folder / (d + ".json"),
            *(folder / "live" / d).glob("*.json"),
            *(folder / "revisions" / d).glob("*.json"),
            *(Path(root) / "intraday-events" / d).glob("*/receipt.json"),
        ]
        if include_minutes:
            board = Path(root) / "board-break-intraday" / "live" / d
            for source in ("open-review-5m", "open-review"):
                for receipt in (board / source).glob("*/manifest.json"):
                    paths.extend((receipt, receipt.with_name("report.json"), receipt.with_name("report.md")))
        identity = {
            "schema": SCHEMA,
            "packet": digest(packet),
            "day_bars": {c["code"]: today.get(c["code"]) for c in packet["candidates"]},
            "evidence": {
                p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in paths
                if p.is_file()
            },
        }
        return base / "replay" / d / (digest(identity) + ".json")
    return base / "live" / d / (stage + ".json")


def _observe_once(root, d, stage, packet, today, age, actor, save, now):
    path = _cache_path(root, d, stage, packet, today)

    def build():
        cached = _cached(path, d, stage)
        if cached:
            require(digest(cached["packet"]) == digest(packet), "批次父样本冲突")
            return cached
        kwargs = {}
        if stage == "replay":
            # 补到正式分钟批次时，仅复用原回放留存的原始报价。逐股分钟和统计重新核验。
            prior = _cache_path(root, d, stage, packet, today, include_minutes=False)
            if prior != path and prior.is_file():
                kwargs["prior_replay"] = _cached(prior, d, stage)
        result = day_observations(root, d, stage, packet, today, age, actor, save, now, **kwargs)
        if stage == "replay":
            require(path == _cache_path(root, d, stage, packet, today), "回放期间来源发生变化")
        return seeds.publish(path, result) if save else result

    if not save:
        return build()
    with store.lock(path.parent, "build-" + path.stem):
        return build()


def _failed(stage, day, actor, reason, now):
    return {
        "schema": SCHEMA,
        "stage": stage,
        "trade_date": day,
        "input_by": actor,
        "packet": None,
        "recorded_at": now().isoformat(),
        "rows": [],
        "gaps": [reason],
        "status": "source_failed",
    }


def replay(conn, root, day, days, actor, save, now):
    current = now()
    require(
        datetime.fromisoformat(day + "T15:00:00+08:00") <= current and 1 <= days <= 20,
        "日期或区间超出回放范围",
    )
    cal = calendar(conn, day)
    require(cal["is_open"], "回放截至日不是开放日")
    dates = cal["history"][-days:] + [day]
    require(len(dates) == days + 1 and dates[-2] == cal["previous"], "严格开放日不完整")
    present = calendar(conn, current.date().isoformat())["dates"]
    results = []
    parent = None
    for i, d in enumerate(dates):
        try:
            scan, today = scan_day(conn, root, d, auction_context=True)
        except ERRORS:
            scan, today = None, {}
        if i:
            if not parent or parent["previous"] != dates[i - 1]:
                results.append(_failed("replay", d, actor, "严格前日分歧样本未核验", now))
            else:
                age = sum(
                    1 for date, opened in present.items() if opened and d < date <= current.date().isoformat()
                )
                results.append(_observe_once(root, d, "replay", parent, today, age, actor, save, now))
        try:
            parent = seeds.candidates(scan) if scan else None
        except ERRORS:
            parent = None
    return results


def current_day(conn, root, day, stage, actor, save, now):
    stamp = now()
    require(stage in ("morning", "close") and stamp.date().isoformat() == day, "实时入口只允许观察日当天")
    require(in_morning(day, stamp) if stage == "morning" else stamp.hour >= 15, "不在当日指定时段")
    cal = calendar(conn, day)
    require(cal["is_open"], "当日非开放日")
    try:
        packet = seeds.read_packet(root, day, cal["previous"])
    except ERRORS:
        return [_failed(stage, day, actor, "缺少合格的事前名单，未用盘后数据补造", now)]
    today = {}
    if stage == "close":
        try:
            _, today = scan_day(conn, root, day)
        except ERRORS:
            pass
    return [_observe_once(root, day, stage, packet, today, 0, actor, save, now)]
