"""本机补充选股与市场观察。独立保留归档证据，不改变标准成绩单分母。"""

import math
from datetime import datetime

from services.emotion_leader.history import normalize_code
from services.shape_pilot import additional

from ..config import parse_json
from ..data.calendar import TZ, local, sql_stamp, stamp
from ..data.sources import INVALID
from ..registry import MONITOR_SUPPLEMENTS
from ..reports import archive
from ..strategies.scanners import require
from ..strategies.selection import RULE, gate_at
from . import store


def item(r, at, ref, reason, **fields):
    return dict(
        code=normalize_code(r["code"]),
        name=r["name"],
        reason=reason,
        available_at=at.isoformat(),
        evidence=ref,
        industry=r.get("industry"),
        **fields,
    )


def board(m, day, path, at):
    dates = m.axis[: m._positions[day] + 1]
    result = additional.breaks(m.base, dates)
    raw = path.read_bytes()
    require(result["sha256"] == [archive.sha(raw)])
    doc = parse_json(raw)
    parsed = additional.rank_feedback._parse()(doc["text"], day)
    rows = {normalize_code(r["code"]): r for r in parsed["rows"]}
    require(local(day, "15:00") <= stamp(doc["created_at"]) <= at)
    hits = []
    for r in result["rows"]:
        p = rows[r["code"]]
        bar = m.daily(day, r["code"])
        require(
            bar
            and abs(bar.close - r["close"]) < 0.005
            and bar.available.date().isoformat() == day
        )
        hits.append(
            item(
                r,
                max(at, bar.available),
                m.relative(path) + "#" + r["code"],
                p["branch"],
                score=p["score"],
                score_kind="加权参考分",
                rank=p["pk_rank"],
                pk_wins=p["pk_wins"],
                price=r["close"],
                height=r["height"],
            )
        )
    return (
        result["status"],
        hits,
        {"source_at": doc["created_at"], "source_sha256": doc["sha256"]},
    )


def highs(m, day, path, at):
    raw = path.read_bytes()
    doc = parse_json(raw)
    source = doc["source"]
    require(
        doc["date"] == day
        and doc["market_count"] > 0
        and not source.get("coverage_violations")
        and source["quote_source"] == "tushare:daily"
        and source["adj_factor_source"] == "tushare:adj_factor"
        and local(day, "15:00") <= sql_stamp(doc["updated_at"]) <= at
        and len(doc["stocks"]) == doc["new_high_count"] <= doc["market_count"]
    )
    hits = []
    for i, r in enumerate(doc["stocks"]):
        bar = m.daily(day, r["code"])
        require(
            r["prev_high_date"] < day
            and r["adj_high"] > r["prev_adj_high"] > 0
            and bar
            and bar.available.date().isoformat() == day
            and bar.factor
            and math.isclose(bar.high * bar.factor, r["adj_high"], rel_tol=1e-6)
        )
        hits.append(
            item(
                r,
                max(at, bar.available),
                m.relative(path) + f"#stocks/{i}",
                "前复权历史新高",
                price=bar.close,
            )
        )
    details = {
        "reason": "核对当日命中及复权数据，未重建上市以来完整历史",
        "source_sha256": archive.sha(raw),
    }
    if (day, "new-high", "close") not in m.legacy_selection:
        gate, info = gate_at(m, day, sql_stamp(doc["updated_at"]))
        excluded = {}
        selected = []
        for row in hits:
            code = row["code"]
            if gate.excludes(code, row["name"]):
                excluded[code] = gate.audit["excluded"][code[:6]]
            else:
                selected.append(row)
        details.update(rule=f"adjusted-high-v1/{RULE}", selection_risk={**info, "excluded": excluded})
        hits = selected
    return "partial", hits, details


def read(m, asof):
    for day in m.days:
        for name, title, rule, pattern, reader in (
            (
                "board-break-close",
                "断板反包 · 盘后",
                "published-v1",
                "board-break/published",
                board,
            ),
            ("new-high", "历史新高", "adjusted-high-v1", "new-high", highs),
        ):
            path = m.base / pattern / (day + ".json")
            # 旧版已核名单升级时保留原身份，由 sync 逐项比对原件。
            monitor = (
                name in MONITOR_SUPPLEMENTS
                and (day, name, "close") not in m.legacy_selection
            )
            batch = {
                "day": day,
                "strategy": name,
                "stage": "close",
                "title": title,
                "origin": "monitor" if monitor else "supplement",
                "rule": rule,
                "state": "unarchived",
                "n": None,
                "reason": "未见正式原件",
                "batch": name + "-" + day,
                "rows": [],
            }
            if path.is_file():
                try:
                    at = datetime.fromtimestamp(path.stat().st_mtime, TZ)
                    require(
                        local(day, "15:00") <= at <= asof
                        and at.date().isoformat() == day
                        and m.relative(path) == str(path.relative_to(m.base))
                    )
                    state, rows, extra = reader(m, day, path, at)
                    current = (
                        batch
                        | {
                            "state": state,
                            "rows": rows,
                            "n": len(rows),
                            "source_at": at.isoformat(),
                            "reason": None,
                        }
                        | extra
                    )
                    store.validate(current)
                    batch = current
                except INVALID:
                    batch.update(
                        state="source_failed",
                        reason="原件日期、覆盖、身份或行情未通过核对",
                    )
            yield batch
