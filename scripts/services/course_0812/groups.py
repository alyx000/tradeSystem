"""前夜分级题材标题的只读补核。与盘前冻结的题材名单分存，不参与排名。"""

import re
from collections import defaultdict
from unicodedata import normalize

from analyzers.tracked_theme_members import FOCUS
from services import theme_intraday_breadth as breadth
from services.board_break_intraday.data import digest
from services.course_intraday_universe import _previous_market
from services.handwritten_review import load_entry_before
from services.intraday_events.limit_down_book import _read

from . import market

UNRECOGNIZED = "前夜选题未核验：前夜复盘没有可核验的跟踪题材或题材分组标题"


def named(section, by_name):
    """只取固定题材分组里两类点名行的完整、唯一证券名，不推断复合主题的归属。"""
    lookup = defaultdict(list)
    for name, codes in by_name.items():
        lookup[normalize("NFKC", name)].extend((code, name) for code in codes)
    words = "|".join(re.escape(n) for n in sorted(lookup, key=lambda n: (-len(n), n)) if n)
    if not words:
        return {}
    match_name = re.compile(r"(?<!\w)(" + words + r")(?!\w)")
    depth, current, result = 0, None, {}
    for line in section.splitlines():
        if heading := re.fullmatch(r"(#{2,6})\s+(.+)", line):
            level, title = len(heading[1]), heading[2].strip()
            current = None
            if re.fullmatch(r"(?:\d+[）).、]\s*)?题材分组(?:与新增观察)?(?:（[^）]*）)?", title):
                depth = level
            elif level <= depth:
                depth = 0
            elif depth and level == depth + 1 and (sub := re.fullmatch(r"\d+[.、]\s*(.+)", title)):
                key = re.split(r"[⬆⬇↕↑↓]", sub[1], 1)[0].strip()
                if not key or key in result:
                    raise ValueError("题材标题重复或为空")
                current = result[key] = {}
            continue
        row = re.fullmatch(r"- \*\*(?:连板梯队|首板与领涨(?:（[^）]*）)?)\*\*[：:]\s*(.*)", line)
        if current is None or not row:
            continue
        text = re.sub(r"（[^（）]*）|\([^()]*\)", " ", row[1])
        if re.search(r"[（）()]", text):
            continue
        text = re.sub(r"(?<!\w)\d+\s*板", " ", normalize("NFKC", text))
        for value in match_name.findall(text):
            if len(lookup[value]) == 1:
                code, name = lookup[value][0]
                current[code] = name
    return {name: members for name, members in result.items() if members}


def observe(conn, root, day, prior, cutoff):
    """只补充当前十分钟样本。不得用于事件时点、已冻结或明确不跟踪的名单。"""
    slot = market.theme_slot(cutoff)
    folder = root / "theme-intraday-breadth"
    roster = _read(folder / "rosters" / (day + ".json"), day)
    doc = _read(folder / "live" / day / (slot.replace(":", "") + ".json"), day)
    for source in (roster, doc):
        if (
            source.get("schema") != breadth.SCHEMA
            or source.get("previous_date") != prior
            or source.get("status") != "source_failed"
            or source.get("groups") != {}
            or source.get("gaps") != [UNRECOGNIZED]
        ):
            raise ValueError("无匹配的选题格式缺口")
    end = market.stamp(day, cutoff)
    if roster["purpose"] != "preopen_members" or market.observed(day, roster["prepared_at"]) > end:
        raise ValueError("选题核验时间不符")
    before = market.stamp(day, "09:15")
    entry, _, _ = load_entry_before(root.parent / "handwritten-review" / prior, before)
    meta = entry["meta"]
    if meta["date"] != prior or any(
        FOCUS.fullmatch(line)
        for text in (entry["raw"], entry["sections"]["次日具体条件"])
        for line in text.splitlines()
    ):
        raise ValueError("不改写已有选题指令")
    _, _, by_name, identity = _previous_market(conn, prior, before)
    groups = named(entry["sections"]["固定对象跨日反馈"], by_name)
    if not groups:
        raise ValueError("没有可核对的点名组")
    wanted = {code for members in groups.values() for code in members}
    scheduled = market.stamp(day, slot)
    minute = scheduled.hour * 60 + scheduled.minute
    samples, gaps = breadth.batches(root / "intraday-events", day, wanted, {minute})
    sample = samples[minute]
    captured = market.observed(day, sample["captured_at"])
    if (
        gaps
        or market.observed(day, sample["scheduled_at"]) != scheduled
        or captured.strftime("%H:%M") != slot
        or captured > end
    ):
        raise ValueError("十分钟批次缺失或错位")
    rows = []
    for title, members in groups.items():
        point = breadth.point(members, {}, None, sample)
        rows.append(
            dict(
                name=title,
                members=members,
                **{
                    k: point[k]
                    for k in (
                        "price_valid",
                        "expected",
                        "up",
                        "median_pct",
                        "pct_chg_by_code",
                        "missing_quotes",
                    )
                },
            )
        )
    return {
        "status": "partial",
        "basis": "intraday_reconstruction",
        "slot": slot,
        "captured_at": captured.isoformat(),
        "source": sample["source"],
        "batch": sample["batch"],
        "batch_sha256": sample["sha256"],
        "roster_failure_sha256": digest(roster),
        "snapshot_failure_sha256": digest(doc),
        "identity_sha256": identity["identity_sha256"],
        "handwritten": {k: meta[k] for k in ("date", "recorded_at", "source_sha256", "supplement_sha256")},
        "unique_members": len(wanted),
        "rows": rows,
    }
