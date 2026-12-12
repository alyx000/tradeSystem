"""第二批只读来源。严格使用事实日原档，盘中快照必须另用收盘行情确认。"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, time
from statistics import fmean
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from services.board_break import constants as board
from services.board_break import pk_context, rank_feedback, rebreak
from services.ma_breakout import constants as ma
from services.ma_breakout import detectors
from services.ma_breakout import scanner as ma_scan
from services.shape_pilot.sources import at_least, by_code, group, require
from services.string_yang.scanner import detect_setup

TZ = ZoneInfo("Asia/Shanghai")
STRING_TABLE = "| 代码 | 名称 | 申万二级 | 连阳数 | 最大阳线 | 串阳累计 | 今日涨跌 | 今日额/前5最大 | 今日额/昨日 | 串阳区间 |"
STRING_FIELDS = (
    "max_yang_pct",
    "string_total_pct",
    "today_pct_chg",
    "today_amount_ratio_vs_prev5_max",
    "today_amount_ratio_vs_prev_day",
)


def stock(code):
    require(isinstance(code, str) and re.fullmatch(r"[034689][0-9]{5}", code))
    exchange = "SH" if code.startswith("6") else "SZ" if code[0] in "03" else "BJ"
    return f"{code}.{exchange}"


def number(value):
    require(type(value) in (int, float) and math.isfinite(value))
    return value


def stamp(value, day):
    dt = datetime.fromisoformat(value)
    require(dt.tzinfo is not None)
    local = dt.astimezone(TZ)
    require(local.date().isoformat() == day)
    return local


def strings(root, dates):
    day = dates[-1]
    raw = (root / "string-yang" / f"{day}.md").read_bytes()
    text = raw.decode()
    require(re.findall(r"^# .+$", text, re.MULTILINE) == [f"# 串阳首阴股票池 · {day}  [判断]"])
    parts = re.split(r"^## (.+)$", text, flags=re.MULTILINE)
    headings = parts[1::2]
    require(len(set(headings)) == len(headings))
    sections = dict(zip(headings, parts[2::2]))
    result = sections["今日结果"]
    count = re.findall(r"^- 命中数量：([0-9]+)$", result, re.MULTILINE)
    require(len(count) == 1 and "- 扫描状态：" not in result and "数据源异常" not in sections)
    body = sections["首阴确认池（只列已出现第一根阴线）[判断]"].strip().splitlines()
    rows = []
    if int(count[0]) == 0:
        require(body == ["今日无命中。"])
    else:
        require(
            len(body) == int(count[0]) + 2
            and body[0] == STRING_TABLE
            and re.fullmatch(r"[| :\-]+", body[1])
        )
        for line in body[2:]:
            cells = [s.strip() for s in line.split("|")]
            require(len(cells) == 12 and not cells[0] and not cells[-1])
            start, end = cells[10].split("~")
            n = int(cells[4])
            require(5 <= n < len(dates) and end == dates[-2] and start == dates[-n - 1])
            metrics = {}
            for key, word, suffix in zip(STRING_FIELDS, cells[5:10], "%%%xx"):
                require(re.fullmatch(r"[+-]?[0-9]+\.[0-9]{2}" + suffix, word))
                metrics[key] = number(float(word[:-1]))
            rows.append(
                {
                    "kind": "string_yang",
                    "code": stock(cells[1]),
                    "name": cells[2],
                    "anchor": start,
                    "yang_count": n,
                    "_display": metrics,
                }
            )
    by_code(rows)
    warning = sections.get("过滤与数据提示", "")
    gap = re.search(r"缺失|不足|降级|回退|数据提示|失败|missing|insufficient", result + warning)
    return group(["partial" if gap else "complete"], rows, [hashlib.sha256(raw).hexdigest()])


def breaks(root, dates):
    day = dates[-1]
    raw = (root / "board-break" / "published" / f"{day}.json").read_bytes()
    data = json.loads(raw)
    require(
        data["date"] == day and data["input_by"] == "launchd" and stamp(data["created_at"], day).hour >= 15
    )
    text = data["text"]
    require(hashlib.sha256(text.encode()).hexdigest() == data["sha256"])
    parsed = rank_feedback._parse()(text, day)
    require(
        parsed["state"] in ("v1", "none")
        and parsed["prev_date"] == dates[-2]
        and parsed["digest"] == data["sha256"]
        and parsed["status"] in ("ok", "partial")
    )
    # 正式排名解析器已检验表头与列数，但不返回第五列收盘价。只在同一表中按行核对代码和收盘。
    section = text.split("## 候选清单（", 1)[1].split("\n## ", 1)[0]
    lines = [s.strip().strip("|").split("|") for s in section.splitlines() if s.strip().startswith("|")][2:]
    require(len(lines) == len(parsed["rows"]))
    chains = re.findall(r"^- 反包后再断板分支：(.*)$", text, re.MULTILINE)
    verified = len(dates) >= 4 and chains == ["complete；日期链：" + " → ".join(dates[-4:])]
    rows = []
    unknown = 0
    for entry, cells in zip(parsed["rows"], lines):
        require(entry["code"] == cells[0].strip())
        height = int(entry["height"])
        repeat = entry["branch"] != "连续板断板"
        if repeat:
            match = re.fullmatch(r"反包后再断板（前段([0-9]+)板）", entry["branch"])
            require(match and height == 1)
            if not verified:
                unknown += 1
                continue
            height = int(match[1])
        require(
            board.MIN_LIMIT_TIMES <= height <= 30 and entry["code"].startswith(board.MAIN_BOARD_PREFIXES)
        )
        require(entry["change"].endswith("%"))
        rows.append(
            {
                "kind": "board_break",
                "code": stock(entry["code"]),
                "name": entry["name"],
                "anchor": dates[-2],
                "repeat": repeat,
                "close": number(float(cells[4])),
                "height": height,
                "change_pct": number(float(entry["change"][:-1])),
            }
        )
    by_code(rows)
    partial = parsed["status"] == "partial" or not verified
    return group(["partial" if partial else "complete"], rows, [hashlib.sha256(raw).hexdigest()], unknown)


def snapshot(root, day):
    raw = (root / "ma-breakout" / f"{day}.json").read_bytes()
    data = json.loads(raw)
    require(
        data["date"] == day
        and data["data_scope"] == "intraday_snapshot"
        and data["status"] in ("ok", "partial")
        and data["windows"] == list(ma.DEFAULT_AMOUNT_WINDOWS)
        and data["leader_lookback_days"] == ma.DEFAULT_LEADER_LOOKBACK_DAYS
    )
    taken = stamp(data["snapshot_at"], day)
    require(time(14, 45) <= taken.time() < time(15))
    count = data["matched_count"]
    hits = data["candidates"]
    fields = (
        "matched_count",
        "scanned_count",
        "realtime_valid_count",
        "realtime_requested_count",
        "leader_universe_count",
        "insufficient_count",
        "leader_unresolved_count",
    )
    require(all(type(data[k]) is int and data[k] >= 0 for k in fields))
    require(
        isinstance(hits, list)
        and isinstance(data["source_errors"], list)
        and len(hits)
        <= count
        <= data["scanned_count"]
        <= data["realtime_valid_count"]
        <= data["realtime_requested_count"]
        and data["truncated"] is (len(hits) < count)
    )
    partial = (
        data["status"] == "partial"
        or data["source_errors"]
        or data["insufficient_count"]
        or data["leader_unresolved_count"]
        or data["truncated"]
        or not data["scanned_count"]
        or data["scanned_count"] != data["leader_universe_count"]
        or data["scanned_count"] != data["realtime_requested_count"]
    )
    rows = []
    for hit in hits:
        code = stock(hit["code"])
        quoted = stamp(f"{day}T{hit['quote_time']}+08:00", day)
        age = (taken - quoted).total_seconds()
        require(
            hit["ts_code"] == code
            and quoted.time() < time(15)
            and -ma.MAX_REALTIME_FUTURE_SKEW_SECONDS <= age <= ma.MAX_REALTIME_QUOTE_AGE_SECONDS
        )
        require(
            number(hit["ma4_today"]) > number(hit["ma4_prev"]) > 0
            and not ma_scan._is_today_limit_up(
                hit["code"], {"pct_chg": number(hit["pct_chg"])}, hit["name"]
            )
            and all(
                number(hit["today_amount"]) > number(hit["amount_mas"][str(n)]) > 0
                for n in ma.DEFAULT_AMOUNT_WINDOWS
            )
        )
        rows.append(
            {"kind": "ma_pullback", "code": code, "name": hit["name"], "anchor": day, "_snapshot": hit}
        )
    by_code(rows)
    return rows, "partial" if partial else "complete", hashlib.sha256(raw).hexdigest()


def pullbacks(root, dates):
    """只读前三个开放日，重叠时只保留最近一次快照，不能用旧信号替换未确认的新信号。"""
    if len(dates) < 4:
        raise FileNotFoundError("缺回踩窗口")
    items, states, hashes = {}, [], []
    for d in dates[-4:-1]:
        rows, status, digest = snapshot(root, d)
        items.update(by_code(rows))
        states.append(status)
        hashes.append(digest)
    return group(states, list(items.values()), hashes, filtered={})


def not_limit(load, d, code):
    raw = load(d)
    up, _ = pk_context._limit_mapping(raw, d)
    down = raw["limit_down"]
    require(type(raw["limit_up"].get("count")) is int and raw["limit_up"]["count"] == len(up))
    require(
        down["status"] == "complete"
        and down["_source"] == "tushare:daily+stk_limit"
        and down.get("trade_date") == d
        and type(down.get("count")) is int
        and down.get("success", True) is True
        and not any(down.get(k) for k in ("error", "_error", "errors"))
    )
    limits = rebreak.limit_rows(SimpleNamespace(success=True, data=down), d)
    return code not in up and code not in limits


def check_break(row, records, dates, conn, load):
    code = row["code"][:6]
    require(conn is not None and row["anchor"] == dates[-2])
    require(math.isclose(records[-1]["pct_chg"], row["change_pct"], abs_tol=0.00501))
    cand = {"code": code, "bars": records, "limit_times": row["height"]}
    if row["repeat"]:
        cand.update(
            branch="rebreak",
            limit_times=1,
            pattern_evidence={"dates": dates[-4:], "prior_limit_times": row["height"]},
        )
    for i in [-3, -1] if row["repeat"] else [-1]:
        require(records[i]["pct_chg"] <= board.BREAK_DAY_MAX_PCT and not_limit(load, dates[i], code))
    path = pk_context.board_path(conn, cand, dates[-1], dates[-2], load)
    require(path["status"] == "complete" and path["denominator_status"] == "verified")


def check_pullback(row, records, bars, dates):
    anchor = row["anchor"]
    i = dates.index(anchor)
    require(1 <= len(dates) - 1 - i <= 3)
    raw = records[: i + 1]
    data = row["_snapshot"]
    # 复核原 14:50 快照中的均线与量纲，最后一根只用对应交易日的收盘资料重新判断。
    ok, detail = detectors.match_pattern(raw, target_date=anchor)
    require(math.isclose(detail["ma"]["ma_prev"], data["ma4_prev"], abs_tol=1e-6))
    quote = raw[-1]
    intraday = data["ma4_today"] * 4 - sum(b["close"] for b in raw[-4:-1])
    require(
        number(quote["pre_close"]) > 0
        and quote["low"] - 1e-6 <= intraday <= quote["high"] + 1e-6
        and math.isclose((intraday / quote["pre_close"] - 1) * 100, data["pct_chg"], abs_tol=0.000051)
        and data["today_amount"] <= quote["amount"] + 0.001
    )
    for n in ma.DEFAULT_AMOUNT_WINDOWS:
        avg = (sum(b["amount"] for b in raw[-n:-1]) + data["today_amount"]) / n
        require(math.isclose(avg, data["amount_mas"][str(n)], rel_tol=1e-6))
    adjusted, _ = detectors.match_pattern(bars[: i + 1], target_date=anchor)

    def ma4(j):
        return fmean(b["close"] for b in bars[j - 3 : j + 1])

    if (
        not ok
        or not adjusted
        or not at_least(bars[i]["close"], ma4(i))
        or ma_scan._is_today_limit_up(row["code"][:6], raw[-1], row["name"])
    ):
        row["_exclude"] = "unconfirmed_close"
    elif any(at_least(ma4(j), bars[j]["low"]) for j in range(i + 1, len(bars) - 1)):
        row["_exclude"] = "earlier_touch"
    elif not at_least(ma4(len(bars) - 1), bars[-1]["low"]):
        row["_exclude"] = "no_touch"
    else:
        row.update(age=len(dates) - 1 - i, ma4=ma4(len(bars) - 1), anchor_ma4=ma4(i))


def verify(row, records, bars, dates, conn, load):
    for b in records:
        require(number(b["amount"]) > 0)
        number(b["pct_chg"])
    if row["kind"] == "string_yang":
        matched, detail = detect_setup(records, row["code"][:6], row["name"])
        require(
            matched
            and detail["yang_count"] == row["yang_count"]
            and detail["string_start_date"] == row["anchor"]
            and detail["string_end_date"] == dates[-2]
        )
        for field in STRING_FIELDS:
            require(math.isclose(detail[field], row["_display"][field], abs_tol=0.00501))
        row.update(amount_ratio=detail["today_amount_ratio_vs_prev5_max"])
    elif row["kind"] == "board_break":
        check_break(row, records, dates, conn, load)
    elif row["kind"] == "ma_pullback":
        check_pullback(row, records, bars, dates)
    else:
        raise ValueError("未知形态")
