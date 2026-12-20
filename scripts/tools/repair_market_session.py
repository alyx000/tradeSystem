"""单日行情事故恢复。仅修复下一开放日前、已补齐每日指标和成交榜的失败归档。"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from analyzers import (NodeSignalAnalyzer, StyleAnalyzer, board_break_feedback, consecutive_limit_down,
                       consecutive_pool, ipo_effect, limit_down_touch, low_price_effect, market_strength,
                       sector_increment, strong_stock_feedback, theme_launch, verified_limit_down,
                       zhong_prefix_effect)
from collectors.market import MarketCollector
from db.connection import get_connection, get_readonly_connection
from providers.base import DataResult
from services.market_timing import limit_down as timing
from utils.network_env import without_standard_http_proxy
from utils.post_archive import archive_lock, atomic_text
from utils.trade_date import verified_previous_session

TZ = ZoneInfo("Asia/Shanghai")
DB = ROOT / "data/trade.db"
DAILY = ROOT / "daily"


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def check_window(conn, day, now):
    limit_down_touch.closed_session(day, DB, now)
    cursor = date.fromisoformat(day) + timedelta(days=1)
    while cursor <= now.date():
        row = conn.execute("SELECT is_open FROM trade_calendar WHERE date=? AND exchange='SSE'",
                           (cursor.isoformat(),)).fetchone()
        require(row and row[0] == 0, "已跨开放日或日历缺失，禁止覆盖")
        cursor += timedelta(days=1)


def stored(conn, day, name):
    rows = conn.execute("""SELECT payload_json,payload_hash,row_count,provider FROM raw_interface_payloads
        WHERE biz_date=? AND target_date=? AND interface_name=? AND status='success'""",
                        (day, day, name)).fetchall()
    require(len(rows) == 1, f"{name} 原始回包不唯一")
    text, sha, count, source = rows[0]
    payload = json.loads(text)
    items = payload["rows"]
    require(digest(text.encode()) == sha and payload["biz_date"] == day
            and payload["provider"] == source and payload["interface_name"] == name
            and source == "tushare:" + name and len(items) == count > 0
            and len({r["ts_code"] for r in items}) == count
            and all(r["trade_date"] == day.replace("-", "") for r in items), f"{name} 日期或内容异常")
    return items


def load_archives(day, identity_path, industry_path, industry_sha):
    identity_bytes = identity_path.read_bytes()
    data = json.loads(identity_bytes)
    snap = data["snapshot"]
    require(snap["trade_date"] == day and snap["sources"]["identity"]["source"] == limit_down_touch.SOURCES["universe"]
            and snap["sources"]["identity"]["status"] == "success"
            and snap["sources"]["identity"]["fetched_at"][:10] == day, "缺事实日证券身份")
    st = snap["sources"]["st"]
    require(st["status"] == "success" and st["source"] == "tushare:stock_st"
            and st["fetched_at"][:10] == day, "缺当日ST凭证")
    industry_bytes = industry_path.read_bytes()
    industry = json.loads(industry_bytes)
    at = datetime.fromtimestamp(industry_path.stat().st_mtime, TZ)
    require(at.date().isoformat() == day and at.hour >= 15 and digest(industry_bytes) == industry_sha
            and industry["status"] == "ok" and len(industry["data"]) >= 5000, "行业归档日期或摘要错误")
    return (DataResult(data["raw_sources"]["identity"], limit_down_touch.SOURCES["universe"],
                       fetched_at=snap["sources"]["identity"]["fetched_at"]),
            DataResult(industry["data"], "tushare:index_member_all", fetched_at=at.isoformat()),
            DataResult(data["raw_sources"]["st"], st["source"], fetched_at=st["fetched_at"]),
            dict(identity=digest(identity_bytes), industry=industry_sha))


class SessionSources:
    """只向计算器暴露日期已锁定的输入。"""
    def __init__(self, values):
        self.values = values

    def call(self, method, *args):
        return self.values[(method, *args)]


def cross_check(quotes, basic):
    prices = {r["ts_code"]: r["close"] for r in basic}
    require(len(prices) == len(basic) == len(quotes)
            and prices == {r["ts_code"]: r["close"] for r in quotes}
            and all(0 < r["low"] <= r["close"] <= r["high"] and r["pre_close"] > 0
                    and abs((r["close"]/r["pre_close"]-1)*100-r["pct_chg"]) < .02 for r in quotes),
            "日线、每日指标与涨跌幅未逐股对齐")


def collect_inputs(conn, day, raw, provider, identity, industry, st):
    previous = verified_previous_session(conn, day)
    earlier = verified_previous_session(conn, previous)
    require(previous and earlier and raw["theme_launch"]["previous_date"] == previous, "交易日不连续")
    values = {("get_stock_universe_as_of", day): identity, ("get_stock_sw_industry_map",): industry}
    for d in (earlier, previous):
        values[("is_trade_day", d)] = DataResult(True, "SSE")
    for d in (previous, day):
        quotes = provider.get_market_daily_quotes(d)
        require(quotes.success and quotes.source == "tushare:daily" and quotes.data, f"{d} 日线不可用")
        cross_check(quotes.data, stored(conn, d, "daily_basic"))
        values[("get_market_daily_quotes", d)] = quotes
        values[("get_adj_factor", d)] = DataResult(stored(conn, d, "adj_factor"), "tushare:adj_factor")
        receipt = raw["theme_launch"]["evidence"]["amount_suspensions"][d]
        require(receipt["trade_date"] == d and receipt["source"] == "tushare:suspend_d", "缺停牌凭证")
        values[("get_suspend_list", d)] = DataResult(receipt["rows"], receipt["source"], fetched_at=receipt["received_at"])
    require(stored(conn, day, "stock_st") == st.data, "ST归档不一致")
    values[("get_stock_st", day)] = st
    values[("get_stock_limit_prices", day)] = provider.get_stock_limit_prices(day)
    return SessionSources(values)


def calculate(day, raw, registry, top):
    quotes = registry.call("get_market_daily_quotes", day)
    st = registry.call("get_stock_st", day)
    inputs, sources = verified_limit_down._inputs(registry, day, quotes, st)
    aligned = verified_limit_down.aligned(day, **inputs)
    down = verified_limit_down.closed_list(day, aligned)
    patch = dict(limit_down=down, limit_down_touch=limit_down_touch.calculate(day, aligned, down, sources))
    consecutive = consecutive_limit_down.collect(day, limit_down=down, daily_dir=DAILY, db_path=DB)
    MarketCollector._apply_limit_down_structure(patch, consecutive)
    patch["consecutive_pool"] = consecutive_pool.collect(day, limit_up=raw["limit_up"], quote_result=quotes)
    patch["low_price_effect"] = low_price_effect.collect_low_price_effect(
        registry, day, stock_st_result=st, limit_up_section=raw["limit_up"], limit_down_section=down, quote_result=quotes)
    suspension = raw["theme_launch"]["evidence"]["amount_suspensions"][day]
    common = dict(quote_result=quotes, suspension=suspension, db_path=DB)
    strength = market_strength.collect(registry, day, stock_st_result=st, **common)
    patch["market_strength"] = strength
    patch["zhong_prefix_effect"] = zhong_prefix_effect.calculate(day, dict(
        market_strength=strength, name_snapshot_date=day, quote_source=quotes.source,
        quote_fetched_at=quotes.fetched_at, quotes=quotes.data))
    patch["ipo_effect"] = ipo_effect.collect_ipo_effect(registry, day, stock_st_result=st, **common)
    increment = sector_increment.collect(registry, day, **common)
    patch["sector_increment"] = increment
    theme = raw["theme_launch"]
    patch["theme_launch"] = theme_launch.calculate(day, theme["previous_date"],
        dict(theme["evidence"], increment=increment), schema=theme["schema"])
    patch["strong_stock_feedback"] = strong_stock_feedback.collect(registry, day, daily_dir=DAILY, db_path=DB)
    patch["board_break_feedback"] = board_break_feedback.collect_board_break_feedback(
        registry, day, {**raw, **patch}, daily_dir=DAILY)
    style = dict(raw["style_factors"], board_break_feedback=StyleAnalyzer._build_board_break_feedback(patch))
    patch["style_factors"] = style
    advance = sum(r["pct_chg"] > 0 for r in quotes.data)
    decline = sum(r["pct_chg"] < 0 for r in quotes.data)
    n = len(quotes.data)
    patch["breadth"] = dict(advance=advance, decline=decline, flat=n-advance-decline, total=n,
                            advance_ratio=round(advance/decline, 2) if decline else None, _source=quotes.source)
    ranked = sorted(quotes.data, key=lambda r: (-r["amount"], r["ts_code"]))[:20]
    require(len(top) == 20 and all((s["code"], s["amount_billion"], s["close"]) ==
            (r["ts_code"], round(r["amount"]/1e5, 2), r["close"]) for s,r in zip(top, ranked)), "成交榜与日线未对齐")
    patch["top_volume_stocks"] = [{k: s[k] for k in ("rank", "code", "name", "amount_billion", "close", "change_pct")}
                                  for s in top]
    patch["node_signals"] = [v for v in raw["node_signals"] if v.get("type") != "breadth_extreme"]
    patch["node_signals"].extend(NodeSignalAnalyzer(ROOT)._check_breadth_extreme(patch, []))
    return patch, inputs


def load_target(conn, day):
    row = conn.execute("SELECT * FROM daily_market WHERE date=?", (day,)).fetchone()
    require(row, "缺原始盘后记录")
    top = conn.execute("SELECT stocks_json FROM daily_volume_concentration WHERE date=?", (day,)).fetchone()
    require(top, "缺成交额归档")
    return dict(row), json.loads(top[0])


def refresh_timing(conn, day, breadth):
    fact = timing.archive_fact(conn, day)
    require(fact["status"] == "verified", "择时跌停证据不足")
    rows = [dict(r) for r in conn.execute("SELECT * FROM market_timing_signal WHERE trade_date=?", (day,))]
    for row in rows:
        detail = json.loads(row["fractal_json"])
        detail.setdefault(timing.ORIGINAL_KEY, timing.recorded_row(row, day))
        detail[timing.SNAPSHOT_KEY] = fact
        conn.execute("""UPDATE market_timing_signal SET advance=?,decline=?,limit_down_count=?,fractal_json=?,
            updated_at=datetime('now') WHERE trade_date=? AND index_code=?""",
            (breadth["advance"], breadth["decline"], fact["count"], encode(detail), day, row["index_code"]))
    return rows


def commit_pair(conn, path, original, body):
    require(path.read_bytes() == original, "盘后归档并发变更")
    atomic_text(path, body)
    try:
        conn.commit()
    except BaseException:
        if path.read_bytes() == body.encode():
            atomic_text(path, original.decode())
        raise


def persist(day, path, original, target, patch, inputs, registry, summary):
    stamp = datetime.now(TZ).strftime("%Y%m%dT%H%M%S%f")
    run = ROOT/"data/reports/market-session-repair"/day/stamp
    with archive_lock(path), closing(get_connection(DB)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        check_window(conn, day, datetime.now(TZ))
        require(load_target(conn, day) == target, "库内盘后记录或成交榜并发变更")
        for d in (day, verified_previous_session(conn, day)):
            cross_check(registry.call("get_market_daily_quotes", d).data, stored(conn, d, "daily_basic"))
            require(registry.call("get_adj_factor", d).data == stored(conn, d, "adj_factor"), "复权因子变动")
        require(inputs["st"] == stored(conn, day, "stock_st"), "ST记录变动")
        env = yaml.load(original, Loader=yaml.CSafeLoader)
        db_env = json.loads(target[0]["raw_data"])
        for archive in (env, db_env):
            archive["raw_data"].update(patch)
        body = yaml.dump(env, Dumper=yaml.CSafeDumper, allow_unicode=True, sort_keys=False)
        require(json.loads(encode(yaml.load(body, Loader=yaml.CSafeLoader)["raw_data"])) == json.loads(encode(db_env["raw_data"])),
                "双写校验不一致")
        breadth = patch["breadth"]
        conn.execute("""UPDATE daily_market SET raw_data=?,limit_down_count=?,advance_count=?,decline_count=?,
                     market_breadth=?,top_volume_stocks=?,node_signals=? WHERE date=?""",
                     (encode(db_env),patch["limit_down"]["count_ex_st"],breadth["advance"],breadth["decline"],
                      encode(breadth),encode(patch["top_volume_stocks"]),encode(patch["node_signals"]),day))
        prior_timing = refresh_timing(conn, day, breadth)
        run.mkdir(parents=True, mode=0o700)
        atomic_text(run/"before.yaml", original.decode())
        atomic_text(run/"before-db.json", encode(dict(market=target[0], timing=prior_timing)))
        atomic_text(run/"sources.json", encode(dict(trade_date=day, inputs=inputs,
            evidence=[(key, value.to_dict()) for key,value in registry.values.items()])))
        summary.update(status="prepared", run=str(run), timing_rows=len(prior_timing),
                       before=digest(original), after=digest(body.encode()))
        atomic_text(run/"receipt.json", encode(summary))
        commit_pair(conn, path, original, body)
        summary["status"] = "persisted"
        atomic_text(run/"receipt.json", encode(summary))


def supplement(day, registry, run, actor):
    """仅允许新高基线从前一开放日推进一天。Top20反馈只补目标日。"""
    from cli import new_high
    from services.new_high import repo
    from services.top20_feedback_report import run_report

    with closing(get_readonly_connection(DB)) as conn:
        check_window(conn, day, datetime.now(TZ))
        prev = verified_previous_session(conn, day)
        require(prev and repo.get_latest_stats_date(conn) == repo.get_latest_watermark_date(conn)
                and repo.get_latest_stats_date(conn) in (prev, day), "新高基线未就绪")
    result = dict(date=day, input_by=actor, status="prepared", started_at=datetime.now(TZ).isoformat())
    path = run/"supplement.json"
    atomic_text(path, encode(result))
    result["top20"] = run_report(day, actor, registry=registry, root=ROOT, collect_history=False)
    atomic_text(path, encode(result))
    summary = new_high.run_for_post({}, day, registry=registry)
    result["new_high"] = {k:summary.get(k) for k in ("status","processed_dates","report_paths")}
    result["status"] = ("complete" if result["top20"]["status"] == "complete"
                        and summary["status"] in ("ok","already_complete") else "partial")
    atomic_text(path, encode(result))
    return result


def run(args):
    from main import setup_providers, load_config
    from db.connection import _DEFAULT_DB_PATH
    require(Path(_DEFAULT_DB_PATH).resolve() == DB.resolve(), '默认库与项目库不一致')
    day = args.date
    require(date.fromisoformat(day).isoformat() == day, "非法日期")
    path = DAILY/day/"post-market.yaml"
    original = path.read_bytes()
    env = yaml.load(original, Loader=yaml.CSafeLoader)
    raw = env["raw_data"]
    require(env["date"] == raw["date"] == day, "事实日错位")
    with closing(get_readonly_connection(DB)) as conn:
        check_window(conn, day, datetime.now(TZ))
        target = load_target(conn, day)
        db_env = json.loads(target[0]["raw_data"])
        require(db_env["date"] == day and db_env["raw_data"] == json.loads(encode(raw)), "双写源不一致")
        if raw["limit_down"]["status"] == "complete" and raw["low_price_effect"]["status"] == "complete":
            return dict(status="outside_incident_state", date=day)
        require(raw["limit_down"]["status"] == raw["market_strength"]["status"] ==
                raw["low_price_effect"]["status"] == "source_failed", "仅支持整表失败的原始事故")
        identity, industry, st, hashes = load_archives(day, args.identity, args.industry, args.industry_sha256)
        provider = setup_providers(load_config()).get_provider("tushare")
        provider.initialize()
        registry = collect_inputs(conn, day, raw, provider, identity, industry, st)
    patch, inputs = calculate(day, raw, registry, target[1])
    states = {k: v["status"] for k,v in patch.items() if isinstance(v, dict) and "status" in v}
    gaps = {k: (patch[k].get("gaps") or patch[k].get("errors") or patch[k].get("error"))
            for k,s in states.items() if s not in ("complete","empty","ok")}
    summary = dict(status="preview", date=day, input_by=args.input_by, checked_at=datetime.now(TZ).isoformat(),
                   archives=hashes, states=states, gaps=gaps, breadth=patch["breadth"],
                   limit_down=patch["limit_down"]["count_ex_st"], consecutive=patch["consecutive_limit_down"]["count"],
                   market=patch["market_strength"]["market"], blocks=list(patch))
    if args.apply:
        require(all(s in ("complete","empty","ok","partial") for s in states.values())
                and all(states[k]=="complete" for k in ("limit_down","consecutive_limit_down","low_price_effect",
                                                         "limit_down_touch","consecutive_pool"))
                and patch["market_strength"]["market"], "存在未恢复的核心指标，请先预览")
        persist(day, path, original, target, patch, inputs, registry, summary)
        if args.supplement:
            summary["supplement"] = supplement(day, registry, Path(summary["run"]), args.input_by)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--identity", type=Path, required=True)
    parser.add_argument("--industry", type=Path, required=True)
    parser.add_argument("--industry-sha256", required=True)
    parser.add_argument("--input-by", choices=["USER"], required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--supplement", action="store_true", help="写入成功后，用同批行情补当日成交榜反馈和历史新高")
    with without_standard_http_proxy():
        print(encode(run(parser.parse_args())))
