"""股票开盘集合撮合结果。严格事前选样，只用专用成交来源，不读09:30分钟。"""
from __future__ import annotations

from contextlib import closing, nullcontext
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import sqlite3
import socket

from analyzers import tracked_theme_members
from db.connection import get_readonly_connection
from providers.base import DataResult
from services import course_intraday_universe as universe
from services.board_break_intraday import data, store
from services.course_core_minutes import _daily_rows
from services.handwritten_review import DEFAULT_ARCHIVE, load_entry_before
from services.volume_record.service import atomic_write

ROOT = Path(__file__).resolve().parents[2] / "data/reports/course-opening-auction"
SCHEMA = "course-opening-auction-v1"
SOURCE = "tushare:stk_auction"
HITHINK_SOURCE = "hithink:auction_snapshot"
DOC = "https://tushare.pro/document/2?doc_id=369"
FIELDS = "ts_code,trade_date,price,vol,amount,pre_close"
ERRORS = (ValueError, KeyError, TypeError, OSError, sqlite3.Error)


def select(conn, day, cal):
    prior = cal["previous"]
    cutoff = datetime.combine(date.fromisoformat(day), time(9, 15), data.TZ)
    base = universe.build_universe(conn, day, cutoff_time=time(9, 15))
    gaps, sources, members = [], {"core_selection": base["source"], "core_selection_sha": base["sha256"]}, {}
    # No peer is implied by a lone stock in this list. Match groups against the complete prior limit-up list below.
    def add(code, name, core=False, group=None):
        item = members.setdefault(code, dict(code=code, name=name, core=False, previous_limit_up=None, groups=[]))
        item["core"] = item["core"] or core
        if group and group not in item["groups"]:
            item["groups"].append(group)
    for item in base["members"]:
        if item["role"] == "core":
            add(item["code"], item["name"], core=True)
    cores = set(members)
    if not cores:
        gaps.append("无可核验的事前核心")
    def seal():
        rows = sorted(members.values(), key=lambda r:r["code"])
        obj = dict(trade_date=day, as_of_date=prior, cutoff_at=cutoff.isoformat(), members=rows,
                   sources=sources, source_limitations=base["gaps"], gaps=gaps)
        return dict(**obj, sha256=data.digest(obj))
    try:
        raw, names, by_name, sources["identity"] = universe._previous_market(conn, prior, cutoff)
        limit_rows = data.limit_rows(raw, prior)
        limits = {r["code"]:r["name"] for r in limit_rows if names.get(r["code"]) == r["name"]}
        sources["limits"] = dict(trade_date=prior, source=raw["limit_up"]["_source"],
                                 rows=len(limit_rows), sha256=data.digest(limit_rows))
        conflicting = {r["code"] for r in limit_rows if r["code"] in names and names[r["code"]] != r["name"]}
        if conflicting:
            gaps.append(f"昨日涨停样本有{len(conflicting)}只证券名称与同日身份冲突，保留未知")
        for code in cores - conflicting:
            members[code]["previous_limit_up"] = code in limits
    except universe.SOURCE_ERRORS as exc:
        gaps.append("昨日涨停/身份样本未核验：" + str(exc))
        return seal()

    def add_group(label, group, origin, *, explicit=False):
        matching = sorted(c for c in cores if group.get(c) == names.get(c))
        if not matching and not explicit:
            return
        descriptor = dict(name=label, source=origin, core_codes=matching, explicitly_tracked=explicit)
        for code in sorted(limits.keys() & group.keys()):
            if group[code] == limits[code]:
                add(code, limits[code], group=descriptor)
                members[code]["previous_limit_up"] = True
    try:
        groups, sources["ranked_theme_members"], misses = universe._theme_groups(raw, prior, cutoff)
        gaps.extend(misses)
        for theme, group in groups:
            add_group(theme["name"], group, "prior_theme_members")
    except universe.SOURCE_ERRORS as exc:
        gaps.append("昨日题材成员未核验：" + str(exc))
    if tracked_theme_members.KEY in raw:
        try:
            groups, sources["tracked_theme_members"], misses = universe._tracked_groups(
                raw, prior, cutoff, cal["history"][-2])
            gaps.extend(misses)
            for theme, group in groups:
                add_group(theme["name"], group, "prior_tracked_theme_members", explicit=True)
        except universe.SOURCE_ERRORS as exc:
            gaps.append("指定题材成员未核验：" + str(exc))
    # Prior written small groups can supplement missing structured constituents.
    try:
        entry, _, _ = load_entry_before(Path(DEFAULT_ARCHIVE) / prior, cutoff)
        _, _, manual = universe._handwritten(entry, by_name)
        meta = entry["meta"]
        if datetime.fromisoformat(meta["recorded_at"]).astimezone(data.TZ).date().isoformat() < prior:
            raise data.EvidenceError("手写分组记录早于事实日")
        sources["manual_groups"] = {k:meta[k] for k in ("recorded_at", "source_sha256", "supplement_sha256")}
        _, basis = tracked_theme_members._requests(entry) if tracked_theme_members.theme_table(entry) else ([], None)
        if basis == "handwritten_theme_table":
            from services.course_theme_roster import table_groups
            for group in table_groups(conn, prior, cutoff, entry, sources["manual_groups"]).values():
                add_group(group["name"], group["members"], "prior_handwritten_theme_table", explicit=True)
        for label, group_names in manual.items():
            group = {by_name[n][0]:n for n in group_names if len(by_name.get(n, [])) == 1}
            add_group(label, group, "prior_handwritten_named_group")
    except universe.SOURCE_ERRORS as exc:
        gaps.append("前夜手写同组名单未核验：" + str(exc))
    for core in base["members"]:
        for peer in core.get("comparisons", []):
            if core["code"] in cores:
                code = peer["code"]
                add_group(peer["theme"], {c:names[c] for c in (core["code"],code) if c in names},
                          "prior_named_pair:" + peer["source"])
    return seal()


def fetch(day, code=None):
    """沿用项目固定镜像传输，不将异常响应、账号或密钥写入回执。"""
    from providers.tushare_transport import TushareMirrorClient
    from requests import RequestException
    token = os.environ.get("TUSHARE_TOKEN")
    if not token:
        raise data.EvidenceError("TUSHARE_TOKEN 未配置")
    try:
        params = {"trade_date": day.replace("-", "")}
        if code is not None:
            params["ts_code"] = code
        df = TushareMirrorClient(token, timeout=15).query("stk_auction", fields=FIELDS, **params)
        return df.to_dict("records")
    except (RequestException, RuntimeError, ValueError, KeyError) as exc:
        reason = "当日竞价接口权限未开通" if any(t in str(exc).lower() for t in ("权限","积分","permission")) else type(exc).__name__
        causes = [exc]
        for cause in causes:
            for nested in (cause.__cause__, cause.__context__, getattr(cause, "reason", None)):
                if isinstance(nested, BaseException) and nested not in causes:
                    causes.append(nested)
        if any(isinstance(cause, socket.gaierror) for cause in causes):
            reason = "镜像域名解析失败"
        raise data.EvidenceError(f"stk_auction 请求失败（{reason}）") from None


def _query_scope(day, pending, query, query_code, attempt, problems):
    requests = attempt["requests"] = []
    trading_day = day.replace("-", "")

    def request(code=None):
        params = {"trade_date": trading_day}
        if code:
            params["ts_code"] = code
        receipt = {"params": params, "rows": None, "status": "source_failed"}
        requests.append(receipt)
        try:
            rows = query(day) if code is None else query_code(day, code)
            if not isinstance(rows, list):
                raise data.EvidenceError("集合竞价回复结构异常")
            receipt["rows"] = len(rows)
            for row in rows:
                if not isinstance(row, dict) or row.get("trade_date") != trading_day or not row.get("ts_code"):
                    raise data.EvidenceError("集合竞价响应日期或结构不符")
                if code and row.get("ts_code") != code:
                    raise data.EvidenceError("定向竞价响应代码不符")
            receipt["status"] = "received" if rows else "empty"
            return rows
        except (ValueError, OSError, RuntimeError) as exc:
            receipt["reason"] = str(exc)
            raise

    rows = request()
    attempt["source_rows"] = len(rows)
    selected = {}
    for row in rows:
        code = row.get("ts_code")
        if code in pending:
            if code in selected:
                problems[code] = "同一证券记录重复"
            selected[code] = row
    # 达到接口上限也不丢已到且唯一的观察。整源失败/空回复不会放大成逐股调用。
    attempt["day_response_at_limit"] = len(rows) >= 8000
    if (selected or attempt["day_response_at_limit"]) and query_code is not None:
        for code in sorted(pending - selected.keys()):
            try:
                reply = request(code)
            except (ValueError, OSError, RuntimeError) as exc:
                problems[code] = str(exc)
                attempt["targeted_stop_reason"] = str(exc)
                break
            if reply:
                selected[code] = reply[0]
                if len(reply) != 1:
                    problems[code] = "同一证券记录重复"
    attempt["matched_scope_rows"] = len(selected)
    attempt["status"] = "received" if rows else "empty"
    return selected


def _decimal(value):
    try:
        num = Decimal(str(value))
        if not num.is_finite() or num < 0:
            raise ValueError
        return num
    except (InvalidOperation, ValueError):
        raise data.EvidenceError("成交字段含非法数值") from None


def _trade(row):
    vol = _decimal(row.get("vol"))
    amount = _decimal(row.get("amount"))
    if vol != int(vol):
        raise data.EvidenceError("成交股数非整数")
    if not vol and not amount:
        raw_price = row.get("price")
        if str(raw_price).lower() not in ("none", "nan", "<na>") and _decimal(raw_price) != 0:
            raise data.EvidenceError("零量额却带非零竞价成交均价，来源语义待核")
        return dict(status="no_match", price=None, volume_shares=0, amount_cny=0)
    price = _decimal(row.get("price"))
    if not price or not vol or not amount:
        raise data.EvidenceError("成交价格、量额不一致")
    # 部分镜像金额做了末位舍入；以每股半分或总额1元的较大者作一致性检查。
    if abs(price * vol - amount) > max(Decimal(1), vol * Decimal("0.005")):
        raise data.EvidenceError("价乘股数与成交额不符")
    return dict(status="matched", price=float(price), volume_shares=int(vol), amount_cny=float(amount))


def _references(conn, day, codes):
    row = conn.execute("SELECT json_extract(raw_data,'$.raw_data.zhong_prefix_effect.evidence'),"
                       "json_extract(raw_data,'$.date'),json_extract(raw_data,'$.raw_data.date') "
                       "FROM daily_market WHERE date=?", (day,)).fetchone()
    if not row or not row[0] or tuple(row[1:]) != (day, day):
        return {}
    ev = json.loads(row[0])
    return _daily_rows(DataResult(ev.get("quotes"), ev.get("quote_source")), "tushare:daily",
                       day, codes, ("open", "pre_close"))


def observation(row, day, reference):
    result = _trade(row)
    value = row.get("pre_close")
    try:
        previous = _decimal(value)
    except data.EvidenceError:
        previous = None
    reference_source = SOURCE if previous else None
    if previous and reference and abs(previous - Decimal(str(reference["pre_close"]))) > Decimal("0.005"):
        raise data.EvidenceError("竞价昨收与同日日线除权参考冲突")
    if result["price"] is not None and reference and abs(result["price"] - reference["open"]) > 0.005:
        raise data.EvidenceError("专用竞价来源与同日开盘价冲突")
    if not previous and reference:
        previous = Decimal(str(reference["pre_close"]))
        reference_source = "tushare:daily"
    result.update(pre_close=float(previous) if previous else None,
                  pre_close_source=reference_source,
                  open_return_pct=round((result["price"]/float(previous)-1)*100, 4)
                  if result["price"] is not None and previous else None,
                  trade_date=day, source=SOURCE, raw={k:v for k,v in row.items() if k in FIELDS.split(",")})
    # Missing source values must serialize as null, including pandas' NaN.
    result["raw"] = {k:(None if str(v).lower() in ("nan", "none", "<na>") else v) for k,v in result["raw"].items()}
    return result


def _attach_reference(previous, current, checked_at):
    """已有成交的原始响应、首次采集时间和实际价量额均保留；只追加已核验的昨收证据。"""
    keys = ("status", "price", "volume_shares", "amount_cny")
    if any(previous.get(k) != current[k] for k in keys):
        raise data.EvidenceError("重取竞价成交与已有回执不一致，保留旧事实")
    if current["pre_close"] is None:
        return previous
    return {**previous, "pre_close": current["pre_close"], "pre_close_source": current["pre_close_source"],
            "open_return_pct": current["open_return_pct"], "reference_verified_at": checked_at,
            "reference_supplement": dict(trade_date=current["trade_date"], code=current["raw"]["ts_code"],
                field="pre_close", value=current["pre_close"], source=current["pre_close_source"],
                acquired_at=checked_at)}


def _read(path, day):
    if not path.exists():
        return None
    report = json.loads(path.read_text())
    sha = report.pop("sha256", None)
    if report.get("schema") != SCHEMA or report.get("trade_date") != day or sha != data.digest(report):
        raise data.EvidenceError("已有竞价归档损坏，保留原文件")
    return dict(**report, sha256=sha)


def summary(result):
    return {k:result[k] for k in ("trade_date","status","coverage","latest_attempt","path","gaps") if k in result}


def fetch_hithink(day, codes):
    """通过同花顺扶摇接口查询集合竞价终态快照（支持北交所及未匹配量）。"""
    from providers.hithink_provider import HithinkProvider
    provider = HithinkProvider()
    if not provider.initialize():
        raise data.EvidenceError("同花顺竞价未配置 API Key")
    res = provider.get_auction_snapshot(sorted(codes), stage="final")
    if not res.success or not isinstance(res.data, dict):
        raise data.EvidenceError(res.error or "同花顺集合竞价请求失败")
    return res.data


def _hithink_snapshot_usable(snapshot, day, clock):
    """同花顺 auction/snapshot 无 date 入参，仅当响应就绪且时间戳落在目标日 09:25 后才可采信。"""
    if day != clock.date().isoformat() or clock.time() < time(9, 25):
        return False, "非目标日当日 09:25 后，禁止采信无日期参数的实时终态快照"
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("items"), list):
        return False, "同花顺竞价快照结构异常"
    if snapshot.get("data_status") == "not_ready":
        return False, "同花顺竞价快照状态为 not_ready，拒绝使用可能陈旧的上一日数据"
    ts = snapshot.get("timestamp")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts <= 0:
        return False, "同花顺竞价快照缺少有效时间戳"
    snap_dt = datetime.fromtimestamp(float(ts) / 1000.0, data.TZ)
    if snap_dt.date().isoformat() != day or snap_dt.time() < time(9, 25):
        return False, f"同花顺竞价快照时刻 {snap_dt.isoformat()} 不在目标日 {day} 09:25 之后"
    return True, None


def _hithink_item_to_row(item, day):
    """将同花顺竞价单条记录转换为与 Tushare stk_auction 同口径的行字典与扩展指标。"""
    if not isinstance(item, dict) or not item.get("thscode"):
        raise data.EvidenceError("同花顺竞价记录缺少证券代码")
    vol_lots = item.get("auction_volume")
    amount = item.get("auction_amount")
    if vol_lots is None or amount is None:
        raise data.EvidenceError("同花顺竞价记录缺少量额")
    vol_shares = _decimal(vol_lots) * Decimal(100)
    if vol_shares != int(vol_shares):
        raise data.EvidenceError("同花顺竞价股数换算后非整数")
    row = {
        "ts_code": str(item["thscode"]).strip().upper(),
        "trade_date": day.replace("-", ""),
        "price": item.get("auction_price"),
        "vol": int(vol_shares),
        "amount": amount,
        "pre_close": item.get("pre_close_price"),
    }
    extra = {
        k: item.get(k)
        for k in (
            "auction_unmatched",
            "auction_turnover_pct",
            "auction_yesterday_ratio_pct",
            "auction_volume_ratio",
            "auction_pct",
            "open_price",
            "float_market_cap",
        )
        if k in item
    }
    return row, extra


def _trades_consistent(fact, ht_trade):
    if fact.get("status") != ht_trade.get("status"):
        return False
    if fact.get("status") == "no_match":
        return True
    p1, p2 = fact.get("price"), ht_trade.get("price")
    v1, v2 = fact.get("volume_shares"), ht_trade.get("volume_shares")
    a1, a2 = fact.get("amount_cny"), ht_trade.get("amount_cny")
    if None in (p1, p2, v1, v2, a1, a2):
        return False
    if abs(float(p1) - float(p2)) > 0.005:
        return False
    share_diff = abs(int(v1) - int(v2))
    # TDX 分笔对非科创板常规股票按整手四舍五入（最多差 50 股），同花顺保留精确零股。
    if fact.get("source") == "tdx:history_transaction":
        if share_diff > 50:
            return False
        tol = max(1.0, share_diff * float(p1) + 1.0, int(v2) * 0.005)
        return abs(float(a1) - float(a2)) <= tol
    if share_diff != 0:
        return False
    tol = max(1.0, int(v1) * 0.005)
    return abs(float(a1) - float(a2)) <= tol


def capture(day, input_by, *, dry_run=False, root=ROOT, db_path=None, now=None,
            build_selection=select, query=None, query_code=None, load_references=_references,
            scheduled_at=None, alternate=None, hithink_query=None):
    if date.fromisoformat(day).isoformat() != day or not input_by or not input_by.strip():
        raise ValueError("需有效日期和请求者")
    clock = (now or datetime.now(data.TZ)).astimezone(data.TZ)
    if query is None:
        from services.course_auction_ticks import collect
        from providers.hithink_provider import load_hithink_api_key
        alternate = alternate or collect
        if hithink_query is None and load_hithink_api_key():
            hithink_query = fetch_hithink
        query = fetch
        query_code = fetch if query_code is None else query_code
    if scheduled_at is not None:
        planned = datetime.combine(date.fromisoformat(day), time(9, 32), data.TZ)
        if scheduled_at != planned.isoformat() or not 0 <= (clock - planned).total_seconds() < 180:
            return dict(trade_date=day, status="skipped", gaps=["超出当日 09:32 采样时段"])
    if date.fromisoformat(day) > clock.date():
        return dict(trade_date=day, status="skipped", gaps=["未来日期"])
    root = Path(root)
    path = root / f"{day}.json"
    with closing(get_readonly_connection(db_path)) as conn:
        cal = data.calendar(conn, day)
        if not cal["is_open"] or (day == clock.date().isoformat() and clock.time() < time(9,29)):
            return dict(trade_date=day, status="skipped", gaps=["休市或竞价数据尚未到达可用时段"])
        with (nullcontext() if dry_run else store.lock(root, day)):
            old = _read(path, day) or {}
            same_slot = scheduled_at and old.get("latest_attempt", {}).get("scheduled_at") == scheduled_at
            prior_process = old.get("auction_process", {})
            process_ready = alternate is None or (old.get("process_complete") is True and old.get("process_version") == 2)
            if same_slot or (old.get("status") == "complete" and not old.get("post_reference_pending") and process_ready):
                return old
            roster = old.get("selection") if old.get("selection", {}).get("members") else None
            if not old and build_selection is select:
                from services.intraday_events.limit_down_book import _read as read_signed
                frozen = read_signed(root/'live'/day/'selection.json',day)
                if frozen:
                    roster = frozen['selection']
            roster = roster or build_selection(conn, day, cal)
            members = roster["members"]
            codes = {r["code"] for r in members}
            cutoff = datetime.combine(date.fromisoformat(day), time(9,15), data.TZ)
            if (len(codes) != len(members) or roster["as_of_date"] != cal["previous"] or roster["trade_date"] != day
                    or roster["cutoff_at"] != cutoff.isoformat()
                    or roster.get("sha256") != data.digest({k:v for k,v in roster.items() if k!="sha256"})):
                raise data.EvidenceError("样本来源日期、摘要、截止或代码冲突")
            facts = dict(old.get("observations", {}))
            pending = {c for c in codes if c not in facts or facts[c].get("pre_close") is None}
            if process_ready and old and codes and not pending and not old.get("reference_conflicts") and not old.get("post_reference_pending"):
                return old
            gaps = list(roster.get("gaps", []))
            refs = dict(old.get("independent_daily_reference", {}))
            reference_conflicts = dict(old.get("reference_conflicts", {}))
            try:
                fresh = load_references(conn, day, codes)
                for code, ref in fresh.items():
                    original = refs.get(code)
                    if original and any(original.get(k) != ref.get(k) for k in ("open", "pre_close")):
                        reference_conflicts[code] = dict(prior=original, received=ref, seen_at=clock.isoformat())
                    else:
                        refs.setdefault(code, ref)
                        reference_conflicts.pop(code, None)
            except ERRORS:
                gaps.append("同日独立日线参考未核验")
            attempt = dict(source=SOURCE, trade_date=day, input_by=input_by, requested_at=clock.isoformat(),
                           source_rows=None, matched_scope_rows=0, documentary_source=DOC,
                           scheduled_at=scheduled_at, auction_session_end_at=day+"T09:25:00+08:00",
                           source_timestamp_precision="trade_date",
                           mode="same_day" if day == clock.date().isoformat() else "historical_replay")
            problems = {c:"同日独立日线参考刷新值与旧依据冲突，保留原值" for c in reference_conflicts}
            # An observed auction can acquire its reference on a retry even if the auction source is temporarily down.
            for code in sorted((pending | set(old.get("post_reference_pending", []))) & facts.keys() & refs.keys()):
                try:
                    enriched = observation(facts[code]["raw"], day, refs[code])
                    if facts[code].get("pre_close") is None:
                        facts[code] = _attach_reference(facts[code], enriched, clock.isoformat())
                    else:
                        facts[code] = {**facts[code], "daily_reference_verified_at": clock.isoformat()}
                    pending.discard(code)
                except data.EvidenceError as exc:
                    problems[code] = str(exc)
            try:
                selected = _query_scope(day, pending, query, query_code, attempt, problems) if pending else {}
                received = clock if now is not None else datetime.now(data.TZ)
                attempt["finished_at"] = received.isoformat()
                if not pending:
                    attempt["status"] = "not_requested"
                for code, row in selected.items():
                    if code in problems:
                        continue
                    try:
                        item = observation(row, day, refs.get(code))
                        prior = facts.get(code)
                        if prior:
                            facts[code] = _attach_reference(prior, item, received.isoformat())
                        else:
                            item["acquired_at"] = received.isoformat()
                            item["auction_session_end_at"] = attempt["auction_session_end_at"]
                            item["source_timestamp_precision"] = "trade_date"
                            item["reference_verified_at"] = received.isoformat() if item["pre_close"] else None
                            facts[code] = item
                    except ERRORS as exc:
                        problems[code] = str(exc)
            except (ValueError, OSError, RuntimeError) as exc:
                finished = clock if now is not None else datetime.now(data.TZ)
                attempt.update(status="source_failed", reason=str(exc), finished_at=finished.isoformat())
                gaps.append(str(exc))
            process = dict(prior_process)
            if alternate is not None:
                retry = {c for c in codes if not process.get(c, {}).get("window_complete") or
                         (c not in facts and not process.get(c, {}).get("amount_check"))}
                for code, block in alternate(day, retry).items() if retry else ():
                    if code not in retry or block.get("trade_date") != day or block.get("code") != code:
                        raise data.EvidenceError("替代源日期或证券身份冲突")
                    old_block = process.get(code, {})
                    # 重试不能抹去已取得的价量、覆盖时点或成交量额旁证。
                    old_points = {r["time"]:r for r in old_block.get("points", [])}
                    new_points = {r["time"]:r for r in block.get("points", [])}
                    if any(t in new_points and new_points[t] != r for t,r in old_points.items()):
                        gaps.append(code+" 竞价序列重取冲突，保留上一版")
                        continue
                    if not old_points.keys() <= new_points.keys():
                        block["points"] = old_block["points"]
                    for field in ("trade", "amount_check"):
                        if old_block.get(field):
                            if block.get(field) and block[field] != old_block[field]:
                                gaps.append(code+" 替代成交重取冲突，保留上一版")
                            block[field] = old_block[field]
                    minutes = {p["time"][:5] for p in block["points"]}
                    block["window_complete"] = all(f"09:{m:02}" in minutes for m in range(15,25))
                    process[code] = block
                for code in pending - facts.keys() - problems.keys():
                    block = process.get(code, {})
                    trade = block.get("trade")
                    check = block.get("amount_check")
                    if not trade or not check or code in reference_conflicts:
                        continue
                    raw = dict(ts_code=code, trade_date=day.replace("-", ""), price=trade["price"],
                               vol=check["volume_shares"], amount=check["amount_cny"])
                    try:
                        item = observation(raw, day, refs.get(code))
                    except ERRORS as exc:
                        problems[code] = str(exc)
                        continue
                    item.update(source=trade["source"], amount_basis=check["corroboration"],
                                acquired_at=block["received_at"], source_timestamp_precision="minute",
                                auction_session_end_at=attempt["auction_session_end_at"])
                    facts[code] = item
            hithink_attempt = None
            hithink_conflicts = {}
            if hithink_query is not None and codes:
                hithink_attempt = dict(source=HITHINK_SOURCE, trade_date=day, requested=len(codes),
                                       returned=0, status="skipped", reason=None)
                if day == clock.date().isoformat() and clock.time() >= time(9, 25):
                    try:
                        ht_snap = hithink_query(day, sorted(codes))
                        ht_received = clock if now is not None else datetime.now(data.TZ)
                        usable, unusable_reason = _hithink_snapshot_usable(ht_snap, day, clock)
                        hithink_attempt.update(
                            data_status=ht_snap.get("data_status") if isinstance(ht_snap, dict) else None,
                            auction_phase=ht_snap.get("auction_phase") if isinstance(ht_snap, dict) else None,
                            timestamp=ht_snap.get("timestamp") if isinstance(ht_snap, dict) else None,
                            finished_at=ht_received.isoformat(),
                        )
                        if not usable:
                            hithink_attempt.update(status="not_ready", reason=unusable_reason)
                        else:
                            ht_items = ht_snap.get("items") or []
                            hithink_attempt["returned"] = len(ht_items)
                            hithink_attempt["status"] = "received" if ht_items else "empty"
                            ht_by_code = {}
                            dup_codes = set()
                            for raw_it in ht_items:
                                c = str((raw_it or {}).get("thscode") or "").strip().upper()
                                if not c or c not in codes:
                                    continue
                                if c in ht_by_code:
                                    dup_codes.add(c)
                                ht_by_code[c] = raw_it
                            # 1) 补齐尚未取得竞价成交的标的（典型：北交所 .BJ 或 TDX/腾讯旁证失败）
                            for code in sorted(pending - facts.keys() - problems.keys()):
                                if code in dup_codes:
                                    problems[code] = "同花顺竞价同一证券记录重复"
                                    continue
                                if code not in ht_by_code or code in reference_conflicts:
                                    continue
                                try:
                                    ht_row, ht_extra = _hithink_item_to_row(ht_by_code[code], day)
                                    item = observation(ht_row, day, refs.get(code))
                                    # 使用同花顺原字段时同步标注昨收来源，保留同日日线补充的来源。
                                    if item["pre_close_source"] == SOURCE:
                                        item["pre_close_source"] = HITHINK_SOURCE
                                    item.update(
                                        source=HITHINK_SOURCE,
                                        acquired_at=ht_received.isoformat(),
                                        source_timestamp_precision="snapshot",
                                        auction_session_end_at=attempt["auction_session_end_at"],
                                        reference_verified_at=ht_received.isoformat() if item["pre_close"] else None,
                                        hithink_metrics=ht_extra,
                                    )
                                    facts[code] = item
                                except ERRORS as exc:
                                    problems[code] = str(exc)
                            # 2) 为已由其他源取得的标的附加未匹配量及同花顺交叉核验结果
                            for code in sorted(facts.keys() & ht_by_code.keys()):
                                if code in dup_codes or facts[code].get("source") == HITHINK_SOURCE:
                                    continue
                                try:
                                    ht_row, ht_extra = _hithink_item_to_row(ht_by_code[code], day)
                                    ht_trade = _trade(ht_row)
                                    matched = _trades_consistent(facts[code], ht_trade)
                                    facts[code] = {
                                        **facts[code],
                                        "hithink_corroboration": {
                                            "source": HITHINK_SOURCE,
                                            "consistent": matched,
                                            "price": ht_trade["price"],
                                            "volume_shares": ht_trade["volume_shares"],
                                            "amount_cny": ht_trade["amount_cny"],
                                            "volume_diff_shares": (
                                                int(facts[code]["volume_shares"]) - int(ht_trade["volume_shares"])
                                                if facts[code].get("volume_shares") is not None and ht_trade.get("volume_shares") is not None
                                                else None
                                            ),
                                            "checked_at": ht_received.isoformat(),
                                            **ht_extra,
                                        },
                                    }
                                    if not matched:
                                        hithink_conflicts[code] = "已有竞价源与同花顺竞价快照成交冲突，保留原值"
                                except ERRORS:
                                    pass
                    except (ValueError, OSError, RuntimeError) as exc:
                        ht_finished = clock if now is not None else datetime.now(data.TZ)
                        hithink_attempt.update(status="source_failed", reason=str(exc), finished_at=ht_finished.isoformat())
                else:
                    hithink_attempt["reason"] = "历史回放或早于当日09:25，跳过无日期参数的实时终态快照"
            for code in pending - facts.keys() - problems.keys():
                problems[code] = attempt.get("reason") or "没有日期代码匹配的有效竞价成交记录"
            for code, fact in facts.items():
                if fact["pre_close"] is None:
                    problems.setdefault(code,"成交事实已取得，除权参考昨收待核验")
            cores = {m["code"] for m in members if m["core"]}
            cohort = {m["code"] for m in members if m["groups"] and m["previous_limit_up"] is True}
            coverage = dict(expected=len(codes), core_expected=len(cores), previous_limit_up_in_theme_expected=len(cohort),
                            overlap=len(cores & cohort), matched=sum(v["status"]=="matched" for v in facts.values()),
                            explicit_no_match=sum(v["status"]=="no_match" for v in facts.values()),
                            core_observed=len(cores & facts.keys()), previous_limit_up_in_theme_observed=len(cohort & facts.keys()),
                            observed=len(facts), return_reference_available=sum(v["pre_close"] is not None for v in facts.values()),
                            independent_daily_reference=len(refs))
            if roster.get("weak_0408"):
                weak = {m["code"] for m in members if m.get("weak_0408")}
                coverage.update(weak_0408_expected=roster["weak_0408"]["count"],
                                weak_0408_observed=len(weak & facts.keys()) if roster["weak_0408"]["count"] is not None else None)
            status = ("complete" if codes and len(facts)==len(codes) and not problems and not gaps else
                      "partial" if facts else "source_failed")
            result = dict(schema=SCHEMA, trade_date=day, status=status, input_by=input_by, captured_at=clock.isoformat(),
                          path=str(path), selection=roster, observations=facts, independent_daily_reference=refs,
                          coverage=coverage, stock_gaps=problems, reference_conflicts=reference_conflicts,
                          gaps=gaps, latest_attempt=attempt)
            if alternate is not None:
                conflicting = {}
                for code, block in process.items():
                    main, tick = facts.get(code), block.get('trade')
                    if block.get("amount_conflict"):
                        conflicting[code] = "同日腾讯量额旁证与实成交冲突"
                        continue
                    if not main or not tick or main.get('source') != SOURCE:
                        continue
                    check = block.get('amount_check')
                    if (main['status'] != 'matched' or main['price'] != tick['price'] or
                            (check and (main['volume_shares'] != check['volume_shares'] or
                             abs(main['amount_cny']-check['amount_cny']) > 1))):
                        conflicting[code] = '主源与替代源成交冲突，保留双方原值'
                result['auction_source_conflicts'] = conflicting
                if conflicting or (not facts and any(r.get('points') for r in process.values())):
                    result['status'] = 'partial'
                result["process_version"] = 2
                result["auction_process"] = process
                result["process_complete"] = bool(codes) and all(process.get(c, {}).get("window_complete") for c in codes)
                coverage["process_stocks"] = sum(bool(r.get("points")) for r in process.values())
                coverage["process_points"] = sum(len(r.get("points", [])) for r in process.values())
                coverage["dated_0925_prints"] = sum(bool(r.get("trade")) for r in process.values())
                if not result["process_complete"] and status == "complete":
                    result["status"] = "partial"
            if hithink_attempt is not None:
                result["hithink_attempt"] = hithink_attempt
                coverage["hithink_observed"] = sum(v.get("source") == HITHINK_SOURCE for v in facts.values())
                coverage["hithink_corroborated"] = sum(bool(v.get("hithink_corroboration")) for v in facts.values())
            if hithink_conflicts:
                merged_conflicts = dict(result.get("auction_source_conflicts") or {})
                merged_conflicts.update(hithink_conflicts)
                result["auction_source_conflicts"] = merged_conflicts
                if result["status"] == "complete":
                    result["status"] = "partial"
            if scheduled_at or old.get("post_reference_pending"):
                # 早盘日线可能尚未生成。保留竞价原始回执，盘后只补参考核验。
                result["post_reference_pending"] = sorted(
                    code for code in facts if code not in refs or code in problems)
            if old:
                revision = root / "revisions" / day / (old["sha256"] + ".json")
                result["previous_sha256"] = old["sha256"]
                if not dry_run:
                    if revision.exists():
                        if _read(revision, day)["sha256"] != old["sha256"]:
                            raise data.EvidenceError("竞价旧版本备份摘要冲突")
                    else:
                        atomic_write(revision, path.read_text(encoding="utf-8"))
            result["sha256"] = data.digest(result)
            if not dry_run:
                atomic_write(path, json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))+"\n")
            return result


def live_process(day, slot, actor, *, root=ROOT, now=None, loader=None):
    """按既有任务的四个竞价时槽保存当时真实收到的记录；晚到另列。"""
    from services.course_auction_ticks import collect
    from services.course_0408_auction import merge
    from services.course_0408_observe import _slot
    from time import sleep
    from services.intraday_events.limit_down_book import _read as signed, _write as save
    if slot not in ('09:15','09:20','09:21','09:24') or not actor.strip():
        raise ValueError("无效竞价时槽或请求者")
    clock = now or datetime.now(data.TZ)
    start = datetime.fromisoformat(day+'T'+slot+':00+08:00')
    deadline = start + timedelta(seconds=55)
    if not 0 <= (clock-start).total_seconds() < 60:
        return dict(status='skipped', trade_date=day, gaps=['非当前竞价分钟'])
    with closing(get_readonly_connection()) as conn:
        cal = data.calendar(conn,day)
        if not cal['is_open']:
            return dict(trade_date=day,status='skipped')
        folder = Path(root)/'live'/day
        roster_path = folder/'selection.json'
        with store.lock(folder,'selection'):
            stored = signed(roster_path,day)
            roster = stored['selection'] if stored else select(conn,day,cal)
            if not stored and cal.get("previous"):
                roster = merge(Path(root).parent, roster, day, cal["previous"])
            if roster.get('sha256') != data.digest({k:v for k,v in roster.items() if k!='sha256'}):
                raise data.EvidenceError("竞价名单摘要冲突")
            if not stored and roster['members']:
                save(roster_path,dict(trade_date=day,input_by=actor,selection=roster))
        path = folder/(slot.replace(':','')+'.json')
        with store.lock(folder,slot):
            existing = signed(path,day)
            if existing and (existing['selection_sha256'] != roster['sha256'] or existing['slot'] != slot):
                raise data.EvidenceError("已保存时槽与名单不一致")
            if existing and (existing['status'] == 'complete' or len(existing.get('attempts', [])) >= 2):
                return summary(existing)
            codes = {m['code'] for m in roster['members']}
            observations = dict(existing.get('observations',{}))
            attempts = list(existing.get('attempts', []))
            item = existing
            while len(attempts) < 2:
                missing = codes - observations.keys()
                elapsed = ((now or datetime.now(data.TZ)) - start).total_seconds()
                if attempts and (not missing or elapsed >= 45):
                    break
                if attempts and now is None and elapsed < 12:
                    sleep(12 - elapsed)
                requested = now or datetime.now(data.TZ)
                if not start <= requested < deadline:
                    break
                try:
                    if loader is not None:
                        received_rows = loader(day, missing, process_only=True) if missing else {}
                    else:
                        received_rows = collect(day, missing, process_only=True, deadline=deadline) if missing else {}
                except (*ERRORS, RuntimeError):
                    received_rows = {}
                gaps = {}
                for code in sorted(missing):
                    try:
                        row = received_rows[code]
                        if row['trade_date'] != day or row['code'] != code:
                            raise ValueError()
                        stamp = datetime.fromisoformat(row['received_at'])
                        if not stamp.tzinfo:
                            raise ValueError()
                        received = stamp.astimezone(data.TZ)
                        if received < requested:
                            gaps[code] = '回执早于本次请求'
                            continue
                        if not 0 <= (received-start).total_seconds() < 60:
                            gaps[code] = '收到时已超过本分钟'
                            continue
                        points = [p for p in row['points'] if p['time'][:5] == slot and p['time'] <= received.strftime('%H:%M:%S')]
                        if points:
                            sample = dict(points=points, received_at=row['received_at'], host=row['host'])
                            _slot(sample, day, slot, received)
                            observations[code] = sample
                        else:
                            gaps[code] = '未取得本分钟内可核验的竞价报价'
                    except (*ERRORS, AttributeError, IndexError):
                        gaps[code] = '无有效同日回执'
                attempts.append(dict(requested_at=requested.isoformat(), codes=sorted(missing), gaps=gaps))
                item = dict(schema='auction-process-live-v1',trade_date=day,slot=slot,input_by=actor,
                            status='complete' if codes and len(observations)==len(codes) else 'partial' if observations else 'source_failed',
                            selection_sha256=roster['sha256'], observations=observations, gaps=gaps, attempts=attempts,
                            coverage=dict(expected=len(codes),observed=len(observations)))
                save(path,item)
            return summary(item or dict(trade_date=day,status='skipped',gaps=['超过竞价时槽']))
