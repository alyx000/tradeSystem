"""逐项读取历史资产，输出不含原始业务行的 Markdown 审计表。不取数，不改库。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.board_break_intraday import data, store
from services.course_core_minutes import _check_minutes
from services.dated_market_archive import read_source


def coverage(days, calendar):
    valid = sorted({d for d in days if calendar.get(d) == 1})
    if not valid:
        return "—", "—", 0, "—"
    first, last = date.fromisoformat(valid[0]), date.fromisoformat(valid[-1])
    expected = [
        calendar.get((first + timedelta(i)).isoformat())
        for i in range((last - first).days + 1)
    ]
    ratio = "日历缺口"
    if all(v in (0, 1) for v in expected):
        n = sum(expected)
        ratio = f"{len(valid)}/{n} ({len(valid) / n:.1%})"
    return valid[0], valid[-1], len(valid), ratio


def calendar_note(days, calendar):
    """独立披露真实记录边界。休市和日历未知均不纳入开放日的分子或分母。"""
    stamps = {x for x in days if x}
    closed = sum(calendar.get(x) == 0 for x in stamps)
    unknown = sum(calendar.get(x) not in (0, 1) for x in stamps)
    missing = sum(not x for x in days)
    if not (closed or unknown or missing):
        return ""
    parts = []
    if stamps:
        parts.append(f"原始日期 {min(stamps)} 至 {max(stamps)}")
    if closed:
        parts.append(f"休市 {closed} 日")
    if unknown:
        parts.append(f"日历未知 {unknown} 日")
    if missing:
        parts.append(f"缺日期 {missing} 项")
    return "，" + "，".join(parts)


def inspect_assets(root, db):
    calendar = dict(
        db.execute("SELECT date,is_open FROM trade_calendar WHERE exchange='SSE'")
    )
    base = root / "data/reports"
    table = []
    failures = Counter()

    def add(key, days, notes):
        table.append(
            "| "
            + " | ".join(
                map(
                    str,
                    [
                        key,
                        *coverage(days, calendar),
                        notes + calendar_note(days, calendar),
                    ],
                )
            )
            + " |"
        )

    def dates(table_name, field, where="1"):
        return [
            r[0] for r in db.execute(f"SELECT {field} FROM {table_name} WHERE {where}")
        ]

    print(
        "# 历史资产实测\n\n[事实] 按本地 SSE 逐自然日日历计算，首末列取有记录的开放日。"
        "日覆盖率的分母为该行首末日之间的全部开放日，不能推断全市场逐股完整。"
        "单日快照只有一个观测点，事件日比例不代表漏采率。缺口、未验签与已核验空样本分别解释。\n"
    )
    for year in sorted({d[:4] for d in calendar}):
        print(
            f"- SSE {year} 年共 {sum(d[:4] == year for d in calendar)} 条，"
            f"{sum(v for d, v in calendar.items() if d[:4] == year)} 个开放日"
        )
    bars = list(
        db.execute("""SELECT b.trade_date,count(*),m.usable_count,
        sum(b.open>0 AND b.low>0 AND b.high>=max(b.open,b.close) AND b.low<=min(b.open,b.close)
        AND b.vol>0 AND b.amount>0 AND b.adj_factor>0)
        FROM weekly_dip_daily_bars b JOIN weekly_dip_bar_manifests m ON b.trade_date=m.trade_date
        WHERE m.status='certified' GROUP BY b.trade_date""")
    )
    add(
        "周回撤日线与因子",
        [d for d, n, m, k in bars if n == m and n == k],
        f"{sum(r[1] for r in bars):,} 条，{len(bars)} 天有认证，整日匹配且 OHLCV 与因子为正才计日",
    )
    print(
        f"- 周回撤原表起止 {min(r[0] for r in bars)} 至 {max(r[0] for r in bars)}，"
        f"合法行 {sum(r[3] for r in bars):,}，含事后回补，禁止倒签"
    )
    counts = defaultdict(dict)
    sources = [
        ("盘后日线", "cache/market.pkl", "get_market_daily_quotes", "daily"),
        ("盘后因子", "cache/factors.pkl", "get_adj_factor", "adj_factor"),
        ("实际限价", "limits-{}.pkl", "get_stock_limit_prices", "stk_limit"),
        ("停复牌名单", "suspensions-{}.pkl", "get_suspend_list", "suspend_d"),
        (
            "上市退市宇宙",
            "universe.pkl",
            "get_stock_universe_as_of",
            "stock_basic:L+D+P:as_of",
        ),
    ]
    for file in sorted(base.glob("volume-buildup/runs/*/report.json")):
        day = file.parent.name
        if not calendar.get(day):
            continue
        m = json.loads(file.read_bytes())
        for key, pattern, capability, source in sources:
            try:
                rows, receipt = read_source(
                    file.parent,
                    m,
                    day,
                    pattern.format(day),
                    capability,
                    "tushare:" + source,
                )
                if (
                    m["date"] != day
                    or not receipt["captured_at"].startswith(day)
                    or any(
                        str(r.get("trade_date", day)).replace("-", "")
                        != day.replace("-", "")
                        for r in rows
                    )
                ):
                    raise ValueError("日期错位")
                counts[key][day] = len(rows)
            except (OSError, ValueError, KeyError, TypeError):
                failures[key] += 1
    for key, *_ in sources:
        v = counts[key]
        add(
            key,
            v,
            f"同日回执与 SHA 通过 {sum(v.values()):,} 行，目录存在但未通过 {failures[key]} 日",
        )
    historic = {}
    for p in base.glob("intraday-pattern-strict-core/*/market/*_daily.csv"):
        with p.open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        if rows and all(r["trade_date"] == p.name[:8] for r in rows):
            historic[date.fromisoformat(p.name[:8]).isoformat()] = len(rows)
    add(
        "旧专项市场 CSV",
        historic,
        f"{sum(historic.values()):,} 条，回看用，未作为交易源",
    )
    names = (
        "adj_factor",
        "daily_basic",
        "regulatory_suspend",
        "stock_st",
        "stk_limit",
        "limit_step",
        "stock_basic",
        "ths_member",
        "moneyflow_cnt_ths",
        "top_inst",
        "disclosure_date",
        "earnings_forecast",
        "earnings_express",
        "limit_cpt_list",
    )
    for name in names:
        days, stats, providers = set(), Counter(), set()
        for day, provider, status, raw, sha, n in db.execute(
            """SELECT target_date,provider,status,payload_json,
               payload_hash,row_count FROM raw_interface_payloads WHERE interface_name=?""",
            (name,),
        ):
            providers.add(provider)
            if hashlib.sha256(raw.encode()).hexdigest() != sha:
                stats["哈希异常"] += 1
                continue
            payload = json.loads(raw)
            if (
                payload.get("interface_name") != name
                or len(payload.get("rows", [])) != n
            ):
                stats["行数或身份异常"] += 1
                continue
            stats[status] += 1
            if status == "success" and n > 0:
                days.add(day)
        add(
            f"`{name}`",
            days,
            ", ".join(sorted(providers)) + " " + str(dict(stats)) + "，仅非空成功计日",
        )
    fields = defaultdict(list)
    for day, raw in db.execute(
        "SELECT date,raw_data FROM daily_market WHERE raw_data IS NOT NULL"
    ):
        env = json.loads(raw)
        d = env.get("raw_data") or {}
        if day != env.get("date") or day != d.get("date"):
            continue
        for key, sub in [
            ("limit_up", "stocks"),
            ("limit_down", "stocks"),
            ("market_strength", "rows"),
            ("sector_increment", "components"),
            ("tracked_theme_members", "snapshots"),
            ("broken_board_pool", "stocks"),
            ("consecutive_pool", "rows"),
            ("breadth", "total"),
            ("indices", "shanghai"),
            ("total_volume", "total_billion"),
            ("board_break_feedback", "details"),
        ]:
            item = d.get(key) or {}
            if (
                isinstance(item, dict)
                and item.get(sub)
                and not item.get("error")
                and item.get("trade_date", day) == day
            ):
                fields[key].append(day)
        members = ((d.get("theme_launch") or {}).get("evidence") or {}).get(
            "membership"
        ) or {}
        if members.get("date") == day and members.get("themes"):
            fields["theme_launch.membership"].append(day)
    for key, days in sorted(fields.items()):
        add(f"`{key}`", days, "双写信封同日非空，含部分覆盖，按分项回执使用")
    for name, field, where in [
        ("teacher_notes", "date", "1"),
        ("teacher_notes", "date", "published_at IS NOT NULL"),
        ("daily_reviews", "date", "step5_leaders IS NOT NULL"),
        ("leader_tracking", "first_seen_date", "1"),
        ("main_themes", "date", "1"),
        ("market_timing_signal", "trade_date", "close>0"),
        ("daily_volume_concentration", "date", "1"),
        ("monthly_pattern_financial_snapshots", "financial_ann_date", "1"),
        ("monthly_pattern_financial_snapshots", "version_visible_date", "1"),
    ]:
        days = dates(name, field, where)
        add(
            f"`{name}.{field}`",
            days,
            f"{len(days):,} 行（含休市日），{where if where != '1' else '事件分布'}",
        )
    for name in ["monthly_pattern_bars", "monthly_pattern_financial_snapshots"]:
        col = "month_end" if name.endswith("bars") else "report_period"
        print(
            f"- {name} 期间、期数和行数",
            *db.execute(
                f"SELECT min({col}),max({col}),count(distinct {col}),count(*) FROM {name}"
            ).fetchone(),
        )
    mins = defaultdict(set)
    minute_files = 0
    for p in base.glob("intraday-pattern-*/**/*_minute.csv"):
        with p.open(encoding="utf-8-sig") as stream:
            minute_files += 1
            for r in csv.DictReader(stream):
                stamp = r.get("datetime", "")
                if stamp and r.get("close") and float(r["close"]) > 0:
                    mins[stamp[:10]].add((p.name[:9], stamp))
    add(
        "旧研究分钟 CSV",
        mins,
        f"{minute_files} 个文件，代码和时刻去重共 {sum(map(len, mins.values())):,}，非实时",
    )
    for label in (
        "course-core-minutes",
        "theme-intraday-breadth/minutes",
        "course-opening-auction",
        "course-board-events",
        "limit-up-orderbook",
        "limit-down-orderbook",
        "index-volume-monitor/ohlcv-5m",
        "tdx-index-5m",
    ):
        days = []
        actual = expected = 0
        status = Counter()
        for p in sorted((base / label).glob("20??-??-??.json")):
            d = json.loads(p.read_bytes())
            if d.pop("sha256", None) != data.digest(d) or d.get("trade_date") != p.stem:
                status["未验签"] += 1
                continue
            status[d.get("status")] += 1
            cov = d.get("coverage", {})
            if label.endswith("minutes"):
                n = 0
                for code, item in d["stocks"].items():
                    try:
                        _check_minutes(
                            item.get("minutes", item.get("bars")), code, p.stem
                        )
                        n += 1
                    except ValueError:
                        pass
                denom = cov["expected"]
            elif "orderbook" in label:
                n, denom = cov.get("sampled_slots", 0), cov.get("expected_slots", 24)
            elif "auction" in label:
                n, denom = cov.get("observed", 0), cov.get("expected", 0)
            elif "events" in label:
                n, denom = cov.get("verified_paths", 0), cov.get("selected", 0)
            else:
                n, denom = d.get("valid_count", 0), d["expected_full_day"]
            actual += n
            expected += denom
            if n:
                days.append(p.stem)
        add(label, days, f"已核对象或时槽 {actual}/{expected}，{dict(status)}")
    scans = defaultdict(list)
    population = Counter()
    for p in sorted(base.glob("board-break-intraday/*/*/*/*/manifest.json")):
        mode = p.parts[-5]
        try:
            d, _ = store.load(p)
        except ValueError:
            failures[mode] += 1
            continue
        scans[mode].append(d["date"])
        if mode != "live":
            continue
        stage = d["stage"]
        for k in ("candidates", "excluded", "unverified", "selected_codes"):
            population[k] += len(d.get(k) or [])
        for row in d["candidates"] + d["excluded"]:
            minute = row.get("minute") or {}
            if minute.get("rows"):
                population["分钟行"] += len(minute["rows"])
                scans["有分钟·" + stage].append(d["date"])
        scans[stage].append(d["date"])
        population["live/" + d["status"]] += 1
        pk = d.get("pk") or {}
        population["对局"] += len(pk.get("matches", []))
        if pk.get("status") == "complete":
            scans["有排名·" + stage].append(d["date"])
            population["PK候选"] += len(pk["rows"])
        if d["evaluation"]["status"] == "complete":
            scans["模型完成"].append(d["date"])
    for label, days in sorted(scans.items()):
        add(label, days, f"{len(days)} 条记录，含休市日。live、演练和诊断严格分离")
    for folder, pattern in [
        ("board-break", "*.md"),
        ("board-break/published", "*.json"),
        ("board-break-intraday/delivery", "*-result.json"),
        ("board-break-feedback", "*.json"),
        ("board-break-tail", "*/"),
        ("board-break-readiness", "*/"),
        ("board-break-rank-feedback", "*.html"),
        ("daily-leaders", "*.json"),
        ("emotion-leader", "*.json"),
        ("string-yang", "*.md"),
        ("trend-leader", "*.review.json"),
        ("tail-scan", "*.md"),
        ("opening-large-bearish", "*/report.json"),
    ]:
        days = []
        for p in (base / folder).glob(pattern):
            try:
                days.append(
                    date.fromisoformat(
                        (p.parent.name if p.name == "report.json" else p.name)[:10]
                    ).isoformat()
                )
            except ValueError:
                continue
        add(folder, days, f"{len(days)} 个存档对象，仅表示可定位，须另核状态与生成时间")
    print("- 断板盘中 live 逐批合计", dict(population))
    print("- 缺文件、缺成功回执或验签失败的计数", dict(failures))
    print(
        "\n| 资产 | 最早 | 最晚 | 开放日数 | 日覆盖率 | 对象与限制 |\n|---|---|---|---:|---|---|"
    )
    print("\n".join(table))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    root = parser.parse_args().source_root.resolve()
    with closing(
        sqlite3.connect((root / "data/trade.db").as_uri() + "?mode=ro", uri=True)
    ) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        inspect_assets(root, conn)
