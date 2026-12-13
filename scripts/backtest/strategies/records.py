"""历史天量与月线重点层。仅认当次定稿证据，不从当前池状态反查历史。"""

from __future__ import annotations

import json
import math
import re
from datetime import date, timedelta

from services.board_break_intraday.data import digest
from services.shape_pilot.additional import stock
from services.volume_record.history import fingerprint, metric_spec

from ..data.calendar import local, sql_stamp, stamp
from .post_sources import Archive, Item
from .scanners import recorded, require


def lifetime(m, day, stage):
    metric = stage.split("-")[-1]
    spec = metric_spec(metric)
    directory = m.base / "volume-record" / ("amount" if metric == "amount" else "")
    path = directory / (day + ".json")
    if not path.is_file():
        return None
    raw, when = recorded(m, path, day)
    d = json.loads(raw)
    sha = d.pop("sha256")
    require(
        sha == fingerprint(d)
        and d["version"] == spec["version"]
        and d["metric"] == metric
        and d["date"] == day
        and d["input_by"]
        and d["status"] in ("complete", "partial"),
        "天量回执身份或摘要错误",
    )
    generated = stamp(d["generated_at"])
    require(
        local(day, "16:00") <= generated <= when
        and isinstance(d["input_by"], str)
        and d["input_by"].strip()
    )
    definition = d["definition"]
    coverage = d["coverage"]
    require(
        definition["comparison"] == "strictly_greater"
        and definition["history"] == "since_listing"
        and definition["unit"] == spec["unit"]
        and definition["metric"] == "raw_daily_" + spec["field"]
    )
    require(
        0 < coverage["evaluated"] <= coverage["requested"] == coverage["universe"]
        and type(d["matched_count"]) is int
        and d["matched_count"] == len(d["stocks"]) <= coverage["evaluated"]
    )
    require(
        d["is_exhaustive"] is (d["status"] == "complete")
        and (not d["is_exhaustive"] or not (d["failed_codes"] or d.get("gaps")))
    )
    prior = {r["code"] for r in d.get("prior_observation_exclusions", [])}
    require(
        len(prior)
        == len(d.get("prior_observation_exclusions", []))
        == coverage.get("excluded_by_prior_observation", 0)
        and not prior.intersection(d["failed_codes"])
        and len(set(d["failed_codes"])) == len(d["failed_codes"])
        and all(
            type(coverage[x]) is int and coverage[x] >= 0
            for x in (
                "suspended",
                "first_listing_day",
                "requested",
                "universe",
                "evaluated",
            )
        )
        and coverage["evaluated"]
        + coverage["suspended"]
        + coverage["first_listing_day"]
        + len(d["failed_codes"])
        == coverage["requested"]
        and len(prior) + len(d["stocks"]) <= coverage["evaluated"],
        "天量覆盖与历史反例计数不一致",
    )
    packet = m._packet(day, "daily")
    require(packet, "天量缺当日行情")
    rows = []
    for i, r in enumerate(d["stocks"]):
        code = r["code"]
        latest, previous = r[spec["value"]], r[spec["previous"]]
        require(
            code not in d["failed_codes"]
            and code not in prior
            and r["history_first_date"] == r["list_date"]
            and date.fromisoformat(r["list_date"])
            <= date.fromisoformat(r["previous_max_date"])
            < date.fromisoformat(day)
            and r["history_through"] == day
            and 0 < previous < latest < math.inf
            and math.isclose(
                latest, float(packet[1][code][spec["field"]]), abs_tol=1e-5
            )
            and math.isclose(latest / previous, r["multiple"], abs_tol=1e-6)
        )
        rows.append(
            Item(
                code,
                r["name"],
                f"原始{spec['label']}为上市以来前高的 {r['multiple']:.3f} 倍",
                f"stocks/{i}",
            )
        )
    return path, Archive(
        "archived_screen",
        spec["version"],
        d["status"],
        max(when, packet[0]),
        rows,
        {
            "source_at": generated.isoformat(),
            "evaluated": coverage["evaluated"],
            "universe": coverage["universe"],
            "source_gaps": [] if d["is_exhaustive"] else ["历史基线或全市场证据不全"],
        },
    )


def monthly(m, day, stage):
    path = m.base / "monthly-pattern" / (day + ".md")
    version = "monthly_focus_score_v1"
    if not day.endswith("-02"):
        return "monthly-pattern", Archive(
            "archived_screen",
            version,
            "skipped",
            local(day, "15:00"),
            [],
            {"reason": "非每月 2 日正式扫描日"},
        )
    if not path.is_file():
        return None
    raw, when = recorded(m, path, day)
    text = raw.decode()
    month = (date.fromisoformat(day).replace(day=1) - timedelta(1)).isoformat()[:7]
    (row,) = m.db.execute(
        "SELECT signal_month,status,created_at,updated_at,input_by,counts_json FROM monthly_pattern_runs WHERE scan_date=?",
        (day,),
    )
    at = max(sql_stamp(row[2]), sql_stamp(row[3]))
    m.track("sqlite:monthly_pattern_runs:" + day, digest(tuple(row)), at, 1)
    require(
        row[0] == month
        and row[1] == "complete"
        and local(day, "15:00") <= at <= when
        and text.startswith("# 月线模式观察池日报 · " + day + "\n")
        and f"- 扫描日：{day}\n" in text
        and f"- 信号月：{month}\n" in text
        and "- 运行状态：[事实] 完成\n" in text
        and row[4] == "launchd",
        "月线扫描记录与完成月或归档时间不一致",
    )
    gaps = ["月度运行记录与报告一致，未签名单独明细"]
    if "真实空候选（非采集故障）" in text:
        counts = json.loads(row[5])
        require(
            "## 专池重点层" not in text
            and "#### " not in text
            and all(
                type(counts[k]) is int and counts[k] == 0
                for k in (
                    "matched_candidates",
                    "pool_active",
                    "pool_technical_candidate",
                    "pool_fundamental_verified",
                    "pool_risk",
                )
            )
        )
        return path, Archive(
            "archived_screen",
            version,
            "complete",
            when,
            [],
            {"source_at": at.isoformat()},
        )
    require(f"综合观察分 100 分（{version}）" in text)
    (count,) = re.findall(r"^- 专池重点层：展示 (\d)/\1 只。$", text, re.MULTILINE)
    _, body = text.split("## 专池重点层（全市场前 3）\n")
    body = body.split("\n## ", 1)[0]
    full = re.search(r"^- 重点观察层：展示 10/(\d+) 只。$", text, re.MULTILINE)
    displayed = re.findall(
        r"^#### \d+\. (\d{6}) .*?（全市场第(\d+)）$", text, re.MULTILINE
    )
    outside = bool(
        full
        and int(full[1]) > 10
        and len({code for code, _ in displayed}) == 10
        and sorted(int(rank) for _, rank in displayed) == list(range(1, 11))
    )
    rows = []
    for i, (rank, code, name, score) in enumerate(
        re.findall(
            r"^(\d)\. (\d{6}) ([^｜\n]+)｜[^｜\n]+｜综合观察分 (\d+(?:\.\d+)?)/100$",
            body,
            re.MULTILINE,
        ),
        1,
    ):
        require(i == int(rank) <= 3 and 0 <= float(score) <= 100)
        if outside and code not in {c for c, _ in displayed}:
            gaps.append("专池含综合前十详情以外的合格股票")
        else:
            require(
                re.search(
                    r"^#### \d+\. "
                    + code
                    + " "
                    + re.escape(name)
                    + r"｜[^\n]*综合观察分 "
                    + re.escape(score)
                    + r"/100（全市场第\d+）$",
                    text,
                    re.MULTILINE,
                )
            )
        rows.append(
            Item(
                stock(code),
                name,
                "专池重点层，原始综合观察分 " + score,
                "重点层/" + rank,
                rank=i,
            )
        )
    require(len(rows) == int(count) and (rows or "当前没有同时满足" in body))
    return path, Archive(
        "archived_screen",
        version,
        "partial",
        when,
        rows,
        {
            "source_at": at.isoformat(),
            "source_gaps": gaps,
        },
    )


def entries():
    yield (
        "volume-record",
        "历史天量",
        "volume-record",
        ("record-volume", "record-amount"),
        lifetime,
    )
    yield (
        "monthly-focus",
        "月线模式 · 专池重点层",
        "monthly-pattern",
        ("monthly-focus",),
        monthly,
    )


def closed_releases(m):
    """月度名单可能在非交易日生成。独立登记，不借其他交易日的收盘价。"""
    for path in sorted((m.base / "monthly-pattern").glob("????-??-02.md")):
        d = path.stem
        if (
            not m.start <= d <= m.end
            or d in m.days
            or not re.fullmatch(r"\d{4}-\d{2}-02", d)
        ):
            continue
        try:
            _, at = recorded(m, path, d)
        except (OSError, ValueError):
            at = None
        yield {
            "strategy": "monthly-focus",
            "stage": "monthly-focus",
            "day": d,
            "batch": "monthly-focus-" + d,
            "status": "skipped",
            "outside_session": True,
            "verified": False,
            "available_at": at.isoformat() if at else None,
            "reason": "休市日存在月度文件，无同日收盘，不纳入统计",
        }
