"""0408 的按日竞价过程、前五日 09:25 成交手数与闭合分钟核验。"""

import re
import struct
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from providers.tdx_provider import patch_tdx_hq_api_setup
from pytdx.errors import TdxConnectionError, TdxFunctionCallError
from pytdx.parser.base import (
    ResponseHeaderRecvFails,
    ResponseRecvFails,
    SendPkgNotReady,
    SendRequestPkgFails,
    SocketClientNotReady,
)
from services.board_break_intraday import data
from services.course_0408_auction import INVALID, require
from services.course_0408_observe import SLOTS
from services.course_auction_ticks import (
    AmountConflict,
    TdxHq_API,
    auction_nodes,
    opening_print,
    verify_amount,
)
from services.intraday_events.evidence import digest, number
from utils.realtime_quote import shanghai_now

TRANSPORT_ERRORS = (
    *INVALID,
    RuntimeError,
    struct.error,
    TdxConnectionError,
    TdxFunctionCallError,
    ResponseHeaderRecvFails,
    ResponseRecvFails,
    SendPkgNotReady,
    SendRequestPkgFails,
    SocketClientNotReady,
)


def _positive(n):
    return number(n, positive=True)


def trade_at_open(block, code, opening, *, expected_source="tdx:history_transaction"):
    """没有独立金额旁证时只留通达信原始手数，不推算准确成交股数或成交额。"""
    trade = block.get("trade")
    if not trade or opening is None or block.get("amount_conflict"):
        return None
    price = _positive(trade["price"])
    lots = trade["lots"]
    if (
        trade["time"] != "09:25"
        or trade["source"] != expected_source
        or type(lots) is not int
        or lots <= 0
        or abs(price - _positive(opening)) >= 0.005
    ):
        return None
    check = block.get("amount_check")
    shares = amount = None
    if check:
        shares = check["volume_shares"]
        amount = _positive(check["amount_cny"])
        slack = 50 if code.startswith(("688", "689")) else 0
        if (
            check.get("corroboration") != "tencent:day:0930"
            or type(shares) is not int
            or shares <= 0
            or abs(shares - 100 * lots) > slack
            or abs(shares * price - amount) > 1.00001
        ):
            return None
    return {
        "price": price,
        "lots": lots,
        "volume_shares": shares,
        "amount_cny": amount,
        "cross_checked": bool(check),
    }


def process(block, day, code, opening):
    """事后重建取各分钟首 15 秒内最后一个点。实采的取得时间永远单独保留。"""
    require(
        block["trade_date"] == day
        and block["code"] == code
        and block["source"] == "tdx:dated_auction_series",
        "按日竞价来源身份不符",
    )
    received = datetime.fromisoformat(block["received_at"])
    started = datetime.fromisoformat(block["acquired_at"])
    require(
        received.tzinfo
        and started.tzinfo
        and received >= started >= datetime.fromisoformat(day + "T09:25:00+08:00"),
        "竞价回收时点不符",
    )
    points = block["points"]
    times = [p["time"] for p in points]
    require(len(points) < 500 and times == sorted(set(times)), "竞价点重复、乱序或疑似截断")
    sampled = {}
    for p in points:
        t = p["time"]
        require(
            re.fullmatch(r"09:(1[5-9]|2[0-4]):[0-5][0-9]", t)
            and type(p["matched_lots"]) is int
            and p["matched_lots"] >= 0
            and type(p["unmatched_signed_lots"]) is int,
            "无效竞价时点或手数",
        )
        price = _positive(p["virtual_price"])
        if t[:5] in SLOTS and int(t[-2:]) <= 15:
            sampled[t[:5]] = {
                "time": t,
                "price": price,
                "matched": p["matched_lots"],
                "unmatched": p["unmatched_signed_lots"],
            }
    trade = trade_at_open(block, code, opening)
    return {
        "trade_date": day,
        "code": code,
        "source": block["source"],
        "received_at": block["received_at"],
        "requested_at": block["acquired_at"],
        "minute_count": len({t[:5] for t in times}),
        "points": points,
        "checkpoints": sampled,
        "trade": trade,
        "raw_trade": block.get("trade"),
        "amount_check": block.get("amount_check"),
        "gaps": block.get("gaps", []),
        "trade_conflict": bool(
            block.get("amount_conflict") or (block.get("trade") and opening is not None and not trade)
        ),
    }


def ten_minutes(rows, code, day):
    selected = [
        dict(
            ts_code=code,
            trade_time=r["datetime"] + ":00",
            **{k: r[k] for k in ("open", "low", "high", "close", "vol", "amount")},
        )
        for r in rows
        if r["datetime"].startswith(day + " ") and r["datetime"][11:] <= "09:40"
    ]
    return data.normalize_minutes(selected, code, day, "09:40")["rows"]


def prior_prints(api, code, opens, *, deadline=None, now=shanghai_now):
    result = {}
    for date, opening in opens.items():
        if not opening or (deadline and now() >= deadline):
            continue
        try:
            trade = opening_print(api, int(code.endswith(".SH")), code[:6], date)
            valid = trade_at_open({"trade": trade}, code, opening)
            if valid:
                result[date] = {
                    "lots": valid["lots"],
                    "price": valid["price"],
                    "received_at": now().isoformat(),
                    "source": trade["source"],
                    "sha256": digest(trade),
                }
        except INVALID:
            continue
    return result


class IntradayConflict(ValueError):
    def __init__(self, proof):
        super().__init__("09:42 辅助成交来源冲突")
        self.proof = proof


def intraday_print(api, code, day, opening, minute, deadline, now):
    """当天分笔本身没有日期，仅在 09:42 槽与同连接的同日分钟和第三方同日量额互证。"""
    requested = now()
    require(
        datetime.fromisoformat(day + "T09:42:00+08:00") <= requested < deadline
        and deadline == datetime.fromisoformat(day + "T09:45:00+08:00")
        and minute
        and minute["trade_date"] == day
        and minute["code"] == code
        and minute["rows"][-1]["time"] == day + " 09:40:00",
        "非同日早盘或没有日期依据",
    )
    market = int(code.endswith(".SH"))
    rows = api.get_transaction_data(market, code[:6], 0, 500)
    require(isinstance(rows, list) and 0 < len(rows) <= 500, "当日分笔无有效响应")
    if len(rows) == 500 and rows[0]["time"] >= "09:25" and now() < deadline:
        older = api.get_transaction_data(market, code[:6], 500, 500)
        require(isinstance(older, list) and len(older) <= 500, "当日分笔翻页失败")
        rows = older + rows
    times = [r["time"] for r in rows]
    require(
        times == sorted(times)
        and (len(rows) < 500 or times[0] < "09:25")
        and "09:40" <= times[-1] <= now().strftime("%H:%M")
        and now() < deadline,
        "当日分笔过期或疑似截断",
    )
    found = [r for r in rows if r["time"] == "09:25" and r["buyorsell"] in (0, 1, 2)]
    require(len(found) == 1, "09:25 成交缺失或不唯一")

    def reject(source):
        received = now()
        require(requested <= received < deadline, "冲突回执迟到")
        raise IntradayConflict(
            {
                "source": source,
                "trade_date": day,
                "code": code,
                "raw": found[0],
                "requested_at": requested.isoformat(),
                "received_at": received.isoformat(),
            }
        )

    if abs(_positive(found[0]["price"]) - _positive(opening)) >= 0.005:
        reject("tdx:transaction_data")
    source = "tdx:transaction_data"
    raw = {"time": "09:25", "price": _positive(found[0]["price"]), "lots": found[0]["vol"], "source": source}
    try:
        check = verify_amount(code, day, raw)
    except AmountConflict:
        reject("tencent:day:0930")
    received = now()
    trade = trade_at_open({"trade": raw, "amount_check": check}, code, opening, expected_source=source)
    require(requested <= received < deadline and trade and trade["cross_checked"], "同日分笔量额未通过或晚到")
    return {
        "source": source,
        "trade_date": day,
        "code": code,
        "raw": found[0],
        "trade": trade,
        "amount_check": check,
        "minute_sha256": minute["sha256"],
        "latest_tick": times[-1],
        "requested_at": requested.isoformat(),
        "received_at": received.isoformat(),
    }


def extras(code, opens, *, day=None, age=0, deadline=None, now=shanghai_now, verify_open=None):
    """按证券串行复用连接，历史分页偏移只做定位，实际日期和十根时间均需匹配。"""
    history = {}
    minute = None
    early = None
    conflict = None
    errors = []
    for host, port in auction_nodes():
        if deadline and now() >= deadline:
            break
        api = patch_tdx_hq_api_setup(TdxHq_API(raise_exception=True))
        try:
            if not api.connect(host, port, time_out=3):
                continue
            if day and minute is None:
                # 每页最多 800 根，目标日居中；停牌使偏移不同，改取较近页再核验。
                offset = max(0, age * 240 - 260)
                for skip in dict.fromkeys((offset, max(0, offset - 720))):
                    if deadline and now() >= deadline:
                        break
                    requested = now()
                    raw = api.get_security_bars(8, int(code.endswith(".SH")), code[:6], skip, 800)
                    received = now()
                    if deadline and received >= deadline:
                        break
                    try:
                        rows = ten_minutes(raw, code, day)
                    except INVALID:
                        continue
                    minute = {
                        "source": "tdx:get_security_bars:1min",
                        "code": code,
                        "trade_date": day,
                        "offset": skip,
                        "requested_at": requested.isoformat(),
                        "received_at": received.isoformat(),
                        "rows": rows,
                        "sha256": digest(rows),
                    }
                    if verify_open and deadline:
                        try:
                            early = intraday_print(api, code, day, verify_open, minute, deadline, now)
                        except IntradayConflict as exc:
                            conflict = exc.proof
                            errors.append("早盘分笔与独立证据冲突")
                        except (*TRANSPORT_ERRORS, ArithmeticError) as exc:
                            errors.append("早盘分笔未核验 " + type(exc).__name__)
                    break
            missing = {d: v for d, v in opens.items() if d not in history}
            history.update(prior_prints(api, code, missing, deadline=deadline, now=now))
            if (not day or minute) and all(not price or d in history for d, price in opens.items()):
                break
        except TRANSPORT_ERRORS as exc:
            # 行情库的连接异常不含统一父类。仅保留类型，不输出上游节点。
            errors.append(type(exc).__name__)
        finally:
            try:
                api.disconnect()
            except TRANSPORT_ERRORS as exc:
                errors.append(type(exc).__name__)
    return {
        "history": history,
        "minute": minute,
        "early_print": early,
        "early_conflict": conflict,
        "errors": errors,
    }


def benchmarks(candidates, *, deadline):
    def task(item):
        return extras(item["code"], item["prior_opens"], deadline=deadline)

    with ThreadPoolExecutor(max_workers=3) as pool:
        for seed, extra in zip(candidates, pool.map(task, candidates)):
            seed["benchmark"] = extra["history"]
            seed["benchmark_errors"] = extra["errors"]
