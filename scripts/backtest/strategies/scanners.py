"""读取生产选股归档。统一以收盘为研究起点，原扫描时刻另存，拒绝跨日补稿。"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from datetime import datetime
from functools import partial
from pathlib import Path

from services.emotion_leader.history import normalize_code

from ..data.calendar import TZ, local, stamp
from ..data.sources import INVALID
from ..registry import MONITOR_REPLAYS, Playback, Strategy
from .post import _apply
from .post_sources import Archive, Item
from .selection import SCREENS, filter_archive

BAD = (*INVALID, csv.Error, StopIteration)


def require(ok, reason="筛选口径、日期或数量未通过核对"):
    if not ok:
        raise ValueError(reason)


def recorded(m, path, day, *, after="15:00", expected=None):
    """无不可变发布记录时取文件最后写入时刻。复制、修订或补写跨日均不倒签。"""
    key = m.relative(path)
    raw = path.read_bytes()
    when = datetime.fromtimestamp(path.stat().st_mtime, TZ)
    sha = hashlib.sha256(raw).hexdigest()
    m.track(key, sha, when)
    require(expected is None or expected == sha, "同一来源的文件摘要变化")
    require(
        local(day, after) <= when and when.date().isoformat() == day,
        "归档未在当日有效时段内完成",
    )
    return raw, when


def items(rows, reason, group, key="code"):
    return [
        Item(normalize_code(r[key]), r["name"], reason, f"{group}/{i}")
        for i, r in enumerate(rows)
    ]


def volume(m, day, stage):
    from tools.volume_buildup import final_cohorts as cohorts

    group = "A" if stage == "volume-buildup" else "B"
    folder = m.base / "volume-buildup/runs" / day
    receipt = folder / "enhanced-v2/run-receipt.json"
    if not receipt.is_file():
        return None
    hashes = {}
    evidence = cohorts.archived_recent(folder, hashes)
    doc, _ = cohorts.verified_recent(folder, evidence, hashes)
    times = [recorded(m, Path(p), day, expected=h)[1] for p, h in hashes.items()]
    raw, _ = recorded(m, receipt, day, expected=hashes[str(receipt)])
    when = stamp(json.loads(raw)["completed_at"])
    require(local(day, "15:00") <= when <= max(times))
    snap = cohorts.snapshot(doc)
    require(len({r["code"] for r in doc["rows"]}) == len(doc["rows"]))
    by_code = {r["code"]: r for r in doc["rows"]}
    rows = []
    for code, r in snap["signals"][group].items():
        limit_check = by_code[code]["limit_down_check"]
        quote = m.daily(day, code)
        limits = m._packet(day, "stk_limit")
        require(
            quote
            and limits
            and limit_check["status"] == "clear"
            and limit_check["date"] == day
            and 0 < limit_check["down_limit"] < limit_check["close"] - 1e-8
            and math.isclose(quote.close, limit_check["close"], abs_tol=1e-8)
            and math.isclose(
                float(limits[1][code][1]), limit_check["down_limit"], abs_tol=1e-8
            ),
            "最终名单跌停核验、收盘或限价不符",
        )
        times.append(limits[0])
        require(
            r["code"] == code
            and by_code[code]["name"] == r["name"]
            and not code.endswith(".BJ")
            and code not in snap["excluded"] | snap["pending"]
            and r.get("today_limit_down") is not True
        )
        require(r["start_date"] <= r["end_date"] <= day and r["occurrence_date"] == day)
        if group == "A":
            require(r["end_date"] == day and r["volume_ratio"] >= 2 - 1e-9)
            why = "持续堆量 · " + cohorts.BRANCHES[r["third_bar"]]
        else:
            require(
                r["end_date"] < r["limit_date"] < day and r["structure_broken"] is False
            )
            why = "涨停后缩量 · " + r["limit_date"]
        rows.append(Item(code, r["name"], why, "当日" + group + "/" + code))
    status = "partial" if doc["status"] == "partial" or snap["pending"] else "complete"
    return evidence, Archive(
        "archived_final",
        doc["version"],
        status,
        max(times),
        rows,
        {"source_at": when.isoformat()},
    )


def wide(m, day, stage):
    from tools import tgb_wide_range_notify as source
    from tools.tgb_wide_range_archive import read_receipt

    base = m.base / stage
    root = base / "runs" / day
    if (
        not (root / "verification.txt").is_file()
        and not (root / "SHA256SUMS").is_file()
    ):
        return None
    run = source.run_archive(base, day)
    if run != root:
        recorded(m, root / "SHA256SUMS", day)
    raw, sealed = recorded(m, run / "SHA256SUMS", day)
    paths = [line.split("  ", 1)[1] for line in raw.decode().splitlines()]
    require(len(set(paths)) == len(paths), "归档清单有重复文件")
    receipt = read_receipt(run)
    require(receipt["status"] in ("complete", "partial"), "宽幅震荡初筛失败或已跳过")
    require(
        receipt["run_date"] == receipt["market_date"] == day
        and receipt["calendar_today"] == "1"
    )
    require(receipt.get("screen_rules") == "ma30_v1", "宽幅震荡缺同口径 MA30 归档")
    when = stamp(receipt["verified_at"])
    require(local(day, "15:00") <= when <= sealed)
    candidates = source.read_candidates(run, require_ma30=True)
    require(len(candidates) == int(receipt["candidates"]))
    for code, row in candidates.items():
        bar = m.daily(day, code)
        require(
            bar and math.isclose(bar.close, float(row["close_qfq"]), abs_tol=0.005),
            "当日候选收盘与日线不符",
        )
    require(
        hashlib.sha256((run / "SHA256SUMS").read_bytes()).digest()
        == hashlib.sha256(raw).digest()
    )
    return run / "candidates.csv", Archive(
        "archived_screen",
        "ma30_v1",
        receipt["status"],
        sealed,
        items(candidates.values(), "宽幅震荡通过 MA30 初筛", "rows"),
        {"source_at": when.isoformat(), "retry": run != root},
    )


def other(m, day, stage):
    from services.shape_pilot import additional

    base = m.base / stage
    if stage in ("ma-breakout", "no-new-low"):
        path = base / (day + ".json")
    elif stage == "opening-large-bearish":
        path = base / day / "report.json"
    else:
        path = base / (day + ".md")
    if not path.is_file():
        return None
    start = {
        "ma-breakout": "14:45",
        "tail-scan": "14:40",
        "opening-large-bearish": "09:40",
    }.get(stage, "15:00")
    raw, when = recorded(m, path, day, after=start)
    version = stage + "-list-v1"
    at = when
    status = "partial"
    if stage == "string-yang":
        result = additional.strings(m.base, m.axis[: m._positions[day] + 1])
        require(result["sha256"] == [hashlib.sha256(raw).hexdigest()])
        rows = items(result["rows"], "串阳后首根放量阴线", "首阴确认池")
    elif stage == "ma-breakout":
        selected, _, h = additional.snapshot(m.base, day)
        require(h == hashlib.sha256(raw).hexdigest())
        at = stamp(json.loads(raw)["snapshot_at"])
        require(at <= when < local(day, "15:01"))
        version = "ma4-5-13-v1"
        rows = items(selected, "历史龙头均线拐头且突破双均额", "candidates")
    elif stage == "no-new-low":
        d = json.loads(raw)
        scan = d["scan"]
        rules = scan["definition"]
        require(
            d["date"] == scan["date"] == day
            and scan["status"] in ("ok", "partial")
            and rules["logic_version"] == "horizontal_v2"
            and rules["following_bars_without_new_low"] == 7
            and rules["max_abs_window_return_pct"] == 5
            and rules["max_base_range_pct"] == 12
            and rules["max_close_deviation_pct"] == 8
            and rules["price_basis"] == "qfq_low"
        )
        selected = scan["candidates"]
        require(len(selected) == scan["candidate_count"] <= scan["universe_count"])
        for r in selected:
            require(
                r["latest_date"] == day
                and r["anchor_date"] < day
                and r["bar_count"] == 8
                and 0 <= r["base_range_pct"] <= 12 + 1e-9
                and 0 <= r["abs_window_return_pct"] <= 5 + 1e-9
                and 0 <= r["max_close_deviation_pct"] <= 8 + 1e-9
            )
        version = "horizontal_v2"
        reason = "七天横盘机械入选，未经 PK 截取" if "pk" in d else "七天横盘机械入选"
        rows = items(selected, reason, "scan/candidates")
    elif stage == "opening-large-bearish":
        d = json.loads(raw)
        require(
            d["date"] == day
            and d["cutoff"] == "09:40"
            and 0 < len(d["items"]) <= d["universe"]
        )
        require(len({r["code"] for r in d["items"]}) == len(d["items"]))
        rows = []
        require(
            any(
                r["status"] not in ("minute_missing", "minute_needed")
                for r in d["items"]
            ),
            "全部分钟数据均未核实",
        )
        at = local(day, "09:40")
        for i, r in enumerate(d["items"]):
            if r["status"] == "hit":
                bar = r["minute"]
                require(
                    bar["time"] == day + " 09:40:00"
                    and r["anchor"] < day
                    and 0 < bar["vol"] < math.inf
                    and r["upper"] < bar["close"] < math.inf
                    and r["upper"] > 0
                    and r["high"] >= r["upper"]
                )
                rows.append(
                    Item(
                        r["code"],
                        r["name"],
                        "09:40 突破前期放量阴线实体上沿",
                        f"items/{i}",
                    )
                )
    elif stage == "pattern-scan":
        text = raw.decode()
        require(text.splitlines()[0].strip() == f"# 形态篇选股观察清单 · {day}  [判断]")
        counts = re.findall(
            r"^- (?:命中数量：(\d+)|部分覆盖，已判定样本中命中 (\d+) 只)$",
            text,
            re.MULTILINE,
        )
        require(len(counts) == 1 and "数据源异常" not in text)
        body = text.split("## 四条件共振池 [判断]\n")[1].split("\n## ")[0]
        rows = [
            Item(additional.stock(c), name.strip(), "形态篇四条件共振", "共振池/" + c)
            for c, name in re.findall(
                r"^\| (\d{6}) \| ([^|\n]+) \|", body, re.MULTILINE
            )
        ]
        require(len(rows) == int("".join(counts[0])) and (rows or "无命中" in body))
    elif stage == "tail-scan":
        text = raw.decode()
        clock = re.fullmatch(
            r"# 尾盘强势股观察清单 · " + day + r" (14:4\d:\d{2})", text.splitlines()[0]
        )
        counts = re.findall(r"全市场扫 \d+ 只 → 命中 \*\*(\d+)\*\* 只", text)
        require(clock and len(counts) == 1)
        at = local(day, clock[1])
        require(at <= when < local(day, "15:00"))
        rows = [
            Item(code, name, "尾盘强势股当次名单", "尾盘/" + code)
            for name, code in re.findall(
                r"^- \*\*([^*\n]+)\*\*（(\d{6}\.(?:SZ|SH|BJ))）涨", text, re.MULTILINE
            )
        ]
        require(len(rows) == int(counts[0]) and (rows or "本次无满足条件个股" in text))
    else:
        raise ValueError("未知名单来源")
    # 以上扫描没有独立完整发布回执，即使数量一致也只列部分证据。
    return path, Archive(
        "archived_screen",
        version,
        status,
        max(when, local(day, "15:00")),
        rows,
        {
            "source_at": at.isoformat(),
            "source_gaps": ["无独立完整名单回执，按部分覆盖观察"],
        },
    )


def replay(m, *, name, stages, reader, folder):
    book = Playback()
    if name == "monthly-focus":
        from .records import closed_releases

        book.batches.extend(closed_releases(m))
    for day in m.days:
        for stage in stages:
            meta = {
                "strategy": name,
                "stage": stage,
                "day": day,
                "batch": f"{stage}-{day}",
                "evidence": f"{folder}/{day}",
                "verified": False,
                "status": "source_failed",
            }
            try:
                result = reader(m, day, stage)
                if result is None:
                    continue
                path, archive = result
                meta["evidence"] = m.relative(path) if isinstance(path, Path) else path
                if archive.status == "skipped":
                    meta.update(status="skipped", reason=archive.details["reason"])
                    book.batches.append(meta)
                    continue
                require(archive.status in ("partial", "complete"))
                if name in SCREENS and (day, name, stage) not in m.legacy_selection:
                    archive = filter_archive(m, day, archive)
                batch = Playback()
                _apply(m, batch, meta, archive)
                book.extend(batch)
            except BAD as exc:
                # 不输出档案原文、堆栈、外部路径或持有者标识。
                reason = (
                    str(exc)
                    if type(exc) is ValueError
                    and str(exc)
                    and all(x not in str(exc) for x in ("/", "\\", "'", '"', "\n"))
                    else "来源校验失败"
                )
                meta.update(reason=reason[:100], verified=False, status="source_failed")
                m.missing(meta["batch"], meta["reason"])
            book.batches.append(meta)
    return book


def entries():
    from . import course_screens, derived, records, volume_c, yin_close
    from .julei_fractal import entries as fractal_entries

    yield from course_screens.entries()
    yield from derived.entries()
    yield from volume_c.entries()
    yield from yin_close.entries()
    yield from records.entries()
    yield from fractal_entries()
    for name, title in (
        ("volume-buildup", "持续堆量 · 最终 A"),
        ("limit-shrink", "涨停后缩量 · 最终 B"),
        ("tgb-wide-range", "宽幅震荡 · MA30"),
        ("ma-breakout", "均线突破 · 历史龙头"),
        ("string-yang", "串阳首阴"),
        ("pattern-scan", "形态篇四条件共振"),
        ("tail-scan", "尾盘强势股"),
        ("no-new-low", "七天横盘 · 全候选"),
        ("opening-large-bearish", "开盘过大阴"),
    ):
        if name in ("volume-buildup", "limit-shrink"):
            yield name, title, "volume-buildup/runs", (name,), volume
        elif name == "tgb-wide-range":
            yield name, title, name + "/runs", (name,), wide
        else:
            yield name, title, name, (name,), other


def strategies():
    return [
        Strategy(
            name,
            title + "（仅历史研究）" if name in MONITOR_REPLAYS else title,
            "screen-replay-1",
            stages,
            folder,
            partial(replay, name=name, stages=stages, reader=reader, folder=folder),
            history_only=name in MONITOR_REPLAYS,
        )
        for name, title, folder, stages, reader in entries()
    ]
