"""鞠磊 0408 盘后本地扫描。行情和成分都取信号日自己的档案。"""

import hashlib
import io
import json
import math
import pickle
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from analyzers.theme_launch import rankings
from analyzers.tracked_theme_members import _stored
from services.selection_risk import SelectionRisk
from services import course_0408_rules as rules
from services.course_0408_rules import Gap
from services.intraday_events import evidence
from services.string_yang.renderer import read_report_mainline
from tools.tgb_wide_range_archive import archived_day, checked_bytes, read_receipt
from utils.realtime_quote import SHANGHAI_TZ

REPORTS = Path(__file__).resolve().parents[2] / "data/reports"
MIN_ROWS = 4000
UNIVERSE = re.compile(r"(?:[03]\d{5}\.SZ|6\d{5}\.SH)")
FIELDS = [
    "open",
    "close",
    "high",
    "low",
    "vol",
    "amount",
    "adj_factor",
    "pre_close",
    "pct_chg",
]
ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    EOFError,
    sqlite3.Error,
    pickle.UnpicklingError,
    OverflowError,
)
SCANS = {
    "volume": rules.volume_cross,
    "weak": rules.weak_seed,
    "string": rules.string_yin,
    "reexpand": rules.reexpand,
}


def require(condition, message):
    if not condition:
        raise Gap(message)


def st_codes(frame, day, summary):
    frame = pd.DataFrame(frame)
    codes = set(frame.ts_code)
    require(
        len(codes) == len(frame) == summary["count"] > 0
        and frame.code.eq(frame.ts_code).all()
        and frame.trade_date.astype(str).eq(day.replace("-", "")).all()
        and {r["code"] for r in summary["stocks"]} <= codes,
        "风险警示名单缺失、错日或数量冲突",
    )
    return codes


def concentration(rows, amounts):
    """复核当天前 30 名的排名及金额，边界并列只接受同等金额。"""
    rows = rows[:30]
    codes = [r["code"] for r in rows]
    require(
        len(set(codes)) == 30
        and [r["rank"] for r in rows] == list(range(1, 31))
        and all(k in amounts for k in codes),
        "成交额前30不足、重复或排名错位",
    )
    require(
        [amounts[k] for k in codes] == sorted(amounts.values(), reverse=True)[:30]
        and all(
            math.isclose(float(r["amount_billion"]), amounts[r["code"]] / 1e5, abs_tol=0.005001) for r in rows
        ),
        "成交额排名或金额与日线冲突",
    )
    counts = Counter(r["industry"] for r in rows if r.get("industry") not in (None, "", "未分类"))
    return {
        "codes": codes,
        "industry": dict(counts.most_common()),
        "classified": sum(counts.values()),
        "highest": max(counts.values(), default=None),
    }


def limit_history(root, days, sources, gaps):
    """仅从本机固定位置读取同日已核对 SHA 的原件。清单中的路径只用于匹配文件名。"""
    day = days[-1]
    folder = root / "volume-buildup/runs" / day
    try:
        doc = json.loads((folder / "report.json").read_bytes())
        require(
            doc["date"] == day and doc["status"] in ("complete", "partial"),
            "涨跌停清单日期或状态异常",
        )
        hashes = {}
        for path, sha in doc["source_sha256"].items():
            name = Path(path).name
            if name.startswith("limits-"):
                require(name not in hashes, "涨跌停来源重复")
                hashes[name] = sha
    except ERRORS:
        gaps.append("无有效涨跌停价清单")
        return {}
    result, sources["limits"] = {}, {}
    for d in days:
        try:
            name = f"limits-{d}.pkl"
            raw = (folder / name).read_bytes()
            require(hashlib.sha256(raw).hexdigest() == hashes[name], "涨跌停来源摘要不符")
            frame = pd.DataFrame(pd.read_pickle(io.BytesIO(raw)))
            require(
                len(frame) >= MIN_ROWS
                and frame.ts_code.is_unique
                and frame.trade_date.astype(str).eq(d.replace("-", "")).all(),
                "涨跌停价错日或残缺",
            )
            result[d] = {
                s: (u, f)
                for s, u, f in frame[["ts_code", "up_limit", "down_limit"]].itertuples(index=False, name=None)
                if type(u) in (float, int) and type(f) in (float, int) and 0 < f < u < 99999
            }
            sources["limits"][d] = hashes[name]
        except ERRORS:
            gaps.append(f"{d} 涨跌停价未核验")
    return result


def load_quotes(root, days, raw, sources, gaps, tomorrow):
    day = days[-1]
    runs = root / "tgb-wide-range/runs"
    state, actual, path, attempts = archived_day(runs, day, day, 1, tomorrow)
    require(state == "collected" and actual == day, "当日日线归档不完整、日期不符或重试批次不唯一")
    folder = runs / path
    require(folder.resolve().is_relative_to((runs / day).resolve()), "当日归档路径不符")
    sources.update(quote_archive=path, attempts=attempts)
    if path != day:
        gaps.append("使用同日已核验重试日线，首次采集未通过")
    manifest = read_receipt(folder)
    verified = datetime.fromisoformat(manifest["verified_at"])
    require(
        manifest["market_date"] == manifest["run_date"] == day
        and manifest["status"] in ("complete", "partial")
        and manifest["history_calendar_complete"] == "true"
        and verified.tzinfo is not None
        and verified.astimezone(SHANGHAI_TZ).date().isoformat() == day,
        "日线来源日期或回执异常",
    )

    def frame(name):
        buf = checked_bytes(folder, name)
        sources[name] = hashlib.sha256(buf).hexdigest()
        return pd.read_pickle(io.BytesIO(buf))

    st = st_codes(frame("stock_st.pkl"), day, raw["stock_st"])
    basic = pd.DataFrame(frame("basic.pkl"))
    require(len(basic) >= MIN_ROWS and basic.ts_code.is_unique, "证券资料不足或重复")
    names = dict(zip(basic.ts_code, basic.name))
    df = pd.DataFrame(frame("daily.pkl"))
    require(
        df.trade_date.max() == day
        and df.trade_date.eq(day).sum() == int(manifest["market_rows"])
        and int(manifest["market_rows"]) >= MIN_ROWS,
        "日线观察日、行数不符或样本过少",
    )
    df = df.loc[df.trade_date >= days[0], ["ts_code", "trade_date", *FIELDS]].copy()
    require(
        set(df.trade_date) == set(days) and not df.duplicated(["trade_date", "ts_code"]).any(),
        "日线日期与开放日不符或代码重复",
    )
    for col in FIELDS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    valid = (
        np.isfinite(df[FIELDS]).all(axis=1)
        & df[FIELDS[:-1]].gt(0).all(axis=1)
        & (df.low <= df[["open", "close"]].min(axis=1))
        & (df.high >= df[["open", "close"]].max(axis=1))
    )
    require(valid[df.trade_date == day].all(), "当日价格、量额或复权因子异常")
    df = df.loc[valid & df.ts_code.str.fullmatch(UNIVERSE)]
    amounts = dict(df.loc[df.trade_date == day, ["ts_code", "amount"]].itertuples(index=False, name=None))
    universe = set(amounts) - st
    require(len(universe) >= MIN_ROWS, "沪深非ST行情样本不足")
    limits = limit_history(root, days, sources, gaps)
    history = defaultdict(dict)
    for row in df.loc[df.ts_code.isin(universe)].to_dict("records"):
        code, d = row["ts_code"], row["trade_date"]
        row["up_limit"], row["down_limit"] = limits.get(d, {}).get(code, (None, None))
        history[code][d] = row
    missing = sorted(k for k in names if UNIVERSE.fullmatch(k) and k not in st and k not in universe)
    sources.update(
        quote_rows=int(manifest["market_rows"]),
        st_rows=len(st),
        missing_quotes=missing,
        snapshot_status=manifest["status"],
    )
    if missing:
        gaps.append(f"证券快照内 {len(missing)} 只非ST缺当日行情（含可能停牌）")
    return names, history, amounts


def patterns(samples):
    out = {key: {"hits": [], "unknown": defaultdict(list)} for key in SCANS}
    out["volume"]["unconfirmed"] = []
    expected = 0
    for stock, bars in samples:
        expected += 1
        for key, compute in SCANS.items():
            group = out[key]
            try:
                hit = compute(bars)
                if hit:
                    t = bars[-1]
                    group["hits"].append(
                        dict(
                            stock,
                            **hit,
                            close=t["close"],
                            high=t["high"],
                            low=t["low"],
                            vol=t["vol"],
                            change=t["pct_chg"],
                            factor=t["adj_factor"],
                        )
                    )
            except Gap as exc:
                group["unknown"][str(exc)].append(stock["code"])
                if key == "volume" and rules.unconfirmed_cross(bars):
                    group["unconfirmed"].append(stock["code"])
    for group in out.values():
        unknown = dict(group["unknown"])
        evaluated = expected - sum(map(len, unknown.values()))
        group.update(
            expected=expected,
            evaluated=evaluated,
            unknown=unknown,
            status="source_failed" if not evaluated else "partial" if unknown else "complete",
        )
    return out


def _mainline(conn, root, day, raw, amounts, today, gaps, sources):
    report = {
        "top": None,
        "themes": [],
        "sectors": None,
        "concepts": None,
        "judgement": None,
    }
    try:
        row = conn.execute(
            "SELECT gain_universe_json FROM daily_volume_concentration WHERE date=?",
            (day,),
        ).fetchone()
        require(row and row[0], "缺成交额前30")
        report["top"] = concentration(json.loads(row[0]), amounts)
        sources["turnover"] = hashlib.sha256(row[0].encode()).hexdigest()
        if report["top"]["classified"] < 30:
            gaps.append("前30行业分类不全")
    except ERRORS:
        gaps.append("同日成交额前30缺失或与日线不符")
    try:
        j = read_report_mainline(day, root=root.parents[1])
        report.update(sectors=j.main_sectors, concepts=j.main_concepts, judgement=j.status)
        if j.degraded or j.source_errors or j.status != "llm":
            gaps.append("当日主线判断存在来源降级")
    except ERRORS:
        gaps.append("缺可核验的当日主线判断")
    try:
        section = raw["sector_increment"]
        require(
            section["trade_date"] == day and section["status"] in ("complete", "partial"),
            "行业错日",
        )
        entries = section["components"]
        industry = {r["ts_code"]: r["industry"] for r in entries}
        require(len(industry) == len(entries), "同日行业重复")
        if today.keys() - industry.keys():
            gaps.append("部分当日行业缺失")
    except ERRORS:
        industry = {}
        gaps.append("缺同日申万二级归属")
    groups = {}
    try:
        ranking = rankings(raw["limit_cpt_list"], day)
        official = {r["code"] for r in evidence.limit_rows(raw, day)}
        official = {k for k in official if UNIVERSE.fullmatch(k)}
        observed = {k for k, t in today.items() if t["up_limit"] and abs(t["close"] - t["up_limit"]) < 0.005}
        limits = observed & official
        conflicts = observed ^ official
        report["conflicts"] = sorted(conflicts)
        if conflicts:
            gaps.append("收盘涨停价与涨停名单有差异 " + "、".join(sorted(conflicts)))
        top = set(report["top"]["codes"]) if report["top"] else None
        for board in ranking:
            _, members = _stored(raw, board["code"], day)
            if not members:
                gaps.append(board["name"] + " 缺同日完整成分")
                continue
            group = set(members)
            groups[board["name"]] = group
            report["themes"].append(
                dict(
                    board,
                    members=len(group),
                    **rules.breadth(group, top, limits, today, conflicts),
                )
            )
    except ERRORS:
        gaps.append("题材榜、成分或涨停交叉校验未通过")
    if report["concepts"] and set(report["concepts"]) - groups.keys():
        gaps.append("主线概念仅匹配能核验同日成分的分支")
    report["status"] = (
        ("partial" if gaps else "complete") if report["themes"] or report["top"] else "source_failed"
    )
    return report, industry, groups


def scan_day(conn, root, day, *, auction_context=False, monitor_context=None):
    cal = evidence.calendar(conn, day)
    require(cal["is_open"], "信号日非开放日")
    days = cal["history"] + [day]
    raw, meta = evidence.archive(conn, day)
    sources, gaps = {"daily_market": meta}, []
    tomorrow = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    flag = conn.execute(
        "SELECT is_open FROM trade_calendar WHERE date=? AND exchange='SSE'", (tomorrow,)
    ).fetchone()
    require(flag and flag[0] in (0, 1), "日线回执所需的次日开放标记缺失")
    names, history, amounts = load_quotes(root, days, raw, sources, gaps, flag[0])
    today = {k: records[day] for k, records in history.items()}
    main_gaps = []
    main, industry, groups = _mainline(conn, root, day, raw, amounts, today, main_gaps, sources)
    main["gaps"] = main_gaps
    gaps.extend(main_gaps)
    sectors, concepts = main["sectors"], main["concepts"]

    def samples():
        for k, records in sorted(history.items()):
            sector = industry.get(k)
            tags = [name for name in concepts or [] if k in groups.get(name, set())]
            match = None
            if sectors is not None:
                if tags or sector in sectors:
                    match = True
                elif (sector or not sectors) and not (set(concepts) - groups.keys()):
                    match = False
            name = names.get(k)
            stock = {
                "code": k,
                "name": name if isinstance(name, str) else k,
                "industry": sector,
                "concepts": tags,
                "mainline": match,
            }
            yield stock, [records.get(d) for d in days]

    groups_out = patterns(samples())
    risk = SelectionRisk(day)
    for group in groups_out.values():
        group["hits"] = risk.keep(group["hits"])
    if monitor_context is not None:
        # 可选的只读截面仅交给同日四模式监控。原扫描及竞价名单的摘要不变。
        monitor_context.update(raw=raw, names=names, history=history, days=days,
                               industry=industry, groups=groups)
    if auction_context:
        # 只把前夜已知的可比对象带给次日竞价。不读取观察日成分或行情。
        from services import course_intraday_universe as universe

        narrow = {name: codes for name, codes in groups.items() if len(codes) <= universe.MAX_THEME_MEMBERS}
        try:
            cutoff = datetime.fromisoformat(tomorrow + "T00:00:00+08:00")
            tracked, _, _ = universe._tracked_groups(raw, day, cutoff, cal["previous"])
            for theme, members in tracked:
                narrow.setdefault(theme["name"], set(members))
        except universe.SOURCE_ERRORS:
            pass
        for hit in groups_out["weak"]["hits"]:
            records = history[hit["code"]]
            hit["open"] = records[day]["open"]
            hit["prior_opens"] = {d: records.get(d, {}).get("open") for d in days[-5:]}
            hit["peer_groups"] = {
                label: sorted(codes) for label, codes in narrow.items() if hit["code"] in codes
            }
    failed = all(v["status"] == "source_failed" for v in [main, *groups_out.values()])
    partial = gaps or any(v["status"] != "complete" for v in groups_out.values())
    report = dict(
        date=day,
        previous=cal["previous"],
        sources=sources,
        gaps=gaps,
        status="source_failed" if failed else "partial" if partial else "complete",
        mainline=main,
        selection_risk=risk.audit,
        **groups_out,
    )
    return report, today
