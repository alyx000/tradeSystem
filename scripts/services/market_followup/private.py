"""仅供本人在本机查看的交易模式统计，不进入市场报告和正式复盘。"""

import hashlib
import json
from collections import defaultdict
from contextlib import closing
from statistics import median

from db.connection import get_readonly_connection
from services.intraday_summary.state import atomic_write_text

from .history import adjusted, history, value
from .presentation import page, render_private
from .report import optional
from .sources import read
from .studies import frozen, leading, load


def outcomes(conn, start, day, completed=None):
    # 只纳入在目标日已闭合、股数平衡且现金流完整的整段思路。
    rows = conn.execute(
        """
        SELECT t.id, t.trade_mode, t.account_id, t.stock_code,
               e.account_id, e.stock_code, e.direction, e.shares, e.net_amount, e.currency, e.biz_date,
               substr(t.closed_at,1,10)
          FROM trade_thesis t LEFT JOIN broker_executions e
            ON e.thesis_id=t.id AND e.is_void=0
         WHERE t.status='closed' AND substr(t.closed_at,1,10) BETWEEN ? AND ?
         ORDER BY t.id,e.biz_date,e.exec_time,e.id
        """,
        (start, day),
    )
    grouped = defaultdict(list)
    for r in rows:
        grouped[r[0]].append(r)
    modes = defaultdict(list)
    for trades in grouped.values():
        balance = 0
        cash = cost = 0.0
        for (
            _,
            mode,
            account,
            code,
            a,
            c,
            side,
            shares,
            net,
            currency,
            d,
            closed,
        ) in trades:
            if (
                a != account
                or c != code
                or currency != "CNY"
                or side not in ("buy", "sell")
                or not d
                or d > closed
                or not shares
                or shares <= 0
                or net is None
                or not (net < 0 if side == "buy" else net > 0)
            ):
                break
            balance += shares if side == "buy" else -shares
            if balance < 0:
                break
            cash += net
            if side == "buy":
                cost -= net
        else:
            if balance == 0 and cost > 0:
                modes[mode or "未标模式"].append(cash / cost * 100)
                if completed is not None:
                    completed.append(
                        (
                            trades[0][10],
                            code,
                            mode or "未标模式",
                            cash,
                            cash / cost * 100,
                        )
                    )
    return [
        [k, len(v), sum(x > 0 for x in v), round(median(v), 2)]
        for k, v in modes.items()
    ], len(grouped)


def holdings(root, day, previous, gaps, details=None):
    data = json.loads(
        (root / "holdings-checkup" / (day + ".json")).read_text(encoding="utf-8")
    )
    expected = data.pop("sha256")
    raw = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if (
        data["trade_date"] != day
        or hashlib.sha256(raw.encode()).hexdigest() != expected
    ):
        raise ValueError
    if data["status"] != "complete":
        gaps.append("持仓体检 " + data["status"])
    if details is not None:
        details.extend(data["holdings"])
    groups = optional(
        gaps,
        "题材归档",
        lambda: read(root / "theme-intraday-breadth" / (day + ".json"), day),
        None,
    )
    rows = []
    for h in data["holdings"]:
        names = []
        for g in (groups or {}).get("groups", {}).values():
            if g["source"]["date"] == previous and h["code"] in g["members"]:
                names.append(
                    g["name"]
                    + ("（点名）" if g["kind"] == "prior_named_table" else "（概念）")
                )
        rows.append(
            [
                h["name"] + " " + h["code"],
                h.get("trade_mode"),
                " / ".join(names) or ("未匹配" if groups is not None else "未计算"),
                h["hot_rank_trend"].get("latest_rank"),
                h["ticks"]["status"],
                h["notices"].get("recent_3d_count"),
                h.get("monitor_status"),
            ]
        )
    return rows


def build_private(root, day, cal, actor):
    gaps = []
    start = cal["history"][-19]

    days = [*cal["history"], day]
    completed = []
    details = []
    with closing(get_readonly_connection()) as conn:
        conn.execute("BEGIN")
        results, total = optional(
            gaps, "交易思路", lambda: outcomes(conn, start, day, completed), ([], None)
        )
        sales = optional(gaps, "卖出回看", lambda: sold(conn, days, start, gaps), [])
        frames = history(conn, days)
    groups = optional(
        gaps, "分组回看", lambda: attribution(root, days, frames, completed), []
    )
    positions = optional(
        gaps,
        "持仓体检",
        lambda: holdings(root, day, cal["previous"], gaps, details),
        [],
    )
    checks = optional(gaps, "持仓依据", lambda: reasons(details, frames, days), [])
    focus = [r[0] for r in checks if r[-1].startswith("需复核")]
    covered = sum(r[1] for r in results)
    coverage = f"{covered}/{total}" if total is not None else "未计算"
    sections_list = [
        {
            "title": "持仓理由与变化",
            "columns": "持仓|入场日|原始理由|失效条件|当日行业|涨跌 %|行业中位 %|相对行业 pp|昨日高度→当日|[判断]".split(
                "|"
            ),
            "rows": checks,
            "note": "原文来自同日体检。仅核对客观变化。相同申万行业至少5只其他股票可比，连续两日跑输且当日下跌，或上日高度前排在相同概念内退出，提示复核。未覆盖和自由文字条件由本人判断。",
        },
        {
            "title": "持仓与前夜题材",
            "columns": [
                "持仓",
                "模式",
                "对应题材",
                "近期人气",
                "分笔",
                "近三日公告",
                "监管来源",
            ],
            "rows": positions,
            "note": "只用同日持仓体检。未匹配指前夜样本未覆盖，不能推断题材逻辑失效。",
        },
        {
            "title": "卖出后回看",
            "columns": "卖出日|标的|卖出均价|后1日 %|后3日 %|后5日 %".split("|"),
            "rows": sales,
            "note": "近20个开放日按账户、日期、标的加权合并人民币卖出，包含部分卖出。以未扣费卖出均价与指定开放日复权收盘比较，不跳过停牌，不代表实际盈亏。",
        },
        {
            "title": "交易模式回看",
            "columns": ["模式", "闭合数", "盈利数", "收益率中位数%"],
            "rows": results,
            "total": total,
            "note": f"{start} 至 {day} 最近20个开放日，已关闭思路覆盖 {coverage}。整段净现金流除以买入净支出，仅统计人民币、同账户同标的、现金流完整且股数归零的思路。按当前账本回看，可能含事后补录。不同于账户区间收益，样本少不做排序。",
        },
        {
            "title": "交易模式、入场环境和位置",
            "columns": "分组|类别|笔数|盈利笔数|盈利占比 %|收益中位 %|亏损额占全部亏损 %".split(
                "|"
            ),
            "rows": groups,
            "note": "入场日前一开放日已生成的归档确定环境。先看事前核心，再比较前一日完整概念内涨停高度，后排仅指同题材有更高板的涨停股。未覆盖单列。每种分组分别计算，少于3笔不展示比例或中位。",
        },
    ]
    body = render_private(day, actor, focus, sections_list, gaps)
    atomic_write_text(
        root / "market-followup" / day / "private.html", page(day + " 个人复盘", body)
    )


def relative(frame, c):
    sector = frame.get("industry", {}).get(c)
    prices = frame.get("pct", {})
    change = prices.get(c)
    peers = (
        [
            v
            for k, v in prices.items()
            if k != c and v is not None and frame["industry"].get(k) == sector
        ]
        if sector
        else []
    )
    mid = round(median(peers), 2) if len(peers) >= 5 else None
    return (
        sector,
        change,
        mid,
        round(change - mid, 2) if None not in (change, mid) else None,
    )


def reasons(details, frames, days):
    old, now = [frames.get(d, {}) for d in days[-2:]]
    rows = []
    for h in details:
        code = h["code"]
        sector, change, mid, delta = relative(now, code)
        previous, _, _, before = relative(old, code)
        roles = []
        warnings = []
        for key, (name, members) in old.get("lists", {}).items():
            if code not in members or code not in (leading(old, key) or set()):
                continue
            new = leading(now, key)
            if new is None or code not in now["lists"][key][1]:
                roles.append(name + " 待核")
            elif code in new:
                roles.append(name + " 保持")
            else:
                roles.append(name + " 退出")
                warnings.append("高度变化")
        if (
            sector == previous
            and None not in (before, delta, change)
            and max(before, delta, change) < 0
        ):
            warnings.append("连续跑输行业且当日下跌")
        if not h.get("entry_date") or h["entry_date"] > days[-2]:
            warnings = []
        rows.append(
            [
                h["name"] + " " + code,
                h.get("entry_date"),
                h.get("entry_reason") or "未记录",
                h.get("failure_condition") or "未记录",
                sector,
                change,
                mid,
                delta,
                "、".join(roles) or "无已核验前排对照",
                "需复核 · " + "、".join(sorted(set(warnings)))
                if warnings
                else "原始条件待人工核对",
            ]
        )
    return rows


def tier(frame, stock, cores):
    if stock in cores:
        return "事前核心"
    if not frame.get("same_day") or not frame.get("limits"):
        return "未归组"
    ranks = set()
    for code in frame["limits"]:
        if code[:6] != stock:
            continue
        for key, (_, names) in frame["lists"].items():
            head = leading(frame, key)
            if head and code in names:
                ranks.add("高度前排" if code in head else "同题材后排")
    return "高度前排" if "高度前排" in ranks else "同题材后排" if ranks else "未归组"


def attribution(root, days, frames, completed):
    groups = defaultdict(list)
    total_loss = sum(-cash for _, _, _, cash, _ in completed if cash < 0)
    rosters = {}
    for entry, stock, mode, cash, ret in completed:
        prev = days[days.index(entry) - 1] if entry in days[1:] else None
        frame = frames.get(prev, {})
        if entry not in rosters:
            roster = (
                load(root, "course-opening-auction", entry).get("selection", {})
                if prev
                else {}
            )
            rosters[entry] = (
                {r["code"][:6] for r in roster["members"] if r.get("core") is True}
                if frozen(roster, entry, prev)
                else set()
            )
        role = tier(frame, stock, rosters[entry])
        env = (frame.get("state") if frame.get("same_day") else None) or "未归组"
        for key in (
            ("交易模式", mode),
            ("入场环境", env),
            ("事前位置", role),
            ("模式与环境", mode + " · " + env),
            ("模式与位置", mode + " · " + role),
        ):
            groups[key].append((cash, ret))
    rows = []
    for (kind, name), events in sorted(groups.items()):
        n = len(events)
        wins = sum(c > 0 for c, _ in events)
        loss = sum(-c for c, _ in events if c < 0)
        rows.append(
            [
                kind,
                name,
                n,
                wins,
                round(wins / n * 100, 1) if n >= 3 else None,
                round(median(v for _, v in events), 2) if n >= 3 else None,
                round(100 * loss / total_loss, 1) if total_loss and n >= 3 else None,
            ]
        )
    return rows


def sold(conn, days, start, gaps):
    groups = defaultdict(list)
    for account, d, c, market, name, qty, price in conn.execute(
        """
        SELECT account_id,biz_date,stock_code,market,stock_name,shares,price FROM broker_executions
        WHERE is_void=0 AND direction='sell' AND currency='CNY' AND biz_date BETWEEN ? AND ?
        ORDER BY biz_date DESC,stock_code,account_id,exec_time,id""",
        (start, days[-1]),
    ):
        if d not in days or market not in ("SH", "SZ", "BJ") or not c or len(c) != 6:
            gaps.append("卖出日期或证券市场未核验")
            continue
        groups[account, d, c + "." + market].append((name, qty, price))
    cache = {}

    def quote(d):
        if d not in cache:
            cache[d] = optional(
                gaps, d + " 复权行情", lambda: adjusted(conn, d), ({}, {})
            )
        return cache[d]

    rows = []
    for (_, d, code), items in groups.items():
        if not all((value(q) or 0) > 0 and (value(p) or 0) > 0 for _, q, p in items):
            gaps.append("卖出数量或价格不完整")
            continue
        average = sum(q * p for _, q, p in items) / sum(q for _, q, _ in items)
        factor = quote(d)[1].get(code)
        row = [d, (items[-1][0] or "") + " " + code, round(average, 4)]
        i = days.index(d)
        for n in (1, 3, 5):
            if i + n >= len(days):
                row.append("未到期")
                continue
            close = quote(days[i + n])[0].get(code)
            row.append(
                round(100 * (close / (average * factor) - 1), 2)
                if close and factor
                else None
            )
        rows.append(row)
    return rows
