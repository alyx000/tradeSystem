"""只读开盘啦避雷啦已验收的名单和时间线。绝不从当天尚未封存的断点取名单。"""

from __future__ import annotations

import csv
import re
from datetime import date, timedelta

from automations.kaipanla_evidence import read, require, shanghai, verify_manifest

MANIFEST = "artifact-sha256.txt"


def _receipt(folder):
    verify_manifest(folder, MANIFEST, {"receipt.md", "timeline.csv", "events.csv"})
    info = dict(
        line.split("=", 1)
        for line in (folder / "receipt.md").read_text().splitlines()
        if "=" in line
    )
    stamp = shanghai(info["observed_at"])
    require(
        info["status"] == "complete"
        and info["observed_date"] == folder.name == str(stamp.date()),
        "读取日或状态异常",
    )
    require(
        date.fromisoformat(info["source_date"])
        <= date.fromisoformat(info["snapshot_day"])
        <= stamp.date(),
        "避雷啦来源时间异常",
    )
    return info, stamp


def _baseline(folder, info):
    hashes = verify_manifest(
        folder, MANIFEST, {"risks.csv", "source.xlsx", "receipt.md"}
    )
    require(hashes["source.xlsx"] == info["snapshot_sha256"], "避雷啦来源摘要不符")
    rows = read(folder / "risks.csv")
    require(
        len(rows) == int(info["risk_rows"])
        and len({r["code"] for r in rows}) == int(info["stocks"]),
        "避雷啦名单数量不符",
    )
    active = {}
    for r in rows:
        require(
            re.fullmatch(r"\d{6}", r["code"])
            and r["category"] in ("ST预警", "退市预警")
            and r["reason"]
            and r["name"],
            "避雷啦证券或分类异常",
        )
        active.setdefault(r["code"], []).append({**r, "date": info["source_date"]})
    return active


def _restore(root, latest, info, stamp):
    active = _baseline(root / info["snapshot_day"], info)
    # 导出表更新可能晚于时间线。回溯至表日期，不丢掉上一版本后已采集的事件。
    updates = {}
    identities = {}
    gaps = []
    folder, batch = latest, info
    while True:
        events = read(folder / "events.csv")
        require(
            len(events) == int(batch["added"]) + int(batch["removed"]), "增量计数不符"
        )
        # 已核重叠行可能补齐了旧事件的代码；只接受同日同向同名的唯一代码。
        for row in read(folder / "timeline.csv"):
            key = (row["event_date"], row["action"], row["name"])
            if row["code"]:
                identities.setdefault(key, set()).add(row["code"])
        for e in events:
            day, code = e["event_date"], e["code"]
            if not code:
                matches = identities.get((day, e["action"], e["name"]), set())
                if len(matches) == 1:
                    code = next(iter(matches))
            require(
                date.fromisoformat(day) <= stamp.date()
                and e["action"] in ("新加入预警", "新移除预警"),
                "事件日期或方向异常",
            )
            if day < info["source_date"]:
                continue
            if not re.fullmatch(r"\d{6}", code):
                gaps.append(f"{day} {e['name']} 缺代码")
                continue
            updates.setdefault((day, code), {})[e["action"]] = e
        prior = batch["previous"]
        if not prior or prior < info["source_date"]:
            break
        require(
            date.fromisoformat(prior) < date.fromisoformat(folder.name),
            "增量链日期异常",
        )
        folder = root / prior
        batch, stamp = _receipt(folder)
    for (day, code), changes in sorted(updates.items()):
        if len(changes) > 1:
            gaps.append(f"{day} {code} 同日方向冲突，保留预警")
        if "新加入预警" in changes:
            e = changes["新加入预警"]
            if code not in active:
                active[code] = [
                    {
                        "date": day,
                        "code": code,
                        "name": e["name"],
                        "category": "新增预警",
                        "reason": e["tag"] or "分类待核",
                    }
                ]
        elif day > info["source_date"]:
            active.pop(code, None)
    return active, gaps


def warnings_as_of(root, until):
    """只使用截止时刻已读到的版本，损坏时回退可核版本并明确标记缺口。"""
    gaps = []
    for folder in sorted(root.glob("????-??-??"), reverse=True):
        if not folder.is_dir() or folder.name > str(until.date()):
            continue
        try:
            info, stamp = _receipt(folder)
            if stamp > until:
                continue
            active, unresolved = _restore(root, folder, info, stamp)
        except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
            gaps.append(f"{folder.name} 归档核验失败 {type(exc).__name__}")
            continue
        gaps.extend(unresolved)
        expected = (
            until.date() if until.hour >= 21 else until.date() - timedelta(days=1)
        )
        if stamp.date() < expected:
            gaps.append("最新预警未核全，沿用上次已核名单")
        return active, {
            "status": "partial" if gaps else "complete",
            "gaps": gaps,
            "observed_at": info["observed_at"],
            "source_date": info["source_date"],
            "snapshot_day": info["snapshot_day"],
            "snapshot_sha256": info["snapshot_sha256"],
            "base_stocks": int(info["stocks"]),
            "stocks": len(active),
        }
    return {}, {"status": "source_failed" if gaps else "missing_data", "gaps": gaps}
